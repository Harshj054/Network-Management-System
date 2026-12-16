from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit

from app.core.access import allowed_device_ids, ensure_can_change, refuse_if_restricted
from app.core.database import get_db
from app.api.deps import ACTION_ROLES, OPERATIONS_ROLES, get_current_user, require_role
from app.models.topology_link import TopologyLink
from app.models.user import User
from app.schemas.topology import LinkCreate, LinkOut

router = APIRouter(prefix="/topology", tags=["topology"])


@router.post("/discover")
async def discover_topology(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    if user.role != "auditor":
        refuse_if_restricted(user, "Ask an administrator to run topology discovery")
    from topology_discovery import run_topology_discovery
    await audit.record(db, "topology.discover", object_type="topology", object_id="manual",
                       object_label="Topology discovery")
    await db.commit()
    result = await run_topology_discovery()
    if result.get("status") == "busy":
        raise HTTPException(status_code=409, detail=result["detail"])
    scope = await allowed_device_ids(db, user)
    if scope is None:
        return result
    # The run rebuilds the discovered links of the whole estate. An account
    # limited to its groups hears only about the links it can see.
    links = await db.execute(
        select(TopologyLink).where(
            TopologyLink.link_type == "discovered",
            TopologyLink.source_device_id.in_(scope),
            TopologyLink.target_device_id.in_(scope),
        )
    )
    return {"discovered": len(links.scalars().all())}


@router.get("/links", response_model=list[LinkOut])
async def list_links(
    min_confidence: int = Query(0, ge=0, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = select(TopologyLink).order_by(TopologyLink.id)
    if min_confidence:
        # Manual links have no confidence and are always shown.
        q = q.where((TopologyLink.confidence.is_(None)) | (TopologyLink.confidence >= min_confidence))
    result = await db.execute(q)
    links = result.scalars().all()
    scope = await allowed_device_ids(db, user)
    if scope is None:
        return links
    return [l for l in links if l.source_device_id in scope and l.target_device_id in scope]


@router.post("/links", response_model=LinkOut, status_code=status.HTTP_201_CREATED)
async def create_link(
    body: LinkCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    await ensure_can_change(db, user, body.source_device_id, body.target_device_id)
    link = TopologyLink(**body.model_dump())
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return link


@router.delete("/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(
    link_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    result = await db.execute(select(TopologyLink).where(TopologyLink.id == link_id))
    link = result.scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Link not found")
    await ensure_can_change(db, user, link.source_device_id, link.target_device_id)
    await db.delete(link)
    await db.commit()


@router.get("/suggest-parents")
async def suggest_parents(
    root_ids: str = Query(..., description="Comma-separated core device ids"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    """Suggested parent for each device, by breadth-first search over the
    topology links from the chosen core devices (Task 2.1, decision 16).

    Suggestions only: nothing is saved. Accept them with
    POST /devices/bulk-parent {"assignments": [...]}.
    """
    from app.alarms.parents import suggest
    from app.models.device import Device
    try:
        roots = [int(x) for x in root_ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(status_code=422, detail="root_ids must be device ids")
    if not roots:
        raise HTTPException(status_code=422, detail="Choose at least one core device")
    scope = await allowed_device_ids(db, user)
    devices = {d.id: d for d in (await db.execute(select(Device))).scalars().all()
               if scope is None or d.id in scope}
    missing = [r for r in roots if r not in devices]
    if missing:
        raise HTTPException(status_code=404, detail=f"Device {missing[0]} not found")
    links = [(l.source_device_id, l.target_device_id)
             for l in (await db.execute(select(TopologyLink))).scalars().all()]
    found = suggest(links, roots, set(devices))
    out = []
    for dev_id, s in sorted(found.items(), key=lambda kv: (kv[1]["hops"], kv[0])):
        d, p = devices[dev_id], devices[s["parent_device_id"]]
        out.append({
            "device_id": dev_id, "device": d.label, "ip_address": d.ip_address,
            "current_parent_id": d.parent_device_id,
            "parent_device_id": p.id, "parent": p.label, "hops": s["hops"],
            "changed": d.parent_device_id != p.id,
        })
    unreached = sorted(set(devices) - set(found) - set(roots))
    return {"roots": roots, "suggestions": out, "unreached": len(unreached)}


# ── Task 6.2: schedule, legend, subnets, MAC forwarding ────────────────────

from pydantic import BaseModel, Field  # noqa: E402

from app.models.device import Device  # noqa: E402
from app.models.discovery import MacForwardingEntry, Subnet, TopologySettings  # noqa: E402

LEGEND = [
    {"protocol": "lldp", "label": "LLDP", "confidence": 95, "color": "#2563eb"},
    {"protocol": "cdp", "label": "CDP", "confidence": 95, "color": "#0891b2"},
    {"protocol": "fdp", "label": "FDP", "confidence": 90, "color": "#7c3aed"},
    {"protocol": "sonmp", "label": "SONMP", "confidence": 85, "color": "#c026d3"},
    {"protocol": "fdb", "label": "MAC table", "confidence": 70, "color": "#16a34a"},
    {"protocol": "gateway", "label": "Gateway", "confidence": 45, "color": "#ca8a04"},
    {"protocol": "arp", "label": "ARP", "confidence": 35, "color": "#ea580c"},
    {"protocol": "inferred", "label": "Inferred", "confidence": 15, "color": "#94a3b8"},
    {"protocol": "manual", "label": "Manual", "confidence": None, "color": "#334155"},
]


class TopologySettingsIn(BaseModel):
    enabled: bool = False
    interval_minutes: int = Field(60, ge=5, le=10080)
    age_out_hours: int = Field(72, ge=1, le=8760)
    min_confidence: int = Field(0, ge=0, le=100)
    geo_tile_mode: str = Field("none", pattern="^(none|local|url)$")
    geo_tile_url: str | None = Field(None, max_length=500)
    geo_attribution: str | None = Field(None, max_length=200)


def _settings_out(s: TopologySettings) -> dict:
    from datetime import timedelta
    nxt = None
    if s.enabled:
        nxt = (s.last_run_at + timedelta(minutes=s.interval_minutes)) if s.last_run_at else None
    return {
        "enabled": s.enabled, "interval_minutes": s.interval_minutes,
        "age_out_hours": s.age_out_hours, "min_confidence": s.min_confidence,
        "geo_tile_mode": s.geo_tile_mode, "geo_tile_url": s.geo_tile_url,
        "geo_attribution": s.geo_attribution,
        "last_run_at": s.last_run_at, "next_run_at": nxt, "last_result": s.last_result or {},
        "updated_at": s.updated_at, "legend": LEGEND,
    }


async def _settings(db: AsyncSession) -> TopologySettings:
    s = await db.get(TopologySettings, 1)
    if s is None:
        s = TopologySettings(id=1)
        db.add(s)
        await db.flush()
    return s


@router.get("/settings")
async def get_topology_settings(db: AsyncSession = Depends(get_db),
                                _: User = Depends(get_current_user)):
    return _settings_out(await _settings(db))


@router.put("/settings")
async def put_topology_settings(body: TopologySettingsIn, db: AsyncSession = Depends(get_db),
                                user: User = Depends(require_role(["admin"]))):
    if body.geo_tile_mode == "url":
        url = (body.geo_tile_url or "").strip()
        if not url.startswith(("https://", "http://")) or not all(t in url for t in ("{z}", "{x}", "{y}")):
            raise HTTPException(status_code=422,
                                detail="Tile URL must be http(s) and contain {z}, {x} and {y}")
    s = await _settings(db)
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    s.updated_by = user.id
    await db.commit()
    await db.refresh(s)
    return _settings_out(s)


@router.get("/legend")
async def legend(_: User = Depends(get_current_user)):
    return LEGEND


class SubnetIn(BaseModel):
    cidr: str = Field(..., max_length=43)
    name: str | None = Field(None, max_length=120)
    vlan: int | None = Field(None, ge=0, le=4095)
    gateway_ip: str | None = Field(None, max_length=45)


def _scoped_devices(devs, scope):
    return [d for d in devs if scope is None or d.id in scope]


@router.get("/subnets")
async def list_subnets(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Learned and manual subnets, with the devices that fall inside each."""
    import ipaddress
    scope = await allowed_device_ids(db, user)
    subnets = (await db.execute(select(Subnet).order_by(Subnet.cidr))).scalars().all()
    devs = _scoped_devices((await db.execute(select(Device))).scalars().all(), scope)
    nets = []
    for sn in subnets:
        try:
            nets.append((sn, ipaddress.ip_network(sn.cidr, strict=False)))
        except ValueError:
            continue
    # Most specific subnet wins for each device.
    nets_sorted = sorted(nets, key=lambda x: -x[1].prefixlen)
    members: dict[int, list[int]] = {sn.id: [] for sn, _ in nets}
    for d in devs:
        try:
            addr = ipaddress.ip_address(d.ip_address)
        except ValueError:
            continue
        for sn, net in nets_sorted:
            if addr.version == net.version and addr in net:
                members[sn.id].append(d.id)
                break
    out = []
    for sn, net in nets:
        ids = members[sn.id]
        if scope is not None and not ids and sn.source != "manual":
            continue
        out.append({"id": sn.id, "cidr": sn.cidr, "name": sn.name, "source": sn.source,
                    "vlan": sn.vlan, "gateway_ip": sn.gateway_ip,
                    "learned_from_device_id": sn.learned_from_device_id,
                    "first_seen_at": sn.first_seen_at, "last_seen_at": sn.last_seen_at,
                    "device_count": len(ids), "device_ids": ids[:5000],
                    "size": net.num_addresses})
    unassigned = sorted({d.id for d in devs} - {i for ids in members.values() for i in ids})
    return {"subnets": out, "unassigned_device_ids": unassigned}


@router.post("/subnets", status_code=status.HTTP_201_CREATED)
async def create_subnet(body: SubnetIn, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(["admin"]))):
    import ipaddress
    try:
        net = ipaddress.ip_network(body.cidr.strip(), strict=False)
    except ValueError:
        raise HTTPException(status_code=422, detail="Enter a subnet such as 10.0.0.0/24")
    existing = (await db.execute(select(Subnet).where(Subnet.cidr == str(net)))).scalar_one_or_none()
    if existing is not None:
        if existing.source == "manual":
            raise HTTPException(status_code=409, detail=f"{net} is already listed")
        existing.source = "manual"
        existing.name = body.name or existing.name
        existing.vlan = body.vlan
        existing.gateway_ip = body.gateway_ip or existing.gateway_ip
        sn = existing
    else:
        sn = Subnet(cidr=str(net), name=body.name, vlan=body.vlan, gateway_ip=body.gateway_ip,
                    source="manual")
        db.add(sn)
    await db.commit()
    return {"id": sn.id, "cidr": sn.cidr}


@router.put("/subnets/{subnet_id}")
async def update_subnet(subnet_id: int, body: SubnetIn, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(["admin"]))):
    sn = await db.get(Subnet, subnet_id)
    if sn is None:
        raise HTTPException(status_code=404, detail="Subnet not found")
    sn.name, sn.vlan = body.name, body.vlan
    sn.gateway_ip = body.gateway_ip or sn.gateway_ip
    await db.commit()
    return {"id": sn.id, "cidr": sn.cidr}


@router.delete("/subnets/{subnet_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subnet(subnet_id: int, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(["admin"]))):
    sn = await db.get(Subnet, subnet_id)
    if sn is None:
        raise HTTPException(status_code=404, detail="Subnet not found")
    await db.delete(sn)
    await db.commit()


@router.get("/mac")
async def mac_search(q: str = Query(..., min_length=2, max_length=64),
                     limit: int = Query(200, ge=1, le=2000),
                     db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Where is this MAC or IP? Switch ports from the forwarding tables."""
    import re as _re
    term = q.strip().lower()
    hexonly = _re.sub(r"[^0-9a-f]", "", term)
    if len(hexonly) == 12 and not _re.match(r"^\d+\.\d+\.\d+\.\d+$", term):
        term = ":".join(hexonly[i:i + 2] for i in range(0, 12, 2))
    like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    scope = await allowed_device_ids(db, user)
    stmt = (select(MacForwardingEntry, Device).join(Device, Device.id == MacForwardingEntry.device_id)
            .where((MacForwardingEntry.mac.ilike(like)) | (MacForwardingEntry.ip_address.ilike(like)))
            .order_by(MacForwardingEntry.port_mac_count.asc().nullslast(), MacForwardingEntry.mac)
            .limit(limit))
    if scope is not None:
        stmt = stmt.where(MacForwardingEntry.device_id.in_(scope))
    out = []
    for e, d in (await db.execute(stmt)).all():
        out.append({"mac": e.mac, "vlan": e.vlan, "ip_address": e.ip_address,
                    "device_id": d.id, "device": d.label, "port": e.port,
                    "port_mac_count": e.port_mac_count, "edge_port": (e.port_mac_count or 0) <= 4,
                    "matched_device_id": e.matched_device_id, "last_seen_at": e.last_seen_at})
    return out
