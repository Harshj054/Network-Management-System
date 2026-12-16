"""Thresholds as plain data: which profile applies, what state a value puts
an object in, and the text of the alarm. No database, no clock, so the
engine, the API's "effective" view and the preview share one definition.

Precedence (the most specific binding replaces the others entirely; levels
are never merged):

    device · target        (an exact interface or mount name)
    device
    branch                 nearest first, then its parents
    group
    critical               devices marked critical
    global
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from app.alarms.catalog import CATALOG
from app.alarms.contract import Severity
from app.collection.policy import DeviceScope


@dataclass(frozen=True)
class Level:
    severity: str
    set: float
    reset: float

    @property
    def rank(self) -> int:
        return Severity.parse(self.severity).rank


@dataclass(frozen=True)
class ProfileDef:
    id: int
    name: str
    metric: str
    polarity: str = "rising"
    levels: tuple[Level, ...] = ()      # most severe first
    set_message: str | None = None
    reset_message: str | None = None
    enabled: bool = True

    @classmethod
    def from_row(cls, p) -> "ProfileDef":
        levels = tuple(sorted((Level(l.severity, l.set_value, l.reset_value) for l in p.levels),
                              key=lambda l: -l.rank))
        return cls(id=p.id, name=p.name, metric=p.metric_name, polarity=p.polarity,
                   levels=levels, set_message=p.set_message, reset_message=p.reset_message,
                   enabled=bool(p.enabled))

    def level(self, severity: str | None) -> Level | None:
        return next((l for l in self.levels if l.severity == severity), None)


@dataclass(frozen=True)
class BindingDef:
    id: int
    profile_id: int | None
    scope_type: str
    scope_id: int | None
    target: str | None
    metric: str
    mode: str = "apply"

    @classmethod
    def from_row(cls, b) -> "BindingDef":
        return cls(id=b.id, profile_id=b.profile_id, scope_type=b.scope_type,
                   scope_id=b.scope_id, target=b.target, metric=b.metric_name, mode=b.mode)


@dataclass
class ThresholdIndex:
    bindings: dict[tuple, BindingDef] = field(default_factory=dict)
    profiles: dict[int, ProfileDef] = field(default_factory=dict)

    @classmethod
    def build(cls, bindings, profiles) -> "ThresholdIndex":
        idx = cls(profiles={p.id: p for p in profiles})
        for b in bindings:
            idx.bindings[(b.metric, b.scope_type, b.scope_id, b.target)] = b
        return idx

    @property
    def metrics(self) -> set[str]:
        return {k[0] for k in self.bindings}


@dataclass(frozen=True)
class Effective:
    profile: ProfileDef | None
    binding: BindingDef | None
    # Why nothing alarms: "disabled" (a Don't-alarm binding), "profile_off"
    # (the profile is switched off), "none" (no binding anywhere).
    off_reason: str | None = None

    @property
    def active(self) -> bool:
        return self.profile is not None and self.off_reason is None


def _levels(scope: DeviceScope, metric: str, target: str | None):
    if target is not None:
        yield (metric, "device", scope.device_id, target)
    yield (metric, "device", scope.device_id, None)
    for b in scope.branch_chain:
        yield (metric, "branch", b, None)
    if scope.group_id is not None:
        yield (metric, "group", scope.group_id, None)
    if scope.is_critical:
        yield (metric, "critical", None, None)
    yield (metric, "global", None, None)


def resolve(index: ThresholdIndex, scope: DeviceScope, metric: str,
            target: str | None = None) -> Effective:
    for key in _levels(scope, metric, target):
        b = index.bindings.get(key)
        if b is None:
            continue
        if b.mode == "disable":
            return Effective(None, b, "disabled")
        profile = index.profiles.get(b.profile_id)
        if profile is None:
            continue
        if not profile.enabled:
            return Effective(profile, b, "profile_off")
        return Effective(profile, b)
    return Effective(None, None, "none")


# ── Validation ──────────────────────────────────────────────────────────────

def validate_levels(polarity: str, levels) -> list[str]:
    """Problems with a level set, as sentences for a 422. Empty when fine."""
    errors: list[str] = []
    seen = set()
    for l in levels:
        sev = l.severity
        if sev in seen:
            errors.append(f"{sev.title()} is listed twice")
        seen.add(sev)
        if not (math.isfinite(l.set) and math.isfinite(l.reset)):
            errors.append(f"{sev.title()}: set and reset must be numbers")
            continue
        if polarity == "rising" and l.reset > l.set:
            errors.append(f"{sev.title()}: the reset point ({l.reset:g}) must not be above "
                          f"the set point ({l.set:g}) for a rising threshold")
        if polarity == "falling" and l.reset < l.set:
            errors.append(f"{sev.title()}: the reset point ({l.reset:g}) must not be below "
                          f"the set point ({l.set:g}) for a falling threshold")
    ordered = sorted(levels, key=lambda l: -Severity.parse(l.severity).rank)
    for hi, lo in zip(ordered, ordered[1:]):
        if polarity == "rising" and hi.set <= lo.set:
            errors.append(f"{hi.severity.title()} must be set above {lo.severity.title()} "
                          f"({hi.set:g} ≤ {lo.set:g})")
        if polarity == "falling" and hi.set >= lo.set:
            errors.append(f"{hi.severity.title()} must be set below {lo.severity.title()} "
                          f"({hi.set:g} ≥ {lo.set:g})")
    if not levels:
        errors.append("Add at least one level")
    return errors


# ── The state machine ──────────────────────────────────────────────────────

def _past(polarity: str, value: float, point: float) -> bool:
    """`value` is at or beyond `point` in the alarming direction."""
    return value >= point if polarity == "rising" else value <= point


def next_state(profile: ProfileDef, current: str | None, value: float) -> str | None:
    """The severity an object should be at after this sample, or None.

    Escalates at once to the most severe level whose set point is reached.
    Stays at the current level until the value is back past that level's
    reset point (hysteresis), then lands on the most severe lower level it
    is still within the reset of, or clears.
    """
    if value is None or not math.isfinite(value):
        return current
    pol = profile.polarity
    target = next((l for l in profile.levels if _past(pol, value, l.set)), None)
    cur = profile.level(current)
    if cur is None:
        return target.severity if target else None
    if target is not None and target.rank > cur.rank:
        return target.severity
    if _past(pol, value, cur.reset):
        return cur.severity
    lower = next((l for l in profile.levels
                  if l.rank < cur.rank and _past(pol, value, l.reset)), None)
    if lower is not None:
        return lower.severity
    return None


# ── Messages ────────────────────────────────────────────────────────────────

PLACEHOLDERS = ("device", "ip", "interface", "mount", "metric", "value", "unit", "set",
                "reset", "severity", "group", "location")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def render(template: str, values: dict) -> str:
    """Substitute known `{name}` placeholders only.

    Not str.format: a template can't reach attributes (`{0.__class__}`) or
    indexes, and an unknown name is left as it was written.
    """
    def sub(m):
        name = m.group(1)
        if name in PLACEHOLDERS and name in values and values[name] is not None:
            return str(values[name])
        return m.group(0)
    return re.sub(r"\s{2,}", " ", _PLACEHOLDER.sub(sub, template)).strip()


_BITS = ((1e9, " Gbit/s"), (1e6, " Mbit/s"), (1e3, " kbit/s"))


def _num(v: float) -> str:
    if v is None:
        return ""
    if abs(v) >= 100:
        return f"{v:,.0f}"
    return f"{v:.1f}".rstrip("0").rstrip(".") if abs(v) >= 1 else f"{v:.2f}".rstrip("0").rstrip(".") or "0"


def scaled(metric: str, value: float | None, *others: float | None) -> tuple[list[str], str]:
    """Numbers and a unit suffix that read well together: "82" "%", or
    "1.2" " Gbit/s" with every number on the same scale."""
    unit = CATALOG[metric].unit if metric in CATALOG else ""
    nums = [value, *others]
    if unit == "bit/s":
        top = max((abs(n) for n in nums if n is not None), default=0)
        for factor, suffix in _BITS:
            if top >= factor:
                return [_num(n / factor) if n is not None else "" for n in nums], suffix
        return [_num(n) for n in nums], " bit/s"
    suffix = "%" if unit == "%" else (f" {unit}" if unit else "")
    return [_num(n) if n is not None else "" for n in nums], suffix


def message_values(*, metric: str, value: float | None, level: Level | None, severity: str | None,
                   device: str, ip: str | None, labels: dict, group: str | None = None,
                   location: str | None = None) -> dict:
    (v, s, r), unit = scaled(metric, value, level.set if level else None,
                             level.reset if level else None)
    return {
        "device": device, "ip": ip or "", "interface": labels.get("interface") or "",
        "mount": labels.get("mount") or "", "metric": CATALOG[metric].label if metric in CATALOG else metric,
        "value": v, "unit": unit, "set": s, "reset": r,
        "severity": (severity or "").title(), "group": group or "", "location": location or "",
    }


def _object(labels: dict) -> str:
    for key in ("interface", "mount"):
        if labels.get(key):
            return f" {labels[key]}"
    if labels.get("core") is not None:
        return f" core {labels['core']}"
    return ""


def set_message(profile: ProfileDef, severity: str, values: dict, labels: dict) -> str:
    if profile.set_message:
        return render(profile.set_message, values)
    cmp = "≥" if profile.polarity == "rising" else "≤"
    return (f"{values['metric']} on {values['device']}{_object(labels)} is "
            f"{values['value']}{values['unit']} ({cmp} {values['set']}{values['unit']}, "
            f"{severity})")


def reset_message(profile: ProfileDef, values: dict, labels: dict) -> str:
    if profile.reset_message:
        return render(profile.reset_message, values)
    cmp = "<" if profile.polarity == "rising" else ">"
    tail = f" ({cmp} {values['reset']}{values['unit']})" if values.get("reset") else ""
    return (f"{values['metric']} on {values['device']}{_object(labels)} back to "
            f"{values['value']}{values['unit']}{tail}")
