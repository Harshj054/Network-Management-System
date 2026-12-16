"""Geographic topology view (Task 7.2, RFP #28).

Sites with coordinates, devices placed at a site or at their own
coordinates, status rolled up per site, and links between sites: drawn by a
person (site_links) or derived from discovered/manual device links whose
ends are at different sites. Map tiles are optional: "none" draws a plain
graticule and works with no network at all, "local" serves pre-downloaded
tiles from storage/tiles/{z}/{x}/{y}.png, "url" lets the browser fetch them
from a configured tile server.
"""
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import OPERATIONS_ROLES, get_current_user, require_role
from app.core.access import allowed_device_ids, ensure_can_change, refuse_if_restricted
from app.core.database import get_db
from app.models.device import Device
from app.models.discovery import TopologySettings
from app.models.geo import Site, SiteLink
from app.models.topology_link import TopologyLink
from app.models.user import User

router = APIRouter(prefix="/geo", tags=["geo"])
# Tiles are public map imagery and are requested by <img> tags, which carry
# no bearer token, so they are served without authentication.
tiles_router = APIRouter(prefix="/geo", tags=["geo"])
RESTRICTED = "Ask an administrator to change sites"
SEVERITY = {"down": 3, "unknown": 2, "up": 1}


def tile_dir() -> Path:
    root = Path(__file__).resolve().parents[3]
    return Path(os.environ.get("GEO_TILE_DIR", root / "storage" / "tiles"))


class SiteIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    code: str | None = Field(None, max_length=32)
    address: str | None = Field(None, max_length=255)
    description: str | None = Field(None, max_length=2000)
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)

    @model_validator(mode="after")
    def _pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Give both latitude and longitude, or neither")
        return self


class SiteLinkIn(BaseModel):
    site_a_id: int
    site_b_id: int
    label: str | None = Field(None, max_length=120)
    kind: str = Field("wan", pattern="^(wan|mpls|vpn|internet|fiber|wireless|other)$")


class LocationIn(BaseModel):
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)
    site_id: int | None = None

    @model_validator(mode="after")
    def _pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Give both latitude and longitude, or neither")
        return self


def _site_out(s: Site, counts: dict | None = None) -> dict:
    c = counts or {}
    return {"id": s.id, "name": s.name, "code": s.code, "address": s.address,
            "description": s.description, "latitude": s.latitude, "longitude": s.longitude,
            "device_count": c.get("total", 0), "up": c.get("up", 0), "down": c.get("down", 0),
            "unknown": c.get("unknown", 0)}


def _status(d: Device) -> str:
    return d.status if d.status in ("up", "down") else "unknown"


