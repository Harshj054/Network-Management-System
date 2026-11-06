"""Everything the checks need, loaded once.

Checks read this and never touch the database. The reason is arithmetic: a
per-check, per-device query over a thousand devices and twenty-five checks
is twenty-five thousand round trips, so the engine would get slower every
time somebody added a check -- the exact pressure that stops people adding
them. Here, a run is a fixed handful of queries however many checks exist.

Time-bounded wherever possible. "Last metric per device" over the whole
19-million-row metrics table is a full scan; over the recent window it is an
index range on the primary key and costs milliseconds. The checks only ever
ask about the recent window, so the wider scan would be work thrown away.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_value
from app.models.active_alert import ActiveAlert
from app.models.alert_rule import AlertRule
from app.models.audit_event import AuditEvent
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.models.installed_software import InstalledSoftware
from app.models.metric import Metric
from app.models.syslog import Syslog
from app.models.user import User

log = logging.getLogger("nms.compliance")

# How far back the metric/software/metric-name queries reach. Wide enough to
# answer every staleness question the checks ask, narrow enough to stay an
# index range.
METRIC_WINDOW_HOURS = 24


@dataclass
class Snapshot:
    now: datetime
    policy: object

    devices: list = field(default_factory=list)
    credentials: list = field(default_factory=list)
    users: list = field(default_factory=list)
    alert_rules: list = field(default_factory=list)
    open_alerts: list = field(default_factory=list)

    # device_id -> set of credential ids, and the reverse
    device_creds: dict = field(default_factory=dict)
    cred_devices: dict = field(default_factory=dict)
    # credential id -> plaintext community, for default-community detection.
    # Held in memory for the length of a run and never written to a finding.
    cred_community: dict = field(default_factory=dict)

    last_metric_at: dict = field(default_factory=dict)      # device_id -> datetime
    metric_names: dict = field(default_factory=dict)        # device_id -> set[str]
    metric_names_seen: set = field(default_factory=set)     # estate-wide
    oldest_metric_at: datetime | None = None

    last_syslog_at: dict = field(default_factory=dict)
    syslog_total: int = 0

    software_count: dict = field(default_factory=dict)      # device_id -> int
    software_hits: dict = field(default_factory=dict)       # device_id -> [names]

    chain: dict = field(default_factory=dict)
    anchors: dict = field(default_factory=dict)

    # Derived from the audit trail rather than from a last_login column,
    # because there is no such column and adding one would record the same
    # fact in a second, mutable place.
    signed_in_usernames: set = field(default_factory=set)
    trail_begins: str | None = None

    @property
    def snmp_intended(self) -> list:
        """Devices somebody has attached an SNMP credential to.

        That attachment is the statement of intent: it is the difference
        between "this device is not monitored" and "this device is supposed
        to be monitored and is not".
        """
        snmp_ids = {c.id for c in self.credentials if c.type.startswith("snmp")}
        return [d for d in self.devices
                if self.device_creds.get(d.id, set()) & snmp_ids]

    def device(self, device_id):
        return self._by_id.get(device_id)

    def label(self, device) -> str:
        return (device.display_name or device.hostname or device.ip_address or f"#{device.id}")[:255]


async def build_snapshot(db: AsyncSession, policy) -> Snapshot:
    now = datetime.now(timezone.utc)
    snap = Snapshot(now=now, policy=policy)

    snap.devices = (await db.execute(select(Device))).scalars().all()
    snap._by_id = {d.id: d for d in snap.devices}
    snap.credentials = (await db.execute(select(Credential))).scalars().all()
    snap.users = (await db.execute(select(User))).scalars().all()
    snap.alert_rules = (await db.execute(select(AlertRule))).scalars().all()
    snap.open_alerts = (
        await db.execute(select(ActiveAlert).where(ActiveAlert.resolved_at.is_(None)))
    ).scalars().all()

    links = (
        await db.execute(
            select(device_credentials.c.device_id, device_credentials.c.credential_id)
        )
    ).all()
    for device_id, cred_id in links:
        snap.device_creds.setdefault(device_id, set()).add(cred_id)
        snap.cred_devices.setdefault(cred_id, set()).add(device_id)

    # Decrypted only to compare against the known-default list. The plaintext
    # never leaves this dict, and no finding records it -- a compliance
    # report that quotes the community it is complaining about has published
    # the credential to everyone who reads the report.
    for cred in snap.credentials:
        if not cred.community_string:
            continue
        try:
            snap.cred_community[cred.id] = decrypt_value(cred.community_string)
        except Exception:
            # A value that will not decrypt is its own problem, surfaced by
            # the poller rather than guessed at here.
            snap.cred_community[cred.id] = None

    since = now - timedelta(hours=METRIC_WINDOW_HOURS)
    rows = (
        await db.execute(
            select(Metric.device_id, Metric.metric_name,
                   func.max(Metric.timestamp).label("last"))
            .where(Metric.timestamp >= since)
            .group_by(Metric.device_id, Metric.metric_name)
        )
    ).all()
    for device_id, name, last in rows:
        snap.metric_names.setdefault(device_id, set()).add(name)
        snap.metric_names_seen.add(name)
        if device_id not in snap.last_metric_at or last > snap.last_metric_at[device_id]:
            snap.last_metric_at[device_id] = last

    # Retention is about the far end of the table, so this one genuinely
    # needs the oldest row. It is a single index lookup, not a scan.
    snap.oldest_metric_at = (
        await db.execute(select(func.min(Metric.timestamp)))
    ).scalar_one_or_none()

    snap.syslog_total = (
        await db.execute(select(func.count()).select_from(Syslog))
    ).scalar_one()
    if snap.syslog_total:
        syslog_since = now - timedelta(days=policy["syslog_silence_days"] * 2)
        for device_id, last in (
            await db.execute(
                select(Syslog.device_id, func.max(Syslog.timestamp))
                .where(Syslog.timestamp >= syslog_since)
                .group_by(Syslog.device_id)
            )
        ).all():
            snap.last_syslog_at[device_id] = last

    denylist = [s.lower() for s in (policy.get("software_denylist") or [])]
    for device_id, name in (
        await db.execute(
            select(InstalledSoftware.device_id, InstalledSoftware.software_name)
        )
    ).all():
        snap.software_count[device_id] = snap.software_count.get(device_id, 0) + 1
        if denylist:
            low = (name or "").lower()
            for pattern in denylist:
                if pattern in low:
                    snap.software_hits.setdefault(device_id, []).append(name)
                    break

    from app.audit import anchor as anchor_mod
    from app.audit import verify as verify_mod

    snap.chain = await verify_mod.chain_head(db)
    snap.anchors = await anchor_mod.check_anchors(db)

    for (name,) in (
        await db.execute(
            select(AuditEvent.actor_name)
            .where(AuditEvent.action == "auth.login")
            .distinct()
        )
    ).all():
        snap.signed_in_usernames.add(name)

    first = (
        await db.execute(select(func.min(AuditEvent.occurred_at)))
    ).scalar_one_or_none()
    snap.trail_begins = first.isoformat() if first else None

    return snap
