"""Scheduled reports and delivery targets (Task 9.2). Admin only."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import require_role
from app.core.database import get_db
from app.models.credential import Credential
from app.models.report_schedule import DeliveryTarget, ReportDelivery, ReportSchedule
from app.models.user import User
from app.reports import delivery, schedule
from app.reports.data import ALL_SECTIONS, SECTIONS_FOR_KIND

router = APIRouter(tags=["report schedules"])
ADMIN = require_role(["admin"])
READ = require_role(["admin", "auditor"])
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,252})$|^\[?[0-9A-Fa-f:]+\]?$")


class TargetIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    kind: str = Field(..., pattern="^(local|share|sftp|email)$")
    path: str | None = Field(None, max_length=500)
    host: str | None = Field(None, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    credential_id: int | None = None
    host_key_sha256: str | None = Field(None, max_length=100, pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")
    enabled: bool = True

    @model_validator(mode="after")
    def _check(self):
        k = delivery.KINDS[self.kind]
        if not k.available:
            raise ValueError(f"{k.label} delivery is reserved for a later phase")
        if self.kind in ("local", "share"):
            if not self.path:
                raise ValueError("A folder path is required")
            self.host = self.port = self.credential_id = self.host_key_sha256 = None
        if self.kind == "sftp":
            if not self.host or not _HOST.match(self.host):
                raise ValueError("A valid SFTP host name or address is required")
            if not self.credential_id:
                raise ValueError("Choose an SSH credential for SFTP")
            self.path = self.path or "."
        return self


def _target(t: DeliveryTarget) -> dict:
    return {"id": t.id, "name": t.name, "kind": t.kind, "path": t.path, "host": t.host,
            "port": t.port, "credential_id": t.credential_id, "host_key_sha256": t.host_key_sha256,
            "enabled": t.enabled, "last_test_at": t.last_test_at, "last_test_ok": t.last_test_ok,
            "last_test_error": t.last_test_error, "created_at": t.created_at}


@router.get("/report-targets/kinds")
async def target_kinds(user: User = Depends(READ)):
    return {"kinds": [{"key": k.key, "label": k.label, "available": k.available,
                       "needs": list(k.needs), "note": k.note} for k in delivery.KINDS.values()],
            "allowed_roots": [str(r) for r in delivery.allowed_roots()]}


@router.get("/report-targets")
async def list_targets(db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    return [_target(t) for t in (await db.execute(select(DeliveryTarget).order_by(DeliveryTarget.name))).scalars()]


async def _validate_target(db, body: TargetIn):
    if body.kind in ("local", "share"):
        try:
            delivery.check_dir(body.path)
        except delivery.DeliveryError as e:
            if "outside" in str(e) or "absolute" in str(e) or "required" in str(e):
                raise HTTPException(422, str(e))
    if body.credential_id:
        cred = await db.get(Credential, body.credential_id)
        if cred is None or cred.type != "ssh":
            raise HTTPException(422, "The SFTP credential must be an SSH credential")


@router.post("/report-targets", status_code=201)
async def create_target(body: TargetIn, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    await _validate_target(db, body)
    if (await db.execute(select(DeliveryTarget).where(DeliveryTarget.name == body.name))).scalar():
        raise HTTPException(409, "A target with this name already exists")
    t = DeliveryTarget(**body.model_dump(), created_by=user.id)
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return _target(t)


@router.put("/report-targets/{target_id}")
async def update_target(target_id: int, body: TargetIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(ADMIN)):
    t = await db.get(DeliveryTarget, target_id)
    if t is None:
        raise HTTPException(404, "Target not found")
    await _validate_target(db, body)
    for k, v in body.model_dump().items():
        setattr(t, k, v)
    await db.commit()
    await db.refresh(t)
    return _target(t)


@router.delete("/report-targets/{target_id}", status_code=204)
async def delete_target(target_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    t = await db.get(DeliveryTarget, target_id)
    if t is None:
        raise HTTPException(404, "Target not found")
    used = (await db.execute(select(ReportSchedule.name).where(ReportSchedule.target_id == target_id))).scalars().all()
    if used:
        raise HTTPException(409, f"Used by schedule(s): {', '.join(used[:5])}")
    await db.delete(t)
    await db.commit()


@router.post("/report-targets/{target_id}/test")
async def test_target(target_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    t = await db.get(DeliveryTarget, target_id)
    if t is None:
        raise HTTPException(404, "Target not found")
    try:
        res = await delivery.test(db, t)
    except Exception as e:
        res = {"ok": False, "error": str(e)[:500]}
    t.last_test_at = datetime.now(timezone.utc)
    t.last_test_ok = bool(res.get("ok"))
    t.last_test_error = None if res.get("ok") else res.get("error")
    await audit.record(db, "report_target.test", object_type="delivery_target",
                       object_id=str(t.id), object_label=t.name,
                       detail={"kind": t.kind, "ok": t.last_test_ok, "error": t.last_test_error,
                               "host_key_seen": res.get("host_key_sha256")})
    await db.commit()
    return res


# ── schedules ──

class ScheduleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    kind: str = Field("daily_summary", pattern="^(" + "|".join(schedule.SCHEDULABLE_KINDS) + ")$")
    fmt: str = Field("pdf", pattern="^(pdf|csv|xlsx|xml)$")
    sections: list[str] = Field(default_factory=list, max_length=20)
    params: dict = Field(default_factory=dict)
    frequency: str = Field("daily", pattern="^(daily|weekly|monthly|cron)$")
    time_of_day: str = Field("06:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekday: int | None = Field(None, ge=0, le=6)
    day_of_month: int | None = Field(None, ge=1, le=28)
    cron: str | None = Field(None, max_length=64)
    period: str = Field("previous_day", pattern="^(" + "|".join(schedule.PERIODS) + ")$")
    target_id: int | None = None
    filename_template: str = Field("{name}-{date}.{ext}", min_length=3, max_length=200)
    retention_count: int | None = Field(None, ge=1, le=3650)
    enabled: bool = True

    @model_validator(mode="after")
    def _check(self):
        allowed = SECTIONS_FOR_KIND.get(self.kind, ALL_SECTIONS)
        bad = [s for s in self.sections if s not in allowed]
        if bad:
            raise ValueError(f"Unknown section(s) for a {self.kind} report: {', '.join(bad)}")
        if self.frequency == "cron":
            schedule.parse_cron(self.cron or "")
        else:
            self.cron = None
        if self.frequency == "weekly" and self.weekday is None:
            raise ValueError("Choose the day of the week")
        if self.frequency == "monthly" and self.day_of_month is None:
            raise ValueError("Choose the day of the month (1-28)")
        delivery.validate_template(self.filename_template)
        if "{ext}" not in self.filename_template:
            raise ValueError("The filename template must end with {ext}")
        if len(repr(self.params)) > 4000:
            raise ValueError("params too large")
        return self


def _schedule(s: ReportSchedule) -> dict:
    return {"id": s.id, "name": s.name, "kind": s.kind, "fmt": s.fmt, "sections": list(s.sections or []),
            "params": s.params or {}, "frequency": s.frequency, "time_of_day": s.time_of_day,
            "weekday": s.weekday, "day_of_month": s.day_of_month, "cron": s.cron, "period": s.period,
            "target_id": s.target_id, "filename_template": s.filename_template,
            "retention_count": s.retention_count, "enabled": s.enabled, "next_run_at": s.next_run_at,
            "last_run_at": s.last_run_at, "last_status": s.last_status, "last_error": s.last_error,
            "last_report_id": s.last_report_id, "created_at": s.created_at}


@router.get("/report-schedules")
async def list_schedules(db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    return [_schedule(s) for s in (await db.execute(select(ReportSchedule).order_by(ReportSchedule.name))).scalars()]


async def _check_target(db, target_id):
    if target_id is not None:
        t = await db.get(DeliveryTarget, target_id)
        if t is None:
            raise HTTPException(422, "Unknown delivery target")


@router.post("/report-schedules", status_code=201)
async def create_schedule(body: ScheduleIn, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    await _check_target(db, body.target_id)
    if (await db.execute(select(ReportSchedule).where(ReportSchedule.name == body.name))).scalar():
        raise HTTPException(409, "A schedule with this name already exists")
    s = ReportSchedule(**body.model_dump(), created_by=user.id)
    s.next_run_at = schedule.next_run(s, datetime.now(timezone.utc)) if s.enabled else None
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return _schedule(s)


@router.put("/report-schedules/{schedule_id}")
async def update_schedule(schedule_id: int, body: ScheduleIn, db: AsyncSession = Depends(get_db),
                          user: User = Depends(ADMIN)):
    s = await db.get(ReportSchedule, schedule_id)
    if s is None:
        raise HTTPException(404, "Schedule not found")
    await _check_target(db, body.target_id)
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    s.next_run_at = schedule.next_run(s, datetime.now(timezone.utc)) if s.enabled else None
    await db.commit()
    await db.refresh(s)
    return _schedule(s)


@router.delete("/report-schedules/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    s = await db.get(ReportSchedule, schedule_id)
    if s is None:
        raise HTTPException(404, "Schedule not found")
    await db.delete(s)
    await db.commit()


@router.post("/report-schedules/preview")
async def preview(body: ScheduleIn, user: User = Depends(READ)):
    s = ReportSchedule(**body.model_dump())
    now = datetime.now(timezone.utc)
    runs = schedule.upcoming(s, now, 5)
    return {"next_runs": runs, "period_of_first": schedule.period_for(s.period, runs[0])}


@router.post("/report-schedules/{schedule_id}/run", status_code=202)
async def run_now(schedule_id: int, background: BackgroundTasks, db: AsyncSession = Depends(get_db),
                  user: User = Depends(ADMIN)):
    s = await db.get(ReportSchedule, schedule_id)
    if s is None:
        raise HTTPException(404, "Schedule not found")
    actor = audit.AuditActor(type="user", id=user.id, name=user.username)
    background.add_task(schedule.run_schedule, schedule_id, actor=actor, trigger="manual")
    return {"queued": True, "schedule_id": schedule_id}


@router.get("/report-schedules/{schedule_id}/deliveries")
async def deliveries(schedule_id: int, limit: int = Query(50, ge=1, le=500),
                     db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    rows = (await db.execute(select(ReportDelivery).where(ReportDelivery.schedule_id == schedule_id)
                             .order_by(ReportDelivery.delivered_at.desc(), ReportDelivery.id.desc())
                             .limit(limit))).scalars().all()
    return [{"id": r.id, "report_id": r.report_id, "target_id": r.target_id, "path": r.path,
             "status": r.status, "error": r.error, "bytes": r.bytes, "delivered_at": r.delivered_at,
             "removed_at": r.removed_at} for r in rows]
