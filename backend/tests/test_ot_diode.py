"""Task 10.2: OT collection through a data diode.

The wire format (HMAC, sequence, parity) and the reassembler are pure and
exercised directly; the receiver runs against the test database fed with
frames in-process, and the bundle/zone API through a throwaway FastAPI app.
"""
import asyncio
import base64
import json
import os
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import ot_receiver
from app import audit
from app.api.deps import get_current_user
from app.api.routes import ot as ot_routes
from app.collection.contract import CollectResult
from app.core.database import AsyncSessionLocal
from app.core.security import encrypt_value, hash_password
from app.models.audit_event import AuditEvent
from app.models.availability import PollerRun
from app.models.device import Device
from app.models.poller_node import CollectBatch, OtStreamGap, PollerAssignment, PollerNode
from app.models.user import User
from app.pollers.ingest import encode_item
from ot_edge import bundle, frame
from ot_edge.sender import FileDropSender

KEY = b"k" * 32
NODE = "plant-a"


def frames_for(enc, msgs):
    return [enc.frames(m) for m in msgs]


def kinds(events, cls):
    return [e for e in events if isinstance(e, cls)]


def feed_all(re, raw, key=KEY, now=0.0):
    ev = []
    for d in raw:
        ev += re.feed(frame.decode(d, key), now)
    return ev


def big(n=20000):
    return {"t": "data", "pad": os.urandom(n).hex()}


# ── frames ──────────────────────────────────────────────────────────────────

def test_frame_round_trip_and_authentication():
    enc = frame.Encoder(NODE, KEY, k=4)
    out = enc.frames({"t": "data", "items": [1, 2, 3]})
    assert all(len(d) <= frame.MAX_DATAGRAM for d in out)
    f = frame.decode(out[0], KEY)
    assert (f.node, f.seq, f.kind, f.frag_count) == (NODE, 0, frame.KIND_DATA, 1)
    assert frame.decode(out[1], KEY).kind == frame.KIND_PARITY
    with pytest.raises(frame.AuthError):
        frame.decode(out[0], b"x" * 32)
    tampered = bytearray(out[0])
    tampered[-20] ^= 1
    with pytest.raises(frame.AuthError):
        frame.decode(bytes(tampered), KEY)
    with pytest.raises(frame.FrameError):
        frame.decode(b"junk", KEY)
    # Large messages are fragmented and every datagram still fits.
    many = enc.frames(big())
    assert len(many) > 10 and max(map(len, many)) <= frame.MAX_DATAGRAM
    assert frame.unpack_file(frame.pack_file(many)) == many


def test_reorder_duplicates_and_single_loss_per_group_are_repaired():
    enc = frame.Encoder(NODE, KEY, k=8)
    msgs = [{"t": "data", "n": 1}, big(), {"t": "data", "n": 3}]
    raw = [d for fr in frames_for(enc, msgs) for d in fr]
    # Reordered and duplicated: everything delivered once, nothing lost.
    shuffled = raw + raw[:5]
    random.Random(4).shuffle(shuffled)
    re = frame.Reassembler(reorder_seconds=5)
    ev = feed_all(re, shuffled) + re.flush(100)
    assert [d.message.get("n") for d in kinds(ev, frame.Delivered)] == [1, None, 3]
    assert not kinds(ev, frame.Gap)
    assert re.streams[NODE].duplicates >= 5

    # One data frame lost in every group: parity rebuilds each.
    enc = frame.Encoder(NODE, KEY, k=8)
    fr = enc.frames(big())
    data = [d for d in fr if frame.decode(d, KEY).kind == frame.KIND_DATA]
    lost = {frame.decode(d, KEY).seq for d in data if frame.decode(d, KEY).seq % 8 == 3}
    re = frame.Reassembler()
    ev = feed_all(re, [d for d in fr if frame.decode(d, KEY).seq not in lost
                       or frame.decode(d, KEY).kind == frame.KIND_PARITY])
    assert len(kinds(ev, frame.Delivered)) == 1
    assert {r.seq for r in kinds(ev, frame.Recovered)} == lost
    assert not kinds(ev, frame.Gap)


def test_two_losses_in_a_group_become_a_gap_after_the_reorder_window():
    enc = frame.Encoder(NODE, KEY, k=8)
    fr = frames_for(enc, [{"t": "data", "n": 1}, big(), {"t": "data", "n": 3}])
    first_of_big = frame.decode(fr[1][0], KEY).seq
    drop = {first_of_big + 2, first_of_big + 3}
    raw = [d for m in fr for d in m
           if not (frame.decode(d, KEY).kind == frame.KIND_DATA and frame.decode(d, KEY).seq in drop)]
    re = frame.Reassembler(reorder_seconds=2)
    ev = feed_all(re, raw, now=10.0)
    assert [d.message["n"] for d in kinds(ev, frame.Delivered)] == [1]   # blocked behind the hole
    assert not kinds(ev, frame.Gap)
    ev = re.flush(13.0)
    gaps = kinds(ev, frame.Gap)
    assert [(g.from_seq, g.to_seq) for g in gaps] == [(first_of_big + 2, first_of_big + 3)]
    # The message spanning the hole is lost; the next one still arrives.
    assert [d.message.get("n") for d in kinds(ev, frame.Delivered)] == [3]


