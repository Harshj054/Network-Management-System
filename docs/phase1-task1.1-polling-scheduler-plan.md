# Phase 1 · Task 1.1: Per-Object Polling Scheduler (RFP #18, #19) with K2 and K3

Pre-implementation plan, written 2026-12-04. **No code has been changed.** Everything below comes from
reading the V3 repository. File references use the form `path:line`.

---

## 0. What the code does today (verified)

| Area | Today's behaviour | Where |
|---|---|---|
| Loop | `main()` runs `run_poll_cycle()` and then `sleep(interval)`. The real period is **cycle time + 30 s**, not 30 s. | `poller_worker.py:1220-1250` |
| Interval | One global `--interval` (from `POLL_INTERVAL_SECONDS`, 30 in compose). The only exception is processes and software, collected every `PROCESS_EVERY_N_CYCLES=10` cycles. | `poller_worker.py:302`, `:1255` |
| Work per cycle | Ping **every** device first (`PING_CONCURRENCY=128`). Then run one big `poll_device()` per reachable device (`SNMP_CONCURRENCY=512`). | `poller_worker.py:819-873` |
| What `poll_device()` collects | sysObjectID, CPU (aggregate and per core), memory (UCD, with an hrStorage fallback), storage, **all interfaces (11 column walks)**, processes and software (on 1 cycle in 10), ENTITY model, printer and Fortinet vendor MIBs, uptime | `poller_worker.py:449-700` |
| How interfaces are identified | Label `{"interface": <ifDescr, else ifName, else "if<idx>">}`. The `label_hash` is an MD5 of the label JSON, so **history is keyed by that text**. | `poller_worker.py:441`, `:580-588` |
| After polling | Status and state changes (`DeviceStateChange`), the fingerprint (a **second** SNMP session per device on every cycle), software, alarms (`evaluate_alerts`) and Redis `poll_result`, all once per whole cycle | `poller_worker.py:906-1140` |
| Down detection | `FAIL_THRESHOLD = 3` **consecutive cycles** without a ping reply | `poller_worker.py:230`, `:893-897` |
| Observation windows | `touch_observation_window()` once per cycle. Availability treats a run as stale after `STALE_RUN_SECONDS = 180`. | `poller_worker.py:257`, `availability/service.py:38` |
| Retention | Every 20 cycles | `poller_worker.py:1236-1246` |
| Single-instance lock | `fcntl.flock` on `storage/poller.lock` | `poller_worker.py:42-57` |

**Groups:** a device is in **at most one group** (`core/membership.py:241 compute_membership`,
loaded by `core/access.py:load_membership`). Branches nest inside a group (`SubnetBranch.parent_id`),
and a device sits in at most one branch per group.

### Things that break as soon as intervals vary (must be handled in this task)

1. **Bandwidth disappears on slow interfaces.** `GAP_SECONDS = 600` (`routes/metrics.py:228`) throws
   away sample pairs more than 10 minutes apart. An interface polled every 15 minutes would show
   *no* traffic.
2. **Dashboard freshness.** The dashboard only uses samples from the last `_FRESH_MINUTES = 60`
   (`routes/dashboard.py:54`). Anything polled less often than hourly drops off the dashboard.
3. **Down detection is counted in cycles.** With 15-minute pings, 3 failures means 45 minutes to
   mark a device down.
4. **Observation windows** are touched once per cycle. If polling becomes event-driven, the
   heartbeat has to be decoupled from it, or availability will think the poller stopped.

### Existing bugs found along the way (decision needed, see §5)

- **Devices with no SNMP credential are never even pinged** while any other device has one.
  `device_map` only adds rows that have a `community_string` (`poller_worker.py:799-805`). The
  "poll everything with `public`" path only runs when *no* device has a credential.
- **The TTL fallback never runs.** `_, ttl = await ping_host(...)` (`poller_worker.py:1085`) unpacks
  the local `ping_host`, which returns a `bool` (`:306`). The `TypeError` is swallowed. This is
  already listed in `FIX_PLAN.md` Phase 2.

---

## 1. Exact changes, by layer

### 1.1 Components: what can be scheduled

`poll_device()` is split into **components**. Each component is one K2 collector, and each one is
scheduled on its own.

