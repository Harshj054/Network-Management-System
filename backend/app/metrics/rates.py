"""Turning cumulative counters into rates: one definition, shared by the
bandwidth chart (routes/metrics.py) and the rollups (app/metrics/rollup_sql.py),
so the live chart and the weekly summary can never disagree about what a
counter wrap or a reboot looks like.

  1. Counters wrap. A 32-bit counter resets to zero at 4.29 GB; where both
     samples are under that ceiling the wrap is taken to be 32-bit, else 64.
  2. Counters also reset on reboot, which looks like a wrap for one sample.
     A corrected delta implying more than TOP_SPEED_BPS is a reset, and the
     sample is dropped rather than drawn as a spike that never happened.
  3. Samples further apart than the gap are on opposite sides of an outage;
     the average between them is meaningless and is dropped.
"""
COUNTER32_MAX = 2 ** 32
COUNTER64_MAX = 2 ** 64
# Nothing in this estate is faster than 10 Gbit/s.
TOP_SPEED_BPS = 10_000_000_000

# Expects columns `v` and `prev_v` and parameters :c32 and :c64.
DELTA_SQL = """
    CASE
        WHEN v >= prev_v THEN v - prev_v
        WHEN prev_v < :c32 AND v < :c32 THEN v + :c32 - prev_v
        ELSE v + :c64 - prev_v
    END
"""

RATE_PARAMS = {"c32": COUNTER32_MAX, "c64": COUNTER64_MAX, "top": TOP_SPEED_BPS}


def delta(v: float, prev_v: float) -> float:
    """DELTA_SQL in Python, for live rates at poll time (threshold engine)."""
    if v >= prev_v:
        return v - prev_v
    if prev_v < COUNTER32_MAX and v < COUNTER32_MAX:
        return v + COUNTER32_MAX - prev_v
    return v + COUNTER64_MAX - prev_v


def counter_rate(v: float, prev_v: float, dt: float, *, is_bytes: bool,
                 gap: float) -> float | None:
    """Per-second rate between two samples (bit/s for byte counters), or
    None where the rollups would drop the pair too: no time passed, the
    samples straddle an outage, or the "wrap" is really a reset."""
    if dt <= 0 or dt > gap:
        return None
    rate = delta(v, prev_v) / dt
    if is_bytes:
        rate *= 8.0
        if rate > TOP_SPEED_BPS:
            return None
    return rate
