# Pre-implementation plan: Task 1.2 (rollups) and Phase 2 (alarm core: 2.1, 2.2)

Planning document only. No code, migration or configuration was changed to write it.
Checked against the V3 working tree and the running `nms_v3` stack on 2026-12-05.

| Task | RFP items | Effort |
|---|---|---|
| 1.2 Metric rollups, retention tiers, chart presets, group/branch/location traffic | `#23`, `#17` | Medium |
| 2.1 Alarm pipeline: de-duplication, hold, flood control, suppression, correlation | `#10`, `#13` | High |
| 2.2 Threshold model v2: scoped thresholds, set/reset, polarity, messages, 4-level severity | `#5`, `#8`, `#11` (severity) | Medium |

Email and SMS are out of scope throughout. Nothing here sends a notification; that belongs to Phase 5.

---

## 0. What the repository looks like today (facts this plan relies on)

### 0.1 Working-tree hygiene

- **Branch `NMS-YOTTA`, last commit `6f1df27`.** On top of it sit ~50 modified files and ~40 untracked
  files. They mix three things:
  1. **Earlier uncommitted work that is not Task 1.1:** web-UI proxy (`webui_proxy.py`,
     `core/webui_*.py`), diagnostics route, discovery CSV/group, topology hover cards and selection
     bar, Accounts page, virtual device grid, `metric_purge.py`, `device_query.py`.
  2. **Task 1.1:** `app/collection/`, `models/polling.py`, `schemas/polling.py`, `routes/polling.py`,
     `core/windows.py` (K3), the polling UI and four test files.
  3. **Docs:** the compliance matrix, the phase plan and the Task 1.1 plan.
- **Migrations that the live DB depends on are untracked.** `nms_v3` is at head `d1e2f3a4b5c6`
  (polling policies). Its chain runs through `c9d0e1f2a3b4`, `b7f9c2d4e6a8`, `e5f6a7b8c9d0` and
  `f6a7b8c9d0e1`, and all five files are untracked. A fresh checkout of `6f1df27` cannot reach the
  revision the database is on. Every new migration in this plan chains onto `d1e2f3a4b5c6`.
- **One failing test.** `tests/test_group_entries.py::test_a_group_needs_something_to_include`.
  - `subnet_groups.py:465` now creates groups with `allow_empty=True`.
  - Updating a group (`:634`) still requires at least one include entry.
  - So an exclude-only group (`"!10.5.0.1"`) can be created but not saved again with the same entries.
  - The untracked `GroupSelectWithCreate.jsx` suggests creating an empty group was deliberate.
- **Effect on branching and migrations:**
  - **A branch cut now inherits everything.** It carries all three bundles and a red test. Review
    can't separate Task 1.2 changes from unrelated web-UI or topology changes.
  - **Migrations rebase onto an unreviewed chain.** If the untracked migrations change before they
    are committed (renamed or squashed), every migration written for these tasks needs its
    `down_revision` changed again.
  - **Tests:** the full suite takes about 47 minutes. A known red test hides new failures unless
    every run is checked by name.
- **Recommendation (needs your OK, §5 Q1):**
  - Before any 1.2 or Phase 2 code, commit the working tree as two commits on `NMS-YOTTA`:
    (a) the earlier work, with its migrations; (b) Task 1.1.
  - Settle the empty-group test inside commit (a).
  - Then cut `feature/1.2-rollups`, `feature/2.1-alarm-pipeline` and `feature/2.2-thresholds` from
    that point.
  - `.env.bak-yota-*` must not be committed; it is a copy of `.env`.

### 0.2 Metrics today

- **One table, `metrics`.**
  - Primary key `(timestamp, device_id, metric_name, label_hash)`.
  - Columns `labels JSONB` and `metric_value float`.
  - Indexes `(device_id, timestamp)`, `(device_id, metric_name, timestamp DESC)` and
    `(metric_name, timestamp DESC)`.
  - Not partitioned. No device foreign key; `metric_purge.py` removes orphaned rows.
- **Measured on `nms_v3`:** 5.73 M rows and 1.41 GB, all from the last ~18 hours, with 254 devices
  (re-measured 2026-12-05: 313 k rows in the last hour). That is **about 7.5 M rows and roughly
  1.8 GB a day**, so 30 days of raw data is about **55 GB**.
- **What is collected.**
  - **Interfaces (365 objects):** `if_in_bytes` and `if_out_bytes` are raw octet *counters*. Also
    `if_err_in`, `if_err_out`, `if_oper_status` and `if_speed_bps`. Labels are
    `{"interface": name}`.
  - **Storage (27 mounts):** `storage_used_pct`, `storage_used_bytes`, `storage_total_bytes`.
    Labels are `{"mount", "type"}`.
  - **Device level:** `cpu_utilization`, `memory_utilization`, `cpu_load`, `uptime`.
  - **Per process (251 objects):** `proc_cpu_time`, `proc_mem_kb`, `proc_status`.
- **Rates are worked out when a chart asks for them.**
  - `routes/metrics.py:274` `/bandwidth/{id}` runs `_BANDWIDTH_SQL`: LAG over counters, with
    32/64-bit wrap handling, a gap cut-off and a top-speed sanity cap.
  - `hours` is capped at 168, so there is no month or year view.
- **Retention.**
  - `poller_worker._run_retention_cleanup` deletes rows older than `METRICS_RETENTION_DAYS`, in
    batches of 50 000 rows, up to 40 batches per pass.
  - The code default is 7 days; compose and `.env.example` set 30.
- **Charts.**
  - `DeviceDetail.jsx:44` offers 1H, 6H, 24H and 7D only, reading `/metrics/historical`, which
    returns raw rows up to a row limit.
  - `BandwidthPanel.jsx` uses `/bandwidth`.
- **Postgres image** is `postgres:16-alpine`. TimescaleDB is **not available** in the running image.

### 0.3 Alarms today

- **`alert_rules` table** (`id, metric_name, operator, threshold, severity`), 5 rows:
  - cpu > 75 warning, cpu > 90 critical
  - mem > 70 warning, mem > 85 critical
  - `syslog_severity <= 3` critical. The syslog receiver ignores this row; its condition is hard-coded.
- **`active_alerts` table** (`device_id, alert_rule_id, message, severity, triggered_at,
  resolved_at`).
  - Partial unique index `(device_id, alert_rule_id) WHERE resolved_at IS NULL`.
  - 124 rows today: 64 critical, 60 warning.
- **`poller_worker.evaluate_alerts` (`:428`):**
  - Reads only *unlabelled* metrics, so interfaces and disks are never checked.
  - Raises at the first breach and clears at the first non-breach: no hysteresis and no hold.
  - With rules at 75 and 90, a CPU at 92 % opens **two** alarms.
  - The v2 scheduler calls it only with `system` job metrics (`scheduler.py:563`).
- **`syslog_receiver.py:133`** inserts an `ActiveAlert` with `alert_rule_id=NULL` for every
  message of severity ≤ 3.
  - The unique index ignores NULL, so **every repeated syslog error is a new alarm**: no
    de-duplication.
- **Device down raises no alarm at all.** It only changes `devices.status`. Parent-child
  correlation needs a device-down alarm to exist.
- **"Acknowledge" (`alerts.py:49`) sets `resolved_at`.** It closes the alarm. If the condition
  still holds, the next poll opens a new one.
- **Code that reads "open" as `resolved_at IS NULL`** (it must keep meaning "real, visible alarm"):
  - `dashboard.py:162, 168, 179, 412`
  - `device_audit.py:220, 278, 492`
  - `compliance/context.py:108`
  - `alerts.py`
- **Severity is free text** (`String(20)`). The UI colours `critical` red and everything else amber.
- **Realtime.** Alarms are published to Redis `nms_realtime` as `{"type": "alert", …}` in two
  places (poller and syslog). No shared schema exists.
- **Audit.**
  - `registry.py` already audits `AlertRule` (create, update, delete).
  - It audits `ActiveAlert` update and delete by humans only; the poller creating alarms is
    telemetry and is not audited.

### 0.4 Shared contracts (K1–K4): status

| Contract | Status | Needed by |
|---|---|---|
| K1 alarm contract `app/alarms/contract.py` | **Not built** | 2.1, 2.2 |
| K2 collector contract `app/collection/contract.py` | Built in 1.1 | — |
| K3 suppression check `app/core/windows.py` | Built in 1.1, always returns `False` | 2.1 calls it |
| K4 realtime schema `app/core/realtime.py` | **Not built** | 2.1 publishes alarm events through it |

**Phase 2 therefore starts with a short step 2.0: build K1 and K4** (about 1 day). After 2.0,
Tasks 2.1 and 2.2 can be built in parallel. Task 1.2 needs no contract.

### 0.5 Migration order

Current head is `d1e2f3a4b5c6`. Proposed linear chain, with ids assigned at write time:

