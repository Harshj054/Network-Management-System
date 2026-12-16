"""Statistical (sigma) thresholds (Task 4.2, RFP #7).

A `BaselineProfile` says, per metric and scope:

* **resolution** — the bucket size the history is read at (5-minute or
  hourly rollups) and the span the current value is averaged over;
* **lookback** — how many days of history make the baseline;
* **method** — one baseline per hour of the week (IST), or one rolling
  baseline for all hours;
* **evaluation frequency** — how often the current value is compared;
* **sigma multiplier and polarity** — raise when the value leaves
  mean + k·σ (rising), mean − k·σ (falling) or either (both);
* **reset point** — clear only once the value is back inside mean ± r·σ
  (r ≤ k), so a value hovering at the edge does not flap.

Baselines are cached in `metric_baselines` and recomputed at most hourly
(set-based SQL, nothing is pulled into Python). The open alarm itself is the
"set" state, so a restart neither raises twice nor forgets.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from app.alarms.contract import AlarmEvent, Severity, clear_alarm, raise_alarm
from app.core import realtime

log = logging.getLogger("nms.baseline")

SOURCE = "baseline"
IST = ZoneInfo("Asia/Kolkata")
RECOMPUTE_EVERY = timedelta(hours=1)
TABLE = {"5m": "metric_rollups_5m", "1h": "metric_rollups_1h"}
SPAN = {"5m": timedelta(minutes=5), "1h": timedelta(hours=1)}
ROLLING = -1
# Hour of the week, Monday 00:00 IST = 0. IST is UTC+5:30, so each UTC hour
# bucket straddles two IST hours; a bucket (and any moment in it) belongs to
# the IST hour at the bucket's middle. Python and SQL must agree on this.
# (Epoch arithmetic, not date_trunc: date_trunc follows the session time zone.)
_MID = ("to_timestamp(floor(extract(epoch from bucket) / 3600) * 3600 + 1800)"
        " AT TIME ZONE 'Asia/Kolkata'")
_SLOT_SQL = (f"((extract(isodow from {_MID})::int - 1) * 24"
             f" + extract(hour from {_MID})::int)")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def slot_of(at: datetime, method: str) -> int:
    if method == "rolling":
        return ROLLING
    mid = at.astimezone(timezone.utc).replace(minute=30, second=0, microsecond=0)
    local = mid.astimezone(IST)
    return local.weekday() * 24 + local.hour


def slot_text(slot: int) -> str:
    if slot == ROLLING:
        return "all hours"
    days = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    return f"{days[slot // 24]} {slot % 24:02d}:00 IST"


def glob_to_like(pattern: str) -> str:
    out = pattern.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
    return out.replace("*", "%").replace("?", "_")


def bounds(mean: float, sd: float, k: float) -> tuple[float, float]:
    return mean - k * sd, mean + k * sd


def effective_sd(profile, sd: float) -> float:
    return max(sd or 0.0, profile.min_stddev or 0.0, 1e-9)


def judge(profile, value: float, mean: float, sd: float, firing: bool) -> str:
    """'set', 'reset' or 'hold' for one comparison."""
    sd = effective_sd(profile, sd)
    lo_set, hi_set = bounds(mean, sd, profile.sigma_set)
    lo_reset, hi_reset = bounds(mean, sd, profile.sigma_reset)
    up = profile.polarity in ("rising", "both")
    down = profile.polarity in ("falling", "both")
    if (up and value > hi_set) or (down and value < lo_set):
        return "set"
    if firing:
        inside = (not up or value <= hi_reset) and (not down or value >= lo_reset)
        return "reset" if inside else "hold"
    return "hold"


async def scope_ids(session, profile) -> list[int]:
    from app.alarms.pipeline import _load_scopes
    from app.models.device import Device
    q = select(Device.id).where(Device.is_hidden.isnot(True))
    if profile.scope_type == "device":
        q = q.where(Device.id == profile.scope_id)
    elif profile.scope_type == "critical":
        q = q.where(Device.is_critical.is_(True))
    ids = set((await session.execute(q)).scalars().all())
    if profile.scope_type in ("group", "branch"):
        scopes = await _load_scopes(session)
        ids = {d for d in ids if d in scopes and (
            (profile.scope_type == "group" and scopes[d].group_id == profile.scope_id)
            or (profile.scope_type == "branch" and profile.scope_id in scopes[d].branch_chain))}
    return sorted(ids)


def _label_clause(profile) -> str:
    if not profile.target_pattern:
        return ""
    return (" AND EXISTS (SELECT 1 FROM jsonb_each_text(labels) kv"
            " WHERE kv.value LIKE :pat)")


async def compute(session, profile, *, at: datetime | None = None) -> int:
    """Recompute and cache this profile's baselines. Returns rows written."""
    at = at or utcnow()
    ids = await scope_ids(session, profile)
    await session.execute(text("DELETE FROM metric_baselines WHERE profile_id = :p"),
                          {"p": profile.id})
    if ids:
        slot = _SLOT_SQL if profile.method == "hour_of_week" else str(ROLLING)
        sql = f"""
            INSERT INTO metric_baselines (profile_id, device_id, metric_name, label_hash,
                                          labels, slot, mean, stddev, samples, computed_at)
            SELECT :p, device_id, metric_name, label_hash, (array_agg(labels))[1],
                   {slot} AS s, avg(avg), coalesce(stddev_samp(avg), 0), count(*), :at
            FROM {TABLE[profile.resolution]}
            WHERE metric_name = :m AND bucket >= :since AND bucket < :at
              AND device_id = ANY(:ids){_label_clause(profile)}
            GROUP BY device_id, metric_name, label_hash, s
            HAVING count(*) >= :min"""
        params = {"p": profile.id, "m": profile.metric_name, "ids": ids, "at": at,
                  "since": at - timedelta(days=profile.lookback_days),
                  "min": max(profile.min_samples, 2)}
        if profile.target_pattern:
            params["pat"] = glob_to_like(profile.target_pattern)
        await session.execute(text(sql), params)
    profile.last_computed_at = at
    n = (await session.execute(text("SELECT count(*) FROM metric_baselines WHERE profile_id=:p"),
                               {"p": profile.id})).scalar()
    return int(n or 0)


