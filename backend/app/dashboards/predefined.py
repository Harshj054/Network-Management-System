"""The three read-only dashboards every installation has (Task 9.1).

Metric names are the ones the collectors write (app/collection/core) or the
rollup tiers derive (app/metrics/tiers.py): cpu_utilization,
memory_utilization, storage_used_pct, if_in_bps/if_out_bps,
if_in_util_pct/if_out_util_pct, ping_rtt_ms, ping_loss_pct and the Phase 8
qos_* series. Each can be cloned into an editable custom dashboard.
"""
from __future__ import annotations

GREEN_AMBER_RED_PCT_HIGH = [  # utilisation: high is bad
    {"op": "gte", "value": 90, "level": "red"},
    {"op": "gte", "value": 75, "level": "amber"},
    {"op": "lt", "value": 75, "level": "green"},
]
AVAIL_LEVELS = [
    {"op": "lt", "value": 99, "level": "red"},
    {"op": "lt", "value": 99.9, "level": "amber"},
    {"op": "gte", "value": 99.9, "level": "green"},
]


def _w(title, type_, x, y, w, h, **config):
    return {"title": title, "type": type_, "x": x, "y": y, "w": w, "h": h, "config": config}


PREDEFINED: dict[str, dict] = {
    "availability": {
        "name": "Availability",
        "description": "Reachability across the estate: availability, devices down and open alarms.",
        "widgets": [
            _w("Estate availability (7 days)", "gauge", 0, 0, 3, 3, source="availability",
               period="7d", thresholds=AVAIL_LEVELS),
            _w("Devices up", "gauge", 3, 0, 3, 3, source="devices", measure="up_pct",
               thresholds=AVAIL_LEVELS),
            _w("Devices down", "tile", 6, 0, 3, 3, source="devices", measure="down_count",
               thresholds=[{"op": "gt", "value": 0, "level": "red"},
                           {"op": "eq", "value": 0, "level": "green"}]),
            _w("Open alarms", "tile", 9, 0, 3, 3, source="alarms",
               thresholds=[{"op": "gt", "value": 0, "level": "amber"}]),
            _w("Availability trend (30 days)", "line", 0, 3, 8, 4, source="availability",
               period="30d"),
            _w("Devices by status", "pie", 8, 3, 4, 4, source="devices", group_by="status"),
            _w("Least available devices (7 days)", "topn", 0, 7, 6, 5, source="availability",
               period="7d", group_by="device", order="asc", limit=10, thresholds=AVAIL_LEVELS),
            _w("Open alarms", "alarms", 6, 7, 6, 5, source="alarms", limit=20),
            _w("Packet loss by device (24 h)", "topn", 0, 12, 6, 4, source="metric",
               metric="ping_loss_pct", aggregation="avg", period="24h", group_by="device",
               limit=10, thresholds=[{"op": "gte", "value": 5, "level": "red"},
                                     {"op": "gt", "value": 0, "level": "amber"}]),
            _w("Site map", "map", 6, 12, 6, 4, source="devices"),
        ],
    },
    "performance": {
        "name": "Performance",
        "description": "CPU, memory, latency and WAN QoS across the estate.",
        "widgets": [
            _w("Average CPU (24 h)", "gauge", 0, 0, 3, 3, source="metric",
               metric="cpu_utilization", aggregation="avg", period="24h",
               thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Average memory (24 h)", "gauge", 3, 0, 3, 3, source="metric",
               metric="memory_utilization", aggregation="avg", period="24h",
               thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Average round trip (24 h)", "tile", 6, 0, 3, 3, source="metric",
               metric="ping_rtt_ms", aggregation="avg", period="24h",
               thresholds=[{"op": "gte", "value": 150, "level": "red"},
                           {"op": "gte", "value": 50, "level": "amber"}]),
            _w("Failing QoS probes", "tile", 9, 0, 3, 3, source="qos", measure="failing",
               thresholds=[{"op": "gt", "value": 0, "level": "red"}]),
            _w("CPU: busiest devices (24 h)", "line", 0, 3, 6, 4, source="metric",
               metric="cpu_utilization", period="24h", group_by="device", limit=5),
            _w("Memory: busiest devices (24 h)", "line", 6, 3, 6, 4, source="metric",
               metric="memory_utilization", period="24h", group_by="device", limit=5),
            _w("Top CPU (24 h, peak)", "topn", 0, 7, 4, 5, source="metric",
               metric="cpu_utilization", aggregation="max", period="24h", group_by="device",
               limit=10, thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Highest round trip (24 h)", "topn", 4, 7, 4, 5, source="metric",
               metric="ping_rtt_ms", aggregation="avg", period="24h", group_by="device", limit=10),
            _w("Worst WAN jitter", "topn", 8, 7, 4, 5, source="qos", metric="jitter_ms", limit=10),
        ],
    },
    "capacity": {
        "name": "Capacity",
        "description": "Storage, link utilisation and traffic, with lifecycle exposure.",
        "widgets": [
            _w("Average storage used", "gauge", 0, 0, 3, 3, source="metric",
               metric="storage_used_pct", aggregation="avg", period="24h",
               thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Peak link utilisation in (24 h)", "gauge", 3, 0, 3, 3, source="metric",
               metric="if_in_util_pct", aggregation="max", period="24h",
               thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Peak link utilisation out (24 h)", "gauge", 6, 0, 3, 3, source="metric",
               metric="if_out_util_pct", aggregation="max", period="24h",
               thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Devices past end of support", "tile", 9, 0, 3, 3, source="lifecycle",
               status="end_of_support", thresholds=[{"op": "gt", "value": 0, "level": "red"}]),
            _w("Fullest volumes", "topn", 0, 3, 6, 5, source="metric", metric="storage_used_pct",
               aggregation="last", period="24h", group_by="interface", limit=10,
               thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Busiest interfaces in (7 days, p95)", "topn", 6, 3, 6, 5, source="metric",
               metric="if_in_util_pct", aggregation="p95", period="7d", group_by="interface",
               limit=10, thresholds=GREEN_AMBER_RED_PCT_HIGH),
            _w("Inbound traffic: top interfaces (7 days)", "area", 0, 8, 8, 4, source="metric",
               metric="if_in_bps", period="7d", group_by="device", limit=5),
            _w("Lifecycle status", "pie", 8, 8, 4, 4, source="lifecycle"),
            _w("Storage by location", "bar", 0, 12, 12, 4, source="metric",
               metric="storage_used_pct", aggregation="avg", period="24h", group_by="location",
               limit=20, thresholds=GREEN_AMBER_RED_PCT_HIGH),
        ],
    },
}

DYNAMIC_ALL = ["group_id", "location", "device_type", "vendor", "site_id", "period"]


def stub(key: str) -> dict:
    d = PREDEFINED[key]
    return {"id": None, "key": key, "name": d["name"], "description": d["description"],
            "predefined": True, "shared": True, "owner_id": None, "columns": 12,
            "filters": {"fixed": {}, "dynamic": DYNAMIC_ALL},
            "widgets": [{"id": f"{key}-{i}", **w} for i, w in enumerate(d["widgets"])]}
