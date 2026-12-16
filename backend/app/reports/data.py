"""Gathering what goes in a report.

Every section is read once, here, and handed to the renderers as plain
dicts. The PDF, the CSV bundle and the workbook then describe the same
numbers by construction — three renderers each running their own queries
would eventually disagree, and a disagreement between two formats of the
same report is the kind of thing that destroys confidence in all of them.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import anchor as anchor_mod
from app.audit import verify as verify_mod
from app.models.audit_event import AuditEvent
from app.models.compliance import ComplianceFinding, ComplianceRun, ComplianceWaiver
from app.models.device import Device

log = logging.getLogger("nms.reports")

ALL_SECTIONS = (
    "summary",
    "compliance",
    "findings",
    "waivers",
    "activity",
    "privileged",
    "attestation",
    "devices",
)

# Sections belonging to the two device-estate report kinds. Kept separate
# from ALL_SECTIONS because offering "Findings by check" on a device export
# would produce an empty heading, and an empty heading in an issued
# document reads as "nothing found" rather than "not part of this report".
ESTATE_SECTIONS = (
    "estate_summary", "estate_device_uptime", "estate_availability",
    "estate_outages", "estate_link_sla", "estate_roster", "estate_devices", "attestation",
)
DEVICE_SECTIONS = (
    "device_identity", "device_monitoring", "device_software",
    "device_topology", "device_history", "attestation",
)

from app.reports import extra as _extra  # noqa: E402  (Phases 8-9)

ESTATE_SECTIONS = ESTATE_SECTIONS[:-1] + _extra.ESTATE_EXTRA + ESTATE_SECTIONS[-1:]
DEVICE_SECTIONS = DEVICE_SECTIONS[:-1] + _extra.DEVICE_EXTRA + DEVICE_SECTIONS[-1:]

SECTIONS_FOR_KIND = {
    "estate": ESTATE_SECTIONS,
    "device": DEVICE_SECTIONS,
    "daily_summary": _extra.DAILY_SECTIONS,
}

SECTION_TITLES = {
    "estate_summary": "Estate summary",
    "estate_device_uptime": "Uptime by device",
    "estate_availability": "Availability and uptime",
    "estate_outages": "Outage log",
    "estate_link_sla": "Link SLA: combined and per ISP",
    "estate_roster": "Device roster",
    "estate_devices": "Per-device detail",
    "device_identity": "Identity and reachability",
    "device_monitoring": "Monitoring and alerts",
    "device_software": "Installed software",
    "device_topology": "Topology",
    "device_history": "Change history",
    "summary": "Executive summary",
    "compliance": "Compliance posture",
    "findings": "Findings by check",
    "waivers": "Accepted risks",
    "activity": "Activity statistics",
    "privileged": "Privileged actions",
    "attestation": "Audit trail attestation",
    "devices": "Appendix: device roster",
    **_extra.TITLES,
}

# Actions whose every occurrence is listed in full rather than counted.
# These are the ones an auditor reads line by line.
PRIVILEGED_ACTIONS = (
    "credential.create", "credential.update", "credential.delete",
    "credential.devices.assign",
    "user.create", "user.update", "user.delete",
    "auth.login.failed", "auth.login.denied", "auth.access.denied",
    "ssh.session.open", "ssh.session.failed", "ssh.session.denied",
    "compliance.waiver.create", "compliance.waiver.revoke",
    "audit.export", "poller.stop",
)

@dataclass
class ReportData:
    title: str
    kind: str
    generated_at: datetime
    generated_by: str
    period_start: datetime | None
    period_end: datetime | None
    sections: list[str]
    content: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    attestation: dict = field(default_factory=dict)
    run: ComplianceRun | None = None


def _window(stmt, start, end):
    if start is not None:
        stmt = stmt.where(AuditEvent.occurred_at >= start)
    if end is not None:
        stmt = stmt.where(AuditEvent.occurred_at <= end)
    return stmt


async def gather(
    db: AsyncSession, *, kind: str, title: str, generated_by: str,
    period_start, period_end, sections: list[str], run_id: int | None = None,
    params: dict | None = None,
) -> ReportData:
    now = datetime.now(timezone.utc)
    data = ReportData(
        title=title, kind=kind, generated_at=now, generated_by=generated_by,
        period_start=period_start, period_end=period_end, sections=list(sections),
    )
    params = params or {}

    # The estate kinds describe the inventory rather than the trail, so they
    # share only the attestation. Gathered separately, then dropped into the
    # same attestation path below.
    if kind == "estate":
        await _gather_estate(db, data, params)
        if "estate_lifecycle" in data.sections:
            ids = data.content.get("_estate_device_ids")
            await _extra.gather_estate_lifecycle(db, data, ids)
    elif kind == "device":
        await _gather_device(db, data, params)
        if "device_hardware" in data.sections:
            await _extra.gather_device_hardware(db, data, int(params.get("device_id")))
    elif kind == "daily_summary":
        await _extra.gather_daily(db, data, params, _gather_uptime_panel)
    else:
        # The uptime page leads every trail report, not only the estate
        # kind. Someone who asks for the compliance pack and opens it to
        # page two should find the same headline as someone who asked for
        # the inventory.
        await _gather_uptime_panel(db, data, params)

    want_compliance = kind in ("compliance", "combined")
    want_activity = kind in ("activity", "combined")

    # ── the compliance run this report describes ──
    run = None
    if want_compliance:
        stmt = select(ComplianceRun).where(ComplianceRun.finished_at.isnot(None))
        if run_id is not None:
            stmt = stmt.where(ComplianceRun.id == run_id)
        run = (
            await db.execute(stmt.order_by(ComplianceRun.id.desc()).limit(1))
        ).scalar_one_or_none()
        data.run = run

    if want_compliance and run is not None:
        findings = (
            await db.execute(
                select(ComplianceFinding).where(ComplianceFinding.run_id == run.id)
            )
        ).scalars().all()

        by_check: dict[str, dict] = {}
        severity_counts: dict[str, int] = {}
        for f in findings:
            group = by_check.setdefault(f.check_id, {
                "check_id": f.check_id, "title": f.title, "severity": f.severity,
                "expected": f.expected, "tags": list(f.tags or []),
                "status": "pass", "rows": [],
            })
            rank = {"error": 0, "fail": 1, "warn": 2, "waived": 3, "skip": 4, "pass": 5}
            if rank.get(f.status, 9) < rank.get(group["status"], 9):
                group["status"] = f.status
            if f.status in ("fail", "warn", "error", "waived"):
                group["rows"].append({
                    "status": f.status,
                    "object": f.object_label or f.object_id or "—",
                    "object_type": f.object_type,
                    "message": f.message or "",
                    "observed": f.observed or {},
                    "waiver_id": f.waiver_id,
                    "first_seen_run_id": f.first_seen_run_id,
                })
                if f.status != "waived":
                    severity_counts[f.severity] = severity_counts.get(f.severity, 0) + 1

        order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
        srank = {"error": 0, "fail": 1, "warn": 2, "waived": 3, "skip": 4, "pass": 5}
        data.content["compliance"] = {
            "run": {
                "id": run.id,
                "started_at": run.started_at,
                "checks_version": run.checks_version,
                "devices": run.devices_evaluated,
                "checks": run.checks_evaluated,
                "failing": run.checks_failing,
                "warning": run.checks_warning,
                "waived": run.checks_waived,
                "passing": run.checks_passing,
                "errors": run.count_error,
                "trigger": run.trigger,
                "actor": run.actor_name,
            },
            "severity_counts": severity_counts,
            "checks": sorted(
                by_check.values(),
                key=lambda g: (srank.get(g["status"], 9),
                               order.get(g["severity"], 9), g["check_id"]),
            ),
        }
        data.counts["findings"] = len(findings)

        waivers = (
            await db.execute(
                select(ComplianceWaiver).order_by(ComplianceWaiver.id)
            )
        ).scalars().all()
        data.content["waivers"] = [
            {
                "id": w.id, "check_id": w.check_id,
                "scope": w.object_label or "every object this check reports",
                "reason": w.reason, "approved_by": w.approved_by,
                "approved_at": w.approved_at, "expires_at": w.expires_at,
                "revoked_at": w.revoked_at, "revoked_by": w.revoked_by,
                "revoke_reason": w.revoke_reason,
                "state": ("revoked" if w.revoked_at else
                          "expired" if (w.expires_at and w.expires_at <= now)
                          else "active"),
            }
            for w in waivers
        ]
        data.counts["waivers"] = len(waivers)

    # ── activity ──
    if want_activity:
        total = (
            await db.execute(
                _window(select(func.count()).select_from(AuditEvent),
                        period_start, period_end)
            )
        ).scalar_one()
        data.counts["events"] = total

        by_action = (
            await db.execute(
                _window(
                    select(AuditEvent.action, AuditEvent.outcome, func.count())
                    .group_by(AuditEvent.action, AuditEvent.outcome),
                    period_start, period_end,
                ).order_by(func.count().desc())
            )
        ).all()
        by_actor = (
            await db.execute(
                _window(
                    select(AuditEvent.actor_name, AuditEvent.actor_type,
                           func.count(), func.max(AuditEvent.occurred_at))
                    .group_by(AuditEvent.actor_name, AuditEvent.actor_type),
                    period_start, period_end,
                ).order_by(func.count().desc())
            )
        ).all()
        failures = (
            await db.execute(
                _window(
                    select(func.count()).select_from(AuditEvent)
                    .where(AuditEvent.outcome != "success"),
                    period_start, period_end,
                )
            )
        ).scalar_one()

        data.content["activity"] = {
            "total": total,
            "failures": failures,
            "by_action": [
                {"action": a, "outcome": o, "count": c} for a, o, c in by_action
            ],
            "by_actor": [
                {"actor": a, "type": t, "count": c, "last_seen": last}
                for a, t, c, last in by_actor
            ],
        }

        privileged = (
            await db.execute(
                _window(
                    select(AuditEvent).where(AuditEvent.action.in_(PRIVILEGED_ACTIONS)),
                    period_start, period_end,
                ).order_by(AuditEvent.seq.desc()).limit(2000)
            )
        ).scalars().all()
        data.content["privileged"] = [_event_row(e) for e in privileged]
        data.counts["privileged"] = len(privileged)

    # ── attestation: always included, whatever sections were asked for ──
    head = await verify_mod.chain_head(db)
    verification = await verify_mod.verify_chain(db)
    anchors = await anchor_mod.check_anchors(db)
    data.attestation = {
        "event_count": head["event_count"],
        "head_seq": head["head_seq"],
        "head_hash": head["head_hash"],
        "verified": verification.ok,
        "events_checked": verification.events_checked,
        "first_break_seq": verification.first_break_seq,
        "first_break_reason": verification.first_break_reason,
        "proves": (
            "Every row present in the audit trail is unmodified and in its "
            "original order, with nothing removed from or inserted into the "
            "middle of the chain."
        ),
        "does_not_prove": (
            "That no rows are missing from the end of the trail. A truncated "
            "chain still verifies. The anchors below are what address that."
        ),
        "anchors": anchors,
    }
    data.content["attestation"] = data.attestation

    # ── device roster (appendix of a compliance/activity report) ──
    if "devices" in sections:
        devices = (
            await db.execute(select(Device).order_by(Device.ip_address))
        ).scalars().all()
        data.content["devices"] = [
            {
                "ip": d.ip_address, "hostname": d.display_name or d.hostname or "—",
                "type": d.device_type or "—", "vendor": d.vendor or "—",
                "location": d.location or "—", "status": d.status,
                "snmp": d.snmp_status, "os": d.os_info or "—",
            }
            for d in devices
        ]
        data.counts["devices"] = len(devices)

    return data


def _event_row(e: AuditEvent) -> dict:
    return {
        "seq": e.seq,
        "occurred_at": e.occurred_at,
        "actor": e.actor_name,
        "actor_type": e.actor_type,
        "source_ip": e.source_ip or "—",
        "action": e.action,
        "object": e.object_label or e.object_id or "—",
        "outcome": e.outcome,
        "detail": e.detail or {},
    }


# ── the device estate ───────────────────────────────────────────────────────
#
# Both gatherers call the same builders the Devices tab calls. A report that
# ran its own version of those queries would drift from the screen it claims
# to reproduce, and the drift would be discovered by whoever is comparing
# them in a review.
#
# Neither gatherer scores anything. Gaps are counted, because a count of
# what is on file is a measurement; a grade over it would be a judgement
# invented in a document, with no policy version behind it to cite.

# How many roster rows an estate export will carry. Above this the document
# states the cap and the true total rather than silently stopping, which is
# the same rule the CSV export of the trail follows.
MAX_ESTATE_ROWS = 20_000

# The per-device detail section writes a block per device. At 763 devices a
# PDF of every one is unreadable and slow to render, so the section leads
# with the devices a reader needs -- anything unreachable, flapping, or
# alerting -- and says how many it left out. The full list is always in the
# roster, and CSV/XLSX exports are not capped the same way.
MAX_DEVICE_BLOCKS = 120

# How far back availability is measured when the caller does not say.
DEFAULT_AVAILABILITY_DAYS = 7

GAP_FIELDS = (
    ("hostname", "No hostname"),
    ("vendor", "No vendor"),
    ("model", "No model"),
    ("os_info", "No operating system"),
    ("device_type", "No device type"),
    ("location", "No location"),
)


def _describe_filters(params: dict) -> list[dict]:
    """The filters in words, for the document to state what it covers."""
    labels = {
        "q": "Search", "status": "Reachability", "snmp_status": "SNMP",
        "device_type": "Device type", "vendor": "Vendor",
        "location": "Location", "missing": "Not recorded",
        "with_alerts": "Alerts", "group_name": "Group",
    }
    out = []
    for key, label in labels.items():
        value = params.get(key)
        if value in (None, "", False) and not (key == "with_alerts" and value is False):
            continue
        if key == "with_alerts":
            value = "with open alerts" if value else "without open alerts"
        elif value == "untagged":
            value = "not recorded"
        out.append({"filter": label, "value": str(value)})
    return out


async def _gather_estate(db: AsyncSession, data: ReportData, params: dict) -> None:
    from app.api.routes.device_audit import RosterFilters, build_roster

    f = RosterFilters(
        q=params.get("q") or None,
        status=params.get("status") or None,
        snmp_status=params.get("snmp_status") or None,
        device_type=params.get("device_type") or None,
        vendor=params.get("vendor") or None,
        location=params.get("location") or None,
        missing=params.get("missing") or None,
        with_alerts=params.get("with_alerts"),
        group_id=params.get("group_id"),
        sort=params.get("sort") or "ip_address",
        order=params.get("order") or "asc",
        limit=1, offset=0,
    )
    # One call to learn the size, then one to fetch the page. `limit` on the
    # roster is capped for the API; a report is allowed a larger page, but
    # not an unbounded one.
    head = await build_roster(db, f)
    f.limit = min(max(head.total, 1), MAX_ESTATE_ROWS)
    page = await build_roster(db, f)
    # The lifecycle section (Task 8.4) covers the same filtered devices.
    data.content["_estate_device_ids"] = {d.id for d in page.devices}

    rows = [
        {
            "ip": d.ip_address, "hostname": d.display_name or d.hostname, "vendor": d.vendor,
            "model": d.model, "os": d.os_info, "type": d.device_type,
            "location": d.location, "status": d.status, "snmp": d.snmp_status,
            "state_since": d.state_since,
            "open_alerts": d.open_alerts,
            "worst_severity": d.worst_open_severity,
            "software_count": d.software_count, "link_count": d.link_count,
            "last_metric_at": d.last_metric_at,
            "first_seen": d.first_seen, "last_changed": d.last_changed,
        }
        for d in page.devices
    ]

    filters = _describe_filters(params)
    gaps = []
    for field_name, label in GAP_FIELDS:
        probe = RosterFilters(
            q=f.q, status=f.status, snmp_status=f.snmp_status,
            device_type=f.device_type, vendor=f.vendor, location=f.location,
            missing=field_name, with_alerts=f.with_alerts, limit=1,
        )
        n = (await build_roster(db, probe)).total
        gaps.append({
            "field": label, "missing": n,
            "of": page.total,
            "recorded": page.total - n,
        })

    data.content["estate_summary"] = {
        "total_on_record": page.total_unfiltered,
        "in_this_report": page.total,
        "filtered": bool(filters),
        "filters": filters,
        "truncated": page.total > len(rows),
        "rows_included": len(rows),
        "gaps": gaps,
        # Said plainly in the document, not only in the UI.
        "note": (
            "A blank field means no value has ever been recorded for it. "
            "This report states what is on file and does not score it; "
            "judgements against policy are made by the compliance engine "
            "and are recorded against a run and a policy version."
        ),
    }
    data.content["estate_roster"] = rows
    data.counts["devices"] = page.total
    data.counts["devices_listed"] = len(rows)

    await _gather_estate_availability(db, data, params, page.devices)


async def _availability_window(db, data: ReportData, params: dict):
    """The period the availability figures cover, and where it came from.

    The window follows the period the report was asked for. Before the
    trend table existed this always defaulted to a week, which read as a
    harmless inconsistency; a ninety-day report whose availability section
    silently covers seven days and then plots a trend over them is a
    document that misleads about its own scope.

    It is then clipped to the start of the transition log. Without that
    clip the section reports "63.7% mean availability over 7 days" from
    ten minutes of evidence -- each number correct and the headline not.
    """
    end = data.period_end or datetime.now(timezone.utc)
    if params.get("availability_days"):
        days = int(params["availability_days"])
    elif data.period_start:
        days = max((end - data.period_start).days, 1)
    else:
        days = DEFAULT_AVAILABILITY_DAYS
    start = end - timedelta(days=days)

    recording_since = (await db.execute(
        text("SELECT min(changed_at) AS t FROM device_state_changes")
    )).scalar_one_or_none()
    if recording_since and recording_since > start:
        start = recording_since
    return days, start, end, recording_since


async def _gather_uptime_panel(
    db, data: ReportData, params: dict,
    start=None, end=None, days=None, recording_since=None,
    per_device=None, trend=None, device_ids=None, single_device=False,
) -> None:
    """The headline uptime figure, on its own page at the front.

    The classical availability calculation, stated with its own arithmetic
    on the page so a reader can check it rather than take it:

        Uptime % = (Total Time - Downtime) / Total Time x 100

    Total Time is device-seconds, not wall-clock: a hundred devices
    watched for an hour is a hundred device-hours, which is the only
    denominator under which one device down all day and a hundred devices
    down for a minute do not produce the same number. Time the poller was
    not running is in neither term -- counting it as uptime would be
    inventing evidence, and counting it as downtime would report an
    estate-wide outage every time this service is upgraded.

    Gathered for every report kind, because this is the figure the document
    is opened for and it should not depend on which scope the person
    happened to pick.

    `device_ids` is the set the report actually covers. Without it a
    filtered export -- twelve servers, say -- printed the whole estate's
    figure under a heading that named twelve devices, so every report came
    out with the same headline no matter what it was filtered to.
    """
    from app.availability import availability_trend, device_availability

    if start is None:
        days, start, end, recording_since = await _availability_window(db, data, params)
    if per_device is None:
        per_device = await device_availability(db, start, end, device_ids)
    if trend is None:
        trend = await availability_trend(db, start, end, device_ids=device_ids)

    stats = {k: v for k, v in per_device.items() if k != "_window"}
    measured = [v for v in stats.values() if v["evidence"]]
    up = sum(v["up_seconds"] for v in measured)
    down = sum(v["down_seconds"] for v in measured)
    total = up + down

    # What the figure is made of.
    #
    # A single estate number reads as a catastrophe when the estate is
    # mostly desks: a workstation switched off at 18:00 and back on at
    # 09:00 is recorded as fifteen hours unreachable, and a few hundred of
    # them will hold any estate mean near 40% however healthy the
    # infrastructure is. Breaking the same measurement down by what the
    # device is turns a figure that looks wrong into one that can be read,
    # without changing what it claims.
    scope_sql = "WHERE id = ANY(:ids)" if device_ids else ""
    meta = {
        r["id"]: r
        for r in (await db.execute(
            text(f"SELECT id, device_type, snmp_status FROM devices {scope_sql}"),
            {"ids": device_ids} if device_ids else {},
        )).mappings()
    }

    def _rollup(pred) -> dict | None:
        rows = [v for i, v in stats.items() if v["evidence"] and pred(meta.get(i) or {})]
        if not rows:
            return None
        u = sum(v["up_seconds"] for v in rows)
        d = sum(v["down_seconds"] for v in rows)
        t = u + d
        return {
            "devices": len(rows), "up_seconds": u, "down_seconds": d,
            "uptime_pct": round(u / t * 100, 3) if t > 0 else None,
        }

    # A one-device report is the breakdown already: splitting the same
    # seconds into an SNMP row and a type row would only repeat the headline.
    composition = []
    if not single_device:
        monitored = _rollup(lambda m: m.get("snmp_status") == "on")
        if monitored:
            composition.append(dict(monitored, label="Monitored over SNMP", kind="snmp"))
        for t in sorted({(m.get("device_type") or "") for m in meta.values()}):
            group = _rollup(lambda m, t=t: (m.get("device_type") or "") == t)
            if group:
                composition.append(dict(
                    group, kind="type",
                    label=(t or "Not categorised").replace("_", " ").capitalize(),
                ))
        composition.sort(key=lambda g: (g["kind"] != "snmp", -g["devices"]))

    data.content["uptime_panel"] = {
        "composition": composition,
        "composition_note": None if single_device else (
            "The same measurement, split by what the device is. A "
            "workstation switched off overnight is recorded as "
            "unreachable for those hours, so an estate counted address by "
            "address reads far lower than the infrastructure in it. "
            "Export a filtered estate to report on one group alone: every "
            "figure in this document then covers only the devices that "
            "match."
        ),
        "window_start": start,
        "window_end": end,
        "window_days": days,
        "measured_seconds": (end - start).total_seconds(),
        "recording_since": recording_since,
        "window_clipped": bool(
            recording_since and recording_since > (end - timedelta(days=days or 0))
        ),
        "devices_measured": len(measured),
        "devices_without_evidence": len(stats) - len(measured),
        # The three terms of the formula, in the one unit they are
        # calculated in. The template prints them in hours as well, but
        # the arithmetic on the page has to be checkable as written.
        "total_seconds": total,
        "downtime_seconds": down,
        "available_seconds": up,
        "uptime_pct": round(up / total * 100, 4) if total > 0 else None,
        "downtime_pct": round(down / total * 100, 4) if total > 0 else None,
        "trend": trend,
        "note": (
            "Total Time counts every device for as long as it was "
            "watched, so it is device-hours rather than wall-clock: a "
            "hundred devices watched for an hour is a hundred "
            "device-hours. Periods when the poller was not running are "
            "excluded from both Total Time and Downtime rather than "
            "counted as downtime, and a device with no recorded state "
            "change in the period contributes to neither term rather "
            "than being counted as having been up."
        ),
    }


async def _gather_estate_availability(db, data, params: dict, devices) -> None:
    """Availability, outages and the per-device detail blocks.

    Everything here rests on `device_state_changes`, which only began
    recording when the feature was deployed. Devices with no transition in
    the window are reported as having no evidence rather than as fully
    available -- a report that silently treats absence of data as uptime is
    worse than one that omits the number.
    """
    from app.availability import (
        availability_trend, device_availability, estate_availability,
        outage_log, reliability, reported_uptime,
    )

    days, start, end, recording_since = await _availability_window(db, data, params)

    # Everything below is scoped to the devices this report covers. A
    # filtered export used to compute the estate and then show only the
    # matching rows, so its mean availability, outage totals and MTTR all
    # described devices the document did not contain.
    device_ids = [d.id for d in devices]

    rollup = await estate_availability(db, start, end, device_ids)
    per_device = await device_availability(db, start, end, device_ids)
    window = per_device.pop("_window")
    outages = await outage_log(db, start, end, device_ids, limit=400)

    # The reliability figures reuse the per-device pass rather than making
    # their own: two passes over the transition log could disagree, and a
    # report whose MTTR contradicts its own downtime total is worthless.
    reliab = await reliability(
        db, start, end, per_device=per_device, device_ids=device_ids)
    trend = await availability_trend(db, start, end, device_ids=device_ids)
    reported = await reported_uptime(db, start, end, device_ids)

    await _gather_uptime_panel(
        db, data, params, start=start, end=end, days=days,
        recording_since=recording_since, per_device=per_device, trend=trend,
        device_ids=device_ids,
    )

    by_id = {d.id: d for d in devices}

    def name_of(dev_id: int) -> tuple[str, str]:
        d = by_id.get(dev_id)
        if not d:
            return (str(dev_id), "")
        return ((d.display_name or d.hostname or "").strip() or d.ip_address, d.ip_address)

    # Worst first: a reader opens this section to find what broke.
    ranked = sorted(
        ((dev_id, v) for dev_id, v in per_device.items()
         if v["evidence"] and dev_id in by_id),
        key=lambda kv: (kv[1]["availability_pct"], -kv[1]["down_seconds"]),
    )

    measured_seconds = (end - start).total_seconds()
    data.content["estate_availability"] = {
        "window_days": days,
        "window_start": start,
        "window_end": end,
        "recording_since": recording_since,
        "measured_seconds": measured_seconds,
        # True when the log is younger than the window asked for, which is
        # the normal state for a while after this feature was deployed.
        "window_clipped": bool(
            recording_since and measured_seconds < days * 86400 - 60
        ),
        "observed_seconds": window["observed_seconds"],
        "total_seconds": window["total_seconds"],
        "unobserved_seconds": window["total_seconds"] - window["observed_seconds"],
        "gaps": [
            {"from": g["from"], "to": g["to"], "seconds": g["seconds"]}
            for g in window["gaps"]
        ],
        "devices_with_evidence": rollup["devices_with_evidence"],
        "devices_without_evidence": rollup["devices_without_evidence"],
        "mean_availability_pct": rollup["mean_availability_pct"],
        "total_outages": rollup["total_outages"],
        "total_down_seconds": rollup["total_down_seconds"],
        "fully_available": rollup["fully_available"],
        "worst": [
            {
                "name": name_of(dev_id)[0], "ip": name_of(dev_id)[1],
                "availability_pct": v["availability_pct"],
                "down_seconds": v["down_seconds"],
                "outages": v["outages"],
                "longest_outage_seconds": v["longest_outage_seconds"],
            }
            for dev_id, v in ranked[:25]
        ],
        "note": (
            "Availability is measured only over periods when the poller was "
            "running. Time the poller was not observing is excluded from "
            "both the numerator and the denominator, and listed above as "
            "unobserved. Devices with no recorded state change in the window "
            "are reported as having no evidence, not as fully available. "
            "State changes have only been recorded since the date shown "
            "above; nothing before it can be reconstructed, so the measured "
            "period may be shorter than the period requested."
        ),
        "reliability": reliab,
        "trend": trend,
        "reported_uptime": reported,
        # Spelled out because a mean time is only checkable if the reader
        # knows what was divided by what.
        "reliability_note": (
            "MTTF is time spent up divided by the number of failures; MTTR "
            "is recovery time divided by the number of failures repaired; "
            "MTBF is their sum; and the derived availability is MTTF/MTBF. "
            "A failure is a transition into down recorded inside the "
            "window, so a device already down when it opened is not "
            "counted as having failed during it, and an outage still open "
            "has no repair time and is excluded from MTTR. MTTR alone is "
            "wall-clock, because restoring a service does not pause while "
            "the poller is restarting. The derived availability weights "
            "each device by how long it was observed; the mean above "
            "weights each device equally, so the two figures differ."
        ),
        "trend_note": (
            "Each period is measured independently over the same rules as "
            "the window as a whole. An outage spanning a period boundary "
            "is counted once in each period it touches, so the outage "
            "column sums to more than the total above when that happens."
        ),
        "reported_uptime_note": (
            "Reported by the devices themselves over SNMP, and a different "
            "measurement from everything above: ours says how long we "
            "observed a device reachable, theirs says how long the host "
            "has been running. A host that reboots between two polls is "
            "back before we see it down, so it appears here as a boot time "
            "inside the window with no matching outage. Devices that do "
            "not answer SNMP cannot report it at all. One caveat on the "
            "reboot list: the SNMP counter is 32-bit and restarts of its "
            "own accord every 497 days, and a device that wrapped during "
            "the window is indistinguishable here from one that rebooted. "
            "Check such an entry against the outage log before acting on "
            "it."
        ),
    }

    # ── per device ──
    #
    # Every device in the report, not only the worst of them, with the
    # three terms of the uptime calculation beside the result so each row
    # can be checked the same way the estate figure on page two can.
    #
    # Two uptimes per row, and they answer different questions. Measured
    # is ours: the formula applied to what we recorded, available for any
    # device with a transition in the window. Reported is the device's
    # own, from SNMP, which survives our outages and catches a reboot
    # that finished between two polls -- but only the devices running an
    # agent can answer it, so that column is empty for most of an estate.
    seen = reported.get("by_device") or {}
    rows_uptime = []
    for dev in devices:
        v = per_device.get(dev.id)
        agent = seen.get(dev.id)
        rows_uptime.append({
            "name": (dev.display_name or dev.hostname or "").strip() or dev.ip_address,
            "ip": dev.ip_address,
            "evidence": bool(v and v["evidence"]),
            "uptime_pct": v["availability_pct"] if v else None,
            "measured_seconds": v["observed_seconds"] if v else 0.0,
            "down_seconds": v["down_seconds"] if v else 0.0,
            "up_seconds": v["up_seconds"] if v else 0.0,
            "outages": v["outages"] if v else 0,
            "reported_uptime_seconds": agent["uptime_seconds"] if agent else None,
            "reported_booted_at": agent["booted_at"] if agent else None,
            "near_counter_wrap": bool(agent and agent["near_counter_wrap"]),
        })

    # Worst first, and the devices we cannot speak for last rather than
    # sorted in among the healthy ones as if they were perfect.
    rows_uptime.sort(key=lambda r: (
        r["uptime_pct"] is None,
        r["uptime_pct"] if r["uptime_pct"] is not None else 0,
        -r["down_seconds"],
    ))

    data.content["estate_device_uptime"] = {
        "rows": rows_uptime,
        "window_start": start,
        "window_end": end,
        "with_evidence": sum(1 for r in rows_uptime if r["evidence"]),
        "without_evidence": sum(1 for r in rows_uptime if not r["evidence"]),
        "reporting_agent_uptime": sum(
            1 for r in rows_uptime if r["reported_uptime_seconds"] is not None
        ),
        "note": (
            "Measured uptime is (Total Time - Downtime) / Total Time x 100 "
            "applied to each device over the period above, with Total Time "
            "being the time that device was actually watched. Reported "
            "uptime is what the device itself says over SNMP, which is its "
            "real time since boot and survives our own outages; a device "
            "with no SNMP agent cannot answer it and the column is left "
            "blank rather than filled in from our figure. A device with no "
            "recorded state change in the period is listed with no measured "
            "uptime rather than as having been up throughout."
        ),
    }

    data.content["estate_outages"] = [
        {
            "name": o["name"], "ip": o["ip_address"],
            "went_down": o["went_down"], "recovered": o["recovered"],
            "seconds": o["seconds"], "ongoing": o["ongoing"],
        }
        for o in outages
    ]

    if "estate_link_sla" in data.sections:
        try:
            data.content["estate_link_sla"] = await _gather_link_sla(
                db, start, end, set(device_ids))
        except Exception:
            log.exception("link SLA section failed")
            data.content["estate_link_sla"] = {"groups": [], "error": True}

    # ── Per-device detail ────────────────────────────────────────────────
    # Ordered by what a reader needs to act on, not by IP.
    def priority(d) -> tuple:
        v = per_device.get(d.id) or {}
        return (
            0 if d.status != "up" else 1,
            0 if (d.open_alerts or 0) > 0 else 1,
            v.get("availability_pct") if v.get("availability_pct") is not None else 101,
            d.ip_address,
        )

    ordered = sorted(devices, key=priority)
    blocks = []
    for d in ordered[:MAX_DEVICE_BLOCKS]:
        v = per_device.get(d.id) or {}
        blocks.append({
            "ip": d.ip_address,
            "hostname": d.display_name or d.hostname,
            "vendor": d.vendor,
            "model": d.model,
            "os": d.os_info,
            "type": d.device_type,
            "location": d.location,
            "status": d.status,
            "snmp": d.snmp_status,
            "state_since": getattr(d, "state_since", None),
            "open_alerts": d.open_alerts,
            "worst_severity": d.worst_open_severity,
            "software_count": d.software_count,
            "link_count": d.link_count,
            "last_metric_at": d.last_metric_at,
            "first_seen": d.first_seen,
            "last_changed": d.last_changed,
            "availability_pct": v.get("availability_pct"),
            "down_seconds": v.get("down_seconds"),
            "outages": v.get("outages"),
            "longest_outage_seconds": v.get("longest_outage_seconds"),
            "evidence": v.get("evidence", False),
        })

    data.content["estate_devices"] = {
        "blocks": blocks,
        "included": len(blocks),
        "of": len(devices),
        "truncated": len(devices) > len(blocks),
        "order": (
            "Unreachable devices first, then devices with open alerts, then "
            "by availability ascending. Every device appears in the roster; "
            "this section details the first "
            f"{MAX_DEVICE_BLOCKS} by that ordering."
        ),
    }


async def _gather_link_sla(db, start, end, device_ids: set[int]) -> dict:
    """Primary/secondary link groups (Task 3.3): the combined downtime the
    site had no link at all (internal), and each circuit's own downtime
    against its ISP's SLA. Only groups whose every member is in the report."""
    from app.models.sla import LinkGroup
    from app.sla.links import group_figures

    groups = (await db.execute(select(LinkGroup).order_by(LinkGroup.name))).scalars().all()
    names = {d.id: d for d in (await db.execute(select(Device))).scalars().all()}
    out = []
    for g in groups:
        members = list(g.members)
        if not members or not {m.device_id for m in members} <= device_ids:
            continue
        fig = await group_figures(db, g, start, end)
        comb = fig.get("combined") or {}

        def met(pct, target):
            if target is None or pct is None:
                return None
            return pct >= target

        rows = []
        for m in members:
            f = fig["members"].get(m.id) or {}
            d = names.get(m.device_id)
            rows.append({
                "role": m.role, "isp": m.isp_name, "circuit": m.circuit_id,
                "device": d.label if d else f"#{m.device_id}",
                "ip": d.ip_address if d else "", "interface": m.interface,
                "availability_pct": f.get("availability_pct"),
                "down_seconds": f.get("down_seconds", 0.0),
                "outages": f.get("outages", 0),
                "longest_outage_seconds": f.get("longest_outage_seconds", 0.0),
                "maintenance_seconds": f.get("maintenance_seconds", 0.0),
                "target_pct": m.target_pct,
                "met": met(f.get("availability_pct"), m.target_pct),
            })
        out.append({
            "name": g.name, "site": g.site,
            "combined_availability_pct": comb.get("availability_pct"),
            "combined_down_seconds": comb.get("down_seconds", 0.0),
            "combined_outages": comb.get("outages", 0),
            "combined_longest_seconds": comb.get("longest_outage_seconds", 0.0),
            "combined_target_pct": g.combined_target_pct,
            "combined_met": met(comb.get("availability_pct"), g.combined_target_pct),
            "combined_outage_log": (comb.get("outage_log") or [])[-50:],
            "members": rows,
        })
    return {
        "groups": out,
        "note": (
            "Combined downtime counts only the time every link of a group was "
            "down at once -- the site had no connectivity. Per-link downtime is "
            "each circuit on its own, the figure an ISP's SLA is assessed on. A "
            "link is down when its interface reports down or its device is "
            "unreachable. Unobserved time and maintenance windows are excluded."
        ),
    }


