"""Subnet groups: what an account can reach, and first-login passwords.

Handlers are called directly with a constructed User, as in
test_audit_permissions.py. get_current_user is the exception, because the
first-login rule lives there, so it gets a real Request.
"""
import json
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.api.deps import get_current_user
from app.api.routes import alerts as alert_routes
from app.api.routes import auth as auth_routes
from app.api.routes import compliance as compliance_routes
from app.api.routes import dashboard as dashboard_routes
from app.api.routes import devices as device_routes
from app.api.routes import metrics as metric_routes
from app.api.routes import subnet_groups as groups
from app.api.routes import topology as topology_routes
from app.api.routes import topology_map as map_routes
from app.api.routes import users as user_routes
from app.api.routes import ws as ws_routes
from app.core.access import allowed_device_ids
from app.core.database import AsyncSessionLocal
from app.core.security import create_access_token, hash_password, verify_password
from app.models.active_alert import ActiveAlert
from app.models.alert_rule import AlertRule
from app.models.device import Device
from app.models.subnet_group import SubnetGroup
from app.models.topology_link import TopologyLink
from app.models.topology_map import TopologyMap, TopologyMapEdge, TopologyMapNode
from app.models.user import User
from app.schemas.device import DeviceUpdate
from app.schemas.subnet_group import (
    AdminUserUpdate,
    AssignDevices,
    BranchCreate,
    BranchUpdate,
    EntryIn,
    GrantAccess,
    GroupCreate,
    GroupUpdate,
)
from app.schemas.user import ChangePassword

DEFAULT_PASSWORD = "Temp-pass-1"


@pytest.fixture
def estate(run):
    """An admin, and two devices in each of two subnets."""
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="root-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            db.add(admin)
            devices = [
                Device(ip_address="10.1.0.1", hostname="a1", status="up"),
                Device(ip_address="10.1.0.2", hostname="a2", status="up"),
                Device(ip_address="10.2.0.1", hostname="b1", status="up"),
                Device(ip_address="10.2.0.2", hostname="b2", status="down"),
            ]
            db.add_all(devices)
            await db.commit()
            for obj in (admin, *devices):
                await db.refresh(obj)
            return {"admin": admin, "a1": devices[0], "a2": devices[1],
                    "b1": devices[2], "b2": devices[3]}
    return run(go())


def _create_group(run, admin, name="Office A", cidr="10.1.0.0/24"):
    async def go():
        async with AsyncSessionLocal() as db:
            return await groups.create_group(
                GroupCreate(name=name, entries=[EntryIn(value=cidr)], default_password=DEFAULT_PASSWORD),
                db=db, user=admin,
            )
    return run(go())


def _new_account(run, admin, group_id, username="asha", role="operator"):
    async def go():
        async with AsyncSessionLocal() as db:
            await groups.grant_access(
                group_id, GrantAccess(username=username, role=role), db=db, _=admin,
            )
    run(go())
    return _load_user(run, username)


def _load_user(run, username):
    async def go():
        from sqlalchemy import select
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(User).where(User.username == username))).scalar_one()
    return run(go())


def _request(path):
    return Request({
        "type": "http", "method": "GET", "path": path, "headers": [],
        "client": ("10.0.0.9", 1234), "server": ("test", 80), "scheme": "http",
        "root_path": "", "query_string": b"",
    })


# ── Groups ──

def test_group_keeps_only_a_hash_and_normalises_the_subnet(run, estate):
    created = _create_group(run, estate["admin"], cidr="10.1.0.77/24")
    assert created.entries[0].value == "10.1.0.0/24"
    assert {d.ip_address for d in created.devices} == {"10.1.0.1", "10.1.0.2"}

    async def stored():
        async with AsyncSessionLocal() as db:
            return await db.get(SubnetGroup, created.id)
    row = run(stored())
    assert DEFAULT_PASSWORD not in row.default_password_hash
    assert verify_password(DEFAULT_PASSWORD, row.default_password_hash)


def test_device_discovered_later_joins_the_group(run, estate):
    created = _create_group(run, estate["admin"])

    async def go():
        async with AsyncSessionLocal() as db:
            db.add(Device(ip_address="10.1.0.200", status="up"))
            await db.commit()
            return await groups.get_group(created.id, db=db, user=estate["admin"])
    assert run(go()).device_count == 3


