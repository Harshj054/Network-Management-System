"""Task 10.1: remote / regional pollers.

The central API, the remote poller and the regional relay are wired
together in-process: a remote node's upstream is the real FastAPI app over
an ASGI transport, so heartbeat, lease, config, buffering, relaying and the
central drain all run their production code paths against the test DB.
"""
import gzip
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app import audit
from app.api.deps import get_current_user
from app.api.routes import pollers as routes
from app.collection.contract import AVAILABILITY, SYSTEM, CollectResult
from app.collection.scheduler import Scheduler
from app.collection.snmp_helpers import _m
from app.core.database import AsyncSessionLocal
from app.core.security import encrypt_value, hash_password
from app.models.audit_event import AuditEvent
from app.models.availability import DeviceStateChange, PollerRun
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.models.metric import Metric
from app.models.poller_node import CollectBatch, PollerNode
from app.models.user import User
from app.pollers import assign, ingest
from app.pollers.health import Watcher
from app.remote import relay
from app.remote.buffer import Buffer
from app.remote.node import RemoteNode, Settings, Upstream, UpstreamError

NOW = datetime.now(timezone.utc).replace(microsecond=0)
H = lambda h: (NOW - timedelta(hours=h)).isoformat()  # noqa: E731
COMMUNITY = "c0mmunity-Remote-7"


def central_app(user=None) -> FastAPI:
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.include_router(routes.collect_router, prefix="/api")
    if user is not None:
        async def as_user():
            audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
            return user
        app.dependency_overrides[get_current_user] = as_user
    return app


def call(run, user, method, path, body=None, params=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=central_app(user)),
                                     base_url="http://t") as c:
            r = await c.request(method, "/api" + path, json=body, params=params)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def node_call(run, method, path, token, body=None, headers=None, raw=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=central_app()),
                                     base_url="http://t") as c:
            h = {"Authorization": f"Bearer {token}", **(headers or {})}
            r = await c.request(method, "/api" + path, json=body, headers=h, content=raw)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


class AsgiUpstream(Upstream):
    """A node's upstream that is an in-process ASGI app (central or a relay)."""

    def __init__(self, s, app, down=False):
        self.base, self.token, self.context = "http://t", s.token, None
        self.app, self.down, self.sent = app, down, []

    async def request(self, method, path, body=None, headers=None, timeout=60):
        if self.down:
            raise UpstreamError("ConnectionRefusedError: link down")
        self.sent.append((method, path, dict(headers or self.headers())))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://t") as c:
            r = await c.request(method, path, content=body,
                                headers=headers if headers is not None else self.headers())
            return r.status_code, dict(r.headers), r.content


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="p-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="p-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            cred = Credential(name="snmp-site", type="snmp_v2c",
                              community_string=encrypt_value(COMMUNITY))
            site = [Device(ip_address=f"10.60.0.{i}", hostname=f"site{i}", status="unknown")
                    for i in (1, 2)]
            hq = Device(ip_address="10.1.0.1", hostname="hq", status="up")
            db.add_all([admin, op, cred, hq, *site])
            await db.flush()
            for d in (*site, hq):
                await db.execute(device_credentials.insert().values(device_id=d.id, credential_id=cred.id))
            await db.commit()
            return SimpleNamespace(admin=admin, op=op, site=[d.id for d in site], hq=hq.id)
    return run(go())


def make_nodes(run, people):
    st, regional = call(run, people.admin, "POST", "/pollers/nodes",
                        {"name": "Region-East", "role": "regional"})
    assert st == 201 and regional["node"]["name"] == "region-east"
    st, remote = call(run, people.admin, "POST", "/pollers/nodes",
                      {"name": "site-a", "role": "remote",
                       "parent_id": regional["node"]["id"]})
    assert st == 201 and remote["token"].startswith("nmsp_")
    st, _ = call(run, people.admin, "POST", "/pollers/assignments",
                 {"node_id": remote["node"]["id"], "scope_type": "subnet",
                  "scope_value": "10.60.0.7/24"})
    assert st == 201
    return regional, remote


