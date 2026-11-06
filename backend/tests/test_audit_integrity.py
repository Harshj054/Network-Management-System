"""The properties the audit section is sold on.

Each test here corresponds to a claim the UI or a generated report makes. If
one of these fails, the honest fix is to stop making the claim.
"""
import asyncio

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app import audit
from app.audit.canonical import GENESIS_HASH
from app.core.database import AsyncSessionLocal, engine
from app.models.credential import Credential
from app.models.device import Device


def _device(ip="10.0.0.1", **kw):
    base = dict(ip_address=ip, hostname="sw-01", location="Rack 4", status="up")
    base.update(kw)
    return Device(**base)


# ───────────────────────────── transaction safety ──────────────────────────


def test_rollback_leaves_no_event(run, session, events):
    """The trail must not claim a change that never landed."""
    async def go():
        db = session()
        db.add(_device())
        await db.flush()          # the audit row is written here, in-transaction
        await db.rollback()

    run(go())
    assert events() == []

    async def count_devices():
        async with AsyncSessionLocal() as s:
            return (await s.execute(select(Device))).scalars().all()

    assert run(count_devices()) == []


def test_captures_do_not_leak_across_a_rollback(run, session, events):
    """A rolled-back change must not be emitted by the next flush.

    before_flush collects and after_flush emits. A flush that fails between
    the two leaves captures behind, and without the rollback hook the next
    successful commit on that session would attest to changes that were
    discarded -- a false entry in an immutable log.
    """
    async def go():
        db = session()
        db.add(_device(ip="10.0.0.1", hostname="ghost"))
        await db.flush()
        await db.rollback()
        db.add(_device(ip="10.0.0.2", hostname="real"))
        await db.commit()

    run(go())
    evs = events()
    assert len(evs) == 1
    assert evs[0].detail["values"]["hostname"] == "real"


def test_a_failed_audit_write_rolls_back_the_change(run, session, monkeypatch):
    """If the event cannot be written, the change must not commit.

    The alternative -- commit the change, log the audit failure -- produces
    exactly the silent unrecorded change this feature exists to make
    impossible.
    """
    from app.audit import recorder

    def explode(*a, **kw):
        raise RuntimeError("chain unavailable")

    monkeypatch.setattr(recorder, "_append_sync", explode)

    async def go():
        db = session()
        db.add(_device(hostname="should-not-exist"))
        with pytest.raises(RuntimeError):
            await db.commit()
        await db.rollback()

    run(go())

    async def survivors():
        async with AsyncSessionLocal() as s:
            return (await s.execute(select(Device.hostname))).scalars().all()

    assert run(survivors()) == []


# ──────────────────────────────── no secrets ───────────────────────────────


SECRET_PW = "Sup3rSecret-pw-not-in-the-trail"
SECRET_COMMUNITY = "n0t-public-community"


def test_credential_secrets_never_reach_the_trail(run, session, events, as_user):
    """The strongest form of the check: scan every byte of every row."""
    async def go():
        db = session()
        with as_user():
            cred = Credential(
                name="core-ssh", type="ssh", username="admin",
                password=SECRET_PW, community_string=SECRET_COMMUNITY,
            )
            db.add(cred)
            await db.commit()
            cred.password = SECRET_PW + "-rotated"
            await db.commit()
            await db.delete(cred)
            await db.commit()

    run(go())
    evs = events()
    assert [e.action for e in evs] == [
        "credential.create", "credential.update", "credential.delete",
    ]

    blob = "\n".join(
        f"{e.action}|{e.actor_name}|{e.object_label}|{e.detail}" for e in evs
    )
    for secret in (SECRET_PW, SECRET_COMMUNITY, SECRET_PW + "-rotated"):
        assert secret not in blob, f"secret leaked into the audit trail: {secret!r}"

    assert evs[0].detail["sensitive"] == [
        {"field": "password", "change": "<set>"},
        {"field": "community_string", "change": "<set>"},
    ]
    assert evs[1].detail["sensitive"] == [
        {"field": "password", "change": "<changed>"}
    ]
    # The non-secret fields are still there -- redaction must not blind the
    # trail to what the credential actually was.
    assert evs[2].detail["values"]["username"] == "admin"
    assert evs[2].detail["values"]["name"] == "core-ssh"