```
d1e2f3a4b5c6 (polling)
  └─ 1.2a  metric rollup tables + rollup state        (Task 1.2)
  └─ 1.2b  partition raw metrics            [only if Q4 = yes]
  └─ 2.0   alarm contract columns + severity check     (K1)
  └─ 2.2   threshold profiles / levels / bindings      (Task 2.2)
  └─ 2.1   alarm pipeline columns, suppression rules, device parent  (Task 2.1)
```

- If 2.1 merges before 2.2, the second to merge changes its `down_revision`. Neither reads the
  other's tables.
- Every migration has a working `downgrade()`.
- Every migration is tested on a copy of `nms_v3` before it runs on the live stack (§5 Q14).

---

## 1. Task 1.2: Metric rollups, retention tiers, chart presets, traffic aggregation (`#23`, `#17`)

### 1.1 Database and models

New file `app/models/metric_rollup.py`. It declares three tables with one shared column set, so
the roll-up code is written once and parameterised by tier:

| Column | Type | Notes |
|---|---|---|
| `bucket` | timestamptz | Bucket start. 5 m and 1 h buckets align to UTC. 1 d buckets start at **00:00 IST** (stored as 18:30 UTC of the previous day). |
| `device_id` | int | No foreign key, the same as `metrics`. `metric_purge.py` is extended to these tables. |
| `metric_name` | varchar(100) | Gauges keep their name. Counters are stored as derived **rates** (table below). |
| `label_hash` | varchar(16) | The same hash as `metrics`. |
| `labels` | jsonb | Copied from the latest raw row, so aggregation can read the interface or mount name. |
| `samples` | int | Number of raw samples (or child buckets) used. Needed to weight averages when 5 m rolls into 1 h. |
| `avg`, `min`, `max`, `last` | float | `last` is the value at the latest sample in the bucket. |
| `last_at` | timestamptz | When `last` was taken. |

- **Tables:** `metric_rollups_5m`, `metric_rollups_1h`, `metric_rollups_1d`.
  - Primary key `(bucket, device_id, metric_name, label_hash)`.
  - Index `(device_id, metric_name, label_hash, bucket DESC)` for chart reads.
  - Index `(metric_name, bucket)` for estate-wide and group aggregation.
- **`metric_rollup_state`** `(tier PK, done_until timestamptz, updated_at)`. The high-water mark
  that makes the worker restartable and lets a backfill resume where it stopped.
- **Optional `retention_settings`** (one row per tier, in days). Only if §5 Q5 chooses "editable in
  the UI"; otherwise retention stays in environment variables.

**Derived rate series** (counters cannot be averaged as raw values):

| Raw counter | Rolled-up series | How |
|---|---|---|
| `if_in_bytes`, `if_out_bytes` | `if_in_bps`, `if_out_bps` | Delta × 8 / Δt between consecutive samples, with the same wrap, gap and speed-cap rules as `_BANDWIDTH_SQL`. |
| (above) + `if_speed_bps` | `if_in_util_pct`, `if_out_util_pct` | bps / speed × 100. Skipped when speed is 0 or unknown. |
| `if_err_in`, `if_err_out` | `if_err_in_rate`, `if_err_out_rate` | Errors per second. |

- **Gauges that roll up as they are:**
  - `cpu_utilization`, `memory_utilization`, `cpu_load`
  - `storage_used_pct`, `storage_used_bytes`
  - `if_oper_status`: avg gives the fraction of time up, which 3.3 may reuse
  - `uptime`: only `last` is meaningful
- **Not rolled up by default:** `proc_*`, `storage_total_bytes` and `if_speed_bps` (constant).
  Process IDs change and would create thousands of one-off series (§5 Q6).
- **Size estimate** at today's 254 devices, ~3 000 rolled-up series, ~130 bytes per row including
  indexes:

  | Tier | Rows per day | Retention | Rows | Size |
  |---|---|---|---|---|
  | 5 m | 864 k | 90 d | 78 M | ~10 GB |
  | 5 m | 864 k | 35 d (alternative) | 30 M | ~4 GB |
  | 1 h | 72 k | 400 d | 29 M | ~3.5 GB |
  | 1 d | 3 k | 5 y | 5.5 M | ~0.7 GB |
  | Raw | 7.5 M | 30 d | 225 M | ~55 GB, the biggest by far |

**Alembic migration 1.2a** (`down_revision = "d1e2f3a4b5c6"`):

- Creates the three rollup tables, their indexes and `metric_rollup_state`.
- Has no data step; the worker backfills (below).
- `downgrade()` drops the tables.

**Optional migration 1.2b: partition raw `metrics` by day (§5 Q4).**

- Native Postgres range partitioning on `timestamp`. The existing primary key already contains the
  partition key.
- The migration creates `metrics_new PARTITION BY RANGE (timestamp)` and daily partitions for the
  data present plus 7 days ahead. It copies rows, swaps the table names inside one transaction and
  rebuilds the indexes on the parent.
- At today's ~1.4 GB the copy takes a few minutes, and the poller is stopped for that time. After a
  month (~55 GB) it would be a maintenance window, which is why to decide now.
- **What it buys:**
  - Retention becomes `DROP TABLE metrics_YYYYMMDD`, which is instant and leaves no bloat. It
    replaces deleting ~7.5 M rows a day.
  - The rollup worker's "last 2 hours" scans touch only one or two partitions.
- **What it costs:** a worker step creates tomorrow's partitions daily. If it fails for 7 days,
  inserts fail. A `DEFAULT` partition catches stray rows and is checked by `/health`.

### 1.2 Backend: worker and services

**New `backend/rollup_worker.py`**, patterned on `compliance_worker.py`:

- **Process.** Singleton lock, `--interval 60`. `docker-entrypoint.sh` gets a `rollup)` case.
  `docker-compose.yml` gets a `rollup` service (same image, `command: ["rollup"]`,
  `depends_on: db`).
- **Each loop, per tier:**
  1. **Work out the range to roll.**
     - `ready_until = floor(now − grace, tier)`, with `grace = max(120 s, 2 × slowest interfaces
       interval)` (reuse `estate_slowest_interval` from 1.1). A bucket is never rolled while a
       slow poll could still land in it.
     - Roll from `done_until − redo` to `ready_until`. `redo` is one bucket, so a sample that arrived
       late after a poller restart is folded in on the next pass.
  2. **5 m tier, from raw.** One `INSERT … SELECT … ON CONFLICT (pk) DO UPDATE` for gauges, and one
     for counters.
     - **Gauges:** `date_bin('5 minutes', timestamp, '2000-01-01')`, `avg`/`min`/`max`/`count`,
       and `last` via `(array_agg(v ORDER BY ts DESC))[1]`.
     - **Counters:** compute per-sample rates with `LAG()` over a window that includes the sample
       before the bucket start, then aggregate the rates.
  3. **1 h tier from 5 m, and 1 d tier from 1 h.**
     - avg = Σ(avg × samples) / Σ samples; min = min of min; max = max of max.
     - last = the row with the latest `last_at`.
     - The 1 d tier bins at IST midnight: `date_bin('1 day', bucket, '2000-01-01 00:00+05:30')`.
  4. **Advance `done_until`** in the same transaction as the insert. Idempotent: running the same
     range twice gives the same rows.
- **Backfill.** On first start, `done_until` is null, so the worker starts at the oldest raw sample
  (`2026-12-04 11:37 UTC` on `nms_v3`). It works in 6-hour slices so it never holds a long
  transaction. On `nms_v3` that is about 2 days of data, done in minutes.
- **Retention**, done here and not by the poller, every 10 minutes.
  - **Raw:** drop day partitions older than `METRICS_RETENTION_RAW_DAYS` (default 30). Without
    partitioning (Q4 = no), the existing batched delete moves here unchanged.
  - **5 m / 1 h / 1 d:** batched deletes older than `METRICS_RETENTION_5M_DAYS` (90),
    `…_1H_DAYS` (400) and `…_1D_DAYS` (1825).
  - **Safety rule:** raw data is never deleted past the 5 m tier's `done_until`. If the worker is
    behind, raw data is kept rather than lost before it is rolled up.
  - `METRICS_RETENTION_DAYS` stays as an alias for the raw tier, so existing `.env` files keep
    working.
  - The poller's `_run_retention_cleanup` housekeeping entry is removed in v2 mode. Legacy mode
    keeps it. This is the only `poller_worker.py` change in 1.2.
- **Status for the UI.** The worker writes a Redis hash `rollup:status`: `done_until` per tier,
  lag, last error and rows written per pass. `/health` reports it.

**New `backend/app/metrics/` package:**

- **`rates.py`:** the counter-to-rate SQL lifted out of `routes/metrics.py` (`_BANDWIDTH_SQL`,
  `COUNTER32_MAX`, `COUNTER64_MAX`, `TOP_SPEED_BPS`), so `/bandwidth` and the worker share one
  definition and cannot drift. Covered by a parity test (§1.5).
