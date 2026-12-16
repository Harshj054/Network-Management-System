"""Message templates, IST schedules and the context an alarm offers to both.

Templates substitute `{name}` only: no expressions, no attribute access, so
an administrator's template can never reach into Python objects. Unknown
names stay as written.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
_FIELD = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

VARIABLES = {
    "alarm_id": "Alarm number",
    "severity": "critical / major / minor / warning",
    "SEVERITY": "Severity in capitals",
    "message": "Alarm text",
    "device": "Device name",
    "device_ip": "Device IP address",
    "device_id": "Device number",
    "source": "threshold, syslog, availability, rule, event, ...",
    "category": "performance, availability, security, ...",
    "event": "raised, acknowledged, assigned, response_overdue, overdue, cleared",
    "step": "Escalation step (0 = first notice)",
    "state": "new / acknowledged / assigned / resolved",
    "impact": "high / medium / low",
    "assignee": "Assigned person",
    "team": "Assigned team",
    "triggered_at": "When it was raised (IST)",
    "due_at": "Resolution deadline (IST)",
    "value": "Measured value, if any",
    "metric": "Metric name, if any",
    "policy": "Notification policy name",
    "recipients": "People notified, comma separated",
    "count": "Times the alarm repeated",
}

DEFAULT_TITLE = "[{SEVERITY}] {device}: {event}"
DEFAULT_TEXT = "{message}"


def ist(v) -> str:
    if not isinstance(v, datetime):
        return "" if v is None else str(v)
    return v.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def render(template: str, ctx: dict, escape=None) -> str:
    def sub(m):
        key = m.group(1)
        if key not in ctx:
            return m.group(0)
        val = "" if ctx[key] is None else str(ctx[key])
        return escape(val) if escape else val
    return _FIELD.sub(sub, template or "")


def json_escape(v: str) -> str:
    return json.dumps(v)[1:-1]


def render_json(template: str | None, ctx: dict) -> str:
    """The JSON body: the template with string-escaped values, or a default object."""
    if not template:
        return json.dumps({k: ctx.get(k) for k in VARIABLES}, default=str)
    out = render(template, ctx, json_escape)
    json.loads(out)          # a template that does not render to JSON is refused
    return out


def render_xml(template: str | None, ctx: dict) -> str:
    if not template:
        inner = "".join(f"<{k}>{xml_escape('' if ctx.get(k) is None else str(ctx.get(k)))}</{k}>"
                        for k in VARIABLES if k != "SEVERITY")
        return f'<?xml version="1.0" encoding="UTF-8"?><alarm>{inner}</alarm>'
    return render(template, ctx, xml_escape)


def context(alert, device, *, event: str, step: int = 0, policy: str = "",
            assignee: str | None = None, team: str | None = None,
            recipients: list[str] | None = None) -> dict:
    sev = (getattr(alert, "severity", None) or "warning").lower()
    return {
        "alarm_id": getattr(alert, "id", None),
        "severity": sev,
        "SEVERITY": sev.upper(),
        "message": getattr(alert, "message", "") or "",
        "device": device.label if device is not None else "Whole estate",
        "device_ip": device.ip_address if device is not None else "",
        "device_id": device.id if device is not None else None,
        "source": getattr(alert, "source", "") or "",
        "category": getattr(alert, "category", None) or "other",
        "event": event,
        "step": step,
        "state": getattr(alert, "lifecycle", "") or "",
        "impact": getattr(alert, "impact", None) or "",
        "assignee": assignee or "",
        "team": team or "",
        "triggered_at": ist(getattr(alert, "triggered_at", None)),
        "due_at": ist(getattr(alert, "due_at", None)),
        "value": getattr(alert, "value", None),
        "metric": getattr(alert, "metric_name", None) or "",
        "policy": policy,
        "recipients": ", ".join(recipients or []),
        "count": getattr(alert, "count", 1),
    }


# ── Time-of-day / day-of-week routing (IST) ────────────────────────────────

def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def validate_schedule(windows: list[dict]) -> list[dict]:
    out = []
    for w in windows or []:
        days = sorted({int(d) for d in w.get("days", range(7))})
        if not days or any(d < 0 or d > 6 for d in days):
            raise ValueError("days are 0 (Monday) to 6 (Sunday)")
        start, end = str(w.get("start", "00:00")), str(w.get("end", "24:00"))
        if not _HHMM.match(start) or not (_HHMM.match(end) or end == "24:00"):
            raise ValueError("times are HH:MM (24-hour); end may be 24:00")
        if start == end:
            raise ValueError("a window needs a start and an end that differ")
        out.append({"days": days, "start": start, "end": end})
    return out


def in_schedule(windows: list[dict], at: datetime) -> bool:
    """Empty = always. A window whose end is before its start runs past
    midnight and belongs to the day it starts on."""
    if not windows:
        return True
    local = at.astimezone(IST)
    now_t = local.time()
    for w in windows:
        start = _hhmm(w["start"])
        end_s = w["end"]
        days = w["days"]
        if end_s == "24:00":
            if local.weekday() in days and now_t >= start:
                return True
            continue
        end = _hhmm(end_s)
        if start <= end:
            if local.weekday() in days and start <= now_t < end:
                return True
        else:
            if local.weekday() in days and now_t >= start:
                return True
            if (local - timedelta(days=1)).weekday() in days and now_t < end:
                return True
    return False


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