def test_a_secret_passed_to_record_is_stripped(run, session, events):
    """record() takes free-form detail, so the allowlist cannot protect it.

    This is the backstop for the SSH WebSocket, which receives an inline
    ssh_pass from the browser.
    """
    async def go():
        db = session()
        await audit.record(
            db, "ssh.session.open",
            detail={
                "device": "10.0.0.1",
                "ssh_pass": "hunter2",
                "nested": {"api_key": "AKIA-nope", "ok": "visible"},
            },
        )
        await db.commit()

    run(go())
    detail = events()[0].detail
    assert detail["ssh_pass"] == "<redacted>"
    assert detail["nested"]["api_key"] == "<redacted>"
    assert detail["nested"]["ok"] == "visible"
    assert "hunter2" not in str(detail)


def test_oversized_values_are_bounded(run, session, events):
    """Rows are kept forever; a pasted config blob would be kept forever too."""
    async def go():
        db = session()
        await audit.record(db, "config.view", detail={"body": "x" * 50_000})
        await db.commit()

    run(go())
    body = events()[0].detail["body"]
    assert len(body) < 600 and body.endswith("chars)")


# ─────────────────────────────── the hash chain ────────────────────────────


def _verify(run):
    async def _q():
        async with AsyncSessionLocal() as s:
            return await audit.verify.verify_chain(s)

    return run(_q())


def test_chain_links_and_verifies(run, session, events):
    async def go():
        db = session()
        for i in range(5):
            db.add(_device(ip=f"10.0.0.{i}", hostname=f"sw-{i}"))
            await db.commit()

    run(go())
    evs = events()
    assert len(evs) == 5
    assert evs[0].prev_hash == GENESIS_HASH
    for earlier, later in zip(evs, evs[1:]):
        assert later.prev_hash == earlier.row_hash

    res = _verify(run)
    assert res.ok and res.events_checked == 5
    assert res.head_hash == evs[-1].row_hash


def test_jsonb_round_trip_does_not_change_the_hash(run, session):
    """Verification rehashes values that have been through PostgreSQL.

    JSONB reorders keys and renders numbers its own way. If canonicalisation
    did not absorb that, every row with a float or a nested object would
    fail to verify the moment it was read back -- and the failure would look
    like tampering.
    """
    from app.models.alert_rule import AlertRule

    async def go():
        db = session()
        db.add(AlertRule(metric_name="cpu_utilization", operator=">",
                         threshold=90.5, severity="critical"))
        await db.commit()
        await audit.record(db, "audit.test", detail={
            "z": 1, "a": {"n": 0.1, "big": 2**40, "t": True, "none": None},
            "list": [3, 2, 1],
        })
        await db.commit()

    run(go())
    assert _verify(run).ok


def test_edited_row_is_detected(run, session, events):
    async def go():
        db = session()
        for i in range(3):
            db.add(_device(ip=f"10.0.0.{i}"))
            await db.commit()

    run(go())
    target = events()[1].seq

    async def tamper():
        # Needs the trigger off, which the application can never do.
        async with engine.begin() as conn:
            await conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
            await conn.execute(
                text("UPDATE audit_events SET actor_name = 'mallory' WHERE seq = :s"),
                {"s": target},
            )
            await conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))

    run(tamper())
    res = _verify(run)
    assert not res.ok
    assert res.first_break_seq == target
    assert "own content" in res.first_break_reason


def test_removed_row_is_detected(run, session, events):
    async def go():
        db = session()
        for i in range(4):
            db.add(_device(ip=f"10.0.0.{i}"))
            await db.commit()

    run(go())
    victim = events()[1].seq

    async def tamper():
        async with engine.begin() as conn:
            await conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
            await conn.execute(
                text("DELETE FROM audit_events WHERE seq = :s"), {"s": victim}
            )
            await conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))

    run(tamper())
    res = _verify(run)
    assert not res.ok
    assert "removed, inserted or reordered" in res.first_break_reason


def test_truncating_the_tail_is_not_detected_by_verification(
    run, session, events
):
    """The documented limitation, asserted so it cannot be forgotten.

    A chain proves its rows are consistent with each other, not that no rows
    are missing from the end. This is why anchors exist, and why the UI must
    not present a green verification badge as proof of completeness.
    """
    async def go():
        db = session()
        for i in range(4):
            db.add(_device(ip=f"10.0.0.{i}"))
            await db.commit()

    run(go())
    keep = events()[1].seq

    async def truncate_tail():
        async with engine.begin() as conn:
            await conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
            await conn.execute(
                text("DELETE FROM audit_events WHERE seq > :s"), {"s": keep}
            )
            await conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))

    run(truncate_tail())
    res = _verify(run)
    assert res.ok, "a truncated chain still verifies -- hence anchors"
    assert res.events_checked == 2


