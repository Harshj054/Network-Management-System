"""Phase 8: WAN QoS probes (Task 8.1), CBQoS (Task 8.2) and hardware
inventory with EoL/EoS lifecycle (Task 8.4)."""
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app import audit
from app.api.deps import get_current_user
from app.api.routes import lifecycle as lifecycle_routes
from app.api.routes import telemetry as telemetry_routes
from app.collection import cbqos as cbqos_col
from app.collection import hardware as hw_col
from app.collection import wan_qos
from app.collection.contract import CollectContext, DeviceRef
from app.collection.scheduler import Scheduler
from app.core.database import AsyncSessionLocal
from app.core.device_query import query_devices
from app.core.security import encrypt_value, hash_password
from app.lifecycle import eox, service as life
from app.models.audit_event import AuditEvent
from app.models.credential import Credential
from app.models.device import Device
from app.models.metric import Metric
from app.models.telemetry import CbqosObject, HardwareComponent, LifecycleRecord, QosProbe
from app.models.user import User
from app.snmp import cbqos, ipsla, nqa, rpm
from app.snmp.tables import encode_strings, split_strings

NOW = datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)


# ── fake SNMP agent ─────────────────────────────────────────────────────────

class Row(SimpleNamespace):
    pass


class FakeSnmp:
    """Serves {oid: value}; bulk_walk/walk return rows under a prefix."""

    def __init__(self, table: dict):
        self.table = {k.strip("."): v for k, v in table.items()}

    def _key(self, oid):
        return [int(x) for x in oid.split(".")]

    async def bulk_walk(self, prefix):
        p = prefix.strip(".")
        return [Row(oid=k, value=v) for k, v in sorted(self.table.items(), key=lambda kv: self._key(kv[0]))
                if k.startswith(p + ".")]

    walk = bulk_walk

    async def get(self, oid):
        v = self.table.get(oid.strip("."))
        return [Row(oid=oid, value=v)]

    async def get_next(self, oid):
        rows = await self.bulk_walk(oid)
        return rows[:1] or [Row(oid=oid, value=None)]


def fake_session(table):
    @asynccontextmanager
    async def session(ip, community, timeout=4):
        yield FakeSnmp(table)
    return session


def put(table, entry, col, idx, value):
    table[f"{entry}.{col}.{idx}"] = value


def ipsla_agent() -> dict:
    t = {"1.3.6.1.2.1.1.2.0": "1.3.6.1.4.1.9.1.1208", "1.3.6.1.2.1.1.3.0": 100}
    for idx, (tag, typ, ip) in {"10": (b"to-dc", 1, bytes([10, 0, 0, 1])),
                                "20": (b"voice", 9, bytes([10, 0, 0, 2])),
                                "30": (b"portal", 7, bytes([10, 0, 0, 3]))}.items():
        put(t, ipsla.CTRL_ADMIN, 2, idx, b"admin")
        put(t, ipsla.CTRL_ADMIN, 3, idx, tag)
        put(t, ipsla.CTRL_ADMIN, 4, idx, typ)
        put(t, ipsla.ECHO_ADMIN, 2, idx, ip)
    put(t, ipsla.LATEST_RTT, 1, "10", 12)
    put(t, ipsla.LATEST_RTT, 2, "10", 1)
    put(t, ipsla.LATEST_RTT, 1, "30", 240)
    put(t, ipsla.LATEST_RTT, 2, "30", 1)
    J = ipsla.JITTER_COLS
    for name, v in {"num_rtt": 95, "rtt_sum": 1900, "loss_sd": 3, "loss_ds": 2, "mia": 0,
                    "sense": 1, "avg_jitter": 4, "avg_sd_jitter": 3, "avg_ds_jitter": 5,
                    "ow_avg_sd": 9, "ow_avg_ds": 11, "rtt_min": 15, "rtt_max": 40}.items():
        put(t, ipsla.LATEST_JITTER, J[name], "20", v)
    return t


# ── 8.1 parsers ─────────────────────────────────────────────────────────────