def test_bad_subnet_and_duplicate_name_are_refused(run, estate):
    _create_group(run, estate["admin"])

    async def attempt(name, cidr):
        async with AsyncSessionLocal() as db:
            await groups.create_group(
                GroupCreate(name=name, entries=[EntryIn(value=cidr)], default_password=DEFAULT_PASSWORD),
                db=db, user=estate["admin"],
            )
    with pytest.raises(HTTPException) as bad:
        run(attempt("Other", "not-a-subnet"))
    assert bad.value.status_code == 400
    with pytest.raises(HTTPException) as dup:
        run(attempt("office a", "10.3.0.0/24"))
    assert dup.value.status_code == 409


# ── Branches ──

def test_branches_nest_and_filter_the_topology_with_their_children(run, estate):
    admin, a1, a2 = estate["admin"], estate["a1"], estate["a2"]
    group = _create_group(run, admin)

    async def go():
        async with AsyncSessionLocal() as db:
            floor = await groups.create_branch(group.id, BranchCreate(name="Floor 1"), db=db, _=admin)
            room = await groups.create_branch(
                group.id, BranchCreate(name="Room 101", parent_id=floor.id), db=db, _=admin)
            await groups.assign_devices(
                group.id, AssignDevices(device_ids=[a1.id], branch_id=room.id), db=db, _=admin)
            await groups.assign_devices(
                group.id, AssignDevices(device_ids=[a2.id], branch_id=floor.id), db=db, _=admin)
            return (
                await groups.group_device_ids(group.id, branch_id=floor.id, db=db, user=admin),
                await groups.group_device_ids(group.id, branch_id=room.id, db=db, user=admin),
            )
    under_floor, under_room = run(go())
    assert set(under_floor) == {a1.id, a2.id}
    assert under_room == [a1.id]


def test_branch_cannot_move_inside_itself(run, estate):
    admin = estate["admin"]
    group = _create_group(run, admin)

    async def go():
        async with AsyncSessionLocal() as db:
            parent = await groups.create_branch(group.id, BranchCreate(name="P"), db=db, _=admin)
            child = await groups.create_branch(
                group.id, BranchCreate(name="C", parent_id=parent.id), db=db, _=admin)
            await groups.update_branch(
                group.id, parent.id, BranchUpdate(parent_id=child.id, move=True), db=db, _=admin)
    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 400


def test_deleting_a_branch_keeps_its_devices_and_removes_nested_branches(run, estate):
    admin, a1 = estate["admin"], estate["a1"]
    group = _create_group(run, admin)

    async def go():
        async with AsyncSessionLocal() as db:
            parent = await groups.create_branch(group.id, BranchCreate(name="P"), db=db, _=admin)
            child = await groups.create_branch(
                group.id, BranchCreate(name="C", parent_id=parent.id), db=db, _=admin)
            await groups.assign_devices(
                group.id, AssignDevices(device_ids=[a1.id], branch_id=child.id), db=db, _=admin)
            await groups.delete_branch(group.id, parent.id, db=db, _=admin)
        async with AsyncSessionLocal() as db:
            return await groups.get_group(group.id, db=db, user=admin)
    detail = run(go())
    assert detail.branches == []
    assert detail.device_count == 2
    assert all(d.branch_id is None for d in detail.devices)


def test_device_outside_the_subnet_cannot_be_assigned(run, estate):
    admin = estate["admin"]
    group = _create_group(run, admin)

    async def go():
        async with AsyncSessionLocal() as db:
            branch = await groups.create_branch(group.id, BranchCreate(name="P"), db=db, _=admin)
            await groups.assign_devices(
                group.id, AssignDevices(device_ids=[estate["b1"].id], branch_id=branch.id),
                db=db, _=admin)
    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 400


def test_narrowing_the_subnet_drops_assignments_it_no_longer_covers(run, estate):
    admin, a1, a2 = estate["admin"], estate["a1"], estate["a2"]
    group = _create_group(run, admin)

    async def go():
        async with AsyncSessionLocal() as db:
            branch = await groups.create_branch(group.id, BranchCreate(name="P"), db=db, _=admin)
            await groups.assign_devices(
                group.id, AssignDevices(device_ids=[a1.id, a2.id], branch_id=branch.id),
                db=db, _=admin)
            return await groups.update_group(
                group.id, GroupUpdate(entries=[EntryIn(value="10.1.0.1/32")]), db=db, user=admin)
    detail = run(go())
    assert [d.id for d in detail.devices] == [a1.id]
    assert detail.branches[0].device_count == 1


