"""The canonical form is a wire format. These tests pin it."""
from datetime import datetime, timezone, timedelta

import pytest

from app.audit.canonical import GENESIS_HASH, canonical_json, row_hash

BASE = {
    "seq": 1,
    "occurred_at": datetime(2026, 10, 9, 12, 0, 0, 123456, tzinfo=timezone.utc),
    "actor_type": "user",
    "actor_id": 7,
    "actor_name": "alice",
    "source_ip": "10.1.2.3",
    "user_agent": "pytest",
    "action": "device.update",
    "object_type": "device",
    "object_id": "42",
    "object_label": "sw-01",
    "outcome": "success",
    "detail": {"changed": {"location": {"from": "Rack 4", "to": "Rack 7"}}},
}


def test_key_order_does_not_matter():
    shuffled = dict(reversed(list(BASE.items())))
    assert canonical_json(BASE) == canonical_json(shuffled)


def test_nested_key_order_does_not_matter():
    """JSONB does not preserve object key order, so neither may the hash."""
    other = dict(BASE)
    other["detail"] = {"changed": {"location": {"to": "Rack 7", "from": "Rack 4"}}}
    assert canonical_json(BASE) == canonical_json(other)


def test_equivalent_timezones_hash_identically():
    """asyncpg may hand back a datetime in a different but equal zone."""
    other = dict(BASE)
    other["occurred_at"] = BASE["occurred_at"].astimezone(
        timezone(timedelta(hours=5, minutes=30))
    )
    assert canonical_json(BASE) == canonical_json(other)


def test_naive_datetime_is_treated_as_utc():
    other = dict(BASE)
    other["occurred_at"] = BASE["occurred_at"].replace(tzinfo=None)
    assert canonical_json(BASE) == canonical_json(other)


def test_any_content_change_changes_the_hash():
    base_hash = row_hash(GENESIS_HASH, BASE)
    for field in ("actor_name", "action", "outcome", "object_id", "source_ip"):
        altered = dict(BASE)
        altered[field] = "tampered"
        assert row_hash(GENESIS_HASH, altered) != base_hash, field

    altered = dict(BASE)
    altered["detail"] = {"changed": {"location": {"from": "Rack 4", "to": "Rack 9"}}}
    assert row_hash(GENESIS_HASH, altered) != base_hash

    altered = dict(BASE)
    altered["seq"] = 2
    assert row_hash(GENESIS_HASH, altered) != base_hash, (
        "seq must be covered, or rows can be renumbered"
    )


def test_the_predecessor_is_part_of_the_hash():
    a = row_hash(GENESIS_HASH, BASE)
    b = row_hash("f" * 64, BASE)
    assert a != b


def test_hash_is_stable_across_runs():
    """A literal, so an accidental change to the format fails loudly here
    rather than silently invalidating rows written months ago."""
    assert row_hash(GENESIS_HASH, BASE) == (
        "9479c959090b788b7409baf4642c7063568270ca35825020746a31fb3fa15965"
    )


def test_nan_is_refused():
    """A NaN would serialise as invalid JSON and break every later verify."""
    bad = dict(BASE)
    bad["detail"] = {"threshold": float("nan")}
    with pytest.raises(ValueError):
        canonical_json(bad)
