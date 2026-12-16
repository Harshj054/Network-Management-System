"""Widget data for dashboards (Task 9.1).

`widget_data(db, user, type, config, filters)` is the only entry point.
Every answer is one of four shapes the UI renders:

    {"kind": "value",  "value", "unit", "level", "min", "max", ...}   tile, gauge, kpi
    {"kind": "series", "series": [{"key", "label", "points": [[iso, v]]}]}  line, area
    {"kind": "rows",   "columns": [{"key", "label"}], "rows": [{...}]}       table, bar, pie, topn, alarms
    {"kind": "map",    "sites", "devices", "site_links"}                     map

Every query is bounded: the device scope is always the viewer's visible
devices intersected with the dashboard filters, windows are at most a
year, and row counts are capped.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dashboards import kpi as K
from app.metrics.tiers import pick_tier

WIDGET_TYPES = ("table", "tile", "line", "area", "bar", "pie", "gauge", "topn", "map",
                "alarms", "kpi")
SOURCES = ("metric", "availability", "alarms", "devices", "kpi", "qos", "lifecycle")
GROUP_BY = ("none", "device", "vendor", "device_type", "location", "site", "status",
            "severity", "interface", "source", "op_type")
PERIODS = {"1h": timedelta(hours=1), "6h": timedelta(hours=6), "24h": timedelta(hours=24),
           "7d": timedelta(days=7), "30d": timedelta(days=30), "90d": timedelta(days=90),
           "365d": timedelta(days=365)}
FILTER_KEYS = ("group_id", "location", "device_type", "vendor", "site_id", "device_ids", "period")
LEVELS = ("red", "amber", "green", "info")
SEVERITY_RANK = {"critical": 0, "major": 1, "minor": 2, "warning": 3, "info": 4}
MAX_TABLE = 500
MAX_TOPN = 50
MAX_SERIES = 10

# Units for the metrics this NMS collects (app/collection/core, Phase 8).
UNITS = {"cpu_utilization": "%", "memory_utilization": "%", "storage_used_pct": "%",
         "if_in_util_pct": "%", "if_out_util_pct": "%", "ping_loss_pct": "%",
         "ping_rtt_ms": "ms", "if_in_bps": "bps", "if_out_bps": "bps", "cpu_load": "",
         "qos_rtt_ms": "ms", "qos_jitter_ms": "ms", "qos_loss_pct": "%", "qos_latency_ms": "ms",
         "qos_response_ms": "ms", "cbqos_drop_pct": "%", "cbqos_util_pct": "%",
         "storage_used_bytes": "B", "availability": "%"}
PERCENT_METRICS = {k for k, v in UNITS.items() if v == "%"}


class WidgetError(ValueError):
    pass


# ── thresholds ────────────────────────────────────────────────────────────

_OPS = {"gt": lambda v, t: v > t, "gte": lambda v, t: v >= t, "lt": lambda v, t: v < t,
        "lte": lambda v, t: v <= t, "eq": lambda v, t: v == t}


def level_for(value, thresholds: list[dict] | None) -> str | None:
    """The most severe level among the thresholds a value meets."""
    if value is None or not thresholds:
        return None
    hit = [t.get("level", "info") for t in thresholds
           if t.get("op") in _OPS and t.get("value") is not None
           and _OPS[t["op"]](float(value), float(t["value"]))]
    return min(hit, key=lambda lv: LEVELS.index(lv) if lv in LEVELS else 99) if hit else None


# ── scope ─────────────────────────────────────────────────────────────────

async def scope_ids(db: AsyncSession, user, filters: dict | None) -> set[int]:
    """Visible devices narrowed by the dashboard filters. Always a set."""
    from app.core.access import allowed_device_ids, load_membership
    from app.metrics.aggregate import normalise_location
    from app.models.device import Device
    f = filters or {}
    q = select(Device.id, Device.location).where(func.coalesce(Device.is_hidden, False).is_(False))
    if f.get("device_type"):
        q = q.where(Device.device_type == str(f["device_type"]))
    if f.get("vendor"):
        q = q.where(Device.vendor.ilike(f"%{str(f['vendor']).strip()}%"))
    if f.get("site_id") not in (None, ""):
        q = q.where(Device.site_id == int(f["site_id"]))
    if f.get("device_ids"):
        q = q.where(Device.id.in_([int(i) for i in f["device_ids"]][:2000]))
    rows = (await db.execute(q)).all()
    loc = normalise_location(f.get("location")) if f.get("location") else None
    ids = {i for i, l in rows if loc is None or normalise_location(l) == loc}
    if f.get("group_id") not in (None, ""):
        ids &= (await load_membership(db)).get(int(f["group_id"]), set())
    visible = await allowed_device_ids(db, user)
    if visible is not None:
        ids &= visible
    return ids


def window(config: dict, filters: dict | None) -> tuple[datetime, datetime, str]:
    period = (filters or {}).get("period") or config.get("period") or "24h"
    if period not in PERIODS:
        raise WidgetError(f"Unknown period {period!r}")
    end = datetime.now(timezone.utc)
    return end - PERIODS[period], end, period


async def _devices(db, ids) -> dict[int, dict]:
    from app.models.device import Device
    from app.models.geo import Site
    if not ids:
        return {}
    rows = (await db.execute(select(Device, Site.name).outerjoin(Site, Site.id == Device.site_id)
                             .where(Device.id.in_(ids)))).all()
    return {d.id: {"label": d.label, "ip_address": d.ip_address, "vendor": d.vendor or "Unknown",
                   "device_type": d.device_type or "Unclassified",
                   "location": (d.location or "").strip() or "No location",
                   "site": site or "No site",
                   "status": d.status if d.status in ("up", "down") else "unknown"}
            for d, site in rows}


def _sort_limit(rows: list[dict], config: dict, default_limit: int, cap: int,
                default_order: str = "desc") -> list[dict]:
    search = (config.get("search") or "").strip().lower()
    if search:
        rows = [r for r in rows if search in str(r.get("label", "")).lower()]
    key = config.get("sort") or "value"
    rev = (config.get("order") or default_order) == "desc"
    rows.sort(key=lambda r: (r.get(key) is None, r.get(key) if not isinstance(r.get(key), str)
                             else r.get(key).lower()), reverse=False)
    if rev:
        present = [r for r in rows if r.get(key) is not None][::-1]
        rows = present + [r for r in rows if r.get(key) is None]
    limit = max(1, min(int(config.get("limit") or default_limit), cap))
    return rows[:limit]


def _rows_out(rows, config, columns, unit=None) -> dict:
    th = config.get("thresholds")
    for r in rows:
        r["level"] = level_for(r.get("value"), th)
    keep = config.get("columns")
    if keep:
        columns = [c for c in columns if c["key"] in keep or c["key"] == "label"]
    return {"kind": "rows", "columns": columns, "rows": rows, "unit": unit}


def _value_out(value, config, unit=None, **extra) -> dict:
    v = None if value is None else round(float(value), 4)
    out = {"kind": "value", "value": v, "unit": unit,
           "level": level_for(v, config.get("thresholds")), **extra}
    out.setdefault("min", config.get("min", 0))
    out.setdefault("max", config.get("max", 100 if unit == "%" else None))
    return out


# ── metric ────────────────────────────────────────────────────────────────

async def _metric(db, wtype, config, ids, start, end):
    from app.metrics.query import series_rows
    metric = config.get("metric")
    if not metric or len(metric) > 100:
        raise WidgetError("A metric widget needs a metric name")
    how = config.get("aggregation") or "avg"
    if how not in K.AGGREGATIONS:
        raise WidgetError(f"Unknown aggregation {how!r}")
    unit = UNITS.get(metric)
    if not ids:
        return _empty(wtype, unit)
    if wtype in ("tile", "gauge"):
        v, n = await K.metric_value(db, metric, how, start, end, ids)
        return _value_out(v, config, unit, samples=n)
    rows = await series_rows(db, pick_tier(start, end), start, end, device_ids=sorted(ids),
                             metric_names=[metric])
    devs = await _devices(db, {r.device_id for r in rows})
    gb = config.get("group_by") or ("device" if wtype in ("line", "area", "topn", "table", "bar")
                                    else "vendor")
    by_series: dict = defaultdict(list)
    for r in rows:
        by_series[(r.device_id, r.label_hash)].append(r)

    def series_label(dev_id, rs):
        d = devs.get(dev_id, {}).get("label", f"#{dev_id}")
        lbl = rs[-1].labels or {}
        sub = lbl.get("interface") or lbl.get("mount") or lbl.get("probe") or lbl.get("class")
        return f"{d} · {sub}" if sub else d

    def agg(rs):
        if how == "max":
            return max(r.max for r in rs)
        if how == "min":
            return min(r.min for r in rs)
        if how == "last":
            return max(rs, key=lambda r: r.last_at).last
        if how == "p95":
            return K.p95([r.avg for r in rs])
        n = sum(r.samples for r in rs) or 1
        return sum(r.avg * r.samples for r in rs) / n

    if wtype in ("line", "area"):
        if gb == "none":
            buckets: dict = defaultdict(list)
            for r in rows:
                buckets[r.bucket].append(r.avg)
            combine = sum if how == "sum" else (lambda xs: sum(xs) / len(xs))
            pts = [[b.isoformat(), round(combine(v), 4)] for b, v in sorted(buckets.items())]
            return {"kind": "series", "unit": unit,
                    "series": [{"key": "all", "label": f"All devices ({how})", "points": pts}]}
        ranked = sorted(by_series.items(), key=lambda kv: -(agg(kv[1]) or 0))
        if (config.get("order") or "desc") == "asc":
            ranked = ranked[::-1]
        search = (config.get("search") or "").lower()
        out = []
        for (dev_id, lh), rs in ranked:
            label = series_label(dev_id, rs)
            if search and search not in label.lower():
                continue
            out.append({"key": f"{dev_id}:{lh}", "label": label, "device_id": dev_id,
                        "points": [[r.bucket.isoformat(), round(r.avg, 4)] for r in rs]})
            if len(out) >= min(int(config.get("limit") or 5), MAX_SERIES):
                break
        return {"kind": "series", "unit": unit, "series": out}

    # Rows: one per series (device/interface), or per attribute group.
    per_series = [{"device_id": dev_id, "label": series_label(dev_id, rs), "value": agg(rs),
                   **{k: devs.get(dev_id, {}).get(k) for k in ("vendor", "device_type",
                                                                "location", "site", "status")}}
                  for (dev_id, lh), rs in by_series.items()]
    if gb in ("device", "interface"):
        if gb == "device":
            merged: dict = {}
            for s in per_series:
                m = merged.setdefault(s["device_id"], {**s, "label": devs.get(
                    s["device_id"], {}).get("label", s["label"]), "_v": []})
                m["_v"].append(s["value"])
            per_series = [{**{k: v for k, v in m.items() if k != "_v"},
                           "value": K.aggregate(m["_v"], "sum" if how == "sum" else
                                                "max" if how == "max" else
                                                "min" if how == "min" else "avg")}
                          for m in merged.values()]
        out = per_series
    elif gb in ("vendor", "device_type", "location", "site", "status"):
        groups: dict = defaultdict(list)
        for s in per_series:
            groups[s.get(gb) or "Unknown"].append(s["value"])
        combine = how if how in ("sum", "max", "min") else "avg"
        out = [{"label": g, "value": K.aggregate(v, combine), "count": len(v)}
               for g, v in groups.items()]
    else:
        raise WidgetError(f"group_by {gb!r} does not apply to metrics")
    for r in out:
        r["value"] = None if r["value"] is None else round(r["value"], 4)
    cap = MAX_TOPN if wtype in ("topn", "bar", "pie") else MAX_TABLE
    out = _sort_limit(out, config, 10 if wtype != "table" else 100, cap)
    cols = [{"key": "label", "label": "Name"}, {"key": "value", "label": f"{metric} ({how})"}]
    if gb == "device" and wtype == "table":
        cols += [{"key": k, "label": k.replace("_", " ").title()}
                 for k in ("vendor", "device_type", "location", "status")]
    return _rows_out(out, config, cols, unit)


def _empty(wtype, unit=None):
    if wtype in ("tile", "gauge", "kpi"):
        return {"kind": "value", "value": None, "unit": unit, "level": None,
                "min": 0, "max": 100 if unit == "%" else None}
    if wtype in ("line", "area"):
        return {"kind": "series", "series": [], "unit": unit}
    return {"kind": "rows", "columns": [], "rows": [], "unit": unit}


# ── availability ──────────────────────────────────────────────────────────

async def _availability(db, wtype, config, ids, start, end):
    from app.availability.service import availability_trend, device_availability
    if not ids:
        return _empty(wtype, "%")
    if wtype in ("line", "area"):
        t = await availability_trend(db, start, end, max_buckets=30, device_ids=sorted(ids))
        pts = [[b["from"].isoformat(), b["availability_pct"]] for b in t["buckets"]
               if b["availability_pct"] is not None]
        return {"kind": "series", "unit": "%",
                "series": [{"key": "availability", "label": "Availability", "points": pts}]}
    per = await device_availability(db, start, end, sorted(ids))
    per.pop("_window", None)
    measured = {i: v for i, v in per.items() if v.get("evidence")}
    if wtype in ("tile", "gauge"):
        v = (sum(m["availability_pct"] for m in measured.values()) / len(measured)
             if measured else None)
        return _value_out(v, config, "%", devices=len(measured))
    devs = await _devices(db, set(measured))
    gb = config.get("group_by") or ("device" if wtype in ("topn", "table") else "band")
    rows = [{"device_id": i, "label": devs.get(i, {}).get("label", f"#{i}"),
             "value": round(v["availability_pct"], 3), "outages": v.get("outages"),
             "down_seconds": round(v.get("down_seconds") or 0),
             **{k: devs.get(i, {}).get(k) for k in ("vendor", "device_type", "location", "site")}}
            for i, v in measured.items()]
    if gb == "band" or (wtype == "pie" and gb == "device"):
        bands = {"≥ 99.9 %": 0, "99 – 99.9 %": 0, "95 – 99 %": 0, "< 95 %": 0}
        for r in rows:
            v = r["value"]
            bands["≥ 99.9 %" if v >= 99.9 else "99 – 99.9 %" if v >= 99 else
                  "95 – 99 %" if v >= 95 else "< 95 %"] += 1
        bands["No evidence"] = len(ids) - len(rows)
        out = [{"label": k, "value": v} for k, v in bands.items()]
        return _rows_out(out, config, [{"key": "label", "label": "Band"},
                                       {"key": "value", "label": "Devices"}])
    if gb in ("vendor", "device_type", "location", "site"):
        groups: dict = defaultdict(list)
        for r in rows:
            groups[r.get(gb) or "Unknown"].append(r["value"])
        rows = [{"label": g, "value": round(sum(v) / len(v), 3), "count": len(v)}
                for g, v in groups.items()]
    rows = _sort_limit(rows, config, 10 if wtype != "table" else 100,
                       MAX_TOPN if wtype != "table" else MAX_TABLE, default_order="asc")
    cols = [{"key": "label", "label": "Name"}, {"key": "value", "label": "Availability %"}]
    if gb == "device":
        cols += [{"key": "outages", "label": "Outages"}, {"key": "down_seconds", "label": "Down (s)"}]
    return _rows_out(rows, config, cols, "%")


# ── alarms ────────────────────────────────────────────────────────────────

async def _alarms(db, wtype, config, ids, start, end):
    """Open, unsuppressed alarms (suppressed ones are never counted, as in
    the Alarms list); line charts count alarms raised per bucket."""
    from app.models.active_alert import ActiveAlert
    from app.models.device import Device
    sev = [s.lower() for s in (config.get("severity") or []) if s]
    base = [ActiveAlert.device_id.in_(sorted(ids) or [-1])]
    if sev:
        base.append(ActiveAlert.severity.in_(sev))
    if wtype in ("line", "area"):
        step = max(300, int((end - start).total_seconds() // 60))
        bucket = func.to_timestamp(func.floor(func.extract("epoch", ActiveAlert.triggered_at)
                                              / step) * step)
        b = bucket.label("b")
        rows = (await db.execute(select(b, ActiveAlert.severity, func.count())
                                 .where(*base, ActiveAlert.triggered_at >= start,
                                        ActiveAlert.state != "suppressed")
                                 .group_by(b, ActiveAlert.severity).order_by(b))).all()
        series: dict = defaultdict(list)
        for b, s, n in rows:
            series[s].append([b.isoformat(), n])
        return {"kind": "series", "unit": "alarms",
                "series": [{"key": s, "label": s.title(), "points": p}
                           for s, p in sorted(series.items(), key=lambda kv: SEVERITY_RANK.get(kv[0], 9))]}
    open_ = base + [ActiveAlert.resolved_at.is_(None), ActiveAlert.state == "active"]
    if wtype in ("tile", "gauge"):
        n = (await db.execute(select(func.count()).select_from(ActiveAlert).where(*open_))).scalar()
        return _value_out(n or 0, config, "alarms", max=config.get("max"))
    gb = config.get("group_by") or ("severity" if wtype in ("pie", "bar") else "none")
    if wtype in ("alarms", "table") and gb in ("none", None):
        q = (select(ActiveAlert, Device.display_name, Device.hostname, Device.ip_address)
             .outerjoin(Device, Device.id == ActiveAlert.device_id).where(*open_))
        if config.get("search"):
            q = q.where(ActiveAlert.message.ilike(f"%{config['search'].strip()}%"))
        rank = case(SEVERITY_RANK, value=ActiveAlert.severity, else_=9)
        q = q.order_by(rank, ActiveAlert.triggered_at.desc())
        q = q.limit(max(1, min(int(config.get("limit") or 50), MAX_TABLE)))
        rows = [{"id": a.id, "label": a.message, "severity": a.severity,
                 "device_id": a.device_id, "device": dn or hn or ip,
                 "triggered_at": a.triggered_at.isoformat() if a.triggered_at else None,
                 "acknowledged": a.acknowledged_at is not None, "count": a.count,
                 "level": {"critical": "red", "major": "red", "minor": "amber",
                           "warning": "amber"}.get(a.severity, "info")}
                for a, dn, hn, ip in (await db.execute(q)).all()]
        return {"kind": "rows", "rows": rows, "columns": [
            {"key": "severity", "label": "Severity"}, {"key": "device", "label": "Device"},
            {"key": "label", "label": "Message"}, {"key": "triggered_at", "label": "Raised"},
            {"key": "acknowledged", "label": "Ack"}]}
    if gb == "severity":
        rows = [{"label": s, "value": n} for s, n in (await db.execute(
            select(ActiveAlert.severity, func.count()).where(*open_)
            .group_by(ActiveAlert.severity))).all()]
        rows.sort(key=lambda r: SEVERITY_RANK.get(r["label"], 9))
        for r in rows:
            r["label"] = r["label"].title()
        return _rows_out(rows, config, [{"key": "label", "label": "Severity"},
                                        {"key": "value", "label": "Open alarms"}])
    per_dev = dict((await db.execute(select(ActiveAlert.device_id, func.count()).where(*open_)
                                     .group_by(ActiveAlert.device_id))).all())
    devs = await _devices(db, set(per_dev))
    if gb in ("device", "none"):
        rows = [{"device_id": i, "label": devs.get(i, {}).get("label", f"#{i}"), "value": n}
                for i, n in per_dev.items()]
    else:
        groups: dict = defaultdict(int)
        for i, n in per_dev.items():
            groups[devs.get(i, {}).get(gb) or "Unknown"] += n
        rows = [{"label": g, "value": n} for g, n in groups.items()]
    rows = _sort_limit(rows, config, 10, MAX_TOPN if wtype != "table" else MAX_TABLE)
    return _rows_out(rows, config, [{"key": "label", "label": "Name"},
                                    {"key": "value", "label": "Open alarms"}])


# ── devices ───────────────────────────────────────────────────────────────

async def _devices_source(db, wtype, config, ids):
    devs = await _devices(db, ids)
    if wtype in ("tile", "gauge"):
        m = config.get("measure") or ("up_pct" if wtype == "gauge" else "total")
        v, total = await K.device_measure(db, ids, m)
        return _value_out(v if total or m != "up_pct" else None, config,
                          "%" if m == "up_pct" else "devices", total=total)
    gb = config.get("group_by") or "status"
    if wtype == "table" and gb in ("device", "none"):
        rows = [{"device_id": i, **d, "value": None} for i, d in devs.items()]
        rows = _sort_limit(rows, {**config, "sort": config.get("sort") or "label",
                                  "order": config.get("order") or "asc"}, 100, MAX_TABLE)
        return _rows_out(rows, config, [{"key": "label", "label": "Device"},
                                        {"key": "ip_address", "label": "IP"},
                                        {"key": "status", "label": "Status"},
                                        {"key": "vendor", "label": "Vendor"},
                                        {"key": "device_type", "label": "Type"},
                                        {"key": "location", "label": "Location"}])
    if gb not in ("status", "vendor", "device_type", "location", "site"):
        raise WidgetError(f"group_by {gb!r} does not apply to devices")
    groups: dict = defaultdict(int)
    for d in devs.values():
        groups[d.get(gb) or "Unknown"] += 1
    rows = [{"label": g, "value": n} for g, n in groups.items()]
    rows = _sort_limit(rows, config, 20, MAX_TOPN if wtype != "table" else MAX_TABLE)
    return _rows_out(rows, config, [{"key": "label", "label": gb.replace("_", " ").title()},
                                    {"key": "value", "label": "Devices"}])


# ── qos / lifecycle / kpi ─────────────────────────────────────────────────

async def _qos(db, wtype, config, ids):
    from app.models.device import Device
    from app.models.telemetry import QosProbe
    key = config.get("metric") or "loss_pct"
    key = key.removeprefix("qos_")
    q = (select(QosProbe, Device.display_name, Device.hostname, Device.ip_address)
         .join(Device, Device.id == QosProbe.device_id)
         .where(QosProbe.device_id.in_(sorted(ids) or [-1])).limit(5000))
    probes = (await db.execute(q)).all()
    if wtype in ("tile", "gauge"):
        if config.get("measure") == "failing" or wtype == "tile" and not config.get("metric"):
            return _value_out(sum(1 for p, *_ in probes if p.last_ok is False), config, "probes",
                              total=len(probes), max=None)
        vals = [p.last_values.get(key) for p, *_ in probes if (p.last_values or {}).get(key) is not None]
        return _value_out(K.aggregate(vals, config.get("aggregation") or "avg"), config,
                          UNITS.get(f"qos_{key}"))
    gb = config.get("group_by") or "none"
    if gb in ("source", "op_type"):
        groups: dict = defaultdict(int)
        for p, *_ in probes:
            groups[getattr(p, gb)] += 1
        rows = [{"label": g, "value": n} for g, n in groups.items()]
        return _rows_out(_sort_limit(rows, config, 20, MAX_TOPN), config,
                         [{"key": "label", "label": gb}, {"key": "value", "label": "Probes"}])
    rows = [{"label": f"{dn or hn or ip} · {p.name or p.probe_key}", "device_id": p.device_id,
             "source": p.source, "op_type": p.op_type, "target": p.target,
             "ok": p.last_ok, "value": (p.last_values or {}).get(key),
             **{k: (p.last_values or {}).get(k) for k in ("rtt_ms", "jitter_ms", "loss_pct")}}
            for p, dn, hn, ip in probes]
    rows = _sort_limit(rows, config, 10 if wtype != "table" else 100,
                       MAX_TOPN if wtype != "table" else MAX_TABLE)
    return _rows_out(rows, config, [
        {"key": "label", "label": "Probe"}, {"key": "source", "label": "Source"},
        {"key": "op_type", "label": "Type"}, {"key": "rtt_ms", "label": "RTT ms"},
        {"key": "jitter_ms", "label": "Jitter ms"}, {"key": "loss_pct", "label": "Loss %"},
        {"key": "value", "label": key}], UNITS.get(f"qos_{key}"))


async def _lifecycle(db, wtype, config, ids):
    from app.api.routes.lifecycle import device_lifecycle_rows
    rows = await device_lifecycle_rows(db, ids)
    if wtype in ("tile", "gauge"):
        st = config.get("status") or "end_of_support"
        return _value_out(sum(1 for r in rows if r["status"] == st), config, "devices",
                          max=len(ids) or None, status=st)
    if wtype == "table":
        out = [{**r, "label": r["device"], "value": None,
                "level": {"end_of_support": "red", "end_of_sale": "amber",
                          "announced": "info"}.get(r["status"], "green")}
               for r in rows][:max(1, min(int(config.get("limit") or 100), MAX_TABLE))]
        for r in out:
            for k in ("end_of_sale", "last_day_of_support", "end_of_security"):
                r[k] = r[k].isoformat() if r.get(k) else None
        return {"kind": "rows", "rows": out, "columns": [
            {"key": "label", "label": "Device"}, {"key": "model", "label": "Model"},
            {"key": "status", "label": "Status"}, {"key": "end_of_sale", "label": "End of sale"},
            {"key": "last_day_of_support", "label": "Last day of support"},
            {"key": "replacement", "label": "Replacement"}]}
    groups: dict = defaultdict(int)
    for r in rows:
        groups[r["status"]] += 1
    groups["no_record"] = len(ids) - len(rows)
    out = [{"label": k.replace("_", " ").title(), "key": k, "value": v} for k, v in groups.items()]
    return _rows_out(out, config, [{"key": "label", "label": "Status"},
                                   {"key": "value", "label": "Devices"}])


async def _kpi(db, wtype, config, ids, user):
    from app.models.dashboards import KpiDefinition
    if wtype == "table" and not config.get("kpi_id"):
        kpis = (await db.execute(select(KpiDefinition).order_by(KpiDefinition.name)
                                 .limit(100))).scalars().all()
        rows = []
        for k in kpis:
            e = await K.evaluate(db, k, await kpi_scope(db, user, k, ids))
            rows.append({"label": k.name, "value": e["value"], "target": e["target"],
                         "zone": e["zone"], "level": e["zone"], "unit": k.unit,
                         "previous": e["previous"]["value"], "previous_zone": e["previous"]["zone"],
                         "period": k.period, "kpi_id": k.id})
        return {"kind": "rows", "rows": rows, "columns": [
            {"key": "label", "label": "KPI"}, {"key": "value", "label": "Value"},
            {"key": "target", "label": "Target"}, {"key": "zone", "label": "Zone"},
            {"key": "previous", "label": "Previous period"}]}
    k = await db.get(KpiDefinition, int(config.get("kpi_id") or 0))
    if k is None:
        raise WidgetError("Choose a KPI")
    e = await K.evaluate(db, k, await kpi_scope(db, user, k, ids))
    lo, hi = sorted((e["red"], e["target"]))
    pad = (hi - lo) * 0.25 or 1
    return {"kind": "value", "value": e["value"], "unit": k.unit, "level": e["zone"],
            "zone": e["zone"], "target": e["target"], "amber": e["amber"], "red": e["red"],
            "direction": e["direction"], "min": config.get("min", lo - pad),
            "max": config.get("max", hi + pad), "kpi": _jsonable(e)}


def _jsonable(e: dict) -> dict:
    out = {}
    for k, v in e.items():
        out[k] = _jsonable(v) if isinstance(v, dict) else v.isoformat() if isinstance(v, datetime) else v
    return out


async def kpi_scope(db, user, kpi, base_ids: set[int] | None = None) -> set[int]:
    """The KPI's own scope filters, intersected with what the viewer sees
    (and with the dashboard's scope when shown on one)."""
    scope = {k: v for k, v in (kpi.scope or {}).items() if k in FILTER_KEYS}
    ids = await scope_ids(db, user, scope)
    return ids & base_ids if base_ids is not None else ids


# ── entry point ───────────────────────────────────────────────────────────

async def widget_data(db: AsyncSession, user, wtype: str, config: dict | None,
                      filters: dict | None = None) -> dict:
    config = dict(config or {})
    if wtype not in WIDGET_TYPES:
        raise WidgetError(f"Unknown widget type {wtype!r}")
    source = config.get("source") or {"alarms": "alarms", "map": "devices",
                                      "kpi": "kpi"}.get(wtype, "metric")
    if source not in SOURCES:
        raise WidgetError(f"Unknown source {source!r}")
    gb = config.get("group_by")
    if gb is not None and gb not in GROUP_BY:
        raise WidgetError(f"Unknown group_by {gb!r}")
    ids = await scope_ids(db, user, filters)
    if wtype == "map":
        return await _map(db, user, ids)
    if wtype == "kpi" or source == "kpi":
        return await _kpi(db, wtype, config, ids, user)
    if wtype == "alarms":
        source = "alarms"
    start, end, period = window(config, filters)
    if source == "metric":
        out = await _metric(db, wtype, config, ids, start, end)
    elif source == "availability":
        out = await _availability(db, wtype, config, ids, start, end)
    elif source == "alarms":
        out = await _alarms(db, wtype, config, ids, start, end)
    elif source == "devices":
        out = await _devices_source(db, wtype, config, ids)
    elif source == "qos":
        out = await _qos(db, wtype, config, ids)
    else:
        out = await _lifecycle(db, wtype, config, ids)
    out["period"] = period
    out["window"] = {"start": start.isoformat(), "end": end.isoformat()}
    out["devices_in_scope"] = len(ids)
    return out


async def _map(db, user, ids):
    """Sites and placed devices, as the Geo view draws them, limited to
    the dashboard's device scope."""
    from app.api.routes.geo import geo_view
    v = await geo_view(db=db, user=user)
    devices = [d for d in v["devices"] if d["id"] in ids]
    site_ids = {d["site_id"] for d in devices if d.get("site_id")}
    sites = [s for s in v["sites"] if s["id"] in site_ids]
    links = [l for l in v["site_links"] if l["site_a_id"] in site_ids and l["site_b_id"] in site_ids]
    return {"kind": "map", "sites": sites, "devices": devices, "site_links": links,
            "tiles": v["tiles"], "devices_in_scope": len(ids)}
