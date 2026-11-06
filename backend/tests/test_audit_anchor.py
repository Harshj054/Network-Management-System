"""Anchors: the only thing that detects a truncated tail."""
import pytest
from sqlalchemy import text

from app import audit
from app.core.database import AsyncSessionLocal, engine
from app.models.device import Device


def _anchor_dir(tmp_path, monkeypatch):
    from app.audit import anchor
    monkeypatch.setattr(anchor, "ANCHOR_DIR", tmp_path / "anchors")
    return anchor


def _make_events(run, n=4):
    async def go():
        async with AsyncSessionLocal() as db:
            for i in range(n):
                db.add(Device(ip_address=f"10.0.0.{i}", hostname=f"sw-{i}"))
                await db.commit()

    run(go())


def _drop_after(run, seq):
    async def go():
        async with engine.begin() as conn:
            await conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
            await conn.execute(
                text("DELETE FROM audit_events WHERE seq > :s"), {"s": seq}
            )
            await conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))

    run(go())


def test_anchor_records_the_head(run, tmp_path, monkeypatch):
    anchor = _anchor_dir(tmp_path, monkeypatch)
    _make_events(run)

    async def go():
        async with AsyncSessionLocal() as db:
            return await anchor.write_anchor(db)

    rec = run(go())
    assert rec["event_count"] == 4
    assert rec["verified"] is True
    assert len(rec["head_hash"]) == 64

    stored = anchor.read_anchors()
    assert len(stored) == 1 and stored[0]["head_seq"] == rec["head_seq"]


def test_anchor_detects_a_truncated_tail(run, tmp_path, monkeypatch):
    """The gap that verification cannot see, closed."""
    anchor = _anchor_dir(tmp_path, monkeypatch)
    _make_events(run)

    async def anchor_now():
        async with AsyncSessionLocal() as db:
            return await anchor.write_anchor(db)

    rec = run(anchor_now())

    async def check():
        async with AsyncSessionLocal() as db:
            return await anchor.check_anchors(db)

    assert run(check())["ok"] is True

    _drop_after(run, rec["head_seq"] - 2)

    # Verification alone is still happy; this is the documented limitation.
    async def verify():
        async with AsyncSessionLocal() as db:
            return await audit.verify.verify_chain(db)

    assert run(verify()).ok is True

    result = run(check())
    assert result["ok"] is False
    assert result["failures"][0]["head_seq"] == rec["head_seq"]
    assert "no longer in the table" in result["failures"][0]["reason"]


def test_anchor_detects_a_rewritten_row(run, tmp_path, monkeypatch):
    anchor = _anchor_dir(tmp_path, monkeypatch)
    _make_events(run)

    async def anchor_now():
        async with AsyncSessionLocal() as db:
            return await anchor.write_anchor(db)

    rec = run(anchor_now())

    async def rewrite():
        async with engine.begin() as conn:
            await conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
            await conn.execute(
                text("UPDATE audit_events SET row_hash = repeat('f', 64) "
                     "WHERE seq = :s"),
                {"s": rec["head_seq"]},
            )
            await conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))

    run(rewrite())

    async def check():
        async with AsyncSessionLocal() as db:
            return await anchor.check_anchors(db)

    result = run(check())
    assert result["ok"] is False
    assert "hash has changed" in result["failures"][0]["reason"]


def test_no_anchors_is_reported_as_unknown_not_as_pass(run, tmp_path, monkeypatch):
    """An empty anchor set must never read as a clean bill of health."""
    anchor = _anchor_dir(tmp_path, monkeypatch)
    _make_events(run, 1)

    async def check():
        async with AsyncSessionLocal() as db:
            return await anchor.check_anchors(db)

    result = run(check())
    assert result["ok"] is None
    assert result["anchors"] == 0
    assert "cannot be ruled out" in result["note"]


# ─────────────────── Phase 5: independently protected anchors ──────────────


def _signing(tmp_path, monkeypatch):
    from app.audit import anchor_sinks
    monkeypatch.setattr(anchor_sinks, "SIGNING_KEY_PATH", tmp_path / "anchor.key")
    monkeypatch.setattr(anchor_sinks, "SINKS", [])
    return anchor_sinks


