"""The exact bytes that get hashed.

Pinned in its own module because the canonical form is a wire format, not an
implementation detail. Change the field list, the ordering, the separators or
the timestamp precision and every row already written stops verifying. If this
file ever has to change, it needs a chain-version column and a verifier that
knows which rule applied to which range -- not an edit.
"""
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal

GENESIS_HASH = "0" * 64

# Order here is irrelevant to the output (sort_keys=True), but membership is
# load-bearing: every column that carries meaning must be covered, or it can
# be altered without breaking the chain. prev_hash/row_hash are excluded
# because they are the chain itself.
CANONICAL_FIELDS = (
    "seq",
    "occurred_at",
    "actor_type",
    "actor_id",
    "actor_name",
    "source_ip",
    "user_agent",
    "action",
    "object_type",
    "object_id",
    "object_label",
    "outcome",
    "detail",
)


def _normalise(value):
    """Collapse every representation of a value to one spelling.

    The same row hashed in Python before insertion and hashed again after
    being read back from PostgreSQL must produce identical bytes. asyncpg
    hands back tz-aware datetimes and Decimals where the caller passed
    timezone.utc datetimes and floats, so both are forced into one form.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        # Microseconds, which is PostgreSQL's full timestamptz resolution --
        # anything finer would survive hashing but not the round trip.
        return value.astimezone(timezone.utc).isoformat(timespec="microseconds")
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _normalise(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalise(v) for v in value]
    return value


def canonical_json(payload: dict) -> str:
    body = {field: _normalise(payload.get(field)) for field in CANONICAL_FIELDS}
    return json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def row_hash(prev_hash: str, payload: dict) -> str:
    """SHA-256 over the previous link plus this row's canonical bytes."""
    material = (prev_hash + canonical_json(payload)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()
