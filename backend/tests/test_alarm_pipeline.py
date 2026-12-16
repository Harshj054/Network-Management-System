"""The alarm pipeline (Task 2.1, RFP #10, #13): de-duplication, holds,
suppression rules, correlation, flood control and the shared "open" rule.

No Redis: the pipeline keeps holds and flood counters in its in-memory
store, which is the same code path with a different backend.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.alarms.contract import AlarmEvent, Severity, clear_alarm, raise_alarm
from app.alarms.pipeline import get_pipeline
from app.core.database import AsyncSessionLocal
from app.models.active_alert import ActiveAlert
from app.models.alarm import AlarmSettings, SuppressionRule
from app.models.device import Device

T0 = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def devices(run, *specs):
    """specs: (hostname, parent_index or None). Returns ids in order."""
    async def go():
        ids = []
        async with AsyncSessionLocal() as db:
            for i, (name, parent) in enumerate(specs):
                d = Device(ip_address=f"10.7.0.{i + 1}", hostname=name, status="up",
                           parent_device_id=ids[parent] if parent is not None else None)
                db.add(d)
                await db.flush()
                ids.append(d.id)
            await db.commit()
        return ids
    return run(go())


def settings(run, **values):
    async def go():
        async with AsyncSessionLocal() as db:
            row = await db.get(AlarmSettings, 1) or AlarmSettings(id=1)
            for k, v in values.items():
                setattr(row, k, v)
            db.add(row)
            await db.commit()
    run(go())
    get_pipeline().invalidate()


def rule(run, **values):
    async def go():
        async with AsyncSessionLocal() as db:
            r = SuppressionRule(name=values.pop("name", "r"), **values)
            db.add(r)
            await db.commit()
            return r.id
    rid = run(go())
    get_pipeline().invalidate()
    return rid


def rows(run, **where):
    async def go():
        async with AsyncSessionLocal() as db:
            stmt = select(ActiveAlert).order_by(ActiveAlert.id)
            for k, v in where.items():
                stmt = stmt.where(getattr(ActiveAlert, k) == v)
            return (await db.execute(stmt)).scalars().all()
    return run(go())


def ev(dev, when, *, source="threshold", sev="major", msg="problem", ref="cpu_utilization",
       labels=None, metric="cpu_utilization"):
    return AlarmEvent(source=source, device_id=dev, severity=Severity.parse(sev), message=msg,
                      at=when, rule_ref=ref, labels=labels or {}, metric_name=metric)


def down(dev, when, name="dev"):
    return AlarmEvent(source="availability", device_id=dev, severity=Severity.CRITICAL,
                      message=f"Device unreachable: {name}", at=when, rule_ref="unreachable")


# ── De-duplication ──────────────────────────────────────────────────────────

def test_repeats_count_on_one_row_with_last_seen(run):
    [d] = devices(run, ("sw", None))
    for s in (0, 20, 40):
        run(raise_alarm(ev(d, at(s), source="syslog", ref="syslog", msg="link down")))
    [r] = rows(run)
    assert r.count == 3 and r.first_seen_at == at(0) and r.last_seen_at == at(40)


def test_a_severity_change_updates_the_row_without_counting(run):
    [d] = devices(run, ("sw", None))
    run(raise_alarm(ev(d, at(0), sev="warning")))
    run(raise_alarm(ev(d, at(60), sev="critical")))
    [r] = rows(run)
    assert (r.severity, r.count) == ("critical", 1)


# ── Holds ───────────────────────────────────────────────────────────────────

def test_raise_hold_a_blip_leaves_no_trace(run):
    [d] = devices(run, ("sw", None))
    settings(run, hold_overrides={"threshold": {"raise": 60, "clear": 0}})
    out = run(raise_alarm(ev(d, at(0))))
    assert out.action == "pending" and rows(run) == []
    assert run(clear_alarm(ev(d, at(30)).dedup_key, at(30))).action == "cancelled"
    run(get_pipeline().sweep(now=at(120)))
    assert rows(run) == []


def test_raise_hold_promotes_when_still_bad(run):
    [d] = devices(run, ("sw", None))
    settings(run, hold_overrides={"threshold": {"raise": 60, "clear": 0}})
    run(raise_alarm(ev(d, at(0))))
    run(get_pipeline().sweep(now=at(30)))
    assert rows(run) == []
    run(get_pipeline().sweep(now=at(61)))
    [r] = rows(run)
    assert r.state == "active" and r.first_seen_at == at(0) and r.triggered_at == at(61)


def test_clear_hold_a_new_raise_cancels_the_clear(run):
    [d] = devices(run, ("sw", None))
    settings(run, hold_overrides={"threshold": {"raise": 0, "clear": 120}})
    e = ev(d, at(0))
    run(raise_alarm(e))
    assert run(clear_alarm(e.dedup_key, at(10))).action == "clear_pending"
    run(raise_alarm(ev(d, at(50))))     # back before the clear hold ran out
    run(get_pipeline().sweep(now=at(200)))
    [r] = rows(run)
    assert r.resolved_at is None and r.count == 1
    run(clear_alarm(e.dedup_key, at(300)))
    run(get_pipeline().sweep(now=at(421)))
    [r] = rows(run)
    assert r.resolved_at == at(300) and r.cleared_reason == "condition"


def test_syslog_is_never_held(run):
    [d] = devices(run, ("sw", None))
    settings(run, hold_raise_seconds_default=300)
    out = run(raise_alarm(ev(d, at(0), source="syslog", ref="syslog")))
    assert out.action == "inserted"


# ── Suppression rules ──────────────────────────────────────────────────────

def test_rules_match_on_scope_severity_regex_and_time(run):
    lab, prod = devices(run, ("lab-sw", None), ("prod-sw", None))
    rid = rule(run, name="Lab noise", scope_type="device", scope_id=lab,
               severities=["warning", "minor"], message_regex=r"(?i)fan|psu",
               starts_at=at(-60), ends_at=at(3600))
    out = run(raise_alarm(ev(lab, at(0), sev="warning", msg="Fan 2 slow", ref="a")))
    assert (out.state, out.suppressed_by) == ("suppressed", f"rule:{rid}")
    # Wrong severity, wrong device, no pattern match, outside validity: active.
    assert run(raise_alarm(ev(lab, at(0), sev="critical", msg="Fan 2 slow", ref="b"))).state == "active"
    assert run(raise_alarm(ev(prod, at(0), sev="warning", msg="Fan 2 slow", ref="c"))).state == "active"
    assert run(raise_alarm(ev(lab, at(0), sev="warning", msg="Link down", ref="d"))).state == "active"
    assert run(raise_alarm(ev(lab, at(7200), sev="warning", msg="PSU fail", ref="e"))).state == "active"


def test_drop_is_counted_not_stored(run):
    [d] = devices(run, ("sw", None))
    rid = rule(run, name="drop syslog", sources=["syslog"], action="drop")
    out = run(raise_alarm(ev(d, at(0), source="syslog", ref="syslog")))
    assert out.action == "dropped" and rows(run) == []
    assert run(get_pipeline().memory.get(f"alarm:dropped:{rid}")) == "1"


def test_deleting_a_rule_releases_what_it_hid(run):
    [d] = devices(run, ("sw", None))
    rid = rule(run, name="hide", severities=["minor"])
    run(raise_alarm(ev(d, at(0), sev="minor")))
    assert rows(run)[0].state == "suppressed"

    async def delete():
        async with AsyncSessionLocal() as db:
            await db.delete(await db.get(SuppressionRule, rid))
            await db.commit()
    run(delete())
    get_pipeline().invalidate()
    run(get_pipeline().sweep(now=at(10)))
    [r] = rows(run)
    assert (r.state, r.suppressed_by) == ("active", None)


def test_invalid_or_long_patterns_are_refused():
    from app.alarms.suppression import compile_pattern
    with pytest.raises(ValueError):
        compile_pattern("(unclosed")
    with pytest.raises(ValueError):
        compile_pattern("a" * 201)
    # Backreferences are not RE2: refused rather than run on a backtracking engine.
    with pytest.raises(ValueError):
        compile_pattern(r"(a)\1")


# ── Correlation ─────────────────────────────────────────────────────────────

def test_child_alarms_fold_under_an_unreachable_parent(run):
    core, dist, acc = devices(run, ("core", None), ("dist", 0), ("access", 1))
    parent = run(raise_alarm(down(dist, at(0), "dist")))
    child = run(raise_alarm(down(acc, at(10), "access")))
    other = run(raise_alarm(ev(acc, at(15), msg="CPU high")))
    assert (child.state, child.suppressed_by) == ("suppressed", f"parent:{parent.alert_id}")
    assert other.state == "suppressed"
    # The core switch is above the outage: unaffected.
    assert run(raise_alarm(ev(core, at(20), msg="CPU high", ref="x"))).state == "active"


def test_parent_down_after_child_adopts_recent_children_only(run):
    dist, acc1, acc2 = devices(run, ("dist", None), ("a1", 0), ("a2", 0))
    settings(run, correlation_grace_s=120)
    old = run(raise_alarm(ev(acc1, at(-600), msg="old problem")))
    recent = run(raise_alarm(down(acc2, at(-30), "a2")))
    parent = run(raise_alarm(down(dist, at(0), "dist")))
    by_id = {r.id: r for r in rows(run)}
    assert by_id[old.alert_id].state == "active"
    assert by_id[recent.alert_id].state == "suppressed"
    assert by_id[recent.alert_id].parent_alert_id == parent.alert_id


def test_parent_recovery_closes_recovered_children_and_releases_the_rest(run):
    dist, a1, a2 = devices(run, ("dist", None), ("a1", 0), ("a2", 0))
    settings(run, correlation_grace_s=120)
    run(raise_alarm(down(dist, at(0), "dist")))
    c1 = run(raise_alarm(down(a1, at(10), "a1")))
    c2 = run(raise_alarm(down(a2, at(10), "a2")))
    run(clear_alarm(down(dist, at(0)).dedup_key, at(300)))
    run(clear_alarm(down(a1, at(0)).dedup_key, at(330)))     # recovered with its parent
    run(get_pipeline().sweep(now=at(360)))                     # inside grace: nothing yet
    by_id = {r.id: r for r in rows(run)}
    assert by_id[c1.alert_id].cleared_reason == "parent_cleared"
    assert by_id[c2.alert_id].state == "suppressed"
    run(get_pipeline().sweep(now=at(421)))
    by_id = {r.id: r for r in rows(run)}
    assert (by_id[c2.alert_id].state, by_id[c2.alert_id].resolved_at) == ("active", None)


def test_parent_chain_cycles_are_refused(run):
    a, b, c = devices(run, ("a", None), ("b", 0), ("c", 1))
    from app.alarms.parents import check_parent

    async def go(dev, parent, pending=None):
        async with AsyncSessionLocal() as db:
            await check_parent(db, dev, parent, pending)
    with pytest.raises(HTTPException):
        run(go(a, c))          # c -> b -> a -> c
    with pytest.raises(HTTPException):
        run(go(a, a))
    run(go(c, a))              # fine: c's parent becomes a
    # Two new links that only make a loop together (bulk "accept all").
    with pytest.raises(HTTPException):
        run(go(b, c, {c: b}))


def test_suggest_parents_walks_out_from_the_root():
    from app.alarms.parents import suggest
    links = [(1, 2), (2, 3), (3, 4), (2, 5), (6, 7)]
    out = suggest(links, [1], {1, 2, 3, 4, 5, 6, 7})
    assert {k: v["parent_device_id"] for k, v in out.items()} == {2: 1, 3: 2, 4: 3, 5: 2}
    assert out[4]["hops"] == 3


# ── Flood control ───────────────────────────────────────────────────────────

def test_device_flood_opens_one_summary_and_releases_on_quiet(run):
    [d] = devices(run, ("core-rtr-01", None))
    settings(run, flood_device_limit=3, flood_device_window_s=60, flood_quiet_s=120,
             flood_global_limit=1000)
    for i in range(6):
        run(raise_alarm(ev(d, at(i), sev="critical" if i == 4 else "major", ref=f"r{i}")))
    all_rows = rows(run)
    summary = [r for r in all_rows if r.source == "flood"]
    assert len(summary) == 1
    s = summary[0]
    assert s.dedup_key == f"flood:device:{d}" and s.severity == "critical"
    assert s.message.startswith("Alarm flood on core-rtr-01:")
    folded = [r for r in all_rows if r.suppressed_by == f"flood:device:{d}"]
    assert len(folded) == 3 and all(r.parent_alert_id == s.id for r in folded)
    assert sum(1 for r in all_rows if r.source != "flood" and r.state == "active") == 3
    # One folded alarm clears by itself; the other two are still real.
    run(clear_alarm(folded[0].dedup_key, at(30)))
    run(get_pipeline().sweep(now=at(60)))
    assert rows(run, id=s.id)[0].resolved_at is None
    run(get_pipeline().sweep(now=at(5 + 121)))
    after = {r.id: r for r in rows(run)}
    assert after[s.id].resolved_at is not None
    assert [after[r.id].state for r in folded[1:]] == ["active", "active"]


def test_estate_flood_summary_has_no_device(run):
    ids = devices(run, *[(f"d{i}", None) for i in range(5)])
    settings(run, flood_device_limit=100, flood_global_limit=3, flood_global_window_s=60)
    for i, d in enumerate(ids):
        run(raise_alarm(ev(d, at(i), ref=f"g{i}")))
    [s] = rows(run, source="flood")
    assert s.device_id is None and s.dedup_key == "flood:global"
    assert len(rows(run, suppressed_by="flood:global")) == 2


# ── "Open" means active, everywhere ────────────────────────────────────────

def test_suppressed_alarms_are_not_counted_anywhere(run):
    from app.alarms.queries import open_alarms
    from app.api.routes import dashboard
    d1, d2 = devices(run, ("a", None), ("b", None))
    rule(run, name="hide minor", severities=["minor"])
    run(raise_alarm(ev(d1, at(0), sev="critical", ref="x")))
    run(raise_alarm(ev(d2, at(0), sev="minor", ref="y")))

    async def counts():
        async with AsyncSessionLocal() as db:
            return len((await db.execute(open_alarms())).scalars().all())
    assert run(counts()) == 1
    data = run(dashboard._alerts(hours=24))
    assert data["counts"]["total"] == 1 and data["counts"]["suppressed"] == 1
    assert [r["device_id"] for r in data["recent"]] == [d1]