# ── First-login password ──

def test_new_account_starts_on_the_default_and_must_change_it(run, estate):
    group = _create_group(run, estate["admin"])
    user = _new_account(run, estate["admin"], group.id)
    assert verify_password(DEFAULT_PASSWORD, user.hashed_password)
    assert user.must_change_password is True
    assert user.restricted is True


def test_account_holding_a_default_password_can_reach_nothing_else(run, estate):
    group = _create_group(run, estate["admin"])
    user = _new_account(run, estate["admin"], group.id)
    token = create_access_token({"sub": user.username})

    async def call(path):
        async with AsyncSessionLocal() as db:
            return await get_current_user(_request(path), token=token, db=db)

    with pytest.raises(HTTPException) as err:
        run(call("/api/devices"))
    assert err.value.status_code == 403
    assert run(call("/api/auth/me")).id == user.id
    assert run(call("/api/auth/change-password")).id == user.id


@pytest.mark.parametrize("current, new, fragment", [
    ("wrong-password", "Brand-new-pass-9", "incorrect"),
    (DEFAULT_PASSWORD, "short-1A", "10 characters"),
    (DEFAULT_PASSWORD, "alllowercaseletters", "three of"),
    (DEFAULT_PASSWORD, "Asha-is-my-name-1", "username"),
])
def test_change_password_refuses_bad_input(run, estate, current, new, fragment):
    group = _create_group(run, estate["admin"])
    user = _new_account(run, estate["admin"], group.id)

    async def go():
        async with AsyncSessionLocal() as db:
            await auth_routes.change_password(
                ChangePassword(current_password=current, new_password=new),
                db=db, current_user=await db.get(User, user.id),
            )
    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 400
    assert fragment in err.value.detail
    assert _load_user(run, user.username).must_change_password is True


def test_default_cannot_be_reused_as_the_new_password(run, estate):
    async def go():
        async with AsyncSessionLocal() as db:
            group = await groups.create_group(
                GroupCreate(name="Strong", entries=[EntryIn(value="10.1.0.0/24")], default_password="Strong-default-9"),
                db=db, user=estate["admin"],
            )
            await groups.grant_access(group.id, GrantAccess(username="ravi"), db=db, _=estate["admin"])
    run(go())
    user = _load_user(run, "ravi")

    async def change():
        async with AsyncSessionLocal() as db:
            await auth_routes.change_password(
                ChangePassword(current_password="Strong-default-9", new_password="Strong-default-9"),
                db=db, current_user=await db.get(User, user.id),
            )
    with pytest.raises(HTTPException) as err:
        run(change())
    assert "different" in err.value.detail


def test_changing_the_password_releases_the_account(run, estate):
    group = _create_group(run, estate["admin"])
    user = _new_account(run, estate["admin"], group.id)

    async def go():
        async with AsyncSessionLocal() as db:
            await auth_routes.change_password(
                ChangePassword(current_password=DEFAULT_PASSWORD, new_password="Brand-new-pass-9"),
                db=db, current_user=await db.get(User, user.id),
            )
    run(go())
    fresh = _load_user(run, user.username)
    assert fresh.must_change_password is False
    assert verify_password("Brand-new-pass-9", fresh.hashed_password)
    assert not verify_password(DEFAULT_PASSWORD, fresh.hashed_password)

    async def call():
        async with AsyncSessionLocal() as db:
            token = create_access_token({"sub": fresh.username})
            return await get_current_user(_request("/api/devices"), token=token, db=db)
    assert run(call()).id == user.id


# ── Who can see what ──

@pytest.fixture
def restricted(run, estate):
    group = _create_group(run, estate["admin"])
    user = _new_account(run, estate["admin"], group.id)

    async def release():
        async with AsyncSessionLocal() as db:
            row = await db.get(User, user.id)
            row.must_change_password = False
            await db.commit()
    run(release())
    return _load_user(run, user.username)


