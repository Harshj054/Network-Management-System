"""The device estate, as the audit section presents it.

This is the inventory read for review rather than for operation. The
Inventory panel exists to let someone act on a device; these endpoints exist
to let someone account for it -- what is recorded, what is being collected,
what it is attached to, and what has been changed on it.

Two rules shape everything below.

Nothing is invented. A column the estate has never populated comes back
null, and the UI leaves it blank. Most of this estate has no hostname and
almost none of it has a model, and a dossier that filled those in from
reverse DNS or a vendor guess would read as fact.

Nothing is scored. There is no completeness grade and no per-device verdict
here. Judgements about whether the estate meets policy belong to the
compliance engine, which records them against a run and a policy version
that can be cited later. A number invented in a UI can be cited too, and it
would not mean anything.
"""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

# The visibility rule for trail rows lives in the audit route next to the
# matrix that documents it. Imported rather than restated: a permission rule
# copied into a second file is a permission rule that will diverge.
from app.api.routes.audit import _full_read
from app.api.deps import get_current_user
from app.core.access import allowed_device_ids, ensure_device_access, load_membership
from app.core.database import get_db
from app.alarms.queries import is_open_clause
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.installed_software import InstalledSoftware
from app.models.metric import Metric
from app.models.topology_link import TopologyLink
from app.models.user import User
from app.schemas.device_audit import (
    AlertRow,
    DeviceDossier,
    DeviceRosterPage,
    DeviceRow,
    Identity,
    MetricSeries,
    MonitoringPosture,
    Neighbour,
    RosterFacets,
    SoftwareEntry,
    SoftwareInventory,
    TopologyView,
)

router = APIRouter(prefix="/audit/devices", tags=["audit"])


MAX_PAGE = 200
DEFAULT_PAGE = 50

# Which metrics count as "currently collected". All-time would call a device
# monitored on the strength of one datapoint from months ago, which is the
# opposite of what the question is asking.
METRIC_WINDOW_HOURS = 24

# Caps on the lists inside a dossier. A device with 4,000 packages should not
# produce a 4,000-row payload on a page nobody scrolls that far down; the
# count and the `truncated` flag stay truthful about what was left out.
MAX_SOFTWARE = 500
MAX_NEIGHBOURS = 200
MAX_ALERTS = 100

# Identity fields the dossier reports on. `fields_recorded` counts how many
# of these hold a value -- a statement of what is on file, not a grade.
IDENTITY_FIELDS = (
    "hostname", "vendor", "model", "os_info",
    "device_type", "location", "status", "snmp_status",
)

SEVERITY_RANK = {"critical": 0, "major": 1, "minor": 2, "warning": 3, "info": 4}

# An empty string is not a recorded value. This estate holds both spellings
# of "not known" -- 944 devices with a NULL hostname and one with '' -- and
# without the NULLIF the empty one sorts ahead of every real name and shows
# up in the filter list as a vendor of its own. Found on live data.
SORTABLE = {
    "ip_address": Device.ip_address,
    "hostname": func.nullif(Device.hostname, ""),
    "vendor": func.nullif(Device.vendor, ""),
    "model": func.nullif(Device.model, ""),
    "os_info": func.nullif(Device.os_info, ""),
    "device_type": func.nullif(Device.device_type, ""),
    "location": func.nullif(Device.location, ""),
    "status": Device.status,
    "snmp_status": Device.snmp_status,
    "first_seen": Device.created_at,
    "last_changed": Device.updated_at,
    "state_since": Device.state_since,
}

# Columns where '' and NULL both mean "nothing on file", normalised on the
# way out so the table, the sort and the facet list agree.
BLANKABLE = ("hostname", "display_name", "vendor", "model", "os_info", "device_type", "location")


def _blank_to_none(device: Device) -> dict:
    """Device attributes with empty strings reported as absent."""
    out = {}
    for f in BLANKABLE:
        v = getattr(device, f, None)
        out[f] = None if v == "" else v
    return out


def _window_start() -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=METRIC_WINDOW_HOURS)


def _hours_since(then: datetime | None, until: datetime | None = None) -> float | None:
    if then is None:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    end = until or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return round((end - then).total_seconds() / 3600, 1)


def _worst(severities) -> str | None:
    present = [s for s in severities if s]
    if not present:
        return None
    return min(present, key=lambda s: SEVERITY_RANK.get(s, 99))


