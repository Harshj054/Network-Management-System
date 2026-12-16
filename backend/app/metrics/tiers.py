"""Rollup tiers, retention and chart presets (RFP #23).

Three summary tiers sit beside the raw `metrics` table. Each bucket keeps
avg, min, max and the last value, so a short spike survives into the
weekly and yearly views as the top of the band instead of being averaged
away.

Every tier is binned from 00:00 IST (Asia/Kolkata, UTC+05:30, no DST). For
5-minute and 1-hour buckets that only matters for the hour -- an hourly
bucket is 14:00-15:00 IST, not 14:30-15:30 -- and it makes the daily
bucket an Indian calendar day.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")
# The origin every bucket is binned from: a midnight in IST.
ORIGIN = datetime(2000, 1, 1, tzinfo=IST)


@dataclass(frozen=True)
class Tier:
    key: str
    table: str
    width: timedelta
    source: str              # "raw" or the key of the tier it is rolled from
    retention_env: str
    retention_default: int   # days

    @property
    def seconds(self) -> int:
        return int(self.width.total_seconds())

    @property
    def retention_days(self) -> int:
        return _env_days(self.retention_env, self.retention_default)


def _env_days(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(value, 1)


TIER_5M = Tier("5m", "metric_rollups_5m", timedelta(minutes=5), "raw",
               "METRICS_RETENTION_5M_DAYS", 35)
TIER_1H = Tier("1h", "metric_rollups_1h", timedelta(hours=1), "5m",
               "METRICS_RETENTION_1H_DAYS", 400)
TIER_1D = Tier("1d", "metric_rollups_1d", timedelta(days=1), "1h",
               "METRICS_RETENTION_1D_DAYS", 1825)
TIERS = (TIER_5M, TIER_1H, TIER_1D)
TIER_BY_KEY = {t.key: t for t in TIERS}


def raw_retention_days() -> int:
    """Raw samples. METRICS_RETENTION_DAYS is the older name and still works."""
    legacy = os.environ.get("METRICS_RETENTION_DAYS", "").strip()
    default = int(legacy) if legacy.isdigit() else 30
    return _env_days("METRICS_RETENTION_RAW_DAYS", default)


def retention_summary() -> dict[str, int]:
    return {"raw": raw_retention_days(), **{t.key: t.retention_days for t in TIERS}}


# ── What gets rolled up ─────────────────────────────────────────────────────

# Cumulative counters. Averaging a counter is meaningless, so they are
# rolled up as rates under a name of their own.
COUNTER_RATES = {
    "if_in_bytes": "if_in_bps",
    "if_out_bytes": "if_out_bps",
    "if_err_in": "if_err_in_rate",
    "if_err_out": "if_err_out_rate",
}
BYTE_COUNTERS = ("if_in_bytes", "if_out_bytes")
# Utilisation is worked out from the bit rate and the link speed.
UTILISATION = {"if_in_bps": "if_in_util_pct", "if_out_bps": "if_out_util_pct"}
DERIVED = tuple(COUNTER_RATES.values()) + tuple(UTILISATION.values())

# Raw series that are not rolled up: the counters themselves (their rates
# are), constants, and per-process series, whose PIDs churn into thousands
# of one-off series.
EXCLUDED_EXACT = tuple(COUNTER_RATES) + ("if_speed_bps", "storage_total_bytes")
EXCLUDED_PREFIXES = ("proc_",)


def is_rolled_up(metric_name: str) -> bool:
    if metric_name in DERIVED:
        return True
    return metric_name not in EXCLUDED_EXACT and not metric_name.startswith(EXCLUDED_PREFIXES)


def raw_sources(metric_name: str) -> tuple[str, ...]:
    """The raw series a (possibly derived) series is computed from."""
    for counter, rate in COUNTER_RATES.items():
        if metric_name == rate:
            return (counter,)
    for rate, util in UTILISATION.items():
        if metric_name == util:
            counter = next(c for c, r in COUNTER_RATES.items() if r == rate)
            return (counter, "if_speed_bps")
    return (metric_name,)


# ── Time arithmetic ─────────────────────────────────────────────────────────

def floor_to(at: datetime, width: timedelta) -> datetime:
    """The start of the bucket `at` falls in."""
    step = width.total_seconds()
    offset = (at - ORIGIN).total_seconds()
    return ORIGIN + timedelta(seconds=(offset // step) * step)


def ceil_to(at: datetime, width: timedelta) -> datetime:
    start = floor_to(at, width)
    return start if start == at else start + width


def ist_midnight(at: datetime) -> datetime:
    return floor_to(at, timedelta(days=1))


# ── Presets and tier choice ─────────────────────────────────────────────────

# Rolling windows ending now (decision 9). The tier for each is the one
# RFP #23 names: daily graph from 5-minute data, weekly and monthly from
# hourly, yearly from daily.
PRESETS = {
    "day": (timedelta(hours=24), "5m"),
    "week": (timedelta(days=7), "1h"),
    "month": (timedelta(days=30), "1h"),
    "year": (timedelta(days=365), "1d"),
}

RAW_MAX_SPAN = timedelta(hours=6)


def pick_tier(start: datetime, end: datetime) -> str:
    """raw | 5m | 1h | 1d for a free-form range: enough points to draw,
    never more than a few thousand per series."""
    span = end - start
    if span <= RAW_MAX_SPAN:
        return "raw"
    if span <= timedelta(hours=48):
        return "5m"
    if span <= timedelta(days=40):
        return "1h"
    return "1d"