def test_restricted_account_lists_only_its_groups_devices(run, estate, restricted):
    async def go():
        async with AsyncSessionLocal() as db:
            return await device_routes.list_devices(cidr=None, db=db, user=restricted)
    assert {d.ip_address for d in run(go())} == {"10.1.0.1", "10.1.0.2"}


def test_restricted_account_gets_404_for_a_device_outside_its_groups(run, estate, restricted):
    other = estate["b1"].id
    calls = [
        lambda db: device_routes.get_device(other, db=db, user=restricted),
        lambda db: device_routes.get_device_software(other, db=db, user=restricted),
        lambda db: device_routes.update_device(
            other, DeviceUpdate(location="x"), db=db, user=restricted),
        lambda db: metric_routes.get_latest_metrics(other, db=db, user=restricted),
        lambda db: metric_routes.get_bandwidth(other, hours=1, interface=None, db=db, user=restricted),
    ]

    async def attempt(call):
        async with AsyncSessionLocal() as db:
            await call(db)
    for call in calls:
        with pytest.raises(HTTPException) as err:
            run(attempt(call))
        assert err.value.status_code == 404


def test_restricted_account_sees_only_its_alerts_and_cannot_acknowledge_others(run, estate, restricted):
    async def seed():
        async with AsyncSessionLocal() as db:
            rule = AlertRule(metric_name="cpu_utilization", operator=">", threshold=90, severity="critical")
            db.add(rule)
            await db.flush()
            now = datetime.now(timezone.utc)
            mine = ActiveAlert(device_id=estate["a1"].id, alert_rule_id=rule.id, message="mine",
                               severity="critical", triggered_at=now)
            other = ActiveAlert(device_id=estate["b1"].id, alert_rule_id=rule.id, message="other",
                                severity="critical", triggered_at=now)
            db.add_all([mine, other])
            await db.commit()
            return other.id
    other_id = run(seed())

    async def read():
        async with AsyncSessionLocal() as db:
            return await alert_routes.list_active_alerts(db=db, user=restricted)
    assert [a.message for a in run(read())] == ["mine"]

    async def ack():
        async with AsyncSessionLocal() as db:
            await alert_routes.acknowledge_alert(other_id, db=db, user=restricted)
    with pytest.raises(HTTPException) as err:
        run(ack())
    assert err.value.status_code == 404


def test_restricted_topology_hides_links_and_map_nodes_outside_its_groups(run, estate, restricted):
    a1, a2, b1 = estate["a1"].id, estate["a2"].id, estate["b1"].id

    async def seed():
        async with AsyncSessionLocal() as db:
            db.add_all([
                TopologyLink(source_device_id=a1, target_device_id=a2, link_type="manual"),
                TopologyLink(source_device_id=a1, target_device_id=b1, link_type="manual"),
            ])
            tmap = TopologyMap(name="Default")
            db.add(tmap)
            await db.flush()
            nodes = [TopologyMapNode(map_id=tmap.id, device_id=d, x=0, y=0) for d in (a1, a2, b1)]
            db.add_all(nodes)
            await db.flush()
            db.add_all([
                TopologyMapEdge(map_id=tmap.id, source_node_id=nodes[0].id, target_node_id=nodes[1].id),
                TopologyMapEdge(map_id=tmap.id, source_node_id=nodes[0].id, target_node_id=nodes[2].id),
            ])
            await db.commit()
    run(seed())

    async def go():
        async with AsyncSessionLocal() as db:
            links = await topology_routes.list_links(db=db, user=restricted)
            tmap = await map_routes.get_map(db=db, user=restricted)
            return links, tmap
    links, tmap = run(go())
    assert [(l.source_device_id, l.target_device_id) for l in links] == [(a1, a2)]
    assert {n.device_id for n in tmap.nodes} == {a1, a2}
    assert len(tmap.edges) == 1


def test_restricted_account_cannot_run_estate_wide_actions(run, estate, restricted):
    async def clear():
        async with AsyncSessionLocal() as db:
            await map_routes.clear_map(db=db, user=restricted)
    with pytest.raises(HTTPException) as err:
        run(clear())
    assert err.value.status_code == 403

    with pytest.raises(HTTPException) as err:
        run(topology_routes.discover_topology(user=restricted))
    assert err.value.status_code == 403

    with pytest.raises(HTTPException) as err:
        compliance_routes._require_read(restricted)
    assert err.value.status_code == 403


