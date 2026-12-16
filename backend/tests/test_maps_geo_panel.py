"""Phase 7: diagram builder (Task 7.1, RFP #31/#32), geographic view
(Task 7.2, RFP #28) and the device panel (Task 7.3, RFP #33).
"""
import base64
import io
import urllib.parse
import zlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select

from app import audit
from app.api.deps import get_current_user
from app.api.routes import geo as geo_routes
from app.api.routes import map_builder, panel as panel_routes, topology_map
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.maps import xmlio
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.geo import Site
from app.models.metric import Metric
from app.models.topology_link import TopologyLink
from app.models.topology_map import TopologyMapShape
from app.models.user import User
from app.panel import sensors as S
from app.panel import templates as T

ROUTERS = [map_builder.router, topology_map.router, geo_routes.router, geo_routes.tiles_router,
           panel_routes.router]


@pytest.fixture(autouse=True)
def asset_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MAP_ASSET_DIR", str(tmp_path / "assets"))
    monkeypatch.setenv("GEO_TILE_DIR", str(tmp_path / "tiles"))
    return tmp_path


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="p7-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="p7-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            limited = User(username="p7-lim", role="operator", is_active=True,
                           device_scope="groups", hashed_password=hash_password("Lim-pass-12"))
            core = Device(ip_address="10.70.0.1", hostname="core", status="up",
                          vendor="Cisco", model="WS-C2960X-48FPD-L")
            edge = Device(ip_address="10.70.0.2", hostname="edge", status="down")
            far = Device(ip_address="10.70.0.3", hostname="far", status="up")
            db.add_all([admin, op, limited, core, edge, far])
            await db.commit()
            for o in (admin, op, limited):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, limited=limited,
                                   core=core.id, edge=edge.id, far=far.id)
    return run(go())


def call(run, user, method, path, body=None, params=None, files=None, data=None, raw=False):
    app = FastAPI()
    for r in ROUTERS:
        app.include_router(r)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.request(method, path, json=body, params=params, files=files, data=data)
            if raw:
                return r
            ct = r.headers.get("content-type", "")
            return r.status_code, (r.json() if r.content and "json" in ct else r.content)
    return run(go())


def actions(run, prefix):
    async def go():
        async with AsyncSessionLocal() as db:
            return [e.action for e in (await db.execute(select(AuditEvent).where(
                AuditEvent.action.like(f"{prefix}%")).order_by(AuditEvent.seq))).scalars()]
    return run(go())