def test_ipsla_rpm_and_nqa_parsers(run):
    t = ipsla_agent()
    probes = {p.key: p for p in run(ipsla.poll(FakeSnmp(t)))}
    icmp, jit, http = probes["10"], probes["20"], probes["30"]
    assert (icmp.op_type, icmp.name, icmp.target, icmp.rtt_ms, icmp.loss_pct, icmp.ok) == \
        ("icmp", "to-dc", "10.0.0.1", 12, 0.0, True)
    assert jit.op_type == "udp-jitter" and jit.rtt_ms == 20 and jit.jitter_ms == 4
    assert jit.loss_pct == 5.0 and jit.latency_ms == 10
    assert http.op_type == "http" and http.response_ms == 240
    names = {m[0] for m in jit.metrics()}
    assert names == {"qos_rtt_ms", "qos_jitter_ms", "qos_loss_pct", "qos_latency_ms"}
    assert jit.metrics()[0][2] == {"probe": "20", "source": "ipsla", "type": "udp-jitter",
                                   "target": "10.0.0.2", "name": "voice"}

    idx = encode_strings("juniper", "wan-a")
    assert split_strings(idx, 2) == (["juniper", "wan-a"], [])
    r = {}
    put(r, rpm.PING_CTL, 4, idx, bytes([192, 0, 2, 1]))
    put(r, rpm.PING_CTL, 16, idx, "1.3.6.1.4.1.2636.3.7.2.1")
    for col, v in {6: 20, 7: 9, 8: 10, 9: 9 * 20 * 20 + 9 * 16}.items():   # variance 16 -> sd 4
        put(r, rpm.PING_RESULTS, col, idx, v)
    p, = run(rpm.poll(FakeSnmp(r)))
    assert (p.key, p.op_type, p.target, p.rtt_ms, p.loss_pct, p.jitter_ms) == \
        ("juniper/wan-a", "icmp", "192.0.2.1", 20, 10.0, 4.0)

    n = dict(r)
    nidx = encode_strings("juniper", "wan-a")
    put(n, nqa.ADMIN_CTRL, 3, nidx, b"branch-jitter")
    put(n, nqa.ADMIN_CTRL, 4, nidx, 3)
    for name, v in {"num_rtt": 100, "rtt_sum": 3000, "loss_sd": 0, "loss_ds": 0,
                    "avg_jitter": 2, "ow_avg_sd": 14, "ow_avg_ds": 16}.items():
        put(n, nqa.JITTER_STATS, nqa.JITTER_COLS[name], nidx + ".1", 999)
        put(n, nqa.JITTER_STATS, nqa.JITTER_COLS[name], nidx + ".2", v)
    q, = run(nqa.poll(FakeSnmp(n)))
    assert (q.source, q.name, q.op_type, q.rtt_ms, q.jitter_ms, q.latency_ms, q.loss_pct) == \
        ("nqa", "branch-jitter", "udp-jitter", 30, 2, 15, 0.0)


def test_nms_icmp_probe_computes_jitter_from_consecutive_replies():
    out = "\n".join([f"64 bytes from 10.0.0.1: icmp_seq={i} ttl=64 time={t} ms"
                     for i, t in enumerate([10.0, 12.0, 11.0, 15.0], 1)]
                    + ["--- 10.0.0.1 ping statistics ---",
                       "5 packets transmitted, 4 received, 20% packet loss, time 800ms"])
    r = wan_qos.icmp_stats(out)
    assert (r.rtt_ms, r.loss_pct, r.jitter_ms, r.ok) == (12.0, 20.0, round((2 + 1 + 4) / 3, 3), True)
    dead = wan_qos.icmp_stats("3 packets transmitted, 0 received, 100% packet loss")
    assert dead.ok is False and dead.loss_pct == 100.0 and dead.rtt_ms is None


# ── 8.2 CBQoS ───────────────────────────────────────────────────────────────

