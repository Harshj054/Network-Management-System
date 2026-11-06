"""Phase 3 exit condition.

  * checks produce repeatable results
  * an error in one check does not abort the others
  * findings can be traced to the device and to the policy that judged it
"""
import pytest
from sqlalchemy import select

from app.compliance import runner as runner_mod
from app.compliance.policy import Policy
from app.compliance.registry import (
    REGISTRY, SEVERITIES, Finding, checks_version, load_checks,
)
from app.compliance.runner import run_compliance
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.compliance import ComplianceFinding, ComplianceRun
from app.models.credential import Credential
from app.models.device import Device
from app.models.user import User


@pytest.fixture
def estate(run):
    """A small estate with a known set of problems."""
    async def go():
        async with AsyncSessionLocal() as db:
            db.add_all([
                # USER-01 should catch this one and not the other.
                User(username="admin", role="admin", is_active=True,
                     hashed_password=hash_password("admin123")),
                User(username="safe", role="operator", is_active=True,
                     hashed_password=hash_password("a-properly-chosen-one")),
                # CRED-01: a well-known community.
                Credential(name="SNMP-Public", type="snmp_v2c",
                           community_string=_enc("public")),
                # CRED-04 (unused) and CRED-05 (stray whitespace).
                Credential(name="edge-ssh ", type="ssh", username="admin"),
                # A fully-tagged switch, so INV-01 fires on the other one
                # and not on this.
                Device(ip_address="10.0.0.1", hostname="core-sw",
                       device_type="switch", location="Rack 1", vendor="Cisco",
                       status="up", snmp_status="off"),
                # INV-01: untyped, unlocated, unattributed.
                Device(ip_address="10.0.0.2", hostname="mystery", status="up"),
            ])
            await db.commit()

    run(go())


def _enc(value: str) -> str:
    from app.core.security import encrypt_value
    return encrypt_value(value)


def _run(run, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            return await run_compliance(db, **kw)

    return run(go())


def _findings(run, run_id):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(
                select(ComplianceFinding).where(ComplianceFinding.run_id == run_id)
            )).scalars().all()

    return run(go())


def _by_check(findings):
    out = {}
    for f in findings:
        out.setdefault(f.check_id, []).append(f)
    return out


# ───────────────────────────── repeatability ───────────────────────────────


def test_two_runs_over_an_unchanged_estate_agree(run, estate):
    """Repeatable, which is what makes a trend line mean anything."""
    first = _run(run, trigger="manual", actor_name="t")
    second = _run(run, trigger="manual", actor_name="t")

    assert first.checks_version == second.checks_version
    assert (first.checks_failing, first.checks_warning, first.checks_passing) == \
           (second.checks_failing, second.checks_warning, second.checks_passing)

    def shape(run_id):
        return sorted(
            (f.check_id, f.status, f.object_type, f.object_id)
            for f in _findings(run, run_id)
        )

    assert shape(first.id) == shape(second.id)


def test_every_registered_check_appears_in_the_run(run, estate):
    """A check that silently produces no row is a check nobody notices has
    stopped working."""
    result = _run(run, trigger="manual", actor_name="t")
    seen = {f.check_id for f in _findings(run, result.id)}
    assert seen == set(load_checks())
    assert result.checks_evaluated == len(REGISTRY)


def test_a_passing_check_records_a_row(run, estate):
    """"No findings" and "the check did not run" must not look the same."""
    result = _run(run, trigger="manual", actor_name="t")
    passes = [f for f in _findings(run, result.id) if f.status == "pass"]
    assert passes
    assert all(f.object_id is None for f in passes)


# ───────────────────────── isolation of failures ───────────────────────────


def test_one_broken_check_does_not_abort_the_rest(run, estate, monkeypatch):
    """A run that aborts halfway looks clean in the areas it never reached,
    which is worse than one that says plainly that a check broke."""
    import dataclasses

    async def explode(_snap):
        raise RuntimeError("deliberate")

    # The registry entry is swapped rather than the spec mutated: CheckSpec
    # is a frozen dataclass precisely so a check cannot be redefined at
    # runtime, and monkeypatch.setitem restores it afterwards.
    load_checks()
    monkeypatch.setitem(
        REGISTRY, "INV-01", dataclasses.replace(REGISTRY["INV-01"], fn=explode)
    )

    result = _run(run, trigger="manual", actor_name="t")
    by_check = _by_check(_findings(run, result.id))

    assert by_check["INV-01"][0].status == "error"
    assert "RuntimeError" in by_check["INV-01"][0].observed["exception"]
    # An error is not a pass: the report must not imply the check was clean.
    assert "unchecked, not as passing" in by_check["INV-01"][0].message
    assert result.count_error == 1
    # Everything else still ran.
    assert set(by_check) == set(REGISTRY)
    assert result.checks_evaluated == len(REGISTRY)


def test_a_disabled_check_is_skipped_not_omitted(run, estate):
    """A check that is off and a check that passed must never look the same."""
    policy = Policy({"checks": {"CRED-01": {"enabled": False}}})
    import app.compliance.runner as mod
    original = mod.load_policy
    mod.load_policy = lambda: policy
    try:
        result = _run(run, trigger="manual", actor_name="t")
    finally:
        mod.load_policy = original

    by_check = _by_check(_findings(run, result.id))
    assert by_check["CRED-01"][0].status == "skip"
    assert "disabled" in by_check["CRED-01"][0].message


# ───────────────────────────── traceability ────────────────────────────────


def test_findings_name_the_object_and_the_policy(run, estate):
    result = _run(run, trigger="manual", actor_name="t")
    by_check = _by_check(_findings(run, result.id))

    admin = by_check["USER-01"][0]
    assert admin.status == "fail" and admin.severity == "critical"
    assert admin.object_type == "user" and admin.object_label == "admin"
    # Every finding carries the rule it was judged against, so the report
    # does not have to explain the check somewhere else.
    assert "seeded at first boot" in admin.expected
    assert "manage.py set-password admin" in admin.message


