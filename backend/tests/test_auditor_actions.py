"""An auditor may scan and delete devices and edit the topology, on the devices
it can see. Everything else that changes something stays closed to it.
"""
import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import select

from app.api.deps import get_current_user
from app.api.routes import credentials as credential_routes
from app.api.routes import devices as device_routes
from app.api.routes import discovery as discovery_routes
from app.api.routes import subnet_groups as groups
from app.api.routes import topology as topology_routes
from app.api.routes import topology_map as map_routes
from app.core.access import actionable_device_ids, allowed_device_ids
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.device import Device
from app.models.topology_link import TopologyLink
from app.models.topology_map import TopologyMapNode
from app.models.user import User
from app.schemas.subnet_group import EntryIn, GrantAccess, GroupCreate
from app.schemas.topology import MapEdgeCreate, MapNodeBulkCreate, MapNodePlacement


def _grant(run, admin, group_id, username, role, access_level=None):
    async def go():
        async with AsyncSessionLocal() as db:
            await groups.grant_access(
                group_id,
                GrantAccess(username=username, role=role, access_level=access_level),
                db=db, _=admin,
            )
            return (await db.execute(select(User).where(User.username == username))).scalar_one()
    return run(go())


@pytest.fixture
def estate(run):
    """Devices in two subnets, and a group over the first."""
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="root-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            db.add(admin)
            mine1 = Device(ip_address="10.1.0.1", hostname="mine1", status="up")
            mine2 = Device(ip_address="10.1.0.2", hostname="mine2", status="up")
            other = Device(ip_address="10.2.0.1", hostname="other", status="up")
            db.add_all([mine1, mine2, other])
            await db.commit()
            for obj in (admin, mine1, mine2, other):
                await db.refresh(obj)
            group = await groups.create_group(
                GroupCreate(name="Mine", entries=[EntryIn(value="10.1.0.0/24")],
                            default_password="Temp-pass-1"),
                db=db, user=admin,
            )
            return {"admin": admin, "mine1": mine1.id, "mine2": mine2.id,
                    "other": other.id, "group": group.id}
    data = run(go())
    data["auditor"] = _grant(run, data["admin"], data["group"], "limited", "auditor")
    return data


def _all_devices_auditor():
    return User(id=900, username="full", role="auditor", is_active=True,
                hashed_password="x", device_scope="all")


def _status(run, role, method, path, device_scope="all", json=None):
    app = FastAPI()
    for router in (device_routes.router, discovery_routes.router, credential_routes.router,
                   topology_routes.router, map_routes.router):
        app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, username="someone", role=role, is_active=True,
        hashed_password="x", device_scope=device_scope,
    )

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return (await client.request(method, path, json=json)).status_code
    return run(go())


# ── Which account may do what ──

def test_view_grant_lets_an_auditor_act_but_not_an_operator(run, estate):
    viewer = _grant(run, estate["admin"], estate["group"], "op-view", "operator", "view")

    async def go():
        async with AsyncSessionLocal() as db:
            return (
                await actionable_device_ids(db, estate["auditor"]),
                await actionable_device_ids(db, viewer),
                # What the SSH route reads. An auditor's grant still says view.
                await allowed_device_ids(db, estate["auditor"], write=True),
            )
    auditor, operator, ssh = run(go())
    assert auditor == {estate["mine1"], estate["mine2"]}
    assert operator == set()
    assert ssh == set()


@pytest.mark.parametrize("method,path", [
    ("POST", "/devices"),
    ("PUT", "/devices/1"),
    ("POST", "/discovery/scan"),
    ("GET", "/credentials"),
    ("POST", "/credentials"),
])
def test_other_changes_stay_closed_to_an_auditor(run, method, path):
    assert _status(run, "auditor", method, path, json={}) == 403


def test_an_operator_still_cannot_delete_a_device(run, estate):
    assert _status(run, "operator", "DELETE", f"/devices/{estate['mine1']}") == 403


@pytest.mark.parametrize("method,path", [
    ("POST", "/devices/rescan"),
    ("DELETE", "/devices/999999"),
    ("POST", "/topology/links"),
    ("DELETE", "/topology/links/999999"),
    ("POST", "/topology/map/nodes"),
    ("PUT", "/topology/map/positions"),
    ("DELETE", "/topology/map/nodes/999999"),
    ("POST", "/topology/map/edges"),
    ("DELETE", "/topology/map/edges/999999"),
])
def test_routes_let_an_auditor_through(run, method, path):
    # Past the role check: an empty body or unknown id fails later, not with 403.
    assert _status(run, "auditor", method, path, json={} if method != "DELETE" else None) != 403


# ── Inventory ──

@pytest.fixture
def fake_scan(monkeypatch):
    import discovery_worker

    async def scan_host(ip, communities, _):
        return {"status": "up", "hostname": f"scanned-{ip}"}
    monkeypatch.setattr(discovery_worker, "scan_host", scan_host)