def cbqos_agent(drops=100, pre=10_000) -> dict:
    t = {"1.3.6.1.2.1.1.2.0": "1.3.6.1.4.1.9.1.1208", "1.3.6.1.2.1.1.3.0": 5000}
    put(t, cbqos.SERVICE_POLICY, 3, "1", 2)           # output
    put(t, cbqos.SERVICE_POLICY, 4, "1", 7)           # ifIndex 7
    t["1.3.6.1.2.1.31.1.1.1.1.7"] = b"Gi0/1"
    t["1.3.6.1.2.1.31.1.1.1.15.7"] = 100              # Mbps
    # Parent policy SHAPE-ALL > class class-default > child policy QOS-CHILD
    # > classes VOICE (priority, 2000 kbps) and BULK (police).
    objs = {1: (1001, 1, 0), 2: (2001, 2, 1), 3: (1002, 1, 2), 4: (2002, 2, 3),
            5: (2003, 2, 3), 6: (3001, 4, 4), 7: (4001, 7, 5), 8: (5001, 6, 2)}
    for obj, (cfg, typ, parent) in objs.items():
        put(t, cbqos.OBJECTS, 2, f"1.{obj}", cfg)
        put(t, cbqos.OBJECTS, 3, f"1.{obj}", typ)
        put(t, cbqos.OBJECTS, 4, f"1.{obj}", parent)
    put(t, cbqos.POLICYMAP_CFG, 1, "1001", b"SHAPE-ALL")
    put(t, cbqos.POLICYMAP_CFG, 1, "1002", b"QOS-CHILD")
    for cfg, name in {2001: b"class-default", 2002: b"VOICE", 2003: b"BULK"}.items():
        put(t, cbqos.CLASSMAP_CFG, 1, str(cfg), name)
        put(t, cbqos.CLASSMAP_CFG, 3, str(cfg), 3)
    put(t, cbqos.QUEUEING_CFG, 1, "3001", 2000)
    put(t, cbqos.QUEUEING_CFG, 2, "3001", 1)
    C = cbqos.CM_COLS
    for obj, post in ((4, 1_000_000), (5, 30_000_000), (2, 31_000_000)):
        put(t, cbqos.CM_STATS, C["pre_bps"], f"1.{obj}", post + 500)
        put(t, cbqos.CM_STATS, C["post_bps"], f"1.{obj}", post)
        put(t, cbqos.CM_STATS, C["drop_bps"], f"1.{obj}", 500)
        put(t, cbqos.CM_STATS, C["pre_bytes"], f"1.{obj}", pre)
        put(t, cbqos.CM_STATS, C["drop_bytes"], f"1.{obj}", drops * 10)
        put(t, cbqos.CM_STATS, C["drop_pkts"], f"1.{obj}", drops)
    put(t, cbqos.QUEUE_STATS, cbqos.QUEUE_COLS["depth"], "1.6", 12)
    put(t, cbqos.QUEUE_STATS, cbqos.QUEUE_COLS["discard_pkts"], "1.6", drops)
    put(t, cbqos.POLICE_STATS, cbqos.POLICE_COLS["exceed_bps"], "1.7", 2_000_000)
    return t


def test_cbqos_tree_is_nested_and_stats_become_class_rows(run):
    tree = run(cbqos.read_structure(FakeSnmp(cbqos_agent())))
    by = {n["object_index"]: n for n in tree}
    assert by[4]["detail"]["path"] == "SHAPE-ALL / class-default / QOS-CHILD / VOICE"
    assert by[4]["detail"]["policy"] == "QOS-CHILD" and by[2]["detail"]["policy"] == "SHAPE-ALL"
    assert by[4]["interface"] == "Gi0/1" and by[4]["direction"] == "output"
    assert by[6]["detail"]["bandwidth"] == 2000 and by[7]["object_type"] == "police"
    assert by[8]["object_type"] == "shaping"
    cm, q, p = run(cbqos.read_stats(FakeSnmp(cbqos_agent())))
    rows, counters = cbqos.class_metrics(tree, cm, q, p, {}, 0)
    names = {(n, lb["class"]) for n, _, lb in rows}
    assert ("cbqos_util_pct", "VOICE") in names and ("cbqos_drop_pkts", "VOICE") not in names
    util = next(v for n, v, lb in rows if n == "cbqos_util_pct")
    assert util == 50.0                                    # 1 Mb/s of 2000 kbps
    assert ("cbqos_police_exceed_bps", "BULK") in names
    cm2, q2, p2 = run(cbqos.read_stats(FakeSnmp(cbqos_agent(drops=160, pre=20_000))))
    rows2, _ = cbqos.class_metrics(tree, cm2, q2, p2, counters, 300)
    d = {(n, lb["class"]): v for n, v, lb in rows2}
    assert d[("cbqos_drop_pkts", "VOICE")] == 60 and d[("cbqos_queue_drops", "VOICE")] == 60
    assert d[("cbqos_drop_pct", "VOICE")] == 6.0             # 600 dropped of 10 000 bytes


