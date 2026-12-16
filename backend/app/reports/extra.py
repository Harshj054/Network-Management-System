"""Report content added in Phases 8 and 9.

- The Daily Infrastructure Summary report kind (Task 9.2): availability,
  the day's alarms, utilisation, changes and lifecycle exposure.
- Lifecycle sections for the estate and single-device reports (Task 8.4).

Gathered here and rendered by `templates/extra_sections.html` and
`sheets()`, so the original report modules only gained one call each.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text

DAILY_SECTIONS = ("daily_overview", "daily_availability", "daily_alarms",
                  "daily_utilisation", "daily_changes", "daily_lifecycle", "attestation")
ESTATE_EXTRA = ("estate_lifecycle",)
DEVICE_EXTRA = ("device_hardware",)
TITLES = {
    "daily_overview": "At a glance",
    "daily_availability": "Availability",
    "daily_alarms": "Alarms",
    "daily_utilisation": "Utilisation",
    "daily_changes": "Changes",
    "daily_lifecycle": "End of life exposure",
    "estate_lifecycle": "Lifecycle (EoL / EoS)",
    "device_hardware": "Hardware and lifecycle",
}
SEVERITIES = ("critical", "major", "minor", "warning")
CHANGE_PREFIXES = ("device.", "credential.", "user.", "threshold", "polling", "maintenance",
                   "topology", "discovery.", "virt_connection.", "lifecycle")
TOP = 10


def default_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """The previous IST calendar day."""
    from app.metrics.tiers import ist_midnight
    now = now or datetime.now(timezone.utc)
    end = ist_midnight(now)
    return end - timedelta(days=1), end


async def gather_daily(db, data, params: dict, uptime_panel) -> None:
    start, end = data.period_start, data.period_end
    if start is None or end is None:
        start, end = default_window()
        data.period_start, data.period_end = start, end
    await uptime_panel(db, data, params)
    c = data.content
    devices = (await db.execute(text("""
        SELECT count(*) FILTER (WHERE NOT coalesce(is_hidden, false)) AS total,
               count(*) FILTER (WHERE status = 'up' AND NOT coalesce(is_hidden, false)) AS up,
               count(*) FILTER (WHERE status = 'down' AND NOT coalesce(is_hidden, false)) AS down,
               count(*) FILTER (WHERE created_at >= :s AND created_at < :e) AS added
        FROM devices"""), {"s": start, "e": end})).mappings().one()

    # Alarms raised in the window, suppressed ones excluded (decision 20).
    alarms = (await db.execute(text("""
        SELECT a.id, a.severity, a.message, a.triggered_at, a.resolved_at, a.state, a.count,
               a.device_id, coalesce(d.display_name, d.hostname, d.ip_address) AS device
        FROM active_alerts a LEFT JOIN devices d ON d.id = a.device_id
        WHERE coalesce(a.first_seen_at, a.triggered_at) >= :s
          AND coalesce(a.first_seen_at, a.triggered_at) < :e
          AND a.suppressed_by IS NULL
        ORDER BY a.triggered_at""" ), {"s": start, "e": end})).mappings().all()
    by_sev = Counter((a["severity"] or "warning").lower() for a in alarms)
    by_dev = Counter(a["device"] for a in alarms if a["device"])
    open_now = (await db.execute(text("""
        SELECT severity, count(*) FROM active_alerts
        WHERE resolved_at IS NULL AND suppressed_by IS NULL AND state <> 'cleared'
        GROUP BY 1"""))).all()
    rank = {s: i for i, s in enumerate(SEVERITIES)}
    worst = sorted(alarms, key=lambda a: (rank.get((a["severity"] or "").lower(), 9),
                                          -(a["count"] or 1)))[:TOP]

    # Utilisation from the hourly rollups (fall back to raw for a window
    # the rollups have not reached yet).
    async def top(metric: str, agg: str = "avg") -> list[dict]:
        col = {"avg": "avg(r.avg)", "max": "max(r.max)"}[agg]
        rows = (await db.execute(text(f"""
            SELECT r.device_id, coalesce(d.display_name, d.hostname, d.ip_address) AS device,
                   r.labels->>'mount' AS mount, {col} AS v
            FROM metric_rollups_1h r JOIN devices d ON d.id = r.device_id
            WHERE r.metric_name = :m AND r.bucket >= :s AND r.bucket < :e
            GROUP BY 1, 2, 3 ORDER BY v DESC NULLS LAST LIMIT :n"""),
            {"m": metric, "s": start, "e": end, "n": TOP})).mappings().all()
        if not rows:
            rows = (await db.execute(text(f"""
                SELECT m.device_id, coalesce(d.display_name, d.hostname, d.ip_address) AS device,
                       m.labels->>'mount' AS mount, {agg}(m.metric_value) AS v
                FROM metrics m JOIN devices d ON d.id = m.device_id
                WHERE m.metric_name = :m AND m.timestamp >= :s AND m.timestamp < :e
                GROUP BY 1, 2, 3 ORDER BY v DESC NULLS LAST LIMIT :n"""),
                {"m": metric, "s": start, "e": end, "n": TOP})).mappings().all()
        return [{"device_id": r["device_id"], "device": r["device"], "target": r["mount"],
                 "value": round(r["v"], 1) if r["v"] is not None else None} for r in rows]

    qos = (await db.execute(text("""
        SELECT coalesce(d.display_name, d.hostname, d.ip_address) AS device, p.source, p.probe_key,
               p.op_type, p.target, p.last_ok, p.last_values
        FROM qos_probes p JOIN devices d ON d.id = p.device_id
        WHERE p.source <> 'nms' AND (p.last_ok IS FALSE OR (p.last_values->>'loss_pct')::float > 0)
        ORDER BY (p.last_values->>'loss_pct')::float DESC NULLS LAST LIMIT :n"""),
        {"n": TOP})).mappings().all()

    # Changes: the audit trail, people only.
    from app.models.audit_event import AuditEvent
    ev = (await db.execute(select(AuditEvent.action, func.count()).where(
        AuditEvent.occurred_at >= start, AuditEvent.occurred_at < end,
        AuditEvent.actor_type == "user").group_by(AuditEvent.action))).all()
    changes = sorted(((a, n) for a, n in ev if a.startswith(CHANGE_PREFIXES)),
                     key=lambda x: -x[1])
    from app.api.routes.lifecycle import device_lifecycle_rows
    life = await device_lifecycle_rows(db, None)
    today = end.date()
    soon = [r for r in life if (r["end_of_sale"] and today <= r["end_of_sale"] <= today + timedelta(days=90))
            or (r["last_day_of_support"] and today <= r["last_day_of_support"] <= today + timedelta(days=90))]

    c["daily_overview"] = {
        "devices": devices["total"], "up": devices["up"], "down": devices["down"],
        "added": devices["added"], "alarms_raised": len(alarms),
        "alarms_open_now": sum(n for _, n in open_now),
        "uptime_pct": (c.get("uptime_panel") or {}).get("uptime_pct"),
        "past_end_of_support": sum(1 for r in life if r["status"] == "end_of_support"),
    }
    c["daily_availability"] = {"down_now": [dict(r) for r in (await db.execute(text("""
        SELECT id, coalesce(display_name, hostname, ip_address) AS device, ip_address, state_since,
               is_critical
        FROM devices WHERE status = 'down' AND NOT coalesce(is_hidden, false)
        ORDER BY is_critical DESC, state_since NULLS LAST LIMIT 50"""))).mappings()]}
    c["daily_alarms"] = {
        "by_severity": {s: by_sev.get(s, 0) for s in SEVERITIES},
        "open_now": {s: n for s, n in open_now},
        "top_devices": [{"device": d, "alarms": n} for d, n in by_dev.most_common(TOP)],
        "worst": [{"severity": a["severity"], "device": a["device"], "message": a["message"][:200],
                   "raised_at": a["triggered_at"], "cleared_at": a["resolved_at"],
                   "count": a["count"]} for a in worst],
    }
    c["daily_utilisation"] = {"cpu": await top("cpu_utilization"),
                              "memory": await top("memory_utilization"),
                              "storage": await top("storage_used_pct", "max"),
                              "wan_qos": [dict(r) for r in qos]}
    c["daily_changes"] = {"by_action": [{"action": a, "count": n} for a, n in changes[:40]],
                          "total": sum(n for _, n in changes)}
    c["daily_lifecycle"] = {"rows": (soon + [r for r in life if r["status"] == "end_of_support"])[:50],
                            "end_of_support": sum(1 for r in life if r["status"] == "end_of_support"),
                            "end_of_sale": sum(1 for r in life if r["status"] == "end_of_sale"),
                            "within_90_days": len(soon)}
    data.counts.update({"alarms": len(alarms), "devices": devices["total"]})


async def gather_estate_lifecycle(db, data, device_ids: set[int] | None) -> None:
    from app.api.routes.lifecycle import device_lifecycle_rows
    rows = await device_lifecycle_rows(db, device_ids)
    by = Counter(r["status"] for r in rows)
    data.content["estate_lifecycle"] = {"rows": rows[:2000], "by_status": dict(by),
                                        "truncated": len(rows) > 2000}


async def gather_device_hardware(db, data, device_id: int) -> None:
    from app.api.routes.telemetry import hardware_view
    data.content["device_hardware"] = await hardware_view(db, device_id)


def sheets(c: dict) -> list[tuple[str, list[str], list[list]]]:
    from app.reports.render import _fmt_dt

    def tz(v):
        return _fmt_dt(v) if isinstance(v, datetime) else v
    out = []
    if c.get("daily_overview"):
        out.append(("daily_overview", ["field", "value"], [[k, v] for k, v in c["daily_overview"].items()]))
    if c.get("daily_availability"):
        out.append(("daily_availability", ["device", "ip", "down_since", "critical"],
                    [[r["device"], r["ip_address"], tz(r["state_since"]), r["is_critical"]]
                     for r in c["daily_availability"]["down_now"]]))
    if c.get("daily_alarms"):
        a = c["daily_alarms"]
        out.append(("daily_alarms", ["severity", "device", "message", "raised_at", "cleared_at", "count"],
                    [[r["severity"], r["device"], r["message"], tz(r["raised_at"]), tz(r["cleared_at"]), r["count"]]
                     for r in a["worst"]] + [["total:" + s, "", "", "", "", n]
                                             for s, n in a["by_severity"].items()]))
    if c.get("daily_utilisation"):
        u = c["daily_utilisation"]
        out.append(("daily_utilisation", ["measure", "device", "target", "value"],
                    [[k, r["device"], r["target"], r["value"]] for k in ("cpu", "memory", "storage")
                     for r in u[k]]))
    if c.get("daily_changes"):
        out.append(("daily_changes", ["action", "count"],
                    [[r["action"], r["count"]] for r in c["daily_changes"]["by_action"]]))
    for key in ("daily_lifecycle", "estate_lifecycle"):
        if c.get(key):
            out.append((key, ["device", "ip", "model", "serial", "status", "end_of_sale",
                              "last_day_of_support", "replacement"],
                        [[r["device"], r["ip_address"], r["model"], r["serial_number"], r["status"],
                          r["end_of_sale"], r["last_day_of_support"], r["replacement"]]
                         for r in c[key]["rows"]]))
    if c.get("device_hardware"):
        h = c["device_hardware"]
        out.append(("device_hardware", ["index", "class", "name", "model", "serial", "hw_rev",
                                        "fw_rev", "sw_rev", "lifecycle", "end_of_sale",
                                        "last_day_of_support"],
                    [[i["ent_index"], i["class"], i["name"], i["model"], i["serial"], i["hw_rev"],
                      i["fw_rev"], i["sw_rev"], (i["lifecycle"] or {}).get("status"),
                      (i["lifecycle"] or {}).get("end_of_sale"),
                      (i["lifecycle"] or {}).get("last_day_of_support")] for i in h["components"]]))
    return out
