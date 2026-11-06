"""Is the estate actually being watched?"""
from datetime import timedelta

from app.compliance.registry import Finding, check

# Metrics that only a host-resources capable agent reports. Their absence is
# how "SNMP answers, but the host MIB is not installed" shows up.
HOST_METRICS = ("cpu_utilization", "memory_utilization")


@check(
    id="SNMP-01",
    title="Devices with an SNMP credential are answering SNMP",
    severity="high",
    scope="device",
    expected=(
        "Every reachable device with an SNMP credential attached has "
        "snmp_status = on"
    ),
    rationale=(
        "Attaching a credential is the statement that this device is meant "
        "to be monitored. If it answers ping but not SNMP, there is no "
        "telemetry for it at all and nobody has noticed."
    ),
)
async def snmp_not_answering(snap):
    out = []
    for device in snap.snmp_intended:
        if device.snmp_status == "on":
            continue
        # Unreachable devices are excluded: an agent cannot answer on a host
        # that is off, so reporting it here would be reporting the same fact
        # as its down status, at high severity, a second time. INV-02 owns
        # devices that have been down long enough to be retired.
        if device.status != "up":
            continue
        out.append(Finding(
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"snmp_status": device.snmp_status, "ping_status": device.status},
            message=(
                f"{snap.label(device)} answers ping and has an SNMP "
                f"credential attached, but snmp_status is "
                f"“{device.snmp_status}” — the agent is missing or blocked."
            ),
        ))
    return out


@check(
    id="SNMP-02",
    title="Reachable devices are running an SNMP agent",
    severity="medium",
    scope="device",
    expected="A reachable device is either monitored or deliberately out of scope",
    rationale=(
        "A host that is up but silent on SNMP is a monitoring blind spot. "
        "The setup scripts under Downloads install and configure the agent."
    ),
)
async def reachable_without_snmp(snap):
    # Devices that do have a credential are SNMP-01's business. Without this
    # split the two checks reported the same ~470 devices twice, once as
    # high and once as medium, which is how a report trains people to stop
    # reading it.
    intended = {d.id for d in snap.snmp_intended}
    out = []
    for device in snap.devices:
        if device.status != "up" or device.snmp_status == "on":
            continue
        if device.id in intended:
            continue
        out.append(Finding(
            status="warn",
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"status": device.status, "snmp_status": device.snmp_status,
                      "os_info": device.os_info},
            message=(
                f"{snap.label(device)} answers ping but has no SNMP "
                f"credential and no agent — it is not monitored at all."
            ),
        ))
    return out


@check(
    id="SNMP-03",
    title="Polled devices report CPU and memory",
    severity="low",
    scope="device",
    expected="A device being polled reports cpu_utilization and memory_utilization",
    rationale=(
        "An agent without the host-resources MIB answers SNMP but reports "
        "only interfaces and uptime, so CPU and memory alerting silently "
        "does not apply to it. On Linux this is the net-snmp host module; "
        "on Windows the built-in agent provides it."
    ),
)
async def missing_host_metrics(snap):
    out = []
    for device in snap.devices:
        names = snap.metric_names.get(device.id)
        if not names:
            continue        # not polled at all -- SNMP-01/04 cover that
        missing = [m for m in HOST_METRICS if m not in names]
        if not missing:
            continue
        out.append(Finding(
            status="warn",
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"missing": missing, "reports": sorted(names)[:12],
                      "os_info": device.os_info},
            message=(
                f"{snap.label(device)} is polled but reports no "
                f"{' or '.join(missing)}, so threshold alerts on those never "
                f"fire for it."
            ),
        ))
    return out


@check(
    id="SNMP-04",
    title="Monitored devices have produced a recent sample",
    severity="high",
    scope="device",
    expected="Every SNMP-on device has a metric sample within the staleness window",
    rationale=(
        "A device marked as answering SNMP but producing no samples means "
        "collection is failing for it while the UI still shows it as green."
    ),
)
async def stale_metrics(snap):
    window = timedelta(minutes=snap.policy["metric_staleness_minutes"])
    cutoff = snap.now - window
    out = []
    for device in snap.devices:
        if device.snmp_status != "on":
            continue
        last = snap.last_metric_at.get(device.id)
        if last is not None and last >= cutoff:
            continue
        age = None if last is None else round((snap.now - last).total_seconds() / 60, 1)
        out.append(Finding(
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"last_sample": last.isoformat() if last else None,
                      "minutes_stale": age,
                      "window_minutes": snap.policy["metric_staleness_minutes"]},
            message=(
                f"{snap.label(device)} is marked SNMP-on but "
                + (f"its newest sample is {age} minutes old."
                   if last else
                   "has produced no samples at all in the last 24 hours.")
            ),
        ))
    return out


@check(
    id="LOG-01",
    title="Devices are forwarding syslog",
    severity="low",
    scope="device",
    expected="Every monitored device has sent a syslog message within the window",
    rationale=(
        "Syslog carries the events SNMP polling cannot see — authentication "
        "failures, link flaps between polls, daemon crashes."
    ),
)
async def syslog_silence(snap):
    # Skipped rather than failed when nothing anywhere forwards syslog. The
    # feature is optional, and 1000 identical findings would say nothing
    # except that it is switched off -- which is one fact, not a thousand.
    if snap.syslog_total == 0:
        return [Finding(
            status="skip",
            object_type="estate", object_label="syslog ingestion",
            observed={"syslog_rows": 0},
            message=(
                "No device anywhere forwards syslog, so this check has "
                "nothing to measure. Enable it with the --syslog flag on the "
                "agent setup scripts if you want it covered."
            ),
        )]

    cutoff = snap.now - timedelta(days=snap.policy["syslog_silence_days"])
    out = []
    for device in snap.devices:
        if device.snmp_status != "on":
            continue
        last = snap.last_syslog_at.get(device.id)
        if last is not None and last >= cutoff:
            continue
        out.append(Finding(
            status="warn",
            object_type="device", object_id=device.id,
            object_label=snap.label(device),
            observed={"last_syslog": last.isoformat() if last else None,
                      "window_days": snap.policy["syslog_silence_days"]},
            message=f"{snap.label(device)} has sent no syslog in the window.",
        ))
    return out