- **`tiers.py`:**
  - `pick_tier(start, end) -> raw | 5m | 1h | 1d`:
    - ≤ 6 h → raw
    - ≤ 48 h → 5 m
    - ≤ 40 d → 1 h
    - otherwise 1 d
  - **Fallback:** if the chosen tier has no rows yet (the first days after deploy, or a range
    older than the tier keeps), it steps to the next tier that has data. The tier actually used is
    returned so the UI can say "showing hourly averages".
  - `PRESETS`, all ending now in IST:

    | Preset | Range | Tier |
    |---|---|---|
    | `day` | 24 h | 5 m |
    | `week` | 7 d | 1 h |
    | `month` | 30 d | 1 h |
    | `year` | 365 d | 1 d |

    This is exactly the RFP #23 mapping.
- **`aggregate.py`:** group, branch and location roll-ups, described next.

**Group, branch and location aggregation (#17).**

1. **Members.**
   - Group: `app/core/membership.py` (the same resolver as the Devices page).
   - Branch: `subnet_group_device_branches.branch_id` plus descendant branches (reuse
     `loaders.branch_chain` from 1.1).
   - Location: `devices.location` text, compared exactly with trimming and case folding (§5 Q8).
2. **Interfaces.** All interfaces of member devices except loopback, null and virtual names (reuse
   `_is_loopback` from `metrics.py`, extended with a deny-list). An optional `interfaces=` pattern
   narrows it, for example `Gi*,Te*` (§5 Q7).
3. **Series.** For each bucket, **sum** `if_in_bps` and `if_out_bps` across the chosen interfaces.
   min and max are then taken over those per-bucket sums. (Summing each interface's max would claim
   every peak happened at once.)
4. **Results.** The summary returns avg, min, max and p95 of the summed series, plus a top-N table
   by avg.

### 1.3 API

All endpoints are read-only and scoped with the existing `allowed_device_ids` and
`ensure_device_access`.

| Method and path | Purpose |
|---|---|
| `GET /api/metrics/series?device_id&metric&interface=\|mount=\|label_hash=&preset=day\|week\|month\|year` or `&start&end` | One series. Returns `{tier, bucket_seconds, points: [{t, avg, min, max, last}]}`. Raw-tier points have avg = min = max. Several `metric` values may be passed in one call. |
| `GET /api/metrics/bandwidth/{id}` (existing) | Keeps its response. `hours` le 168 becomes `preset` or `hours ≤ 8784`; above 6 h it reads `if_*_bps` from rollups through `pick_tier`. The existing panel keeps working unchanged. |
| `GET /api/metrics/aggregate?metric=if_in_bps,if_out_bps&group_by=interface\|device\|group\|branch\|location&preset=…&group_id=&branch_id=&location=&top=20` | The aggregation table: `[{key, label, avg, min, max, p95, devices, interfaces}]`. |
| `GET /api/metrics/aggregate/series?scope=group:12\|branch:4\|location:Pune&preset=…` | The summed series for one group, branch or location, for its chart. |
| `GET /api/metrics/rollup-status` (admin) | Tier lag, `done_until`, retention days and table sizes, for the Settings or Polling page. |

`/metrics/historical` stays for compatibility. The device chart moves to `/series`.

### 1.4 UI

- **`DeviceDetail.jsx`, Metrics tab.**
  - `TIME_RANGES` becomes 1H, 6H, **Day, Week, Month, Year**.
  - The CPU, memory and storage charts read `/metrics/series` and draw a min-to-max band behind the
    average line. The tooltip shows avg, min and max, and a caption shows the tier used, e.g. "Hourly
    averages".
- **`BandwidthPanel.jsx`.** The same presets. The stat cards show avg, min and max of in and out,
  plus % utilisation when the link speed is known.
- **Interfaces tab.** Each row gets a small "Traffic" link that opens the bandwidth chart for that
  interface with the Week preset.
- **New page `pages/Traffic.jsx`** (sidebar "Traffic", operations roles):
  - A selector for *Group by*: Group / Branch / Location / Device / Interface, plus a preset and an
    optional interface filter.
  - A table showing avg, min, max and p95 in and out, with a row count. Clicking a row opens the
    summed chart.
  - CSV export with a client-side download. That is just the table; it is not report delivery.
- **`GroupPanel.jsx`.** A **Traffic** tab using the same component, scoped to the group and its
  branches.
- **Times.** Shown in IST (`fmtIst` from 1.1). The day boundary for the Year view is 00:00 IST.

### 1.5 Audit trail

- Rollups and retention are system work, so **no** audit row is written per pass.
- `registry.py` additions:
  - **Only if Q5 = UI-editable:** a `RetentionSetting` `ModelAudit` with `object_type =
    "metric_retention"` and fields `tier, days`. Shortening retention deletes history, which is
    exactly what an auditor asks about.
  - **If an admin "Rebuild rollups for range" action is offered** (§5 Q9): an explicit
    `audit.record("metrics.rollup_rebuild", detail={tier, start, end})`.
- **Tests:**
  - `tests/test_rollups.py`:
    - gauge avg/min/max/last
    - counter wrap at 32 and 64 bits
    - a counter reset, i.e. a reboot
    - a gap longer than the gap threshold gives no rate
    - idempotent re-run
    - a late sample folded in by the redo window
    - an IST day boundary
    - 5 m → 1 h weighted average
    - retention never passes `done_until`
  - `tests/test_rates_parity.py`: `/bandwidth` returns the same series from `rates.py` as before
    the refactor.
  - `tests/test_aggregate.py`: the sum-then-max rule, branch descendants, the location
    normalisation and the access scope.
  - `conftest.py`: the wipe list gains the rollup tables.

### 1.6 How it works: examples

- **#23, daily graph.**
  - An operator opens core-sw-01 → Metrics → **Day**. The API picks the 5 m tier: 288 points per
    series.
  - CPU shows the average line with a shaded band from the 5-minute minimum to maximum. A 40-second
    spike to 98 % at 14:02 IST is still visible as the top of the band, even though the 5-minute
    average is 31 %.
- **#23, yearly graph.**
  - **Year** reads the 1 d tier: 365 points, each one IST day.
  - In the first weeks after deploy there are not 365 days of data. The chart shows what exists and
    says "Data starts 4 Dec 2026", instead of an empty chart or a misleading flat line.
- **#23, retention.** On 4 Jan 2027, raw samples from 4 Dec are dropped. The 5 m, 1 h and 1 d rows
  for 4 Dec remain, so the Month view of December is unchanged.
- **#17, per interface.**
  - Gi0/1 on the WAN router, preset **Week**.
  - Result: in avg 142 Mbit/s, min 3 Mbit/s (Sunday 04:00), max 912 Mbit/s (Tuesday 11:20,
    the 1-hour max of 5-minute maxima); utilisation peak 91 %.
- **#17, per group or branch.**
  - Traffic → Group by **Branch** → group "Pune DC" → Month.
  - Each branch row shows the summed WAN plus LAN traffic of its devices: avg, min, max and p95.
    Clicking "Pune DC / Floor 2" opens its summed chart.
- **#17, per location.** Group by **Location** lists "Mumbai", "Pune" and so on, from the device
  Location field.

### 1.7 What changes for NetOrbit, in plain words

- **Today:** graphs go back at most a week. Each point is a raw sample, the chart gets heavier the
  longer the range, and after 30 days the data is gone.
- **After:**
  - Graphs open instantly for a day, week, month or year, because they read pre-computed summaries.
  - Short spikes are not averaged away, because every point keeps its minimum and maximum.
  - Traffic can be compared across sites, branches and locations, not only one device at a time.
  - Disk use stays predictable, because old detail is summarised instead of kept forever or thrown
    away.

### 1.8 How people will use it

1. **Operator, daily check.** Open a device → Metrics → pick Day, Week, Month or Year. Hover a
   point to read average, minimum and maximum.
2. **Operator, link capacity.** Device → Interfaces → click "Traffic" on the uplink → Month. Look
   at max and p95 against link speed.
3. **Manager, site comparison.** Traffic page → Group by Branch (or Location) → Month → sort by
   max → export CSV.
4. **Admin, storage check.** Polling (or Settings) → "Data retention" card: how long each detail
   level is kept, how far behind the summariser is, and table sizes.

---

## 2. Step 2.0: K1 alarm contract and K4 realtime schema (before 2.1 and 2.2)

**Files:**

- New `backend/app/alarms/__init__.py`
- New `backend/app/alarms/contract.py`
- New `backend/app/core/realtime.py`

**`Severity`** is a `StrEnum`: `CRITICAL`, `MAJOR`, `MINOR`, `WARNING`, plus `INFO` for non-alarm
events. It has a `rank`, a UI tone and `parse()`, which maps legacy text (`"error"` → MAJOR) (§5 Q10).

**`AlarmEvent`** is a frozen dataclass with these fields:

- `source`: `threshold` | `syslog` | `availability` | `rule` | later `trap` …
- `device_id`
- `object`: labels dict, for example `{"interface": "Gi0/1"}`, or `{}`
- `metric_name`, `value`
- `rule_ref`: e.g. `"threshold:12"`, `"alert_rule:3"`, `"syslog"`, `"availability"`
- `severity: Severity`
- `message`
- `dedup_key`: derived by default as `f"{source}:{device}:{rule_ref}:{label_hash}"`
- `at`

**Functions:**

- `raise_alarm(event, session, redis)` and `clear_alarm(dedup_key, at, message=None, session,
  redis)`.
  - At first these do exactly what `evaluate_alerts` and `syslog_receiver` do today: insert or
    resolve the row and publish the event.
  - They also call K3 `is_suppressed(device_id, component, at)`. It returns `False` until Task 3.1.
- `realtime.publish(redis, AlertEvent | PollResult | SyslogEvent | AlarmUpdate)`. These are typed
  versions of the dicts already sent on `nms_realtime`, so `ws.py` and the frontend see identical
  JSON.

**Migration 2.0:**

- Adds to `active_alerts`:
  - `source varchar(20) NOT NULL DEFAULT 'rule'`, backfilled to `syslog` where
    `alert_rule_id IS NULL`
  - `dedup_key varchar(200)`, backfilled as above
  - `labels jsonb NOT NULL DEFAULT '{}'`
  - `metric_name varchar(100)`
  - `value float`
- Adds `CHECK (severity IN ('critical','major','minor','warning','info'))` on `active_alerts` and
  `alert_rules`. Existing values are only `critical` and `warning`, so no rewrite is needed.

**Callers switched to K1:**

- `poller_worker.evaluate_alerts`
- `syslog_receiver.py`
- the v2 scheduler's down/up transition (new: `source="availability"`, held by the existing 3 fails
  or 90 s rule)

