"""K4: what is published on the Redis `nms_realtime` channel.

`routes/ws.py` relays the channel to the browser unchanged, so these shapes
are the wire format the frontend reads (context/RealtimeContext.jsx). Each
type serialises to exactly the dict that was published before it existed;
fields added since are additive.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime

log = logging.getLogger("nms")

CHANNEL = "nms_realtime"


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


@dataclass
class _Event:
    def to_dict(self) -> dict:
        return {k: _iso(v) for k, v in asdict(self).items()}


@dataclass
class AlertEvent(_Event):
    """A new alarm the operator should see now (toast and banner)."""
    alert_id: int
    device_id: int | None
    ip_address: str | None
    severity: str
    message: str
    triggered_at: datetime | str
    source: str
    count: int = 1
    state: str = "active"
    parent_alert_id: int | None = None
    type: str = field(default="alert")


@dataclass
class AlarmUpdate(_Event):
    """An existing alarm changed: repeated, escalated, suppressed, released,
    acknowledged or cleared. Lists refresh; nothing pops up."""
    alert_id: int
    device_id: int | None
    severity: str
    state: str
    count: int
    message: str
    last_seen_at: datetime | str | None = None
    resolved_at: datetime | str | None = None
    suppressed_by: str | None = None
    parent_alert_id: int | None = None
    acknowledged: bool = False
    type: str = field(default="alarm_update")


@dataclass
class PollResult(_Event):
    device_id: int
    ip_address: str
    hostname: str | None
    status: str
    timestamp: datetime | str
    metrics: dict = field(default_factory=dict)
    type: str = field(default="poll_result")


@dataclass
class SyslogEvent(_Event):
    device_id: int
    ip_address: str
    severity: str
    message: str
    timestamp: datetime | str
    type: str = field(default="syslog")


@dataclass
class MaintenanceEvent(_Event):
    """A maintenance window started, ended or was edited (Task 3.1): badges
    and lists refresh. `device_ids` is empty for a configuration change."""
    change: str                      # started | ended | config
    window_id: int | None = None
    name: str | None = None
    device_ids: list = field(default_factory=list)
    type: str = field(default="maintenance")


@dataclass
class SlaEvent(_Event):
    """An SLA or link-SLA standing changed state (Tasks 3.2, 3.3)."""
    kind: str                        # sla | link
    ref_id: int
    device_id: int | None
    target: str
    state: str
    type: str = field(default="sla")


@dataclass
class RuleEvent(_Event):
    """A rule-engine rule or a sigma profile started or stopped firing (4.1, 4.2)."""
    engine: str                      # rule | baseline
    ref_id: int
    device_id: int | None
    state: str                       # firing | cleared
    labels: dict = field(default_factory=dict)
    value: float | None = None
    severity: str | None = None
    type: str = field(default="rule")


@dataclass
class EventIngested(_Event):
    """A third-party event was stored (Task 4.3): the Events tab refreshes."""
    event_id: int
    source_name: str
    severity: str
    category: str
    action: str
    message: str
    device_id: int | None = None
    received_at: datetime | str | None = None
    type: str = field(default="event")


@dataclass
class WorkflowEvent(_Event):
    """An alarm's workflow changed: assigned, noted, overdue, ... (Task 4.4)."""
    alert_id: int
    change: str
    lifecycle: str
    assignee_team_id: int | None = None
    assignee_user_id: int | None = None
    due_at: datetime | str | None = None
    overdue: bool = False
    type: str = field(default="workflow")


@dataclass
class NotificationEvent(_Event):
    """A pop-up or audio alert landed in these people's inboxes (Task 5.1).

    Carries no alarm text: each browser fetches its own inbox. The feed
    relays it only to the listed users (routes/ws.py)."""
    user_ids: list
    kind: str                        # popup | audio
    severity: str
    alert_id: int | None = None
    device_id: int | None = None
    type: str = field(default="notification")


def encode(event: _Event) -> str:
    d = event.to_dict()
    # `type` first, as the hand-built dicts had it.
    return json.dumps({"type": d.pop("type"), **d})


async def publish(redis, event: _Event) -> bool:
    """Publish one event. Never raises: a live update is a courtesy, and a
    Redis hiccup must not fail the poll or the alarm that caused it."""
    if redis is None:
        return False
    try:
        await redis.publish(CHANNEL, encode(event))
        return True
    except Exception as e:
        log.warning("realtime: publish failed (%r)", e)
        return False