def test_dashboard_counts_only_the_accounts_devices(run, estate, restricted):
    async def go():
        async with AsyncSessionLocal() as db:
            return await dashboard_routes.dashboard_pulse(user=restricted, db=db)
    assert run(go())["estate"] == 2


def test_dashboard_summary_runs_scoped_and_withholds_compliance(run, estate, restricted):
    dashboard_routes._CACHE.clear()

    async def go():
        async with AsyncSessionLocal() as db:
            return await dashboard_routes.dashboard_summary(hours=24, group_id=None, branch_id=None, user=restricted, db=db)
    summary = run(go())
    assert summary["estate"]["total"] == 2
    assert summary["compliance"] == {}


def test_list_of_groups_is_limited_to_the_accounts_own(run, estate, restricted):
    _create_group(run, estate["admin"], name="Office B", cidr="10.2.0.0/24")

    async def go():
        async with AsyncSessionLocal() as db:
            return (
                await groups.list_groups(db=db, user=restricted),
                await groups.list_groups(db=db, user=estate["admin"]),
            )
    mine, everyone = run(go())
    assert [g.name for g in mine] == ["Office A"]
    assert len(everyone) == 2


def test_removing_the_last_group_fails_closed(run, estate, restricted):
    async def go():
        async with AsyncSessionLocal() as db:
            group = (await groups.list_groups(db=db, user=restricted))[0]
            await groups.revoke_access(group.id, restricted.id, db=db, _=estate["admin"])
            return await allowed_device_ids(db, restricted)
    assert run(go()) == set()


def test_existing_accounts_keep_full_access_until_placed_in_a_group(run, estate):
    async def seed():
        async with AsyncSessionLocal() as db:
            user = User(username="veteran", role="operator", is_active=True,
                        hashed_password=hash_password("Veteran-pass-1"), device_scope="all")
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return user
    veteran = run(seed())
    group = _create_group(run, estate["admin"])

    async def before():
        async with AsyncSessionLocal() as db:
            return await allowed_device_ids(db, veteran)
    assert run(before()) is None

    async def grant():
        async with AsyncSessionLocal() as db:
            await groups.grant_access(group.id, GrantAccess(user_id=veteran.id), db=db, _=estate["admin"])
    run(grant())
    fresh = _load_user(run, "veteran")

    async def after():
        async with AsyncSessionLocal() as db:
            return await allowed_device_ids(db, fresh)
    assert run(after()) == {estate["a1"].id, estate["a2"].id}
    # Granting access alone leaves the account's own password in place.
    assert fresh.must_change_password is False
    assert verify_password("Veteran-pass-1", fresh.hashed_password)


@pytest.mark.parametrize("role", ["admin"])
def test_admins_cannot_be_narrowed_by_a_group(run, estate, role):
    async def seed():
        async with AsyncSessionLocal() as db:
            user = User(username=f"{role}-x", role=role, is_active=True,
                        hashed_password="x", device_scope="groups")
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return user
    user = run(seed())
    group = _create_group(run, estate["admin"])

    async def go():
        async with AsyncSessionLocal() as db:
            assert await allowed_device_ids(db, user) is None
            await groups.grant_access(group.id, GrantAccess(user_id=user.id), db=db, _=estate["admin"])
    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 400


def test_live_feed_only_passes_events_for_visible_devices():
    event = json.dumps({"type": "poll_result", "device_id": 5})
    assert ws_routes._visible(event, None) is True
    assert ws_routes._visible(event, {5}) is True
    assert ws_routes._visible(event, {6}) is False
    assert ws_routes._visible("not json", {5}) is False


# ── Names ──