**Device-down alarm.** This is a behaviour change: today a down device raises no alarm.

- With K1 a device going down raises **"Device unreachable"** (Critical, or Major for non-critical
  devices, §5 Q11). It clears when the device comes back.
- Correlation in 2.1 needs it to exist.

**Audit:** no new user actions. **Tests:** `tests/test_alarm_contract.py` checks that the same
inputs give the same rows and the same published JSON as before.

---

## 3. Task 2.2: Threshold model v2 (`#5`, `#8`, `#11` severity)

Built before 2.1 in the order below because it produces alarms. 2.1 can still be built in parallel
against K1.

### 3.1 Database and models

New `app/models/threshold.py`:

- **`threshold_profiles`**
  - `id`, `name` (unique), `description`
  - `metric_name`: one of the threshold-able metrics, listed in `app/alarms/metrics_catalog.py`
    with unit and label kind
  - `polarity`: `rising` | `falling`
  - `set_message`, `reset_message`: nullable; null means use the default template
  - `enabled`, `created_by`, `created_at`, `updated_at`
- **`threshold_levels`**
  - `id`, `profile_id` FK cascade
  - `severity`: critical | major | minor | warning
  - `set_value`, `reset_value`
  - `UNIQUE (profile_id, severity)`
  - Validated in the schema and with a CHECK where possible:
    - **Rising:** `reset ≤ set`.
    - **Falling:** `reset ≥ set`.
    - Higher severities have stricter set points: rising means higher, falling means lower.
- **`threshold_bindings`**
  - `id`, `profile_id` FK
  - `scope_type`: global | critical | group | branch | device. Same vocabulary and precedence as
    polling policies.
  - `scope_id`
  - `target`: nullable text, an interface name or mount path. Only valid with `scope_type =
    device` (§5 Q12 asks about wildcards).
  - `metric_name`: denormalised from the profile for the lookup index
  - `mode`: `apply` | `disable`. `disable` means "don't alarm on this object", e.g. a lab interface.
  - `created_by`, timestamps
  - `UNIQUE (metric_name, scope_type, scope_id, coalesce(target,''))`

**Precedence:**

- device·target > device > branch chain > group > critical > global.
- The most specific binding **replaces** the lower one entirely; levels are not merged.
- It reuses `app/collection/loaders.py` (`load_index`, `branch_chain`, `device_scope`).

**Alembic migration 2.2:**

- Creates the three tables.
- **Data step.** Each distinct `alert_rules.metric_name` except `syslog_severity` becomes one
  profile. Its rows become levels, with `reset_value = set_value` so today's behaviour is unchanged.
  Then a `global` binding is created. On `nms_v3` that gives:
  - "CPU utilisation" with warning 75 and critical 90
  - "Memory utilisation" with warning 70 and critical 85
- `alert_rules` is **kept** for now. It is read-only in the UI with a banner pointing to Thresholds,
  and is dropped in a later cleanup migration (§5 Q13).
- `downgrade()` drops the three tables. `alert_rules` was untouched.

### 3.2 Backend

**New `app/alarms/catalog.py`**, listing the metrics that can carry a threshold:

| Metric | Unit | Per object | Note |
|---|---|---|---|
| `cpu_utilization`, `memory_utilization` | % | device | |
| `storage_used_pct` | % | mount | |
| `if_in_util_pct`, `if_out_util_pct` | % | interface | Needs a live rate; see below. |
| `if_in_bps`, `if_out_bps` | bit/s | interface | Needs a live rate. |
| `if_err_in_rate`, `if_err_out_rate` | err/s | interface | Needs a live rate. |
| `cpu_load` | load | device | |
| `ping_rtt_ms`, `ping_loss_pct` | ms, % | device | Only if the availability collector records them; today it records reachability only (§5 Q12). |

**New `app/alarms/threshold_eval.py`:**

- **Inputs.** `evaluate(results, at)` is called by the scheduler for **every** finished system,
  interfaces and storage job, not only system jobs.
  - This is the one change to `app/collection/scheduler.py`: pass `result.metrics` for those three
    components to the evaluator registered at start-up.
  - `poller_worker.py` registers `threshold_eval.evaluate` in place of `evaluate_alerts` when
    `ALARM_ENGINE=v2` (default v2; `legacy` keeps the old function, mirroring `POLLER_SCHEDULER`).
- **Live rates.** An in-memory map keeps the previous counter sample for each (device, label_hash,
  counter), so `if_*_bps`, `_util_pct` and `_err_*_rate` are worked out at poll time.
  - It uses the `rates.py` wrap and gap rules from 1.2. If 1.2 has not merged, 2.2 carries a copy
    and 1.2 replaces it.
  - The first sample after a restart has no rate. That is expected; it is not an alarm.
- **Binding resolution.** A cached index of bindings, profiles and levels is rebuilt when
  `/thresholds` writes publish `thresholds_changed` on the existing Redis `polling_config`-style
  channel (new channel `alarm_config`), and in any case every 5 minutes.
- **State machine per object** (device, metric, label_hash):
  - `state` = the current severity, or none.
  - **Rising:**
    - Escalate to the highest severity whose `set` is exceeded.
    - De-escalate from severity S only when the value falls below S's `reset`. It then lands on the
      highest lower severity still set, or clears if none is.
  - **Falling:** the mirror image.
  - State is held in memory; the poller is a singleton. On start it is rebuilt from open
    `active_alerts` with `source = 'threshold'`, so a restart neither re-raises nor forgets an
    alarm.
- **Output, always through K1:**
  - New severity → `raise_alarm`.
  - Severity change → `raise_alarm` with the same `dedup_key` and a new severity. K1 updates the
    row's severity and publishes `AlarmUpdate`. **There is one alarm per object, not one per
    level.**
  - Clear → `clear_alarm` with the reset message.
- **Messages.**
  - Placeholders: `{device}`, `{ip}`, `{interface}`, `{mount}`, `{metric}`, `{value}`, `{unit}`,
    `{set}`, `{reset}`, `{severity}`, `{group}`, `{location}`.
  - Rendered by a regex substitution of known names only. Not `str.format`, so a template can't
    reach attributes. Unknown placeholders are left as text.
  - Default set message: `{metric} on {device} {interface} is {value}{unit} (≥ {set}{unit}, {severity})`.
  - Default reset message: `… back to {value}{unit} (< {reset}{unit})`.
- **The legacy `alert_rules` path keeps working under `ALARM_ENGINE=legacy`.** Under v2, its rows
  are only migrated, never evaluated, so nothing double-raises.

**API: new `app/api/routes/thresholds.py`** (prefix `/api/thresholds`, `schemas/threshold.py`)

| Method and path | Who | Purpose |
|---|---|---|
| `GET /catalog` | ops roles | Threshold-able metrics, units, polarity hint, label kind. |
| `GET/POST/PUT/DELETE /profiles[/{id}]` | read: ops; write: admin | Profile with its levels, replaced as a set on PUT. DELETE returns 409 with `used_by` if bindings exist. |
| `GET/POST/PUT/DELETE /bindings[/{id}]` | global, critical, group, branch: admin. Device and target: admin and operator with change rights on the device (`ensure_can_change`). | POST upserts on the unique key (201/200), like polling policies. |
| `POST /bindings/bulk` | same | `{device_ids, targets?, metric, profile_id \| mode: disable \| reset}`. |
| `GET /effective?device_id=` | ops roles | For each metric and object: the profile in force, where it comes from, current state and value. |
| `POST /preview` | admin | Runs a profile against the last 24 h of samples (raw, or 5 m once 1.2 exists) for one device and returns when it *would* have set and reset. Not persisted. Helps choose hysteresis. |