def test_a_device_finding_points_back_at_the_device(run, estate):
    result = _run(run, trigger="manual", actor_name="t")
    inv = [f for f in _findings(run, result.id)
           if f.check_id == "INV-01" and f.status == "warn"]
    assert len(inv) == 1
    assert inv[0].object_type == "device"
    assert inv[0].object_label == "mystery"
    assert inv[0].object_id.isdigit()


def test_tags_from_the_policy_reach_the_finding(run, estate):
    """Framework references are a label on this product's own rules, so they
    have to survive onto the stored finding for the report to group by them."""
    policy = Policy({"checks": {"USER-01": {"tags": ["CIS 5.2", "ISO A.5.17"]}}})
    import app.compliance.runner as mod
    original = mod.load_policy
    mod.load_policy = lambda: policy
    try:
        result = _run(run, trigger="manual", actor_name="t")
    finally:
        mod.load_policy = original

    admin = [f for f in _findings(run, result.id) if f.check_id == "USER-01"][0]
    assert admin.tags == ["CIS 5.2", "ISO A.5.17"]


# ──────────────────────────── secrets and noise ────────────────────────────


def test_the_community_string_is_never_written_to_a_finding(run, estate):
    """A report that quotes the credential it is complaining about has
    published it to everyone who reads the report."""
    result = _run(run, trigger="manual", actor_name="t")
    cred = [f for f in _findings(run, result.id) if f.check_id == "CRED-01"][0]
    assert cred.status == "fail"
    blob = f"{cred.message}|{cred.observed}|{cred.expected}|{cred.object_label}"
    assert "public" not in blob.lower().replace("snmp-public", "")


def test_a_check_matching_the_whole_estate_is_capped(run, estate):
    """1016 identical findings is a list nobody reads and a total that
    drowns the handful that matter."""
    async def seed():
        async with AsyncSessionLocal() as db:
            db.add_all([
                Device(ip_address=f"10.5.{i // 250}.{i % 250}", hostname=f"h{i}",
                       status="up")
                for i in range(120)
            ])
            await db.commit()

    run(seed())

    policy = Policy({"settings": {"max_findings_per_check": 10}})
    import app.compliance.runner as mod
    original = mod.load_policy
    mod.load_policy = lambda: policy
    try:
        result = _run(run, trigger="manual", actor_name="t")
    finally:
        mod.load_policy = original

    inv = [f for f in _findings(run, result.id) if f.check_id == "INV-01"]
    listed = [f for f in inv if f.object_type == "device"]
    summary = [f for f in inv if f.object_type == "estate"]

    assert len(listed) == 10
    assert len(summary) == 1
    # The true total is stated, not quietly dropped.
    assert summary[0].observed["affected"] >= 120
    assert summary[0].observed["not_listed"] == summary[0].observed["affected"] - 10


# ───────────────────────────── version stamping ────────────────────────────


def test_changing_a_threshold_changes_the_version(run):
    """Two runs are only comparable when they measured the same rules; a
    tightened threshold would otherwise look like the estate degrading."""
    a = checks_version(Policy({"settings": {"device_down_max_days": 7}}).as_dict())
    b = checks_version(Policy({"settings": {"device_down_max_days": 1}}).as_dict())
    assert a != b


def test_disabling_a_check_changes_the_version(run):
    a = checks_version(Policy({}).as_dict())
    b = checks_version(Policy({"checks": {"CRED-01": {"enabled": False}}}).as_dict())
    assert a != b


# ───────────────────────────── trail integration ───────────────────────────


def test_the_run_is_recorded_in_the_audit_trail(run, estate, events):
    result = _run(run, trigger="api", actor_name="alice")
    recorded = [e for e in events() if e.action == "compliance.run"]
    assert len(recorded) == 1
    assert recorded[0].detail["trigger"] == "api"
    assert recorded[0].detail["checks"] == len(REGISTRY)
    assert recorded[0].detail["checks_failing"] == result.checks_failing


def test_the_run_pins_the_chain_head_it_was_taken_against(run, estate):
    """So a report drawn from this run can state the trail state behind it."""
    result = _run(run, trigger="manual", actor_name="t")
    assert result.chain_head_seq is not None
    assert len(result.chain_head_hash) == 64


def test_worst_first_ordering_survives_the_limit(run, estate):
    """The sort has to happen in SQL.

    Sorting a page that LIMIT has already chosen only orders that arbitrary
    page, so on a large run the critical findings can be left out of the
    top of a "worst first" list entirely. Caught exactly that way against
    the live estate, where USER-01 (critical) was missing from the first
    six rows.
    """
    from app.api.routes.compliance import run_findings

    result = _run(run, trigger="manual", actor_name="t")

    async def go(limit):
        async with AsyncSessionLocal() as db:
            return await run_findings(
                run_id=result.id, status="fail", severity=None, check_id=None,
                object_type=None, object_id=None, tag=None, limit=limit,
                db=db, current_user=User(id=1, username="a", role="admin",
                                         is_active=True, hashed_password="x"),
            )

    everything = run(go(500))
    assert everything, "expected at least one failing finding"
    assert everything[0].severity == "critical"
    # Ordered worst-first across the whole result, not within a page.
    ranks = [SEVERITIES.index(f.severity) for f in everything]
    assert ranks == sorted(ranks)

    # The same first row must come back when only one row is asked for.
    single = run(go(1))
    assert len(single) == 1
    assert single[0].id == everything[0].id
    assert single[0].severity == "critical"
