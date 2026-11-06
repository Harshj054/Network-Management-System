"""Fortinet FortiGate support.

A FortiGate answers the standard MIBs, but what it puts there is thin: our
test unit's sysDescr is the operator-set string "Mihan Firewall", hrStorage
is empty, hrProcessorLoad is absent, and the UCD extensions are not there at
all. Polled as a generic agent it yields interfaces and nothing else -- no
CPU, no memory, no model, and no vendor, because its sysDescr names none.

Everything it does report lives under the private arc instead, so this module
reads that. The OIDs come from the vendored MIBs via
scripts/gen_fortinet_oids.py; nothing here is a guessed OID.

Numbers go to `metrics` so they get history; strings that describe the box
rather than measure it (serial, firmware build, signature versions) go to
`devices.attributes`, which is rendered as a facts panel.
"""

from __future__ import annotations

import re

from app.snmp.fortinet_oids import ENTERPRISE, MODELS, OID

# `.1.3.6.1.4.1.12356.101.1.644` -> model id 644.
_SYS_OBJECT_MODEL = re.compile(rf"1\.3\.6\.1\.4\.1\.{ENTERPRISE}\.101\.1\.(\d+)")

# fgHaSystemMode, from the FgHaMode textual convention.
_HA_MODE = {1: "Standalone", 2: "Active-active", 3: "Active-passive"}


def is_fortinet(sys_object_id: str | None) -> bool:
    """True when sysObjectID sits under the Fortinet enterprise arc."""
    return bool(sys_object_id) and f"1.3.6.1.4.1.{ENTERPRISE}." in f"{sys_object_id}."


def model_from_sys_object_id(sys_object_id: str | None) -> str | None:
    """Resolve sysObjectID to a marketing model name, e.g. 'FortiGate 60F'."""
    if not sys_object_id:
        return None
    m = _SYS_OBJECT_MODEL.search(sys_object_id)
    return MODELS.get(m.group(1)) if m else None


def firmware_to_os_info(version: str | None) -> str | None:
    """'v7.2.13,build1762,260128 (GA.M)' -> 'FortiOS 7.2.13 (build 1762)'.

    Falls back to the raw string rather than dropping it, because an
    unparsed firmware string is still more use than a blank OS field.
    """
    if not version:
        return None
    m = re.match(r"v?([\d.]+)\s*,\s*build\s*(\d+)", version, re.I)
    if m:
        return f"FortiOS {m.group(1)} (build {m.group(2)})"
    return f"FortiOS {version.strip()}"


def _scalar(oid: str) -> str:
    return f"{oid}.0"


