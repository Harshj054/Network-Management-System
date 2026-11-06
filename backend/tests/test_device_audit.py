"""The device estate as the audit section reports it.

Two rules are under test here as much as the queries are, because both were
chosen deliberately and both are easy to erode later:

* Nothing is invented. A column with no value comes back None, not "" and
  not "unknown". Most of this estate has no hostname and almost none of it
  has a model; the panel has to be able to say so.
* Nothing is scored. There is no verdict, grade or percentage in the
  payload. `fields_recorded` is a count of what is on file. Judgements
  belong to the compliance engine, where they are attached to a run and a
  policy version that can be cited.

The handlers are called directly with a constructed User, in the same style
as test_audit_permissions, so these tests exercise the real SQL against a
real PostgreSQL database without standing up a second event loop.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app import audit
from app.api.routes.device_audit import (
    METRIC_WINDOW_HOURS,
    RosterFilters,
    dossier,
    facets,
    roster,
)
from app.core.database import AsyncSessionLocal
from app.models.active_alert import ActiveAlert
from app.models.device import Device
from app.models.installed_software import InstalledSoftware
from app.models.metric import Metric
from app.models.topology_link import TopologyLink
from app.models.user import User

ALICE, BOB = 101, 202


def _user(role: str = "admin", uid: int = ALICE, name: str = "alice") -> User:
    return User(id=uid, username=name, role=role, is_active=True,
                hashed_password="x")


def _now():
    return datetime.now(timezone.utc)


@pytest.fixture
def estate(run):
    """A small estate with every shape the panel has to render.

    full      -- every identity field populated, polled, alerting, software,
                 two neighbours
    bare      -- nothing but an IP address, which is the common case here
    stale     -- polled once, long ago: "has been polled" and "is being
                 polled" must not collapse into one answer
    """
    async def go():
        async with AsyncSessionLocal() as db:
            db.add_all([
                User(id=ALICE, username="alice", role="operator",
                     hashed_password="x", is_active=True),
                User(id=BOB, username="bob", role="operator",
                     hashed_password="x", is_active=True),
            ])
            await db.commit()

            full = Device(
                ip_address="10.0.0.1", hostname="core-sw-1", vendor="Cisco",
                model="C9300", os_info="IOS-XE 17.9", device_type="switch",
                location="Rack 1", status="up", snmp_status="on",
            )
            bare = Device(ip_address="10.0.0.2", status="down", snmp_status="off")
            stale = Device(ip_address="10.0.0.3", hostname="old-box",
                           status="up", snmp_status="off")
            peer = Device(ip_address="10.0.0.9", hostname="peer-1",
                          status="up", snmp_status="off")
            db.add_all([full, bare, stale, peer])
            await db.commit()
            ids = (full.id, bare.id, stale.id, peer.id)

            now = _now()
            db.add_all([
                # Two series under one name, so the single-value rule has
                # something to withhold, and one series under another.
                Metric(timestamp=now - timedelta(minutes=5), device_id=full.id,
                       metric_name="if_in_bytes", label_hash="eth0",
                       metric_value=100.0, labels={"if": "eth0"}),
                Metric(timestamp=now - timedelta(minutes=5), device_id=full.id,
                       metric_name="if_in_bytes", label_hash="eth1",
                       metric_value=200.0, labels={"if": "eth1"}),
                Metric(timestamp=now - timedelta(minutes=5), device_id=full.id,
                       metric_name="cpu_utilization", label_hash="",
                       metric_value=42.5, labels={}),
                # Outside the window: ever polled, not currently polled.
                Metric(timestamp=now - timedelta(hours=METRIC_WINDOW_HOURS + 6),
                       device_id=stale.id, metric_name="uptime",
                       label_hash="", metric_value=5.0, labels={}),
            ])
            db.add_all([
                ActiveAlert(device_id=full.id, message="link down",
                            severity="critical",
                            triggered_at=now - timedelta(hours=10)),
                ActiveAlert(device_id=full.id, message="cpu high",
                            severity="warning",
                            triggered_at=now - timedelta(hours=2)),
                ActiveAlert(device_id=full.id, message="was flapping",
                            severity="warning",
                            triggered_at=now - timedelta(hours=40),
                            resolved_at=now - timedelta(hours=38)),
            ])
            db.add_all([
                InstalledSoftware(device_id=full.id, software_name="openssl 3.0.2",
                                  discovered_at=now - timedelta(days=1)),
                InstalledSoftware(device_id=full.id, software_name="bash 5.1",
                                  discovered_at=now - timedelta(days=1)),
            ])
            db.add_all([
                TopologyLink(source_device_id=full.id, target_device_id=peer.id,
                             source_interface="Gi1/0/1",
                             target_interface="Gi1/0/2", link_type="lldp"),
                TopologyLink(source_device_id=peer.id, target_device_id=full.id,
                             source_interface="Gi0/1",
                             target_interface="Gi0/2", link_type="manual"),
            ])
            await db.commit()
            return ids

    return run(go())


def _call(run, handler, *args, role="admin", uid=ALICE, **kwargs):
    async def go():
        async with AsyncSessionLocal() as db:
            return await handler(*args, db=db,
                                 current_user=_user(role, uid), **kwargs)
    return run(go())


# ── the roster ──────────────────────────────────────────────────────────────

def test_roster_lists_every_device_once(run, estate):
    page = _call(run, roster, RosterFilters(limit=50))
    assert page.total == 4
    assert page.total_unfiltered == 4
    assert len(page.devices) == 4
    assert len({d.id for d in page.devices}) == 4


def test_unrecorded_fields_are_none_not_placeholders(run, estate):
    """The 'show blank, don't judge' rule, at the wire level.

    A placeholder such as "unknown" would read as a recorded value in an
    exported report, which is exactly the confusion the rule exists to
    prevent.
    """
    page = _call(run, roster, RosterFilters(q="10.0.0.2"))
    bare = page.devices[0]
    assert bare.hostname is None
    assert bare.vendor is None
    assert bare.model is None
    assert bare.os_info is None
    assert bare.device_type is None
    assert bare.location is None
    # Reachability is recorded for every device, so these are never blank.
    assert bare.status == "down"
    assert bare.snmp_status == "off"


def test_roster_carries_no_score_or_verdict(run, estate):
    """No grade is invented in this layer.

    If a score is ever wanted it has to come from a compliance run, which
    records the policy version it was measured against.
    """
    page = _call(run, roster, RosterFilters(limit=50))
    fields = set(type(page.devices[0]).model_fields)
    for banned in ("score", "grade", "verdict", "compliant", "completeness",
                   "health", "risk", "rating"):
        assert banned not in fields


def test_roster_aggregates_are_per_device(run, estate):
    full_id, bare_id, stale_id, peer_id = estate
    rows = {d.id: d for d in _call(run, roster, RosterFilters(limit=50)).devices}

    assert rows[full_id].open_alerts == 2          # the resolved one excluded
    assert rows[full_id].worst_open_severity == "critical"
    assert rows[full_id].software_count == 2
    assert rows[full_id].link_count == 2           # one in, one out
    assert rows[full_id].last_metric_at is not None

    assert rows[bare_id].open_alerts == 0
    assert rows[bare_id].worst_open_severity is None
    assert rows[bare_id].software_count == 0
    assert rows[bare_id].link_count == 0
    assert rows[bare_id].last_metric_at is None

    assert rows[peer_id].link_count == 2


def test_worst_severity_ranks_critical_above_warning(run, estate):
    full_id = estate[0]
    rows = {d.id: d for d in _call(run, roster, RosterFilters(limit=50)).devices}
    assert rows[full_id].open_alerts == 2
    # Both severities are open; the worse one has to win regardless of which
    # was inserted or triggered first.
    assert rows[full_id].worst_open_severity == "critical"


def test_search_matches_ip_hostname_and_vendor(run, estate):
    assert _call(run, roster, RosterFilters(q="core-sw")).total == 1
    assert _call(run, roster, RosterFilters(q="Cisco")).total == 1
    assert _call(run, roster, RosterFilters(q="10.0.0.")).total == 4
    assert _call(run, roster, RosterFilters(q="nothing-matches")).total == 0


def test_missing_filter_finds_blank_fields(run, estate):
    page = _call(run, roster, RosterFilters(missing="hostname"))
    assert page.total == 1
    assert page.devices[0].ip_address == "10.0.0.2"
    assert page.total_unfiltered == 4
    # Three of four have no vendor.
    assert _call(run, roster, RosterFilters(missing="vendor")).total == 3


def test_untagged_filter_is_distinct_from_a_value(run, estate):
    assert _call(run, roster, RosterFilters(device_type="untagged")).total == 3
    assert _call(run, roster, RosterFilters(device_type="switch")).total == 1


def test_with_alerts_filter_both_ways(run, estate):
    full_id = estate[0]
    on = _call(run, roster, RosterFilters(with_alerts=True))
    assert [d.id for d in on.devices] == [full_id]
    off = _call(run, roster, RosterFilters(with_alerts=False))
    assert full_id not in {d.id for d in off.devices}
    assert off.total == 3


def test_sort_puts_blanks_last_in_both_directions(run, estate):
    """A sort by a mostly-empty column must not open with blank rows.

    93% of this estate has no hostname. Without NULLS LAST, sorting by
    hostname shows nothing but empty cells on the first page.
    """
    for order in ("asc", "desc"):
        page = _call(run, roster, RosterFilters(sort="hostname", order=order))
        names = [d.hostname for d in page.devices]
        assert names[-1] is None, names
        assert all(n is not None for n in names[:-1]), names


def test_unknown_sort_column_falls_back(run, estate):
    page = _call(run, roster, RosterFilters(sort="'; drop table devices--"))
    assert page.total == 4


def test_pagination_does_not_repeat_or_drop(run, estate):
    seen = []
    for offset in (0, 2):
        page = _call(run, roster, RosterFilters(limit=2, offset=offset))
        assert page.total == 4
        seen += [d.id for d in page.devices]
    assert len(seen) == 4 and len(set(seen)) == 4


def test_facets_count_unrecorded_values(run, estate):
    f = _call(run, facets)
    vendors = {v["value"]: v["count"] for v in f.vendors}
    assert vendors["Cisco"] == 1
    assert vendors["untagged"] == 3
    assert f.total == 4
    labels = {v["value"]: v["label"] for v in f.vendors}
    assert labels["untagged"] == "Not recorded"


# ── the dossier ─────────────────────────────────────────────────────────────

def test_dossier_identity_counts_recorded_fields(run, estate):
    full_id, bare_id = estate[0], estate[1]

    d = _call(run, dossier, full_id)
    assert d.identity.hostname == "core-sw-1"
    assert d.identity.fields_recorded == d.identity.fields_tracked == 8

    b = _call(run, dossier, bare_id)
    # Only status and snmp_status, which every device has.
    assert b.identity.fields_recorded == 2
    assert b.identity.hostname is None


def test_dossier_withholds_last_value_for_multi_series_metrics(run, estate):
    """Regression: one interface's counter is not "the" value.

    `if_in_bytes` here has two series. Reporting either as the metric's last
    value attributes a number to the device that belongs to one port.
    """
    d = _call(run, dossier, estate[0])
    by_name = {m.metric_name: m for m in d.monitoring.metrics}

    assert by_name["if_in_bytes"].series == 2
    assert by_name["if_in_bytes"].last_value is None
    assert by_name["if_in_bytes"].last_at is not None

    assert by_name["cpu_utilization"].series == 1
    assert by_name["cpu_utilization"].last_value == 42.5


def test_polled_means_inside_the_window_not_ever(run, estate):
    """"Has been polled" and "is being polled" are different answers."""
    stale_id = estate[2]
    d = _call(run, dossier, stale_id)
    assert d.monitoring.polled is False
    assert d.monitoring.metrics == []
    # But the last datapoint is still reported, so the panel can say when.
    assert d.monitoring.last_metric_at is not None
    assert d.monitoring.window_hours == METRIC_WINDOW_HOURS


def test_dossier_alert_posture(run, estate):
    d = _call(run, dossier, estate[0]).monitoring
    assert d.open_alerts == 2
    assert d.open_critical == 1
    assert d.open_warning == 1
    assert d.resolved_alerts == 1
    assert d.worst_open_severity == "critical"
    assert 9 < d.oldest_open_hours < 11
    # Open alerts first, so an old unresolved one cannot be pushed off the
    # visible list by recent noise.
    assert d.alerts[0].resolved_at is None
    assert d.alerts[-1].resolved_at is not None
    # A resolved alert reports how long it was open, not how long ago it was.
    assert 1 < d.alerts[-1].age_hours < 3


def test_dossier_software_and_truncation_flags(run, estate):
    d = _call(run, dossier, estate[0])
    assert d.software.count == 2
    assert d.software.truncated is False
    assert [e.software_name for e in d.software.entries] == ["bash 5.1", "openssl 3.0.2"]
    assert d.software.last_discovered_at is not None

    empty = _call(run, dossier, estate[1])
    assert empty.software.count == 0
    assert empty.software.entries == []


def test_dossier_topology_reports_both_directions(run, estate):
    full_id, _, _, peer_id = estate
    t = _call(run, dossier, full_id).topology
    assert t.link_count == 2
    assert t.truncated is False

    out = [n for n in t.neighbours if n.direction == "outbound"]
    inb = [n for n in t.neighbours if n.direction == "inbound"]
    assert len(out) == len(inb) == 1

    # Interfaces are reported from this device's point of view regardless of
    # which end of the stored row it is.
    assert out[0].device_id == peer_id
    assert out[0].local_interface == "Gi1/0/1"
    assert out[0].remote_interface == "Gi1/0/2"
    assert inb[0].local_interface == "Gi0/2"
    assert inb[0].remote_interface == "Gi0/1"
    assert inb[0].hostname == "peer-1"


def test_dossier_404_for_unknown_device(run, estate):
    with pytest.raises(HTTPException) as e:
        _call(run, dossier, 999999)
    assert e.value.status_code == 404


# ── the change history, which follows the trail's own permissions ───────────

def test_history_count_follows_the_trail_permission_matrix(run, estate):
    """A device's history count must not leak other actors' activity.

    Operator and read-only see only their own events in the Activity trail.
    A count on the dossier that ignored that would report how much someone
    else had done to the device, which is the same disclosure by another
    route.
    """
    full_id = estate[0]

    async def change():
        async with AsyncSessionLocal() as db:
            from sqlalchemy import select
            device = (await db.execute(
                select(Device).where(Device.id == full_id)
            )).scalar_one()
            with audit.use_actor(audit.AuditActor(
                type=audit.ACTOR_USER, id=BOB, name="bob", source_ip="10.9.9.9"
            )):
                device.location = "Rack 2"
                await db.commit()
    run(change())

    # Bob made the change; alice is an operator and did not.
    assert _call(run, dossier, full_id, role="admin").history_count >= 1
    assert _call(run, dossier, full_id, role="auditor").history_count >= 1
    assert _call(run, dossier, full_id, role="operator", uid=ALICE).history_count == 0
    assert _call(run, dossier, full_id, role="operator", uid=BOB).history_count >= 1


def test_history_predates_trail_is_reported(run, estate):
    """The trail cannot cover a device older than the trail itself.

    Saying "1 change" without saying that would imply the device has only
    ever been changed once.
    """
    full_id = estate[0]

    async def backdate():
        async with AsyncSessionLocal() as db:
            from sqlalchemy import text
            # Both sides of the comparison have to exist for the flag to
            # mean anything: an event in the trail, and a device created
            # before it.
            await db.execute(text(
                "UPDATE devices SET created_at = now() - interval '400 days'"
                " WHERE id = :i"), {"i": full_id})
            await db.commit()
            device = (await db.execute(text(
                "SELECT id FROM devices WHERE id = :i"), {"i": full_id})).first()
            assert device
    run(backdate())

    async def change():
        async with AsyncSessionLocal() as db:
            from sqlalchemy import select
            d = (await db.execute(select(Device).where(Device.id == full_id))).scalar_one()
            with audit.use_actor(audit.AuditActor(
                type=audit.ACTOR_USER, id=ALICE, name="alice"
            )):
                d.location = "Rack 3"
                await db.commit()
    run(change())

    assert _call(run, dossier, full_id).history_predates_trail is True


# ── the two spellings of "nothing on file" ──────────────────────────────────

@pytest.fixture
def empty_string_host(run, estate):
    """A device whose hostname is '' rather than NULL.

    Not hypothetical: one device in the live estate is stored this way,
    against 944 with a NULL hostname. It was found because it sorted ahead
    of every real hostname and appeared in the filter list as an option with
    a blank label.
    """
    async def go():
        async with AsyncSessionLocal() as db:
            from sqlalchemy import text
            await db.execute(text(
                "UPDATE devices SET hostname = '', vendor = ''"
                " WHERE ip_address = '10.0.0.3'"))
            await db.commit()
    run(go())


def test_empty_string_reports_as_not_recorded(run, estate, empty_string_host):
    page = _call(run, roster, RosterFilters(q="10.0.0.3"))
    assert page.devices[0].hostname is None
    assert page.devices[0].vendor is None

    d = _call(run, dossier, estate[2])
    assert d.identity.hostname is None
    assert d.identity.vendor is None
    # And it does not count towards what is on file.
    assert d.identity.fields_recorded == 2


def test_empty_string_sorts_with_the_blanks(run, estate, empty_string_host):
    for order in ("asc", "desc"):
        page = _call(run, roster, RosterFilters(sort="hostname", order=order))
        names = [d.hostname for d in page.devices]
        # Two devices now have no hostname; both belong at the end.
        assert names[-2:] == [None, None], names
        assert all(n is not None for n in names[:-2]), names


def test_empty_string_is_one_untagged_bucket(run, estate, empty_string_host):
    f = _call(run, facets)
    vendors = {v["value"]: v["count"] for v in f.vendors}
    # Two NULL and one '' -- one bucket of three, not a bucket of two and a
    # second with a blank label, which is what happens without the NULLIF.
    assert vendors["untagged"] == 3
    assert all(v["label"] for v in f.vendors)
    assert len([v for v in f.vendors if v["value"] == "untagged"]) == 1


def test_untagged_filter_matches_both_spellings(run, estate, empty_string_host):
    """The filter has to return what the filter list promised.

    The facet says three devices have no vendor; selecting it must show
    three, not the two that happen to be NULL.
    """
    f = _call(run, facets)
    promised = {v["value"]: v["count"] for v in f.vendors}["untagged"]
    page = _call(run, roster, RosterFilters(vendor="untagged"))
    assert page.total == promised == 3


def test_missing_filter_matches_both_spellings(run, estate, empty_string_host):
    page = _call(run, roster, RosterFilters(missing="hostname"))
    assert page.total == 2
