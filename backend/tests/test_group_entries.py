"""Groups made of subnets, ranges, addresses and devices, and grants on them."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.api.routes import dashboard as dashboard_routes
from app.api.routes import device_audit as roster_routes
from app.api.routes import devices as device_routes
from app.api.routes import discovery as discovery_routes
from app.api.routes import subnet_groups as groups
from app.core.access import allowed_device_ids, load_membership
from app.core.database import AsyncSessionLocal
from app.core.membership import (
    Rules,
    build_rules,
    compute_membership,
    check_scan_method,
    expand_scan_targets,
    scan_address_count,
    find_conflicts,
    parse_entry,
    split_entries,
)
from app.core.security import hash_password
from app.models.device import Device
from app.models.user import User
from app.schemas.device import DeviceUpdate
from app.schemas.subnet_group import (
    AssignDevices,
    BranchCreate,
    EntryIn,
    GrantAccess,
    GrantUpdate,
    GroupCreate,
    GroupUpdate,
    ImportRequest,
    PreviewRequest,
)
from app.schemas.topology import ScanRequest


class E:
    def __init__(self, kind, value=None, device_id=None, exclude=False):
        self.kind, self.value, self.device_id, self.exclude = kind, value, device_id, exclude


@pytest.mark.parametrize("text, kind, value, count", [
    ("192.168.2.0/24", "subnet", "192.168.2.0/24", 256),
    ("192.168.2.77/24", "subnet", "192.168.2.0/24", 256),
    ("192.168.2.50", "ip", "192.168.2.50", 1),
    ("192.168.2.3-192.168.2.16", "range", "192.168.2.3-192.168.2.16", 14),
    ("192.168.2.3 - 192.168.2.16", "range", "192.168.2.3-192.168.2.16", 14),
    ("192.168.2.3 to 192.168.2.16", "range", "192.168.2.3-192.168.2.16", 14),
    ("192.168.2.3-16", "range", "192.168.2.3-192.168.2.16", 14),
    ("192.168.2.16-192.168.2.3", "range", "192.168.2.3-192.168.2.16", 14),
    ("192.168.2.5-192.168.2.5", "ip", "192.168.2.5", 1),
])
def test_every_way_of_writing_an_entry_normalises(text, kind, value, count):
    parsed = parse_entry(text)
    assert (parsed.kind, parsed.value, parsed.address_count) == (kind, value, count)


@pytest.mark.parametrize("text", ["nonsense", "300.1.1.1", "10.0.0.1-nonsense", "10.0.0.0/99", "10.0.0.1-::1", ""])
def test_bad_entries_are_refused(text):
    with pytest.raises(ValueError):
        parse_entry(text)


def test_pasted_text_splits_on_any_separator():
    assert split_entries("10.0.0.1, 10.0.0.2;10.0.0.3\n10.0.0.4 to 10.0.0.9  10.0.1.0/24") == [
        "10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4-10.0.0.9", "10.0.1.0/24",
    ]


def test_exclusions_punch_holes_in_a_subnet():
    rules = build_rules([
        E("subnet", "10.0.0.0/24"), E("ip", "10.0.0.1", exclude=True),
        E("range", "10.0.0.10-10.0.0.20", exclude=True),
    ])
    assert rules.has_ip("10.0.0.2") and rules.has_ip("10.0.0.21")
    assert not rules.has_ip("10.0.0.1") and not rules.has_ip("10.0.0.15")


def test_overlaps_are_found_and_exclusions_clear_them():
    a = build_rules([E("range", "10.0.0.3-10.0.0.16")])
    assert find_conflicts(build_rules([E("ip", "10.0.0.9")]), {"A": a}, {}) == ["10.0.0.9 is already in A"]
    assert find_conflicts(build_rules([E("subnet", "10.0.0.0/24")]), {"A": a}, {}) == [
        "10.0.0.3 to 10.0.0.16 is already in A",
    ]
    clear = build_rules([E("subnet", "10.0.0.0/24"), E("range", "10.0.0.3-10.0.0.16", exclude=True)])
    assert find_conflicts(clear, {"A": a}, {}) == []


def test_a_pinned_device_stays_with_its_group_when_its_ip_moves_into_another():
    a = build_rules([E("device", device_id=1)])
    b = build_rules([E("subnet", "10.0.0.0/24")])
    members = compute_membership({1: a, 2: b}, [(1, "10.0.0.5"), (2, "10.0.0.6")])
    assert members == {1: {1}, 2: {2}}


def test_a_device_is_never_in_two_groups():
    overlap = {1: build_rules([E("subnet", "10.0.0.0/24")]), 2: build_rules([E("ip", "10.0.0.5")])}
    members = compute_membership(overlap, [(1, "10.0.0.5")])
    assert sum(1 in m for m in members.values()) == 1


def test_pinned_device_inside_another_groups_range_is_a_conflict():
    range_group = build_rules([E("subnet", "10.0.0.0/24")])
    pin = build_rules([E("device", device_id=7)])
    found = find_conflicts(pin, {"Range": range_group}, {7: "10.0.0.9"}, {7: "laptop"})
    assert found == ["laptop (10.0.0.9) is already in Range"]
    reverse = find_conflicts(build_rules([E("ip", "10.0.0.9")]), {"Pin": build_rules([E("device", device_id=7)])}, {7: "10.0.0.9"})
    assert reverse == ["10.0.0.9 is already in Pin"]


def test_scan_targets_cover_ranges_and_refuse_too_many():
    assert expand_scan_targets("10.0.0.1-3,10.0.0.9") == ["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.9"]
    assert len(expand_scan_targets("10.0.0.0/30")) == 2
    with pytest.raises(ValueError):
        expand_scan_targets("10.0.0.0/15")


def test_scan_limit_is_a_slash_16():
    assert len(expand_scan_targets("10.20.0.0/16")) == 65534
    whole = expand_scan_targets("10.20.0.0-10.20.255.255")
    assert len(whole) == 65536 and whole[0] == "10.20.0.0" and whole[-1] == "10.20.255.255"
    with pytest.raises(ValueError):
        expand_scan_targets("10.20.0.0-10.21.0.0")


def test_range_keeps_dot_zero_and_dot_255():
    hosts = expand_scan_targets("192.168.50.0-192.168.100.255")
    assert len(hosts) == 13056
    assert "192.168.51.0" in hosts and "192.168.51.255" in hosts
    assert scan_address_count("192.168.50.0-192.168.100.255") == 13056
    assert scan_address_count("10.0.0.0/24") == 254
    assert scan_address_count("10.0.0.5") == 1


def test_scan_method_must_match_the_target():
    check_scan_method(None, "10.0.0.1-3,10.0.1.0/24")
    check_scan_method("ip", "10.0.0.7")
    check_scan_method("subnet", "10.0.0.0/24")
    check_scan_method("range", "10.0.0.0-10.0.3.255")
    check_scan_method("range", "10.0.0.9-10.0.0.9")
    for method, text in [
        ("ip", "10.0.0.0/24"), ("ip", "10.0.0.1-5"), ("ip", "10.0.0.1,10.0.0.2"),
        ("subnet", "10.0.0.7"), ("subnet", "10.0.0.1-9"),
        ("range", "10.0.0.0/24"), ("range", "10.0.0.1-2,10.0.0.5-6"),
        ("bogus", "10.0.0.1"),
    ]:
        with pytest.raises(ValueError):
            check_scan_method(method, text)


# ── Through the API ──

@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="boss", role="admin", is_active=True, hashed_password=hash_password("Admin-pass-1"))
            db.add(admin)
            devices = {
                i: Device(ip_address=f"10.5.0.{i}", hostname=f"d{i}", status="up")
                for i in (1, 3, 9, 16, 17, 50)
            }
            db.add_all(devices.values())
            await db.commit()
            await db.refresh(admin)
            for d in devices.values():
                await db.refresh(d)
            return {"admin": admin, **{f"d{i}": d for i, d in devices.items()}}
    return run(go())


def _make(run, admin, name, *values, device_ids=()):
    async def go():
        async with AsyncSessionLocal() as db:
            entries = [EntryIn(value=v.lstrip("!"), exclude=v.startswith("!")) for v in values]
            entries += [EntryIn(device_id=i) for i in device_ids]
            return await groups.create_group(
                GroupCreate(name=name, entries=entries, default_password="Temp-pass-1"), db=db, user=admin,
            )
    return run(go())


def _ips(detail):
    return {d.ip_address for d in detail.devices}


def test_a_group_mixes_a_range_an_ip_and_an_exclusion(run, estate):
    g = _make(run, estate["admin"], "Mix", "10.5.0.3-16", "10.5.0.50", "!10.5.0.9")
    assert _ips(g) == {"10.5.0.3", "10.5.0.16", "10.5.0.50"}
    assert [e.kind for e in g.entries] == ["range", "ip", "ip"]


def test_a_complete_subnet_still_works_and_new_devices_join(run, estate):
    g = _make(run, estate["admin"], "Whole", "10.5.0.0/24")
    assert g.device_count == 6

    async def go():
        async with AsyncSessionLocal() as db:
            db.add(Device(ip_address="10.5.0.200", status="up"))
            await db.commit()
            return await groups.get_group(g.id, db=db, user=estate["admin"])
    assert run(go()).device_count == 7


def test_a_second_group_cannot_overlap(run, estate):
    _make(run, estate["admin"], "First", "10.5.0.3-16")
    with pytest.raises(HTTPException) as err:
        _make(run, estate["admin"], "Second", "10.5.0.9")
    assert err.value.status_code == 409
    assert "First" in err.value.detail
    assert _make(run, estate["admin"], "Third", "10.5.0.17").device_count == 1


def test_a_group_needs_something_to_include(run, estate):
    with pytest.raises(HTTPException) as err:
        _make(run, estate["admin"], "Empty", "!10.5.0.1")
    assert err.value.status_code == 400


def test_specific_device_entry_follows_the_device(run, estate):
    d1 = estate["d1"]
    g = _make(run, estate["admin"], "Pin", device_ids=[d1.id])
    assert _ips(g) == {"10.5.0.1"}

    async def go():
        async with AsyncSessionLocal() as db:
            row = await db.get(Device, d1.id)
            row.ip_address = "10.9.9.9"
            await db.commit()
            return await groups.get_group(g.id, db=db, user=estate["admin"])
    assert _ips(run(go())) == {"10.9.9.9"}


def test_preview_reports_contents_conflicts_and_what_would_leave(run, estate):
    admin = estate["admin"]
    other = _make(run, admin, "Other", "10.5.0.50")
    g = _make(run, admin, "Edit", "10.5.0.1-16")

    async def go(entries, group_id):
        async with AsyncSessionLocal() as db:
            return await groups.preview_entries(
                PreviewRequest(entries=entries, group_id=group_id), db=db, _=admin,
            )
    narrowed = run(go([EntryIn(value="10.5.0.1-3")], g.id))
    assert narrowed.device_count == 2
    assert narrowed.leaving_count == 2
    assert narrowed.conflicts == []

    clash = run(go([EntryIn(value="10.5.0.50"), EntryIn(value="junk")], None))
    assert clash.conflicts == ["10.5.0.50 is already in Other"]
    assert clash.entries[1].error
    assert other.id


def _account(run, admin, group_id, name, role="operator", **grant):
    async def go():
        async with AsyncSessionLocal() as db:
            out = await groups.grant_access(
                group_id, GrantAccess(username=name, role=role, **grant), db=db, _=admin,
            )
            row = await db.get(User, out.id)
            row.must_change_password = False
            await db.commit()
            await db.refresh(row)
            return row
    return run(go())


def test_view_grant_can_see_but_not_change(run, estate):
    admin = estate["admin"]
    g = _make(run, admin, "A", "10.5.0.1-3")
    h = _make(run, admin, "B", "10.5.0.9")
    user = _account(run, admin, g.id, "mixed", access_level="operate")

    async def grant_b():
        async with AsyncSessionLocal() as db:
            await groups.grant_access(h.id, GrantAccess(user_id=user.id, access_level="view"), db=db, _=admin)
    run(grant_b())

    async def scopes():
        async with AsyncSessionLocal() as db:
            return await allowed_device_ids(db, user), await allowed_device_ids(db, user, write=True)
    read, write = run(scopes())
    assert read == {estate["d1"].id, estate["d3"].id, estate["d9"].id}
    assert write == {estate["d1"].id, estate["d3"].id}

    async def change(device):
        async with AsyncSessionLocal() as db:
            return await device_routes.update_device(device.id, DeviceUpdate(location="x"), db=db, user=user)
    assert run(change(estate["d1"])).location == "x"
    with pytest.raises(HTTPException) as err:
        run(change(estate["d9"]))
    assert err.value.status_code == 403
    with pytest.raises(HTTPException) as err:
        run(change(estate["d50"]))
    assert err.value.status_code == 404


def test_auditor_cannot_be_given_change_access(run, estate):
    g = _make(run, estate["admin"], "A", "10.5.0.1-3")
    with pytest.raises(HTTPException) as err:
        _account(run, estate["admin"], g.id, "reader", role="auditor", access_level="operate")
    assert err.value.status_code == 400


def test_branch_grant_limits_to_the_branch_and_what_is_nested_in_it(run, estate):
    admin = estate["admin"]
    g = _make(run, admin, "A", "10.5.0.0/24")

    async def setup():
        async with AsyncSessionLocal() as db:
            floor = await groups.create_branch(g.id, BranchCreate(name="Floor"), db=db, _=admin)
            room = await groups.create_branch(g.id, BranchCreate(name="Room", parent_id=floor.id), db=db, _=admin)
            await groups.assign_devices(g.id, AssignDevices(device_ids=[estate["d1"].id], branch_id=floor.id), db=db, _=admin)
            await groups.assign_devices(g.id, AssignDevices(device_ids=[estate["d3"].id], branch_id=room.id), db=db, _=admin)
            return floor.id, room.id
    floor_id, room_id = run(setup())
    user = _account(run, admin, g.id, "floorer", branch_id=floor_id)

    async def go():
        async with AsyncSessionLocal() as db:
            return (
                await allowed_device_ids(db, user),
                await groups.get_group(g.id, db=db, user=user),
            )
    scope, detail = run(go())
    assert scope == {estate["d1"].id, estate["d3"].id}
    assert _ips(detail) == {"10.5.0.1", "10.5.0.3"}
    assert detail.entries == []
    assert {b.id for b in detail.branches} == {floor_id, room_id}

    async def delete_branch():
        async with AsyncSessionLocal() as db:
            await groups.delete_branch(g.id, floor_id, db=db, _=admin)
            return await allowed_device_ids(db, user)
    assert run(delete_branch()) == set()


def test_access_stops_when_it_expires_and_can_be_extended(run, estate):
    admin = estate["admin"]
    g = _make(run, admin, "A", "10.5.0.1-3")
    soon = datetime.now(timezone.utc) + timedelta(days=1)
    user = _account(run, admin, g.id, "temp", expires_at=soon)

    async def scope():
        async with AsyncSessionLocal() as db:
            return await allowed_device_ids(db, user)
    assert len(run(scope())) == 2

    async def expire_it():
        from sqlalchemy import text
        async with AsyncSessionLocal() as db:
            await db.execute(text("UPDATE subnet_group_users SET expires_at = now() - interval '1 minute'"))
            await db.commit()
    run(expire_it())
    assert run(scope()) == set()

    async def listed():
        async with AsyncSessionLocal() as db:
            return await groups.list_groups(db=db, user=user), await groups.get_group(g.id, db=db, user=admin)
    mine, detail = run(listed())
    assert mine == []
    assert detail.users[0].expired is True

    async def past():
        async with AsyncSessionLocal() as db:
            await groups.update_access(
                g.id, user.id, GrantUpdate(expires_at=datetime.now(timezone.utc) - timedelta(days=1)), db=db, _=admin,
            )
    with pytest.raises(HTTPException):
        run(past())

    async def extend():
        async with AsyncSessionLocal() as db:
            await groups.update_access(g.id, user.id, GrantUpdate(expires_at=None), db=db, _=admin)
    run(extend())
    assert len(run(scope())) == 2


def test_csv_import_checks_first_and_is_all_or_nothing(run, estate):
    admin = estate["admin"]
    _make(run, admin, "Existing", "10.5.0.50")
    good = "group,entries,description\nAccounts,10.5.0.1-3 !10.5.0.2,Team\nAccounts,10.5.0.9\nOther,10.5.0.16\n"

    async def send(text, dry_run=True, password=None):
        async with AsyncSessionLocal() as db:
            return await groups.import_groups(
                ImportRequest(csv=text, dry_run=dry_run, default_password=password), db=db, user=admin,
            )

    checked = run(send(good))
    assert checked.problems == [] and checked.created == 0
    assert [(g.name, g.device_count) for g in checked.groups] == [("Accounts", 3), ("Other", 1)]

    async def count():
        async with AsyncSessionLocal() as db:
            return len(await groups.list_groups(db=db, user=admin))
    assert run(count()) == 1

    assert run(send(good, dry_run=False)).problems[0].message.startswith("Set a default password")
    bad = "Good,10.5.0.17\nClash,10.5.0.50\nBroken,not-an-ip\nInternal,10.5.0.17\n"
    result = run(send(bad, dry_run=False, password="Temp-pass-1"))
    assert result.created == 0
    messages = " ".join(p.message for p in result.problems)
    assert "already in Existing" in messages and "not-an-ip" in messages and "already in Good" in messages
    assert run(count()) == 1

    assert run(send(good, dry_run=False, password="Temp-pass-1")).created == 2
    assert run(count()) == 3


def test_filters_narrow_the_dashboard_and_the_audit_roster(run, estate):
    admin = estate["admin"]
    g = _make(run, admin, "A", "10.5.0.1-3")
    dashboard_routes._CACHE.clear()

    async def go():
        async with AsyncSessionLocal() as db:
            summary = await dashboard_routes.dashboard_summary(
                hours=24, group_id=g.id, branch_id=None, user=admin, db=db,
            )
            roster = await roster_routes.build_roster(db, roster_routes.RosterFilters(group_id=g.id))
            return summary, roster
    summary, roster = run(go())
    assert summary["estate"]["total"] == 2
    assert {d.ip_address for d in roster.devices} == {"10.5.0.1", "10.5.0.3"}


def test_editing_entries_only_touches_what_changed_and_prunes_branches(run, estate):
    admin = estate["admin"]
    g = _make(run, admin, "A", "10.5.0.1-16")

    async def go():
        async with AsyncSessionLocal() as db:
            b = await groups.create_branch(g.id, BranchCreate(name="B"), db=db, _=admin)
            await groups.assign_devices(
                g.id, AssignDevices(device_ids=[estate["d1"].id, estate["d9"].id], branch_id=b.id), db=db, _=admin,
            )
            return await groups.update_group(
                g.id, GroupUpdate(entries=[EntryIn(value="10.5.0.1-3")]), db=db, user=admin,
            )
    detail = run(go())
    assert _ips(detail) == {"10.5.0.1", "10.5.0.3"}
    assert detail.branches[0].device_count == 1


def test_a_range_can_be_scanned_but_a_bad_one_is_refused_up_front(run, estate):
    async def go():
        async with AsyncSessionLocal() as db:
            await discovery_routes.trigger_scan(ScanRequest(subnet="garbage"), db=db, user=estate["admin"])
    with pytest.raises(HTTPException) as err:
        run(go())
    assert err.value.status_code == 400


def test_existing_membership_helper_matches_group_contents(run, estate):
    g = _make(run, estate["admin"], "A", "10.5.0.1-3")

    async def go():
        async with AsyncSessionLocal() as db:
            return await load_membership(db)
    assert run(go())[g.id] == {estate["d1"].id, estate["d3"].id}
    assert isinstance(build_rules([]), Rules)


def test_audit_panel_is_limited_to_the_accounts_devices(run, estate):
    from app.models.topology_link import TopologyLink

    admin = estate["admin"]
    g = _make(run, admin, "A", "10.5.0.1-3")
    user = _account(run, admin, g.id, "reader", role="auditor")
    d1, d3, d9 = estate["d1"].id, estate["d3"].id, estate["d9"].id

    async def seed():
        async with AsyncSessionLocal() as db:
            db.add_all([
                TopologyLink(source_device_id=d1, target_device_id=d3, link_type="manual"),
                TopologyLink(source_device_id=d1, target_device_id=d9, link_type="manual"),
            ])
            await db.commit()
    run(seed())

    async def go():
        async with AsyncSessionLocal() as db:
            roster = await roster_routes.roster(
                roster_routes.RosterFilters(), db=db, current_user=user,
            )
            facets = await roster_routes.facets(db=db, current_user=user)
            record = await roster_routes.dossier(d1, db=db, current_user=user)
            return roster, facets, record
    roster, facets, record = run(go())

    assert {d.ip_address for d in roster.devices} == {"10.5.0.1", "10.5.0.3"}
    assert roster.total_unfiltered == 2
    assert next(d for d in roster.devices if d.id == d1).link_count == 1
    assert facets.total == 2
    assert [n.device_id for n in record.topology.neighbours] == [d3]
    assert record.topology.link_count == 1

    async def outside():
        async with AsyncSessionLocal() as db:
            await roster_routes.dossier(d9, db=db, current_user=user)
    with pytest.raises(HTTPException) as err:
        run(outside())
    assert err.value.status_code == 404

    async def as_admin():
        async with AsyncSessionLocal() as db:
            return (
                await roster_routes.roster(roster_routes.RosterFilters(), db=db, current_user=admin),
                await roster_routes.dossier(d1, db=db, current_user=admin),
            )
    full, full_record = run(as_admin())
    assert full.total == 6
    assert full_record.topology.link_count == 2
