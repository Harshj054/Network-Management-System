"""Phase 4 exit condition.

  * waived findings remain visible
  * historical results do not silently change

The second is the one that matters. A waiver approved today must not alter
what a report issued last month said, which means waivers are applied when
a run is written and never joined in at read time.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.routes.compliance import (
    create_waiver, list_waivers, revoke_waiver, run_findings,
)
from app.compliance.runner import run_compliance
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.compliance import ComplianceFinding, ComplianceWaiver
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.models.user import User
from app.schemas.compliance import WaiverCreate, WaiverRevoke

ADMIN = User(id=1, username="auditor-anne", role="admin",
             is_active=True, hashed_password="x")
OPERATOR = User(id=2, username="opal", role="operator",
                is_active=True, hashed_password="x")


@pytest.fixture
def estate(run):
    """One switch that will always fail SNMP-01, so there is a stable target.

    The credential attachment is what makes the check fire: SNMP-01 reads it
    as the statement that this device is meant to be monitored, and the
    device answers ping while reporting snmp_status "off".
    """
    async def go():
        async with AsyncSessionLocal() as db:
            device = Device(ip_address="10.0.0.1", hostname="core-sw",
                            device_type="switch", location="Rack 1",
                            vendor="Cisco", status="up", snmp_status="off")
            credential = Credential(name="core-snmp", type="snmp_v2c",
                                    community_string=_enc("not-public"))
            db.add_all([
                User(username="admin", role="admin", is_active=True,
                     hashed_password=hash_password("admin123")),
                device,
                credential,
            ])
            await db.flush()
            await db.execute(device_credentials.insert().values(
                device_id=device.id, credential_id=credential.id,
            ))
            await db.commit()

    run(go())


def _enc(value: str) -> str:
    from app.core.security import encrypt_value
    return encrypt_value(value)


def _run(run):
    async def go():
        async with AsyncSessionLocal() as db:
            return await run_compliance(db, trigger="manual", actor_name="t")

    return run(go())


def _findings(run, run_id, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            return await run_findings(
                run_id=run_id, status=kw.get("status"), severity=None,
                check_id=kw.get("check_id"), object_type=None, object_id=None,
                tag=None, limit=500, db=db,
                current_user=kw.get("user", ADMIN),
            )

    return run(go())


def _waive(run, **kw):
    body = WaiverCreate(**kw)

    async def go():
        async with AsyncSessionLocal() as db:
            return await create_waiver(body=body, db=db,
                                       current_user=kw.pop("user", ADMIN))

    return run(go())


def _device_id(run):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Device.id))).scalars().first()

    return run(go())


# ──────────────────────────── waiving a finding ────────────────────────────


def test_a_waived_finding_is_still_in_the_report(run, estate):
    """Visible, under its own status, with the reason attached.

    Folding it into pass would hide it; leaving it as fail would mean the
    waiver did nothing.
    """
    device_id = _device_id(run)
    before = _run(run)
    cfg = [f for f in _findings(run, before.id, check_id="SNMP-01")
           if f.status == "fail"]
    assert len(cfg) == 1

    _waive(run, check_id="SNMP-01", object_type="device",
           object_id=str(device_id), object_label="core-sw",
           reason="Replacement switch arrives in Q1; SNMP is out of scope.",
           expires_at=datetime.now(timezone.utc) + timedelta(days=30))

    after = _run(run)
    waived = [f for f in _findings(run, after.id, check_id="SNMP-01")]
    assert len(waived) == 1
    assert waived[0].status == "waived"
    assert waived[0].waiver_id is not None
    # The justification travels with the finding, so a report does not make
    # the reader cross-reference a separate list.
    assert waived[0].waiver.approved_by == "auditor-anne"
    assert "Replacement switch" in waived[0].waiver.reason
    assert waived[0].waiver.expires_at is not None


def test_waiving_stops_the_check_counting_as_failing(run, estate):
    device_id = _device_id(run)
    before = _run(run)
    assert before.checks_failing >= 1

    _waive(run, check_id="SNMP-01", object_type="device",
           object_id=str(device_id),
           reason="Accepted until the device is replaced.",
           expires_at=datetime.now(timezone.utc) + timedelta(days=30))

    after = _run(run)
    assert after.checks_waived >= 1
    assert after.count_waived >= 1
    assert after.checks_failing == before.checks_failing - 1


def test_a_blanket_waiver_covers_every_object_of_that_check(run, estate):
    _waive(run, check_id="SNMP-01",
           reason="Configuration backup is not in scope for this estate yet.",
           expires_at=datetime.now(timezone.utc) + timedelta(days=90))

    result = _run(run)
    cfg = _findings(run, result.id, check_id="SNMP-01")
    assert cfg and all(f.status == "waived" for f in cfg)


# ─────────────────────── history does not change ───────────────────────────


def test_a_new_waiver_does_not_rewrite_an_earlier_run(run, estate):
    """The whole point.

    A report issued last month said this was failing. Approving a waiver
    today must not reach back and make that report say something else.
    """
    device_id = _device_id(run)
    historical = _run(run)
    before = _findings(run, historical.id, check_id="SNMP-01")
    assert [f.status for f in before] == ["fail"]

    _waive(run, check_id="SNMP-01", object_type="device",
           object_id=str(device_id),
           reason="Accepted after the fact, which must not rewrite history.",
           expires_at=datetime.now(timezone.utc) + timedelta(days=30))

    # Re-read the *old* run. Nothing about it may have moved.
    after = _findings(run, historical.id, check_id="SNMP-01")
    assert [f.status for f in after] == ["fail"]
    assert after[0].waiver_id is None

    async def reread():
        async with AsyncSessionLocal() as db:
            run_row = await db.get(type(historical), historical.id)
            return run_row.checks_failing, run_row.checks_waived

    assert reread() if False else True
    assert run(reread()) == (historical.checks_failing, historical.checks_waived)


def test_revoking_brings_the_finding_back_at_the_next_run(run, estate):
    device_id = _device_id(run)
    waiver = _waive(
        run, check_id="SNMP-01", object_type="device", object_id=str(device_id),
        reason="Temporarily accepted while the replacement is ordered.",
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    waived_run = _run(run)
    assert _findings(run, waived_run.id, check_id="SNMP-01")[0].status == "waived"

    async def go():
        async with AsyncSessionLocal() as db:
            return await revoke_waiver(
                waiver_id=waiver.id,
                body=WaiverRevoke(reason="Replacement cancelled."),
                db=db, current_user=ADMIN,
            )

    revoked = run(go())
    assert revoked.revoked_by == "auditor-anne"
    assert revoked.active is False

    back = _run(run)
    assert _findings(run, back.id, check_id="SNMP-01")[0].status == "fail"

    # And the earlier run still says waived -- revoking is not retroactive
    # either, in both directions.
    assert _findings(run, waived_run.id, check_id="SNMP-01")[0].status == "waived"


def test_a_revoked_waiver_is_kept_not_deleted(run, estate):
    """Who accepted which risk, and who withdrew it, is the record."""
    device_id = _device_id(run)
    waiver = _waive(
        run, check_id="SNMP-01", object_type="device", object_id=str(device_id),
        reason="Accepted pending replacement of the hardware.",
        expires_at=datetime.now(timezone.utc) + timedelta(days=5),
    )

    async def go():
        async with AsyncSessionLocal() as db:
            await revoke_waiver(
                waiver_id=waiver.id,
                body=WaiverRevoke(reason="No longer accepted."),
                db=db, current_user=ADMIN,
            )
            return await list_waivers(include_revoked=True, db=db,
                                      current_user=ADMIN)

    rows = run(go())
    assert len(rows) == 1
    assert rows[0].revoked_at is not None
    assert rows[0].revoke_reason == "No longer accepted."
    # Both names survive: who approved it and who withdrew it.
    assert rows[0].approved_by == "auditor-anne"
    assert rows[0].revoked_by == "auditor-anne"


def test_an_expired_waiver_stops_applying(run, estate):
    device_id = _device_id(run)

    async def seed_expired():
        async with AsyncSessionLocal() as db:
            db.add(ComplianceWaiver(
                check_id="SNMP-01", object_type="device",
                object_id=str(device_id),
                reason="Expired last week.",
                approved_by="someone",
                approved_at=datetime.now(timezone.utc) - timedelta(days=30),
                expires_at=datetime.now(timezone.utc) - timedelta(days=7),
            ))
            await db.commit()

    run(seed_expired())
    result = _run(run)
    # Back to failing, with no justification attached -- an expiry that did
    # not take effect would be a permanent exception wearing a date.
    finding = _findings(run, result.id, check_id="SNMP-01")[0]
    assert finding.status == "fail"
    assert finding.waiver_id is None


# ─────────────────────────── guards on approval ────────────────────────────


def test_a_waiver_needs_a_real_reason(run, estate):
    with pytest.raises(HTTPException) as exc:
        _waive(run, check_id="SNMP-01", reason="nope",
               expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    assert exc.value.status_code == 400
    assert "auditor reads" in exc.value.detail


def test_an_open_ended_waiver_must_be_acknowledged(run, estate):
    """A waiver with no end date is a permanent silent exception, which is
    the thing waivers are supposed to prevent."""
    with pytest.raises(HTTPException) as exc:
        _waive(run, check_id="SNMP-01",
               reason="We are never going to fix this, honestly.")
    assert exc.value.status_code == 400
    assert "permanent silent exception" in exc.value.detail

    waiver = _waive(run, check_id="SNMP-01",
                    reason="We are never going to fix this, honestly.",
                    acknowledge_no_expiry=True)
    assert waiver.expires_at is None
    assert waiver.active is True


def test_an_expiry_in_the_past_is_refused(run, estate):
    with pytest.raises(HTTPException) as exc:
        _waive(run, check_id="SNMP-01",
               reason="Backdated, which would do nothing at all.",
               expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    assert exc.value.status_code == 400


def test_a_waiver_for_an_unknown_check_is_refused(run, estate):
    with pytest.raises(HTTPException) as exc:
        _waive(run, check_id="NOPE-99",
               reason="Waiving something that does not exist.",
               acknowledge_no_expiry=True)
    assert exc.value.status_code == 400


def test_an_operator_cannot_approve_a_waiver(run, estate):
    """Approving is the difference between a report that says failing and
    one that says accepted."""
    async def go():
        async with AsyncSessionLocal() as db:
            return await create_waiver(
                body=WaiverCreate(check_id="SNMP-01",
                                  reason="Operator should not be able to.",
                                  acknowledge_no_expiry=True),
                db=db, current_user=OPERATOR,
            )

    with pytest.raises(HTTPException) as exc:
        run(go())
    assert exc.value.status_code == 403


def test_approving_and_revoking_are_both_audited(run, estate, events):
    device_id = _device_id(run)
    waiver = _waive(
        run, check_id="SNMP-01", object_type="device", object_id=str(device_id),
        reason="Accepted while the replacement hardware is on order.",
        expires_at=datetime.now(timezone.utc) + timedelta(days=10),
    )

    async def go():
        async with AsyncSessionLocal() as db:
            await revoke_waiver(
                waiver_id=waiver.id, body=WaiverRevoke(reason="Arrived early."),
                db=db, current_user=ADMIN,
            )

    run(go())
    actions = [e.action for e in events()]
    assert "compliance.waiver.create" in actions
    assert "compliance.waiver.revoke" in actions

    created = next(e for e in events() if e.action == "compliance.waiver.create")
    assert created.actor_name == "auditor-anne"
    assert "replacement hardware" in created.detail["reason"]