async def poll(snmp, get_str, get_num, walk):
    """Read a FortiGate's private MIB.

    The four callables are passed in rather than imported so this module
    stays independent of which SNMP library the poller happens to use, and
    so it can be exercised against fakes in a test.

    Returns (metrics, attributes, identity):
      metrics    list of (name, value, labels) -- numeric, for `metrics`
      attributes dict of display-ready strings -- for `devices.attributes`
      identity   dict with any of model / os_info that the box reported
    """
    metrics: list[tuple[str, float, dict | None]] = []
    attributes: dict[str, str] = {}
    identity: dict[str, str] = {}

    # ── Identity ────────────────────────────────────────────────────────
    serial = await get_str(snmp, _scalar(OID["fnSysSerial"]))
    if serial:
        attributes["Serial number"] = serial

    firmware = await get_str(snmp, _scalar(OID["fgSysVersion"]))
    if firmware:
        attributes["Firmware"] = firmware
        identity["os_info"] = firmware_to_os_info(firmware)

    for key, label in (("fgSysVersionAv", "Antivirus signatures"),
                       ("fgSysVersionIps", "IPS signatures")):
        val = await get_str(snmp, _scalar(OID[key]))
        if val:
            attributes[label] = val

    reboot = await get_str(snmp, _scalar(OID["fgSysRebootReason"]))
    if reboot:
        attributes["Last reboot reason"] = reboot

    ha = await get_num(snmp, _scalar(OID["fgHaSystemMode"]))
    if ha is not None:
        attributes["HA mode"] = _HA_MODE.get(int(ha), f"Unknown ({int(ha)})")

    vdoms = await get_num(snmp, _scalar(OID["fgVdNumber"]))
    if vdoms is not None:
        attributes["Virtual domains"] = str(int(vdoms))

    # ── Utilisation ─────────────────────────────────────────────────────
    # Both are already percentages, which is what the dashboards expect, so
    # they slot straight into the same metric names a Linux host writes.
    cpu = await get_num(snmp, _scalar(OID["fgSysCpuUsage"]))
    if cpu is not None:
        metrics.append(("cpu_utilization", float(cpu), None))

    mem_pct = await get_num(snmp, _scalar(OID["fgSysMemUsage"]))
    if mem_pct is not None:
        metrics.append(("memory_utilization", float(mem_pct), None))

    # fgSysMemCapacity is in KB. Reported as a storage row so the memory
    # figure has a denominator on the device page, the same way an hrStorage
    # RAM row gives one.
    mem_kb = await get_num(snmp, _scalar(OID["fgSysMemCapacity"]))
    if mem_kb and mem_pct is not None:
        total = float(mem_kb) * 1024
        labels = {"mount": "System memory", "type": "ram"}
        metrics.append(("storage_total_bytes", total, labels))
        metrics.append(("storage_used_bytes", total * float(mem_pct) / 100.0, labels))
        metrics.append(("storage_used_pct", float(mem_pct), labels))
        attributes["Memory installed"] = f"{total / (1024 ** 3):.1f} GiB"

    # fgSysDiskCapacity is in MB, and reads 0 on models with no log disk --
    # a 60F, for instance. Skipped rather than charted as a 0-byte volume.
    disk_cap_mb = await get_num(snmp, _scalar(OID["fgSysDiskCapacity"]))
    disk_pct = await get_num(snmp, _scalar(OID["fgSysDiskUsage"]))
    if disk_cap_mb and disk_cap_mb > 0 and disk_pct is not None:
        total = float(disk_cap_mb) * 1024 * 1024
        labels = {"mount": "Log disk", "type": "disk"}
        metrics.append(("storage_total_bytes", total, labels))
        metrics.append(("storage_used_bytes", total * float(disk_pct) / 100.0, labels))
        metrics.append(("storage_used_pct", float(disk_pct), labels))
    elif disk_cap_mb == 0:
        attributes["Log disk"] = "Not present on this model"

    sessions = await get_num(snmp, _scalar(OID["fgSysSesCount"]))
    if sessions is not None:
        metrics.append(("fg_session_count", float(sessions), None))

    # ── Hardware sensors ────────────────────────────────────────────────
    # fgHwSensorEntValue is a DisplayString even for temperatures, so the
    # numeric ones are charted and anything non-numeric (a fan state, a PSU
    # "good") is dropped rather than coerced.
    names = {r.oid.rsplit(".", 1)[-1]: v for r, v in await walk(snmp, OID["fgHwSensorEntName"])}
    values = {r.oid.rsplit(".", 1)[-1]: v for r, v in await walk(snmp, OID["fgHwSensorEntValue"])}
    alarms = {r.oid.rsplit(".", 1)[-1]: v for r, v in await walk(snmp, OID["fgHwSensorEntAlarmStatus"])}
    for idx, name in names.items():
        if not name:
            continue
        try:
            reading = float(values.get(idx))
        except (TypeError, ValueError):
            continue
        metrics.append(("fg_sensor", reading, {"sensor": name}))
        if alarms.get(idx) not in (None, ""):
            try:
                if int(alarms[idx]) == 1:
                    attributes.setdefault("Sensor alarms", "")
                    current = attributes["Sensor alarms"]
                    attributes["Sensor alarms"] = f"{current}, {name}".lstrip(", ")
            except (TypeError, ValueError):
                pass

    if names and "Sensor alarms" not in attributes:
        attributes["Sensor alarms"] = "None"

    return metrics, attributes, identity