# ── bundle ──────────────────────────────────────────────────────────────────

def test_bundle_signature_serial_and_expiry(tmp_path):
    key = bundle.load_or_create_signing_key(str(tmp_path / "k.pem"))
    assert oct(os.stat(tmp_path / "k.pem").st_mode & 0o777) == "0o600"
    assert bundle.public_pem(bundle.load_or_create_signing_key(str(tmp_path / "k.pem"))) == \
        bundle.public_pem(key)
    pub = bundle.load_public_key(bundle.public_pem(key))
    mk = lambda serial, **kw: bundle.make_bundle(  # noqa: E731
        key, node=NODE, serial=serial, hmac_key=KEY, transport={"mode": "udp", "host": "h", "port": 1},
        targets={"format": 1}, **kw)
    state = str(tmp_path / "state")
    b2 = mk(2)
    assert bundle.accept(b2, pub, state)["serial"] == 2
    assert bundle.accept(b2, pub, state)["serial"] == 2           # restart with the same bundle
    with pytest.raises(bundle.BundleError, match="older"):
        bundle.accept(mk(1), pub, state)
    with pytest.raises(bundle.BundleError, match="different bundle"):
        bundle.accept(mk(2, syslog_port=514), pub, state)
    tampered = json.loads(json.dumps(mk(3)))
    tampered["bundle"]["transport"]["host"] = "attacker"
    with pytest.raises(bundle.BundleError, match="signature"):
        bundle.accept(tampered, pub, state)
    other = bundle.load_public_key(bundle.public_pem(bundle.load_or_create_signing_key(str(tmp_path / "o.pem"))))
    with pytest.raises(bundle.BundleError, match="signature"):
        bundle.verify(mk(3), other)
    past = datetime.now(timezone.utc) - timedelta(days=1)
    with pytest.raises(bundle.BundleError, match="expired"):
        bundle.accept(mk(4, expires_at=past), pub, state)
    assert bundle.accept(mk(5), pub, state)["serial"] == 5


# ── edge scheduler ──────────────────────────────────────────────────────────

class Capture:
    def __init__(self):
        self.frames, self.sent, self.errors = [], 0, 0

    async def send(self, frames):
        self.frames += frames
        self.sent += len(frames)


def test_edge_decides_status_and_sends_one_way(run):
    from ot_edge.collector import OtEdge
    payload = {"node": NODE, "serial": 1, "key": base64.b64encode(KEY).decode(), "fec_k": 4,
               "transport": {"mode": "udp", "host": "127.0.0.1", "port": 9},
               "targets": {"format": 1, "devices": [
                   {"id": 5, "ip": "10.9.0.5", "snmp_community": "public", "status": "unknown",
                    "snmp_status": "unknown", "device_type": None}],
                   "scopes": [{"device_id": 5, "group_id": None, "branch_chain": [],
                               "is_critical": False}],
                   "policies": [], "profiles": []}}
    cap = Capture()
    edge = OtEdge(payload, sender=cap)
    sched = edge.build_scheduler()
    run(sched.replan())
    job = next(j for j in sched.jobs.values() if j.spec.component == "availability")
    at = datetime.now(timezone.utc)
    for _ in range(3):
        run(sched.process_batch([(job, at, CollectResult(reachable=False))]))
    run(edge.hello())
    edge.syslog_received(b"<11>Jan  1 00:00:00 plc1 boom", "10.9.0.5")
    edge.syslog_received(b"<11>stranger", "10.9.9.9")
    run(edge.flush_syslog())
    re = frame.Reassembler()
    msgs = [d.message for d in kinds(feed_all(re, cap.frames), frame.Delivered)]
    statuses = [m["items"][0]["status"] for m in msgs if m["t"] == "data" and m["items"]]
    assert statuses == [None, None, "down"]
    hello = next(m for m in msgs if m["t"] == "hello")
    assert hello["stats"]["devices"] == 1 and hello["run"]["run_key"].startswith("edge:")
    logs = next(m for m in msgs if m["t"] == "data" and m["syslog"])["syslog"]
    assert [s["device_id"] for s in logs] == [5] and edge.syslog_unknown == 1


# ── receiver ────────────────────────────────────────────────────────────────

