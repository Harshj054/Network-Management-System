"""Dashboards, widgets and KPIs (Task 9.1, RFP #24; email delivery excluded).

Visibility: a shared dashboard is readable by every signed-in account; a
personal one only by its owner and admins. Only the owner or an admin may
change one, and only admins and operators create them. Predefined
dashboards (availability, performance, capacity) are read-only and can be
cloned. Widget data is always limited to the devices the viewer may see.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import audit
from app.api.deps import OPERATIONS_ROLES, get_current_user, require_role
from app.core.database import get_db
from app.dashboards import export as X
from app.dashboards import kpi as K
from app.dashboards import widgets as W
from app.dashboards.predefined import DYNAMIC_ALL, PREDEFINED, stub
from app.models.dashboards import Dashboard, DashboardWidget, KpiDefinition
from app.models.user import User

router = APIRouter(tags=["dashboards"])
EDITORS = require_role(OPERATIONS_ROLES)
GRID = 12
MAX_H = 24
MAX_Y = 400
MAX_WIDGETS = 60
MAX_DASHBOARDS_PER_USER = 100
MAX_CONFIG_BYTES = 8192
LEVELS = ("green", "amber", "red", "info")


# ── schemas ───────────────────────────────────────────────────────────────

class Threshold(BaseModel):
    op: str = Field(..., pattern="^(gt|gte|lt|lte|eq)$")
    value: float
    level: str = Field("amber", pattern="^(green|amber|red|info)$")


class WidgetConfig(BaseModel):
    model_config = {"extra": "allow"}
    source: str | None = None
    metric: str | None = Field(None, max_length=100)
    aggregation: str | None = None
    period: str | None = None
    group_by: str | None = None
    sort: str | None = Field(None, max_length=40)
    order: str | None = Field(None, pattern="^(asc|desc)$")
    search: str | None = Field(None, max_length=100)
    limit: int | None = Field(None, ge=1, le=W.MAX_TABLE)
    columns: list[str] | None = Field(None, max_length=20)
    thresholds: list[Threshold] | None = Field(None, max_length=10)
    kpi_id: int | None = None
    severity: list[str] | None = Field(None, max_length=5)
    measure: str | None = Field(None, max_length=20)
    status: str | None = Field(None, max_length=20)
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.source is not None and self.source not in W.SOURCES:
            raise ValueError(f"source must be one of {', '.join(W.SOURCES)}")
        if self.aggregation is not None and self.aggregation not in K.AGGREGATIONS:
            raise ValueError(f"aggregation must be one of {', '.join(K.AGGREGATIONS)}")
        if self.period is not None and self.period not in W.PERIODS:
            raise ValueError(f"period must be one of {', '.join(W.PERIODS)}")
        if self.group_by is not None and self.group_by not in W.GROUP_BY:
            raise ValueError(f"group_by must be one of {', '.join(W.GROUP_BY)}")
        if len(json.dumps(self.model_dump(exclude_none=True))) > MAX_CONFIG_BYTES:
            raise ValueError("Widget configuration is too large")
        return self


class WidgetIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    type: str
    x: int = Field(0, ge=0, lt=GRID)
    y: int = Field(0, ge=0, le=MAX_Y)
    w: int = Field(4, ge=1, le=GRID)
    h: int = Field(3, ge=1, le=MAX_H)
    config: WidgetConfig = WidgetConfig()

    @field_validator("type")
    @classmethod
    def _type(cls, v):
        if v not in W.WIDGET_TYPES:
            raise ValueError(f"type must be one of {', '.join(W.WIDGET_TYPES)}")
        return v

    @model_validator(mode="after")
    def _fit(self):
        if self.x + self.w > GRID:
            raise ValueError(f"The widget does not fit the {GRID}-column grid")
        return self


class Filters(BaseModel):
    """`fixed` values always apply; viewers may change the keys in `dynamic`."""
    fixed: dict = {}
    dynamic: list[str] = []

    @model_validator(mode="after")
    def _keys(self):
        bad = [k for k in list(self.fixed) + self.dynamic if k not in W.FILTER_KEYS]
        if bad:
            raise ValueError(f"Unknown filter(s): {', '.join(sorted(set(bad)))}")
        if self.fixed.get("period") not in (None, "") and self.fixed["period"] not in W.PERIODS:
            raise ValueError("Unknown period")
        if len(json.dumps(self.fixed)) > 4096:
            raise ValueError("Filters are too large")
        return self


class DashboardIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    shared: bool = False
    filters: Filters = Filters()
    columns: int = Field(GRID, ge=GRID, le=GRID)


class DashboardUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    shared: bool | None = None
    filters: Filters | None = None


class LayoutItem(BaseModel):
    id: int
    x: int
    y: int
    w: int
    h: int


class LayoutIn(BaseModel):
    widgets: list[LayoutItem] = Field(..., max_length=MAX_WIDGETS)


class PreviewIn(BaseModel):
    type: str
    config: WidgetConfig = WidgetConfig()
    filters: dict = {}

    @field_validator("type")
    @classmethod
    def _type(cls, v):
        if v not in W.WIDGET_TYPES:
            raise ValueError("unknown widget type")
        return v


class PeriodTarget(BaseModel):
    start: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    target: float
    amber: float
    red: float


class KpiIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    source: str
    metric_name: str | None = Field(None, max_length=100)
    aggregation: str = "avg"
    scope: dict = {}
    period: str = "day"
    direction: str = Field("higher", pattern="^(higher|lower)$")
    unit: str | None = Field(None, max_length=16)
    target: float
    amber: float
    red: float
    targets: list[PeriodTarget] = Field([], max_length=50)

    @model_validator(mode="after")
    def _check(self):
        if self.source not in K.SOURCES:
            raise ValueError(f"source must be one of {', '.join(K.SOURCES)}")
        if self.source == "metric" and not self.metric_name:
            raise ValueError("A metric KPI needs metric_name")
        if self.aggregation not in K.AGGREGATIONS:
            raise ValueError("unknown aggregation")
        if self.period not in K.PERIODS:
            raise ValueError(f"period must be one of {', '.join(K.PERIODS)}")
        bad = [k for k in self.scope if k not in W.FILTER_KEYS + ("severity", "measure")]
        if bad:
            raise ValueError(f"Unknown scope key(s): {', '.join(bad)}")
        if self.scope.get("measure") not in (None, "up_pct", "up_count", "down_count", "total"):
            raise ValueError("measure must be up_pct, up_count, down_count or total")
        K.validate_thresholds(self.target, self.amber, self.red, self.direction)
        K.validate_targets([t.model_dump() for t in self.targets], self.direction)
        return self


# ── helpers ───────────────────────────────────────────────────────────────

def _is_admin(user: User) -> bool:
    return user.role == "admin"


def _can_read(d: Dashboard, user: User) -> bool:
    return d.shared or d.owner_id == user.id or _is_admin(user)


def _can_edit(d: Dashboard, user: User) -> bool:
    return user.role in OPERATIONS_ROLES and (d.owner_id == user.id or _is_admin(user))


async def _load(db, dashboard_id: int, user: User, edit: bool = False) -> Dashboard:
    d = (await db.execute(select(Dashboard).options(selectinload(Dashboard.widgets))
                          .where(Dashboard.id == dashboard_id))).scalar_one_or_none()
    if d is None or not _can_read(d, user):
        raise HTTPException(404, "Dashboard not found")
    if edit and not _can_edit(d, user):
        raise HTTPException(403, "Only the owner or an admin can change this dashboard")
    return d


def _widget_out(w: DashboardWidget) -> dict:
    return {"id": w.id, "title": w.title, "type": w.type, "x": w.x, "y": w.y, "w": w.w,
            "h": w.h, "config": w.config or {}}


def _out(d: Dashboard, user: User, widgets: bool = True) -> dict:
    out = {"id": d.id, "key": None, "name": d.name, "description": d.description,
           "predefined": False, "shared": d.shared, "owner_id": d.owner_id,
           "mine": d.owner_id == user.id, "can_edit": _can_edit(d, user),
           "filters": d.filters or {"fixed": {}, "dynamic": []}, "columns": d.columns,
           "created_at": d.created_at, "updated_at": d.updated_at}
    if widgets:
        out["widgets"] = [_widget_out(w) for w in sorted(d.widgets, key=lambda w: (w.y, w.x, w.id))]
    else:
        out["widget_count"] = len(d.widgets)
    return out


def _predefined(key: str) -> dict:
    if key not in PREDEFINED:
        raise HTTPException(404, "No such predefined dashboard")
    return stub(key)


def effective_filters(saved: dict | None, request_params: dict) -> dict:
    """Fixed filters, overridden by the viewer only where marked dynamic."""
    saved = saved or {}
    fixed = dict(saved.get("fixed") or {})
    dynamic = set(saved.get("dynamic") or [])
    asked = {k: v for k, v in request_params.items() if k in W.FILTER_KEYS and v not in (None, "")}
    refused = sorted(k for k in asked if k not in dynamic)
    if refused:
        raise HTTPException(422, f"These filters are fixed on this dashboard: {', '.join(refused)}")
    if "period" in asked and asked["period"] not in W.PERIODS:
        raise HTTPException(422, "Unknown period")
    for k in ("group_id", "site_id"):
        if k in asked:
            try:
                asked[k] = int(asked[k])
            except ValueError:
                raise HTTPException(422, f"{k} must be a number")
    if "device_ids" in asked:
        try:
            asked["device_ids"] = [int(i) for i in str(asked["device_ids"]).split(",") if i][:2000]
        except ValueError:
            raise HTTPException(422, "device_ids must be comma-separated numbers")
    return {**fixed, **asked}


async def _all_data(db, user, widgets: list[dict], filters: dict) -> list[dict]:
    out = []
    for w in widgets:
        try:
            data = await W.widget_data(db, user, w["type"], w.get("config") or {}, filters)
        except W.WidgetError as e:
            data = {"kind": "error", "error": str(e)}
        out.append({**w, "data": data})
    return out


def _params(request: Request) -> dict:
    return {k: v for k, v in request.query_params.items() if k in W.FILTER_KEYS}


# ── dashboards ────────────────────────────────────────────────────────────

@router.get("/dashboards")
async def list_dashboards(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    q = select(Dashboard).options(selectinload(Dashboard.widgets)).order_by(Dashboard.name)
    if not _is_admin(user):
        q = q.where(or_(Dashboard.shared.is_(True), Dashboard.owner_id == user.id))
    custom = [_out(d, user, widgets=False) for d in (await db.execute(q)).scalars()]
    pre = []
    for key in PREDEFINED:
        s = stub(key)
        s["widget_count"] = len(s.pop("widgets"))
        s["can_edit"] = False
        pre.append(s)
    return {"predefined": pre, "dashboards": custom}


@router.post("/dashboards", status_code=201)
async def create_dashboard(body: DashboardIn, db: AsyncSession = Depends(get_db),
                           user: User = Depends(EDITORS)):
    from sqlalchemy import func
    n = (await db.execute(select(func.count()).select_from(Dashboard)
                          .where(Dashboard.owner_id == user.id))).scalar() or 0
    if n >= MAX_DASHBOARDS_PER_USER:
        raise HTTPException(409, f"You already have {MAX_DASHBOARDS_PER_USER} dashboards")
    d = Dashboard(name=body.name, description=body.description, shared=body.shared,
                  filters=body.filters.model_dump(), columns=GRID, owner_id=user.id)
    db.add(d)
    await db.commit()
    return _out(await _load(db, d.id, user), user)


@router.get("/dashboards/predefined/{key}")
async def get_predefined(key: str, user: User = Depends(get_current_user)):
    return _predefined(key) | {"can_edit": False}


@router.get("/dashboards/predefined/{key}/data")
async def predefined_data(key: str, request: Request, db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)):
    d = _predefined(key)
    filters = effective_filters(d["filters"], _params(request))
    return {"dashboard": key, "filters": filters,
            "widgets": await _all_data(db, user, d["widgets"], filters)}


@router.post("/dashboards/predefined/{key}/clone", status_code=201)
async def clone_predefined(key: str, db: AsyncSession = Depends(get_db),
                           user: User = Depends(EDITORS)):
    src = _predefined(key)
    d = Dashboard(name=f"{src['name']} (copy)", description=src["description"], shared=False,
                  filters={"fixed": {}, "dynamic": list(DYNAMIC_ALL)}, columns=GRID,
                  owner_id=user.id)
    d.widgets = [DashboardWidget(title=w["title"], type=w["type"], x=w["x"], y=w["y"], w=w["w"],
                                 h=w["h"], config=w["config"]) for w in src["widgets"]]
    db.add(d)
    await db.commit()
    return _out(await _load(db, d.id, user), user)


@router.get("/dashboards/{dashboard_id}")
async def get_dashboard(dashboard_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    return _out(await _load(db, dashboard_id, user), user)


@router.put("/dashboards/{dashboard_id}")
async def update_dashboard(dashboard_id: int, body: DashboardUpdate,
                           db: AsyncSession = Depends(get_db), user: User = Depends(EDITORS)):
    d = await _load(db, dashboard_id, user, edit=True)
    data = body.model_dump(exclude_unset=True)
    if "filters" in data and body.filters is not None:
        data["filters"] = body.filters.model_dump()
    for k, v in data.items():
        if v is not None or k == "description":
            setattr(d, k, v)
    await db.commit()
    return _out(await _load(db, dashboard_id, user), user)


@router.delete("/dashboards/{dashboard_id}", status_code=204)
async def delete_dashboard(dashboard_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(EDITORS)):
    d = await _load(db, dashboard_id, user, edit=True)
    await db.delete(d)
    await db.commit()


@router.post("/dashboards/{dashboard_id}/clone", status_code=201)
async def clone_dashboard(dashboard_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(EDITORS)):
    src = await _load(db, dashboard_id, user)
    d = Dashboard(name=f"{src.name} (copy)"[:120], description=src.description, shared=False,
                  filters=src.filters or {}, columns=GRID, owner_id=user.id)
    d.widgets = [DashboardWidget(title=w.title, type=w.type, x=w.x, y=w.y, w=w.w, h=w.h,
                                 config=w.config or {}) for w in src.widgets]
    db.add(d)
    await db.commit()
    return _out(await _load(db, d.id, user), user)


@router.post("/dashboards/{dashboard_id}/widgets", status_code=201)
async def add_widget(dashboard_id: int, body: WidgetIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(EDITORS)):
    d = await _load(db, dashboard_id, user, edit=True)
    if len(d.widgets) >= MAX_WIDGETS:
        raise HTTPException(409, f"A dashboard holds at most {MAX_WIDGETS} widgets")
    w = DashboardWidget(dashboard_id=d.id, title=body.title, type=body.type, x=body.x, y=body.y,
                        w=body.w, h=body.h, config=body.config.model_dump(exclude_none=True))
    db.add(w)
    d.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(w)
    return _widget_out(w)


async def _widget(db, d: Dashboard, widget_id: int) -> DashboardWidget:
    w = next((w for w in d.widgets if w.id == widget_id), None)
    if w is None:
        raise HTTPException(404, "Widget not found")
    return w


@router.put("/dashboards/{dashboard_id}/widgets/{widget_id}")
async def update_widget(dashboard_id: int, widget_id: int, body: WidgetIn,
                        db: AsyncSession = Depends(get_db), user: User = Depends(EDITORS)):
    d = await _load(db, dashboard_id, user, edit=True)
    w = await _widget(db, d, widget_id)
    w.title, w.type, w.x, w.y, w.w, w.h = body.title, body.type, body.x, body.y, body.w, body.h
    w.config = body.config.model_dump(exclude_none=True)
    d.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(w)
    return _widget_out(w)


@router.delete("/dashboards/{dashboard_id}/widgets/{widget_id}", status_code=204)
async def delete_widget(dashboard_id: int, widget_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(EDITORS)):
    d = await _load(db, dashboard_id, user, edit=True)
    w = await _widget(db, d, widget_id)
    await db.delete(w)
    d.updated_at = datetime.now(timezone.utc)
    await db.commit()


def clamp(item: LayoutItem) -> tuple[int, int, int, int]:
    w = max(1, min(GRID, item.w))
    x = max(0, min(GRID - w, item.x))
    h = max(1, min(MAX_H, item.h))
    y = max(0, min(MAX_Y, item.y))
    return x, y, w, h


@router.put("/dashboards/{dashboard_id}/layout")
async def save_layout(dashboard_id: int, body: LayoutIn, db: AsyncSession = Depends(get_db),
                      user: User = Depends(EDITORS)):
    """Positions after a drag or resize, clamped to the grid. Recorded as
    one dashboard.layout event, not one event per widget moved."""
    d = await _load(db, dashboard_id, user, edit=True)
    by_id = {w.id: w for w in d.widgets}
    moved = 0
    for item in body.widgets:
        w = by_id.get(item.id)
        if w is None:
            continue
        pos = clamp(item)
        if (w.x, w.y, w.w, w.h) != pos:
            w.x, w.y, w.w, w.h = pos
            moved += 1
    if moved:
        d.updated_at = datetime.now(timezone.utc)
        await audit.record(db, "dashboard.layout", object_type="dashboard", object_id=str(d.id),
                           object_label=d.name, detail={"widgets_moved": moved})
    await db.commit()
    return {"moved": moved, "widgets": [_widget_out(w) for w in sorted(
        d.widgets, key=lambda w: (w.y, w.x, w.id))]}


@router.get("/dashboards/{dashboard_id}/data")
async def dashboard_data(dashboard_id: int, request: Request, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    d = await _load(db, dashboard_id, user)
    filters = effective_filters(d.filters, _params(request))
    return {"dashboard": d.id, "filters": filters,
            "widgets": await _all_data(db, user, [_widget_out(w) for w in d.widgets], filters)}


@router.post("/dashboards/widget-data")
async def preview_widget(body: PreviewIn, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    filters = effective_filters({"fixed": {}, "dynamic": list(W.FILTER_KEYS)},
                                {k: (",".join(map(str, v)) if isinstance(v, list) else v)
                                 for k, v in body.filters.items()})
    try:
        return await W.widget_data(db, user, body.type, body.config.model_dump(exclude_none=True),
                                   filters)
    except W.WidgetError as e:
        raise HTTPException(422, str(e))


async def _export(db, user, name, ident, widgets, filters, fmt) -> Response:
    data = await _all_data(db, user, widgets, filters)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    slug = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")[:40] or "dashboard"
    if fmt == "pdf":
        body, media = X.export_pdf(name, data, filters, user.username), "application/pdf"
    else:
        body = X.export_xlsx(name, data, filters, user.username)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    await audit.record(db, "dashboard.export", object_type="dashboard", object_id=str(ident),
                       object_label=name, detail={"format": fmt, "widgets": len(widgets),
                                                  "filters": filters, "bytes": len(body)})
    await db.commit()
    return Response(body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{slug}-{stamp}.{fmt}"'})


@router.get("/dashboards/predefined/{key}/export")
async def export_predefined(key: str, request: Request, format: str = Query("pdf", pattern="^(pdf|xlsx)$"),
                            db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    d = _predefined(key)
    filters = effective_filters(d["filters"], _params(request))
    return await _export(db, user, d["name"], key, d["widgets"], filters, format)


@router.get("/dashboards/{dashboard_id}/export")
async def export_dashboard(dashboard_id: int, request: Request,
                           format: str = Query("pdf", pattern="^(pdf|xlsx)$"),
                           db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    d = await _load(db, dashboard_id, user)
    filters = effective_filters(d.filters, _params(request))
    return await _export(db, user, d.name, d.id, [_widget_out(w) for w in d.widgets], filters, format)


# ── KPIs ──────────────────────────────────────────────────────────────────

def _kpi_out(k: KpiDefinition) -> dict:
    return {"id": k.id, "name": k.name, "description": k.description, "source": k.source,
            "metric_name": k.metric_name, "aggregation": k.aggregation, "scope": k.scope or {},
            "period": k.period, "direction": k.direction, "unit": k.unit, "target": k.target,
            "amber": k.amber, "red": k.red, "targets": k.targets or [], "owner_id": k.owner_id,
            "created_at": k.created_at}


def _kpi_fields(body: KpiIn) -> dict:
    data = body.model_dump()
    data["targets"] = K.validate_targets(data["targets"], body.direction)
    if body.source != "metric":
        data["metric_name"] = None
    return data


@router.get("/kpis")
async def list_kpis(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    return [_kpi_out(k) for k in (await db.execute(select(KpiDefinition)
                                                   .order_by(KpiDefinition.name))).scalars()]


@router.post("/kpis", status_code=201)
async def create_kpi(body: KpiIn, db: AsyncSession = Depends(get_db), user: User = Depends(EDITORS)):
    if (await db.execute(select(KpiDefinition.id).where(KpiDefinition.name == body.name))).first():
        raise HTTPException(409, "A KPI with this name already exists")
    k = KpiDefinition(**_kpi_fields(body), owner_id=user.id)
    db.add(k)
    await db.commit()
    await db.refresh(k)
    return _kpi_out(k)


@router.get("/kpis/scorecard")
async def kpi_scorecard(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    out = []
    for k in (await db.execute(select(KpiDefinition).order_by(KpiDefinition.name)
                               .limit(200))).scalars():
        out.append(await K.evaluate(db, k, await W.kpi_scope(db, user, k)))
    counts = {z: sum(1 for e in out if e["zone"] == z) for z in K.ZONES}
    return {"kpis": out, "zones": counts}


@router.get("/kpis/{kpi_id}/evaluate")
async def evaluate_kpi(kpi_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    k = await db.get(KpiDefinition, kpi_id)
    if k is None:
        raise HTTPException(404, "KPI not found")
    return await K.evaluate(db, k, await W.kpi_scope(db, user, k))


@router.put("/kpis/{kpi_id}")
async def update_kpi(kpi_id: int, body: KpiIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(EDITORS)):
    k = await db.get(KpiDefinition, kpi_id)
    if k is None:
        raise HTTPException(404, "KPI not found")
    clash = (await db.execute(select(KpiDefinition.id).where(
        KpiDefinition.name == body.name, KpiDefinition.id != kpi_id))).first()
    if clash:
        raise HTTPException(409, "A KPI with this name already exists")
    for f, v in _kpi_fields(body).items():
        setattr(k, f, v)
    await db.commit()
    await db.refresh(k)
    return _kpi_out(k)


@router.delete("/kpis/{kpi_id}", status_code=204)
async def delete_kpi(kpi_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(EDITORS)):
    k = await db.get(KpiDefinition, kpi_id)
    if k is None:
        raise HTTPException(404, "KPI not found")
    await db.delete(k)
    await db.commit()
