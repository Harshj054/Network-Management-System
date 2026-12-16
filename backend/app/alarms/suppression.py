"""Suppression rules: matching an alarm against admin-written filters.

Patterns are RE2 (google-re2): linear-time, so a pathological pattern
cannot stall the pipeline, which is what "evaluated with a timeout" asks
for (decision 15) without a timer. Compiled once, at save time and when the
rules are loaded. If the RE2 module is missing, patterns are refused rather
than run on Python's backtracking engine.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.collection.policy import DeviceScope

MAX_PATTERN = 200

try:  # pragma: no cover - import guard
    import re2 as _re2
except Exception:  # pragma: no cover
    _re2 = None


def compile_pattern(pattern: str | None):
    """A compiled RE2 pattern, or None for no pattern. ValueError if invalid."""
    if pattern is None or pattern == "":
        return None
    if len(pattern) > MAX_PATTERN:
        raise ValueError(f"The message pattern is longer than {MAX_PATTERN} characters")
    if _re2 is None:
        raise ValueError("Message patterns are not available on this server (RE2 is not installed)")
    try:
        return _re2.compile(pattern)
    except Exception as e:
        raise ValueError(f"The message pattern is not valid: {e}") from None


@dataclass(frozen=True)
class RuleDef:
    id: int
    name: str
    scope_type: str = "all"
    scope_id: int | None = None
    severities: frozenset[str] | None = None
    sources: frozenset[str] | None = None
    metric_names: frozenset[str] | None = None
    pattern: object | None = None       # compiled RE2
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    action: str = "suppress"
    enabled: bool = True

    @classmethod
    def from_row(cls, r) -> "RuleDef":
        def fs(v):
            return frozenset(v) if v else None
        try:
            pattern = compile_pattern(r.message_regex)
        except ValueError:
            # A pattern that no longer compiles (saved before a library
            # change) matches nothing rather than everything.
            pattern = _NEVER
        return cls(id=r.id, name=r.name, scope_type=r.scope_type, scope_id=r.scope_id,
                   severities=fs(r.severities), sources=fs(r.sources),
                   metric_names=fs(r.metric_names), pattern=pattern,
                   starts_at=r.starts_at, ends_at=r.ends_at, action=r.action,
                   enabled=bool(r.enabled))

    def in_force(self, at: datetime) -> bool:
        if not self.enabled:
            return False
        if self.starts_at is not None and at < self.starts_at:
            return False
        return self.ends_at is None or at < self.ends_at

    def in_scope(self, device_id: int | None, scope: DeviceScope | None) -> bool:
        if self.scope_type == "all":
            return True
        if device_id is None:
            return False
        if self.scope_type == "device":
            return device_id == self.scope_id
        if scope is None:
            return False
        if self.scope_type == "group":
            return scope.group_id == self.scope_id
        if self.scope_type == "branch":
            return self.scope_id in scope.branch_chain
        return False

    def matches(self, *, device_id, severity: str, source: str, metric_name: str | None,
                message: str, at: datetime, scope: DeviceScope | None) -> bool:
        if not self.in_force(at) or not self.in_scope(device_id, scope):
            return False
        if self.severities is not None and severity not in self.severities:
            return False
        if self.sources is not None and source not in self.sources:
            return False
        if self.metric_names is not None and (metric_name or "") not in self.metric_names:
            return False
        if self.pattern is _NEVER:
            return False
        if self.pattern is not None and not self.pattern.search(message or ""):
            return False
        return True


class _Never:
    pass


_NEVER = _Never()


def first_match(rules, **kw) -> RuleDef | None:
    for rule in rules:
        if rule.matches(**kw):
            return rule
    return None