**UI:**

- **New `pages/Thresholds.jsx`** (sidebar under Alerts, admin), with tabs:
  - **Profiles:** list and editor. The editor has metric, polarity, a level grid with set and reset
    per severity, the two messages with a placeholder picker and live preview, and a **Preview
    against device** chart that draws set and reset lines over 24 h with markers where alarms would
    have opened and closed.
  - **Global & critical:** bindings.
- **Group page → Thresholds tab:** bindings for the group and its branches.
- **Device page → Thresholds tab:**
  - The effective view, as in Polling.
  - Per-interface and per-mount rows with **Override…** and **Don't alarm**, plus multi-select bulk.
- **Interfaces and Storage tabs:** each row gets a small bell icon. It shows the severity if
  breaching and opens the same override dialog.
- **`Alerts.jsx`:**
  - The "Rules" tab becomes read-only, with a link to Thresholds.
  - The severity badge uses 4 tones: critical red, major orange, minor amber, warning yellow-grey.
  - A severity filter is added.
- **Shared `SeverityBadge`** in `components/ui`. Also used by the Dashboard, DeviceDetail and the
  audit pages, which today use a two-way red/amber check.

### 3.3 Audit trail (`registry.py`)

| Model | object_type | Fields | label_fields |
|---|---|---|---|
| `ThresholdProfile` | `threshold_profile` | name, metric_name, polarity, set_message, reset_message, enabled | name |
| `ThresholdLevel` | `threshold_level` | profile_id, severity, set_value, reset_value | severity |
| `ThresholdBinding` | `threshold_binding` | profile_id, scope_type, scope_id, target, metric_name, mode | metric_name, target |

- No explicit events. Preview is read-only. Alarms raised by the evaluator are telemetry, as today.
- `eventMeta.js` gets labels for the three namespaces.

### 3.4 Tests

- **`tests/test_threshold_eval.py`:**
  - rising and falling
  - hysteresis: no flapping at values between reset and set
  - escalate and de-escalate across levels
  - one alarm row per object
  - restart rebuild from open alarms
  - counter wrap in live rates
  - `disable` binding
  - precedence over scope levels, including the branch chain
  - message rendering, including an unknown placeholder and attempted `{0.__class__}`
- **`tests/test_thresholds_api.py`:** permissions per scope, level validation (reset on the wrong
  side → 422), upsert, delete in use → 409, bulk, effective, audit rows.
- **Migration test:** the 4 rules become 2 profiles and 2 global bindings.

### 3.5 How it works: examples

- **#5, global plus interface override.**
  - A global profile "Interface utilisation" (`if_in_util_pct`, rising): warning set 70, reset 60;
    critical set 90, reset 80.
  - On the backup link `Gi0/2` of `wan-rtr-01`, an operator adds an override using profile "Backup
    link" with a single minor level, set 95 and reset 85.
  - When `Gi0/1` hits 92 %, it raises **Critical**. `Gi0/2` at 92 % raises nothing.
  - Disk `/var/log` on `syslog-01` is given **Don't alarm**, because it is a rotating log volume.
- **#8, set and reset points.** CPU, rising: warning set 80, reset 70; critical set 90, reset 85.

  | Sample | Value | What happens |
  |---|---|---|
  | 1 | 79 | Nothing. |
  | 2 | 82 | **Warning raised**: "CPU on core-sw-01 is 82 % (≥ 80 %, warning)". |
  | 3 | 76 | Stays warning, because it is above reset 70. Today this would clear and re-raise at the next 81: flapping. |
  | 4 | 91 | **Escalates to Critical.** Same alarm, severity changes. |
  | 5 | 87 | Stays critical, because it is above reset 85. |
  | 6 | 84 | De-escalates to warning. |
  | 7 | 68 | **Clears**, with "CPU on core-sw-01 back to 68 % (< 70 %)". |

- **#8, polarity.**
  - Profile "Free memory low" on `memory_free_pct` (if added to the catalog), falling: warning
    set 15, reset 20.
  - It raises at 14 % and clears only once memory is back to 20 % or more.
- **#11, severity.**
  - Every alarm is Critical, Major, Minor or Warning. Severity is sortable and filterable, and
    coloured the same everywhere.
  - Existing critical and warning alarms keep their level.

### 3.6 What changes for NetOrbit, in plain words

- **Today:**
  - There is one global CPU rule and one global memory rule.
  - Interfaces and disks are never checked.
  - An alarm opens and closes every time a value wobbles around the limit.
  - A busy CPU shows up as two separate alarms.
- **After:**
  - Each interface and disk can have its own limit, or none at all.
  - Alarms only close once the value is properly back to normal.
  - A rising problem shows as one alarm whose colour changes.
  - Messages read like sentences that name the port or disk.

### 3.7 How people will use it

1. **Admin, set defaults once.** Thresholds → New profile → choose metric "Interface utilisation"
   → add Warning 70/60 and Critical 90/80 → check the preview against a busy router → Save →
   apply it to Global.
2. **Admin, a stricter site.** Group "Pune DC" → Thresholds tab → apply profile "Strict CPU" to
   the group.
3. **Operator, quiet a known port.** Device → Interfaces → bell icon on `Gi0/24` → Don't alarm.
   Or select 10 lab ports → Thresholds → bulk Don't alarm.
4. **Operator, daily.** The Alerts page shows one row per problem, with clear severity colours and
   readable messages.

---

## 4. Task 2.1: Alarm pipeline (`#10`, `#13`)

### 4.1 Database and models

**Migration 2.1, `active_alerts` additions:**

| Column | Type | Purpose |
|---|---|---|
| `state` | varchar(12) NOT NULL DEFAULT 'active' | `active` \| `suppressed` \| `cleared`. Existing open rows → `active`; resolved rows → `cleared`. **Pending alarms are not stored** (below). |
| `count` | int NOT NULL DEFAULT 1 | Occurrences while open (de-duplication counter). |
| `first_seen_at` | timestamptz | The same as `triggered_at` for new rows; backfilled. |
| `last_seen_at` | timestamptz | Last occurrence; backfilled from `triggered_at`. |
| `parent_alert_id` | int FK `active_alerts.id` ON DELETE SET NULL | Correlated root cause. |
| `suppressed_by` | varchar(60) | `rule:<id>`, `parent:<alert id>`, `flood:device:<id>`, `flood:global`, `window:<id>` (3.1). |
| `cleared_reason` | varchar(20) | `condition` \| `manual` \| `parent_cleared` \| `expired`. |

**Indexes:**

- Drop the old partial unique index from `34e0d093f2a5`. Create a unique `(dedup_key) WHERE
  resolved_at IS NULL`.
- Add `(state, triggered_at DESC)` and `(parent_alert_id)`.

**New `suppression_rules` table:**

- `id`, `name`, `enabled`
- **Scope:** `scope_type` (all | group | branch | device) and `scope_id`
- **Filters, each optional:**
  - `severities` text[]
  - `sources` text[]
  - `metric_names` text[]
  - `message_regex` text, validated and length-capped. Matched with Python `re` and a timeout
    guard, or with `re2` if added (§5 Q15).
- **Validity:** `starts_at` and `ends_at`, nullable, IST in the UI
- `action`: `suppress` (stored, hidden from active views) | `drop` (not stored; counted only)
- `comment`, `created_by`, timestamps

**New `alarm_settings` table** (one row, admin-editable):

- `hold_raise_seconds_default` 0, `hold_clear_seconds_default` 0
- Per-source overrides as JSONB, e.g. `{"threshold": {"raise": 60, "clear": 120}, "syslog":
  {"raise": 0, "clear": 300}}`
- Flood settings: `flood_device_limit` 20, `flood_device_window_s` 60, `flood_global_limit` 200,
  `flood_global_window_s` 60, `flood_quiet_s` 120
- `correlation_enabled` true, `correlation_grace_s` 120

Per-profile hold times can be added to `threshold_profiles` later without changing 2.1.

**`devices.parent_device_id`** int FK `devices.id` ON DELETE SET NULL, set by hand (§5 Q16).

**Migration notes:**

- **Backfill in one statement per column.** ~124 rows today.
- **Remove duplicate open alarms first.** If any `(dedup_key)` has more than one open row before
  the unique index is created, every row except the newest is set to `cleared` with
  `cleared_reason = 'expired'`. The old code warned about such duplicates (`poller_worker.py:464`).
- **`downgrade()`** drops the new index, columns and tables, and recreates the old index.

### 4.2 Backend

