"""Syslog search and triage (Task 5.2, RFP #39).

Filters: time range, device, severity (one or several), facility, parsed
APP-NAME and MSGID, the device's OS type (derived from its OS and vendor
text), and a message keyword. Filters can be saved by name, privately or
shared with everyone who can read syslog.
"""
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import OPERATIONS_ROLES, require_role
from app.core.access import allowed_device_ids
from app.core.database import get_db
from app.models.device import Device
from app.models.syslog import Syslog, SyslogSavedFilter
from app.models.user import User
from app.schemas.alert import SyslogOut

router = APIRouter(prefix="/syslogs", tags=["syslogs"])

FACILITIES = {
    0: "kern", 1: "user", 2: "mail", 3: "daemon", 4: "auth", 5: "syslog", 6: "lpr",
    7: "news", 8: "uucp", 9: "cron", 10: "authpriv", 11: "ftp", 12: "ntp", 13: "security",
    14: "console", 15: "solaris-cron", **{16 + i: f"local{i}" for i in range(8)},
}
SEVERITIES = ("emergency", "alert", "critical", "error", "warning", "notice", "info", "debug")

# OS family from the free text the poller and discovery record. Order matters:
# the first pattern that matches wins.
OS_FAMILIES = (
    ("windows", ("%windows%", "%microsoft%")),
    ("cisco_ios", ("%cisco%", "% ios%", "%ios-xe%", "%nx-os%")),
    ("junos", ("%junos%", "%juniper%")),
    ("fortios", ("%fortios%", "%fortinet%", "%fortigate%")),
    ("routeros", ("%routeros%", "%mikrotik%")),
    ("linux", ("%linux%", "%ubuntu%", "%debian%", "%centos%", "%red hat%", "%macos%")),
    ("unix", ("%solaris%", "%hp-ux%", "%aix%", "%bsd%")),
)
OS_LABELS = {"windows": "Windows", "cisco_ios": "Cisco IOS / NX-OS", "junos": "Junos",
             "fortios": "FortiOS", "routeros": "RouterOS", "linux": "Linux / macOS",
             "unix": "Unix", "other": "Other", "unknown": "Unknown"}


def os_family_expr():
    text = func.lower(func.coalesce(Device.os_info, "") + " " + func.coalesce(Device.vendor, ""))
    whens = [(or_(*[text.like(p) for p in pats]), fam) for fam, pats in OS_FAMILIES]
    whens.append((func.trim(text) == "", "unknown"))
    return case(*whens, else_="other")


class Filters(BaseModel):
    device_id: int | None = None
    severity: list[str] | None = None
    facility: list[int] | None = None
    app_name: str | None = Field(None, max_length=48)
    msgid: str | None = Field(None, max_length=64)
    os_type: list[str] | None = None
    keyword: str | None = Field(None, max_length=200)
    hours: int | None = Field(None, ge=1, le=24 * 90)


def _like(v: str) -> str:
    return v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _csv(v: list[str] | None) -> list[str] | None:
    out = [x.strip() for item in (v or []) for x in item.split(",") if x.strip()]
    return out or None


@router.get("", response_model=list[SyslogOut])
async def list_syslogs(
    device_id: Annotated[int | None, Query()] = None,
    severity: Annotated[list[str] | None, Query()] = None,
    facility: Annotated[list[int] | None, Query()] = None,
    app_name: Annotated[str | None, Query(max_length=48)] = None,
    msgid: Annotated[str | None, Query(max_length=64)] = None,
    os_type: Annotated[list[str] | None, Query()] = None,
    keyword: Annotated[str | None, Query(max_length=200)] = None,
    start_time: Annotated[datetime | None, Query()] = None,
    end_time: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(le=1000)] = 200,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    if start_time is None:
        start_time = datetime.now(timezone.utc) - timedelta(hours=24)
    if end_time is None:
        end_time = datetime.now(timezone.utc)

    fam = os_family_expr().label("os_type")
    query = (
        select(Syslog, Device.hostname, Device.display_name, Device.ip_address, fam)
        .join(Device, Device.id == Syslog.device_id)
        .where(Syslog.timestamp >= start_time)
        .where(Syslog.timestamp <= end_time)
        .order_by(Syslog.timestamp.desc())
        .limit(limit)
    )

    scope = await allowed_device_ids(db, user)
    if scope is not None:
        query = query.where(Syslog.device_id.in_(scope))
    if device_id is not None:
        query = query.where(Syslog.device_id == device_id)
    sevs = _csv(severity)
    if sevs:
        query = query.where(Syslog.severity.in_(sevs))
    if facility:
        if any(f < 0 or f > 23 for f in facility):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail="Facilities are 0 to 23")
        query = query.where(Syslog.facility.in_(facility))
    if app_name:
        query = query.where(Syslog.app_name.ilike(_like(app_name.strip()), escape="\\"))
    if msgid:
        query = query.where(Syslog.msgid.ilike(_like(msgid.strip()), escape="\\"))
    oses = _csv(os_type)
    if oses:
        query = query.where(os_family_expr().in_(oses))
    if keyword:
        query = query.where(Syslog.message.ilike(f"%{_like(keyword)}%", escape="\\"))

    out = []
    for row, hostname, display, ip, os_t in (await db.execute(query)).all():
        o = SyslogOut.model_validate(row)
        o.facility_name = FACILITIES.get(row.facility) if row.facility is not None else None
        o.hostname = (display or "").strip() or hostname or ip
        o.ip_address = ip
        o.os_type = os_t
        out.append(o)
    return out


