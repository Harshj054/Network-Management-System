"""The versioned rule condition, device filters and message templates (Task 4.1).

Condition, version 1 — one of two kinds:

    {"version": 1, "kind": "metric", "metric": "cpu_utilization",
     "objects": {"interface": "Gi0/*"},          # optional label globs
     "aggregate": "avg", "window_s": 300,         # min | max | avg | last
     "op": ">", "value": 90,
     "combine": "each"}                           # each | sum | avg | min | max

    {"version": 1, "kind": "alarm", "sources": ["threshold"],
     "metrics": ["cpu_utilization"], "min_severity": "major",
     "op": ">=", "value": 1}                      # count of matching open alarms

`combine` other than "each" folds every object in scope into one figure,
which is what an aggregation link (several circuits as one pipe) needs.
"""
from __future__ import annotations

import fnmatch
import ipaddress
import operator
import re
from typing import Any

from app.alarms.contract import Severity

VERSION = 1
OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le,
       "==": operator.eq, "!=": operator.ne}
AGGREGATES = ("min", "max", "avg", "last")
COMBINES = ("each", "sum", "avg", "min", "max")
# RFP #12 (g): three levels, mapped onto the four-level set.
SEVERITY_MAP = {"error": Severity.MAJOR, "warning": Severity.WARNING, "info": Severity.INFO}

DEVICE_FIELDS = ("vendor", "model", "device_type", "location", "os_info", "hostname",
                 "display_name", "ip_address", "status", "snmp_status", "is_critical")
FILTER_OPS = ("eq", "ne", "contains", "not_contains", "startswith", "in", "not_in",
              "glob", "in_subnet", "exists")


class ConditionError(ValueError):
    pass


def validate(cond: Any) -> dict:
    """Normalise and check a condition; raises ConditionError with a readable reason."""
    if not isinstance(cond, dict):
        raise ConditionError("condition must be an object")
    c = dict(cond)
    c.setdefault("version", VERSION)
    if c["version"] != VERSION:
        raise ConditionError(f"unsupported condition version {c['version']}")
    kind = c.get("kind")
    if c.get("op") not in OPS:
        raise ConditionError(f"op must be one of {', '.join(OPS)}")
    try:
        c["value"] = float(c.get("value"))
    except (TypeError, ValueError):
        raise ConditionError("value must be a number")
    if kind == "metric":
        if not isinstance(c.get("metric"), str) or not c["metric"].strip():
            raise ConditionError("metric is required")
        c["aggregate"] = c.get("aggregate") or "avg"
        if c["aggregate"] not in AGGREGATES:
            raise ConditionError(f"aggregate must be one of {', '.join(AGGREGATES)}")
        try:
            c["window_s"] = int(c.get("window_s") or 300)
        except (TypeError, ValueError):
            raise ConditionError("window_s must be a whole number of seconds")
        if not 60 <= c["window_s"] <= 7 * 86400:
            raise ConditionError("window must be between 1 minute and 7 days")
        c["combine"] = c.get("combine") or "each"
        if c["combine"] not in COMBINES:
            raise ConditionError(f"combine must be one of {', '.join(COMBINES)}")
        objs = c.get("objects") or {}
        if not isinstance(objs, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in objs.items()):
            raise ConditionError("objects must map label names to patterns")
        c["objects"] = objs
    elif kind == "alarm":
        for key in ("sources", "metrics"):
            v = c.get(key)
            if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                raise ConditionError(f"{key} must be a list of names")
        c["sources"] = c.get("sources") or ["threshold"]
        if "engine" in c["sources"]:
            raise ConditionError("a rule cannot watch the rule engine's own alarms")
        if c.get("min_severity"):
            try:
                c["min_severity"] = Severity.parse(c["min_severity"]).value
            except ValueError:
                raise ConditionError("min_severity is not a severity")
    else:
        raise ConditionError("kind must be 'metric' or 'alarm'")
    return c


def compare(cond: dict, value: float | None) -> bool:
    return value is not None and OPS[cond["op"]](value, cond["value"])


