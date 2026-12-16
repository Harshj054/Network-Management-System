"""Designed topology — the user-built network map.

A deliberate sibling of `topology.py`, not an extension of it. That file and
the discovered graph it serves stay untouched: designed edges reference
topology_map_nodes.id rather than devices.id, so they cannot appear in
GET /topology/links no matter what anyone does here.

v1 exposes a single map. The parent row exists so adding a map switcher later
is a UI change rather than a migration of live node and edge rows.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import ACTION_ROLES, get_current_user, require_role
from app.core.access import (
    actionable_device_ids,
    allowed_device_ids,
    ensure_can_change,
    refuse_if_restricted,
)
from app.core.database import get_db
from app.models.device import Device
from app.models.topology_map import TopologyMap, TopologyMapEdge, TopologyMapNode
from app.models.user import User
from app.schemas.topology import (
    MapBulkResult,
    MapEdgeCreate,
    MapEdgeFanOut,
    MapEdgeFanOutResult,
    MapEdgeOut,
    MapNodeBulkCreate,
    MapNodeOut,
    MapOut,
    MapPositionBatch,
    MapShapeOut,
)

router = APIRouter(prefix="/topology/map", tags=["topology-map"])


async def _get_default_map(db: AsyncSession) -> TopologyMap:
    """Get-or-create the single v1 map.

    The migration seeds it; this covers a database built without migrations
    and mirrors the lazy admin-user seed in main.py.
    """
    result = await db.execute(select(TopologyMap).order_by(TopologyMap.id).limit(1))
    tmap = result.scalar_one_or_none()
    if tmap is None:
        tmap = TopologyMap(name="Default")
        db.add(tmap)
        await db.commit()
        await db.refresh(tmap)
    return tmap


async def _resolve_map(db: AsyncSession, map_id: int | None) -> TopologyMap:
    """The map a request names (Task 7.1), or the first one when it names none."""
    if map_id is None:
        return await _get_default_map(db)
    tmap = await db.get(TopologyMap, map_id)
    if tmap is None:
        raise HTTPException(status_code=404, detail="Map not found")
    return tmap


async def _load_nodes(db: AsyncSession, map_id: int) -> list[TopologyMapNode]:
    result = await db.execute(
        select(TopologyMapNode)
        .options(selectinload(TopologyMapNode.device).selectinload(Device.credentials))
        .where(TopologyMapNode.map_id == map_id)
        .order_by(TopologyMapNode.id)
    )
    return list(result.scalars().all())


@router.get("", response_model=MapOut)
async def get_map(
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """The whole canvas in one round trip, devices embedded."""
    tmap = await _resolve_map(db, map_id)
    nodes = await _load_nodes(db, tmap.id)
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        nodes = [n for n in nodes if n.device_id in scope]
    visible = {n.id for n in nodes}
    edge_result = await db.execute(
        select(TopologyMapEdge)
        .where(TopologyMapEdge.map_id == tmap.id)
        .order_by(TopologyMapEdge.id)
    )
    return MapOut(
        id=tmap.id,
        name=tmap.name,
        description=tmap.description,
        background=tmap.background or {},
        shapes=[MapShapeOut.model_validate(x) for x in tmap.shapes],
        nodes=[MapNodeOut.model_validate(n) for n in nodes],
        edges=[
            MapEdgeOut.model_validate(e) for e in edge_result.scalars().all()
            if e.source_node_id in visible and e.target_node_id in visible
        ],
    )


@router.post(
    "/nodes", response_model=MapBulkResult, status_code=status.HTTP_201_CREATED
)
async def place_nodes(
    body: MapNodeBulkCreate,
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    """Place one device or a whole subnet — always a single request.

    Devices already on the map are skipped rather than erroring, so re-dropping
    the same CIDR is harmless and still completes any missing parent links.
    """
    if not body.nodes:
        return MapBulkResult(created=[], skipped_device_ids=[], edges_created=0)

    tmap = await _resolve_map(db, map_id)

    requested = {n.device_id: n for n in body.nodes}

    # Only real devices, and only ones not already on the map.
    known = await db.execute(select(Device.id).where(Device.id.in_(requested)))
    known_ids = set(known.scalars().all())
    scope = await actionable_device_ids(db, user)
    if scope is not None:
        if not known_ids & scope:
            raise HTTPException(
                status_code=403, detail="You do not have change access to these devices",
            )
        known_ids &= scope

    placed = await db.execute(
        select(TopologyMapNode.device_id).where(TopologyMapNode.map_id == tmap.id)
    )
    placed_ids = set(placed.scalars().all())

    to_create = [d for d in requested if d in known_ids and d not in placed_ids]
    skipped = sorted(set(requested) - set(to_create))

    created: list[TopologyMapNode] = []
    for device_id in to_create:
        spec = requested[device_id]
        node = TopologyMapNode(
            map_id=tmap.id, device_id=device_id, x=spec.x, y=spec.y
        )
        db.add(node)
        created.append(node)
    await db.flush()

    edges_created = 0
    if body.parent_node_id is not None:
        parent = await db.get(TopologyMapNode, body.parent_node_id)
        if parent is None or parent.map_id != tmap.id or (
            scope is not None and parent.device_id not in scope
        ):
            raise HTTPException(status_code=404, detail="Parent node not found")

        existing = await db.execute(
            select(TopologyMapEdge.source_node_id, TopologyMapEdge.target_node_id).where(
                TopologyMapEdge.map_id == tmap.id
            )
        )
        pairs = {frozenset(p) for p in existing.all()}

        for node in created:
            if node.id == parent.id:
                continue
            if frozenset((parent.id, node.id)) in pairs:
                continue
            db.add(
                TopologyMapEdge(
                    map_id=tmap.id,
                    source_node_id=parent.id,
                    target_node_id=node.id,
                    source_handle="r",
                    target_handle="l",
                )
            )
            edges_created += 1

    await db.commit()

    hydrated = []
    if created:
        ids = [n.id for n in created]
        result = await db.execute(
            select(TopologyMapNode)
            .options(
                selectinload(TopologyMapNode.device).selectinload(Device.credentials)
            )
            .where(TopologyMapNode.id.in_(ids))
            .order_by(TopologyMapNode.id)
        )
        hydrated = [MapNodeOut.model_validate(n) for n in result.scalars().all()]

    return MapBulkResult(
        created=hydrated, skipped_device_ids=skipped, edges_created=edges_created
    )


@router.put("/positions", status_code=status.HTTP_200_OK)
async def save_positions(
    body: MapPositionBatch,
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    """Batch position save, called once per drag settle rather than per move.

    Idempotent, so the client can retry freely.
    """
    if not body.positions:
        return {"updated": 0}

    tmap = await _resolve_map(db, map_id)

    # Scope to this map up front. SQLAlchemy's bulk-update-by-primary-key form
    # takes no WHERE clause of its own, so the filter has to happen here —
    # which also means an id from another map is ignored rather than moved.
    owned = await db.execute(
        select(TopologyMapNode.id).where(
            TopologyMapNode.map_id == tmap.id,
            TopologyMapNode.id.in_([p.id for p in body.positions]),
        )
    )
    owned_ids = set(owned.scalars().all())
    scope = await actionable_device_ids(db, user)
    if scope is not None:
        in_scope = await db.execute(
            select(TopologyMapNode.id).where(TopologyMapNode.device_id.in_(scope))
        )
        owned_ids &= set(in_scope.scalars().all())

    rows = [
        {"id": p.id, "x": p.x, "y": p.y}
        for p in body.positions
        if p.id in owned_ids
    ]
    if not rows:
        return {"updated": 0}

    await db.execute(update(TopologyMapNode), rows)
    await db.commit()
    return {"updated": len(rows)}


@router.delete("/nodes/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_node(
    node_id: int,
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    """Remove a node from the canvas. The device itself is untouched."""
    node = await db.get(TopologyMapNode, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Node not found")
    await ensure_can_change(db, user, node.device_id)
    await db.delete(node)  # edges cascade
    await db.commit()


@router.delete("/nodes", status_code=status.HTTP_204_NO_CONTENT)
async def clear_map(
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    tmap = await _resolve_map(db, map_id)
    if user.role == "auditor" and user.restricted:
        # The canvas is shared: take off only what this account can see. Links
        # go with their nodes, by the foreign key's ON DELETE CASCADE.
        await db.execute(delete(TopologyMapNode).where(
            TopologyMapNode.map_id == tmap.id,
            TopologyMapNode.device_id.in_(await allowed_device_ids(db, user)),
        ))
        await db.commit()
        return
    # The canvas is shared, so this would remove devices the account cannot see.
    refuse_if_restricted(user, "Ask an administrator to clear the map")
    await db.execute(delete(TopologyMapEdge).where(TopologyMapEdge.map_id == tmap.id))
    await db.execute(delete(TopologyMapNode).where(TopologyMapNode.map_id == tmap.id))
    await db.commit()


@router.post("/edges", response_model=MapEdgeOut, status_code=status.HTTP_201_CREATED)
async def create_edge(
    body: MapEdgeCreate,
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    if body.source_node_id == body.target_node_id:
        raise HTTPException(status_code=400, detail="Cannot link a node to itself")

    tmap = await _resolve_map(db, map_id)

    stmt = select(TopologyMapNode.id).where(
        TopologyMapNode.map_id == tmap.id,
        TopologyMapNode.id.in_([body.source_node_id, body.target_node_id]),
    )
    scope = await actionable_device_ids(db, user)
    if scope is not None:
        stmt = stmt.where(TopologyMapNode.device_id.in_(scope))
    found = await db.execute(stmt)
    if len(set(found.scalars().all())) != 2:
        raise HTTPException(status_code=404, detail="Node not found on this map")

    # The unique constraint only catches one orientation; a link is undirected
    # as far as the user is concerned, so check both.
    dup = await db.execute(
        select(TopologyMapEdge.id).where(
            TopologyMapEdge.map_id == tmap.id,
            or_(
                (TopologyMapEdge.source_node_id == body.source_node_id)
                & (TopologyMapEdge.target_node_id == body.target_node_id),
                (TopologyMapEdge.source_node_id == body.target_node_id)
                & (TopologyMapEdge.target_node_id == body.source_node_id),
            ),
        )
    )
    if dup.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="These nodes are already linked")

    edge = TopologyMapEdge(map_id=tmap.id, **body.model_dump())
    db.add(edge)
    await db.commit()
    await db.refresh(edge)
    return edge


@router.post("/edges/fan-out", response_model=MapEdgeFanOutResult, status_code=status.HTTP_201_CREATED)
async def fan_out_edges(
    body: MapEdgeFanOut,
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    """Link every node in `node_ids` to `hub_node_id`, all or nothing.

    For "connect these 12 access points to that switch": one request and one
    transaction instead of twelve drags. Pairs that are already linked, in
    either direction, are skipped rather than failing the batch. Links run
    from the hub, so on a top-down diagram they hang beneath it.
    """
    others = sorted(set(body.node_ids) - {body.hub_node_id})
    if not others:
        raise HTTPException(status_code=400, detail="Choose at least one device other than the one they connect to")

    tmap = await _resolve_map(db, map_id)
    wanted = [body.hub_node_id, *others]
    stmt = select(TopologyMapNode.id).where(
        TopologyMapNode.map_id == tmap.id, TopologyMapNode.id.in_(wanted),
    )
    scope = await actionable_device_ids(db, user)
    if scope is not None:
        stmt = stmt.where(TopologyMapNode.device_id.in_(scope))
    found = set((await db.execute(stmt)).scalars().all())
    if found != set(wanted):
        raise HTTPException(
            status_code=404,
            detail="Some of these devices are no longer on the map, or you cannot change them. Reload and try again.",
        )

    existing = await db.execute(
        select(TopologyMapEdge.source_node_id, TopologyMapEdge.target_node_id).where(
            TopologyMapEdge.map_id == tmap.id,
            or_(
                (TopologyMapEdge.source_node_id == body.hub_node_id) & TopologyMapEdge.target_node_id.in_(others),
                (TopologyMapEdge.target_node_id == body.hub_node_id) & TopologyMapEdge.source_node_id.in_(others),
            ),
        )
    )
    linked = {s if t == body.hub_node_id else t for s, t in existing.all()}

    edges = [
        TopologyMapEdge(
            map_id=tmap.id, source_node_id=body.hub_node_id, target_node_id=n,
            source_handle=None, target_handle=None,
        )
        for n in others if n not in linked
    ]
    db.add_all(edges)
    await db.commit()
    for e in edges:
        await db.refresh(e)
    return {"created": edges, "skipped": len(others) - len(edges)}


@router.delete("/edges/{edge_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_edge(
    edge_id: int,
    map_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    edge = await db.get(TopologyMapEdge, edge_id)
    if edge is not None:
        ends = await db.execute(
            select(TopologyMapNode.device_id).where(
                TopologyMapNode.id.in_([edge.source_node_id, edge.target_node_id])
            )
        )
        await ensure_can_change(db, user, *ends.scalars().all())
    if edge is None:
        raise HTTPException(status_code=404, detail="Link not found")
    await db.delete(edge)
    await db.commit()