async def _gather_device(db: AsyncSession, data: ReportData, params: dict) -> None:
    from app.api.routes.device_audit import build_dossier
    from app.models.audit_event import AuditEvent as _Event

    device_id = int(params.get("device_id"))
    # The same headline every other kind leads with, scoped to this device.
    await _gather_uptime_panel(db, data, params, device_ids=[device_id], single_device=True)

    # Reports are admin/auditor only, and both have full read of the trail,
    # so the whole history belongs in the document. The permission decision
    # is made at the route; this states which way it went.
    d = await build_dossier(db, device_id, all_history=True)

    i = d.identity
    data.content["device_identity"] = {
        "id": i.id, "ip": i.ip_address, "hostname": i.hostname, "display_name": i.display_name,
        "vendor": i.vendor, "model": i.model, "os": i.os_info,
        "type": i.device_type, "location": i.location,
        "status": i.status, "snmp": i.snmp_status,
        "first_seen": i.first_seen, "last_changed": i.last_changed,
        "fields_recorded": i.fields_recorded,
        "fields_tracked": i.fields_tracked,
    }

    m = d.monitoring
    data.content["device_monitoring"] = {
        "polled": m.polled,
        "window_hours": m.window_hours,
        "last_metric_at": m.last_metric_at,
        "series_total": m.series_total,
        "metrics": [
            {
                "metric": s.metric_name, "series": s.series,
                "last_at": s.last_at,
                # Absent for a multi-series metric by design: see the
                # dossier endpoint. The document says so rather than
                # leaving an unexplained blank.
                "last_value": s.last_value,
                "value_note": (
                    "" if s.series == 1
                    else f"{s.series} series under this name — no single value"
                ),
            }
            for s in m.metrics
        ],
        "open_alerts": m.open_alerts, "open_critical": m.open_critical,
        "open_warning": m.open_warning, "resolved_alerts": m.resolved_alerts,
        "worst_open_severity": m.worst_open_severity,
        "oldest_open_hours": m.oldest_open_hours,
        "alerts": [
            {
                "id": a.id, "severity": a.severity, "message": a.message,
                "triggered_at": a.triggered_at, "resolved_at": a.resolved_at,
                "age_hours": a.age_hours,
                "state": a.state, "suppressed_by": a.suppressed_by,
            }
            for a in m.alerts
        ],
        "alerts_truncated": m.alerts_truncated,
    }

    data.content["device_software"] = {
        "count": d.software.count,
        "last_discovered_at": d.software.last_discovered_at,
        "truncated": d.software.truncated,
        "entries": [
            {"name": e.software_name, "discovered_at": e.discovered_at}
            for e in d.software.entries
        ],
    }

    data.content["device_topology"] = {
        "link_count": d.topology.link_count,
        "truncated": d.topology.truncated,
        "neighbours": [
            {
                "ip": n.ip_address, "hostname": n.hostname,
                "local_interface": n.local_interface,
                "remote_interface": n.remote_interface,
                "link_type": n.link_type, "direction": n.direction,
            }
            for n in d.topology.neighbours
        ],
    }

    events = (await db.execute(
        select(_Event)
        .where(_Event.object_type == "device",
               _Event.object_id == str(device_id))
        .order_by(_Event.seq.desc())
        .limit(500)
    )).scalars().all()
    data.content["device_history"] = {
        "count": d.history_count,
        "predates_trail": d.history_predates_trail,
        "events": [_event_row(e) for e in events],
    }

    data.counts["device_id"] = device_id
    data.counts["history_events"] = d.history_count
    data.counts["software"] = d.software.count
    data.counts["links"] = d.topology.link_count
