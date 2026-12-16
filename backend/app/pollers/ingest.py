"""Results from remote pollers and OT edges, applied by the central poller.

Both transports end here: a remote poller's HTTPS batch (Task 10.1) and an
OT edge's one-way diode stream (Task 10.2) are stored as `collect_batches`
rows, and the central poller drains them through the same
`Scheduler.process_batch` its own results go through -- the same metric
rows, device transitions, alarms and live updates, with no second copy of
that logic. The edge decides up/down itself (it saw the pings); the decision
travels as `status` and is applied as-is.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.collection.contract import COMPONENTS, CollectResult

log = logging.getLogger("poller")

MAX_ITEMS = 20000
MAX_METRICS_PER_ITEM = 5000
PROCESSED_KEEP_DAYS = 7


def _now():
    return datetime.now(timezone.utc)


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _dt(v) -> datetime | None:
    if v is None or isinstance(v, datetime):
        return v
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _jsonable(v):
    return json.loads(json.dumps(v, default=_iso))


# ── item codec ──────────────────────────────────────────────────────────────

def encode_item(device_id: int, component: str, interval: int, at: datetime,
                result: CollectResult, status: str | None = None, job: dict | None = None) -> dict:
    return {
        "device_id": device_id, "component": component, "interval": interval, "at": _iso(at),
        "status": status, "job": job,
        "result": {
            "metrics": [{"metric_name": m["metric_name"], "metric_value": m["metric_value"],
                         "labels": m.get("labels") or {}, "label_hash": m.get("label_hash") or "",
                         "timestamp": _iso(m.get("timestamp") or at)} for m in result.metrics],
            "extras": _jsonable(result.extras or {}),
            "reachable": result.reachable, "ttl": result.ttl, "snmp_ok": result.snmp_ok,
            "error": result.error,
        },
    }


class RemoteJob(SimpleNamespace):
    """Quacks like scheduler.Job for process_batch; never scheduled."""


def decode_item(d: dict, node_id: int | None = None):
    """(job, at, CollectResult) for Scheduler.process_batch; raises ValueError if malformed."""
    component = d.get("component")
    if component not in COMPONENTS:
        raise ValueError(f"unknown component {component!r}")
    dev_id = int(d["device_id"])
    at = _dt(d["at"])
    if at is None:
        raise ValueError("missing time")
    r = d.get("result") or {}
    metrics = []
    for m in (r.get("metrics") or [])[:MAX_METRICS_PER_ITEM]:
        value = m.get("metric_value")
        if value is not None and not isinstance(value, (int, float)):
            continue
        metrics.append({"timestamp": _dt(m.get("timestamp")) or at, "device_id": dev_id,
                        "metric_name": str(m["metric_name"])[:100], "metric_value": value,
                        "labels": m.get("labels") or {}, "label_hash": str(m.get("label_hash") or "")[:32]})
    extras = dict(r.get("extras") or {})
    if d.get("status") in ("up", "down"):
        extras["decided_status"] = d["status"]
    result = CollectResult(metrics=metrics, extras=extras, reachable=r.get("reachable"),
                           ttl=r.get("ttl"), snmp_ok=r.get("snmp_ok"), error=r.get("error"))
    interval = int(d.get("interval") or 60)
    spec = SimpleNamespace(device_id=dev_id, component=component, interval=interval,
                           key=("remote", node_id, dev_id, component), label=component)
    # next_due -inf: Scheduler.bring_forward never reschedules a remote job.
    job = RemoteJob(spec=spec, next_due=float("-inf"), version=0, remote=True,
                    status=d.get("job"))
    return job, at, result


# ── inbox ───────────────────────────────────────────────────────────────────

def validate_body(body: dict) -> None:
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    bid = body.get("batch_id")
    if not isinstance(bid, str) or not 1 <= len(bid) <= 64:
        raise ValueError("batch_id must be a string of 1-64 characters")
    items = body.get("items") or []
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f"items must be a list of at most {MAX_ITEMS}")
    if not isinstance(body.get("runs") or [], list) or not isinstance(body.get("syslog") or [], list):
        raise ValueError("runs and syslog must be lists")


async def store_batch(session, node_id: int, body: dict, *, source: str = "https",
                      via: str | None = None) -> bool:
    """Queue a batch for the poller. False when this batch id was already received."""
    validate_body(body)
    items = body.get("items") or []
    stmt = pg_insert(_batch_table()).values(
        node_id=node_id, batch_id=body["batch_id"], via=via, source=source,
        received_at=_now(), item_count=len(items) + len(body.get("syslog") or []),
        payload={"items": items, "syslog": body.get("syslog") or [],
                 "runs": body.get("runs") or []},
    ).on_conflict_do_nothing(constraint="uq_collect_batch").returning(_batch_table().c.id)
    created = (await session.execute(stmt)).scalar_one_or_none() is not None
    await upsert_runs(session, node_id, body.get("runs") or [])
    return created


def _batch_table():
    from app.models.poller_node import CollectBatch
    return CollectBatch.__table__


async def upsert_runs(session, node_id: int, runs: list) -> int:
    """Merge a node's observation windows into poller_runs (per-node, by run_key)."""
    from app.models.availability import PollerRun
    n = 0
    now = _now()
    for r in runs[:50]:
        try:
            key = str(r["run_key"])[:64]
            start, seen = _dt(r["started_at"]), _dt(r["last_seen_at"])
        except Exception:
            continue
        if not key or start is None or seen is None or seen < start:
            continue
        # A node's clock cannot claim to have watched the future.
        seen = min(seen, now + timedelta(seconds=60))
        t = PollerRun.__table__
        stmt = pg_insert(t).values(node_id=node_id, run_key=key, started_at=start,
                                   last_seen_at=seen, cycles=int(r.get("cycles") or 0))
        stmt = stmt.on_conflict_do_update(
            constraint="uq_poller_runs_node_key",
            set_={"last_seen_at": func_greatest(t.c.last_seen_at, stmt.excluded.last_seen_at),
                  "started_at": func_least(t.c.started_at, stmt.excluded.started_at),
                  "cycles": stmt.excluded.cycles})
        await session.execute(stmt)
        n += 1
    return n