@pytest.fixture
def plant(run):
    async def go():
        async with AsyncSessionLocal() as db:
            dev = Device(ip_address="10.9.0.5", hostname="plc1", status="up", zone="ot")
            node = PollerNode(name=NODE, role="ot_edge", ot_transport="udp",
                              ot_key_enc=encrypt_value(base64.b64encode(KEY).decode()))
            admin = User(username="ot-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="ot-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            db.add_all([dev, node, admin, op])
            await db.flush()
            db.add(PollerAssignment(node_id=node.id, scope_type="device", scope_value=str(dev.id)))
            await db.commit()
            return SimpleNamespace(dev=dev.id, node=node.id, admin=admin, op=op)
    return run(go())


def rows(run, model, **where):
    async def go():
        async with AsyncSessionLocal() as db:
            q = select(model)
            for k, v in where.items():
                q = q.where(getattr(model, k) == v)
            return (await db.execute(q.order_by(model.id))).scalars().all()
    return run(go())


def test_receiver_ingests_detects_gaps_and_splits_observation(run, plant):
    clock = [100.0]
    rx = ot_receiver.OtReceiver(reorder_seconds=2, mono=lambda: clock[0])
    run(rx.load_nodes())
    t0 = datetime.now(timezone.utc) - timedelta(hours=1)
    item = encode_item(plant.dev, "availability", 60, t0, CollectResult(reachable=True), "up")
    enc = frame.Encoder(NODE, KEY, k=8)
    m1 = {"t": "data", "at": t0.isoformat(), "items": [item], "syslog": [
        {"device_id": plant.dev, "at": t0.isoformat(), "severity": "err", "severity_num": 3,
         "message": "x"}]}
    m2 = {**big(), "at": (t0 + timedelta(minutes=1)).isoformat(), "items": []}
    m3 = {"t": "data", "at": (t0 + timedelta(minutes=10)).isoformat(), "items": [item]}
    hello = {"t": "hello", "at": (t0 + timedelta(minutes=11)).isoformat(), "stats": {"seq": 9},
             "run": {"run_key": "edge:x", "started_at": "2000-01-01T00:00:00+00:00",
                     "last_seen_at": t0.isoformat()}}
    fr = frames_for(enc, [m1, m2, m3, hello])
    s2 = frame.decode(fr[1][0], KEY).seq
    drop = {s2 + 1, s2 + 2}
    for d in [d for m in fr for d in m]:
        f = frame.decode(d, KEY)
        if not (f.kind == frame.KIND_DATA and f.seq in drop):
            assert run(rx.datagram(d))
    run(rx.datagram(fr[0][0]))                 # a duplicate datagram changes nothing
    assert not run(rx.datagram(frame.encode(frame.decode(fr[0][0], KEY), b"z" * 32)))  # wrong key
    assert not run(rx.datagram(frame.Encoder("nobody", KEY).frames({"t": "data"})[0]))
    clock[0] += 3
    run(rx.tick())

    batches = rows(run, CollectBatch, node_id=plant.node)
    assert [b.batch_id.split(":")[-1] for b in batches] == ["1", "3"]
    assert {b.source for b in batches} == {"diode"} and batches[0].item_count == 2
    gaps = rows(run, OtStreamGap, node_id=plant.node, recovered=False)
    assert [(g.from_seq, g.to_seq, g.packets) for g in gaps] == [(s2 + 1, s2 + 2, 2)]
    assert gaps[0].from_at == t0 and gaps[0].to_at == t0 + timedelta(minutes=10)
    runs = rows(run, PollerRun, node_id=plant.node)
    assert [r.run_key.split(":")[-1] for r in runs] == ["0", "1"]
    assert runs[0].last_seen_at == t0                        # closed at the last message before
    assert runs[1].started_at == t0 + timedelta(minutes=10)  # reopened at the first after
    assert runs[1].last_seen_at == t0 + timedelta(minutes=11)
    node = rows(run, PollerNode, id=plant.node)[0]
    st = node.ot_state
    assert st["acknowledged"] is False and st["transport"] == "one-way"
    assert st["bad_hmac"] == 1 and st["gaps"] == 1 and st["edge"] == {"seq": 9}
    assert node.last_heartbeat_at is not None and rx.unknown_node == 1

    # Restarted receiver resumes from the stored position: frames sent while
    # it was down show up as a gap, not silently.
    lost = enc.frames({"t": "data", "at": t0.isoformat(), "items": []})
    later = enc.frames({"t": "data", "at": (t0 + timedelta(minutes=20)).isoformat(), "items": []})
    rx2 = ot_receiver.OtReceiver(reorder_seconds=0, mono=lambda: clock[0])
    run(rx2.load_nodes())
    for d in later:
        run(rx2.datagram(d))
    run(rx2.tick())
    gaps = rows(run, OtStreamGap, node_id=plant.node, recovered=False)
    first_lost = frame.decode(lost[0], KEY).seq
    assert (gaps[-1].from_seq, gaps[-1].to_seq) == (first_lost, first_lost + len(lost) - 2)
    assert len(rows(run, PollerRun, node_id=plant.node)) == 3


def test_file_drop_path_and_quarantine(run, plant, tmp_path):
    out = tmp_path / "out"
    sender = FileDropSender(str(out))
    enc = frame.Encoder(NODE, KEY)
    run(sender.send(enc.frames({"t": "data", "at": datetime.now(timezone.utc).isoformat(),
                                "items": []})))
    (out / "ot-bad.otd").write_bytes(frame.pack_file([b"NOT1garbage"]))
    files = sorted(p.name for p in out.iterdir())
    assert len(files) == 2 and not any(n.endswith(".part") for n in files)
    rx = ot_receiver.OtReceiver(mono=lambda: 0.0)
    run(rx.load_nodes())
    results = {n: run(rx.file(str(out / n), str(out / "quarantine"))) for n in files}
    assert sorted(results.values()) == [False, True]
    assert [p.name for p in (out / "quarantine").iterdir()] == ["ot-bad.otd"]
    assert len(rows(run, CollectBatch, node_id=plant.node)) == 1


def test_receiver_never_sends():
    class Transport:
        calls = []

        def sendto(self, *a):
            self.calls.append(a)

        def write(self, *a):
            self.calls.append(a)

    q = asyncio.Queue()
    p = ot_receiver._Udp(q)
    t = Transport()
    p.connection_made(t)
    p.datagram_received(b"x", ("10.0.0.1", 9))
    assert q.qsize() == 1 and t.calls == []
    src = open(ot_receiver.__file__).read()
    assert "sendto(" not in src and ".write(" not in src.replace("fh.write", "")


# ── API ─────────────────────────────────────────────────────────────────────

def call(run, user, method, path, body=None):
    app = FastAPI()
    app.include_router(ot_routes.router)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.request(method, path, json=body)
            return r.status_code, r.content, r.headers
    return run(go())


def test_bundle_export_permissions_audit_and_zone(run, plant, tmp_path, monkeypatch):
    monkeypatch.setenv("OT_SIGNING_KEY_PATH", str(tmp_path / "sign.pem"))
    req = {"transport": {"mode": "udp", "host": "192.0.2.10", "port": 5515}, "expires_days": 30}
    st, _, _ = call(run, plant.op, "POST", f"/pollers/nodes/{plant.node}/ot-bundle", req)
    assert st == 403
    st, _, _ = call(run, plant.admin, "POST", f"/pollers/nodes/{plant.node}/ot-bundle",
                    {"transport": {"mode": "udp"}})
    assert st == 422
    st, raw, headers = call(run, plant.admin, "POST", f"/pollers/nodes/{plant.node}/ot-bundle", req)
    assert st == 200 and "attachment" in headers["content-disposition"]
    doc = json.loads(raw)
    st, pem, _ = call(run, plant.admin, "GET", "/pollers/ot/public-key")
    payload = bundle.verify(doc, bundle.load_public_key(pem))
    assert payload["serial"] == 1 and base64.b64decode(payload["key"]) == KEY
    assert [d["id"] for d in payload["targets"]["devices"]] == [plant.dev]
    st, raw, _ = call(run, plant.admin, "POST", f"/pollers/nodes/{plant.node}/ot-bundle",
                      {**req, "rotate_key": True})
    p2 = json.loads(raw)["bundle"]
    assert p2["serial"] == 2 and base64.b64decode(p2["key"]) != KEY

    async def events():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent).where(
                AuditEvent.action == "ot.bundle.export").order_by(AuditEvent.seq))).scalars().all()
    ev = run(events())
    assert len(ev) == 2 and ev[1].detail["key_rotated"] is True
    assert "key" not in ev[0].detail and "public" not in json.dumps(ev[0].detail)

    st, raw, _ = call(run, plant.op, "GET", f"/pollers/nodes/{plant.node}/ot-status")
    status = json.loads(raw)
    assert st == 200 and status["direction"] == "one-way" and status["acknowledged"] is False
    assert call(run, plant.op, "PUT", "/pollers/ot/zone", {"device_ids": [plant.dev]})[0] == 403
    st, raw, _ = call(run, plant.admin, "PUT", "/pollers/ot/zone",
                      {"device_ids": [plant.dev], "zone": None})
    assert st == 200 and json.loads(raw)["changed"] == 1

    async def dev_events():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent).where(
                AuditEvent.action == "device.update"))).scalars().all()
    assert run(dev_events())