**New `app/alarms/pipeline.py`.** K1's `raise_alarm` and `clear_alarm` delegate to it. Every source
goes through it: thresholds, syslog, availability, and later traps.

The order of stages on **raise(event)**:

1. **K3 window check.** `is_suppressed(device, component, at)` → store as `suppressed` with
   `window:` (active after Task 3.1).
2. **Suppression rules.** The first matching enabled rule (cached, reloaded on the `alarm_config`
   message):
   - `drop`: count it in Redis `alarm:dropped:{rule}` and stop.
   - `suppress`: store the alarm as `suppressed` with `rule:<id>`.
3. **De-duplication.**
   - If an open row with `dedup_key` exists, do `count += 1` and set `last_seen_at`, severity (if
     changed) and message. Publish `AlarmUpdate` and stop.
   - Syslog's `dedup_key` is `syslog:{device}:{severity}:{normalised message}`. The message is
     normalised by masking numbers, IPs, MACs and hex, so "Interface Gi0/1 down, 3 retries" and
     "…, 4 retries" are one alarm with count 2.
4. **Raise hold.**
   - If the hold for this source is more than 0, record `alarm:pending:{dedup_key} =
     {first_at, event}` in a Redis hash and stop.
   - A pending alarm is promoted when the condition is still reported at or after `first_at + hold`.
     Each later `raise` with the same key checks the deadline.
   - A sweep every 5 s promotes or expires pending alarms. Sources that report only once, such as
     syslog, use hold 0 or a "count ≥ N within hold" variant (§5 Q17).
   - A `clear` during the pending stage deletes the pending entry, so **nothing was ever shown**.
5. **Correlation.**
   - Only if the device has a parent chain (`parent_device_id`, walked up to 5 levels) and some
     ancestor has an open `availability` alarm. In that case the alarm is stored as `suppressed`,
     with `parent_alert_id` and `suppressed_by = parent:<id>`.
   - The reverse case: when a device-down alarm is raised, open alarms on its descendants raised in
     the last `correlation_grace_s` are re-linked and suppressed.
6. **Flood control.**
   - Redis sliding-window counters per device and globally, counting new active alarms only.
   - Over the limit: open one summary alarm. For a device it is `source="flood"`, dedup
     `flood:device:{id}`, severity = the highest suppressed, message "Alarm flood on core-sw-01: 37
     alarms in 60 s". Further new alarms are stored as `suppressed`, `flood:device:<id>`, and linked
     to the summary.
   - After `flood_quiet_s` under the limit, the summary clears. Alarms still open under it are
     **released**: set to `active` and published, so nothing real stays hidden.
7. **Insert as active.** Publish `AlertEvent` (K4) in the same JSON shape as today, plus `count`,
   `state` and `parent_alert_id`.

On **clear(dedup_key)**:

1. **Clear hold.**
   - If the clear hold for this source is more than 0, record `alarm:clearing:{key}` and clear only
     once `hold_clear` has passed with no new raise.
   - A new raise in that time cancels the clear. Count is not incremented, because the alarm never
     ended.
2. **Set `cleared` and `resolved_at`.** Publish `AlarmUpdate`.
3. **If this alarm was a parent:**
   - Children whose own condition has already cleared are closed with `parent_cleared`.
   - Children still raised (their source still reports them) become `active` and are published.
     They were real problems hidden behind the outage.

**Other backend changes:**

- **Restart safety.**
  - Pending and clearing entries live in Redis with a TTL of hold + 10 min.
  - If Redis is lost, pending alarms re-arm on the next poll, which only delays a raise by one hold.
  - Open rows are always in Postgres.
- **"Open" means `state = 'active'`.**
  - New helper `app/alarms/queries.py: open_alarms()` returns `resolved_at IS NULL AND state =
    'active'`.
  - The 8 call sites in §0.3 switch to it, so dashboard counts, device badges and compliance checks
    don't count suppressed or correlated alarms.
  - This is the largest touch outside new modules and is listed so review can check every site.
- **Routes in `routes/alerts.py`:**

  | Method and path | Who | Purpose |
  |---|---|---|
  | `GET /alerts/active` | | Unchanged by default. Adds `?state=active,suppressed`, `severity`, `source`, `device_id`, `group_id`, `include_children=true`. |
  | `GET /alerts/all` | | Same filters, plus a date range and pagination. The current hard limit of 200 is removed. |
  | `GET /alerts/{id}` | | Detail with children, occurrence count, first and last seen, and what suppressed it. |
  | `POST /alerts/{id}/unsuppress` | admin, operator | Releases one suppressed alarm. |
  | `GET/POST/PUT/DELETE /alerts/suppression-rules` | admin | Suppression rule CRUD. |
  | `POST /alerts/suppression-rules/test` | admin | Runs a rule against the last 7 days of alarms and returns how many it would have matched. |
  | `GET/PUT /alerts/settings` | admin | Hold, flood and correlation settings. |
  | `PUT /devices/{id}` | | Accepts `parent_device_id`, with cycle detection. |
  | `POST /devices/bulk-parent` | | Sets the parent for selected devices. |
  | `GET /topology/suggest-parents?root_ids=` | | BFS over `topology_links` from chosen core devices. Returns *suggested* parents for the user to accept, because links have no direction (§5 Q16). |

- **Acknowledge.** Stays as today (it resolves) unless §5 Q18 decides to split acknowledge from
  clear.

### 4.3 UI

- **`Alerts.jsx`:**
  - **Tabs:** Active / Suppressed / History. The Rules tab becomes a "Thresholds" link, from 2.2.
  - **Filters:** severity, source, group, and a text search.
  - **Rows:** a count badge "×37", first and last seen in IST, and a chevron on root-cause alarms
    that expands their correlated children: "12 alarms hidden behind *Device unreachable:
    dist-sw-03*".
  - **Flood summary rows** expand the same way.
  - **Suppressed tab:** each row says why ("Rule: Lab devices", "Parent down: dist-sw-03",
    "Flood on core-sw-01") and has an **Unsuppress** action.
- **`pages/AlarmSettings.jsx`**, or a tab on the Alerts page (admin):
  - **Hold times:** per source, raise and clear in seconds.
  - **Flood control:** limits, windows and quiet time.
  - **Correlation:** on or off, and the grace period.
  - **Suppression rules:** a list and editor with scope, severities, sources, metrics, message
    pattern, optional start and end (IST), and the action. The **Test against last 7 days** button
    shows how many alarms would have matched.
- **DeviceDetail, Overview.**
  - "Parent device" field (admin and operator), with a device picker.
  - When the device is suppressed because of its parent, a callout: "Alarms on this device are
    hidden while dist-sw-03 is unreachable."
- **Topology page:** an optional **Suggest parents** action. Pick a core device, review the
  suggested parent for each device, accept all or some.
- **Dashboard.** Alarm counts use active only, plus a small "+N suppressed" note.

### 4.4 Audit trail (`registry.py`)

| Model or field | object_type | Fields |
|---|---|---|
| `SuppressionRule` (new) | `suppression_rule` | name, enabled, scope_type, scope_id, severities, sources, metric_names, message_regex, starts_at, ends_at, action, comment |
| `AlarmSettings` (new) | `alarm_settings` | all columns |
| `Device` (existing) | `device` | add `parent_device_id` to `fields` |
| `ActiveAlert` (existing) | `alert` | add `state`, `suppressed_by`, `cleared_reason` to `fields`. Human-only update and delete stay as they are, so Unsuppress is audited and pipeline changes are not. |

- **Explicit event:** `audit.record("alarm.unsuppress", object=alert, detail={was: suppressed_by})`.
  Registered alongside `polling.poll_now`, with a label in `eventMeta.js`.
- **Not audited:** the pipeline's own suppress, flood and correlation decisions. They are telemetry,
  already visible in `suppressed_by`.

### 4.5 Tests

- **`tests/test_alarm_pipeline.py`**, with a fake clock and fake Redis (the 1.1 scheduler tests use
  the same pattern):
  - de-duplication count and last seen
  - syslog message normalisation
  - raise hold: a condition gone before the hold leaves no row
  - clear hold: a re-raise cancels the clear
  - suppression rule match: scope, severity, regex, validity time, drop vs suppress
  - correlation: child after parent, parent after child within grace, parent clears and the child
    is still bad → released
  - parent-chain cycle guard
  - flood: per device and global, the summary, release on quiet
  - K3 suppressed path
  - `open_alarms()` used at all 8 call sites, with dashboard and compliance numbers unchanged for
    active-only data
- **`tests/test_alerts_api.py`:** filters, unsuppress permissions and audit, rule CRUD, an invalid
  regex → 422, rule test, settings.
- **Migration test:** duplicate open rows are collapsed before the unique index.

### 4.6 How it works: examples

- **#10, de-duplication.**
  - Today a switch sending `%LINK-3-UPDOWN … Gi0/5` every 20 seconds makes 180 alarms an hour.
  - After 2.1 it is **one** alarm, "Syslog MAJOR: %LINK-3-UPDOWN Interface Gi0/5…", showing
    **×180**, first seen 10:02 IST, last seen 11:01 IST.
