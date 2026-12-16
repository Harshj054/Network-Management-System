"""Diagram builder (Task 7.1, RFP #31/#32): several maps, free shapes,
vendor stencils, uploaded images and XML export/import.

Device nodes and links stay in topology_map.py (now taking ?map_id=).
Everything here is shared canvas content, so accounts limited to some
groups may look but not change it.
"""
import io

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import audit
from app.api.deps import ACTION_ROLES, get_current_user, require_role
from app.core.access import actionable_device_ids, allowed_device_ids, refuse_if_restricted
from app.core.database import get_db
from app.maps import assets as A
from app.maps import stencils as ST
from app.maps import xmlio as X
from app.models.device import Device
from app.models.topology_map import (
    MapAsset, TopologyMap, TopologyMapEdge, TopologyMapNode, TopologyMapShape,
)
from app.models.user import User
from app.schemas.topology import (
    MapMetaIn, MapShapeGeometryBatch, MapShapeIn, MapShapeOut, MapSummary,
)

router = APIRouter(prefix="/topology", tags=["map-builder"])
RESTRICTED = "Ask an administrator to change shared maps"
MAX_MAPS = 200
MAX_SHAPES_PER_MAP = 5000


def _clean_background(bg: dict) -> dict:
    out = {}
    if isinstance(bg.get("color"), str) and X._COLOR.match(bg["color"]):
        out["color"] = bg["color"]
    if isinstance(bg.get("grid"), bool):
        out["grid"] = bg["grid"]
    if isinstance(bg.get("asset_id"), int):
        out["asset_id"] = bg["asset_id"]
    return out