# ── 8.4 hardware ────────────────────────────────────────────────────────────

def hw_agent() -> dict:
    t = {}
    E = hw_col.ENT_PHYSICAL
    rows = {1: (3, 0, b"WS-C2960X-48FPD-L", b"FOC1234X0AB", b"V05", b"", b"15.2(7)E"),
            2: (5, 1, b"", b"", b"", b"", b""),
            3: (9, 2, b"C2960X-STACK", b"FOC99", b"V01", b"", b""),
            4: (6, 1, b"PWR-C2-640WAC", b"LIT111", b"", b"", b""),
            5: (10, 1, b"", b"", b"", b"", b"")}
    for i, (cls, parent, model, serial, hw, fw, sw) in rows.items():
        for col, v in ((5, cls), (4, parent), (13, model), (11, serial), (8, hw), (9, fw),
                       (10, sw), (7, f"ent{i}".encode()), (16, 1)):
            put(t, E, col, str(i), v)
    return t


async def _device(**kw) -> int:
    async with AsyncSessionLocal() as db:
        d = Device(ip_address=kw.pop("ip", "10.80.0.1"), status="up", **kw)
        db.add(d)
        await db.commit()
        return d.id


async def _batch(device_id, component, result):
    s = Scheduler(None)
    job = SimpleNamespace(spec=SimpleNamespace(device_id=device_id, component=component, interval=300))
    await s.process_batch([(job, NOW, result)])


def _ctx(dev_id, state=None, community="public"):
    return CollectContext(device=DeviceRef(id=dev_id, ip="10.80.0.1", snmp_community=community),
                          now=NOW, state=state if state is not None else {})


def test_collectors_store_probes_trees_and_hardware_through_the_scheduler(run, monkeypatch):
    dev = run(_device(vendor="Cisco", model="WS-C2960X-48FPD-L"))

    monkeypatch.setattr(wan_qos, "snmp_session", fake_session(ipsla_agent()))

    async def fake_probe(ip):
        r = wan_qos.icmp_stats("64 bytes time=5.0 ms\n64 bytes time=7.0 ms\n"
                               "2 packets transmitted, 2 received")
        r.target = ip
        return r
    monkeypatch.setattr(wan_qos, "nms_probe", fake_probe)
    col = wan_qos.WanQosCollector()
    state: dict = {}
    res = run(col.collect(_ctx(dev, state)))
    assert res.error is None and sorted(res.extras["polled"]) == ["ipsla", "nms"]
    assert {m["labels"]["source"] for m in res.metrics} == {"ipsla", "nms"}
    run(_batch(dev, "wan_qos", res))

    async def probes():
        async with AsyncSessionLocal() as db:
            return {(p.source, p.probe_key): p for p in (await db.execute(select(QosProbe))).scalars()}
    got = run(probes())
    assert set(got) == {("ipsla", "10"), ("ipsla", "20"), ("ipsla", "30"), ("nms", "nms-icmp")}
    assert got[("nms", "nms-icmp")].last_values["jitter_ms"] == 2.0

    # Probe 30 is removed on the device: it goes away on the next good read.
    t = ipsla_agent()
    for k in [k for k in t if k.endswith(".30")]:
        del t[k]
    monkeypatch.setattr(wan_qos, "snmp_session", fake_session(t))
    run(_batch(dev, "wan_qos", run(col.collect(_ctx(dev, state)))))
    assert ("ipsla", "30") not in run(probes())
    # An SNMP failure keeps what is known.

    @asynccontextmanager
    async def broken(ip, community, timeout=4):
        raise OSError("timeout")
        yield
    monkeypatch.setattr(wan_qos, "snmp_session", broken)
    res = run(col.collect(_ctx(dev, state)))
    assert res.extras["polled"] == ["nms"]
    run(_batch(dev, "wan_qos", res))
    assert ("ipsla", "10") in run(probes())

    monkeypatch.setattr(cbqos_col, "snmp_session", fake_session(cbqos_agent()))
    cstate: dict = {}
    c = cbqos_col.CbqosCollector()
    first = run(c.collect(_ctx(dev, cstate)))
    assert len(first.extras["tree"]) == 8
    run(_batch(dev, "cbqos", first))
    monkeypatch.setattr(cbqos_col, "snmp_session", fake_session(cbqos_agent(drops=150)))
    second = run(c.collect(_ctx(dev, cstate)))
    assert "tree" not in second.extras                          # cached
    assert any(m["metric_name"] == "cbqos_drop_pkts" and m["metric_value"] == 50 for m in second.metrics)

    monkeypatch.setattr(hw_col, "snmp_session", fake_session(hw_agent()))
    h = run(hw_col.HardwareCollector().collect(_ctx(dev)))
    assert [c["ent_class"] for c in h.extras["components"]] == ["chassis", "module", "powerSupply"]
    run(_batch(dev, "hardware", h))

    async def check():
        async with AsyncSessionLocal() as db:
            d = await db.get(Device, dev)
            n = (await db.execute(select(CbqosObject).where(CbqosObject.device_id == dev))).scalars().all()
            hw = (await db.execute(select(HardwareComponent))).scalars().all()
            return d.serial_number, len(n), sorted(x.model for x in hw)
    assert run(check()) == ("FOC1234X0AB", 8, ["C2960X-STACK", "PWR-C2-640WAC", "WS-C2960X-48FPD-L"])
    # A non-Cisco agent is left alone by the CBQoS collector.
    monkeypatch.setattr(cbqos_col, "snmp_session", fake_session({"1.3.6.1.2.1.1.2.0": "1.3.6.1.4.1.8072.3"}))
    assert run(cbqos_col.CbqosCollector().collect(_ctx(dev, {}))).metrics == []


