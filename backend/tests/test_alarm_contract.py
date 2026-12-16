"""K1 alarm contract and K4 realtime schema (step 2.0).

The contract must give the same rows and the same published JSON as the
code it replaced, plus the new fields; and the three callers switched to
it (legacy rules, syslog, availability) must behave as decided.
"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.alarms.contract import (
    AlarmEvent, Severity, clear_alarm, label_hash, make_dedup_key, raise_alarm,
)
from app.core import realtime
from app.core.database import AsyncSessionLocal
from app.models.active_alert import ActiveAlert
from app.models.alert_rule import AlertRule
from app.models.device import Device

T0 = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)


class Recorder:
    """Stands in for the Redis client: records what is published."""

    def __init__(self):
        self.published = []

    async def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))

    def __getattr__(self, name):
        # Any other Redis command fails, so the pipeline falls back to memory.
        async def fail(*a, **k):
            raise ConnectionError("no redis in this test")
        return fail


def make_device(run, ip="10.9.0.1", hostname="core-sw-01", critical=False, parent=None):
    async def go():
        async with AsyncSessionLocal() as db:
            d = Device(ip_address=ip, hostname=hostname, status="up", is_critical=critical,
                       parent_device_id=parent)
            db.add(d)
            await db.commit()
            return d.id
    return run(go())


def alarms(run, **where):
    async def go():
        async with AsyncSessionLocal() as db:
            stmt = select(ActiveAlert).order_by(ActiveAlert.id)
            for k, v in where.items():
                stmt = stmt.where(getattr(ActiveAlert, k) == v)
            return (await db.execute(stmt)).scalars().all()
    return run(go())


# ── Severity ────────────────────────────────────────────────────────────────

def test_severity_parses_legacy_text_and_ranks():
    assert Severity.parse("error") is Severity.MAJOR
    assert Severity.parse("ERR") is Severity.MAJOR
    assert Severity.parse("Critical") is Severity.CRITICAL
    assert Severity.parse("warn") is Severity.WARNING
    assert Severity.parse("notice") is Severity.INFO
    assert Severity.parse("bogus", Severity.WARNING) is Severity.WARNING
    with pytest.raises(ValueError):
        Severity.parse("bogus")
    ranks = [s.rank for s in (Severity.CRITICAL, Severity.MAJOR, Severity.MINOR,
                              Severity.WARNING, Severity.INFO)]
    assert ranks == sorted(ranks, reverse=True)
    assert not Severity.INFO.is_alarm and Severity.WARNING.is_alarm
    assert Severity.MAJOR.tone == "major"


def test_syslog_levels_map_as_decided():
    # emerg/alert/crit -> Critical, err -> Major, warning and below: no alarm.
    assert [Severity.from_syslog(n) for n in range(8)] == [
        Severity.CRITICAL, Severity.CRITICAL, Severity.CRITICAL, Severity.MAJOR,
        None, None, None, None]


def test_event_derives_its_dedup_key():
    ev = AlarmEvent(source="threshold", device_id=7, severity="warning", message="m", at=T0,
                    rule_ref="cpu_utilization", labels={"interface": "Gi0/1"})
    assert ev.severity is Severity.WARNING
    assert ev.dedup_key == f"threshold:7:cpu_utilization:{label_hash({'interface': 'Gi0/1'})}"
    assert make_dedup_key("syslog", 1, "x" * 400).__len__() <= 200
    back = AlarmEvent.from_dict(ev.to_dict())
    assert back == ev


# ── K4 ──────────────────────────────────────────────────────────────────────

def test_realtime_shapes_match_what_was_published_before():
    legacy_poll = {"type": "poll_result", "device_id": 1, "ip_address": "10.0.0.1",
                   "hostname": "h", "status": "up", "timestamp": "2026-12-05T06:00:00+00:00",
                   "metrics": {"cpu_utilization": 5.0}}
    ev = realtime.PollResult(device_id=1, ip_address="10.0.0.1", hostname="h", status="up",
                             timestamp=T0, metrics={"cpu_utilization": 5.0})
    assert json.loads(realtime.encode(ev)) == legacy_poll
    assert list(json.loads(realtime.encode(ev)))[0] == "type"

    legacy_alert_keys = {"type", "alert_id", "device_id", "ip_address", "severity", "message",
                         "triggered_at", "source"}
    alert = json.loads(realtime.encode(realtime.AlertEvent(
        alert_id=1, device_id=2, ip_address="10.0.0.2", severity="major", message="x",
        triggered_at=T0, source="syslog")))
    assert legacy_alert_keys <= set(alert)
    assert alert["type"] == "alert" and alert["triggered_at"] == T0.isoformat()

    syslog = json.loads(realtime.encode(realtime.SyslogEvent(
        device_id=1, ip_address="10.0.0.1", severity="err", message="m", timestamp=T0)))
    assert set(syslog) == {"type", "device_id", "ip_address", "severity", "message", "timestamp"}


def test_publish_never_raises(run):
    class Broken:
        async def publish(self, *a):
            raise ConnectionError("down")
    assert run(realtime.publish(Broken(), realtime.SyslogEvent(1, "x", "err", "m", T0))) is False
    assert run(realtime.publish(None, realtime.SyslogEvent(1, "x", "err", "m", T0))) is False


# ── raise / clear ──────────────────────────────────────────────────────────

def test_raise_inserts_one_row_and_publishes_the_legacy_alert_shape(run):
    dev = make_device(run)
    redis = Recorder()
    ev = AlarmEvent(source="threshold", device_id=dev, severity=Severity.MAJOR,
                    message="Interface utilisation in on core-sw-01 Gi0/1 is 91%", at=T0,
                    rule_ref="if_in_util_pct", labels={"interface": "Gi0/1"},
                    metric_name="if_in_util_pct", value=91.0)
    out = run(raise_alarm(ev, redis=redis))
    assert out.action == "inserted"
    [row] = alarms(run)
    assert (row.source, row.dedup_key, row.labels, row.metric_name, row.value, row.state,
            row.count, row.severity) == ("threshold", ev.dedup_key, {"interface": "Gi0/1"},
                                         "if_in_util_pct", 91.0, "active", 1, "major")
    [(channel, msg)] = redis.published
    assert channel == "nms_realtime"
    assert msg["type"] == "alert" and msg["alert_id"] == row.id
    assert msg["ip_address"] == "10.9.0.1" and msg["source"] == "threshold"

    # The same problem again: counted on the row, not a second row.
    out = run(raise_alarm(ev, redis=redis))
    assert out.action == "updated"
    [row] = alarms(run)
    assert row.count == 2
    assert redis.published[-1][1]["type"] == "alarm_update"

    out = run(clear_alarm(ev.dedup_key, T0 + timedelta(minutes=5), "back to 40%", redis=redis))
    assert out.action == "cleared"
    [row] = alarms(run)
    assert row.resolved_at is not None and row.state == "cleared"
    assert row.cleared_reason == "condition" and row.clear_message == "back to 40%"
    assert run(clear_alarm(ev.dedup_key, T0, redis=redis)).action == "noop"


def test_info_is_never_raised(run):
    dev = make_device(run)
    out = run(raise_alarm(AlarmEvent(source="syslog", device_id=dev, severity="info",
                                     message="hello", at=T0)))
    assert out.action == "ignored"
    assert alarms(run) == []


def test_k3_window_suppresses(run, monkeypatch):
    from app.alarms import pipeline
    dev = make_device(run)

    async def window(device_id, component, at):
        return "window:9" if device_id == dev else None
    monkeypatch.setattr(pipeline, "suppressing_window", window)
    out = run(raise_alarm(AlarmEvent(source="threshold", device_id=dev, severity="critical",
                                     message="m", at=T0, rule_ref="cpu_utilization")))
    assert (out.state, out.suppressed_by) == ("suppressed", "window:9")


# ── Callers switched to K1 ─────────────────────────────────────────────────

def test_legacy_rules_raise_once_and_clear_through_k1(run):
    import poller_worker
    dev = make_device(run)

    async def seed():
        async with AsyncSessionLocal() as db:
            db.add_all([AlertRule(metric_name="cpu_utilization", operator=">", threshold=75,
                                  severity="warning")])
            await db.commit()
    run(seed())
    device_map = {dev: (SimpleNamespace(ip_address="10.9.0.1"), None)}
    sample = lambda v: [{"device_id": dev, "metric_name": "cpu_utilization",  # noqa: E731
                         "metric_value": v, "labels": {}}]
    run(poller_worker.evaluate_alerts(sample(80.0), device_map, None))
    run(poller_worker.evaluate_alerts(sample(85.0), device_map, None))
    [row] = alarms(run)
    assert row.source == "rule" and row.alert_rule_id is not None
    assert row.count == 1    # only the transition is reported
    assert row.message == "cpu_utilization > 75.0 (current: 80.0) on 10.9.0.1"
    run(poller_worker.evaluate_alerts(sample(10.0), device_map, None))
    [row] = alarms(run)
    assert row.resolved_at is not None


def test_syslog_err_is_major_and_repeats_fold_into_one_alarm(run):
    import syslog_receiver
    dev = make_device(run, ip="10.9.0.7")
    syslog_receiver._cache_expiry = 0   # pick up the new device

    def msg(text, num=3, name="err"):
        return {"facility": 23, "severity": name, "severity_num": num, "message": text,
                "hostname": None}

    redis = Recorder()
    for retries in (3, 4, 5):
        run(syslog_receiver.process_syslog(
            "10.9.0.7", msg(f"%LINK-3-UPDOWN: Interface Gi0/5, changed state to down, {retries} retries"),
            redis))
    run(syslog_receiver.process_syslog("10.9.0.7", msg("Interface Gi0/6 down"), redis))
    run(syslog_receiver.process_syslog("10.9.0.7", msg("fan slow", 4, "warning"), redis))
    rows = alarms(run)
    assert [(r.severity, r.count, r.source) for r in rows] == [("major", 3, "syslog"),
                                                                ("major", 1, "syslog")]
    # Every message still goes to the live feed.
    assert sum(1 for _, m in redis.published if m["type"] == "syslog") == 5


def test_device_unreachable_is_critical_for_critical_devices_else_major(run):
    from app.collection.scheduler import Scheduler
    core = make_device(run, ip="10.9.1.1", hostname="core", critical=True)
    edge = make_device(run, ip="10.9.1.2", hostname="edge")
    s = Scheduler(None, availability_alarms=True)
    run(s._availability_alarms([(core, "down", True, "core", "10.9.1.1", T0),
                                (edge, "down", False, "edge", "10.9.1.2", T0)]))
    rows = alarms(run)
    assert [(r.device_id, r.severity, r.source, r.message) for r in rows] == [
        (core, "critical", "availability", "Device unreachable: core (10.9.1.1)"),
        (edge, "major", "availability", "Device unreachable: edge (10.9.1.2)")]
    # Still down on the next check, and after a restart: no second alarm.
    run(s._availability_alarms([(core, "down", True, "core", "10.9.1.1", T0 + timedelta(minutes=1))]))
    s2 = Scheduler(None, availability_alarms=True)
    run(s2._availability_alarms([(core, "down", True, "core", "10.9.1.1", T0 + timedelta(minutes=2))]))
    assert len(alarms(run)) == 2 and alarms(run)[0].count == 1
    run(s2._availability_alarms([(core, "up", True, "core", "10.9.1.1", T0 + timedelta(minutes=3))]))
    core_row = alarms(run, device_id=core)[0]
    assert core_row.resolved_at is not None
    assert core_row.clear_message == "Device reachable again: core (10.9.1.1)"
