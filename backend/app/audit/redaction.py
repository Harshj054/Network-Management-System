"""What may be written into an audit row, and what may never be.

`detail` is built from a per-model allowlist rather than by dumping the row.
That direction matters: with a denylist, a column added later is recorded by
default, and the first person to add `api_key` to Credential turns the audit
table into a plaintext secret store that is immutable by design and retained
indefinitely by policy. With an allowlist, a new column is invisible until
someone decides it is safe.

`credentials` is the highest-value target in this schema, so secret-bearing
fields are declared explicitly and reduced to a marker -- not masked, not
truncated, not hashed. "<changed>" is the entire record of the new value, and
no length or prefix is kept, because a length leaks and a prefix leaks more.
"""
from dataclasses import dataclass, field
from datetime import date, datetime

MARK_SET = "<set>"
MARK_CHANGED = "<changed>"
MARK_CLEARED = "<cleared>"
MARK_REDACTED = "<redacted>"

# Belt and braces over the allowlist: any key whose name looks like a secret
# is stripped no matter which path built the dict, including the explicit
# record() calls that bypass the model registry entirely.
SECRET_KEY_HINTS = (
    "password", "passwd", "secret", "token", "community", "private_key",
    "privkey", "passphrase", "credential_value", "ssh_pass", "api_key",
    "authorization", "fernet", "hashed",
)

# A single value longer than this is cut. Audit rows are kept forever, and a
# 2 MB config blob pasted into `detail` would be kept forever too.
MAX_VALUE_CHARS = 500


@dataclass(frozen=True)
class ModelAudit:
    """How one ORM class maps onto audit rows."""

    object_type: str
    # Values recorded in full.
    fields: tuple[str, ...] = ()
    # Values never recorded; presence and change are recorded instead.
    secret_fields: tuple[str, ...] = ()
    # Attributes tried in order to build the human-readable label.
    label_fields: tuple[str, ...] = ()
    # Relationship collections whose membership changes are recorded as
    # attached/detached id lists, e.g. Device.credentials.
    collection_fields: tuple[str, ...] = ()
    # Which operations produce an event.
    operations: frozenset[str] = field(
        default_factory=lambda: frozenset({"create", "update", "delete"})
    )
    # Which kinds of actor produce an event. The default records every
    # actor, including the workers -- a poller that renames a device has
    # changed the inventory and should say so. Narrowing this to {"user"}
    # marks a table whose machine writes are telemetry rather than acts.
    actor_types: frozenset[str] = field(
        default_factory=lambda: frozenset({"user", "system", "anonymous"})
    )


def _looks_secret(key: str) -> bool:
    low = str(key).lower()
    return any(hint in low for hint in SECRET_KEY_HINTS)


def scrub(value, _depth: int = 0):
    """Recursively drop secret-looking keys and bound value sizes."""
    if _depth > 6:
        return "<nested>"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _looks_secret(k):
                out[str(k)] = MARK_REDACTED
            else:
                out[str(k)] = scrub(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [scrub(v, _depth + 1) for v in value[:200]]
    if isinstance(value, (datetime, date)):
        # JSONB has no date type and SQLAlchemy's serialiser would raise on a
        # datetime, so the conversion happens here rather than at insert time
        # -- and it has to be isoformat(), because the hash is computed over
        # this exact string on the way in and on the way back out.
        return value.isoformat()
    if isinstance(value, str) and len(value) > MAX_VALUE_CHARS:
        return value[:MAX_VALUE_CHARS] + f"…(+{len(value) - MAX_VALUE_CHARS} chars)"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, str):
        return value
    return str(value)[:MAX_VALUE_CHARS]


def secret_transition(old, new) -> str | None:
    """Describe a change to a secret without describing the secret.

    Returns None when nothing changed, so an unrelated edit to a credential's
    name does not produce a row implying the password was touched.
    """
    if old == new:
        return None
    if not old and new:
        return MARK_SET
    if old and not new:
        return MARK_CLEARED
    return MARK_CHANGED
