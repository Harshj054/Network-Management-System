"""Interface operational state history (Task 3.3, RFP #21).

`if_oper_status` arrives as a sample on every interface poll. This keeps
only the changes, one row per transition, the way `device_state_changes`
does for reachability, so a link's up and down periods can be measured
without scanning raw samples.

Hooked into the K2 collector output by the scheduler (`observe`). The last
known state per interface is kept in memory and primed from the table at
start-up, so a restart records nothing new for an interface that has not
changed.

    python -m app.sla.interface_state --backfill [--days 30]

rebuilds the history from the raw samples still held (run once, after the
migration; it refuses if the table already has rows).
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import insert, text

log = logging.getLogger("nms.interface_state")

# IF-MIB ifOperStatus.
OPER = {1: "up", 2: "down", 3: "testing", 4: "unknown", 5: "dormant", 6: "notPresent",
        7: "lowerLayerDown"}
# What a link SLA counts as unavailable. Dormant is a standby link waiting
# to be used, which is available; testing and unknown are not evidence.
DOWN = frozenset({"down", "notPresent", "lowerLayerDown"})
UP = frozenset({"up", "dormant"})


def state_of(value) -> str:
    try:
        return OPER.get(int(value), "unknown")
    except (TypeError, ValueError):
        return "unknown"


def availability_state(state: str | None) -> str:
    """up | down | unknown, for SLA arithmetic."""
    if state in UP:
        return "up"
    if state in DOWN:
        return "down"
    return "unknown"


class InterfaceStateTracker:
    def __init__(self):
        self.last: dict[tuple[int, str], str] | None = None

    async def prime(self, session) -> None:
        rows = (await session.execute(text("""
            SELECT DISTINCT ON (device_id, interface) device_id, interface, state
            FROM interface_state_changes
            ORDER BY device_id, interface, changed_at DESC
        """))).all()
        self.last = {(d, i): s for d, i, s in rows}

    def changes(self, metrics: list[dict]) -> list[dict]:
        """Transition rows for these samples (updates the memory)."""
        out = []
        for m in metrics:
            if m.get("metric_name") != "if_oper_status":
                continue
            iface = (m.get("labels") or {}).get("interface")
            if not iface:
                continue
            iface = str(iface).replace(chr(0), "")[:255]
            key = (m["device_id"], iface)
            state = state_of(m.get("metric_value"))
            prev = self.last.get(key)
            if prev == state:
                continue
            self.last[key] = state
            try:
                oper = int(m.get("metric_value"))
            except (TypeError, ValueError):
                oper = None
            out.append({"device_id": m["device_id"], "interface": iface, "state": state,
                        "oper_status": oper, "previous_state": prev,
                        "changed_at": m.get("timestamp") or datetime.now(timezone.utc)})
        return out

    async def observe(self, metrics: list[dict], session_factory=None) -> list[dict]:
        """Record the transitions in `metrics`; returns them."""
        from app.core.database import AsyncSessionLocal
        from app.models.sla import InterfaceStateChange
        if not any(m.get("metric_name") == "if_oper_status" for m in metrics):
            return []
        factory = session_factory or AsyncSessionLocal
        async with factory() as session:
            if self.last is None:
                await self.prime(session)
            rows = self.changes(metrics)
            if rows:
                try:
                    await session.execute(insert(InterfaceStateChange), rows)
                    await session.commit()
                except Exception as e:
                    # A device deleted mid-cycle: forget, and try again next time.
                    await session.rollback()
                    for r in rows:
                        self.last.pop((r["device_id"], r["interface"]), None)
                    log.warning("interface state insert failed: %r", e)
                    return []
        return rows


async def backfill(session, days: int = 30) -> int:
    """Fill an empty history from raw if_oper_status samples (window function)."""
    have = (await session.execute(text("SELECT count(*) FROM interface_state_changes"))).scalar()
    if have:
        raise RuntimeError("interface_state_changes is not empty; refusing to backfill")
    since = datetime.now(timezone.utc) - timedelta(days=days)
    result = await session.execute(text("""
        WITH s AS (
          SELECT m.device_id, m.labels->>'interface' AS interface,
                 CASE m.metric_value::int
                   WHEN 1 THEN 'up' WHEN 2 THEN 'down' WHEN 3 THEN 'testing'
                   WHEN 5 THEN 'dormant' WHEN 6 THEN 'notPresent'
                   WHEN 7 THEN 'lowerLayerDown' ELSE 'unknown' END AS state,
                 m.metric_value::int AS oper, m.timestamp
          FROM metrics m
          JOIN devices d ON d.id = m.device_id
          WHERE m.metric_name = 'if_oper_status' AND m.timestamp >= :since
            AND m.labels ? 'interface'
        ), l AS (
          SELECT *, lag(state) OVER (PARTITION BY device_id, interface ORDER BY timestamp) AS prev
          FROM s
        )
        INSERT INTO interface_state_changes
               (device_id, interface, state, oper_status, previous_state, changed_at)
        SELECT device_id, left(interface, 255), state, oper, prev, timestamp
        FROM l WHERE prev IS DISTINCT FROM state
    """), {"since": since})
    await session.commit()
    return result.rowcount or 0


async def _main(args) -> None:
    from app.core.database import AsyncSessionLocal, engine
    try:
        async with AsyncSessionLocal() as session:
            n = await backfill(session, args.days)
        print(f"recorded {n} interface state changes from the last {args.days} days")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--backfill", action="store_true", required=True)
    p.add_argument("--days", type=int, default=30)
    asyncio.run(_main(p.parse_args()))