def settings_for(node, token, tmp_path, relay_port=None):
    return Settings(central_url="http://t", node=node, token=token,
                    storage=str(tmp_path / node), relay_port=relay_port)


# ── placement ───────────────────────────────────────────────────────────────

def _node(i, role="remote", parent=None, hb=NOW, mode="parent", fo=None):
    return assign.NodeInfo(id=i, name=f"n{i}", role=role, parent_id=parent, enabled=True,
                           failover_mode=mode, failover_node_id=fo,
                           failover_after_seconds=120, last_heartbeat_at=hb)


def test_ownership_rules_and_failover_paths():
    stale = NOW - timedelta(minutes=10)
    nodes = {1: _node(1, "regional"), 2: _node(2, parent=1), 3: _node(3, parent=1),
             4: _node(4, "ot_edge", mode="none")}
    rules = [assign.Rule(2, "subnet", "10.0.0.0/8"), assign.Rule(3, "subnet", "10.5.0.0/16"),
             assign.Rule(1, "device", "9"), assign.Rule(3, "group", "7"),
             assign.Rule(4, "subnet", "172.16.0.0/12")]
    devices = [(1, "10.1.1.1", None), (2, "10.5.1.1", None), (9, "10.5.1.9", None),
               (10, "192.168.1.1", None), (11, "192.168.9.9", None),
               (20, "172.16.0.5", "ot"), (21, "192.168.5.5", "ot"), (22, "172.16.0.6", None)]
    placed = assign.resolve(nodes, rules, devices, {7: {11}}, NOW)
    assert (placed[1].owner, placed[2].owner, placed[9].owner) == (2, 3, 1)   # longest prefix, device rule
    assert placed[10].owner is None and placed[11].owner == 3                 # default, group
    assert placed[20].owner == 4 and placed[20].chain == (4,)                 # OT edge, no central
    assert placed[21].reason == "ot-unassigned" and not placed[21].polled     # nobody may poll it
    assert placed[22].owner is None                                           # OT edge ignores IT devices

    # Remote silent: its work moves to the regional; both silent: to central.
    nodes[2] = _node(2, parent=1, hb=stale)
    p = assign.resolve(nodes, rules, devices, {}, NOW)[1]
    assert (p.effective, p.chain, p.failed_over) == (1, (2, 1, None), True)
    nodes[1] = _node(1, "regional", hb=stale)
    p = assign.resolve(nodes, rules, devices, {}, NOW)[1]
    assert (p.effective, p.chain) == (None, (2, 1, None))
    # "none": the devices wait for their node, unpolled. OT edges never move.
    nodes[2] = _node(2, parent=1, hb=stale, mode="none")
    p = assign.resolve(nodes, rules, devices, {}, NOW)[1]
    assert (p.effective, p.polled, p.chain) == (2, False, (2,))
    assert assign.resolve(nodes, rules, devices, {}, NOW)[2].chain == (3, 1, None)   # healthy, full path
    nodes[4] = _node(4, "ot_edge", hb=stale, mode="parent")
    p = assign.resolve(nodes, rules, devices, {}, NOW)[20]
    assert (p.effective, p.polled) == (4, False)
    # A failover loop ends at central instead of spinning.
    nodes[5], nodes[6] = _node(5, hb=stale, mode="node", fo=6), _node(6, hb=stale, mode="node", fo=5)
    assert assign.place(5, nodes, NOW)[0] is None


# ── API ─────────────────────────────────────────────────────────────────────

