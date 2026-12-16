"""The central poller's view of its remote nodes (Task 10.1).

Runs inside poller_worker. Every CHECK_SECONDS it re-resolves placements;
when the set of devices the central poller should poll changes (an
assignment was edited, a node went silent and its work failed over to
central, or came back) it asks the scheduler to re-plan. Node health
transitions are written to the audit trail as `poller.failover` and
`poller.recovered`, so "who was watching this device on Tuesday night" has
an answer.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.pollers import assign

log = logging.getLogger("poller")
CHECK_SECONDS = 30


class Watcher:
    def __init__(self, scheduler=None):
        self.scheduler = scheduler
        self.central: set[int] | None = None
        self.loaded = False
        self.health: dict[int, bool] = {}

    async def load_snapshot(self):
        """The scheduler's loader: the central plan, without other pollers' devices."""
        from app.collection.scheduler import load_snapshot
        from app.core.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            ids = await assign.central_devices(session)
        self.central, self.loaded = ids, True
        return await load_snapshot(device_ids=ids)

    async def check(self, now: datetime | None = None) -> bool:
        """Returns True when a re-plan was requested."""
        from app import audit
        from app.core.database import AsyncSessionLocal
        now = now or datetime.now(timezone.utc)
        async with AsyncSessionLocal() as session:
            nodes, rules, devices, membership = await assign.load(session)
            placed = assign.resolve(nodes, rules, devices, membership, now)
            if not nodes and not any(z == "ot" for _, _, z in devices):
                central = None
            else:
                central = {d for d, p in placed.items() if p.effective is None and p.polled}
            events = []
            for n in nodes.values():
                h = assign.healthy(n, now)
                prev = self.health.get(n.id)
                self.health[n.id] = h
                if prev is None or prev == h or not n.enabled:
                    continue
                owned = [p for p in placed.values() if p.owner == n.id]
                moved: dict = {}
                for p in owned:
                    key = "unpolled" if not p.polled else (
                        "central" if p.effective is None else nodes[p.effective].name)
                    moved[key] = moved.get(key, 0) + 1
                events.append(("poller.recovered" if h else "poller.failover", n, {
                    "role": n.role, "devices": len(owned),
                    "now_polled_by": moved,
                    "last_heartbeat_at": n.last_heartbeat_at.isoformat() if n.last_heartbeat_at else None,
                }))
            for action, n, detail in events:
                await audit.record(session, action, actor=audit.system_actor(),
                                   object_type="poller_node", object_id=str(n.id),
                                   object_label=n.name, detail=detail)
                log.warning(f"Poller node {n.name}: {action.split('.')[1]} ({detail['devices']} devices)")
            if events:
                await session.commit()
        changed = self.loaded and central != self.central
        if changed and self.scheduler is not None:
            log.info("Poller assignment changed; re-planning")
            self.scheduler.request_replan()
        return changed