def func_greatest(a, b):
    from sqlalchemy import func
    return func.greatest(a, b)


def func_least(a, b):
    from sqlalchemy import func
    return func.least(a, b)


# ── drain (runs in poller_worker) ───────────────────────────────────────────

async def _write_syslog(session, rows: list[dict], allowed: set[int], redis=None) -> int:
    from app.models.syslog import Syslog
    written = 0
    for s in rows[:5000]:
        try:
            dev_id = int(s["device_id"])
            if dev_id not in allowed:
                continue
            at = _dt(s.get("at")) or _now()
            session.add(Syslog(timestamp=at, device_id=dev_id, facility=s.get("facility"),
                               severity=str(s.get("severity") or "info")[:20],
                               message=str(s.get("message") or "")[:8000],
                               app_name=(s.get("app_name") or None) and str(s["app_name"])[:48],
                               msgid=(s.get("msgid") or None) and str(s["msgid"])[:64]))
            written += 1
        except Exception:
            continue
    return written


async def _syslog_alarms(rows: list[dict], allowed: set[int], redis) -> None:
    from app.alarms.contract import AlarmEvent, Severity, raise_alarm
    from syslog_receiver import syslog_dedup_key
    for s in rows[:5000]:
        try:
            dev_id = int(s["device_id"])
            sev = Severity.from_syslog(int(s.get("severity_num", 6)))
        except Exception:
            continue
        if dev_id not in allowed or sev is None:
            continue
        msg = str(s.get("message") or "")
        await raise_alarm(AlarmEvent(
            source="syslog", device_id=dev_id, severity=sev,
            message=f"Syslog {str(s.get('severity') or '').upper()}: {msg[:200]}",
            at=_dt(s.get("at")) or _now(), rule_ref="syslog",
            dedup_key=syslog_dedup_key(dev_id, sev, msg)), redis=redis)


async def drain(scheduler, limit: int = 20) -> int:
    """Apply queued batches in arrival order. Returns how many were processed."""
    from app.core.database import AsyncSessionLocal
    from app.models.poller_node import CollectBatch, PollerNode
    from app.pollers import assign

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            select(CollectBatch.id, CollectBatch.node_id).where(CollectBatch.processed_at.is_(None))
            .order_by(CollectBatch.id).limit(limit))).all()
        if not rows:
            return 0
        placed = await assign.placements(session)
    allowed_by_node: dict[int, set[int]] = {}
    for _, node_id in rows:
        if node_id not in allowed_by_node:
            allowed_by_node[node_id] = {d for d, p in placed.items() if node_id in p.chain}

    done = 0
    for batch_pk, node_id in rows:
        allowed = allowed_by_node[node_id]
        async with AsyncSessionLocal() as session:
            batch = await session.get(CollectBatch, batch_pk)
            payload = batch.payload or {}
            error = None
            rejected = 0
            decoded = []
            for d in payload.get("items") or []:
                try:
                    job, at, result = decode_item(d, node_id)
                except Exception:
                    rejected += 1
                    continue
                if job.spec.device_id not in allowed:
                    rejected += 1
                    continue
                decoded.append((job, at, result))
            syslog = payload.get("syslog") or []
            try:
                await _write_syslog(session, syslog, allowed)
                batch.processed_at = _now()
                batch.rejected = rejected
                batch.payload = None
                await session.execute(update(PollerNode).where(PollerNode.id == node_id)
                                      .values(last_batch_at=_now()))
                await session.commit()
            except Exception as e:
                await session.rollback()
                error = repr(e)[:1000]
        # Results are applied outside that transaction, in the scheduler's own
        # sessions, exactly as for the central poller's results.
        if error is None:
            for i in range(0, len(decoded), 500):
                try:
                    await scheduler.process_batch(decoded[i:i + 500])
                except Exception as e:
                    error = repr(e)[:1000]
                    log.error(f"Remote batch {batch_pk} from node {node_id} failed: {e!r}")
            if syslog and getattr(scheduler, "redis", None) is not None:
                try:
                    await _syslog_alarms(syslog, allowed, scheduler.redis)
                except Exception as e:
                    log.warning(f"Remote syslog alarms for batch {batch_pk} failed: {e!r}")
        if error is not None:
            async with AsyncSessionLocal() as session:
                await session.execute(update(CollectBatch).where(CollectBatch.id == batch_pk)
                                      .values(processed_at=_now(), error=error, payload=None,
                                              rejected=rejected))
                await session.commit()
        if rejected:
            log.warning(f"Remote batch {batch_pk} from node {node_id}: {rejected} item(s) rejected")
        done += 1
    return done


async def prune(days: int = PROCESSED_KEEP_DAYS) -> int:
    from sqlalchemy import delete

    from app.core.database import AsyncSessionLocal
    from app.models.poller_node import CollectBatch
    async with AsyncSessionLocal() as session:
        r = await session.execute(delete(CollectBatch).where(
            CollectBatch.processed_at < _now() - timedelta(days=days)))
        await session.commit()
        return r.rowcount or 0