def test_nodes_tokens_assignments_and_audit(run, people):
    st, _ = call(run, people.op, "POST", "/pollers/nodes", {"name": "x"})
    assert st == 403
    regional, remote = make_nodes(run, people)
    rid = remote["node"]["id"]

    async def stored():
        async with AsyncSessionLocal() as db:
            return await db.get(PollerNode, rid)
    n = run(stored())
    assert n.token_hash != remote["token"] and len(n.token_hash) == 64      # only a hash is kept

    st, nodes = call(run, people.op, "GET", "/pollers/nodes")
    assert st == 200 and all("token" not in x for x in nodes)
    by = {x["name"]: x for x in nodes}
    assert by["site-a"]["devices_owned"] == 2 and by["site-a"]["status"] == "never"
    assert by["site-a"]["parent"] == "region-east"

    # Validation: upstream must be regional, no loops, subnet must parse, one owner per scope.
    assert call(run, people.admin, "POST", "/pollers/nodes",
                {"name": "bad", "parent_id": rid})[0] == 422
    assert call(run, people.admin, "PUT", f"/pollers/nodes/{regional['node']['id']}",
                {"parent_id": regional["node"]["id"]})[0] == 422
    assert call(run, people.admin, "POST", "/pollers/assignments",
                {"node_id": rid, "scope_type": "subnet", "scope_value": "nope"})[0] == 422
    assert call(run, people.admin, "POST", "/pollers/assignments",
                {"node_id": rid, "scope_type": "subnet", "scope_value": "10.60.0.0/24"})[0] == 409

    # Rotation: the old token stops working at once.
    old = remote["token"]
    st, rot = call(run, people.admin, "POST", f"/pollers/nodes/{rid}/rotate-token")
    assert st == 200 and rot["token"] != old
    hb = {"instance_id": "instance-aaaa"}
    assert node_call(run, "POST", "/collect/heartbeat", old, hb)[0] == 401
    assert node_call(run, "POST", "/collect/heartbeat", rot["token"], hb)[0] == 200

    async def actions():
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(AuditEvent).where(
                AuditEvent.action.startswith("poller")).order_by(AuditEvent.seq))).scalars().all()
            return [(e.action, json.dumps(e.detail or {}, default=str))
                    for e in rows]
    acts = run(actions())
    names = [a for a, _ in acts]
    assert names.count("poller_node.create") == 2 and "poller_assignment.create" in names
    assert "poller_node.rotate_token" in names
    assert all(old not in blob and rot["token"] not in blob for _, blob in acts)


