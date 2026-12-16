"""Device parents for alarm correlation (decision 16): set by hand, one per
device, no cycles, at most five levels deep. "Suggest parents" proposes,
from the discovered topology, what a person then accepts."""
from __future__ import annotations

from collections import deque

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alarms.pipeline import MAX_PARENT_DEPTH
from app.models.device import Device


async def check_parent(db: AsyncSession, device_id: int, parent_id: int | None,
                       pending: dict[int, int | None] | None = None) -> None:
    """422 if `parent_id` can't be `device_id`'s parent.

    `pending` holds parents being set in the same request (bulk), so a
    cycle made of two new links is caught too.
    """
    if parent_id is None:
        return
    if parent_id == device_id:
        raise HTTPException(422, detail="A device cannot be its own parent")
    if await db.get(Device, parent_id) is None:
        raise HTTPException(404, detail="Parent device not found")
    parents = dict((await db.execute(select(Device.id, Device.parent_device_id))).all())
    parents.update(pending or {})
    parents[device_id] = parent_id
    seen = {device_id}
    current = parent_id
    depth = 1
    while current is not None:
        if current in seen:
            raise HTTPException(422, detail="That parent would make a loop: the chosen parent "
                                            "already sits below this device")
        seen.add(current)
        current = parents.get(current)
        depth += 1
    if depth - 1 > MAX_PARENT_DEPTH + 1:
        raise HTTPException(422, detail=f"Parent chains are limited to {MAX_PARENT_DEPTH} levels")


def suggest(links: list[tuple[int, int]], roots: list[int], known: set[int]) -> dict[int, dict]:
    """Breadth-first from the chosen core devices over undirected links.

    Each device reached gets the neighbour it was first reached from as its
    suggested parent, with the hop count. Roots get none. Links have no
    direction, so the root choice is what gives them one.
    """
    adj: dict[int, set[int]] = {}
    for a, b in links:
        if a == b:
            continue
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    out: dict[int, dict] = {}
    seen = set(roots)
    queue = deque((r, 0) for r in roots if r in known)
    while queue:
        node, hops = queue.popleft()
        for nxt in sorted(adj.get(node, ())):
            if nxt in seen or nxt not in known:
                continue
            seen.add(nxt)
            out[nxt] = {"parent_device_id": node, "hops": hops + 1}
            queue.append((nxt, hops + 1))
    return out
