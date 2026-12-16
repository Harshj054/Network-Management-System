"""Report schedules (Task 9.2, RFP #25 / #24): when they run, what period
they cover, and running one: generate through the normal report engine
(`service.generate`, so a scheduled report is an ordinary issued report with
its checksum and attestation) and copy the file to the delivery target.

All times are IST.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select

log = logging.getLogger("nms.reports.schedule")
IST = ZoneInfo("Asia/Kolkata")
SCHEDULABLE_KINDS = ("daily_summary", "estate", "combined", "activity", "compliance")
PERIODS = ("previous_day", "last_24h", "previous_week", "last_7d", "previous_month", "last_30d")
BACKEND_ROOT = Path(__file__).resolve().parents[2]


# ── cron ──

def _field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty cron field")
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = int(s)
            if step < 1:
                raise ValueError("cron step must be positive")
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
            if step > 1:
                b = hi
        if a < lo or b > hi or a > b:
            raise ValueError(f"cron value out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: str) -> tuple[set, set, set, set, set, bool, bool]:
    parts = (expr or "").split()
    if len(parts) != 5:
        raise ValueError("A cron expression has five fields: minute hour day month weekday")
    m = _field(parts[0], 0, 59)
    h = _field(parts[1], 0, 23)
    dom = _field(parts[2], 1, 31)
    mon = _field(parts[3], 1, 12)
    dow = {d % 7 for d in _field(parts[4], 0, 7)}          # 0 and 7 are Sunday
    return m, h, dom, mon, dow, parts[2] == "*", parts[4] == "*"


def cron_next(expr: str, after: datetime) -> datetime:
    m, h, dom, mon, dow, dom_any, dow_any = parse_cron(expr)
    local = after.astimezone(IST).replace(second=0, microsecond=0) + timedelta(minutes=1)
    day = local.date()
    for _ in range(366 * 5):
        cron_dow = (day.weekday() + 1) % 7
        if dom_any and dow_any:
            day_ok = True
        elif dom_any:
            day_ok = cron_dow in dow
        elif dow_any:
            day_ok = day.day in dom
        else:                                   # Vixie cron: either matches
            day_ok = day.day in dom or cron_dow in dow
        if day.month in mon and day_ok:
            for hh in sorted(h):
                for mm in sorted(m):
                    cand = datetime.combine(day, dtime(hh, mm), IST)
                    if cand >= local:
                        return cand.astimezone(timezone.utc)
        day += timedelta(days=1)
    raise ValueError("The cron expression never fires")


# ── schedules ──

def _at(day: date, hhmm: str) -> datetime:
    hh, mm = (int(x) for x in hhmm.split(":"))
    return datetime.combine(day, dtime(hh, mm), IST)


def next_run(s, after: datetime) -> datetime:
    """The first run strictly after `after`."""
    if s.frequency == "cron":
        return cron_next(s.cron, after)
    local = after.astimezone(IST)
    day = local.date()
    for _ in range(400):
        ok = (s.frequency == "daily"
              or (s.frequency == "weekly" and day.weekday() == (s.weekday or 0))
              or (s.frequency == "monthly" and day.day == (s.day_of_month or 1)))
        if ok:
            cand = _at(day, s.time_of_day or "06:00")
            if cand > local:
                return cand.astimezone(timezone.utc)
        day += timedelta(days=1)
    raise ValueError("Could not work out the next run")


def upcoming(s, after: datetime, n: int = 5) -> list[datetime]:
    out, t = [], after
    for _ in range(n):
        t = next_run(s, t)
        out.append(t)
    return out


def period_for(period: str, run_at: datetime) -> tuple[datetime, datetime]:
    local = run_at.astimezone(IST)
    midnight = datetime.combine(local.date(), dtime(0, 0), IST)
    if period == "previous_day":
        s, e = midnight - timedelta(days=1), midnight
    elif period == "last_24h":
        s, e = local - timedelta(hours=24), local
    elif period == "previous_week":
        monday = midnight - timedelta(days=local.weekday())
        s, e = monday - timedelta(days=7), monday
    elif period == "last_7d":
        s, e = local - timedelta(days=7), local
    elif period == "previous_month":
        first = midnight.replace(day=1)
        s, e = (first - timedelta(days=1)).replace(day=1), first
    elif period == "last_30d":
        s, e = local - timedelta(days=30), local
    else:
        raise ValueError(f"Unknown period {period}")
    return s.astimezone(timezone.utc), e.astimezone(timezone.utc)


def _slug(name: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")[:48] or "report"


async def run_schedule(schedule_id: int, *, now: datetime | None = None,
                       actor=None, trigger: str = "scheduled") -> dict:
    """Generate, deliver, apply retention, record. Never raises."""
    from app import audit
    from app.core.database import AsyncSessionLocal
    from app.models.report import Report
    from app.models.report_schedule import DeliveryTarget, ReportDelivery, ReportSchedule
    from app.reports import delivery, service
    from app.reports.data import ALL_SECTIONS, SECTIONS_FOR_KIND
    from app.reports.render import EXTENSIONS

    now = now or datetime.now(timezone.utc)
    actor = actor or audit.AuditActor(type=audit.ACTOR_SYSTEM, id=None, name="system:report-scheduler")
    async with AsyncSessionLocal() as db:
        s = await db.get(ReportSchedule, schedule_id)
        if s is None:
            return {"ok": False, "error": "schedule not found"}
        start, end = period_for(s.period, now)
        sections = list(s.sections or []) or list(SECTIONS_FOR_KIND.get(s.kind, ALL_SECTIONS))
        local_end = end.astimezone(IST)
        report = Report(created_at=now, requested_by=f"schedule:{s.name}"[:100], kind=s.kind,
                        fmt=s.fmt, title=f"{s.name} — {local_end:%d %b %Y}"[:255],
                        period_start=start, period_end=end, sections=sections,
                        params={**(s.params or {}), "schedule_id": s.id}, status="pending")
        db.add(report)
        s.last_run_at = now
        s.next_run_at = next_run(s, now) if s.enabled else None
        await db.commit()
        report_id, target_id = report.id, s.target_id
        name_tpl, sched_name, kind = s.filename_template, s.name, s.kind
        retention = s.retention_count

    await service.generate(report_id)

    result: dict = {"report_id": report_id, "delivered": None, "removed": 0}
    async with AsyncSessionLocal() as db:
        s = await db.get(ReportSchedule, schedule_id)
        report = await db.get(Report, report_id)
        status, error = "ok", None
        if report is None or report.status != "ready":
            status, error = "failed", (report.error if report else "report vanished") or "generation failed"
        elif target_id:
            target = await db.get(DeliveryTarget, target_id)
            payload = (BACKEND_ROOT / report.file_path).read_bytes()
            try:
                name = delivery.render_name(
                    name_tpl, name=_slug(sched_name), kind=kind,
                    date=f"{(report.period_end or now).astimezone(IST):%Y-%m-%d}",
                    time=f"{now.astimezone(IST):%H%M}", ref=f"R{report.id:06d}",
                    ext=EXTENSIONS[report.fmt])
                where = await delivery.deliver(db, target, name, payload)
                db.add(ReportDelivery(schedule_id=schedule_id, report_id=report_id,
                                      target_id=target_id, path=where, status="delivered",
                                      bytes=len(payload), delivered_at=now))
                result["delivered"] = where
                await db.flush()
                if retention:
                    result["removed"] = await _apply_retention(db, schedule_id, target, retention)
            except Exception as e:
                status, error = "partial", f"Delivery failed: {e}"[:2000]
                db.add(ReportDelivery(schedule_id=schedule_id, report_id=report_id,
                                      target_id=target_id, status="failed", error=error,
                                      delivered_at=now))
        if s is not None:
            s.last_status, s.last_error, s.last_report_id = status, error, report_id
        await audit.record(db, "report_schedule.run", actor=actor, object_type="report_schedule",
                           object_id=str(schedule_id), object_label=sched_name,
                           detail={"trigger": trigger, "report_id": report_id, "status": status,
                                   "error": error, "delivered_to": result["delivered"],
                                   "removed_by_retention": result["removed"]})
        await db.commit()
    result.update(status=status, error=error, ok=status == "ok")
    return result


async def _apply_retention(db, schedule_id: int, target, keep: int) -> int:
    from app.models.report_schedule import ReportDelivery
    from app.reports import delivery
    rows = (await db.execute(select(ReportDelivery).where(
        ReportDelivery.schedule_id == schedule_id, ReportDelivery.target_id == target.id,
        ReportDelivery.status == "delivered").order_by(ReportDelivery.delivered_at.desc(),
                                                      ReportDelivery.id.desc()))).scalars().all()
    removed = 0
    for old in rows[keep:]:
        try:
            await delivery.remove(db, target, old.path)
            old.status, old.removed_at = "removed", datetime.now(timezone.utc)
            removed += 1
        except Exception as e:
            old.error = f"Retention could not remove the file: {e}"[:2000]
    return removed


async def run_due(now: datetime | None = None) -> dict:
    """Run every enabled schedule whose time has come. One at a time: a
    report is CPU-heavy and nothing is gained by overlapping them."""
    from app.core.database import AsyncSessionLocal
    from app.models.report_schedule import ReportSchedule
    now = now or datetime.now(timezone.utc)
    ran = failed = 0
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(ReportSchedule).where(ReportSchedule.enabled.is_(True))
                                 )).scalars().all()
        due = []
        for s in rows:
            if s.next_run_at is None:
                s.next_run_at = next_run(s, now)
            elif s.next_run_at <= now:
                due.append(s.id)
        await db.commit()
    for sid in due:
        try:
            r = await run_schedule(sid, now=now)
            ran += 1
            failed += 0 if r.get("ok") else 1
        except Exception:
            log.exception("schedule %s failed", sid)
            failed += 1
    return {"due": len(due), "ran": ran, "failed": failed}