def test_collect_lease_config_batch_and_relay_checks(run, people):
    regional, remote = make_nodes(run, people)
    token = remote["token"]
    assert node_call(run, "POST", "/collect/heartbeat", "nmsp_wrong", {"instance_id": "i-1234567"})[0] == 401
    st, hb = node_call(run, "POST", "/collect/heartbeat", token, {
        "instance_id": "instance-one", "version": "10.1", "stats": {"buffered_items": 5},
        "runs": [{"run_key": "site-a-r1", "started_at": H(2), "last_seen_at": H(1.5)}]})
    assert st == 200 and hb["devices"] == 2
    # The per-node lock: a second instance is refused while the lease runs.
    st, _ = node_call(run, "POST", "/collect/heartbeat", token, {"instance_id": "instance-two"})
    assert st == 409
    assert node_call(run, "GET", "/collect/config?instance_id=instance-two", token)[0] == 409
    st, cfg = node_call(run, "GET", "/collect/config?instance_id=instance-one", token)
    assert st == 200 and sorted(d["id"] for d in cfg["devices"]) == sorted(people.site)
    assert {d["snmp_community"] for d in cfg["devices"]} == {COMMUNITY}
    assert cfg["assignment"] == hb["assignment"]

    body = {"batch_id": "b-1", "node": "site-a", "items": [], "runs": [
        {"run_key": "site-a-r1", "started_at": H(3), "last_seen_at": H(1)}]}
    assert node_call(run, "POST", "/collect/batch", token, body)[1]["status"] == "stored"
    assert node_call(run, "POST", "/collect/batch", token, body)[1]["status"] == "duplicate"
    assert node_call(run, "POST", "/collect/batch", token, {**body, "node": "other"})[0] == 403
    raw = gzip.compress(json.dumps({**body, "batch_id": "b-2"}).encode())
    assert node_call(run, "POST", "/collect/batch", token, raw=raw,
                     headers={"Content-Encoding": "gzip", "Content-Type": "application/json"})[0] == 200

    async def runs():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(PollerRun).where(PollerRun.node_id.is_not(None)))).scalars().all()
    (r,) = run(runs())
    # Merged, not doubled; widened to what both reports covered.
    assert r.run_key == "site-a-r1"
    assert r.started_at.isoformat() == H(3) and r.last_seen_at.isoformat() == H(1)

    # Relaying: the hop must authenticate and be one of the node's upstreams.
    st, other_reg = call(run, people.admin, "POST", "/pollers/nodes", {"name": "region-west", "role": "regional"})
    via_ok = {"X-Poller-Via": "region-east", "X-Poller-Via-Token": regional["token"]}
    via_bad = {"X-Poller-Via": "region-west", "X-Poller-Via-Token": other_reg["token"]}
    assert node_call(run, "POST", "/collect/batch", token, {**body, "batch_id": "b-3"}, via_ok)[0] == 200
    assert node_call(run, "POST", "/collect/batch", token, {**body, "batch_id": "b-4"}, via_bad)[0] == 403
    assert node_call(run, "POST", "/collect/batch", token, {**body, "batch_id": "b-5"},
                     {"X-Poller-Via": "region-east", "X-Poller-Via-Token": "nmsp_forged"})[0] == 403
    # A disabled node is refused; an OT edge may not use the two-way path.
    st, ot = call(run, people.admin, "POST", "/pollers/nodes", {"name": "ot-1", "role": "ot_edge"})
    assert st == 201 and ot["node"]["transport"].startswith("one-way")
    assert node_call(run, "POST", "/collect/batch", ot["token"], {**body, "batch_id": "b-6"})[0] == 403
    call(run, people.admin, "PUT", f"/pollers/nodes/{remote['node']['id']}", {"enabled": False})
    assert node_call(run, "POST", "/collect/batch", token, {**body, "batch_id": "b-7"})[0] == 403


def test_remote_node_buffers_offline_then_central_applies_in_order(run, people, tmp_path):
    regional, remote = make_nodes(run, people)
    s = settings_for("site-a", remote["token"], tmp_path)
    up = AsgiUpstream(s, central_app())
    node = RemoteNode(s, upstream=up)
    run(node.heartbeat())
    run(node.fetch_config())
    snap = run(node.snapshot())
    assert sorted(snap.devices) == sorted(people.site)
    sched = node.scheduler
    sched.devices = snap.devices
    d1, d2 = people.site

    def job(dev, comp):
        spec = SimpleNamespace(device_id=dev, component=comp, interval=60, label=comp,
                               resolution=SimpleNamespace(scope_type="default", scope_id=None,
                                                          policy_id=None, profile_id=None, window=None),
                               targets=None, exclude=frozenset(), key=(dev, comp))
        return SimpleNamespace(spec=spec, next_due=0.0, version=0, last_run_wall=None, last_duration=None,
                               last_method=None, overruns=0, skipped=0, last_error=None, running=False)

    # The link drops; three failed pings are decided "down" at the edge.
    up.down = True
    for i in range(3):
        at = NOW + timedelta(seconds=30 * i)
        run(sched.process_batch([(job(d1, AVAILABILITY), at, CollectResult(reachable=False))]))
    run(sched.process_batch([(job(d2, SYSTEM), NOW, CollectResult(
        snmp_ok=True, metrics=[_m(NOW, d2, "cpu_utilization", 42.0)]))]))
    assert node.flush() == 4
    assert run(node.send_once()) == 0 and node.upstream_ok is False
    assert node.buffer.stats()["buffered_items"] == 4

    # Back up: sent in order, gzip, deleted once stored.
    up.down = False
    assert run(node.send_once()) == 1 and node.buffer.stats()["buffered_batches"] == 0
    method, path, headers = up.sent[-1]
    assert path == "/api/collect/batch" and headers["Content-Encoding"] == "gzip"

    scheduler = Scheduler(None)
    assert run(ingest.drain(scheduler)) == 1

    async def check():
        async with AsyncSessionLocal() as db:
            dev = await db.get(Device, d1)
            changes = (await db.execute(select(DeviceStateChange).where(
                DeviceStateChange.device_id == d1))).scalars().all()
            cpu = (await db.execute(select(Metric.metric_value).where(
                Metric.device_id == d2, Metric.metric_name == "cpu_utilization"))).scalars().all()
            b = (await db.execute(select(CollectBatch))).scalar_one()
            dev2 = await db.get(Device, d2)
            return dev.status, [c.state for c in changes], cpu, b, dev2.snmp_status
    status, states, cpu, b, snmp = run(check())
    assert status == "down" and states[-1] == "down"          # the edge's decision applied
    assert cpu == [42.0] and snmp == "on"
    assert b.processed_at is not None and b.payload is None and b.rejected == 0