def test_scan_all_reaches_only_the_auditors_devices(run, estate, fake_scan):
    async def go():
        async with AsyncSessionLocal() as db:
            return await device_routes.rescan_devices(
                device_routes.RescanRequest(all=True), db=db, user=estate["auditor"],
            )
    assert {r["device_id"] for r in run(go())} == {estate["mine1"], estate["mine2"]}


def test_selected_scan_drops_devices_out_of_reach(run, estate, fake_scan):
    async def go():
        async with AsyncSessionLocal() as db:
            return await device_routes.rescan_devices(
                device_routes.RescanRequest(device_ids=[estate["mine1"], estate["other"]]),
                db=db, user=estate["auditor"],
            )
    assert [r["device_id"] for r in run(go())] == [estate["mine1"]]


def test_scan_all_with_every_device(run, estate, fake_scan):
    async def go():
        async with AsyncSessionLocal() as db:
            return await device_routes.rescan_devices(
                device_routes.RescanRequest(all=True), db=db, user=_all_devices_auditor(),
            )
    assert len(run(go())) == 3


def test_auditor_deletes_its_own_device_but_not_another(run, estate):
    async def go():
        async with AsyncSessionLocal() as db:
            await device_routes.delete_device(estate["mine1"], db=db, user=estate["auditor"])
        async with AsyncSessionLocal() as db:
            assert await db.get(Device, estate["mine1"]) is None
            with pytest.raises(HTTPException) as err:
                await device_routes.delete_device(estate["other"], db=db, user=estate["auditor"])
            assert err.value.status_code == 404
            assert await db.get(Device, estate["other"]) is not None
    run(go())


# ── Topology ──

def _place(run, user, *device_ids):
    async def go():
        async with AsyncSessionLocal() as db:
            return await map_routes.place_nodes(
                MapNodeBulkCreate(nodes=[MapNodePlacement(device_id=d, x=0, y=0) for d in device_ids]),
                db=db, user=user,
            )
    return run(go())


def test_auditor_builds_the_map_on_its_own_devices(run, estate):
    auditor = estate["auditor"]
    placed = _place(run, auditor, estate["mine1"], estate["mine2"])
    assert len(placed.created) == 2
    with pytest.raises(HTTPException) as err:
        _place(run, auditor, estate["other"])
    assert err.value.status_code == 403

    async def go():
        async with AsyncSessionLocal() as db:
            edge = await map_routes.create_edge(
                MapEdgeCreate(source_node_id=placed.created[0].id, target_node_id=placed.created[1].id),
                db=db, user=auditor,
            )
            await map_routes.delete_edge(edge.id, db=db, user=auditor)
            await map_routes.remove_node(placed.created[0].id, db=db, user=auditor)
    run(go())


def test_group_auditor_clear_leaves_other_devices_on_the_map(run, estate):
    _place(run, estate["admin"], estate["mine1"], estate["other"])

    async def go():
        async with AsyncSessionLocal() as db:
            await map_routes.clear_map(db=db, user=estate["auditor"])
        async with AsyncSessionLocal() as db:
            return set((await db.execute(select(TopologyMapNode.device_id))).scalars().all())
    assert run(go()) == {estate["other"]}


def test_group_operator_still_cannot_clear_the_map(run, estate):
    operator = _grant(run, estate["admin"], estate["group"], "op", "operator")

    async def go():
        async with AsyncSessionLocal() as db:
            await map_routes.clear_map(db=db, user=operator)
    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 403


@pytest.fixture
def fake_discovery(monkeypatch, run, estate):
    import topology_discovery

    async def discover():
        async with AsyncSessionLocal() as db:
            db.add_all([
                TopologyLink(source_device_id=estate["mine1"], target_device_id=estate["mine2"],
                             link_type="discovered"),
                TopologyLink(source_device_id=estate["mine1"], target_device_id=estate["other"],
                             link_type="discovered"),
            ])
            await db.commit()
        return {"discovered": 2, "devices_scanned": 3, "infra_nodes": 3, "methods": []}
    monkeypatch.setattr(topology_discovery, "run_topology_discovery", discover)


def test_group_auditor_discovery_reports_only_what_it_can_see(run, estate, fake_discovery):
    async def go():
        async with AsyncSessionLocal() as db:
            return await topology_routes.discover_topology(db=db, user=estate["auditor"])
    assert run(go()) == {"discovered": 1}


def test_all_devices_auditor_gets_the_full_discovery_result(run, estate, fake_discovery):
    async def go():
        async with AsyncSessionLocal() as db:
            return await topology_routes.discover_topology(db=db, user=_all_devices_auditor())
    assert run(go())["discovered"] == 2


def test_group_operator_still_cannot_run_discovery(run, estate):
    operator = _grant(run, estate["admin"], estate["group"], "op", "operator")

    async def go():
        async with AsyncSessionLocal() as db:
            await topology_routes.discover_topology(db=db, user=operator)
    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 403