- **#10, filtering and suppression.**
  - An admin adds a rule "Lab group, Warning and Minor → suppress".
  - Lab warnings are still stored. They appear only under **Suppressed**, labelled with the rule,
    so the main list shows production problems only.
- **#10, correlation.**
  - `dist-sw-03` goes down. Its 14 access switches, set as children, lose contact too.
  - The Active list shows **one** Critical "Device unreachable: dist-sw-03", with "14 related alarms
    hidden".
  - When `dist-sw-03` comes back, 13 children recover with it and close silently. One child is
    still down; it becomes an Active alarm of its own, because it has a separate fault.
- **#13, hold time.**
  - Threshold hold is raise 60 s, clear 120 s.
  - CPU jumps to 95 % for 30 s during a backup: **no alarm**.
  - CPU above 90 % for 3 minutes: one alarm, raised 60 s after it started.
  - It drops below reset for 40 s, then goes back up: the alarm stays open and does not flap.
- **#13, flood prevention.**
  - A core router reboot makes 60 interface and BGP syslog alarms in 40 s.
  - After the 20th, one summary is raised: "Alarm flood on core-rtr-01: 60 alarms in 60 s",
    severity Critical. The other 40 are stored under it.
  - Two quiet minutes later the summary clears. The 3 alarms still open underneath are released as
    Active.

### 4.7 What changes for NetOrbit, in plain words

- **Today:**
  - Every repeated syslog error is a new alarm.
  - A blip of a few seconds raises and clears an alarm.
  - When a distribution switch dies, everything behind it alarms too.
  - A rebooting router can bury the alarm list.
  - There is no way to quieten a lab or a known issue except deleting alarms.
- **After:**
  - Repeats are counted on one line.
  - Short blips are ignored.
  - The one real cause is shown with its side-effects folded underneath.
  - Floods collapse into one summary.
  - Admins can hide known noise with rules that are visible, time-limited and audited.
  - **Nothing is silently lost:** everything hidden is one click away on the Suppressed tab.

### 4.8 How people will use it

1. **Admin, once.** Alerts → Settings → set hold times (e.g. thresholds raise after 60 s, clear
   after 120 s) and flood limits. Then on the Topology page, **Suggest parents** from the core
   switch → review → accept.
2. **Admin, known noise.** Alerts → Settings → Suppression rules → "Change window, branch Pune,
   tonight 22:00–02:00 IST, all severities → suppress" → Test against last 7 days → Save. It
   expires by itself. (Proper recurring maintenance windows come in Task 3.1.)
3. **Operator, during an outage.** Open Alerts: one red root-cause line with "14 related hidden".
   Expand it to confirm the scope and work on the one device.
4. **Operator, checking hidden items.** Suppressed tab → see why each one is hidden → Unsuppress
   one that matters.

---

## 5. Open questions and edge cases to confirm before coding

**Working tree and environment**

1. **Commit before branching.**
   - May we commit the current tree as (a) earlier work plus its migrations and (b) Task 1.1 on
     `NMS-YOTTA`, then branch per task (§0.1)? Leaving it uncommitted makes the 1.2 and 2.x diffs
     unreviewable.
   - We will not commit `.env.bak-yota-*`.
2. **Empty-group rule.**
   - `subnet_groups.py:465` lets a group be **created** with no include entry; update (`:634`) still
     refuses.
   - **Proposal:** keep the new behaviour on create, and make update consistent by allowing empty
     there too. Rewrite the test as `test_a_group_can_start_empty` plus a test that exclude-only
     entries still match nothing.
   - The alternative is reverting `:465`. Which one?
3. **`nms_db_v3` cleanup.** The Docker `nms_v3_db` container holds the live `nms_db_v3`, which must
   stay. The stray **host** Postgres `nms_db_v3` from the old run can be dropped after a final
   `pg_dump` to `/root/backups`. OK to drop it?

**Task 1.2**

4. **Storage engine.**
   - TimescaleDB is not in the running `postgres:16-alpine` image.
   - **Proposal:** plain Postgres rollup tables, plus daily partitioning of raw `metrics`, done now
     while it is ~1.4 GB. It needs a few minutes with the poller stopped.
   - The alternative is switching the image to `timescale/timescaledb:2.x-pg16`, with continuous
     aggregates and compression. That needs a dump and restore of the DB, and it changes what every
     future deployment must run.
   - Which one, and is partitioning raw now OK?
5. **Retention periods and where they live.**
   - **Proposal:** raw 30 d, 5 m **90 d** (or 35 d to save ~6 GB; RFP #23 only needs 5 m for the
     daily graph), 1 h 400 d, 1 d 5 y.
   - Set in `.env` and shown read-only in the UI? Or editable in the UI, which adds an audited
     settings table?
6. **Processes.** Leave `proc_*` out of rollups, since PIDs churn? Process history would be raw
   only, kept 30 d.
7. **Which interfaces count in group traffic?**
   - **Proposal:** all except loopback, null and virtual, with an optional name filter.
   - Or should we add an "uplink/WAN" flag to interfaces so group totals count only uplinks and
     don't double-count traffic that crosses two devices in the same branch?
   - Also: is "all traffic" in #17 satisfied by SNMP interface counters, or does the bid expect
     NetFlow? This plan does SNMP only.
8. **Location grouping** uses the free-text `devices.location`, trimmed and case-folded. Is that
   enough, or do you want a managed Locations list?
9. **Preset semantics.** Should Day, Week, Month and Year mean "last 24 h / 7 d / 30 d / 365 d"
    (proposed), or calendar periods in IST ("today", "this week Mon–Sun", "this month")? Is an
    admin "rebuild rollups for a range" button wanted?

**Phase 2**

10. **The 4 severity names.**
    - **Proposal:** **Critical / Major / Minor / Warning**, plus **Info** as a non-alarm event level.
    - Syslog mapping:
      - emerg, alert, crit → Critical
      - err → Major
      - warning → Warning (not an alarm today; keep it that way?)
      - notice and info → Info
    - Confirm the names and the mapping.
11. **Device-down alarm (new).** Raise "Device unreachable" as **Critical for critical devices and
    Major for the rest**? Or Critical for all?
12. **Threshold scope details.**
    - Should per-interface overrides accept wildcards such as `Gi1/0/*`, or exact names only, as
      polling does?
    - Should ping RTT and loss be added to the availability collector so they can carry
      thresholds? That is a small change to the 1.1 collector.
13. **Old `alert_rules` table.** Migrate it to profiles and make the Rules tab read-only now, then
    drop the table in a later release. OK? Also: migrated levels keep `reset = set` (identical
    behaviour), or start with a sensible gap, e.g. reset = set − 5?
14. **Live migration safety.** Each migration is first run against a `pg_dump` copy of `nms_v3`,
    then on the live stack with the poller and rollup containers stopped. OK?
15. **Regex in suppression rules.** Allow full regular expressions (admin-only, length-capped,
    evaluated with a timeout), or only simple wildcards (`*`)?
16. **Parent devices.**
    - **Proposal:** a manual parent on each device, plus a **Suggest parents** helper from
      `topology_links`. Links have no direction, so the helper needs a chosen root (core) device.
    - Fully automatic parent detection is not proposed. A wrong guess would hide real alarms.
    - OK? Is one parent per device enough, or do dual-homed devices need two parents, where the child
      is suppressed only when **both** are down?
17. **Hold time for one-shot sources.** Syslog messages arrive once, so a "must last 60 s" hold
    can't apply. Use "raise only if the same message repeats N times within the hold" for syslog,
    or no hold for syslog?
18. **Acknowledge.** Today acknowledging *closes* the alarm. With de-duplication, a still-bad
    condition reopens it next poll as a new alarm with count 1.
    - Should 2.1 add a separate **Acknowledged** flag (alarm stays open, marked as owned by
      someone), with "Clear" as a separate admin action?
    - Or leave that for Phase 5 (alarm workflow)? It's small and makes counts meaningful, so we
      suggest doing it in 2.1.
19. **Flood defaults.** 20 new alarms per device per 60 s, 200 estate-wide per 60 s, release after
    120 s quiet. OK for 254 devices today? What estate size should the limits assume?
20. **Suppressed alarms in reports and SLA.** Should suppressed alarms count in alarm reports and
    compliance checks? **Proposal:** no for counts, yes in history exports, with the reason shown.

### Edge cases already handled in the design

- **A counter wraps or resets** (reboot, or a 32-bit counter on a busy link). The rate for that
  interval is dropped rather than shown as a huge spike, using the same rules as today's bandwidth
  chart.
- **Data arrives late, after a poller restart or a slow 15-minute job.** The rollup grace period
  and redo window fold it in.
- **IST day boundaries.** Yearly buckets start at 00:00 IST. Charts label in IST.
- **Retention catches up with an unrolled bucket.** Raw data is never deleted past the 5 m
  `done_until`.