class RosterFilters:
    """Filters for the roster.

    A dependency class rather than a long signature, and `Annotated` rather
        than `Query()` defaults -- the latter leaves the Query object itself as
    the attribute value when the class is instantiated directly in a test.
    """

    def __init__(
        self,
        q: Annotated[str | None, Query(max_length=200)] = None,
        status: Annotated[str | None, Query(max_length=20)] = None,
        snmp_status: Annotated[str | None, Query(max_length=10)] = None,
        device_type: Annotated[str | None, Query(max_length=32)] = None,
        vendor: Annotated[str | None, Query(max_length=100)] = None,
        location: Annotated[str | None, Query(max_length=255)] = None,
        missing: Annotated[str | None, Query(max_length=32)] = None,
        with_alerts: Annotated[bool | None, Query()] = None,
        group_id: Annotated[int | None, Query()] = None,
        sort: Annotated[str, Query(max_length=32)] = "ip_address",
        order: Annotated[Literal["asc", "desc"], Query()] = "asc",
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = DEFAULT_PAGE,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        self.q = (q or "").strip() or None
        self.status = status
        self.snmp_status = snmp_status
        self.device_type = device_type
        self.vendor = vendor
        self.location = location
        self.missing = missing
        self.group_id = group_id
        # Resolved by build_roster, which has the database session.
        self.device_ids: set[int] | None = None
        # The devices this reader may see, or None for all. Set by the route,
        # not taken from the query string.
        self.scope_ids: set[int] | None = None
        self.with_alerts = with_alerts
        self.sort = sort if sort in SORTABLE else "ip_address"
        self.order = order
        self.limit = limit
        self.offset = offset


def _apply(stmt, f: RosterFilters):
    if f.q:
        like = f"%{f.q}%"
        # cast() so the search box works on an IP typed in full or in part
        # without the caller having to know which columns are text.
        stmt = stmt.where(or_(
            cast(Device.ip_address, String).ilike(like),
            Device.hostname.ilike(like),
            Device.display_name.ilike(like),
            Device.vendor.ilike(like),
            Device.model.ilike(like),
            Device.os_info.ilike(like),
            Device.location.ilike(like),
        ))
    if f.device_ids is not None:
        stmt = stmt.where(Device.id.in_(f.device_ids))
    if f.status:
        stmt = stmt.where(Device.status == f.status)
    if f.snmp_status:
        stmt = stmt.where(Device.snmp_status == f.snmp_status)
    # "untagged" is a real answer to "which type is this", distinct from an
    # explicit "other", so it gets its own filter value -- and it has to
    # match both spellings of absent, or the filter list's count and the
    # filtered result disagree.
    for value, col in ((f.device_type, Device.device_type),
                       (f.vendor, Device.vendor),
                       (f.location, Device.location)):
        if value:
            stmt = stmt.where(
                or_(col.is_(None), col == "") if value == "untagged"
                else col == value
            )
    if f.missing in IDENTITY_FIELDS:
        col = getattr(Device, f.missing)
        stmt = stmt.where(or_(col.is_(None), col == ""))
    if f.with_alerts is not None:
        open_for = (
            select(ActiveAlert.device_id)
            .where(ActiveAlert.device_id == Device.id, is_open_clause())
            .exists()
        )
        stmt = stmt.where(open_for if f.with_alerts else ~open_for)
    return stmt


def _peer_in_scope(column, scope: set[int] | None) -> tuple:
    """A link only counts if the reader may see the device at its other end."""
    return () if scope is None else (column.in_(scope),)


async def build_roster(db: AsyncSession, f: RosterFilters) -> DeviceRosterPage:
    """The roster query, without the endpoint around it.

    Separated so the report generator produces the same rows as the screen
    does. A report that ran its own version of this query would eventually
    disagree with the table it claims to be a copy of, and the disagreement
    would surface in front of an auditor.
    """
    if f.group_id is not None:
        f.device_ids = (await load_membership(db)).get(f.group_id, set())
    if f.scope_ids is not None:
        f.device_ids = f.scope_ids if f.device_ids is None else f.device_ids & f.scope_ids

    total_unfiltered = len(f.scope_ids) if f.scope_ids is not None else (
        await db.execute(select(func.count()).select_from(Device))
    ).scalar() or 0

    total = (
        await db.execute(_apply(select(func.count()).select_from(Device), f))
    ).scalar() or 0

    col = SORTABLE[f.sort]
    direction = col.desc() if f.order == "desc" else col.asc()

    rows = (await db.execute(
        _apply(select(Device), f)
        # nulls_last on both directions: a sort by vendor should not open with
        # 948 blank rows just because most of the estate is untagged.
        .order_by(direction.nullslast(), Device.id.asc())
        .limit(f.limit).offset(f.offset)
    )).scalars().all()

    ids = [d.id for d in rows]
    alerts: dict[int, tuple[int, str | None]] = {}
    software: dict[int, int] = {}
    links: dict[int, int] = {}
    last_metric: dict[int, datetime] = {}

    if ids:
        # Grouped by device and severity, with the ranking done in Python.
        # Two severities exist and the page is bounded, so this is a handful
        # of rows -- cheaper to read than a CASE ladder inside an aggregate.
        per_severity: dict[int, dict[str, int]] = {}
        for device_id, severity, count in (await db.execute(
            select(ActiveAlert.device_id, ActiveAlert.severity, func.count())
            .where(ActiveAlert.device_id.in_(ids), is_open_clause())
            .group_by(ActiveAlert.device_id, ActiveAlert.severity)
        )).all():
            per_severity.setdefault(device_id, {})[severity] = count
        for device_id, by_sev in per_severity.items():
            alerts[device_id] = (sum(by_sev.values()), _worst(by_sev.keys()))

        software = dict((await db.execute(
            select(InstalledSoftware.device_id, func.count())
            .where(InstalledSoftware.device_id.in_(ids))
            .group_by(InstalledSoftware.device_id)
        )).all())

        for device_id, count in (await db.execute(
            select(TopologyLink.source_device_id, func.count())
            .where(TopologyLink.source_device_id.in_(ids))
            .where(*_peer_in_scope(TopologyLink.target_device_id, f.scope_ids))
            .group_by(TopologyLink.source_device_id)
        )).all():
            links[device_id] = links.get(device_id, 0) + count
        for device_id, count in (await db.execute(
            select(TopologyLink.target_device_id, func.count())
            .where(TopologyLink.target_device_id.in_(ids))
            .where(*_peer_in_scope(TopologyLink.source_device_id, f.scope_ids))
            .group_by(TopologyLink.target_device_id)
        )).all():
            links[device_id] = links.get(device_id, 0) + count

        # One index-only backward scan per device on (device_id, timestamp).
        # A GROUP BY over the same predicate would aggregate tens of
        # thousands of rows per device across a 19M-row table instead.
        for device_id, ts in (await db.execute(
            select(Device.id, select(func.max(Metric.timestamp))
                   .where(Metric.device_id == Device.id).scalar_subquery())
            .where(Device.id.in_(ids))
        )).all():
            if ts is not None:
                last_metric[device_id] = ts

    def row(d: Device) -> DeviceRow:
        count, worst = alerts.get(d.id, (0, None))
        return DeviceRow(
            id=d.id, ip_address=d.ip_address,
            **_blank_to_none(d),
            status=d.status, snmp_status=d.snmp_status,
            first_seen=d.created_at, last_changed=d.updated_at,
            state_since=d.state_since,
            last_metric_at=last_metric.get(d.id),
            open_alerts=count, worst_open_severity=worst,
            software_count=software.get(d.id, 0),
            link_count=links.get(d.id, 0),
        )

    return DeviceRosterPage(
        devices=[row(d) for d in rows],
        total=total, limit=f.limit, offset=f.offset,
        total_unfiltered=total_unfiltered,
    )


@router.get("", response_model=DeviceRosterPage)
async def roster(
    f: Annotated[RosterFilters, Depends()],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """One row per device.

    Every authenticated role may read this. The same inventory is already
    visible in the Inventory panel, and gating the audit view of it more
    tightly than the operational view would protect nothing while making the
    section useless to the people expected to review it. An account limited to
    its groups reads the same view of the same devices it sees there.
    """
    f.scope_ids = await allowed_device_ids(db, current_user)
    return await build_roster(db, f)


@router.get("/facets", response_model=RosterFacets)
async def facets(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Distinct values present in the estate, with counts, for the filters."""
    scope = await allowed_device_ids(db, current_user)
    in_scope = () if scope is None else (Device.id.in_(scope),)

    async def group(col):
        # NULLIF in the grouping key, so the two spellings of "nothing on
        # file" collapse into one bucket instead of appearing as two
        # entries, one of which would be a filter option with a blank label.
        key = func.nullif(col, "")
        rows = (await db.execute(
            select(key, func.count()).where(*in_scope)
            .group_by(key).order_by(func.count().desc())
        )).all()
        return [
            {"value": v if v is not None else "untagged",
             "label": v if v is not None else "Not recorded",
             "count": c}
            for v, c in rows
        ]

    total = (await db.execute(
        select(func.count()).select_from(Device).where(*in_scope)
    )).scalar() or 0
    return RosterFacets(
        vendors=await group(Device.vendor),
        device_types=await group(Device.device_type),
        locations=await group(Device.location),
        statuses=await group(Device.status),
        snmp_statuses=await group(Device.snmp_status),
        total=total,
    )


async def build_dossier(
    db: AsyncSession, device_id: int, *, all_history: bool, actor_id: int | None = None,
    scope: set[int] | None = None,
) -> DeviceDossier:
    """Everything on file for one device.

    Takes the history-visibility decision as a flag rather than a User, so
    the report generator -- which runs detached from any request -- can
    build the same document the screen shows without inventing a user to
    satisfy a signature. The decision itself still lives in the route.
    """
    device = (await db.execute(
        select(Device).where(Device.id == device_id)
    )).scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    recorded = sum(
        1 for f in IDENTITY_FIELDS
        if (getattr(device, f, None) not in (None, ""))
    )
    identity = Identity(
        id=device.id, ip_address=device.ip_address,
        **_blank_to_none(device),
        status=device.status, snmp_status=device.snmp_status,
        first_seen=device.created_at, last_changed=device.updated_at,
        fields_recorded=recorded, fields_tracked=len(IDENTITY_FIELDS),
    )

    # ── monitoring ──────────────────────────────────────────────────────────
    since = _window_start()
    series_rows = (await db.execute(
        select(
            Metric.metric_name,
            func.count(func.distinct(Metric.label_hash)),
            func.max(Metric.timestamp),
        )
        .where(Metric.device_id == device_id, Metric.timestamp >= since)
        .group_by(Metric.metric_name)
        .order_by(Metric.metric_name)
    )).all()

    # The latest value per metric, fetched by the exact timestamps the
    # aggregate above already found. Both a per-name loop and a DISTINCT ON
    # over the window were measured first: on the most instrumented device
    # in this estate the window holds 191k rows, and either one re-scanned
    # all of them for a second time (~900ms). Addressing the index by exact
    # (device_id, timestamp) reads about fifteen rows instead.
    #
    # Matched on the (name, timestamp) pair, not the timestamp alone: two
    # metrics collected in the same poll cycle share a timestamp.
    latest: dict[str, float] = {}
    if series_rows:
        stamps = {last_at for _, _, last_at in series_rows if last_at}
        by_pair = {
            (name, ts): value
            for name, ts, value in (await db.execute(
                select(Metric.metric_name, Metric.timestamp, Metric.metric_value)
                .where(Metric.device_id == device_id,
                       Metric.timestamp.in_(stamps))
            )).all()
        } if stamps else {}
        for name, count, last_at in series_rows:
            # Only for a single-series metric. `if_in_bytes` on this estate
            # carries 41 series, one per interface, and reporting any one of
            # their values as "the last value" would be a number the auditor
            # cannot attribute to anything. The series count is shown
            # instead, and the value is left blank.
            if count == 1 and (name, last_at) in by_pair:
                latest[name] = by_pair[(name, last_at)]
    series = [
        MetricSeries(
            metric_name=name, series=count, last_at=last_at,
            last_value=latest.get(name),
        )
        for name, count, last_at in series_rows
    ]

    # Unbounded by the window: "has this ever been polled" is a different
    # question from "is it being polled now", and both are worth answering.
    last_metric_at = (await db.execute(
        select(func.max(Metric.timestamp)).where(Metric.device_id == device_id)
    )).scalar()

    alert_rows = (await db.execute(
        select(ActiveAlert)
        .where(ActiveAlert.device_id == device_id)
        # Open before resolved, then newest first: an unresolved alert from
        # last year matters more than one cleared this morning.
        .order_by(is_open_clause().desc(),
                  ActiveAlert.triggered_at.desc())
        .limit(MAX_ALERTS + 1)
    )).scalars().all()
    alerts_truncated = len(alert_rows) > MAX_ALERTS
    alert_rows = alert_rows[:MAX_ALERTS]

    counts = dict((await db.execute(
        select(ActiveAlert.severity, func.count())
        .where(ActiveAlert.device_id == device_id, is_open_clause())
        .group_by(ActiveAlert.severity)
    )).all())
    resolved_total = (await db.execute(
        select(func.count()).select_from(ActiveAlert)
        .where(ActiveAlert.device_id == device_id,
               ActiveAlert.resolved_at.is_not(None))
    )).scalar() or 0
    oldest_open = (await db.execute(
        select(func.min(ActiveAlert.triggered_at))
        .where(ActiveAlert.device_id == device_id, is_open_clause())
    )).scalar()

    monitoring = MonitoringPosture(
        polled=bool(series_rows),
        last_metric_at=last_metric_at,
        window_hours=METRIC_WINDOW_HOURS,
        metrics=series,
        series_total=sum(s.series for s in series),
        open_alerts=sum(counts.values()),
        open_critical=counts.get("critical", 0),
        open_warning=counts.get("warning", 0),
        resolved_alerts=resolved_total,
        worst_open_severity=_worst(counts.keys()),
        oldest_open_hours=_hours_since(oldest_open),
        alerts=[
            AlertRow(
                id=a.id, severity=a.severity, message=a.message,
                triggered_at=a.triggered_at, resolved_at=a.resolved_at,
                age_hours=_hours_since(a.triggered_at, a.resolved_at),
                state=a.state, suppressed_by=a.suppressed_by,
            )
            for a in alert_rows
        ],
        alerts_truncated=alerts_truncated,
    )

    # ── software ────────────────────────────────────────────────────────────
    sw_count = (await db.execute(
        select(func.count()).select_from(InstalledSoftware)
        .where(InstalledSoftware.device_id == device_id)
    )).scalar() or 0
    sw_rows = (await db.execute(
        select(InstalledSoftware)
        .where(InstalledSoftware.device_id == device_id)
        .order_by(InstalledSoftware.software_name)
        .limit(MAX_SOFTWARE)
    )).scalars().all()
    sw_last = (await db.execute(
        select(func.max(InstalledSoftware.discovered_at))
        .where(InstalledSoftware.device_id == device_id)
    )).scalar()
    software = SoftwareInventory(
        count=sw_count, last_discovered_at=sw_last,
        entries=[
            SoftwareEntry(software_name=s.software_name,
                          discovered_at=s.discovered_at)
            for s in sw_rows
        ],
        truncated=sw_count > len(sw_rows),
    )

    # ── topology ────────────────────────────────────────────────────────────
    Peer = Device
    out_links = (await db.execute(
        select(TopologyLink, Peer)
        .join(Peer, Peer.id == TopologyLink.target_device_id)
        .where(TopologyLink.source_device_id == device_id)
        .where(*_peer_in_scope(TopologyLink.target_device_id, scope))
        .limit(MAX_NEIGHBOURS + 1)
    )).all()
    in_links = (await db.execute(
        select(TopologyLink, Peer)
        .join(Peer, Peer.id == TopologyLink.source_device_id)
        .where(TopologyLink.target_device_id == device_id)
        .where(*_peer_in_scope(TopologyLink.source_device_id, scope))
        .limit(MAX_NEIGHBOURS + 1)
    )).all()

    neighbours = [
        Neighbour(
            device_id=peer.id, ip_address=peer.ip_address,
            hostname=peer.display_name or peer.hostname,
            local_interface=link.source_interface,
            remote_interface=link.target_interface,
            link_type=link.link_type, direction="outbound",
        )
        for link, peer in out_links[:MAX_NEIGHBOURS]
    ] + [
        Neighbour(
            device_id=peer.id, ip_address=peer.ip_address,
            hostname=peer.display_name or peer.hostname,
            local_interface=link.target_interface,
            remote_interface=link.source_interface,
            link_type=link.link_type, direction="inbound",
        )
        for link, peer in in_links[:MAX_NEIGHBOURS]
    ]
    link_total = len(out_links) + len(in_links) if scope is not None else (await db.execute(
        select(func.count()).select_from(TopologyLink)
        .where(or_(TopologyLink.source_device_id == device_id,
                   TopologyLink.target_device_id == device_id))
    )).scalar() or 0
    topology = TopologyView(
        link_count=link_total,
        neighbours=neighbours,
        truncated=link_total > len(neighbours),
    )

    # ── change history ──────────────────────────────────────────────────────
    hist = select(func.count()).select_from(AuditEvent).where(
        AuditEvent.object_type == "device",
        AuditEvent.object_id == str(device_id),
    )
    if not all_history:
        hist = hist.where(AuditEvent.actor_id == actor_id)
    history_count = (await db.execute(hist)).scalar() or 0

    trail_start = (await db.execute(
        select(func.min(AuditEvent.occurred_at))
    )).scalar()
    created = device.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    predates = bool(trail_start and created and created < trail_start)

    return DeviceDossier(
        identity=identity, monitoring=monitoring, software=software,
        topology=topology, history_count=history_count,
        history_predates_trail=predates,
    )


@router.get("/{device_id}", response_model=DeviceDossier)
async def dossier(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Everything on file for one device."""
    await ensure_device_access(db, current_user, device_id)
    # The trail's own visibility rule, applied here and passed down as a
    # decision already made.
    return await build_dossier(
        db, device_id,
        all_history=_full_read(current_user), actor_id=current_user.id,
        scope=await allowed_device_ids(db, current_user),
    )