async def _map(db: AsyncSession, map_id: int) -> TopologyMap:
    m = await db.get(TopologyMap, map_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Map not found")
    return m


async def _check_shape(db: AsyncSession, body: MapShapeIn) -> dict:
    data = body.model_dump()
    data["style"] = X.clean_style(body.style)
    if body.kind == "stencil" and not ST.is_stencil(body.stencil):
        raise HTTPException(status_code=422, detail="Unknown stencil")
    if body.kind != "stencil":
        data["stencil"] = None
    if body.kind == "image":
        if body.asset_id is None or await db.get(MapAsset, body.asset_id) is None:
            raise HTTPException(status_code=422, detail="Choose an uploaded image")
    else:
        data["asset_id"] = None
    if body.kind in ("line", "arrow"):
        if not body.points or len(body.points) < 2 or any(len(p) != 2 for p in body.points):
            raise HTTPException(status_code=422, detail="A line needs at least two points")
    else:
        data["points"] = None
    return data


# ── maps ────────────────────────────────────────────────────────────────────

@router.get("/maps", response_model=list[MapSummary])
async def list_maps(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    nodes = dict((await db.execute(select(TopologyMapNode.map_id, func.count())
                                   .group_by(TopologyMapNode.map_id))).all())
    shapes = dict((await db.execute(select(TopologyMapShape.map_id, func.count())
                                    .group_by(TopologyMapShape.map_id))).all())
    maps = (await db.execute(select(TopologyMap).order_by(TopologyMap.id))).scalars().all()
    if not maps:
        db.add(TopologyMap(name="Default"))
        await db.commit()
        maps = (await db.execute(select(TopologyMap).order_by(TopologyMap.id))).scalars().all()
    return [MapSummary(id=m.id, name=m.name, description=m.description,
                       node_count=nodes.get(m.id, 0), shape_count=shapes.get(m.id, 0),
                       updated_at=m.updated_at) for m in maps]


@router.post("/maps", response_model=MapSummary, status_code=status.HTTP_201_CREATED)
async def create_map(body: MapMetaIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(ACTION_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    if (await db.execute(select(func.count()).select_from(TopologyMap))).scalar() >= MAX_MAPS:
        raise HTTPException(status_code=409, detail=f"At most {MAX_MAPS} maps")
    m = TopologyMap(name=body.name.strip(), description=body.description,
                    background=_clean_background(body.background), created_by=user.id)
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return MapSummary(id=m.id, name=m.name, description=m.description, updated_at=m.updated_at)


@router.put("/maps/{map_id}", response_model=MapSummary)
async def update_map(map_id: int, body: MapMetaIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(ACTION_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    m = await _map(db, map_id)
    m.name, m.description = body.name.strip(), body.description
    m.background = _clean_background(body.background)
    await db.commit()
    await db.refresh(m)
    return MapSummary(id=m.id, name=m.name, description=m.description, updated_at=m.updated_at)


@router.delete("/maps/{map_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_map(map_id: int, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(["admin", "operator"]))):
    refuse_if_restricted(user, RESTRICTED)
    m = await _map(db, map_id)
    if (await db.execute(select(func.count()).select_from(TopologyMap))).scalar() <= 1:
        raise HTTPException(status_code=409, detail="The last map cannot be deleted")
    await db.delete(m)
    await db.commit()


# ── shapes ──────────────────────────────────────────────────────────────────

@router.post("/maps/{map_id}/shapes", response_model=MapShapeOut, status_code=status.HTTP_201_CREATED)
async def create_shape(map_id: int, body: MapShapeIn, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(ACTION_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    await _map(db, map_id)
    count = (await db.execute(select(func.count()).where(TopologyMapShape.map_id == map_id))).scalar()
    if count >= MAX_SHAPES_PER_MAP:
        raise HTTPException(status_code=409, detail=f"A map holds at most {MAX_SHAPES_PER_MAP} shapes")
    shape = TopologyMapShape(map_id=map_id, **await _check_shape(db, body))
    db.add(shape)
    await db.commit()
    await db.refresh(shape)
    return shape


@router.put("/maps/{map_id}/shapes/{shape_id}", response_model=MapShapeOut)
async def update_shape(map_id: int, shape_id: int, body: MapShapeIn,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(ACTION_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    shape = await db.get(TopologyMapShape, shape_id)
    if shape is None or shape.map_id != map_id:
        raise HTTPException(status_code=404, detail="Shape not found")
    for k, v in (await _check_shape(db, body)).items():
        setattr(shape, k, v)
    await db.commit()
    await db.refresh(shape)
    return shape


@router.put("/maps/{map_id}/shapes")
async def save_shape_geometry(map_id: int, body: MapShapeGeometryBatch,
                              db: AsyncSession = Depends(get_db),
                              user: User = Depends(require_role(ACTION_ROLES))):
    """Positions and sizes after a drag or resize, in one request."""
    refuse_if_restricted(user, RESTRICTED)
    ids = [g.id for g in body.shapes]
    owned = {s.id: s for s in (await db.execute(select(TopologyMapShape).where(
        TopologyMapShape.map_id == map_id, TopologyMapShape.id.in_(ids)))).scalars()}
    n = 0
    for g in body.shapes:
        s = owned.get(g.id)
        if s is None:
            continue
        for k, v in g.model_dump(exclude={"id"}, exclude_none=True).items():
            if k == "points" and s.kind not in ("line", "arrow"):
                continue
            setattr(s, k, v)
        n += 1
    await db.commit()
    return {"updated": n}


@router.delete("/maps/{map_id}/shapes/{shape_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_shape(map_id: int, shape_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(ACTION_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    shape = await db.get(TopologyMapShape, shape_id)
    if shape is None or shape.map_id != map_id:
        raise HTTPException(status_code=404, detail="Shape not found")
    await db.delete(shape)
    await db.commit()


# ── stencils and images ─────────────────────────────────────────────────────

@router.get("/stencils")
async def stencils(_: User = Depends(get_current_user)):
    return ST.catalog()


def _asset_out(a: MapAsset) -> dict:
    return {"id": a.id, "name": a.name, "content_type": a.content_type, "size": a.size,
            "width": a.width, "height": a.height, "sha256": a.sha256,
            "uploaded_by": a.uploaded_by, "created_at": a.created_at}


@router.get("/assets")
async def list_assets(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    rows = (await db.execute(select(MapAsset).order_by(MapAsset.id.desc()))).scalars().all()
    return [_asset_out(a) for a in rows]


async def _save_asset(db: AsyncSession, data: bytes, name: str, user_id: int | None) -> MapAsset:
    processed = A.process(data)
    filename, digest = A.store(processed)
    existing = (await db.execute(select(MapAsset).where(MapAsset.filename == filename))
                ).scalar_one_or_none()
    if existing is not None:
        return existing
    asset = MapAsset(name=(name or "image").strip()[:120] or "image", filename=filename,
                     content_type=processed["content_type"], size=len(processed["bytes"]),
                     sha256=digest, width=processed["width"], height=processed["height"],
                     uploaded_by=user_id)
    db.add(asset)
    await db.flush()
    return asset


@router.post("/assets", status_code=status.HTTP_201_CREATED)
async def upload_asset(file: UploadFile = File(...), name: str = Form(""),
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(ACTION_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    data = await file.read(A.MAX_BYTES + 1)
    try:
        asset = await _save_asset(db, data, name or file.filename or "image", user.id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    await db.commit()
    return _asset_out(asset)


@router.get("/assets/{asset_id}/file")
async def asset_file(asset_id: int, db: AsyncSession = Depends(get_db),
                     _: User = Depends(get_current_user)):
    a = await db.get(MapAsset, asset_id)
    path = A.path_for(a.filename) if a else None
    if path is None:
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(path, media_type=a.content_type, headers={
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, max-age=86400",
    })


@router.delete("/assets/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(asset_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(ACTION_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    a = await db.get(MapAsset, asset_id)
    if a is None:
        raise HTTPException(status_code=404, detail="Image not found")
    if user.role != "admin" and a.uploaded_by != user.id:
        raise HTTPException(status_code=403, detail="Only the uploader or an administrator can delete this image")
    used = (await db.execute(select(func.count()).where(TopologyMapShape.asset_id == asset_id))).scalar()
    if used:
        raise HTTPException(status_code=409, detail=f"Used by {used} shape(s); remove them first")
    filename = a.filename
    await db.delete(a)
    await db.commit()
    path = A.path_for(filename)
    if path is not None:
        path.unlink(missing_ok=True)


# ── XML export / import ─────────────────────────────────────────────────────

async def _map_contents(db: AsyncSession, m: TopologyMap, user: User):
    nodes = (await db.execute(select(TopologyMapNode).options(selectinload(TopologyMapNode.device))
                              .where(TopologyMapNode.map_id == m.id)
                              .order_by(TopologyMapNode.id))).scalars().all()
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        nodes = [n for n in nodes if n.device_id in scope]
    visible = {n.id for n in nodes}
    edges = [e for e in (await db.execute(select(TopologyMapEdge).where(
        TopologyMapEdge.map_id == m.id).order_by(TopologyMapEdge.id))).scalars()
        if e.source_node_id in visible and e.target_node_id in visible]
    shapes = (await db.execute(select(TopologyMapShape).where(TopologyMapShape.map_id == m.id)
                               .order_by(TopologyMapShape.z, TopologyMapShape.id))).scalars().all()
    return nodes, edges, shapes


@router.get("/maps/{map_id}/export")
async def export_map(map_id: int, format: str = Query("nms", pattern="^(nms|drawio)$"),
                     db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    m = await _map(db, map_id)
    nodes, edges, shapes = await _map_contents(db, m, user)
    asset_ids = {s.asset_id for s in shapes if s.asset_id}
    assets = {a.id: a for a in (await db.execute(select(MapAsset).where(MapAsset.id.in_(asset_ids))
                                                  )).scalars()} if asset_ids else {}
    if format == "nms":
        body = X.export_nms(m, nodes, edges, shapes, assets)
        ext = "xml"
    else:
        blobs = {}
        for aid, a in assets.items():
            p = A.path_for(a.filename)
            if p is not None:
                blobs[aid] = (p.read_bytes(), a.content_type)
        svgs = {s["key"]: s["svg"] for s in ST.catalog()}
        body = X.export_drawio(m, nodes, edges, shapes, blobs, svgs)
        ext = "drawio"
    await audit.record(db, "topology.map.export", object_type="topology_map", object_id=str(m.id),
                       object_label=m.name, detail={"format": format, "nodes": len(nodes),
                                                    "edges": len(edges), "shapes": len(shapes)})
    await db.commit()
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in m.name)[:60] or "map"
    return Response(content=body, media_type="application/xml", headers={
        "Content-Disposition": f'attachment; filename="{safe}.{ext}"'})


@router.post("/maps/import", status_code=status.HTTP_201_CREATED)
async def import_map(file: UploadFile = File(...), map_id: int | None = Form(None),
                     name: str = Form(""), db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(ACTION_ROLES))):
    """Import an NMS or draw.io XML file into a new map, or replace one map's
    contents when ``map_id`` is given. Devices are matched by id and IP (or,
    for draw.io boxes, by IP/host name in the label); the rest become shapes.
    """
    refuse_if_restricted(user, RESTRICTED)
    data = await file.read(X.MAX_XML_BYTES + 1)
    try:
        parsed = X.parse(data)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    if map_id is not None:
        m = await _map(db, map_id)
        await db.execute(delete(TopologyMapShape).where(TopologyMapShape.map_id == m.id))
        await db.execute(delete(TopologyMapEdge).where(TopologyMapEdge.map_id == m.id))
        await db.execute(delete(TopologyMapNode).where(TopologyMapNode.map_id == m.id))
        mode = "replace"
    else:
        if (await db.execute(select(func.count()).select_from(TopologyMap))).scalar() >= MAX_MAPS:
            raise HTTPException(status_code=409, detail=f"At most {MAX_MAPS} maps")
        m = TopologyMap(name=(name.strip() or parsed["name"])[:100], created_by=user.id,
                        description=parsed.get("description"),
                        background=_clean_background(parsed.get("background") or {}))
        db.add(m)
        await db.flush()
        mode = "new"

    devices = (await db.execute(select(Device))).scalars().all()
    by_id = {d.id: d for d in devices}
    by_ip = {d.ip_address: d for d in devices}
    by_label = {}
    for d in devices:
        for k in (d.ip_address, d.hostname, d.display_name):
            if k:
                by_label.setdefault(k.strip().lower(), d)
    scope = await actionable_device_ids(db, user)

    node_ids: dict[str, int] = {}
    placed: set[int] = set()
    unmatched, out_of_scope = 0, 0
    leftover_shapes = []
    for n in parsed["nodes"]:
        dev = None
        if n.get("device_id") in by_id and (not n.get("ip") or by_id[n["device_id"]].ip_address == n["ip"]):
            dev = by_id[n["device_id"]]
        elif n.get("ip") in by_ip:
            dev = by_ip[n["ip"]]
        elif n.get("match_label") and n.get("label"):
            for line in n["label"].splitlines():
                dev = by_label.get(line.strip().lower())
                if dev:
                    break
        if dev is None or dev.id in placed:
            if n.get("shape"):
                leftover_shapes.append(n["shape"])
            else:
                unmatched += 1
            continue
        if scope is not None and dev.id not in scope:
            out_of_scope += 1
            continue
        node = TopologyMapNode(map_id=m.id, device_id=dev.id, x=n["x"], y=n["y"])
        db.add(node)
        await db.flush()
        node_ids[n["key"]] = node.id
        placed.add(dev.id)

    edges = 0
    pairs = set()
    shapes_in = list(parsed["shapes"]) + leftover_shapes
    for e in parsed["edges"]:
        a, b = node_ids.get(e["source"]), node_ids.get(e["target"])
        if a and b and a != b:
            if frozenset((a, b)) in pairs:
                continue
            pairs.add(frozenset((a, b)))
            db.add(TopologyMapEdge(map_id=m.id, source_node_id=a, target_node_id=b,
                                   source_handle=(e.get("source_handle") or None),
                                   target_handle=(e.get("target_handle") or None)))
            edges += 1
        elif e.get("points") and len(e["points"]) >= 2:
            shapes_in.append({"kind": "arrow" if e.get("arrow") else "line", "x": e["points"][0][0],
                              "y": e["points"][0][1], "w": 0, "h": 0, "rotation": 0,
                              "z": len(shapes_in), "text": e.get("text"),
                              "style": e.get("style") or {}, "points": e["points"][:200]})

    shapes, images, dropped = 0, 0, 0
    for s in shapes_in[:MAX_SHAPES_PER_MAP]:
        kind = s["kind"]
        asset_id, stencil = None, None
        if kind == "image":
            asset = None
            if s.get("asset_sha256"):
                asset = (await db.execute(select(MapAsset).where(
                    MapAsset.sha256 == s["asset_sha256"]))).scalars().first()
            elif s.get("image_data"):
                try:
                    asset = await _save_asset(db, s["image_data"], f"Imported {m.name}"[:120], user.id)
                    images += 1
                except ValueError:
                    asset = None
            if asset is None:
                kind = "rect"
                dropped += 1
            else:
                asset_id = asset.id
        if kind == "stencil":
            if ST.is_stencil(s.get("stencil")):
                stencil = s["stencil"]
            else:
                kind = "rect"
        try:
            body = MapShapeIn(kind=kind, x=s["x"], y=s["y"], w=max(s["w"], 0), h=max(s["h"], 0),
                              rotation=max(min(s.get("rotation") or 0, 360), -360),
                              z=max(min(int(s.get("z") or 0), 10000), -10000),
                              text=(s.get("text") or None), style=X.clean_style(s.get("style")),
                              points=s.get("points"), asset_id=asset_id, stencil=stencil)
        except Exception:
            dropped += 1
            continue
        if kind in ("line", "arrow") and (not body.points or len(body.points) < 2):
            dropped += 1
            continue
        db.add(TopologyMapShape(map_id=m.id, **body.model_dump()))
        shapes += 1

    result = {"map_id": m.id, "name": m.name, "mode": mode, "format": parsed["format"],
              "nodes": len(node_ids), "edges": edges, "shapes": shapes, "images": images,
              "unmatched_devices": unmatched, "out_of_scope": out_of_scope, "dropped": dropped}
    await audit.record(db, "topology.map.import", object_type="topology_map", object_id=str(m.id),
                       object_label=m.name, detail=result)
    await db.commit()
    return result
