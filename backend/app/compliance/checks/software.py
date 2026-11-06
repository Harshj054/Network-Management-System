"""Installed software."""
from app.compliance.registry import Finding, check


@check(
    id="SW-01",
    title="No denylisted software is installed",
    severity="high",
    scope="device",
    expected="No device reports software matching the configured denylist",
    rationale=(
        "Remote-access and file-sharing tools installed outside IT control "
        "are the usual way an estate acquires an unmanaged ingress path. "
        "The list is yours to set in compliance_policy.yml."
    ),
)
async def denylisted_software(snap):
    denylist = snap.policy.get("software_denylist") or []
    if not denylist:
        return [Finding(
            status="skip",
            object_type="estate", object_label="software denylist",
            observed={"patterns": 0},
            message=(
                "No software denylist is configured, so nothing was checked. "
                "Add entries under settings.software_denylist in "
                "compliance_policy.yml."
            ),
        )]

    out = []
    for device_id, names in snap.software_hits.items():
        device = snap.device(device_id)
        label = snap.label(device) if device else f"device #{device_id}"
        out.append(Finding(
            object_type="device", object_id=device_id, object_label=label,
            observed={"matches": sorted(set(names))[:20],
                      "match_count": len(names)},
            message=(
                f"{label} has {len(set(names))} denylisted package(s) "
                f"installed: {', '.join(sorted(set(names))[:3])}"
                + ("…" if len(set(names)) > 3 else "")
            ),
        ))
    return out


@check(
    id="SW-02",
    title="Software inventory has been collected",
    severity="low",
    scope="device",
    expected="Every SNMP-answering device has reported its installed software",
    rationale=(
        "Without a software inventory the denylist check cannot see the "
        "device at all, so SW-01 passing for it means nothing. The "
        "hrSWInstalled table is what supplies this, and not every agent "
        "exposes it."
    ),
)
async def missing_software_inventory(snap):
    out = []
    for device in snap.devices:
        if device.snmp_status != "on":
            continue
        if snap.software_count.get(device.id):
            continue
        out.append(Finding(
            status="warn",
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"os_info": device.os_info},
            message=(
                f"{snap.label(device)} answers SNMP but has reported no "
                f"installed software, so SW-01 cannot see it."
            ),
        ))
    return out