@router.get("/sites")
async def list_sites(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = await allowed_device_ids(db, user)
    counts: dict[int, dict] = {}
    for d in (await db.execute(select(Device).where(Device.site_id.is_not(None)))).scalars():
        if scope is not None and d.id not in scope:
            continue
        c = counts.setdefault(d.site_id, {"total": 0, "up": 0, "down": 0, "unknown": 0})
        c["total"] += 1
        c[_status(d)] += 1
    sites = (await db.execute(select(Site).order_by(Site.name))).scalars().all()
    return [_site_out(s, counts.get(s.id)) for s in sites]


@router.post("/sites", status_code=status.HTTP_201_CREATED)
async def create_site(body: SiteIn, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require_role(OPERATIONS_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    if (await db.execute(select(Site).where(func.lower(Site.name) == body.name.strip().lower()))
            ).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="A site with this name already exists")
    s = Site(**{**body.model_dump(), "name": body.name.strip()})
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return _site_out(s)


@router.put("/sites/{site_id}")
async def update_site(site_id: int, body: SiteIn, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require_role(OPERATIONS_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    s = await db.get(Site, site_id)
    if s is None:
        raise HTTPException(status_code=404, detail="Site not found")
    clash = (await db.execute(select(Site).where(func.lower(Site.name) == body.name.strip().lower(),
                                                 Site.id != site_id))).scalar_one_or_none()
    if clash:
        raise HTTPException(status_code=409, detail="A site with this name already exists")
    for k, v in body.model_dump().items():
        setattr(s, k, v.strip() if k == "name" else v)
    await db.commit()
    await db.refresh(s)
    return _site_out(s)


@router.delete("/sites/{site_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_site(site_id: int, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require_role(["admin"]))):
    """Devices at the site keep their own coordinates and lose the site link."""
    s = await db.get(Site, site_id)
    if s is None:
        raise HTTPException(status_code=404, detail="Site not found")
    await db.delete(s)
    await db.commit()


@router.post("/site-links", status_code=status.HTTP_201_CREATED)
async def create_site_link(body: SiteLinkIn, db: AsyncSession = Depends(get_db),
                           user: User = Depends(require_role(OPERATIONS_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    a, b = sorted((body.site_a_id, body.site_b_id))
    if a == b:
        raise HTTPException(status_code=422, detail="Choose two different sites")
    if await db.get(Site, a) is None or await db.get(Site, b) is None:
        raise HTTPException(status_code=404, detail="Site not found")
    if (await db.execute(select(SiteLink).where(SiteLink.site_a_id == a, SiteLink.site_b_id == b))
            ).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="These sites are already linked")
    link = SiteLink(site_a_id=a, site_b_id=b, label=body.label, kind=body.kind)
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return {"id": link.id, "site_a_id": a, "site_b_id": b, "label": link.label, "kind": link.kind}


@router.delete("/site-links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_site_link(link_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(require_role(OPERATIONS_ROLES))):
    refuse_if_restricted(user, RESTRICTED)
    link = await db.get(SiteLink, link_id)
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    await db.delete(link)
    await db.commit()


@router.put("/devices/{device_id}/location")
async def set_device_location(device_id: int, body: LocationIn, db: AsyncSession = Depends(get_db),
                              user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Pin a device to a site and/or its own coordinates (both may be cleared)."""
    await ensure_can_change(db, user, device_id)
    d = await db.get(Device, device_id)
    if d is None:
        raise HTTPException(status_code=404, detail="Device not found")
    if body.site_id is not None and await db.get(Site, body.site_id) is None:
        raise HTTPException(status_code=404, detail="Site not found")
    d.site_id, d.latitude, d.longitude = body.site_id, body.latitude, body.longitude
    await db.commit()
    return {"id": d.id, "site_id": d.site_id, "latitude": d.latitude, "longitude": d.longitude}


_COORDS = re.compile(r"(-?\d{1,2}(?:\.\d+)?)\s*[,;/ ]\s*(-?\d{1,3}(?:\.\d+)?)")


def coords_from_text(text: str | None) -> tuple[float, float] | None:
    """"[12.97, 77.59]", "lat=12.97 lon=77.59", "12.97,77.59 Bangalore DC"."""
    if not text:
        return None
    m = re.search(r"lat\w*\s*[:=]\s*(-?\d+(?:\.\d+)?).{0,20}?(?:lon|lng)\w*\s*[:=]\s*(-?\d+(?:\.\d+)?)",
                  text, re.I)
    if not m:
        m = _COORDS.search(text)
        if m and "." not in m.group(1) + m.group(2):
            return None  # "Rack 4, 12" is not a coordinate
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0):
        return lat, lon
    return None


@router.post("/devices/from-location")
async def locations_from_text(overwrite: bool = False, db: AsyncSession = Depends(get_db),
                              user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Fill coordinates and sites from each device's location (sysLocation)
    text: coordinates written into it, or a site name or code it mentions.
    Nothing leaves this server; there is no online geocoding.
    """
    scope = await allowed_device_ids(db, user)
    sites = (await db.execute(select(Site))).scalars().all()
    keys = sorted(((k.lower(), s) for s in sites for k in (s.name, s.code) if k and len(k) >= 3),
                  key=lambda kv: -len(kv[0]))
    coords = site_matches = 0
    for d in (await db.execute(select(Device).where(Device.location.is_not(None)))).scalars():
        if scope is not None and d.id not in scope:
            continue
        if overwrite or d.latitude is None:
            c = coords_from_text(d.location)
            if c and (d.latitude, d.longitude) != c:
                d.latitude, d.longitude = c
                coords += 1
        if overwrite or d.site_id is None:
            low = d.location.lower()
            site = next((s for k, s in keys if re.search(rf"(?<!\w){re.escape(k)}(?!\w)", low)), None)
            if site and d.site_id != site.id:
                d.site_id = site.id
                site_matches += 1
    await audit.record(db, "geo.locations.from_text", object_type="site", object_id="bulk",
                       object_label="Coordinates from device locations",
                       detail={"coordinates_set": coords, "sites_set": site_matches,
                               "overwrite": overwrite})
    await db.commit()
    return {"coordinates_set": coords, "sites_set": site_matches}


@router.get("/view")
async def geo_view(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Everything the Geo view draws, in one request."""
    scope = await allowed_device_ids(db, user)
    st = await db.get(TopologySettings, 1)
    sites = {s.id: s for s in (await db.execute(select(Site))).scalars()}
    devices = [d for d in (await db.execute(select(Device).where(
        (Device.site_id.is_not(None)) | (Device.latitude.is_not(None))))).scalars()
        if (scope is None or d.id in scope) and not d.is_hidden]
    counts: dict[int, dict] = {}
    dev_out = []
    pos: dict[int, tuple[float, float]] = {}
    for d in devices:
        s = sites.get(d.site_id)
        if d.site_id is not None:
            c = counts.setdefault(d.site_id, {"total": 0, "up": 0, "down": 0, "unknown": 0})
            c["total"] += 1
            c[_status(d)] += 1
        lat, lon = (d.latitude, d.longitude) if d.latitude is not None else (
            (s.latitude, s.longitude) if s and s.latitude is not None else (None, None))
        if lat is None:
            continue
        pos[d.id] = (lat, lon)
        dev_out.append({"id": d.id, "label": d.label, "ip_address": d.ip_address,
                        "status": _status(d), "device_type": d.device_type,
                        "site_id": d.site_id, "latitude": lat, "longitude": lon,
                        "own_coordinates": d.latitude is not None, "is_critical": d.is_critical})
    site_out = []
    for s in sites.values():
        c = counts.get(s.id, {})
        if scope is not None and not c:
            continue
        worst = "down" if c.get("down") else "unknown" if c.get("unknown") else "up" if c.get("up") else "empty"
        site_out.append({**_site_out(s, c), "status": worst})
    visible_sites = {s["id"] for s in site_out}

    # Inter-site links: drawn ones plus device links whose ends sit at
    # different sites (or, without sites, at different coordinates).
    site_of = {d.id: d.site_id for d in devices}
    status_of = {d.id: _status(d) for d in devices}
    derived: dict[tuple[int, int], dict] = {}
    device_links = []
    for l in (await db.execute(select(TopologyLink))).scalars():
        a, b = l.source_device_id, l.target_device_id
        if a not in pos or b not in pos:
            continue
        sa, sb = site_of.get(a), site_of.get(b)
        if sa and sb and sa != sb:
            key = tuple(sorted((sa, sb)))
            e = derived.setdefault(key, {"count": 0, "down": 0, "protocols": set()})
            e["count"] += 1
            e["down"] += int("down" in (status_of[a], status_of[b]))
            e["protocols"].add(l.protocol or l.link_type)
        elif not (sa and sb) and pos[a] != pos[b] and len(device_links) < 5000:
            device_links.append({"source": a, "target": b, "protocol": l.protocol or l.link_type,
                                 "confidence": l.confidence,
                                 "status": "down" if "down" in (status_of[a], status_of[b]) else "up"})
    links = []
    manual = {(l.site_a_id, l.site_b_id): l for l in (await db.execute(select(SiteLink))).scalars()}
    for key in set(manual) | set(derived):
        if not set(key) <= visible_sites:
            continue
        m, dv = manual.get(key), derived.get(key)
        links.append({"id": m.id if m else None, "site_a_id": key[0], "site_b_id": key[1],
                      "kind": m.kind if m else "derived", "label": m.label if m else None,
                      "manual": m is not None, "device_links": dv["count"] if dv else 0,
                      "protocols": sorted(dv["protocols"]) if dv else [],
                      "status": "down" if dv and dv["down"] else "up"})
    unplaced = 0
    if scope is None:
        unplaced = (await db.execute(select(func.count()).select_from(Device).where(
            Device.latitude.is_(None), Device.site_id.is_(None)))).scalar() or 0
    tile = {"mode": st.geo_tile_mode if st else "none",
            "url": (st.geo_tile_url if st and st.geo_tile_mode == "url" else
                    "/api/geo/tiles/{z}/{x}/{y}.png" if st and st.geo_tile_mode == "local" else None),
            "attribution": st.geo_attribution if st else None}
    return {"tiles": tile, "sites": site_out, "devices": dev_out, "site_links": links,
            "device_links": device_links, "unplaced_devices": unplaced}


@tiles_router.get("/tiles/{z}/{x}/{y}.png")
async def tile(z: int, x: int, y: int):
    if not (0 <= z <= 19 and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
        raise HTTPException(status_code=404, detail="No such tile")
    path = tile_dir() / str(z) / str(x) / f"{y}.png"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Tile not available offline")
    return FileResponse(path, media_type="image/png", headers={
        "Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff"})