def test_an_unsigned_anchor_says_so(run, tmp_path, monkeypatch):
    """A default that looks like protection without providing any is worse
    than none, so the posture is reported in plain words."""
    sinks = _signing(tmp_path, monkeypatch)
    status = sinks.protection_status()
    assert status["signing"] is False
    assert status["off_host"] is False
    assert "do not constrain root on this machine" in status["summary"]


def test_a_signed_anchor_verifies(run, tmp_path, monkeypatch):
    sinks = _signing(tmp_path, monkeypatch)
    sinks.generate_key(tmp_path / "anchor.key")

    record = sinks.sign({"head_seq": 7, "head_hash": "a" * 64, "event_count": 7})
    assert record["signature"]
    assert sinks.verify_signature(record) is True

    status = sinks.protection_status()
    assert status["signing"] is True
    assert "root here can read the key" in status["summary"]


def test_a_forged_anchor_fails_its_signature(run, tmp_path, monkeypatch):
    """Someone who can write the anchor file but cannot read the key can no
    longer insert a plausible entry."""
    sinks = _signing(tmp_path, monkeypatch)
    sinks.generate_key(tmp_path / "anchor.key")
    record = sinks.sign({"head_seq": 7, "head_hash": "a" * 64, "event_count": 7})

    record["head_seq"] = 9999
    assert sinks.verify_signature(record) is False


def test_check_anchors_reports_a_bad_signature(run, tmp_path, monkeypatch):
    anchor = _anchor_dir(tmp_path, monkeypatch)
    sinks = _signing(tmp_path, monkeypatch)
    sinks.generate_key(tmp_path / "anchor.key")
    _make_events(run)

    async def write():
        async with AsyncSessionLocal() as db:
            return await anchor.write_anchor(db)

    rec = run(write())
    assert rec["signature"]

    # Rewrite the file with the head_seq altered but the signature kept.
    path = anchor.ANCHOR_DIR / sorted(p.name for p in anchor.ANCHOR_DIR.glob("*.jsonl"))[0]
    import json
    lines = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    lines[-1]["event_count"] = 99999
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")

    async def check():
        async with AsyncSessionLocal() as db:
            return await anchor.check_anchors(db)

    result = run(check())
    assert result["ok"] is False
    assert any("signature does not verify" in f["reason"] for f in result["failures"])


def test_an_anchor_is_shipped_to_an_external_sink(run, tmp_path, monkeypatch):
    """Once the head is on a second machine, nothing here can alter it."""
    anchor = _anchor_dir(tmp_path, monkeypatch)
    sinks = _signing(tmp_path, monkeypatch)
    target = tmp_path / "offhost.jsonl"
    script = tmp_path / "ship.sh"
    script.write_text(f'#!/bin/bash\ncat >> "{target}"\n')
    script.chmod(0o755)
    monkeypatch.setattr(sinks, "SINKS", [f"command:{script}"])
    _make_events(run)

    async def write():
        async with AsyncSessionLocal() as db:
            return await anchor.write_anchor(db)

    rec = run(write())
    assert rec["sinks"] and rec["sinks"][0]["ok"] is True

    import json
    shipped = json.loads(target.read_text().strip())
    assert shipped["head_seq"] == rec["head_seq"]
    assert shipped["head_hash"] == rec["head_hash"]


def test_a_failing_sink_does_not_cost_the_local_anchor(run, tmp_path, monkeypatch):
    """An anchor that reached the local log but not the remote one is still
    better than no anchor — but the result must say so rather than let a
    silent shipping failure masquerade as off-host protection."""
    anchor = _anchor_dir(tmp_path, monkeypatch)
    sinks = _signing(tmp_path, monkeypatch)
    monkeypatch.setattr(sinks, "SINKS", ["command:/nonexistent/ship"])
    _make_events(run)

    async def write():
        async with AsyncSessionLocal() as db:
            return await anchor.write_anchor(db)

    rec = run(write())
    assert rec["head_hash"]
    assert anchor.read_anchors(), "the local anchor must still be written"
    assert rec["sinks"][0]["ok"] is False


def test_generating_a_key_twice_is_refused(run, tmp_path, monkeypatch):
    """Replacing a signing key makes every anchor signed with the old one
    unverifiable."""
    sinks = _signing(tmp_path, monkeypatch)
    sinks.generate_key(tmp_path / "anchor.key")
    with pytest.raises(FileExistsError):
        sinks.generate_key(tmp_path / "anchor.key")