def test_rename_is_admin_only_and_preserves_what_the_device_reports(run, estate):
    a1 = estate["a1"].id

    async def seed():
        async with AsyncSessionLocal() as db:
            user = User(username="op", role="operator", is_active=True, hashed_password="x")
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return user
    operator = run(seed())

    async def by_operator():
        async with AsyncSessionLocal() as db:
            await device_routes.update_device(
                a1, DeviceUpdate(display_name="Core"), db=db, user=operator)
    with pytest.raises(HTTPException) as err:
        run(by_operator())
    assert err.value.status_code == 403

    async def by_admin():
        async with AsyncSessionLocal() as db:
            return await device_routes.update_device(
                a1, DeviceUpdate(display_name="  Core switch  "), db=db, user=estate["admin"])
    renamed = run(by_admin())
    assert renamed.display_name == "Core switch"
    assert renamed.hostname == "a1"
    assert renamed.ip_address == "10.1.0.1"
    assert renamed.label == "Core switch"

    async def clear():
        async with AsyncSessionLocal() as db:
            return await device_routes.update_device(
                a1, DeviceUpdate(display_name=""), db=db, user=estate["admin"])
    cleared = run(clear())
    assert cleared.display_name is None
    assert cleared.label == "a1"


def test_operator_can_still_edit_other_device_fields(run, estate):
    async def go():
        async with AsyncSessionLocal() as db:
            user = User(username="op2", role="operator", is_active=True, hashed_password="x")
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return await device_routes.update_device(
                estate["a1"].id, DeviceUpdate(location="Rack 4"), db=db, user=user)
    assert run(go()).location == "Rack 4"


# ── Account administration ──

def test_admin_cannot_lock_themselves_out(run, estate):
    admin = estate["admin"]

    async def attempt(body):
        async with AsyncSessionLocal() as db:
            await user_routes.update_user(admin.id, body, db=db, admin=admin)
    for body in (AdminUserUpdate(is_active=False), AdminUserUpdate(role="operator")):
        with pytest.raises(HTTPException) as err:
            run(attempt(body))
        assert err.value.status_code == 400


def test_password_reset_forces_a_change_at_next_login(run, estate, restricted):
    from app.schemas.subnet_group import ResetPassword

    async def go():
        async with AsyncSessionLocal() as db:
            await user_routes.reset_password(
                restricted.id, ResetPassword(new_password="Another-temp-1"),
                db=db, admin=estate["admin"],
            )
    run(go())
    fresh = _load_user(run, restricted.username)
    assert fresh.must_change_password is True
    assert verify_password("Another-temp-1", fresh.hashed_password)


def test_admin_created_account_must_replace_its_temporary_password(run, estate):
    from app.schemas.subnet_group import AdminUserCreate

    async def go():
        async with AsyncSessionLocal() as db:
            return await user_routes.create_user(
                AdminUserCreate(username="meera", role="operator", password="Temp-pass-2"),
                db=db, _=estate["admin"],
            )
    created = run(go())
    assert created.must_change_password is True
    assert created.device_scope == "groups"
    assert verify_password("Temp-pass-2", _load_user(run, "meera").hashed_password)

    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 409


def test_auditor_limited_to_groups_stays_limited_and_loses_estate_wide_views(run, estate):
    from app.api.routes import audit as audit_routes
    from app.api.routes import reports as report_routes

    group = _create_group(run, estate["admin"])
    user = _new_account(run, estate["admin"], group.id, username="aud", role="auditor")
    assert user.restricted is True

    async def scope():
        async with AsyncSessionLocal() as db:
            return await allowed_device_ids(db, user)
    assert run(scope()) == {estate["a1"].id, estate["a2"].id}

    for check in (report_routes._require, compliance_routes._require_read, compliance_routes._require_run):
        with pytest.raises(HTTPException) as err:
            check(user)
        assert err.value.status_code == 403
    assert audit_routes._full_read(user) is False


def test_auditor_with_all_devices_keeps_full_authority(run, estate):
    from app.api.routes import audit as audit_routes
    from app.api.routes import reports as report_routes

    user = User(id=44, username="full", role="auditor", is_active=True, hashed_password="x", device_scope="all")
    assert user.restricted is False
    report_routes._require(user)
    compliance_routes._require_read(user)
    assert audit_routes._full_read(user) is True


def test_group_account_roles_exclude_the_retired_read_only():
    from pydantic import ValidationError
    from app.schemas.subnet_group import AdminUserCreate

    with pytest.raises(ValidationError):
        GrantAccess(username="old", role="read-only")
    with pytest.raises(ValidationError):
        AdminUserCreate(username="old", role="read-only", password="Temp-pass-1")
    with pytest.raises(ValidationError):
        AdminUserUpdate(role="read-only")