# ── API ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="p8-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="p8-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            limited = User(username="p8-lim", role="operator", is_active=True, device_scope="groups",
                           hashed_password=hash_password("Lim-pass-12"))
            a = Device(ip_address="10.81.0.1", hostname="core", status="up", vendor="Cisco",
                       model="WS-C2960X-48FPD-L", serial_number="FOC1")
            b = Device(ip_address="10.81.0.2", hostname="edge", status="up", vendor="Cisco",
                       model="WS-C3750X-48P-S")
            c = Device(ip_address="10.81.0.3", hostname="fw", status="up", vendor="Fortinet",
                       model="FGT60F")
            db.add_all([admin, op, limited, a, b, c])
            await db.commit()
            return SimpleNamespace(admin=admin, op=op, limited=limited, a=a.id, b=b.id, c=c.id)
    return run(go())


def call(run, user, method, path, body=None, params=None, files=None):
    app = FastAPI()
    app.include_router(telemetry_routes.router)
    app.include_router(lifecycle_routes.router)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.request(method, path, json=body, params=params, files=files)
            return r.status_code, (r.json() if "json" in r.headers.get("content-type", "") else r.text)
    return run(go())


def test_wan_qos_qos_policy_and_hardware_endpoints(run, people):
    async def seed():
        async with AsyncSessionLocal() as db:
            now = datetime.now(timezone.utc)
            await wan_qos.save_probes(db, people.a, [
                {"source": "ipsla", "key": "20", "op_type": "udp-jitter", "name": "voice",
                 "target": "10.0.0.2", "ok": False, "loss_pct": 5.0, "jitter_ms": 4},
                {"source": "nms", "key": "nms-icmp", "op_type": "icmp", "ok": True, "rtt_ms": 3}],
                ["ipsla", "nms"], now)
            lb = {"probe": "20", "source": "ipsla", "type": "udp-jitter", "target": "10.0.0.2"}
            for i in range(3):
                db.add(Metric(timestamp=now - timedelta(minutes=10 * i), device_id=people.a,
                              metric_name="qos_jitter_ms", metric_value=4 + i, labels=lb,
                              label_hash="j"))
            tree = await cbqos.read_structure(FakeSnmp(cbqos_agent()))
            await cbqos_col.save_tree(db, people.a, tree, now)
            voice = {"policy": "QOS-CHILD", "class": "VOICE",
                     "path": "SHAPE-ALL / class-default / QOS-CHILD / VOICE",
                     "interface": "Gi0/1", "direction": "output"}
            db.add(Metric(timestamp=now, device_id=people.a, metric_name="cbqos_post_bps",
                          metric_value=1e6, labels=voice, label_hash="v"))
            dev = await db.get(Device, people.a)
            await hw_col.save_components(db, dev, hw_col.parse(
                {k: {c: v for c, v in r.items()} for k, r in _hw_rows().items()}), now)
            db.add(LifecycleRecord(product_id="WS-C2960X-48FPD-L", match_type="exact",
                                   end_of_sale=date(2022, 10, 31), last_day_of_support=date(2099, 1, 1)))
            db.add(LifecycleRecord(product_id="PWR-C2", match_type="prefix",
                                   last_day_of_support=date(2020, 1, 1)))
            await db.commit()
    run(seed())
    st, w = call(run, people.op, "GET", f"/devices/{people.a}/wan-qos", params={"hours": 2})
    assert st == 200 and [p["key"] for p in w["probes"]] == ["20", "nms-icmp"]
    assert len(w["probes"][0]["series"]["qos_jitter_ms"]) == 3
    st, s = call(run, people.op, "GET", "/wan-qos/summary")
    assert s["by_source"]["ipsla"] == {"probes": 1, "failing": 1}
    assert s["worst"]["loss_pct"][0]["device"] == "core" and len(s["failing"]) == 1
    st, s = call(run, people.limited, "GET", "/wan-qos/summary")
    assert st == 200 and s["probes"] == []
    assert call(run, people.limited, "GET", f"/devices/{people.a}/wan-qos")[0] in (403, 404)

    st, q = call(run, people.op, "GET", f"/devices/{people.a}/qos-policies")
    root, = q["policies"]
    assert root["name"] == "SHAPE-ALL" and root["interface"] == "Gi0/1" and q["nested"]
    default = root["children"][0]
    child_policy = next(c for c in default["children"] if c["type"] == "policymap")
    voice = next(c for c in child_policy["children"] if c["name"] == "VOICE")
    assert voice["stats"] == {"cbqos_post_bps": 1e6}
    assert [c["type"] for c in voice["children"]] == ["queueing"]
    st, ser = call(run, people.op, "GET", f"/devices/{people.a}/qos-policies/series",
                   params={"path": voice["detail"]["path"], "interface": "Gi0/1", "direction": "output"})
    assert st == 200 and len(ser["series"]["cbqos_post_bps"]) == 1

    st, h = call(run, people.op, "GET", f"/devices/{people.a}/hardware")
    assert h["serial_number"] == "FOC1234X0AB"
    assert h["lifecycle"]["status"] == "end_of_sale"
    psu = next(c for c in h["components"] if c["class"] == "powerSupply")
    assert psu["lifecycle"]["status"] == "end_of_support" and psu["lifecycle"]["match_type"] == "prefix"
    assert h["modules_worst_status"] == "end_of_support"


