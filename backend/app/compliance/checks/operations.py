"""Alerting, the audit trail itself, and retention."""
from datetime import timedelta

from app.compliance.registry import Finding, check

# Metrics worth alerting on if they are being collected estate-wide.
ALERTABLE = ("cpu_utilization", "memory_utilization", "disk_utilization")


@check(
    id="ALERT-01",
    title="Critical alerts are acknowledged within the SLA",
    severity="high",
    scope="estate",
    expected="No critical alert has been open longer than the configured SLA",
    rationale=(
        "An alert nobody closes is an alert nobody read. A backlog of open "
        "criticals is the state in which the next real one is missed."
    ),
)
async def unacknowledged_criticals(snap):
    sla = timedelta(hours=snap.policy["critical_alert_sla_hours"])
    cutoff = snap.now - sla
    out = []
    for alert in snap.open_alerts:
        if alert.severity != "critical":
            continue
        if alert.triggered_at is None or alert.triggered_at >= cutoff:
            continue
        device = snap.device(alert.device_id)
        label = snap.label(device) if device else f"device #{alert.device_id}"
        hours = round((snap.now - alert.triggered_at).total_seconds() / 3600, 1)
        out.append(Finding(
            object_type="device", object_id=alert.device_id, object_label=label,
            observed={"alert_id": alert.id, "open_hours": hours,
                      "sla_hours": snap.policy["critical_alert_sla_hours"],
                      "message": alert.message},
            message=(
                f"Critical alert on {label} has been open {hours}h "
                f"(SLA {snap.policy['critical_alert_sla_hours']}h): "
                f"{alert.message}"
            ),
        ))
    return out


@check(
    id="ALERT-02",
    title="Collected metrics are covered by an alert rule",
    severity="medium",
    scope="estate",
    expected="Every alertable metric being collected has at least one rule",
    rationale=(
        "Collecting a metric nobody alerts on produces a graph that is only "
        "looked at after the incident. This is the gap between monitoring "
        "and being told."
    ),
)
async def uncovered_metrics(snap):
    covered = {r.metric_name for r in snap.alert_rules}
    out = []
    for name in ALERTABLE:
        if name not in snap.metric_names_seen or name in covered:
            continue
        devices = sum(1 for names in snap.metric_names.values() if name in names)
        out.append(Finding(
            object_type="estate", object_label=name,
            observed={"metric": name, "devices_reporting": devices,
                      "rules_defined": sorted(covered)},
            message=(
                f"{devices} device(s) report {name} and no alert rule covers "
                f"it, so a breach would be visible only on a chart."
            ),
        ))
    return out


@check(
    id="AUDIT-01",
    title="The audit trail verifies and is anchored",
    severity="critical",
    scope="estate",
    expected="The hash chain verifies and every published anchor still matches",
    rationale=(
        "Every other finding in this report is only as trustworthy as the "
        "trail it is drawn against. A broken chain means rows were altered; "
        "a missing anchor means the tail could have been truncated without "
        "the chain noticing."
    ),
)
async def audit_trail_integrity(snap):
    out = []
    anchors = snap.anchors or {}

    if anchors.get("ok") is False:
        for failure in anchors.get("failures", []):
            out.append(Finding(
                object_type="audit", object_label=f"anchor at seq {failure['head_seq']}",
                observed=failure,
                message=f"Anchor mismatch: {failure['reason']}",
            ))
    elif anchors.get("ok") is None:
        out.append(Finding(
            status="warn",
            object_type="audit", object_label="chain anchors",
            observed={"anchors": anchors.get("anchors", 0),
                      "events": snap.chain.get("event_count")},
            message=(
                "No anchors have been published, so a truncated tail would "
                "not be detectable. Run `audit_verify.py --anchor`, ideally "
                "on a schedule."
            ),
        ))

    if not snap.chain.get("event_count"):
        out.append(Finding(
            status="warn",
            object_type="audit", object_label="audit trail",
            observed={"event_count": 0},
            message="The audit trail is empty — nothing has been recorded yet.",
        ))

    return out


@check(
    id="RET-01",
    title="Metric retention matches policy",
    severity="medium",
    scope="estate",
    expected="The oldest metric sample is within the expected retention window",
    rationale=(
        "Retention that silently exceeds policy is a storage and privacy "
        "problem; retention that silently falls short destroys the history "
        "an investigation needs. The poller's prune has failed quietly "
        "before, so this is measured rather than assumed."
    ),
)
async def retention_drift(snap):
    expected = snap.policy["expected_metrics_retention_days"]
    oldest = snap.oldest_metric_at
    if oldest is None:
        return [Finding(
            status="skip",
            object_type="estate", object_label="metric retention",
            observed={"samples": 0},
            message="No metric samples stored, so retention cannot be measured.",
        )]

    actual = (snap.now - oldest).days
    # A day of slack either side: the prune runs every N cycles, not at
    # midnight, so exact equality would flag a healthy system daily.
    if abs(actual - expected) <= 1:
        return []
    over = actual > expected
    return [Finding(
        status="fail" if over else "warn",
        object_type="estate", object_label="metric retention",
        observed={"oldest_sample": oldest.isoformat(),
                  "actual_days": actual, "expected_days": expected},
        message=(
            f"Oldest metric sample is {actual} days old, policy is "
            f"{expected} days — "
            + ("the prune is not keeping up, or METRICS_RETENTION_DAYS "
               "differs from policy."
               if over else
               "less history is being kept than policy requires.")
        ),
    )]