@dataclass
class Reading:
    device_id: int
    label_hash: str
    labels: dict
    value: float
    mean: float
    stddev: float
    samples: int


async def readings(session, profile, at: datetime) -> list[Reading]:
    """Current value (mean of raw samples over one resolution span) against
    the baseline of the current slot, for every series that has both."""
    sql = f"""
        SELECT m.device_id, m.label_hash, b.labels, avg(m.metric_value) AS v,
               b.mean, b.stddev, b.samples
        FROM metrics m
        JOIN metric_baselines b
          ON b.profile_id = :p AND b.device_id = m.device_id
         AND b.label_hash = m.label_hash AND b.slot = :slot
        WHERE m.metric_name = :m AND m.timestamp > :since AND m.timestamp <= :at
        GROUP BY m.device_id, m.label_hash, b.labels, b.mean, b.stddev, b.samples"""
    rows = (await session.execute(text(sql), {
        "p": profile.id, "slot": slot_of(at, profile.method), "m": profile.metric_name,
        "since": at - SPAN[profile.resolution], "at": at})).all()
    return [Reading(d, h, dict(lb or {}), float(v), float(mu), float(sd), int(n))
            for d, h, lb, v, mu, sd, n in rows if v is not None]


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _obj(labels: dict) -> str:
    vals = [str(v) for k, v in labels.items() if k != "type"]
    return f" {'/'.join(vals)}" if vals else ""


async def evaluate(session, profile, *, at: datetime | None = None, redis=None) -> dict:
    from app.models.device import Device
    from app.sla.alarming import open_alarms
    at = at or utcnow()
    if profile.last_computed_at is None or at - profile.last_computed_at >= RECOMPUTE_EVERY:
        await compute(session, profile, at=at)
    ref = f"baseline:{profile.id}"
    open_now = {k: s for k, s in (await open_alarms(session, SOURCE)).items()
                if f":{ref}:" in k}
    names = {i: (n or h or ip) for i, n, h, ip in (await session.execute(
        select(Device.id, Device.display_name, Device.hostname, Device.ip_address))).all()}
    sev = Severity.parse(profile.severity)
    stats = {"series": 0, "raised": 0, "cleared": 0}
    seen = set()
    for r in await readings(session, profile, at):
        stats["series"] += 1
        ev = AlarmEvent(source=SOURCE, device_id=r.device_id, severity=sev, message="", at=at,
                        rule_ref=ref, labels=r.labels, metric_name=profile.metric_name,
                        value=r.value)
        seen.add(ev.dedup_key)
        firing = ev.dedup_key in open_now
        verdict = judge(profile, r.value, r.mean, r.stddev, firing)
        sd = effective_sd(profile, r.stddev)
        z = (r.value - r.mean) / sd
        where = f"{names.get(r.device_id, r.device_id)}{_obj(r.labels)}"
        if verdict == "set" and not firing:
            direction = "above" if r.value > r.mean else "below"
            msg = (f"{profile.metric_name} on {where} is {_fmt(r.value)}, {direction} its usual "
                   f"{_fmt(r.mean)} ± {profile.sigma_set:g}σ (σ {_fmt(sd)}, z {z:+.1f}) for "
                   f"{slot_text(slot_of(at, profile.method))} — {profile.name}")
            await raise_alarm(AlarmEvent(source=SOURCE, device_id=r.device_id, severity=sev,
                                         message=msg, at=at, rule_ref=ref, labels=r.labels,
                                         metric_name=profile.metric_name, value=r.value),
                              redis=redis)
            stats["raised"] += 1
            await realtime.publish(redis, realtime.RuleEvent(
                engine="baseline", ref_id=profile.id, device_id=r.device_id, state="firing",
                labels=r.labels, value=r.value, severity=sev.value))
        elif verdict == "reset":
            msg = (f"{profile.metric_name} on {where} back to {_fmt(r.value)}, within "
                   f"{_fmt(r.mean)} ± {profile.sigma_reset:g}σ")
            await clear_alarm(ev.dedup_key, at, msg, redis=redis)
            stats["cleared"] += 1
            await realtime.publish(redis, realtime.RuleEvent(
                engine="baseline", ref_id=profile.id, device_id=r.device_id, state="cleared",
                labels=r.labels, value=r.value, severity=sev.value))
    # Series with no baseline or no data now keep their alarm: a gap is not a
    # recovery. Only out-of-scope series are cleared.
    ids = set(await scope_ids(session, profile))
    for key in open_now:
        dev = key.split(":")[1]
        if dev.isdigit() and int(dev) not in ids and key not in seen:
            await clear_alarm(key, at, "No longer in the profile's scope", redis=redis)
            stats["cleared"] += 1
    profile.last_evaluated_at = at
    return stats


