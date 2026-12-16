"""K1: the alarm contract.

Every source of alarms -- thresholds, syslog, availability, the legacy
alert rules, later SNMP traps -- describes a problem as an `AlarmEvent` and
hands it to `raise_alarm()`; when the problem goes away it calls
`clear_alarm()` with the same `dedup_key`. What happens in between
(maintenance windows, suppression rules, de-duplication, hold times,
parent-child correlation, flood control) is the pipeline's business
(app/alarms/pipeline.py), so a source never has to know about any of it.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Mapping


class Severity(StrEnum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    WARNING = "warning"
    # Not an alarm: a level for events (syslog notice/info) that are shown
    # but never raised.
    INFO = "info"

    @property
    def rank(self) -> int:
        return _RANK[self]

    @property
    def is_alarm(self) -> bool:
        return self is not Severity.INFO

    @property
    def label(self) -> str:
        return self.value.title()

    @property
    def tone(self) -> str:
        """The UI colour family (components/ui/SeverityBadge.jsx)."""
        return _TONE[self]

    @classmethod
    def parse(cls, value: Any, default: "Severity | None" = None) -> "Severity":
        """A Severity from today's text, legacy spellings and syslog names.

        `error`/`err` -> MAJOR (decision 10). Unknown text gives `default`,
        or raises ValueError if there is none.
        """
        if isinstance(value, Severity):
            return value
        key = str(value or "").strip().lower()
        if key in _ALIASES:
            return _ALIASES[key]
        if default is not None:
            return default
        raise ValueError(f"Unknown severity {value!r}")

    @classmethod
    def from_syslog(cls, severity_num: int) -> "Severity | None":
        """RFC 5424 0..7 to an alarm severity, or None for "not an alarm".

        emerg/alert/crit -> Critical, err -> Major; warning stays a
        non-alarm as before; notice/info/debug -> None (Info, not raised).
        """
        if severity_num <= 2:
            return cls.CRITICAL
        if severity_num == 3:
            return cls.MAJOR
        return None


_RANK = {Severity.CRITICAL: 4, Severity.MAJOR: 3, Severity.MINOR: 2,
         Severity.WARNING: 1, Severity.INFO: 0}
_TONE = {Severity.CRITICAL: "critical", Severity.MAJOR: "major", Severity.MINOR: "minor",
         Severity.WARNING: "warning", Severity.INFO: "info"}
_ALIASES = {
    **{s.value: s for s in Severity},
    "crit": Severity.CRITICAL, "emerg": Severity.CRITICAL, "emergency": Severity.CRITICAL,
    "alert": Severity.CRITICAL, "fatal": Severity.CRITICAL,
    "error": Severity.MAJOR, "err": Severity.MAJOR, "high": Severity.MAJOR,
    "medium": Severity.MINOR,
    "warn": Severity.WARNING, "low": Severity.WARNING,
    "notice": Severity.INFO, "informational": Severity.INFO, "debug": Severity.INFO,
}

# The four alarm levels, most severe first.
ALARM_SEVERITIES = (Severity.CRITICAL, Severity.MAJOR, Severity.MINOR, Severity.WARNING)
SEVERITY_VALUES = tuple(s.value for s in Severity)

SOURCES = ("threshold", "syslog", "availability", "rule", "flood", "trap", "sla", "link", "engine", "baseline", "event")


def label_hash(labels: Mapping[str, Any] | None) -> str:
    """The same hash the collectors stamp on metric rows (snmp_helpers._m)."""
    if not labels:
        return ""
    return hashlib.md5(json.dumps(dict(labels), sort_keys=True).encode()).hexdigest()[:16]


def make_dedup_key(source: str, device_id: int | None, rule_ref: str,
                   labels: Mapping[str, Any] | None = None) -> str:
    key = f"{source}:{device_id if device_id is not None else '-'}:{rule_ref}:{label_hash(labels)}"
    if len(key) > 200:
        key = key[:183] + ":" + hashlib.sha1(key.encode()).hexdigest()[:16]
    return key


@dataclass(frozen=True)
class AlarmEvent:
    """One report of a problem. Frozen: the pipeline may hold it for a while."""
    source: str
    device_id: int | None
    severity: Severity
    message: str
    at: datetime
    # What raised it: "threshold:cpu_utilization", "alert_rule:3", "syslog", ...
    rule_ref: str = ""
    # The object, e.g. {"interface": "Gi0/1"}; {} for the device itself.
    labels: Mapping[str, Any] = field(default_factory=dict)
    metric_name: str | None = None
    value: float | None = None
    # Derived from source, device, rule_ref and labels when not given.
    dedup_key: str = ""

    def __post_init__(self):
        object.__setattr__(self, "severity", Severity.parse(self.severity))
        if not self.dedup_key:
            object.__setattr__(self, "dedup_key", make_dedup_key(
                self.source, self.device_id, self.rule_ref, self.labels))

    def to_dict(self) -> dict:
        return {
            "source": self.source, "device_id": self.device_id, "severity": self.severity.value,
            "message": self.message, "at": self.at.isoformat(), "rule_ref": self.rule_ref,
            "labels": dict(self.labels), "metric_name": self.metric_name, "value": self.value,
            "dedup_key": self.dedup_key,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "AlarmEvent":
        return cls(
            source=d["source"], device_id=d.get("device_id"), severity=Severity.parse(d["severity"]),
            message=d["message"], at=datetime.fromisoformat(d["at"]), rule_ref=d.get("rule_ref", ""),
            labels=d.get("labels") or {}, metric_name=d.get("metric_name"), value=d.get("value"),
            dedup_key=d.get("dedup_key", ""),
        )


async def raise_alarm(event: AlarmEvent, *, session=None, redis=None):
    """Report that a problem exists. Returns the pipeline's `Outcome`.

    Safe to call on every poll: a repeat of an open problem is counted on
    its row, never added as a second row.
    """
    from app.alarms.pipeline import get_pipeline
    return await get_pipeline().raise_(event, session=session, redis=redis)


async def clear_alarm(dedup_key: str, at: datetime, message: str | None = None, *,
                      reason: str = "condition", session=None, redis=None):
    """Report that a problem has gone away. A no-op if nothing is open."""
    from app.alarms.pipeline import get_pipeline
    return await get_pipeline().clear(dedup_key, at, message=message, reason=reason,
                                      session=session, redis=redis)