def test_items_outside_a_nodes_devices_are_rejected(run, people):
    regional, remote = make_nodes(run, people)
    item = ingest.encode_item(people.hq, SYSTEM, 60, NOW, CollectResult(
        snmp_ok=True, metrics=[_m(NOW, people.hq, "cpu_utilization", 99.0)]))
    ok = ingest.encode_item(people.site[0], SYSTEM, 60, NOW, CollectResult(
        snmp_ok=True, metrics=[_m(NOW, people.site[0], "cpu_utilization", 5.0)]))
    body = {"batch_id": "x-1", "items": [item, ok, {"device_id": 1, "component": "bogus"}]}
    assert node_call(run, "POST", "/collect/batch", remote["token"], body)[0] == 200
    run(ingest.drain(Scheduler(None)))

    async def check():
        async with AsyncSessionLocal() as db:
            n = (await db.execute(select(func.count()).select_from(Metric)
                                  .where(Metric.device_id == people.hq))).scalar()
            return n, (await db.execute(select(CollectBatch))).scalar_one().rejected
    assert run(check()) == (0, 2)


def test_lease_lost_pauses_polling_and_buffer_cap_counts_drops(run, people, tmp_path):
    regional, remote = make_nodes(run, people)
    s = settings_for("site-a", remote["token"], tmp_path)
    first = RemoteNode(s, upstream=AsgiUpstream(s, central_app()))
    run(first.heartbeat())
    run(first.fetch_config())
    s2 = settings_for("site-a", remote["token"], tmp_path / "clone")
    clone = RemoteNode(s2, upstream=AsgiUpstream(s2, central_app()))
    run(clone.heartbeat())
    assert clone.lease_ok is False and run(clone.snapshot()).devices == {}
    assert len(run(first.snapshot()).devices) == 2

    buf = Buffer(str(tmp_path / "cap.sqlite3"), max_bytes=3000)
    for i in range(10):
        buf.add(f"b{i}", "own", b"x" * 1000, {}, items=7, first_at=f"t{i}", last_at=f"t{i}")
    st = buf.stats()
    assert st["buffered_bytes"] <= 3000 and st["dropped_batches"] == 7 and st["dropped_items"] == 49
    assert buf.peek(1)[0]["batch_id"] == "b7"                 # the oldest went first


