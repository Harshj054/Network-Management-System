"""Applying collector results to the device row.

These are the rules from the legacy run_poll_cycle(), moved here unchanged
in substance so each job type applies only its own part: availability sets
status, system sets snmp_status, inventory fills identity, vendor sets
vendor facts. Every function mutates the ORM row in a session the caller
owns and returns whether anything changed.
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select

from app.collection.snmp_helpers import _vendor_from_sys_object_id, infer_device_type
from app.models.availability import DeviceStateChange
from app.models.device import Device
from app.models.installed_software import InstalledSoftware

log = logging.getLogger("poller")


def apply_status(session, dev: Device, status: str, now: datetime) -> bool:
    """Record a reachability transition, as the legacy loop did."""
    if dev.status != status:
        previous = dev.status
        duration = (now - dev.state_since).total_seconds() if dev.state_since else None
        session.add(DeviceStateChange(
            device_id=dev.id, state=status, previous_state=previous,
            changed_at=now, previous_duration_seconds=duration, source="ping",
        ))
        dev.state_since = now
        dev.status = status
        log.info(f"  Device {dev.ip_address} status -> {status}")
        return True
    if dev.state_since is None:
        # First sight of a device that has never changed state.
        session.add(DeviceStateChange(
            device_id=dev.id, state=dev.status, previous_state=None,
            changed_at=now, previous_duration_seconds=None, source="ping",
        ))
        dev.state_since = now
        return True
    return False


def apply_ttl_guess(dev: Device, ttl: int | None) -> bool:
    """OS guess from the ping TTL, only for a device SNMP has said nothing about."""
    if ttl is None or dev.os_info or dev.snmp_status == "on" or dev.status != "up":
        return False
    from discovery_worker import guess_os_from_ttl
    guess = guess_os_from_ttl(ttl)
    if guess:
        dev.os_info = guess
        return True
    return False


def apply_snmp_status(dev: Device, snmp_ok: bool) -> bool:
    value = "on" if snmp_ok else "off"
    if dev.snmp_status != value:
        dev.snmp_status = value
        log.info(f"  Device {dev.ip_address} snmp -> {value}")
        return True
    return False


def apply_inventory(dev: Device, facts: dict) -> bool:
    """The legacy auto-fingerprint rules."""
    from discovery_worker import parse_os_info, parse_sys_descr
    changed = False

    # sysName / sysLocation only fill blanks: an operator's name beats sysName.
    # "Blank" includes whitespace-only, which agents commonly answer with.
    for attr, key in (("hostname", "sys_name"), ("location", "sys_location")):
        current = getattr(dev, attr)
        if current is not None and not current.strip():
            setattr(dev, attr, None)
            current = None
            changed = True
        val = facts.get(key)
        if not current and val:
            setattr(dev, attr, val[:255])
            changed = True

    descr = facts.get("sys_descr")
    vendor_owns = bool(facts.get("vendor_owns_identity"))
    if descr:
        vendor, model = parse_sys_descr(descr)
        if vendor and not dev.vendor:
            dev.vendor = vendor[:100]
            changed = True
        if model and not dev.model:
            dev.model = model[:100]
            changed = True
        # os_info is derived and always refreshed -- except where the vendor
        # collector reports the real firmware, which must not be undone.
        if not vendor_owns:
            os_val = parse_os_info(descr)
            if os_val and os_val != dev.os_info:
                dev.os_info = os_val[:255]
                changed = True

    sys_oid = facts.get("sys_object_id")
    if not dev.vendor:
        vendor = _vendor_from_sys_object_id(sys_oid)
        if vendor:
            dev.vendor = vendor
            changed = True

    # A model the agent stated outright beats one parsed from free text.
    ent_model = facts.get("entity_model")
    if ent_model and ent_model != dev.model:
        dev.model = ent_model[:100]
        changed = True

    is_printer = bool(facts.get("is_printer")) or dev.device_type == "printer"
    if is_printer and not dev.model and facts.get("hr_device_descr"):
        dev.model = facts["hr_device_descr"][:100]
        changed = True

    # NULL means nobody has classified it; an explicit choice is left alone.
    if dev.device_type is None:
        guess = infer_device_type(dev.vendor, dev.os_info, descr, sys_oid,
                                  facts.get("sys_services"), is_printer)
        if guess:
            dev.device_type = guess
            changed = True
    return changed


def apply_vendor(dev: Device, extras: dict) -> bool:
    """Vendor-reported facts and identity, which win over the generic ones."""
    changed = False
    ident = extras.get("identity") or {}
    if ident.get("model") and ident["model"] != dev.model:
        dev.model = ident["model"][:100]
        changed = True
    if ident.get("os_info") and ident["os_info"] != dev.os_info:
        dev.os_info = ident["os_info"][:255]
        changed = True
    # Replace rather than merge: a key no longer reported should disappear.
    # The custom-field namespace (Task 6.1) is a person's, never the poller's.
    from app.core.custom_fields import merge_vendor_attrs
    attrs = extras.get("attributes") or {}
    merged = merge_vendor_attrs(dev.attributes, attrs)
    if attrs and merged != (dev.attributes or {}):
        dev.attributes = merged
        changed = True
    return changed


async def apply_software(session, dev: Device, names: list[str], now: datetime) -> int:
    """Additive: an empty or partial walk must never read as an uninstall."""
    if not names:
        return 0
    known = {row[0] for row in await session.execute(
        select(InstalledSoftware.software_name).where(InstalledSoftware.device_id == dev.id)
    )}
    added = 0
    for name in names:
        if name in known:
            continue
        known.add(name)
        session.add(InstalledSoftware(device_id=dev.id, software_name=name, discovered_at=now))
        added += 1
    if added:
        log.info(f"  {dev.ip_address}: +{added} installed packages")
    return added
