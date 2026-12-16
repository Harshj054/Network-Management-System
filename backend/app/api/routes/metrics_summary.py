"""Summary series, traffic aggregation and rollup status (RFP #23, #17).

    GET  /api/metrics/series                 one device's series over a preset or range
    GET  /api/metrics/aggregate              traffic per interface/device/group/branch/location
    GET  /api/metrics/aggregate/series       the summed traffic of one scope over time
    GET  /api/metrics/rollup-status          tiers, lag, retention, sizes (admin)
    POST /api/metrics/rollups/rebuild        re-summarise a range (admin, audited)

Everything is scoped to the devices the caller may see.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user, require_role
from app.collection.loaders import estate_slowest_interval
from app.core.access import allowed_device_ids, branch_device_ids, ensure_device_access, load_membership
from app.core.config import settings
from app.core.database import get_db
from app.metrics import aggregate as agg
from app.metrics.query import earliest, label_hashes_for, series_rows, tier_state
from app.metrics.rollup import REBUILD_LAST_KEY, REBUILD_QUEUE, STATUS_KEY
from app.metrics.tiers import (
    PRESETS, TIER_BY_KEY, TIERS, is_rolled_up, pick_tier, retention_summary,
)
from app.models.device import Device
from app.models.subnet_group import SubnetBranch, SubnetGroup
from app.models.user import User

log = logging.getLogger(__name__)
router = APIRouter(prefix="/metrics", tags=["metrics"])

TIER_ORDER = ("raw", "5m", "1h", "1d")
MAX_SPAN = timedelta(days=366 * 5)
MAX_METRICS = 12


def resolve_range(preset: str | None, start: datetime | None, end: datetime | None,
                  tier: str | None = None) -> tuple[datetime, datetime, str]:
    now = datetime.now(timezone.utc)
    if preset:
        if preset not in PRESETS:
            raise HTTPException(422, detail=f"preset must be one of {', '.join(PRESETS)}")
        span, preset_tier = PRESETS[preset]
        end = now
        start = end - span
        chosen = preset_tier
    else:
        end = (end or now).astimezone(timezone.utc)
        start = (start or end - timedelta(hours=1)).astimezone(timezone.utc)
        if start >= end:
            raise HTTPException(422, detail="start must be before end")
        if end - start > MAX_SPAN:
            raise HTTPException(422, detail="The range may be at most 5 years")
        chosen = pick_tier(start, end)
    if tier:
        if tier not in TIER_ORDER:
            raise HTTPException(422, detail=f"tier must be one of {', '.join(TIER_ORDER)}")
        chosen = tier
    return start, end, chosen


async def _gap(db: AsyncSession) -> timedelta:
    slowest = await estate_slowest_interval(db, ("interfaces",))
    return timedelta(seconds=max(600, 2.5 * slowest))


def _point(r) -> dict:
    return {"t": r.bucket.isoformat(), "avg": r.avg, "min": r.min, "max": r.max,
            "last": r.last, "samples": r.samples}


# ── /series ─────────────────────────────────────────────────────────────────

@router.get("/series")
async def get_series(
    device_id: int,
    metrics: str = Query(..., description="Comma-separated, e.g. cpu_utilization,memory_utilization or if_in_bps"),
    interface: str | None = None,
    mount: str | None = None,
    preset: str | None = Query(None, description="day | week | month | year (rolling, ending now)"),
    start: datetime | None = None,
    end: datetime | None = None,
    tier: str | None = Query(None, description="Force raw | 5m | 1h | 1d"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Summarised series for one device. Each point carries avg, min, max and
    the last value of its bucket; raw points (ranges up to 6 h) are
    one-minute buckets. Falls back to a coarser tier when the chosen one
    holds nothing for the range (older than its retention)."""
    await ensure_device_access(db, user, device_id)
    names = [m.strip() for m in metrics.split(",") if m.strip()][:MAX_METRICS]
    if not names:
        raise HTTPException(422, detail="Name at least one metric")
    not_summarised = [n for n in names if not is_rolled_up(n)]
    start, end, chosen = resolve_range(preset, start, end, tier)
    if not_summarised and chosen != "raw":
        raise HTTPException(422, detail=f"Not kept in summaries: {', '.join(not_summarised)}")

    label_hashes = None
    if interface or mount:
        key, value = ("interface", interface) if interface else ("mount", mount)
        label_hashes = await label_hashes_for(db, device_id, key, value)
        if not label_hashes:
            return _series_response(chosen, start, end, [])

    gap = await _gap(db)
    tried = TIER_ORDER[TIER_ORDER.index(chosen):]
    rows = []
    for t in tried:
        rows = await series_rows(db, t, start, end, device_ids=[device_id], metric_names=names,
                                 label_hashes=label_hashes, gap=gap)
        if rows:
            chosen = t
            break
    return _series_response(chosen, start, end, rows)