@router.get("/facets")
async def facets(
    hours: Annotated[int, Query(ge=1, le=24 * 30)] = 24,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    """Values present in the period, for the filter pickers."""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    scope = await allowed_device_ids(db, user)

    def scoped(q):
        q = q.where(Syslog.timestamp >= since)
        return q.where(Syslog.device_id.in_(scope)) if scope is not None else q

    async def top(col, n=100):
        rows = (await db.execute(scoped(select(col, func.count()).where(col.isnot(None))
                                        .group_by(col).order_by(func.count().desc()).limit(n)))).all()
        return [{"value": v, "count": c} for v, c in rows]

    fam = os_family_expr()
    os_rows = (await db.execute(scoped(select(fam, func.count()).select_from(Syslog).join(
        Device, Device.id == Syslog.device_id).group_by(fam)))).all()
    return {
        "facilities": [{"value": f, "label": FACILITIES.get(f, str(f)), "count": c["count"]}
                       for c in await top(Syslog.facility) for f in [c["value"]]],
        "all_facilities": [{"value": k, "label": v} for k, v in FACILITIES.items()],
        "severities": list(SEVERITIES),
        "app_names": await top(Syslog.app_name),
        "msgids": await top(Syslog.msgid),
        "os_types": [{"value": f, "label": OS_LABELS.get(f, f), "count": c}
                     for f, c in sorted(os_rows, key=lambda r: -r[1])],
        "all_os_types": [{"value": k, "label": v} for k, v in OS_LABELS.items()],
    }


# ── Saved filters ───────────────────────────────────────────────────────────

class SavedFilterIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    shared: bool = False
    filters: Filters


class SavedFilterOut(BaseModel):
    id: int
    name: str
    shared: bool
    filters: dict
    owner: str | None = None
    mine: bool = False
    model_config = {"from_attributes": True}


async def _out(db, f: SyslogSavedFilter, user: User) -> SavedFilterOut:
    o = SavedFilterOut.model_validate(f)
    o.mine = f.user_id == user.id
    owner = await db.get(User, f.user_id)
    o.owner = owner.username if owner else None
    return o


@router.get("/filters", response_model=list[SavedFilterOut])
async def list_filters(db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(OPERATIONS_ROLES))):
    rows = (await db.execute(select(SyslogSavedFilter).where(or_(
        SyslogSavedFilter.user_id == user.id, SyslogSavedFilter.shared.is_(True))).order_by(
        SyslogSavedFilter.name))).scalars().all()
    return [await _out(db, f, user) for f in rows]


async def _own(db, fid: int, user: User) -> SyslogSavedFilter:
    f = await db.get(SyslogSavedFilter, fid)
    if f is None or (f.user_id != user.id and not f.shared):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Filter not found")
    if f.user_id != user.id and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only its owner can change this filter")
    return f


async def _unique(db, user_id: int, name: str, fid: int | None = None):
    q = select(SyslogSavedFilter.id).where(SyslogSavedFilter.user_id == user_id,
                                           SyslogSavedFilter.name == name)
    if fid is not None:
        q = q.where(SyslogSavedFilter.id != fid)
    if (await db.execute(q)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="You already have a filter with that name")


@router.post("/filters", response_model=SavedFilterOut, status_code=status.HTTP_201_CREATED)
async def create_filter(body: SavedFilterIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    await _unique(db, user.id, body.name)
    f = SyslogSavedFilter(user_id=user.id, name=body.name, shared=body.shared,
                          filters=body.filters.model_dump(exclude_none=True))
    db.add(f)
    await db.commit()
    await db.refresh(f)
    return await _out(db, f, user)


@router.put("/filters/{fid}", response_model=SavedFilterOut)
async def update_filter(fid: int, body: SavedFilterIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    f = await _own(db, fid, user)
    await _unique(db, f.user_id, body.name, fid)
    f.name, f.shared = body.name, body.shared
    f.filters = body.filters.model_dump(exclude_none=True)
    await db.commit()
    await db.refresh(f)
    return await _out(db, f, user)


@router.delete("/filters/{fid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_filter(fid: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    f = await _own(db, fid, user)
    await db.delete(f)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