| Component key | Collects (moved as-is from `poll_device` / `run_poll_cycle`) | Per-target? | Default interval (= today's behaviour) |
|---|---|---|---|
| `availability` | ICMP ping, status, `DeviceStateChange`, fail counting | no | 30 s |
| `system` | sysObjectID, CPU (aggregate + per core), memory (UCD, then the hrStorage RAM fallback), uptime. **Decides `snmp_status`.** | no | 30 s |
| `interfaces` | IF-MIB / IFX-MIB status, errors, octets (HC then 32-bit), speed | **yes: interface** | 30 s |
| `storage` | hrStorage disk and RAM rows | **yes: mount** | 30 s |
| `processes` | hrSWRun / Perf top 20, plus hrSWInstalled software | no | 300 s (today: 10 × 30 s) |
| `vendor` | Printer MIB, Fortinet MIBs (`app/snmp/printer.py`, `fortinet.py`) | no | 30 s |
| `inventory` | The fingerprint block (`poller_worker.py:965-1077`): sysName, sysLocation, sysDescr, vendor, model, os_info, device_type, attributes | no | 30 s (see Q10) |

**Defaults reproduce today's cadence exactly.** With no policies configured, the new poller
produces the same metric names, labels and `label_hash` values, at the same rate (plus fixed-rate
timing instead of drift, see §1.3).

### 1.2 Database and models

New file `backend/app/models/polling.py`, plus one Alembic revision with
`down_revision = "c9d0e1f2a3b4"` (the current head).

**`polling_profiles`**: a reusable time-based schedule (#19).

| Column | Type | Notes |
|---|---|---|
| `id` | int PK | |
| `name` | varchar(100) unique | for example "Office hours IST" |
| `description` | text null | |
| `timezone` | varchar(64) | IANA name, checked with `zoneinfo.ZoneInfo` (works in the image; verified with `Asia/Kolkata`) |
| `default_interval_seconds` | int null | Interval **outside** every window ("non-business hours"). Null means "don't poll outside windows" (only allowed for non-availability components, see Q6). |
| `created_by` | FK users, set null | |
| `created_at` / `updated_at` | timestamptz | |

**`polling_profile_windows`**: the time ranges inside a profile.

| Column | Type | Notes |
|---|---|---|
| `id` | int PK | |
| `profile_id` | FK, cascade | |
| `name` | varchar(60) | "Business hours", "Saturday half day", "Backup window" |
| `days` | smallint | Bitmask, Mon = 1 … Sun = 64 |
| `start_local` / `end_local` | time | `end <= start` means the window crosses midnight (22:00 → 06:00) |
| `interval_seconds` | int null | Null means "don't poll in this window" (Q6) |
| `position` | smallint | The first matching window wins, so overlaps are resolved predictably |

**`polling_policies`**: attaches an interval or a profile to an object (#18 and #19).

| Column | Type | Notes |
|---|---|---|
| `id` | int PK | |
| `scope_type` | varchar(10) | `global` \| `group` \| `device` (plus `branch` if Q4 says yes) |
| `scope_id` | int null | Null only for `global`. No foreign key, because the target table varies; deleting a device or group removes its policies through the API hooks plus the nightly orphan sweep (same pattern as `purge_orphan_metrics`). |
| `component` | varchar(16) | `all` or one of the component keys |
| `target` | varchar(255) null | The interface or mount name. Only allowed with `scope_type='device'` and `component in ('interfaces','storage')`. |
| `interval_seconds` | int null | Fixed interval… |
| `profile_id` | FK polling_profiles, restrict | …**or** a profile. A CHECK constraint requires exactly one of the two, unless `enabled = false`. |
| `enabled` | bool, default true | `false` means "don't poll this object" (for example unused access ports) |
| `created_by`, `created_at`, `updated_at` | | |

- Unique index: `(scope_type, coalesce(scope_id,0), component, coalesce(target,''))`.
- Check constraints enforce the interval floor and ceiling per component (Q1). The API repeats them
  with clear error messages.
- **No seed rows.** When no global row exists, the built-in defaults above apply. The
  `POLL_INTERVAL_SECONDS` env var seeds the built-in default for `availability`, `system`,
  `interfaces`, `storage` and `vendor`, so existing `.env` files keep working. A global policy row
  saved in the UI overrides the env var.

### 1.3 Backend: resolving policies, the scheduler, K2 and K3

#### Which policy applies (precedence)

For a given **(device, component, target)** the resolver goes down this list and **stops at the
first match**. Scope matters first, then component specificity:

```
1. device  · component · target        e.g. R1 · interfaces · "GigabitEthernet0/0"
2. device  · component · (none)        R1 · interfaces
3. device  · all
4. group   · component                 Data Center · interfaces
5. group   · all
6. global  · component
7. global  · all
8. built-in default for the component  (table in §1.1)
```

So a device-wide "all = 120 s" beats a group "interfaces = 30 s": **the closest object wins**.

The matched policy then gives an **interval at time t**:
- A fixed interval is used as is.
- A profile is checked in its own timezone: the first window that matches `(weekday, local time)`
  gives its interval; if none matches, the profile's `default_interval_seconds` applies.

The resolver returns `(interval_or_None, source_policy_id, source_label, valid_until)`.
`valid_until` is the next window boundary, so the scheduler knows when to re-check.

New module: `backend/app/collection/policy.py`. It is **pure functions, with no database access**:
it takes the loaded policies, profiles, the device→group map and `now`. That makes it fully unit
testable and lets the API (`/effective`) and the poller share exactly the same logic.

#### The scheduler (replaces `main()`'s sleep loop)

New module: `backend/app/collection/scheduler.py`.

**1. Plan.** Turn the resolved policies into **jobs**. A job is `(device_id, component, target
set)`:
- For `interfaces` and `storage`, targets that resolve to the **same interval** are grouped into one
  job.
- The rest of the device becomes a catch-all job ("everything except the targeted interfaces"), so
  nothing is collected twice.
- For example, R1 might get `interfaces{Gi0/0}` @ 30 s and `interfaces{* except Gi0/0}` @ 300 s.

**2. Due queue.** A `heapq` of `(next_due_monotonic, seq, job_key)`.
- **Spread out at startup:** `next_due = now + hash(job_key) % interval`, so 1000 devices no longer
  all fire in the same second, as they do today.
- **Fixed rate:** `next_due += interval` after each run, so the period no longer drifts by the cycle
  length.

**3. Dispatcher.** A single loop pops due jobs and runs each one through the K2 collector, using the
**existing** semaphores (`SNMP_CONCURRENCY`, `PING_CONCURRENCY`) unchanged.
- **Overrun:** if a job is still running when it comes due again, that run is skipped and an overrun
  counter goes up. No pile-ups.
- **Reachability gate (same as today's `worth_polling`, `:847`):** SNMP components skip a device
  whose last availability result was down, unless `snmp_status == "on"`.

**4. Re-planning.**
- **When settings change:** the API bumps `polling:config_version` in Redis and publishes on a
  `polling_config` channel. The poller re-plans within about 2 s.
- **Fallback:** a full reload every 5 minutes. This also picks up added and deleted devices, which
  today happens once per cycle.
- **Window boundaries:** the earliest `valid_until` across all jobs is queued as a "replan" event.
  At 09:00 sharp, the affected jobs get `next_due = min(next_due, last_run + new_interval)`, so
  **speeding up takes effect immediately** and slowing down takes effect after the current wait.

**5. Post-processing is per job** instead of per cycle. The existing code moves; it is not
rewritten:
- **Metrics:** a write buffer flushes one batched `insert(Metric)` per device every 1–2 s, or every
  N rows. This keeps today's "one session per device" isolation (`:916-930`).
- **`availability` jobs:** run the status, `DeviceStateChange` and fail-count block (`:885-955`).
- **`system` jobs:** set `snmp_status`, then call `evaluate_alerts()` with that job's metrics.
  It only ever reads device-level metrics, and those all come from `system` (`:722-725`).
- **`inventory` jobs:** run the fingerprint block (`:965-1077`) plus the software insert.
- **Redis `poll_result`:** published after `availability` and `system` jobs. The frontend's
  `RealtimeContext.jsx` already merges partial `metrics` into the previous values.

**6. Housekeeping on its own timers:**
- **Observation-window heartbeat** every 30 s, separate from polling. That keeps
  `STALE_RUN_SECONDS = 180` valid.
- **Retention and orphan sweep** every 10 minutes (today it's every 20 cycles).

**7. Faster down confirmation.** When an `availability` ping fails, a re-check is scheduled after
`min(interval, 20 s)`. The device is marked down after **3 failures *or* 90 s of continuous failure,
whichever comes first**. A device on a slow schedule then still goes down within about a minute,
not after 3 × its interval (Q8).

**8. Safety switch.** `POLLER_SCHEDULER=legacy|v2` (default `v2` once the tests pass). `legacy`
runs the old `run_poll_cycle` loop, untouched, so you can roll back by changing an env var and
restarting.

**9.** The single-instance lock stays. Job keys are designed so Task 10.1 can later split jobs
across several pollers.

#### K2: collector contract (`backend/app/collection/contract.py`)

```python
@dataclass(frozen=True)
class DeviceRef:            # a snapshot, never an ORM object across awaits
    id: int; ip: str; snmp_community: str | None
    status: str; snmp_status: str; device_type: str | None

@dataclass(frozen=True)
class CollectContext:
    device: DeviceRef
    targets: frozenset[str] | None      # None = all
    exclude: frozenset[str]             # targets owned by a faster/slower sibling job
    now: datetime
    state: dict                         # per-device cache owned by the collector (e.g. ifIndex map)

@dataclass
class CollectResult:
    metrics: list[dict]                 # rows built with the existing _m() -> identical label_hash
    extras: dict = field(default_factory=dict)
    reachable: bool | None = None       # set by availability only
    snmp_ok: bool | None = None         # set by system only
    error: str | None = None

class Collector(Protocol):
    name: str                           # component key
    default_interval: int
    min_interval: int; max_interval: int
    requires_snmp: bool
    supports_targets: bool
    async def collect(self, ctx: CollectContext) -> CollectResult: ...

REGISTRY: dict[str, Collector]
def register(c: Collector) -> None: ...
```

- **Core collectors:** `backend/app/collection/core/{availability,system,interfaces,storage,processes,vendor,inventory}.py`.
  Their bodies are moved from `poll_device()`. The SNMP helpers (`_snmp_walk`, `_by_index`, `_m`,
  `_sanitize`, …) move to `backend/app/collection/snmp_helpers.py`. `poller_worker.py` re-exports
  them so nothing else breaks.
- **Gotcha:** the `memory_utilization` fallback reads the hrStorage RAM row (`:530-532`). The
  `system` collector keeps that fallback (it walks hrStorage only when UCD doesn't answer), so
  memory doesn't depend on the `storage` job's schedule.
- **Targeted interface polling.**
  - The `interfaces` collector keeps an `ifIndex ↔ name` map in `ctx.state`. A full walk rebuilds
    it, and so does a decrease in `sysUpTime`, which means the device rebooted and may have
    renumbered its interfaces.
  - For a small target set it sends **one GET PDU per interface**: ifDescr (to confirm the name),
    ifOperStatus, ifHCIn/Out (with a 32-bit fallback), errors and ifHighSpeed. That's about 8
    varbinds, instead of 11 full-column walks.
  - If a name check fails, or more than about 30 % of the interfaces are targeted, it falls back
    to the full walk and filters the results.
  - Labels are built exactly as today, so the history stays continuous.

#### K3: suppression check (`backend/app/core/windows.py`)

```python
async def is_suppressed(device_id: int, component: str | None, at: datetime) -> bool:
    return False   # stub; Task 3.1 (maintenance windows) supplies the real logic

async def suppressed_devices(at: datetime) -> set[int]:
    return set()   # batch form; the scheduler calls this once per second, not once per job
```

**What the scheduler promises when a job is suppressed:**
- It doesn't poll and doesn't write metrics.
- It doesn't move fail counts or record `DeviceStateChange` rows.
- It re-queues the job for its normal next due time.
- Pausing the SLA clock is **not** the scheduler's job; Task 3.1 handles that in
  `availability/service.py`.

### 1.4 API (`backend/app/api/routes/polling.py`, prefix `/api/polling`)

| Method & path | Purpose | Role |
|---|---|---|
| `GET /profiles`, `POST /profiles`, `PUT /profiles/{id}`, `DELETE /profiles/{id}` | Profile CRUD, with windows nested in the body (replaced as a set). Deleting a profile that's in use returns **409**, listing the policies that use it. | Read: `OPERATIONS_ROLES`. Write: `admin` |
| `GET /policies?scope_type=&scope_id=` | List policies | `OPERATIONS_ROLES` (restricted users only see devices and groups in their own scope, via `ensure_device_access` / `refuse_if_restricted`) |
| `POST /policies`, `PUT /policies/{id}`, `DELETE /policies/{id}` | Create, update, remove. The response includes the newly resolved effective schedule. | `global`/`group`: `admin`. `device`/interface: `admin` + `operator` (Q11) |
| `POST /policies/bulk` | Apply one interval or profile to many devices or interfaces at once (from Inventory or Interfaces multi-select) | as above |
| `GET /effective?device_id=` | For each component and interface: **current interval, where it comes from** (`"Group: Data Center"`), the active window name, and **the next change time** | `OPERATIONS_ROLES` |
| `GET /status?device_id=` | For each job: last run, next due, last duration, overruns, last error. Written by the poller into Redis hash `polling:status:<device>`. | `OPERATIONS_ROLES` |
| `POST /devices/{id}/poll-now` | Publishes a `poll_now` command; the scheduler moves that device's jobs to the front of the queue | `admin`, `operator` |

**Also changed:**
- **`routes/metrics.py` bandwidth:** `gap = max(600, 2.5 × the slowest effective interval of the
  charted interfaces in the window)`, using `policy.py`. This fixes the problem with slow interfaces
  losing their bandwidth.
- **`routes/dashboard.py`:** the per-device freshness window becomes `max(60 min, 2 × the
  device's interfaces/system interval)`. If Q1's ceiling is ≤ 3600 s this is just a safety net.
- **`schemas/polling.py`:** Pydantic models with floor and ceiling checks per component.

### 1.5 UI

| Where | What |
|---|---|
| **New page `Settings → Polling`** (sidebar entry next to Credentials) | **Global defaults:** one row per component, with an interval picker offering presets 30 s / 1 m / 5 m / 15 m / custom. **Profiles library:** a weekly grid editor (Mon–Sun, time ranges, interval per window, timezone dropdown), a "Now: Business hours · 60 s · changes 18:00 IST" preview, and "Used by N policies". |
| **`DeviceDetail.jsx` → new "Polling" tab** (in the tab list at `:220`) | A table with columns component · effective interval · source (*This device* / *Group X* / *Global* / *Default*) · active window · next run (from `/status`). Each row has **Override / Reset to inherited**, and there's a **Poll now** button. |
| **`DeviceDetail.jsx` → Interfaces tab** | A new **Polling** column (for example "30 s · this interface" or "5 m · inherited"). Row checkboxes and a **Set polling…** action (interval or profile, or *Don't poll*) for the selected interfaces. |
| **`components/subnets/GroupPanel.jsx` → new "Polling" tab** | The same component table for the group, with a profile selector. Shows "Applies to N devices · M with their own overrides". |
| **`pages/Inventory.jsx`** | A bulk action, **Apply polling…**, for the selected devices. |
| **`components/audit/eventMeta.js`** | Labels and icons for the new audit object types (`polling_profile`, `polling_policy`). |

### 1.6 Audit logging (`backend/app/audit/registry.py`)

The audit is **model-based** (`AUDITED: dict[type, ModelAudit]`, flush listener). There's no list of
named actions, so we register models:

| Model | `object_type` | `fields` | `label_fields` |
|---|---|---|---|
| `PollingProfile` | `polling_profile` | name, description, timezone, default_interval_seconds | name |
| `PollingProfileWindow` | `polling_profile_window` | profile_id, name, days, start_local, end_local, interval_seconds, position | name |
| `PollingPolicy` | `polling_policy` | scope_type, scope_id, component, target, interval_seconds, profile_id, enabled | component, target |

- `poll-now` is an operator action that doesn't change any row, so it records an explicit event,
  `polling.poll_now`, through `app/audit/recorder.py`. That's the same mechanism `diagnostics.py`
  uses for `device.ping`.
- The poller's own job runs are **not** audited. The registry rule (no poller telemetry in the
  trail) still applies.
- `tests/test_audit_wiring.py` gets the new models added to its expected list.

### 1.7 Tests (none exist for the poller today)

- **`tests/test_polling_policy.py`:**
  - Precedence: all 8 levels, including "device-all beats group-component".
  - Windows that cross midnight.
  - Overlapping windows (`position` decides).
  - DST changes in a DST timezone (local times that are skipped or repeated).
  - `valid_until` boundaries.
- **`tests/test_polling_scheduler.py`:**
  - Fake clock.
  - Startup spreading.
  - Fixed rate with no drift.
  - Overrun skipping.
  - Re-plan at a boundary (speeding up is immediate).
  - K3 suppression skips the job and leaves fail counts unchanged.
- **`tests/test_collectors_parity.py`:** a recorded SNMP fixture fed through the old
  `poll_device()` and through the new collectors must give **identical metric names, labels and
  `label_hash`**.
- **`tests/test_interfaces_targeted.py`:**
  - Targeted GET.
  - Name-mismatch fallback.
  - Reboot detected (sysUpTime goes backwards), which rebuilds the ifIndex map.
- **`tests/test_polling_api.py`:**
  - CRUD.
  - Role checks.
  - Floor and ceiling validation.
  - 409 on deleting a profile that's in use.
  - Audit rows are written.

---

## 2. Runtime behaviour, worked examples

### RFP #18: different polling speeds per component and interface

**Setup:**
- Core router **R1** (`10.0.0.1`, group *Data Center*) has an ISP uplink `GigabitEthernet0/0` and
  46 access ports.
- Global policy: `interfaces = 5 min`.
- Device policy: R1 · interfaces · target `GigabitEthernet0/0` = **30 s**.
- Group policy: *Data Center* · `system = 60 s`.

**What the scheduler builds for R1:**

| Job | Interval | How it polls | Why |
|---|---|---|---|
| `availability` | 30 s | ping | built-in default |
| `system` | 60 s | GETs | group *Data Center* |
| `interfaces {GigabitEthernet0/0}` | **30 s** | **one GET PDU, about 8 varbinds** | device · interface policy |
| `interfaces {all except Gi0/0}` | 5 min | 11 column walks, Gi0/0 filtered out | global |
| `storage`, `vendor`, `inventory` | 30 s | as today | default |
| `processes` | 5 min | bulk walk | default |

**Result:**
- The uplink's bandwidth chart has 30-second points, so short bursts and drops show up.
- The 46 access ports have 5-minute points (10× fewer rows).
- `/api/polling/effective?device_id=R1` returns `GigabitEthernet0/0 → 30 s (this interface)` and
  `FastEthernet0/1 → 5 m (Global)`.

**Turning off an access port:** setting `Gi1/0/48` to *Don't poll* (`enabled = false`) leaves that
port out of the catch-all job entirely. No rows are written, and its old history is kept.

### RFP #19: business hours, after hours and custom schedules

**Profile "Branch office hours" (Asia/Kolkata):**

| Window | Days | Time | Interval |
|---|---|---|---|
| Business hours | Mon–Fri | 09:00–18:00 | 60 s |
| Saturday | Sat | 09:00–13:00 | 120 s |
| *(default, every other time)* | | | 15 min |

The profile is attached to group *Branch offices* · `interfaces`. Branch-07's WAN link has its own
device · interface policy of **fixed 30 s**, all day.

| Time (IST) | Branch-07 normal ports | Branch-07 WAN link | Why |
|---|---|---|---|
| Mon 10:15 | every 60 s | every 30 s | Business-hours window; the WAN link's own policy is more specific |
| Mon 18:00:00 | The replan event fires. The next poll moves from `last + 60 s` to `last + 15 min`. | unchanged | Boundary reached |
| Tue 02:00 | every 15 min | every 30 s | No window matches, so the default applies |
| Tue 09:00:00 | The replan sets `next_due = min(old, last + 60 s)`, so a poll **happens immediately** | unchanged | Speeding up is immediate |
| Sat 11:00 | every 120 s | every 30 s | Saturday window |

**Availability is not slowed by the profile.** It's attached to `interfaces`, not `all`. If someone
does attach a profile to `availability`, the 15-minute after-hours default is capped by the
availability ceiling (Q1). A failed ping is re-checked within 20 s, and the device goes down within
about 90 s, so night-time outages are still caught quickly.

---

## 3. What difference this makes (plain words)

**Today:** NetOrbit checks *everything* on *every* device at the same speed, around every 30
seconds. The ISP uplink, a printer's toner level and an unused office port get exactly the same
attention, day and night. All devices are checked in the same burst, and then everything waits.

**After this task:**

- **Important things get checked faster.** You can set a critical uplink to 30 seconds (or faster,
  within the agreed floor) while ordinary ports run every 5 minutes. Short traffic spikes and link
  problems on the links that matter show up sooner and look sharper on the graphs.
- **Unimportant things are checked less.** Access ports, printers, storage and process lists can run
  slower, especially at night. That means fewer SNMP requests hitting your devices (some older
  switches struggle with heavy polling), less work for the NMS server, and **a smaller database**.
  Today a busy host writes about 400 rows per poll, and most of those are interfaces nobody looks at.
- **Business hours get proper attention.** During working hours branch offices are watched closely;
  after hours the NMS eases off on its own and speeds up again at 09:00.
- **Load is smoother.** Polls are spread across the interval instead of all firing at once, so the
  server and network see steady load instead of spikes.
- **It's clear where every interval comes from.** The UI always shows each value and what it was
  inherited from (this interface, this device, its group, or global), so nobody has to guess why a
  port is polled every 5 minutes.
- **Nothing changes until you configure it.** With no policies, polling behaves exactly as today,
  except that the 30-second period no longer stretches with the cycle length.

---

## 4. How people will use it (step by step)

### A. Admin sets the company-wide defaults (one time)
1. Open **Settings → Polling**.
2. Under **Global defaults**, set **Interfaces = 5 minutes**, **Storage = 15 minutes**, and leave
   **Availability = 30 seconds**. Save.
3. Every device without its own setting now follows these. The *Source* column on any device shows
   **Global**.

### B. Admin creates a business-hours schedule
1. **Settings → Polling → Profiles → New profile.**
2. Name: *Branch office hours*. Timezone: *Asia/Kolkata*.
3. Add the window **Business hours**: Mon–Fri, 09:00–18:00, every **1 minute**.
4. Add the window **Saturday**: Sat, 09:00–13:00, every **2 minutes**.
5. **Outside these windows:** every **15 minutes**. Save.
6. The preview shows, for example: *"Now: outside windows · 15 min · next change Mon 09:00"*.

### C. Apply the schedule to a group of branches
1. **Subnet Groups → Branch offices → Polling** tab.
2. On the **Interfaces** row, choose **Use profile: Branch office hours**. Save.
3. The tab shows *"Applies to 38 devices · 1 with its own override"*.

### D. Operator speeds up a critical uplink
1. Open the router's device page, then the **Interfaces** tab.
2. Tick **GigabitEthernet0/0 (ISP uplink)**, then choose **Set polling…** → **Every 30 seconds** →
   Save.
3. The row's Polling column changes to **"30 s · this interface"**. Every other port still shows
   **"5 m · Global"** (or the group profile).

### E. Operator stops polling unused ports
1. In the same **Interfaces** tab, tick the unused ports and choose **Set polling… → Don't poll**.

### F. Check that it's working
1. Open the device's **Polling** tab. Each line shows its interval, where it comes from, the active
   window, the **last run** and the **next run**. The next run counts down and should match the
   interval.
2. Click **Poll now**. *Last run* updates within a few seconds.
3. Open the uplink's bandwidth chart. Points now arrive every 30 seconds, while a normal port's chart
   has 5-minute points.
4. Look in **Audit**. Every change shows who changed which interval and when.

### G. Undo
- On any overridden row, click **Reset to inherited**. The device or interface goes back to its
  group or global setting.

---

## 5. Open questions and edge cases to confirm before coding

| # | Question | My proposal |
|---|---|---|
| **Q1** | **Interval floor and ceiling per component.** A faster floor means more device load. A ceiling above 60 minutes breaks the dashboard's 60-minute freshness. | Floors: availability **10 s**, interfaces/system/vendor **30 s**, storage **60 s**, processes and inventory **300 s**. Ceiling **3600 s** for everything, and **300 s** for availability. |
| **Q2** | **Timezones.** The containers run with `TZ=UTC`. | Each profile carries its own IANA timezone, defaulting to a new system setting "Organisation timezone" (Asia/Kolkata?). DST is handled with `zoneinfo`: a skipped local time moves forward, and a repeated one takes the first occurrence. |
| **Q3** | **How interfaces are identified.** History today is keyed by **ifDescr text** (`poller_worker.py:580`). ifIndex can change after a reboot. ifDescr can be **duplicated** on some hosts (Windows "WAN Miniport" adapters). | Key policies by the **same label text** (ifDescr, else ifName), so policies and history line up. Keep ifIndex only as a cached hint. If two interfaces share a name, the policy applies to both, and the UI warns about it. |
| **Q4** | **Branch level.** Should *branch* sit between device and group in the precedence order? | Yes, if branches mean real sites to you (nearest branch, then parent branch, then group). Otherwise leave it for later. |
| **Q5** | **`Device.is_critical`** already exists. Should "critical" devices automatically get a faster tier? | Optional: a global "critical devices" policy row (`scope_type='critical'`), placed between group and global. Easy to add now if wanted. |
| **Q6** | **"Don't poll" during a window.** This overlaps with maintenance (#20), but means something different. | Allowed for every component **except availability**. A device that shouldn't be monitored at all, with the SLA clock stopped, uses maintenance windows (Task 3.1). |
| **Q7** | **Custom dates** (holidays, one-off days) in #19. | Weekly windows only in this task. A `polling_profile_exceptions` table (date → window set) can follow. Tell me if the RFP demo needs holidays. |
| **Q8** | **Down detection** changes from "3 cycles" to "3 failures or 90 s with fast re-checks". | Yes. Otherwise slow schedules delay outage detection badly. Confirm 90 s and the 20 s re-check. |
| **Q9** | **Bandwidth gap and dashboard freshness** change as part of this task (§1.4). | Yes. Without it, slow interfaces show no traffic. |
| **Q10** | **Fingerprint (`inventory`) runs every 30 s** today, using a second SNMP session per device. | Default it to **15 minutes**. Hostname, model and OS rarely change, and this saves about half the SNMP sessions. *This is the one intentional change from today's behaviour.* OK? |
| **Q11** | **Who may change polling.** Alert-rule deletes are `admin` only (`alerts.py:69`). | `admin`: global, group and profiles. `operator`: device and interface overrides inside their accessible scope. `read-only`: view only. |
| **Q12** | **Existing bug: devices with no SNMP credential aren't pinged** (`poller_worker.py:799-805`). | Fix it here: every device gets an `availability` job, and only SNMP components need a credential. **Side effect:** availability statistics will start covering devices that weren't monitored before. Some may show as *down* for the first time. |
| **Q13** | **Existing bug: the TTL fallback never runs** (`poller_worker.py:1085`). | Fix it in the `inventory` collector, using the tuple-returning `discovery_worker.ping_host`. |
| **Q14** | **Rollout safety.** | Ship with `POLLER_SCHEDULER=legacy` for the first deploy on V3 (5000/5010), switch to `v2` after a day of comparison, and remove `legacy` in a later release. |
| **Q15** | **Scale target**, so we can size the defaults and the write buffer. | Assume around 1,000 devices and 50,000 interfaces, matching the comments in `poller_worker.py`. Confirm. |

---

## 6. Effort and order of work

| Step | Scope | Estimate |
|---|---|---|
| 1 | K2 contract and helpers, core collectors split out of `poll_device`, parity test | 3 days |
| 2 | K3 stub plus the scheduler's suppression check | 0.5 day |
| 3 | Models, migration, `policy.py` resolver and its tests | 2 days |
| 4 | Scheduler (queue, re-planning, overrun, heartbeat, housekeeping, legacy switch) and its tests | 4 days |
| 5 | Targeted interface GET, plus the bandwidth and dashboard changes | 1.5 days |
| 6 | API, schemas, audit registration, API tests | 2 days |
| 7 | UI (Settings page and profile editor, device and interfaces tabs, group tab, Inventory bulk action) | 4–5 days |
| 8 | Run in parallel against the live V3 instance, compare metric counts, switch to v2 | 1 day |
| **Total** | | **≈ 18–19 working days (Task effort: High)** |