# ───────────────────────────── database defences ───────────────────────────


def test_update_is_rejected_by_the_database(run, session, events):
    async def go():
        db = session()
        db.add(_device())
        await db.commit()

    run(go())
    seq = events()[0].seq

    async def attempt():
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE audit_events SET outcome = 'failure' WHERE seq = :s"),
                {"s": seq},
            )

    with pytest.raises(DBAPIError, match="append-only"):
        run(attempt())


def test_delete_is_rejected_by_the_database(run, session, events):
    async def go():
        db = session()
        db.add(_device())
        await db.commit()

    run(go())

    async def attempt():
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM audit_events"))

    with pytest.raises(DBAPIError, match="append-only"):
        run(attempt())


def test_truncate_is_rejected_by_the_database(run, session, events):
    """TRUNCATE bypasses row triggers; without its own guard the whole trail
    is one statement long."""
    async def go():
        db = session()
        db.add(_device())
        await db.commit()

    run(go())

    async def attempt():
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE audit_events"))

    with pytest.raises(DBAPIError, match="append-only"):
        run(attempt())


def test_vocabulary_columns_are_constrained(run):
    """The rows are immutable, so a bad value is permanent."""
    async def attempt():
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO audit_events (occurred_at, actor_type, actor_name,"
                " action, outcome, prev_hash, row_hash) VALUES "
                "(now(), 'wizard', 'x', 'y', 'success', repeat('0',64), repeat('0',64))"
            ))

    with pytest.raises(DBAPIError, match="ck_audit_events_actor_type"):
        run(attempt())


# ───────────────────────────────── concurrency ──────────────────────────────


def test_concurrent_writers_do_not_fork_the_chain(run):
    """prev_hash is a read-modify-write on one global head.

    Without the advisory lock two transactions read the same head and both
    write a row pointing at it. The result is two branches that each verify
    in isolation, while the table has silently lost its total order. This is
    the test that justifies serialising every audit append.
    """
    WRITERS = 12

    async def one(i):
        async with AsyncSessionLocal() as db:
            db.add(_device(ip=f"10.9.0.{i}", hostname=f"cw-{i}"))
            await db.commit()

    async def go():
        await asyncio.gather(*(one(i) for i in range(WRITERS)))

    run(go())

    async def read():
        async with AsyncSessionLocal() as s:
            from app.models.audit_event import AuditEvent
            rows = (await s.execute(
                select(AuditEvent).order_by(AuditEvent.seq)
            )).scalars().all()
            return rows

    rows = run(read())
    assert len(rows) == WRITERS

    # Every row must be pointed at by exactly one successor: no forks, no orphans.
    prevs = [r.prev_hash for r in rows]
    assert len(set(prevs)) == len(prevs), "two rows share a predecessor -- chain forked"
    assert prevs[0] == GENESIS_HASH
    for earlier, later in zip(rows, rows[1:]):
        assert later.prev_hash == earlier.row_hash

    assert _verify(run).ok


def test_seq_gaps_do_not_break_verification(run, session):
    """A rolled-back transaction consumes a sequence value it never commits.

    PostgreSQL sequences make no gap-free promise, so the verifier must not
    assume contiguity -- otherwise the first rollback in production turns
    every later verification red.
    """
    async def go():
        db = session()
        db.add(_device(ip="10.0.0.1"))
        await db.flush()
        await db.rollback()           # burns a seq value
        db.add(_device(ip="10.0.0.2"))
        await db.commit()
        db.add(_device(ip="10.0.0.3"))
        await db.commit()

    run(go())

    async def seqs():
        async with AsyncSessionLocal() as s:
            from app.models.audit_event import AuditEvent
            return (await s.execute(
                select(AuditEvent.seq).order_by(AuditEvent.seq)
            )).scalars().all()

    got = run(seqs())
    assert got == [2, 3], f"expected a gap at seq 1, got {got}"
    assert _verify(run).ok