def _series_response(tier: str, start, end, rows) -> dict:
    grouped: dict = {}
    for r in rows:
        s = grouped.setdefault((r.metric_name, r.label_hash), {
            "metric": r.metric_name, "label_hash": r.label_hash, "labels": r.labels, "points": []})
        s["points"].append(_point(r))
    return {
        "tier": tier,
        "bucket_seconds": 60 if tier == "raw" else TIER_BY_KEY[tier].seconds,
        "start": start.isoformat(), "end": end.isoformat(),
        "data_from": min((r.bucket for r in rows), default=None),
        "series": list(grouped.values()),
    }


# ── /aggregate ──────────────────────────────────────────────────────────────

GROUP_BY = ("interface", "device", "group", "branch", "location")


async def _base_devices(db, user, group_id, branch_id, location) -> tuple[set[int], set[int] | None]:
    visible = await allowed_device_ids(db, user)
    if group_id is not None:
        members = (await load_membership(db)).get(group_id)
        if members is None:
            raise HTTPException(404, detail="Group not found")
        ids = set(members)
        if branch_id is not None:
            ids &= await branch_device_ids(db, group_id, branch_id)
    else:
        ids = set((await db.execute(select(Device.id))).scalars().all())
    if location:
        want = agg.normalise_location(location)
        rows = (await db.execute(select(Device.id, Device.location))).all()
        ids &= {d for d, loc in rows if agg.normalise_location(loc) == want}
    if visible is not None:
        ids &= visible
    return ids, visible


async def _device_labels(db, ids) -> dict[int, str]:
    if not ids:
        return {}
    rows = (await db.execute(select(Device).where(Device.id.in_(ids)))).scalars().all()
    return {d.id: d.label for d in rows}


def _traffic_tier(tier: str) -> str:
    # Traffic is only kept as rates in the summaries; ranges short enough
    # for raw are served from the 5-minute tier.
    return "5m" if tier == "raw" else tier


