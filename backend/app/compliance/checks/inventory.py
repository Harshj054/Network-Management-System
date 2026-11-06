"""Inventory hygiene."""
from datetime import timedelta

from app.compliance.registry import Finding, check

REQUIRED_FIELDS = ("device_type", "location", "vendor")


@check(
    id="INV-01",
    title="Devices are classified, located and attributed",
    severity="low",
    scope="device",
    expected="Every device has a device type, a location and a vendor",
    rationale=(
        "An unclassified device cannot be included in a scoped check, and "
        "cannot be found when something fails."
    ),
)
async def incomplete_inventory(snap):
    out = []
    for device in snap.devices:
        missing = [f for f in REQUIRED_FIELDS if not getattr(device, f, None)]
        if not missing:
            continue
        out.append(Finding(
            status="warn",
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"missing": missing},
            message=f"{snap.label(device)} is missing {', '.join(missing)}.",
        ))
    return out


@check(
    id="INV-02",
    title="Long-down devices are retired rather than left polled",
    severity="low",
    scope="device",
    expected="No device has been unreachable for longer than the configured limit",
    rationale=(
        "A device that has been down for weeks is almost always "
        "decommissioned. Leaving it in the inventory wastes a poll slot "
        "every cycle and keeps a permanent red entry that trains people to "
        "ignore red entries."
    ),
)
async def long_down_devices(snap):
    limit = timedelta(days=snap.policy["device_down_max_days"])
    cutoff = snap.now - limit
    out = []
    for device in snap.devices:
        if device.status == "up":
            continue
        # updated_at moves on every poll-driven write, so for a device the
        # poller has given up on it is a reasonable "last seen". It is not
        # exact, which is why this is low severity and worded as a prompt
        # rather than an assertion.
        last = device.updated_at
        if last is None or last >= cutoff:
            continue
        out.append(Finding(
            status="warn",
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"status": device.status,
                      "last_change": last.isoformat(),
                      "days": (snap.now - last).days,
                      "limit_days": snap.policy["device_down_max_days"]},
            message=(
                f"{snap.label(device)} has been {device.status} since "
                f"{last:%Y-%m-%d}. Remove it if it is decommissioned."
            ),
        ))
    return out


@check(
    id="INV-03",
    title="Hostnames are unique",
    severity="low",
    scope="estate",
    expected="No hostname is shared by two different IP addresses",
    rationale=(
        "A duplicated hostname makes every report ambiguous: two rows read "
        "as the same box, and the wrong one gets acted on."
    ),
)
async def duplicate_hostnames(snap):
    by_name: dict[str, list] = {}
    for device in snap.devices:
        if not device.hostname:
            continue        # INV-01 owns missing data
        by_name.setdefault(device.hostname.strip().lower(), []).append(device)

    out = []
    for name, group in by_name.items():
        if len(group) < 2:
            continue
        out.append(Finding(
            status="warn",
            object_type="estate", object_label=group[0].hostname,
            observed={"hostname": group[0].hostname,
                      "addresses": sorted(d.ip_address for d in group),
                      "device_ids": sorted(d.id for d in group)},
            message=(
                f"Hostname “{group[0].hostname}” is used by "
                f"{len(group)} devices: "
                f"{', '.join(sorted(d.ip_address for d in group))}."
            ),
        ))
    return out


@check(
    id="OS-01",
    title="No device runs an end-of-life operating system",
    severity="high",
    scope="device",
    expected="No device's reported OS matches the configured end-of-life list",
    rationale=(
        "An unsupported OS receives no security fixes. The list is yours to "
        "set in compliance_policy.yml — it ships empty rather than "
        "inheriting somebody else's idea of what is old."
    ),
)
async def eol_operating_system(snap):
    patterns = [p.lower() for p in (snap.policy.get("eol_os_patterns") or [])]
    if not patterns:
        # Skipped, not passed. An empty list means "nothing configured",
        # and reporting that as a clean pass would be a false assurance.
        return [Finding(
            status="skip",
            object_type="estate", object_label="end-of-life OS list",
            observed={"patterns": 0},
            message=(
                "No end-of-life OS patterns are configured, so nothing was "
                "checked. Add them under settings.eol_os_patterns in "
                "compliance_policy.yml."
            ),
        )]

    out = []
    for device in snap.devices:
        os_info = (device.os_info or "").lower()
        if not os_info:
            continue
        hit = next((p for p in patterns if p in os_info), None)
        if not hit:
            continue
        out.append(Finding(
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"os_info": device.os_info, "matched": hit},
            message=f"{snap.label(device)} reports “{device.os_info}”.",
        ))
    return out