async def retire(session, profile_id: int, *, at: datetime | None = None, redis=None) -> int:
    from app.sla.alarming import open_alarms
    at = at or utcnow()
    keys = [k for k in await open_alarms(session, SOURCE) if f":baseline:{profile_id}:" in k]
    for k in keys:
        await clear_alarm(k, at, "Sigma profile disabled or deleted", redis=redis)
    return len(keys)


async def run_due(*, redis=None, at: datetime | None = None, only: int | None = None) -> dict:
    from app.core.database import AsyncSessionLocal
    from app.models.baseline import BaselineProfile
    at = at or utcnow()
    totals = {"profiles": 0, "raised": 0, "cleared": 0, "failed": 0}
    async with AsyncSessionLocal() as session:
        q = select(BaselineProfile.id, BaselineProfile.last_evaluated_at,
                   BaselineProfile.evaluate_every_s)
        q = q.where(BaselineProfile.id == only) if only is not None else q.where(
            BaselineProfile.enabled.is_(True))
        due = [pid for pid, last, every in (await session.execute(q)).all()
               if only is not None or last is None or (at - last).total_seconds() >= every - 5]
    for pid in due:
        async with AsyncSessionLocal() as session:
            p = await session.get(BaselineProfile, pid)
            if p is None:
                continue
            try:
                s = await evaluate(session, p, at=at, redis=redis)
                await session.commit()
                totals["profiles"] += 1
                totals["raised"] += s["raised"]
                totals["cleared"] += s["cleared"]
            except Exception:
                await session.rollback()
                log.exception("sigma profile %s failed", pid)
                totals["failed"] += 1
    return totals


async def band(session, *, device_id: int, metric_name: str, label_hash: str = "",
               start: datetime, end: datetime, profile_id: int | None = None) -> dict | None:
    """The baseline band over [start, end] for one series, for the charts:
    one point per resolution span, with mean and the set/reset bounds."""
    from app.models.baseline import BaselineProfile
    q = select(BaselineProfile).where(BaselineProfile.metric_name == metric_name)
    if profile_id is not None:
        q = q.where(BaselineProfile.id == profile_id)
    rows = (await session.execute(text(
        "SELECT profile_id, slot, mean, stddev, samples FROM metric_baselines "
        "WHERE device_id = :d AND metric_name = :m AND label_hash = :h"),
        {"d": device_id, "m": metric_name, "h": label_hash or ""})).all()
    by_profile: dict[int, dict[int, tuple]] = {}
    for pid, slot, mu, sd, n in rows:
        by_profile.setdefault(pid, {})[slot] = (mu, sd, n)
    if not by_profile:
        return None
    profiles = {p.id: p for p in (await session.execute(q)).scalars().all()
                if p.id in by_profile}
    if not profiles:
        return None
    p = profiles[min(profiles)]
    slots = by_profile[p.id]
    step = SPAN[p.resolution] if p.method == "hour_of_week" else timedelta(hours=1)
    if (end - start) / step > 2000:
        step = (end - start) / 2000
    t = start.replace(second=0, microsecond=0)
    points = []
    while t <= end:
        s = slots.get(slot_of(t, p.method))
        if s:
            mu, sd, _n = s
            sd2 = effective_sd(p, sd)
            lo, hi = bounds(mu, sd2, p.sigma_set)
            rlo, rhi = bounds(mu, sd2, p.sigma_reset)
            points.append({"t": t.isoformat(), "mean": mu,
                           "upper": hi if p.polarity != "falling" else None,
                           "lower": lo if p.polarity != "rising" else None,
                           "reset_upper": rhi if p.polarity != "falling" else None,
                           "reset_lower": rlo if p.polarity != "rising" else None})
        t += step
    return {"profile_id": p.id, "profile": p.name, "sigma_set": p.sigma_set,
            "sigma_reset": p.sigma_reset, "polarity": p.polarity, "method": p.method,
            "points": [pt for pt in points if all(
                v is None or math.isfinite(v) for v in pt.values() if not isinstance(v, str))]}