def png(w=20, h=10, color=(255, 0, 0, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


# ── 7.1 maps, shapes, assets ────────────────────────────────────────────────

def test_maps_and_shapes(run, people):
    st, maps = call(run, people.op, "GET", "/topology/maps")
    assert st == 200 and [m["name"] for m in maps] == ["Default"]
    st, m = call(run, people.op, "POST", "/topology/maps", {"name": "Floor 2", "description": "DC"})
    assert st == 201
    assert call(run, people.limited, "POST", "/topology/maps", {"name": "x"})[0] == 403
    mid = m["id"]

    st, rect = call(run, people.op, "POST", f"/topology/maps/{mid}/shapes",
                    {"kind": "zone", "x": 10, "y": 20, "w": 300, "h": 200, "text": "DMZ",
                     "style": {"fill": "#ff000033", "stroke": "javascript:alert(1)",
                               "opacity": 5, "onclick": "x"}})
    assert st == 201 and rect["style"] == {"fill": "#ff000033", "opacity": 1.0}
    assert call(run, people.op, "POST", f"/topology/maps/{mid}/shapes",
                {"kind": "stencil", "stencil": "evil.thing"})[0] == 422
    assert call(run, people.op, "POST", f"/topology/maps/{mid}/shapes", {"kind": "arrow"})[0] == 422
    assert call(run, people.op, "POST", f"/topology/maps/{mid}/shapes", {"kind": "image"})[0] == 422
    st, arrow = call(run, people.op, "POST", f"/topology/maps/{mid}/shapes",
                     {"kind": "arrow", "points": [[0, 0], [50, 10], [100, 100]]})
    assert st == 201
    st, sten = call(run, people.op, "POST", f"/topology/maps/{mid}/shapes",
                    {"kind": "stencil", "stencil": "cisco.router", "x": 400, "y": 50, "w": 64, "h": 64})
    assert st == 201
    st, res = call(run, people.op, "PUT", f"/topology/maps/{mid}/shapes",
                   {"shapes": [{"id": rect["id"], "x": 15, "y": 25, "w": 320},
                               {"id": 999999, "x": 1, "y": 1}]})
    assert res == {"updated": 1}
    # Device nodes go to the chosen map only.
    st, _ = call(run, people.op, "POST", "/topology/map/nodes", {"nodes": [
        {"device_id": people.core, "x": 0, "y": 0}]}, params={"map_id": mid})
    assert st == 201
    st, full = call(run, people.op, "GET", "/topology/map", params={"map_id": mid})
    assert [s["kind"] for s in full["shapes"]] == ["zone", "arrow", "stencil"]
    assert full["shapes"][0]["x"] == 15 and full["shapes"][0]["w"] == 320
    assert len(full["nodes"]) == 1 and full["description"] == "DC"
    st, default = call(run, people.op, "GET", "/topology/map")
    assert default["nodes"] == [] and default["shapes"] == []

    st, stencils = call(run, people.op, "GET", "/topology/stencils")
    assert any(s["key"] == "fortinet.firewall" for s in stencils)
    assert all(s["svg"].startswith("<svg") and "script" not in s["svg"] for s in stencils)

    assert call(run, people.op, "DELETE", f"/topology/maps/{mid}/shapes/{arrow['id']}")[0] == 204
    assert call(run, people.op, "DELETE", f"/topology/maps/{maps[0]['id']}")[0] == 204
    assert call(run, people.op, "DELETE", f"/topology/maps/{mid}")[0] == 409   # the last one
    assert actions(run, "map_shape") == ["map_shape.create"] * 3 + ["map_shape.update",
                                                                     "map_shape.delete"]
    assert "topology_map.create" in actions(run, "topology_map")


def test_image_assets_are_validated_re_encoded_and_served_safely(run, people, asset_dir):
    st, a = call(run, people.op, "POST", "/topology/assets", data={"name": "Floor plan"},
                 files={"file": ("plan.png", png(), "image/png")})
    assert st == 201 and a["content_type"] == "image/png" and (a["width"], a["height"]) == (20, 10)
    # A polyglot: a valid PNG with a script appended. Re-encoding drops the tail.
    poly = png(color=(0, 0, 255, 255)) + b"<script>alert(1)</script>"
    st, b = call(run, people.op, "POST", "/topology/assets",
                 files={"file": ("x.png", poly, "image/png")})
    assert st == 201
    stored = (asset_dir / "assets" / f"{b['sha256']}.png").read_bytes()
    assert b"<script>" not in stored
    svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>'
    st, err = call(run, people.op, "POST", "/topology/assets", files={"file": ("a.png", svg, "image/png")})
    assert st == 422 and "SVG" in err["detail"]
    st, err = call(run, people.op, "POST", "/topology/assets",
                   files={"file": ("a.png", b"\x89PNG\r\n\x1a\nnot really", "image/png")})
    assert st == 422
    jpg = io.BytesIO()
    Image.new("RGB", (5000, 10)).save(jpg, "JPEG")
    st, err = call(run, people.op, "POST", "/topology/assets",
                   files={"file": ("big.jpg", jpg.getvalue(), "image/jpeg")})
    assert st == 422 and "4096" in err["detail"]

    r = call(run, people.op, "GET", f"/topology/assets/{a['id']}/file", raw=True)
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert Image.open(io.BytesIO(r.content)).size == (20, 10)

    st, m = call(run, people.op, "GET", "/topology/maps")
    mid = m[0]["id"]
    st, shape = call(run, people.op, "POST", f"/topology/maps/{mid}/shapes",
                     {"kind": "image", "asset_id": a["id"], "w": 200, "h": 100})
    assert st == 201
    assert call(run, people.op, "DELETE", f"/topology/assets/{a['id']}")[0] == 409
    assert call(run, people.admin, "DELETE", f"/topology/assets/{b['id']}")[0] == 204
    assert not (asset_dir / "assets" / f"{b['sha256']}.png").exists()
    assert actions(run, "map_asset") == ["map_asset.create", "map_asset.create", "map_asset.delete"]


def _build_map(run, people):
    st, m = call(run, people.op, "POST", "/topology/maps", {"name": "Export me",
                                                           "background": {"color": "#f0f0f0", "grid": True}})
    mid = m["id"]
    st, a = call(run, people.op, "POST", "/topology/assets", files={"file": ("p.png", png(), "image/png")})
    st, placed = call(run, people.op, "POST", "/topology/map/nodes", {"nodes": [
        {"device_id": people.core, "x": 100, "y": 100}, {"device_id": people.edge, "x": 300, "y": 100}]},
        params={"map_id": mid})
    n1, n2 = [n["id"] for n in placed["created"]]
    call(run, people.op, "POST", "/topology/map/edges", {"source_node_id": n1, "target_node_id": n2},
         params={"map_id": mid})
    for body in ({"kind": "cloud", "x": 0, "y": 0, "w": 120, "h": 80, "text": "ISP",
                  "style": {"fill": "#eeeeee", "dash": True}},
                 {"kind": "line", "points": [[0, 0], [10, 10]]},
                 {"kind": "stencil", "stencil": "juniper.switch", "x": 5, "y": 5, "w": 64, "h": 64},
                 {"kind": "image", "asset_id": a["id"], "x": 1, "y": 2, "w": 20, "h": 10},
                 {"kind": "text", "x": 9, "y": 9, "text": "Rack <A> & \"B\""}):
        assert call(run, people.op, "POST", f"/topology/maps/{mid}/shapes", body)[0] == 201
    return mid


def test_xml_export_and_import_round_trip_in_both_formats(run, people):
    mid = _build_map(run, people)
    st, nms = call(run, people.op, "GET", f"/topology/maps/{mid}/export", params={"format": "nms"})
    assert st == 200 and nms.startswith(b"<?xml") and b"<nmsMap" in nms
    st, res = call(run, people.op, "POST", "/topology/maps/import",
                   files={"file": ("m.xml", nms, "application/xml")})
    assert st == 201 and res["format"] == "nms"
    assert (res["nodes"], res["edges"], res["shapes"], res["dropped"]) == (2, 1, 5, 0)
    st, copy = call(run, people.op, "GET", "/topology/map", params={"map_id": res["map_id"]})
    assert copy["background"] == {"color": "#f0f0f0", "grid": True}
    texts = {s["kind"]: s for s in copy["shapes"]}
    assert texts["text"]["text"] == 'Rack <A> & "B"' and texts["cloud"]["style"]["dash"] is True
    assert texts["image"]["asset_id"] and texts["stencil"]["stencil"] == "juniper.switch"

    st, drawio = call(run, people.op, "GET", f"/topology/maps/{mid}/export", params={"format": "drawio"})
    assert b"<mxfile" in drawio and b"nmsDeviceIp=\"10.70.0.1\"" in drawio
    assert b"shape=cloud" in drawio and b"data:image/png," in drawio
    # Replace another map's contents with the draw.io file.
    st, target = call(run, people.op, "POST", "/topology/maps", {"name": "Target"})
    st, res = call(run, people.op, "POST", "/topology/maps/import",
                   data={"map_id": str(target["id"])},
                   files={"file": ("m.drawio", drawio, "application/xml")})
    assert st == 201 and res["mode"] == "replace" and res["format"] == "drawio"
    assert (res["nodes"], res["edges"]) == (2, 1)
    assert res["shapes"] == 5 and res["images"] >= 1
    assert actions(run, "topology.map") == ["topology.map.export", "topology.map.import",
                                            "topology.map.export", "topology.map.import"]


def test_drawio_compressed_import_matches_devices_by_label_and_refuses_doctype(run, people):
    model = ('<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
             '<mxCell id="a" value="core" style="rounded=1;" vertex="1" parent="1">'
             '<mxGeometry x="10" y="10" width="80" height="40" as="geometry"/></mxCell>'
             '<mxCell id="b" value="Printer room" style="rounded=0;" vertex="1" parent="1">'
             '<mxGeometry x="200" y="10" width="80" height="40" as="geometry"/></mxCell>'
             '<mxCell id="c" value="&lt;b&gt;edge&lt;/b&gt;&lt;br&gt;10.70.0.2" style="rounded=1;html=1;" '
             'vertex="1" parent="1"><mxGeometry x="10" y="200" width="80" height="40" as="geometry"/></mxCell>'
             '<mxCell id="e" edge="1" source="a" target="c" parent="1" style="endArrow=none;">'
             '<mxGeometry relative="1" as="geometry"/></mxCell>'
             '<mxCell id="f" edge="1" source="a" target="b" parent="1">'
             '<mxGeometry relative="1" as="geometry"/></mxCell>'
             '</root></mxGraphModel>')
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = base64.b64encode(co.compress(urllib.parse.quote(model).encode()) + co.flush()).decode()
    doc = f'<mxfile><diagram name="Site A" id="x">{packed}</diagram></mxfile>'.encode()
    st, res = call(run, people.op, "POST", "/topology/maps/import",
                   files={"file": ("a.drawio", doc, "application/xml")})
    assert st == 201 and res["name"] == "Site A"
    assert res["nodes"] == 2 and res["edges"] == 1
    st, m = call(run, people.op, "GET", "/topology/map", params={"map_id": res["map_id"]})
    kinds = sorted(s["kind"] for s in m["shapes"])
    assert kinds == ["arrow", "rect"]           # the unmatched box and its connector
    evil = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
            b'<nmsMap name="&a;"/>')
    st, err = call(run, people.op, "POST", "/topology/maps/import", files={"file": ("e.xml", evil, "text/xml")})
    assert st == 422 and "DOCTYPE" in err["detail"]
    with pytest.raises(ValueError):
        xmlio.parse(b"<html/>")


# ── 7.2 geo ─────────────────────────────────────────────────────────────────

def test_sites_locations_and_the_geo_view(run, people, asset_dir):
    st, blr = call(run, people.op, "POST", "/geo/sites",
                   {"name": "Bangalore DC", "code": "BLR", "latitude": 12.97, "longitude": 77.59})
    assert st == 201
    assert call(run, people.op, "POST", "/geo/sites", {"name": "bangalore dc"})[0] == 409
    assert call(run, people.op, "POST", "/geo/sites", {"name": "Half", "latitude": 1})[0] == 422
    assert call(run, people.op, "POST", "/geo/sites", {"name": "Bad", "latitude": 91,
                                                         "longitude": 0})[0] == 422
    st, mum = call(run, people.op, "POST", "/geo/sites", {"name": "Mumbai", "code": "BOM",
                                                         "latitude": 19.07, "longitude": 72.87})
    assert call(run, people.op, "PUT", f"/geo/devices/{people.core}/location",
                {"site_id": blr["id"]})[0] == 200
    assert call(run, people.op, "PUT", f"/geo/devices/{people.edge}/location",
                {"site_id": mum["id"]})[0] == 200

    async def set_location():
        async with AsyncSessionLocal() as db:
            far = await db.get(Device, people.far)
            far.location = "Pune office [18.52, 73.85]"
            db.add(TopologyLink(source_device_id=people.core, target_device_id=people.edge,
                                link_type="discovered", protocol="lldp", confidence=95))
            db.add(TopologyLink(source_device_id=people.core, target_device_id=people.far,
                                link_type="manual"))
            await db.commit()
    run(set_location())
    st, res = call(run, people.op, "POST", "/geo/devices/from-location")
    assert res == {"coordinates_set": 1, "sites_set": 0}
    assert call(run, people.op, "POST", "/geo/site-links",
                {"site_a_id": mum["id"], "site_b_id": blr["id"], "kind": "mpls", "label": "MPLS-1"})[0] == 201
    assert call(run, people.op, "POST", "/geo/site-links",
                {"site_a_id": blr["id"], "site_b_id": mum["id"]})[0] == 409

    st, view = call(run, people.op, "GET", "/geo/view")
    assert st == 200 and view["tiles"]["mode"] == "none"
    sites = {s["name"]: s for s in view["sites"]}
    assert sites["Bangalore DC"]["status"] == "up" and sites["Mumbai"]["status"] == "down"
    devs = {d["id"]: d for d in view["devices"]}
    assert devs[people.core]["latitude"] == 12.97 and not devs[people.core]["own_coordinates"]
    assert devs[people.far]["own_coordinates"] and devs[people.far]["latitude"] == 18.52
    link, = view["site_links"]
    assert link["manual"] and link["kind"] == "mpls" and link["device_links"] == 1
    assert link["status"] == "down" and link["protocols"] == ["lldp"]
    assert view["device_links"] == [{"source": people.core, "target": people.far,
                                     "protocol": "manual", "confidence": None, "status": "up"}]
    assert geo_routes.coords_from_text("Rack 4, 12") is None
    assert geo_routes.coords_from_text("lat=51.5 lon=-0.12") == (51.5, -0.12)

    # Offline tiles from storage/tiles, without authentication.
    (asset_dir / "tiles" / "3" / "4").mkdir(parents=True)
    (asset_dir / "tiles" / "3" / "4" / "2.png").write_bytes(png(4, 4))
    app = FastAPI()
    app.include_router(geo_routes.tiles_router)

    async def tiles():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return [(await c.get(p)).status_code for p in
                    ("/geo/tiles/3/4/2.png", "/geo/tiles/3/4/3.png", "/geo/tiles/3/9/2.png",
                     "/geo/tiles/3/..%2F..%2F/2.png")]
    assert run(tiles()) == [200, 404, 404, 404]
    assert actions(run, "site.") == ["site.create", "site.create"]
    assert "device.update" in actions(run, "device.")


# ── 7.3 panel ───────────────────────────────────────────────────────────────

def test_templates_match_models_and_fall_back_to_a_generic_grid():
    assert T.match("Cisco", "WS-C2960X-48FPD-L")["key"] == "cisco-c2960x-48"
    assert T.match("Juniper", "EX2300-24T")["key"] == "juniper-ex-24"
    assert T.match("Fortinet", "FGT60F")["key"] == "fortigate-60"
    assert T.match("Linux", None) is None
    groups, rest = T.layout(T.match("Juniper", "EX2300-24T"),
                            ["ge-0/0/0", "ge-0/0/23", "xe-0/1/0", "vlan.0", "me0"])
    assert [sum(1 for p in g["ports"] if p["interface"]) for g in groups] == [2, 1]
    assert groups[0]["ports"][0] == {"num": 0, "interface": "ge-0/0/0"}
    assert rest == ["me0", "vlan.0"]
    groups, rest = T.layout(None, [f"eth{i}" for i in range(14)] + ["lo", "docker0"])
    assert groups[0]["rows"] == 2 and len(groups[0]["ports"]) == 14 and rest == ["docker0", "lo"]


def test_panel_shows_live_port_state_rates_and_sensors(run, people, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)

    async def metrics():
        async with AsyncSessionLocal() as db:
            rows = []
            for i, st in ((1, 1), (2, 2), (49, 1)):
                lbl = {"interface": f"GigabitEthernet1/0/{i}"}
                rows.append(Metric(timestamp=now, device_id=people.core, metric_name="if_oper_status",
                                   metric_value=st, labels=lbl, label_hash=f"h{i}"))
                rows.append(Metric(timestamp=now, device_id=people.core, metric_name="if_speed_bps",
                                   metric_value=1e9, labels=lbl, label_hash=f"h{i}"))
            lbl = {"interface": "GigabitEthernet1/0/1"}
            for t, v in ((now - timedelta(seconds=100), 1000), (now, 126000)):
                rows.append(Metric(timestamp=t, device_id=people.core, metric_name="if_in_bytes",
                                   metric_value=v, labels=lbl, label_hash="h1"))
            rows.append(Metric(timestamp=now, device_id=people.core, metric_name="fg_sensor",
                               metric_value=4200, labels={"sensor": "FAN1"}, label_hash="s1"))
            rows.append(Metric(timestamp=now, device_id=people.core, metric_name="fg_sensor",
                               metric_value=55, labels={"sensor": "CPU temp"}, label_hash="s2"))
            db.add_all(rows)
            d = await db.get(Device, people.core)
            d.snmp_status = "on"
            await db.commit()
    run(metrics())

    async def fake_probe(ip, auth):
        return [{"kind": "psu", "name": "PS1", "status": "critical", "source": "CISCO-ENVMON-MIB"}]
    monkeypatch.setattr(S, "probe", fake_probe)
    S._cache.clear()
    st, p = call(run, people.op, "GET", f"/devices/{people.core}/panel")
    assert st == 200 and p["template"]["key"] == "cisco-c2960x-48" and p["template"]["matched"]
    ports = {pt["interface"]: pt for g in p["groups"] for pt in g["ports"] if pt["interface"]}
    assert ports["GigabitEthernet1/0/1"]["status"] == "up"
    assert ports["GigabitEthernet1/0/1"]["in_bps"] == 10000.0        # 125000 B * 8 / 100 s
    assert ports["GigabitEthernet1/0/2"]["status"] == "down"
    assert p["groups"][1]["ports"][0]["interface"] == "GigabitEthernet1/0/49"
    assert p["summary"] == {"up": 2, "down": 1, "other": 0}
    assert p["groups"][0]["ports"][5]["status"] == "empty"
    # Without an SNMP credential the probe is skipped and says why.
    assert p["sensor_error"] == "No SNMP credential on this device"
    assert [f["name"] for f in p["fans"]] == ["FAN1"] and p["psus"] == []

    monkeypatch.setattr(panel_routes, "_auth", lambda db, d: _const(object()))
    S._cache.clear()
    st, p = call(run, people.op, "GET", f"/devices/{people.core}/panel", params={"refresh": "true"})
    assert p["psus"] == [{"kind": "psu", "name": "PS1", "status": "critical",
                          "source": "CISCO-ENVMON-MIB"}] and p["sensor_error"] is None

    st, g = call(run, people.op, "GET", f"/devices/{people.far}/panel", params={"sensors": "false"})
    assert g["template"]["matched"] is False and g["groups"] == []
    assert call(run, people.limited, "GET", f"/devices/{people.core}/panel")[0] in (403, 404)


async def _const(v):
    return v
