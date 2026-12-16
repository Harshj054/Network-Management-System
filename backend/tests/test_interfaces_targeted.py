"""Interfaces collector: walk vs targeted GET, and when to fall back to a walk."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from app.collection.contract import CollectContext, DeviceRef
from app.collection.core import interfaces as mod
from app.collection.snmp_helpers import (
    IF_DESCR_OID, IF_ERR_IN_OID, IF_ERR_OUT_OID, IF_HC_IN_OID, IF_HC_OUT_OID,
    IF_HIGH_SPEED_OID, IF_IN_OID, IF_NAME_OID, IF_OPER_STATUS_OID, IF_OUT_OID,
    IF_SPEED_OID, UPTIME_OID,
)

NOW = datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc)
DEV = DeviceRef(id=5, ip="10.0.0.5", snmp_community="public", status="up", snmp_status="on")


@dataclass
class Row:
    oid: str
    value: object


class FakeAgent:
    """A tiny SNMP agent: GET and GETNEXT walks over a dict of OIDs."""

    def __init__(self, n=10, hc=True, uptime=1000):
        self.oids: dict[str, object] = {UPTIME_OID: uptime}
        self.gets = 0
        self.walks = 0
        for i in range(1, n + 1):
            self.set_iface(i, f"Gi0/{i}", hc=hc)

    def set_iface(self, idx, name, hc=True):
        o = self.oids
        o[f"{IF_DESCR_OID}.{idx}"] = name.encode()
        o[f"{IF_NAME_OID}.{idx}"] = name.lower().encode()
        o[f"{IF_OPER_STATUS_OID}.{idx}"] = 1
        o[f"{IF_ERR_IN_OID}.{idx}"] = idx
        o[f"{IF_ERR_OUT_OID}.{idx}"] = 0
        o[f"{IF_IN_OID}.{idx}"] = 1000 * idx
        o[f"{IF_OUT_OID}.{idx}"] = 2000 * idx
        o[f"{IF_SPEED_OID}.{idx}"] = 1_000_000_000
        if hc:
            o[f"{IF_HC_IN_OID}.{idx}"] = 10**10 + idx
            o[f"{IF_HC_OUT_OID}.{idx}"] = 2 * 10**10 + idx
            o[f"{IF_HIGH_SPEED_OID}.{idx}"] = 1000

    async def get(self, oids):
        self.gets += 1
        oids = [oids] if isinstance(oids, str) else oids
        return [Row(o, self.oids.get(o)) for o in oids]

    async def walk(self, prefix):
        self.walks += 1
        rows = [Row(o, v) for o, v in self.oids.items() if o.startswith(prefix + ".")]
        return sorted(rows, key=lambda r: [int(p) for p in r.oid.split(".")])


@pytest.fixture
def agent(monkeypatch):
    a = FakeAgent()

    @asynccontextmanager
    async def session(ip, community, timeout=4):
        yield a
    monkeypatch.setattr(mod, "snmp_session", session)
    return a


def collect(run, state, targets=None, exclude=frozenset()):
    ctx = CollectContext(device=DEV, now=NOW, targets=targets, exclude=exclude, state=state)
    return run(mod.InterfacesCollector().collect(ctx))


def rows(result):
    return sorted((m["metric_name"], m["labels"]["interface"], m["metric_value"], m["label_hash"])
                  for m in result.metrics)


def test_first_run_walks_and_learns_the_index_map(run, agent):
    state = {}
    res = collect(run, state, targets=frozenset({"Gi0/1"}))
    assert res.extras["method"] == "walk"
    assert state["ifmap"]["Gi0/1"] == "1"
    assert {m["labels"]["interface"] for m in res.metrics} == {"Gi0/1"}


def test_targeted_get_matches_the_walk_row_for_row(run, agent):
    """Same names, labels, label hashes and values, so history is continuous."""
    walk_state, get_state = {}, {}
    walked = collect(run, walk_state, targets=frozenset({"Gi0/3", "Gi0/7"}))
    collect(run, get_state, targets=frozenset({"Gi0/3", "Gi0/7"}))     # learn ifmap
    agent.walks = 0
    got = collect(run, get_state, targets=frozenset({"Gi0/3", "Gi0/7"}))
    assert got.extras["method"] == "get" and agent.walks == 0
    assert rows(got) == rows(walked)
    assert ("if_in_bytes", "Gi0/3", float(10**10 + 3)) in [r[:3] for r in rows(got)]
    assert ("if_speed_bps", "Gi0/3", 1e9) in [r[:3] for r in rows(got)]


def test_32_bit_counters_are_used_when_the_agent_has_no_hc(run, monkeypatch):
    a = FakeAgent(hc=False)

    @asynccontextmanager
    async def session(ip, community, timeout=4):
        yield a
    monkeypatch.setattr(mod, "snmp_session", session)
    state = {}
    walked = collect(run, {}, targets=frozenset({"Gi0/2"}))
    collect(run, state, targets=frozenset({"Gi0/2"}))
    got = collect(run, state, targets=frozenset({"Gi0/2"}))
    assert got.extras["method"] == "get"
    assert rows(got) == rows(walked)
    assert ("if_in_bytes", "Gi0/2", 2000.0) in [r[:3] for r in rows(got)]


def test_reboot_drops_the_map_and_walks(run, agent):
    state = {}
    collect(run, state, targets=frozenset({"Gi0/1"}))
    assert collect(run, state, targets=frozenset({"Gi0/1"})).extras["method"] == "get"
    agent.oids[UPTIME_OID] = 5                 # sysUpTime went backwards
    res = collect(run, state, targets=frozenset({"Gi0/1"}))
    assert res.extras["method"] == "walk"
    assert {m["labels"]["interface"] for m in res.metrics} == {"Gi0/1"}


def test_renumbered_interface_is_caught_by_the_name_check(run, agent):
    state = {}
    collect(run, state, targets=frozenset({"Gi0/1"}))
    collect(run, state, targets=frozenset({"Gi0/1"}))    # sets uptime baseline
    # Index 1 now holds a different port, and Gi0/1 moved to index 11.
    agent.set_iface(1, "Te1/1")
    agent.set_iface(11, "Gi0/1")
    res = collect(run, state, targets=frozenset({"Gi0/1"}))
    assert res.extras["method"] == "walk"
    assert state["ifmap"]["Gi0/1"] == "11"
    assert {m["labels"]["interface"] for m in res.metrics} == {"Gi0/1"}
    # The wrong port's numbers were not stored under Gi0/1.
    assert ("if_err_in", "Gi0/1", 11.0) in [r[:3] for r in rows(res)]


def test_many_targets_walk_instead(run, agent):
    state = {}
    many = frozenset(f"Gi0/{i}" for i in range(1, 6))   # 5 of 10 > 30 %
    collect(run, state, targets=many)
    assert collect(run, state, targets=many).extras["method"] == "walk"


def test_unknown_target_walks(run, agent):
    state = {}
    collect(run, state, targets=frozenset({"Gi0/1"}))
    assert collect(run, state, targets=frozenset({"Gi9/9"})).extras["method"] == "walk"


def test_catch_all_job_skips_excluded_and_separately_polled_ports(run, agent):
    res = collect(run, {}, exclude=frozenset({"Gi0/1", "Gi0/2"}))
    names = {m["labels"]["interface"] for m in res.metrics}
    assert names == {f"Gi0/{i}" for i in range(3, 11)}
