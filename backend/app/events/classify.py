"""Normalising and classifying third-party events (Task 4.3, RFP #15, #11).

Every event gets a four-level severity (plus info) and an operational
category. Classification rules, first match by priority, can override both
and decide what happens: raise an alarm, only record it, or drop it as noise.
With no matching rule an event at warning or above raises an alarm and
anything lower is only recorded.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.alarms.contract import Severity
from app.alarms.suppression import compile_pattern
from app.events import jsonpath
from app.models.event import CATEGORIES

DEFAULT_MAPPING = {
    "message": ["$.message", "$.summary", "$.title", "$.description", "$.msg"],
    "severity": ["$.severity", "$.level", "$.priority"],
    "host": ["$.host", "$.hostname", "$.device", "$.node"],
    "ip": ["$.ip", "$.ip_address", "$.address"],
    "device_id": ["$.device_id"],
    "external_id": ["$.id", "$.event_id", "$.eventid"],
    "key": ["$.key", "$.dedup_key", "$.fingerprint"],
    "status": ["$.status", "$.state"],
    "occurred_at": ["$.timestamp", "$.time", "$.occurred_at", "$.clock"],
    "category": ["$.category"],
}
MAPPING_FIELDS = tuple(DEFAULT_MAPPING)

# Words third-party tools use, beyond what Severity.parse knows.
_EXTRA_SEVERITY = {
    "disaster": Severity.CRITICAL, "fatal": Severity.CRITICAL, "emergency": Severity.CRITICAL,
    "high": Severity.MAJOR, "severe": Severity.MAJOR, "average": Severity.MINOR,
    "medium": Severity.MINOR, "moderate": Severity.MINOR, "low": Severity.WARNING,
    "informational": Severity.INFO, "information": Severity.INFO, "ok": Severity.INFO,
    "clear": Severity.INFO, "normal": Severity.INFO, "debug": Severity.INFO,
    "not classified": Severity.INFO, "unknown": Severity.WARNING,
    # Zabbix-style numbers
    "5": Severity.CRITICAL, "4": Severity.MAJOR, "3": Severity.MINOR, "2": Severity.WARNING,
    "1": Severity.INFO, "0": Severity.INFO,
}
RESOLVED_WORDS = {"resolved", "ok", "clear", "cleared", "recovery", "recovered", "closed",
                  "normal", "up", "fixed", "0"}

# Keyword guesses for the category when neither the payload nor a rule says.
_CATEGORY_WORDS = [
    ("security", ("auth", "login fail", "failed password", "intrusion", "attack", "malware",
                  "virus", "brute", "unauthor", "denied", "firewall", "ids ", "ips ",
                  "vulnerab", "certificate", "breach", "suspicious")),
    ("availability", ("down", "unreachable", "unavailable", "offline", "outage",
                      "no response", "timeout", "not responding", "link fail", "heartbeat")),
    ("capacity", ("disk", "storage", "capacity", "quota", "full", "space", "inode",
                  "license")),
    ("performance", ("cpu", "latency", "slow", "utiliz", "utilis", "memory", "load", "jitter",
                     "packet loss", "response time", "queue")),
    ("configuration", ("config", "changed", "change ", "firmware", "upgrade", "commit")),
]


def parse_severity(raw: Any) -> Severity:
    if raw is None:
        return Severity.WARNING
    s = str(raw).strip().lower()
    if s in _EXTRA_SEVERITY:
        return _EXTRA_SEVERITY[s]
    return Severity.parse(s, Severity.WARNING)


def guess_category(message: str) -> str:
    m = (message or "").lower()
    for cat, words in _CATEGORY_WORDS:
        if any(w in m for w in words):
            return cat
    return "other"


def _time(v: Any) -> datetime | None:
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
            n = float(v)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc)
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


@dataclass
class Normalised:
    message: str
    raw_severity: str | None
    severity: Severity
    host: str | None
    ip: str | None
    device_id: int | None
    external_id: str | None
    key: str | None
    status: str
    occurred_at: datetime | None
    category: str | None
    payload: dict = field(default_factory=dict)


def validate_mapping(mapping: Any) -> dict:
    if mapping in (None, ""):
        return {}
    if not isinstance(mapping, dict):
        raise ValueError("mapping must be an object")
    out = {}
    for k, v in mapping.items():
        if k not in MAPPING_FIELDS:
            raise ValueError(f"unknown mapping field {k!r}")
        paths = v if isinstance(v, list) else [v]
        for p in paths:
            if isinstance(p, str) and p.startswith("$"):
                jsonpath.parse(p)
        out[k] = v
    return out


def normalise(item: Any, mapping: dict | None) -> Normalised:
    if not isinstance(item, dict):
        item = {"message": str(item)}
    m = {**DEFAULT_MAPPING, **(mapping or {})}

    def get(name):
        return jsonpath.first(item, m.get(name))
    message = get("message")
    if message is None:
        message = json.dumps(item, sort_keys=True, default=str)[:500]
    raw_sev = get("severity")
    status_raw = get("status")
    status = ("resolved" if status_raw is not None
              and str(status_raw).strip().lower() in RESOLVED_WORDS else "problem")
    dev = get("device_id")
    try:
        dev = int(dev) if dev is not None else None
    except (TypeError, ValueError):
        dev = None
    cat = get("category")
    cat = str(cat).lower() if cat is not None and str(cat).lower() in CATEGORIES else None
    ext = get("external_id")
    key = get("key")
    return Normalised(
        message=str(message)[:4000], raw_severity=None if raw_sev is None else str(raw_sev)[:30],
        severity=parse_severity(raw_sev), host=None if get("host") is None else str(get("host"))[:255],
        ip=None if get("ip") is None else str(get("ip"))[:45], device_id=dev,
        external_id=None if ext is None else str(ext)[:200],
        key=None if key is None else str(key)[:200], status=status,
        occurred_at=_time(get("occurred_at")), category=cat, payload=item)


def fingerprint(n: Normalised) -> str:
    """What makes two reports the same problem, for folding and clearing."""
    if n.key:
        return n.key
    if n.external_id:
        return n.external_id
    return hashlib.sha1(f"{n.host}|{n.ip}|{n.message}".encode()).hexdigest()[:20]


@dataclass
class RuleDef:
    id: int
    name: str
    source_id: int | None
    match_severities: frozenset | None
    message_re: Any
    host_re: Any
    match_fields: dict
    action: str
    set_severity: str | None
    set_category: str | None

    @classmethod
    def of(cls, r) -> "RuleDef":
        return cls(id=r.id, name=r.name, source_id=r.source_id,
                   match_severities=frozenset(s.lower() for s in r.match_severities)
                   if r.match_severities else None,
                   message_re=compile_pattern(r.message_regex),
                   host_re=compile_pattern(r.host_regex), match_fields=r.match_fields or {},
                   action=r.action, set_severity=r.set_severity, set_category=r.set_category)

    def matches(self, source_id: int | None, n: Normalised) -> bool:
        if self.source_id is not None and self.source_id != source_id:
            return False
        if self.match_severities is not None and not (
                (n.raw_severity or "").lower() in self.match_severities
                or n.severity.value in self.match_severities):
            return False
        if self.message_re is not None and not self.message_re.search(n.message or ""):
            return False
        if self.host_re is not None and not self.host_re.search(f"{n.host or ''} {n.ip or ''}"):
            return False
        for path, want in self.match_fields.items():
            got = jsonpath.first(n.payload, path if path.startswith("$") else f"$.{path}")
            if got is None or not fnmatch.fnmatch(str(got).lower(), str(want).lower()):
                return False
        return True


@dataclass
class Verdict:
    severity: Severity
    category: str
    action: str            # alarm | store | drop
    rule_id: int | None


def classify(n: Normalised, rules: list[RuleDef], source_id: int | None,
             default_category: str | None = None) -> Verdict:
    for r in rules:
        if r.matches(source_id, n):
            sev = Severity.parse(r.set_severity) if r.set_severity else n.severity
            cat = r.set_category or n.category or default_category or guess_category(n.message)
            return Verdict(sev, cat, r.action, r.id)
    cat = n.category or default_category or guess_category(n.message)
    return Verdict(n.severity, cat, "alarm" if n.severity.is_alarm else "store", None)