@router.get("/aggregate")
async def get_aggregate(
    group_by: str = Query("group", description=" | ".join(GROUP_BY)),
    preset: str | None = Query("week"),
    start: datetime | None = None,
    end: datetime | None = None,
    group_id: int | None = None,
    branch_id: int | None = None,
    location: str | None = None,
    interfaces: str | None = Query(None, description="Optional name filter, e.g. Gi*,Te*"),
    top: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Average, minimum, maximum and 95th percentile of inbound and outbound
    throughput (bit/s), per interface, device, group, branch or location."""
    if group_by not in GROUP_BY:
        raise HTTPException(422, detail=f"group_by must be one of {', '.join(GROUP_BY)}")
    if group_by == "branch" and group_id is None:
        raise HTTPException(422, detail="Grouping by branch needs a group_id")
    start, end, tier = resolve_range(preset if not (start or end) else None, start, end)
    tier = _traffic_tier(tier)
    include = agg.include_patterns(interfaces)
    base, visible = await _base_devices(db, user, group_id, branch_id, location)

    rows: list[dict] = []
    if group_by == "interface":
        stats = await agg.interface_stats(db, tier, start, end, base, include)
        labels = await _device_labels(db, {s["device_id"] for s in stats})
        for s in stats:
            rows.append({"key": f"interface:{s['device_id']}:{s['interface']}",
                         "label": s["interface"], "device_id": s["device_id"],
                         "device": labels.get(s["device_id"]), "devices": 1, **{
                             k: v for k, v in s.items() if k not in ("device_id", "interface")}})
    else:
        buckets = await agg.device_buckets(db, tier, start, end, base, include)
        if group_by == "device":
            labels = await _device_labels(db, set(buckets))
            scopes = [agg.Scope(f"device:{d}", labels.get(d, f"Device #{d}"), {d}) for d in buckets]
        elif group_by == "group":
            scopes = await agg.group_scopes(db, visible)
            if group_id is not None:
                scopes = [s for s in scopes if s.key == f"group:{group_id}"]
        elif group_by == "branch":
            scopes = await agg.branch_scopes(db, group_id, visible)
        else:
            scopes = await agg.location_scopes(db, visible)
        for sc in scopes:
            ids = sc.device_ids & base
            with_data = [d for d in ids if d in buckets]
            row = {"key": sc.key, "label": sc.label, "devices": len(ids),
                   "devices_with_data": len(with_data),
                   **agg.summarise(agg.summed(buckets, with_data))}
            if group_by == "device":
                row["device_id"] = next(iter(sc.device_ids))
            rows.append(row)

    rows.sort(key=lambda r: -((r.get("in_avg") or 0) + (r.get("out_avg") or 0)))
    return {
        "group_by": group_by, "tier": tier,
        "bucket_seconds": TIER_BY_KEY[tier].seconds,
        "start": start.isoformat(), "end": end.isoformat(),
        "interfaces_filter": include, "total": len(rows), "rows": rows[:top],
    }


async def _scope_devices(db, user, scope: str) -> tuple[str, set[int]]:
    kind, _, value = scope.partition(":")
    visible = await allowed_device_ids(db, user)
    if kind == "device":
        dev_id = int(value)
        await ensure_device_access(db, user, dev_id)
        dev = await db.get(Device, dev_id)
        if dev is None:
            raise HTTPException(404, detail="Device not found")
        return dev.label, {dev_id}
    if kind == "group":
        gid = int(value)
        group = await db.get(SubnetGroup, gid)
        if group is None:
            raise HTTPException(404, detail="Group not found")
        ids = set((await load_membership(db)).get(gid, set()))
        label = group.name
    elif kind == "branch":
        branch = await db.get(SubnetBranch, int(value))
        if branch is None:
            raise HTTPException(404, detail="Branch not found")
        members = (await load_membership(db)).get(branch.group_id, set())
        ids = await branch_device_ids(db, branch.group_id, branch.id) & members
        label = branch.name
    elif kind == "location":
        want = agg.normalise_location(value)
        rows = (await db.execute(select(Device.id, Device.location))).all()
        ids = {d for d, loc in rows if agg.normalise_location(loc) == want}
        label = next((" ".join(loc.split()) for d, loc in rows if d in ids), value)
    else:
        raise HTTPException(422, detail="scope must be device:<id>, group:<id>, branch:<id> or location:<name>")
    if visible is not None:
        ids &= visible
    return label, ids


@router.get("/aggregate/series")
async def get_aggregate_series(
    scope: str = Query(..., description="device:<id> | group:<id> | branch:<id> | location:<name>"),
    preset: str | None = Query("week"),
    start: datetime | None = None,
    end: datetime | None = None,
    interfaces: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Summed inbound and outbound throughput of a scope, bucket by bucket."""
    try:
        label, ids = await _scope_devices(db, user, scope)
    except ValueError:
        raise HTTPException(422, detail="Malformed scope")
    start, end, tier = resolve_range(preset if not (start or end) else None, start, end)
    tier = _traffic_tier(tier)
    include = agg.include_patterns(interfaces)
    buckets = await agg.device_buckets(db, tier, start, end, ids, include)
    total = agg.summed(buckets, [d for d in ids if d in buckets])
    times = sorted(set(total["if_in_bps"]) | set(total["if_out_bps"]))
    return {
        "scope": scope, "label": label, "tier": tier,
        "bucket_seconds": TIER_BY_KEY[tier].seconds,
        "start": start.isoformat(), "end": end.isoformat(),
        "devices": len(ids), "devices_with_data": sum(1 for d in ids if d in buckets),
        "points": [{"t": t.isoformat(), "in_bps": total["if_in_bps"].get(t),
                    "out_bps": total["if_out_bps"].get(t)} for t in times],
        "summary": agg.summarise(total),
    }


# ── Rollup status and rebuild ───────────────────────────────────────────────

async def _redis_json(key: str):
    try:
        client = aioredis.from_url(settings.REDIS_URL)
        try:
            raw = await client.get(key)
        finally:
            await client.aclose()
        return json.loads(raw) if raw else None
    except Exception:
        return None


@router.get("/rollup-status")
async def rollup_status(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin"])),
):
    """Read-only: how far each tier has been summarised, how long each
    detail level is kept (set in .env), and how much disk each takes."""
    state = await tier_state(db)
    now = datetime.now(timezone.utc)
    sizes = dict((await db.execute(text("""
        SELECT 'raw', COALESCE(sum(pg_total_relation_size(relid)), 0)
        FROM pg_partition_tree('metrics') WHERE isleaf
        UNION ALL SELECT '5m', pg_total_relation_size('metric_rollups_5m')
        UNION ALL SELECT '1h', pg_total_relation_size('metric_rollups_1h')
        UNION ALL SELECT '1d', pg_total_relation_size('metric_rollups_1d')
    """))).all())
    partitions = (await db.execute(text(
        "SELECT count(*) FROM pg_partition_tree('metrics') WHERE isleaf AND level > 0"))).scalar()
    retention = retention_summary()
    tiers = [{
        "tier": "raw", "retention_days": retention["raw"], "bytes": int(sizes.get("raw") or 0),
        "oldest": await earliest(db, "raw"), "done_until": None, "lag_seconds": None,
    }]
    for t in TIERS:
        done = state.get(t.key)
        tiers.append({
            "tier": t.key, "bucket_seconds": t.seconds, "retention_days": retention[t.key],
            "bytes": int(sizes.get(t.key) or 0), "oldest": await earliest(db, t.key),
            "done_until": done, "lag_seconds": int((now - done).total_seconds()) if done else None,
        })
    return {
        "tiers": tiers,
        "raw_partitions": partitions,
        "worker": await _redis_json(STATUS_KEY),
        "last_rebuild": await _redis_json(REBUILD_LAST_KEY),
        "timezone": "Asia/Kolkata",
    }


class RebuildIn(BaseModel):
    start: datetime
    end: datetime


@router.post("/rollups/rebuild", status_code=status.HTTP_202_ACCEPTED)
async def rebuild_rollups(
    body: RebuildIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
):
    """Queue a re-summary of every tier over a range. The rollup worker runs
    it within a minute; each tier is rebuilt only as far back as its source
    still has data."""
    start = body.start.astimezone(timezone.utc) if body.start.tzinfo else body.start.replace(tzinfo=timezone.utc)
    end = body.end.astimezone(timezone.utc) if body.end.tzinfo else body.end.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    end = min(end, now)
    if start >= end:
        raise HTTPException(422, detail="start must be before end (and in the past)")
    if end - start > timedelta(days=400):
        raise HTTPException(422, detail="Rebuild at most 400 days at a time")
    job = {"start": start.isoformat(), "end": end.isoformat(),
           "requested_by": user.username, "requested_at": now.isoformat()}
    try:
        client = aioredis.from_url(settings.REDIS_URL)
        try:
            await client.rpush(REBUILD_QUEUE, json.dumps(job))
        finally:
            await client.aclose()
    except Exception:
        log.exception("Could not queue a rollup rebuild")
        raise HTTPException(503, detail="The rollup worker could not be reached; try again shortly")
    await audit.record(
        db, "metrics.rollup_rebuild",
        object_type="metric_rollups", object_id="all", object_label="Metric summaries",
        detail={"start": job["start"], "end": job["end"]},
    )
    await db.commit()
    return {"queued": True, **job}
