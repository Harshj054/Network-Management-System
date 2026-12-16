"""SQL that turns raw samples (or a finer tier) into summary buckets.

Each builder returns a SELECT with the rollup column set:

    bucket, device_id, metric_name, label_hash, labels,
    samples, avg, min, max, last, last_at

The worker wraps it in INSERT ... ON CONFLICT DO UPDATE; the API runs it
as-is to summarise the stretch at the end of a chart that the worker has
not reached yet. Same SQL both ways, so a chart's last bucket matches what
the worker later stores for it.

Every builder takes the same optional filters, NULL meaning "everything":
:device_ids int[], :metric_names text[] (raw names for the raw builders,
rollup names for the tier builder), :label_hashes text[].
"""
from __future__ import annotations

from app.metrics.rates import DELTA_SQL
from app.metrics.tiers import (
    BYTE_COUNTERS, COUNTER_RATES, EXCLUDED_EXACT, EXCLUDED_PREFIXES, UTILISATION,
)

COLUMNS = ("bucket", "device_id", "metric_name", "label_hash", "labels",
           "samples", "avg", "min", "max", "last", "last_at")


def _filters(alias: str = "") -> str:
    p = f"{alias}." if alias else ""
    return f"""
        AND (CAST(:device_ids AS integer[]) IS NULL OR {p}device_id = ANY(CAST(:device_ids AS integer[])))
        AND (CAST(:label_hashes AS text[]) IS NULL OR {p}label_hash = ANY(CAST(:label_hashes AS text[])))
    """


def _bin(col: str) -> str:
    return f"date_bin(CAST(:width AS interval), {col}, CAST(:origin AS timestamptz))"


def _quoted(names) -> str:
    return ", ".join(f"'{n}'" for n in names)


# Gauges: everything except the counters, constants and per-process series.
RAW_GAUGES = f"""
    SELECT {_bin('timestamp')} AS bucket, device_id, metric_name, label_hash,
           (array_agg(labels ORDER BY timestamp DESC))[1] AS labels,
           count(*) AS samples,
           avg(metric_value) AS avg, min(metric_value) AS min, max(metric_value) AS max,
           (array_agg(metric_value ORDER BY timestamp DESC))[1] AS last,
           max(timestamp) AS last_at
    FROM metrics
    WHERE timestamp >= :start AND timestamp < :end
      AND metric_name NOT IN ({_quoted(EXCLUDED_EXACT)})
      {''.join(f"AND metric_name NOT LIKE '{p}%' " for p in EXCLUDED_PREFIXES)}
      AND (CAST(:metric_names AS text[]) IS NULL OR metric_name = ANY(CAST(:metric_names AS text[])))
      {_filters()}
    GROUP BY 1, 2, 3, 4
"""

_RATE_NAME = "CASE metric_name " + " ".join(
    f"WHEN '{c}' THEN '{r}'" for c, r in COUNTER_RATES.items()) + " END"
_UTIL_NAME = "CASE r.metric_name " + " ".join(
    f"WHEN '{r}' THEN '{u}'" for r, u in UTILISATION.items()) + " END"

# Counters become per-second rates (bit/s for octets), each sample paired
# with the one before it -- reaching back up to :gap before the range, so
# the first bucket has a rate too. Utilisation is the bit rate over the
# link's last known speed, capped at 100: a sample taken a little late
# divides two polls' worth of octets by slightly too short a time.
RAW_COUNTERS = f"""
    WITH s AS (
        SELECT timestamp, device_id, metric_name, label_hash, labels,
               metric_value AS v,
               lag(metric_value) OVER w AS prev_v,
               EXTRACT(EPOCH FROM timestamp - lag(timestamp) OVER w) AS dt
        FROM metrics
        WHERE metric_name IN ({_quoted(COUNTER_RATES)})
          AND timestamp >= CAST(:start AS timestamptz) - CAST(:gap AS interval)
          AND timestamp < :end
          AND (CAST(:metric_names AS text[]) IS NULL OR metric_name = ANY(CAST(:metric_names AS text[])))
          {_filters()}
        WINDOW w AS (PARTITION BY device_id, metric_name, label_hash ORDER BY timestamp)
    ),
    d AS (
        SELECT timestamp, device_id, metric_name, label_hash, labels, dt,
               {DELTA_SQL} AS delta
        FROM s
        WHERE timestamp >= :start AND prev_v IS NOT NULL
          AND dt > 0 AND dt <= EXTRACT(EPOCH FROM CAST(:gap AS interval))
    ),
    r AS (
        SELECT timestamp, device_id, {_RATE_NAME} AS metric_name, label_hash, labels,
               CASE WHEN metric_name IN ({_quoted(BYTE_COUNTERS)})
                    THEN delta * 8.0 / dt ELSE delta / dt END AS value,
               metric_name IN ({_quoted(BYTE_COUNTERS)}) AS is_bits
        FROM d
    ),
    rv AS (SELECT * FROM r WHERE NOT is_bits OR value <= :top),
    speed AS (
        SELECT DISTINCT ON (device_id, label_hash) device_id, label_hash, metric_value AS speed
        FROM metrics
        WHERE metric_name = 'if_speed_bps'
          AND timestamp >= CAST(:start AS timestamptz) - CAST(:gap AS interval)
          AND timestamp < :end
          {_filters()}
        ORDER BY device_id, label_hash, timestamp DESC
    ),
    allr AS (
        SELECT timestamp, device_id, metric_name, label_hash, labels, value FROM rv
        UNION ALL
        SELECT r.timestamp, r.device_id, {_UTIL_NAME}, r.label_hash, r.labels,
               LEAST(r.value / sp.speed * 100.0, 100.0)
        FROM rv r JOIN speed sp USING (device_id, label_hash)
        WHERE r.is_bits AND sp.speed > 0
    )
    SELECT {_bin('timestamp')} AS bucket, device_id, metric_name, label_hash,
           (array_agg(labels ORDER BY timestamp DESC))[1] AS labels,
           count(*) AS samples,
           avg(value) AS avg, min(value) AS min, max(value) AS max,
           (array_agg(value ORDER BY timestamp DESC))[1] AS last,
           max(timestamp) AS last_at
    FROM allr
    GROUP BY 1, 2, 3, 4
"""


def from_tier(source_table: str) -> str:
    """Coarser buckets from a finer tier. Averages are weighted by sample
    count, so an hour with a 5-minute gap is not skewed by it."""
    return f"""
        SELECT {_bin('bucket')} AS bucket, device_id, metric_name, label_hash,
               (array_agg(labels ORDER BY last_at DESC))[1] AS labels,
               sum(samples)::int AS samples,
               sum(avg * samples) / NULLIF(sum(samples), 0) AS avg,
               min(min) AS min, max(max) AS max,
               (array_agg(last ORDER BY last_at DESC))[1] AS last,
               max(last_at) AS last_at
        FROM {source_table}
        WHERE bucket >= :start AND bucket < :end
          AND (CAST(:metric_names AS text[]) IS NULL OR metric_name = ANY(CAST(:metric_names AS text[])))
          {_filters()}
        GROUP BY 1, 2, 3, 4
    """


def upsert(target_table: str, select_sql: str) -> str:
    cols = ", ".join(COLUMNS)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in COLUMNS[4:])
    return f"""
        INSERT INTO {target_table} ({cols})
        SELECT {cols} FROM ({select_sql}) AS src
        ON CONFLICT (bucket, device_id, metric_name, label_hash) DO UPDATE SET {updates}
    """


def no_filters() -> dict:
    return {"device_ids": None, "metric_names": None, "label_hashes": None}