def describe(cond: dict) -> str:
    if cond["kind"] == "metric":
        objs = ", ".join(f"{k}={v}" for k, v in (cond.get("objects") or {}).items())
        comb = "" if cond.get("combine", "each") == "each" else f"{cond['combine']} of "
        mins = cond["window_s"] // 60
        return (f"{comb}{cond['aggregate']} {cond['metric']}{f' [{objs}]' if objs else ''} "
                f"over {mins} min {cond['op']} {cond['value']:g}")
    what = "/".join(cond.get("metrics") or []) or "any metric"
    sev = f" ≥ {cond['min_severity']}" if cond.get("min_severity") else ""
    return (f"open {'/'.join(cond['sources'])} alarms ({what}{sev}) "
            f"{cond['op']} {cond['value']:g}")


def labels_match(patterns: dict, labels: dict) -> bool:
    for k, pat in patterns.items():
        v = labels.get(k)
        if v is None or not fnmatch.fnmatchcase(str(v), pat):
            return False
    return True


# ── Device field filters, RFP #12 (b) ─────────────────────────────────────

def validate_filters(filters: Any) -> list[dict]:
    if filters in (None, ""):
        return []
    if not isinstance(filters, list):
        raise ConditionError("device filter must be a list")
    out = []
    for f in filters:
        if not isinstance(f, dict):
            raise ConditionError("each device filter must be an object")
        field, op = f.get("field"), f.get("op", "eq")
        if not isinstance(field, str) or not (
                field in DEVICE_FIELDS or (field.startswith("attributes.") and len(field) > 11)):
            raise ConditionError(f"unknown device field {field!r}")
        if op not in FILTER_OPS:
            raise ConditionError(f"unknown filter op {op!r}")
        value = f.get("value")
        if op in ("in", "not_in"):
            if isinstance(value, str):
                value = [v.strip() for v in value.split(",") if v.strip()]
            if not isinstance(value, list):
                raise ConditionError(f"{field}: '{op}' needs a list")
        elif op == "in_subnet":
            try:
                ipaddress.ip_network(str(value), strict=False)
            except ValueError:
                raise ConditionError(f"{value!r} is not a subnet")
        elif op != "exists" and value is None:
            raise ConditionError(f"{field}: a value is required")
        out.append({"field": field, "op": op, "value": value})
    return out


def _field(device, field: str):
    if field.startswith("attributes."):
        cur: Any = device.attributes or {}
        for part in field.split(".")[1:]:
            cur = cur.get(part) if isinstance(cur, dict) else None
        return cur
    return getattr(device, field, None)


def device_matches(device, filters: list[dict]) -> bool:
    for f in filters:
        v, op, want = _field(device, f["field"]), f["op"], f["value"]
        s = "" if v is None else str(v).lower()
        if op == "exists":
            ok = v not in (None, "")
        elif op == "eq":
            ok = s == str(want).lower()
        elif op == "ne":
            ok = s != str(want).lower()
        elif op == "contains":
            ok = str(want).lower() in s
        elif op == "not_contains":
            ok = str(want).lower() not in s
        elif op == "startswith":
            ok = s.startswith(str(want).lower())
        elif op == "in":
            ok = s in {str(x).lower() for x in want}
        elif op == "not_in":
            ok = s not in {str(x).lower() for x in want}
        elif op == "glob":
            ok = fnmatch.fnmatch(s, str(want).lower())
        elif op == "in_subnet":
            try:
                ok = ipaddress.ip_address(str(v)) in ipaddress.ip_network(str(want), strict=False)
            except ValueError:
                ok = False
        else:
            ok = False
        if not ok:
            return False
    return True


# ── Messages, RFP #12 (f) ─────────────────────────────────────────────────

_PLACEHOLDER = re.compile(r"\{(\w+)\}")
PLACEHOLDERS = ("rule", "device", "ip", "object", "metric", "aggregate", "value", "threshold",
                "op", "window", "hits", "of", "severity")


def render(template: str | None, ctx: dict, fallback: str) -> str:
    """{name} substitution only: no attribute access or format specs."""
    if not template:
        template = fallback

    def sub(m):
        v = ctx.get(m.group(1))
        if v is None:
            return m.group(0)
        if isinstance(v, float):
            return f"{v:.2f}".rstrip("0").rstrip(".")
        return str(v)
    return _PLACEHOLDER.sub(sub, template)[:1000]


DEFAULT_RAISE = "{rule}: {device}{object} — {condition} (now {value})"
DEFAULT_CLEAR = "{rule}: {device}{object} back to normal (now {value})"
