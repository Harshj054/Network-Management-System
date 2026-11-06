"""Check definitions, and the version stamp that makes runs comparable.

A check is a small async function that reads a pre-loaded snapshot and
returns findings. It never queries the database itself: the snapshot is
built once per run, so adding a check costs nothing per device and a run
over a thousand devices stays a handful of queries rather than a thousand.
"""
import hashlib
import json
from dataclasses import dataclass, field
from typing import Awaitable, Callable

SEVERITIES = ("critical", "high", "medium", "low", "info")
STATUSES = ("pass", "fail", "warn", "error", "skip")

# Ranking for "worst first" ordering.
SEVERITY_ORDER = {s: i for i, s in enumerate(SEVERITIES)}


@dataclass
class Finding:
    """One verdict. `status` defaults to fail because checks return the
    exceptions, not the normal case -- a check that finds nothing returns an
    empty list and the runner records the pass."""

    status: str = "fail"
    object_type: str | None = None
    object_id: str | int | None = None
    object_label: str | None = None
    observed: dict = field(default_factory=dict)
    message: str | None = None
    # Lets one check report at two severities, e.g. 30 days warn / 90 fail.
    severity: str | None = None
    # Filled in by the runner when a waiver matches. Not set by checks: a
    # check decides what is true, not what has been accepted.
    waiver: object | None = None


@dataclass(frozen=True)
class CheckSpec:
    id: str
    title: str
    severity: str
    scope: str                      # device | credential | user | estate
    expected: str                   # the policy, in words, for the report
    rationale: str                  # why it matters, for the person reading it
    tags: tuple[str, ...] = ()
    fn: Callable[..., Awaitable[list[Finding]]] | None = None

    def signature(self) -> dict:
        return {
            "id": self.id, "title": self.title, "severity": self.severity,
            "scope": self.scope, "expected": self.expected,
            "tags": list(self.tags),
        }


REGISTRY: dict[str, CheckSpec] = {}


def check(*, id: str, title: str, severity: str, scope: str, expected: str,
          rationale: str, tags: tuple[str, ...] = ()):
    """Register a check. Raises on a duplicate id, because two checks sharing
    an id would silently overwrite each other and the report would be short
    by one with nothing to indicate it."""
    if severity not in SEVERITIES:
        raise ValueError(f"{id}: unknown severity {severity!r}")

    def wrap(fn):
        if id in REGISTRY:
            raise ValueError(f"duplicate check id {id!r}")
        REGISTRY[id] = CheckSpec(
            id=id, title=title, severity=severity, scope=scope,
            expected=expected, rationale=rationale, tags=tags, fn=fn,
        )
        return fn

    return wrap


def load_checks() -> dict[str, CheckSpec]:
    """Import the check modules, which register themselves on import."""
    from app.compliance.checks import (  # noqa: F401
        access, inventory, monitoring, operations, software,
    )
    return REGISTRY


def checks_version(policy: dict) -> str:
    """A stamp over the registry *and* the policy.

    Both matter. The same code with a tightened threshold measures something
    different, and without the policy in the hash a stricter rule would look
    like the estate degrading between two "comparable" runs.
    """
    load_checks()
    payload = {
        "checks": [REGISTRY[k].signature() for k in sorted(REGISTRY)],
        "policy": policy,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]
