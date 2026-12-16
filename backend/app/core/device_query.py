"""The Inventory device query: one paged, filtered, slim query.

The screen used to fetch every DeviceOut (with credentials and uptime) and
then filter, sort and count in the browser. This is the server-side half of
the fix: the same filters are applied in SQL, only the requested page comes
back, and the row shape is what a list cell actually needs.
"""
from datetime import datetime, timezone

from sqlalchemy import String, and_, case, cast, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import allowed_device_ids, group_scope_ids
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials

SORTABLE = {
    "ip_address": Device.ip_address,
    "hostname": Device.display_name,
    "vendor": Device.vendor,
    "model": Device.model,
    "device_type": Device.device_type,
    "os_info": Device.os_info,
    "status": "status",
    "snmp_status": Device.snmp_status,
}
FILTERABLE = {
    key: col for key, col in SORTABLE.items() if isinstance(col, type(Device.id))
}
INACTIVE = text("now() - interval '12 hours'")


def _bucket():
    return case(
        (Device.status == "up", "up"),
        (Device.status != "down", "inactive"),
        (Device.state_since.is_(None), "down"),
        (Device.state_since <= INACTIVE, "inactive"),
        else_="down",
    )


async def query_devices(
    db: AsyncSession, user, *, q: str | None = None,
    status: str = "all", column_filters: dict[str, str] | None = None,
    group_id: int | None = None, branch_id: int | None = None,
    sort: str = "ip_address", order: str = "asc",
    limit: int = 100, offset: int = 0, include_uptime: bool = True,
    ids_only: bool = False,
) -> dict:
    scope = await allowed_device_ids(db, user)
    scope_clauses = []
    if group_id is not None:
        ids = await group_scope_ids(db, user, group_id, branch_id)
        scope_clauses.append(Device.id.in_(ids))
    elif scope is not None:
        scope_clauses.append(Device.id.in_(scope))

    hidden = func.coalesce(Device.is_hidden, False)
    bucket = _bucket()
    clauses = list(scope_clauses)
    if status == "hidden":
        clauses.append(hidden.is_(True))
    else:
        clauses.append(hidden.is_(False))
        if status == "critical":
            clauses.append(func.coalesce(Device.is_critical, False).is_(True))
        elif status in ("up", "down", "inactive"):
            clauses.append(bucket == status)
        elif status == "all":
            clauses.append(bucket != "inactive")

    if q:
        like = f"%{q.strip()}%"
        by_credential = (
            select(device_credentials.c.device_id)
            .join(Credential, Credential.id == device_credentials.c.credential_id)
            .where(
                device_credentials.c.device_id == Device.id,
                Credential.name.ilike(like),
            )
            .exists()
        )
        clauses.append(or_(
            cast(Device.ip_address, String).ilike(like),
            Device.hostname.ilike(like),
            Device.display_name.ilike(like),
            Device.vendor.ilike(like),
            Device.model.ilike(like),
            Device.os_info.ilike(like),
            Device.device_type.ilike(like),
            Device.location.ilike(like),
            by_credential,
        ))

    for key, value in (column_filters or {}).items():
        value = (value or "").strip()
        if not value:
            continue
        like = f"%{value}%"
        if key.startswith("cf.") and len(key) <= 51:
            # A custom field (Task 6.1): text match on its value.
            clauses.append(
                Device.attributes["custom"][key[3:]].astext.ilike(like))
            continue
        if key == "site_id" and value.isdigit():
            clauses.append(Device.site_id == int(value))
            continue
        if key == "lifecycle":
            # EoL/EoS (Task 8.4): end_of_sale, end_of_support, announced,
            # any, none, eos_within:N, eol_within:N.
            from app.lifecycle.service import device_filter
            clause = device_filter(value, Device.model)
            if clause is not None:
                clauses.append(clause)
            continue
        if key == "serial_number":
            clauses.append(Device.serial_number.ilike(like))
            continue
        col = FILTERABLE.get(key)
        if col is None:
            continue
        if key == "hostname":
            clauses.append(or_(
                Device.display_name.ilike(like), Device.hostname.ilike(like)
            ))
        elif key == "status":
            clauses.append(cast(bucket, String).ilike(like))
        else:
            clauses.append(cast(col, String).ilike(like))

    where = and_(*clauses)
    total = (await db.execute(
        select(func.count()).select_from(Device).where(where)
    )).scalar() or 0

    if ids_only:
        ids = (await db.execute(
            select(Device.id).where(where).order_by(Device.id)
        )).scalars().all()
        return {"ids": list(ids), "total": total}

    # Tab counts follow the scope only, exactly as the old client-side tally
    # did: search and column filters narrow the list, not the tab labels.
    count_where = and_(*scope_clauses)
    tally = (await db.execute(select(
        func.count().filter(and_(hidden.is_(False), bucket == "up")),
        func.count().filter(and_(hidden.is_(False), bucket == "down")),
        func.count().filter(and_(hidden.is_(False), bucket == "inactive")),
        func.count().filter(and_(hidden.is_(False), func.coalesce(Device.is_critical, False).is_(True))),
        func.count().filter(hidden.is_(True)),
    ).where(count_where))).one()
    counts = {
        "up": tally[0] or 0, "down": tally[1] or 0,
        "inactive": tally[2] or 0, "critical": tally[3] or 0,
        "hidden": tally[4] or 0,
    }
    counts["all"] = counts["up"] + counts["down"]

    from app.lifecycle.service import date_subquery
    eos_col = date_subquery(Device.model, "end_of_sale")
    ldos_col = date_subquery(Device.model, "last_day_of_support")
    extra_sorts = {"end_of_sale": eos_col, "last_day_of_support": ldos_col,
                   "serial_number": Device.serial_number}
    col = extra_sorts[sort] if sort in extra_sorts else SORTABLE.get(sort)
    if col is None and sort.startswith("cf.") and len(sort) <= 51:
        col = Device.attributes["custom"][sort[3:]].astext
    if col is None:
        col = Device.ip_address
    if isinstance(col, str):
        col = bucket
    direction = col.desc() if order == "desc" else col.asc()
    rows = (await db.execute(
        select(
            Device.id, Device.ip_address, Device.hostname, Device.display_name,
            Device.vendor, Device.model, Device.device_type, Device.os_info,
            Device.status, Device.snmp_status, Device.state_since,
            Device.is_critical, Device.is_hidden, bucket.label("bucket"),
            Device.attributes["custom"].label("custom_fields"), Device.site_id,
            Device.serial_number, Device.zone, eos_col.label("end_of_sale"),
            ldos_col.label("last_day_of_support"),
        )
        .where(where)
        .order_by(direction.nullslast(), Device.id.asc())
        .limit(limit).offset(offset)
    )).mappings().all()

    ids = [r["id"] for r in rows]
    names: dict[int, list[str]] = {}
    uptimes: dict[int, dict] = {}
    if ids:
        for device_id, name in (await db.execute(
            select(device_credentials.c.device_id, Credential.name)
            .join(Credential, Credential.id == device_credentials.c.credential_id)
            .where(device_credentials.c.device_id.in_(ids))
        )).all():
            names.setdefault(device_id, []).append(name)

        if include_uptime:
            for r in (await db.execute(text("""
                SELECT d.id, d.status, d.snmp_status, d.state_since,
                       u.metric_value AS ticks, u.timestamp AS sampled_at
                FROM devices d
                LEFT JOIN LATERAL (
                  SELECT m.metric_value, m.timestamp
                  FROM metrics m
                  WHERE m.device_id = d.id AND m.metric_name = 'uptime'
                    AND m.timestamp > now() - interval '1 hour'
                  ORDER BY m.timestamp DESC LIMIT 1
                ) u ON true
                WHERE d.id = ANY(:ids)
            """), {"ids": ids})).mappings():
                uptimes[r["id"]] = {
                    "status": r["status"],
                    "snmp_status": r["snmp_status"],
                    "state_since": r["state_since"].isoformat() if r["state_since"] else None,
                    "state_seconds": (
                        (datetime.now(timezone.utc) - r["state_since"]).total_seconds()
                        if r["state_since"] else None
                    ),
                    "device_uptime_seconds": float(r["ticks"]) / 100.0 if r["ticks"] is not None else None,
                    "uptime_sampled_at": r["sampled_at"].isoformat() if r["sampled_at"] else None,
                }

    items = []
    for row in rows:
        item = dict(row)
        item["state_since"] = item["state_since"].isoformat() if item["state_since"] else None
        item["credential_names"] = names.get(item["id"], [])
        item["uptime"] = uptimes.get(item["id"])
        items.append(item)

    return {
        "items": items, "total": total, "counts": counts,
        "limit": limit, "offset": offset,
    }