def test_regional_relay_store_and_forward(run, people, tmp_path):
    regional, remote = make_nodes(run, people)
    central = central_app()
    rs = settings_for("region-east", regional["token"], tmp_path, relay_port=1)
    reg = RemoteNode(rs, upstream=AsgiUpstream(rs, central))
    cs = settings_for("site-a", remote["token"], tmp_path)
    child = RemoteNode(cs, upstream=AsgiUpstream(cs, relay.build_app(reg)))

    # Control calls are forwarded live, with the relay hop added.
    body = run(child.heartbeat())
    assert body["lease"] == "ok"
    assert run(child.fetch_config()) is True and len(child.config["devices"]) == 2
    # Regional link down: the child's batch is still taken (stored at the regional).
    reg.upstream.down = True
    child.queue_items([ingest.encode_item(people.site[0], SYSTEM, 60, NOW, CollectResult(snmp_ok=True))])
    child.flush()
    assert run(child.send_once()) == 1 and child.buffer.stats()["buffered_batches"] == 0
    assert reg.buffer.stats()["relayed_batches"] == 1
    assert run(reg.send_once()) == 0
    reg.upstream.down = False
    assert run(reg.send_once()) == 1
    _, _, headers = reg.upstream.sent[-1]
    assert headers["X-Poller-Via"] == "region-east" and headers["Authorization"].endswith(remote["token"])

    async def via():
        async with AsyncSessionLocal() as db:
            b = (await db.execute(select(CollectBatch))).scalar_one()
            return b.via, b.node_id
    assert run(via()) == ("region-east", remote["node"]["id"])
    # Without a token the relay refuses outright.
    async def anon():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=relay.build_app(reg)),
                                     base_url="http://t") as c:
            return (await c.post("/api/collect/batch", json={"batch_id": "z"})).status_code
    assert run(anon()) == 401


def test_availability_unions_each_devices_poller_windows(run, people):
    from app.availability.service import device_availability
    regional, remote = make_nodes(run, people)
    rid = remote["node"]["id"]
    start, end = NOW - timedelta(hours=4), NOW

    async def setup(mode):
        async with AsyncSessionLocal() as db:
            await db.execute(PollerRun.__table__.delete())
            n = await db.get(PollerNode, rid)
            n.failover_mode = mode
            n.last_heartbeat_at = datetime.now(timezone.utc)
            db.add(PollerRun(started_at=start, last_seen_at=end, cycles=1))            # central, whole window
            db.add(PollerRun(node_id=rid, run_key="r", started_at=start,
                             last_seen_at=start + timedelta(hours=2), cycles=1))       # remote, first half
            for d in (*people.site, people.hq):
                db.add(DeviceStateChange(device_id=d, state="up", changed_at=start - timedelta(days=1)))
            await db.commit()

    async def measure():
        async with AsyncSessionLocal() as db:
            return await device_availability(db, start, end)

    run(setup("none"))
    out = run(measure())
    assert out[people.hq]["observed_seconds"] == pytest.approx(4 * 3600, abs=5)
    # Polled only by site-a with no failover: only its own windows count.
    assert out[people.site[0]]["observed_seconds"] == pytest.approx(2 * 3600, abs=5)

    run(setup("parent"))     # site-a -> region-east -> central: central's window counts too
    out = run(measure())
    assert out[people.site[0]]["observed_seconds"] == pytest.approx(4 * 3600, abs=5)


def test_watcher_replans_and_audits_failover(run, people):
    regional, remote = make_nodes(run, people)
    rid = remote["node"]["id"]
    replans = []
    w = Watcher(SimpleNamespace(request_replan=lambda: replans.append(1)))

    async def beat(when):
        async with AsyncSessionLocal() as db:
            for nid in (rid, regional["node"]["id"]):
                (await db.get(PollerNode, nid)).last_heartbeat_at = when
            await db.commit()

    # Never heard from: everything the site owns falls back to central.
    run(w.load_snapshot())
    assert w.central == {people.hq, *people.site}
    run(beat(datetime.now(timezone.utc)))
    assert run(w.check()) is True and replans == [1]       # site-a took its devices
    run(w.load_snapshot())
    assert w.central == {people.hq}
    assert run(w.check()) is False
    run(beat(datetime.now(timezone.utc) - timedelta(hours=1)))
    assert run(w.check()) is True and replans == [1, 1]

    async def events():
        async with AsyncSessionLocal() as db:
            return [(e.action, e.object_label, e.detail) for e in (await db.execute(
                select(AuditEvent).where(AuditEvent.action == "poller.failover"))).scalars()]
    evs = run(events())
    site = [e for e in evs if e[1] == "site-a"][0]
    assert site[2]["devices"] == 2 and site[2]["now_polled_by"] == {"central": 2}