def _hw_rows():
    t = hw_agent()
    out: dict = {}
    pre = hw_col.ENT_PHYSICAL + "."
    for k, v in t.items():
        col, idx = k[len(pre):].split(".", 1)
        out.setdefault(idx, {})[int(col)] = v
    return out


CSV = b"""PID,Description,End of Sale,LDoS,Migration PID,URL,Vendor
WS-C2960X-48FPD-L,Catalyst 2960-X,2022-10-31,2027-10-31,C9200-48P-E,https://example.com/b,Cisco
WS-C3750X*,3750-X family,31/10/2016,2021-10-31,,javascript:alert(1),Cisco
FGT60F,FortiGate 60F,,,,,Fortinet
BAD-DATE,x,someday,,,,
"""


def test_lifecycle_import_filters_summary_and_eox(run, people, monkeypatch):
    rows, errors = life.parse_csv(CSV)
    assert [r["product_id"] for r in rows] == ["WS-C2960X-48FPD-L", "WS-C3750X"]
    assert rows[1]["match_type"] == "prefix" and rows[1]["end_of_sale"] == date(2016, 10, 31)
    assert rows[1]["url"] is None
    assert [e["line"] for e in errors] == [4, 5]
    with pytest.raises(ValueError):
        life.parse_csv(b"foo,bar\n1,2\n")

    files = {"file": ("eol.csv", CSV, "text/csv")}
    assert call(run, people.op, "POST", "/lifecycle/import", files=files)[0] == 403
    st, dry = call(run, people.admin, "POST", "/lifecycle/import", params={"dry_run": "true"}, files=files)
    assert dry["valid"] == 2 and len(dry["errors"]) == 2
    st, res = call(run, people.admin, "POST", "/lifecycle/import", files=files)
    assert (res["created"], res["updated"], res["rejected"]) == (2, 0, 2)
    st, res = call(run, people.admin, "POST", "/lifecycle/import", files=files)
    assert (res["created"], res["updated"]) == (0, 2)

    st, recs = call(run, people.op, "GET", "/lifecycle/records")
    assert {r["product_id"]: r["devices"] for r in recs} == {"WS-C2960X-48FPD-L": 1, "WS-C3750X": 1}
    assert {r["product_id"]: r["status"] for r in recs}["WS-C3750X"] == "end_of_support"
    st, created = call(run, people.admin, "POST", "/lifecycle/records",
                       {"product_id": "fgt60f", "end_of_sale": str(date.today() + timedelta(days=30))})
    assert st == 201 and created["product_id"] == "FGT60F" and created["status"] == "announced"
    assert call(run, people.admin, "POST", "/lifecycle/records", {"product_id": "FGT60F"})[0] == 409

    async def q(value, sort=None):
        async with AsyncSessionLocal() as db:
            admin = await db.get(User, people.admin.id)
            r = await query_devices(db, admin, column_filters={"lifecycle": value},
                                    sort=sort or "ip_address", include_uptime=False)
            return [(i["hostname"], i["end_of_sale"], i["last_day_of_support"]) for i in r["items"]]
    assert [h for h, *_ in run(q("end_of_support"))] == ["edge"]
    assert [h for h, *_ in run(q("end_of_sale"))] == ["core"]
    assert [h for h, *_ in run(q("eos_within:60"))] == ["core", "edge", "fw"]
    assert [h for h, *_ in run(q("announced"))] == ["fw"]
    assert run(q("none")) == []
    assert run(q("any", "end_of_sale"))[0][0] == "edge"

    st, summary = call(run, people.op, "GET", "/lifecycle/summary")
    assert summary["by_status"] == {"end_of_support": 1, "end_of_sale": 1, "announced": 1}
    assert summary["eos_within"]["90"] == 1
    st, devs = call(run, people.op, "GET", "/lifecycle/devices", params={"status": "end_of_support"})
    assert [d["device"] for d in devs] == ["edge"]

    payload = {"EOXRecord": [
        {"EOLProductID": "WS-C3750X-48P-S", "ProductIDDescription": "3750X 48 PoE",
         "EOXExternalAnnouncementDate": {"value": "2015-10-31"},
         "EndOfSaleDate": {"value": "2016-10-30"}, "LastDateOfSupport": {"value": "2021-10-31"},
         "EOXMigrationDetails": {"MigrationProductId": "C9300-48P-E"},
         "LinkToProductBulletinURL": "https://www.cisco.com/x"},
        {"EOLProductID": "", "EOXError": {"ErrorID": "SSA_ERR_026"}}]}
    parsed = eox.parse_records(payload)
    assert len(parsed) == 1 and parsed[0]["replacement"] == "C9300-48P-E"

    async def cred():
        async with AsyncSessionLocal() as db:
            c = Credential(name="eox", type="cisco_eox", username="client-id",
                           password=encrypt_value("very-secret"))
            db.add(c)
            await db.commit()
            return c.id
    cid = run(cred())
    seen = {}

    async def fake_fetch(client_id, secret, pids):
        seen.update(client_id=client_id, secret=secret, pids=pids)
        return parsed, [p for p in pids if p != "WS-C3750X-48P-S"]
    monkeypatch.setattr(eox, "fetch", fake_fetch)
    st, r = call(run, people.admin, "POST", "/lifecycle/eox-sync", {"credential_id": cid})
    assert st == 200 and r["created"] == 1 and seen["secret"] == "very-secret"
    assert seen["pids"] == ["WS-C2960X-48FPD-L", "WS-C3750X-48P-S"]
    assert "very-secret" not in str(r)

    async def actions():
        async with AsyncSessionLocal() as db:
            return [e.action for e in (await db.execute(select(AuditEvent).where(
                AuditEvent.action.like("lifecycle%")).order_by(AuditEvent.seq))).scalars()]
    assert run(actions()) == ["lifecycle.import", "lifecycle.import", "lifecycle_record.create",
                              "lifecycle.eox_sync"]