- **Threshold state across poller restarts.** It is rebuilt from open alarms, so there is no
  re-raise storm.
- **Parent goes down after the child (detection race).** Children opened within the grace period
  are re-linked.
- **The parent comes back but the child is still down.** The child is released as its own
  alarm.
- **A cycle in the parent chain** (A→B→A). It is refused on save. The walk is capped at 5 levels.
- **A flood summary clears while real alarms are still underneath.** They are released, not
  closed.
- **A rule is deleted while the alarms it suppressed are still open.** They are re-evaluated and
  released on the next sweep.
- **Duplicate open alarms** from old code. They are collapsed before the new unique index is
  built.
- **The 32-bit-only devices fixed in 1.1** work the same in live threshold rates.
- **Everything reads the same "open" rule.** All 8 places that count open alarms use one helper, so
  the dashboard, the device page and compliance can't disagree.

---

## 6. Confirmed decisions (2026-12-05)

Confirmed by the user on 2026-12-05 with no overrides. Where an answer offered a choice ("X, or Y"),
the default we will build is in **bold**.

| # | Decision |
|---|---|
| 1 | Commit the earlier work and its migrations first, then Task 1.1, on `NMS-YOTTA`. Exclude `.env.bak-yota-*`. Branch per task. See pre-flight P1 for how the shared files are split. |
| 2 | Empty groups are allowed on both create **and update** (`subnet_groups.py:634` gets `allow_empty=True`). The test becomes `test_a_group_can_start_empty`, plus a test that exclude-only entries match no device. |
| 3 | Leave the Docker `nms_v3_db` untouched. `pg_dump` the stray **host** `nms_db_v3` to `/root/backups`, then drop it. |
| 4 | Plain PostgreSQL 16 (`postgres:16-alpine`). Rollup tables, and **daily partitioning of raw `metrics` now**, with the poller and workers stopped during the migration. |
| 5 | Retention: raw 30 d, 5 m **35 d** (90 d only if disk allows; see P5), 1 h 400 d, 1 d 5 y. Set in `.env` and shown read-only in the UI. No `retention_settings` table. |
| 6 | `proc_*` series are not rolled up. They stay raw only, kept 30 d. |
| 7 | Group traffic counts every interface except loopback, null and virtual ones, with an optional name filter. SNMP counters only. **NetFlow/sFlow is flagged for RFP clarification on #17**. |
| 8 | Location means the `devices.location` text, trimmed and compared case-insensitively. |
| 9 | Presets are rolling windows (24 h / 7 d / 30 d / 365 d) with IST labels and IST day boundaries. **Includes** an admin "rebuild rollups for a range" action, audited as `metrics.rollup_rebuild`. |
| 10 | Severities are Critical, Major, Minor and Warning, plus Info, which is not an alarm. Syslog mapping: emerg/alert/crit → Critical; err → Major; warning stays a non-alarm, as today; notice/info → Info. |
| 11 | "Device unreachable": Critical when `is_critical`, Major otherwise. |
| 12 | Threshold targets are exact interface or mount names; no wildcards. The availability check also records `ping_rtt_ms` and `ping_loss_pct` (see P7). |
| 13 | `alert_rules` is migrated into profiles with `reset = set`. The Rules tab becomes read-only with a link to Thresholds. Dropping the table is deferred. |
| 14 | Each migration is run first on a `pg_dump` copy of `nms_v3`, then on the live stack with the poller, compliance and rollup containers stopped (see P6). |
| 15 | **Regex allowed**, admin-only. Maximum 200 characters, compiled at save time, and evaluated with a timeout (see P8). |
| 16 | Parents are set by hand, plus a topology "Suggest parents" helper from a chosen root device. One parent per device. |
| 17 | **No duration hold for syslog** (it is one-shot). Polled sources keep the time-based raise and clear holds. A repeat-count option is deferred until it is needed. |
| 18 | Task 2.1 adds **Acknowledged** as a flag separate from Clear. The alarm stays open, with `acknowledged_at` and `acknowledged_by`; the person who acknowledges it becomes its owner. "Clear" is a separate action for admins and operators. Assigning an alarm to someone else is left to Phase 5. |
| 19 | Flood limits: 20 new alarms per device in 60 s, 200 across the estate in 60 s, and release after 120 s of quiet. All configurable. Sized to work up to about 1 000 devices. |
| 20 | Suppressed alarms are left out of active counts and out of SLA and compliance breach maths. They are shown, with the reason they were suppressed, in history views and exports. SLA itself is Phase 3.2, which inherits this rule. |

### Pre-flight findings (read-only checks, 2026-12-05)

- **P1 · Working tree.**
  - 57 modified files, 43 untracked and 1 staged deletion (`components/topology/nodeShapes.jsx`).
  - Fifteen modified files contain **both** earlier work and Task 1.1 hunks:
    - backend: `.env.example`, `docker-compose.yml`, `poller_worker.py` (+64/−293),
      `routes/dashboard.py`, `routes/metrics.py`, `audit/registry.py`, `main.py`,
      `models/__init__.py`, `tests/conftest.py`
    - frontend: `App.jsx`, `Sidebar.jsx`, `eventMeta.js`, `GroupPanel.jsx` (+170/−24),
      `DeviceDetail.jsx`, `Inventory.jsx` (+545/−301)
  - `git add -i` isn't available here. **Proposal:** split these files at hunk level with a
    reviewed patch and `git apply --cached`. Before moving on, check that commit (a) builds and
    imports on its own (backend import plus `vite build`). If any hunk can't be separated cleanly,
    that file goes whole into the Task 1.1 commit, and the commit message says so.
- **P2 · Migrations.** These five files are untracked, and the live DB (`d1e2f3a4b5c6`) needs all of
  them: `b7f9c2d4e6a8`, `c9d0e1f2a3b4`, `e5f6a7b8c9d0`, `f6a7b8c9d0e1` (earlier work) and
  `d1e2f3a4b5c6` (Task 1.1). Commit (a) must contain the first four, and commit (b) the fifth.
- **P3 · Host Postgres** (port 5432, cluster 16/main) holds `nms_db_v3`.
  - It is **16 GB**, at Alembic `c3d4e5f6a7b8` (old), with its last metric at 2026-12-04 15:38 IST.
  - No connections, and no config in the repo references it.
  - `/root/backups` doesn't exist yet and will be created. `pg_dump -Fc` (16.x) is available.
  - The **same host server also holds `nms_audit_test`**. The test suite uses it, so it must **not**
    be touched.
  - It also holds `nms_db` (20 GB), `nms`, `ITSM` and `LOGS`. These are out of scope and won't be
    touched.
- **P4 · Containers.**
  - `nms_v3_*` is the target: backend, poller, compliance, webproxy, db, redis and frontend.
  - Don't touch `nms_yota_*` (ports 3000/3010), `v310_*` (4000/4010) or `itsm-app_frontend`.
- **P5 · Disk.**
  - `/` has 107 GB free (344 GB total) and is shared by every stack. Dropping the host `nms_db_v3`
    frees about 16 GB.
  - The re-measured raw rate (~1.8 GB/day) means V3 alone will need about **55 GB raw at 30 d**, plus
    about 8 GB of rollups.
  - That fits, but with little headroom for YOTA's growth and nothing for a move to 1 000 devices.
    So 5 m stays at **35 d**, not 90.
  - Once partitioning lands, raw retention can be cut (e.g. 14 d) by changing one env var with no
    cost.
- **P6 · Migrations run themselves.** `docker-entrypoint.sh:49` runs `alembic upgrade head` every
  time the **api** container starts. So the procedure for each migration is:
  1. Dump the live DB, restore it into `nms_db_v3_migtest` inside `nms_v3_db`, and run `alembic
     upgrade head` then `downgrade -1` against it from a one-off backend container.
  2. `docker compose stop poller compliance` (and `rollup` once it exists).
  3. Rebuild and restart the backend. That applies the migration.
  4. Start the workers again.

  The raw-metrics partition swap takes an exclusive lock for a few minutes. During that time API
  reads of metrics wait rather than fail.
- **P7 · Ping RTT and loss** (decision 12).
  - `ping_host` sends one echo and returns only true or false.
  - Loss % needs several echoes. **Proposal:** `ping -c 3 -i 0.2 -W 1`, parse RTT min/avg/max and
    loss, still under the existing ping concurrency limit. That adds at most about 1 s per check.
  - It changes the Task 1.1 availability collector, so it goes on the 2.2 branch with its own tests.
- **P8 · Regex timeout** (decision 15). Python's `re` has no timeout. It needs a new dependency in
  `requirements.txt`: `regex` (which has a `timeout=` argument) or `google-re2` (linear time). We
  propose `google-re2`, and fall back to rejecting patterns if its wheel isn't available for the
  image.
- **P9 · Test baseline.** The full suite takes about 47 minutes and has 1 known failure, which
  decision 2 fixes. After commit (a) the suite should be fully green before any task branch is cut.
