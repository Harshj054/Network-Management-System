# NetOrbit NMS (YOTTA instance): RFP Gap Development Phase Plan

Planning document only: no code has been changed. It covers the `NC` and `PC` items in
[`rfp-compliance-matrix.md`](rfp-compliance-matrix.md) and was checked against the V3 repository
on 2026-12-04.

**Out of scope**

- **Already Complied, skipped:** `#3`, `#9`, `#30`, `#38`, `#42`.
- **Email and SMS, excluded:** every task leaves out sending email or SMS. Details are in the
  Coverage & Exclusion Summary at the end.

**Structure:** 10 phases with 2, 2, 3, 4, 2, 2, 3, 4, 2, 2 tasks (26 tasks in total), grouped by
feature area.

---

## Kickoff: shared contracts (about 1–2 days, done before Phase 1; not a phase)

Most of the later work touches three things: the poll loop in `backend/poller_worker.py`, the
alarm insert in `evaluate_alerts()` (`poller_worker.py:714`), and the Redis `nms_realtime` events.
So that no task has to wait for another, we first commit four small interfaces. Each one starts out
doing exactly what the code does today.

| Contract | File (new) | Starting implementation | Used by |
|---|---|---|---|
| **K1 Alarm contract** | `backend/app/alarms/contract.py` | An `AlarmEvent` dataclass (source, device, object or interface, rule reference, severity, message, dedup key) plus `raise_alarm()` / `clear_alarm()`, both lifted unchanged from `evaluate_alerts()`. Adds a `Severity` list of values. `syslog_receiver.py` and the poller are switched to call it. | 2.1, 2.2, 3.2, 3.3, 4.1–4.4 |
| **K2 Collector contract** | `backend/app/collection/contract.py` | A `Collector` interface (`name`, `default_interval`, `async collect(device, ctx) -> list[metric]`). Today's `poll_device()` is wrapped as the `core` collector. | 1.1, 8.1–8.4, 10.1 |
| **K3 Suppression window check** | `backend/app/core/windows.py` | `is_suppressed(device_id, component, at) -> bool`, which returns `False` for now. The poll cycle and `raise_alarm()` both call it. | 1.1, 2.1, 3.1 |
| **K4 Realtime event schema** | `backend/app/core/realtime.py` | A typed description of the existing `nms_realtime` messages (`alert`, `status`, …) and the function that publishes them. | 4.3, 5.1, 9.1 |

**Rules for all tasks**

- New code goes in new modules. Each task changes `poller_worker.py` only to register itself.
- Each task brings its own Alembic migration. History is linear (current head `c9d0e1f2a3b4`), so
  when two tasks in the same phase merge, the second one rebases its `down_revision` (or runs
  `alembic merge`). That is merge housekeeping, not a dependency between tasks.
- Every new user action is registered in `backend/app/audit/registry.py`, because the audit trail is
  tamper-evident and rejects actions it doesn't know about.

---

## Phase 1: Data collection foundation (2 tasks)

**Theme:** how often data is collected, and how it is stored for long-term views. Almost every later
feature reads one of these two.

**How the tasks stay independent:** 1.1 changes how and when the poller runs. 1.2 works on the
`metrics` table after the data is written. They share no code and no tables.

### Task 1.1: Per-object polling scheduler with time windows

- **RFP items:** `#18`, `#19`
- **Current state (Don't Have):** `poller_worker.main()` (`:1220`) polls every device on one global
  `--interval` (default 30 s). The only per-feature setting is processes, collected every N cycles
  (`PROCESS_EVERY_N_CYCLES`, `:302`).
- **Target:**
  - Polling intervals can be set at the global, group, device and component/interface level, with
    the most specific one winning.
  - Polling profiles for business hours, non-business hours and custom schedules can be attached
    at any of those levels.
- **Codebase touchpoints and approach:**
  - New models `PollingPolicy` (scope type and id, interval, profile id) and `PollingProfile`
    (timezone, weekly time ranges, interval inside and outside them).
  - Replace the fixed `sleep(interval)` loop with a due-time queue (a heap of `(next_due, device,
    collector)`), dispatched through the K2 collectors.
  - Per-interface intervals: the core collector filters its IF-MIB requests to the interfaces that
    are due.
  - Every dispatch calls K3, so maintenance windows (Task 3.1) take effect automatically once they
    land.
  - Keep the current bounds on parallel requests (`SNMP_CONCURRENCY` / `PING_CONCURRENCY`, `:294`)
    and the down-device circuit breaker.
  - Keep `PollerRun` observation windows accurate, because availability depends on them.
  - API: `/api/polling/policies`, `/api/polling/profiles`.
  - UI: a "Polling" section on the device and group pages.
- **Effort:** **High**

### Task 1.2: Metric rollups, retention tiers and aggregation API

- **RFP items:** `#23`, `#17`
- **Current state (Partial):**
  - Raw samples only, deleted after `METRICS_RETENTION_DAYS=30` (`poller_worker.py:1150`).
  - `/api/metrics/historical` returns raw rows with a row limit.
  - `/api/metrics/bandwidth` (`metrics.py:269`) returns an average only.
- **Target:**
  - 5-minute, 1-hour and 1-day rollups, each storing avg, min, max and the last value.
  - Retention per tier (raw 30 days, 5-minute 90 days, 1-hour 13 months, 1-day 5 years; all
    configurable).
  - Daily, weekly, monthly and yearly graph presets.
  - Avg, min and max utilisation and throughput, aggregated per interface, per device, or per
    group, branch or location.
- **Codebase touchpoints and approach:**
  - New tables `metrics_5m`, `metrics_1h` and `metrics_1d`, with the same key as `Metric`
    (`models/metric.py`).
  - A new `rollup_worker.py` (following the same pattern as `compliance_worker.py`), added to
    `docker-compose.yml` and `docker-entrypoint.sh`. It rolls up completed buckets idempotently with
    `INSERT … SELECT date_trunc … ON CONFLICT`.
  - `/api/metrics/series` chooses the tier from the requested time span.
  - `/api/metrics/aggregate?group_by=interface|device|group|branch|location` uses
    `SubnetGroup` / `SubnetBranch` (`models/subnet_group.py`) and `Device.location`.
  - UI: the charts in `DeviceDetail.jsx` and `components/device/BandwidthPanel.jsx` get
    day/week/month/year buttons.
  - Optional: if the deployment can switch Postgres to TimescaleDB, use continuous aggregates
    instead. See the questions at the end.
- **Effort:** **Medium**

---

## Phase 2: Alarm core (2 tasks)

**Theme:** how alarms are created and controlled. 2.1 decides what happens to an alarm after it is
raised. 2.2 decides when a threshold raises one.

**How the tasks stay independent:**
- 2.1 sits inside K1's `raise_alarm()`. It sees every alarm whatever its source, including today's
  global rules.
- 2.2 produces `AlarmEvent`s and doesn't care whether 2.1 has merged yet.

### Task 2.1: Alarm pipeline: de-duplication, hold, suppression, flood control, correlation

- **RFP items:** `#10`, `#13`
- **Current state (Partial):**
  - Partial unique index `(device_id, alert_rule_id) WHERE resolved_at IS NULL` (migration
    `34e0d093f2a5`).
  - A 3-poll hold for device-down only (`FAIL_THRESHOLD`, `poller_worker.py:230`).
  - No suppression or correlation.
- **Target:**
  - **De-duplication** by key, with an occurrence counter and last-seen time.
  - **Hold timers** per rule and severity: raise only if the condition lasts N seconds, clear only
    after it has been clear for M seconds.
  - **Flood control** per device and across the whole system, which rolls bursts up into a summary
    alarm.
  - **Suppression filters** by device, group, severity and message pattern.
  - **Parent-child correlation:** if an upstream device is down, child alarms are suppressed and
    linked to it. Parents come from `topology_links` or from a parent set by hand.
- **Codebase touchpoints and approach:**
  - New `backend/app/alarms/pipeline.py`, with state held in Redis.
  - New `ActiveAlert` columns: `dedup_key`, `count`, `last_seen_at`, `state`
    (`pending|active|suppressed|cleared`), `parent_alert_id`, `suppressed_by`.
  - New models `SuppressionRule` and `Device.parent_device_id`.
  - `routes/alerts.py` gets new filters.
  - `pages/Alerts.jsx` shows suppressed and correlated alarms grouped under their root cause.
- **Effort:** **High**

### Task 2.2: Threshold model v2: scoped thresholds, set/reset points, polarity, messages, 4-level severity

- **RFP items:** `#5`, `#8`, `#11` (severity part)
- **Current state (Partial):**
  - `AlertRule` stores only `metric_name / operator / threshold / severity` and applies to every
    device.
  - `evaluate_alerts()` skips metrics that have labels, so interface and disk thresholds are never
    checked.
  - Severity is free text.
- **Target:**
  - A threshold profile with **set point, reset point (hysteresis), polarity (rising or falling),
    set message and reset message**, using placeholders such as `{device}`, `{ifName}` and
    `{value}`.
  - Scoped as **global → group → device → resource or interface**, with overrides where the most
    specific wins.
  - Several levels per metric (for example warning 75 and critical 90).
  - A fixed **4-level severity** set (see the questions).
- **Codebase touchpoints and approach:**
  - New `ThresholdProfile` and `ThresholdBinding` models (scope type and id, optional label
    matcher such as `{"ifName": "Gi0/1"}`).
  - The existing `AlertRule` rows are migrated to global bindings.
  - A new `backend/app/alarms/threshold_eval.py` evaluates labelled metrics by `label_hash`
    (`poller_worker.py:441`), keeps per-object state for hysteresis, and calls K1.
  - API: `/api/thresholds`.
  - UI: an editor for threshold profiles and bindings, plus an "override threshold" action on the
    interface rows in `DeviceDetail.jsx`.
- **Effort:** **Medium**

---

## Phase 3: Service levels and time windows (3 tasks)

**Theme:** availability is measured against targets and windows: maintenance periods, SLA
targets, and primary/secondary link logic.

**How the tasks stay independent:**
- 3.1 provides the real K3 check. The 1.1 scheduler and the 2.1 pipeline already call it.
- 3.2 and 3.3 each read their own data (device state changes and interface status history) and
  raise breaches through K1.
- Neither SLA task needs maintenance windows to work. Once 3.1 merges, both automatically exclude
  windows, because `availability/service.py` treats them like the existing observation gaps.

### Task 3.1: Maintenance windows

- **RFP items:** `#20`
- **Current state (Don't Have):** no maintenance concept. `availability/service.py` already removes
  the times the poller wasn't running (`observation_gaps()`, `:41`; `_measure()`, `:148`), which
  is the right place to remove maintenance windows too.
- **Target:**
  - One-off and recurring windows for devices, groups or components.
  - While a window is active: no polling, no alarms, and the SLA clock is paused. The device shows
    as "in maintenance".
- **Codebase touchpoints and approach:**
  - New models `MaintenanceWindow` (scope, start and end or an RRULE, what to suppress) and
    `MaintenanceOccurrence`, cached in Redis.
  - Implements K3 `is_suppressed()`.
  - `availability/service.py` subtracts maintenance periods in `_measure()` the same way it
    subtracts gaps.
  - A "Maintenance" badge in the Inventory and Topology status colours
    (`components/topology/status.js`).
  - API: `/api/maintenance`.
- **Effort:** **Medium**

### Task 3.2: SLA targets and breach alerting

- **RFP items:** `#6`
- **Current state (Partial):** availability, outage log, reliability and trend functions exist in
  `availability/service.py`. There are no targets and no breach detection.
- **Target:**
  - SLA definitions per device, group or service: an availability target (%), performance targets
    (for example latency, interface utilisation, CPU), a measurement period (month or quarter) and
    business-hours or 24×7 calendars.
  - Live tracking of compliance and of how much allowed downtime is left ("error budget").
  - Alarms for breaches, and early warnings when a breach is approaching.
- **Codebase touchpoints and approach:**
  - New `SlaDefinition` and `SlaStatus` models.
  - `backend/app/sla/service.py` reuses `device_availability()` and `reliability()`.
  - A periodic evaluator runs in the compliance worker's loop pattern.
  - Breaches go through K1.
  - API: `/api/sla`.
  - UI: an SLA page with per-object compliance and remaining budget.
- **Effort:** **Medium**

### Task 3.3: Primary/secondary link SLA (combined vs per-ISP)

- **RFP items:** `#21`
- **Current state (Don't Have):** availability is device-level and based on ping
  (`DeviceStateChange`). Interface status is stored only as raw `if_oper_status` samples.
- **Target:**
  - A link pair object (primary and secondary interface, or interface plus probe).
  - **Combined downtime** (only when both links are down) for internal reporting, and **per-link
    downtime** for ISP reporting.
  - Both are configurable in the UI.
- **Codebase touchpoints and approach:**
  - New `InterfaceStateChange` table, filled by a small detector that records changes in
    `if_oper_status` (this task's own module, hooked into the K2 core collector output).
  - New `LinkGroup` and `LinkGroupMember` models (role, ISP name, circuit ID).
  - `backend/app/sla/links.py` computes the combined downtime and the per-member downtime using
    the same overlap logic as `availability/service.py:_overlap()`.
  - Breaches go through K1.
  - Report sections are added to `reports/data.py`.
- **Effort:** **High**

---

## Phase 4: Rules and event management (4 tasks)

**Theme:** rules beyond simple thresholds, plus how events are recorded, classified and handled.

**How the tasks stay independent:** all four only produce or consume K1 `AlarmEvent`s and add their
own tables.
- 4.1 and 4.2 are separate evaluators.
- 4.3 adds new event sources.
- 4.4 enriches alarms after they are created. It works on today's alarms, so it doesn't need 4.1
  to 4.3.

### Task 4.1: Rule engine (scoped rules, min/max/avg, repeat counters, custom messages)

- **RFP items:** `#12` (a–g)
- **Current state (Don't Have):** only global metric rules.
- **Target:**
  - **(a)** Rules scoped to a device group, node, resource or interface, or an aggregation link.
  - **(b)** Selection filters on any device field (vendor, type, location, attributes, …).
  - **(c)** Conditions on the raw metric value **or** on the state of existing threshold alarms.
  - **(d)** Breach on the min, max or avg over a window.
  - **(e)** An "N of M evaluations" repeat counter.
  - **(f)** Custom raise and clear messages.
  - **(g)** Severity: error, warning or information, mapped onto the 4-level set.
- **Codebase touchpoints and approach:**
  - New `Rule` model with a JSON condition stored in a versioned format.
  - Node selection reuses the query builder in `app/core/device_query.py`.
  - `backend/app/rules/engine.py` runs on a schedule over window aggregates from `metrics` (raw
    data, or rollups once 1.2 is there) and over `active_alerts`.
  - Aggregation links use the `LinkGroup` concept (shared table name agreed with 3.3; this task
    creates it if 3.3 hasn't merged yet).
  - Raises through K1.
  - UI: a rule builder with a preview of which objects match.
- **Effort:** **High**

### Task 4.2: Statistical (sigma) thresholds and evaluation parameters

- **RFP items:** `#7`
- **Current state (Don't Have):** static thresholds only.
- **Target:** per-threshold settings for **evaluation frequency, data duration (lookback),
  resolution (bucket size), sigma multiplier with polarity, and reset point**. Baselines are the
  mean ± k·σ, either per hour of the week or as a rolling value.
- **Codebase touchpoints and approach:**
  - New `BaselineProfile` model and `backend/app/alarms/baseline.py`.
  - Computes mean and standard deviation per object with SQL over `metrics` (raw or rollup), and
    caches baselines in a `metric_baselines` table.
  - Its own evaluator applies the set and reset rules, then raises through K1.
  - UI: a "dynamic threshold" option with a baseline band drawn on the metric charts.
- **Effort:** **Medium**

### Task 4.3: Event ingestion and classification (REST in, API polling, categories)

- **RFP items:** `#15`, `#11` (automatic handling)
- **Current state (Partial):** events only come from the poller and syslog. There's no inbound API
  and no classification.
- **Target:**
  - A signed or token-authenticated **REST event endpoint** for third-party tools.
  - A **scheduled API poller** for third-party systems (configurable URL, auth, JSONPath mapping).
  - A **classification rule set** that maps events to severity and to a category (performance or
    capacity, availability, information security, …) and filters out noise.
  - An event history that is kept separately from active alarms.
- **Codebase touchpoints and approach:**
  - New `Event` table (append-only) and `EventSource` / `ClassificationRule` models.
  - `POST /api/events/ingest` uses per-source API keys, with Fernet-encrypted secrets like
    `credentials`.
  - `event_poller` runs as a new compose role.
  - Classified events become alarms through K1 and are published with K4.
  - UI: an "Events" tab on the Alerts page with category filters.
- **Effort:** **High**

### Task 4.4: Event workflow: deadlines, team assignment, stakeholder rules

- **RFP items:** `#16`, `#11` (designated person)
- **Current state (Don't Have):**
  - Alarms can only be acknowledged or deleted (`routes/alerts.py:48`, `:65`).
  - Users and subnet-group grants exist (`SubnetGroupUser`), but there are no teams.
- **Target:**
  - **Teams.**
  - **Assignment rules** by scope, category and severity.
  - **Deadlines from impact:** each severity and impact class gets a response and resolution SLA,
    with an overdue flag.
  - **Stakeholder subscription rules,** which record who should be told. Delivery is Task 5.1.
  - An alarm lifecycle (new → acknowledged → assigned → resolved), with notes.
- **Codebase touchpoints and approach:**
  - New `Team`, `TeamMember`, `AssignmentRule`, `DeadlinePolicy`, `StakeholderRule` and
    `AlarmActivity` models.
  - New `ActiveAlert` columns `assignee_team_id`, `assignee_user_id`, `due_at` and `impact`.
  - `backend/app/alarms/workflow.py` subscribes to the `nms_realtime` alert events (K4) and
    enriches new alarms.
  - Every change is audited through `app/audit`.
- **Effort:** **Medium**

---

## Phase 5: Notification delivery and operator tools (2 tasks)

**Theme:** what operators receive and use day to day: alert delivery (without email or SMS) and the
troubleshooting tools in the console.

**How the tasks stay independent:**
- 5.1 only subscribes to `nms_realtime` (K4).
- 5.2 only changes the diagnostics, SNMP and syslog endpoints and their pages.

### Task 5.1: Notification dispatcher (non-email channels) with time-of-day routing

- **RFP items:** `#14` (email and SMS excluded), `#22` (email and SMS excluded), `#11` (informing
  people)
- **Current state (Partial):** the only alert notice is an 8-second banner in the UI
  (`frontend/src/context/RealtimeContext.jsx:24`).
- **Target:**
  - **Channels:**
    - **Pop-up window:** a persistent, acknowledgeable alert dialog.
    - **Audio alert:** sound per severity, mutable per user.
    - **Run batch file or script:** from an allow-listed directory, with arguments filled in from
      the alarm, and a timeout.
    - **SNMP trap forwarding** (v2c) to northbound managers.
    - **XML or JSON webhook** with configurable templates.
  - **Notification policies:**
    - Channel chosen by time of day and day of week.
    - Several recipients and actions per policy.
    - Escalation steps.
    - Throttling.
- **Codebase touchpoints and approach:**
  - New `notifier_worker.py` compose role. It subscribes to `nms_realtime` and stores
    `NotificationPolicy`, `NotificationChannel` and `NotificationLog`.
  - Recipients are users or teams; it reads the 4.4 tables if present, otherwise users only.
  - `pysnmp` (already a dependency) sends the traps.
  - Frontend: `RealtimeContext.jsx` gains the pop-up queue and audio playback.
  - **The channel registry leaves an `email` and `sms` slot for later** but doesn't implement them.
- **Effort:** **Medium**

### Task 5.2: Diagnostics and syslog triage tools

- **RFP items:** `#26`, `#27`, `#39`
- **Current state (Partial):**
  - Ping and traceroute stream output (`routes/diagnostics.py:53`).
  - The MIB browser can do GET only (`routes/snmp.py`, which uses pysnmp).
  - The console is SSH only (`routes/ws_ssh.py`, which uses paramiko).
  - Syslog can be filtered by device, severity, keyword and time only (`routes/syslogs.py:17`).
- **Target:**
  - **Telnet console**, alongside SSH in `SshTerminal.jsx`.
  - **SNMP walk / bulk walk** in the MIB browser, with streamed output and a row cap.
  - **Continuous reachability monitor:** live ping (RTT, loss, jitter) for as long as the panel is
    open, exportable as a report.
  - **Syslog filters** on facility (already stored), app name / MSGID (parsed into new columns),
    OS type (through the device), and saved filters.
- **Codebase touchpoints and approach:**
  - A Telnet branch over the same WebSocket protocol, with the same role and audit checks.
  - `/api/snmp/walk` in `routes/snmp.py`.
  - A WebSocket ping stream added to the `diagnostics.py` tools list.
  - `syslog_receiver.py` parses the RFC 5424 APP-NAME and MSGID and the RFC 3164 tag into new
    `Syslog` columns.
  - `pages/Logs.jsx` gets the new filters.
- **Effort:** **Medium** (each part on its own is Low)

---

## Phase 6: Discovery (2 tasks)

**Theme:** finding devices and how they connect.

**How the tasks stay independent:**
- 6.1 changes host scanning (`discovery_worker.py`, `routes/discovery.py`).
- 6.2 changes link discovery (`topology_discovery.py`, `routes/topology.py`).
- They don't share any code.

### Task 6.1: Discovery inputs and protocol/service detection

- **RFP items:** `#1`, `#4`
- **Current state (Partial):**
  - IP, subnet, range and CSV scans exist, but CSV accepts IPs only
    (`core/membership.py:144`).
  - Detection uses ping and SNMP v2c only (`discovery_worker.scan_host()`, `:441`).
- **Target:**
  - **CSV import with a header row:** IP plus any custom columns, mapped to defined **custom fields**
    (`CustomFieldDefinition`: name, type, required), stored per device and shown, filtered and
    exported in Inventory.
  - **Service detection per host:** TCP probes plus a protocol handshake for HTTP or HTTPS, SSH and
    Telnet banners, SMTP, POP3, WMI (RPC 135 plus WinRM 5985/5986), JMX (RMI registry), SOAP and
    REST endpoints, and PDC/AD (LDAP 389, Kerberos 88). Results go to `device_services`.
  - SNMPv3 is tried during the scan.
- **Codebase touchpoints and approach:**
  - `ScanRequest` (`schemas/topology.py:28`) gets `rows` with column mapping.
  - New `custom_field_definitions` table, with values stored in `Device.attributes` under a
    `custom` namespace (so they're kept separate from facts the poller writes).
  - New `discovery_probes.py` with bounded concurrency inside the existing worker pool.
  - Discovery page: CSV column mapper and a services column.
- **Effort:** **High** (WMI and JMX need deeper checks only if the customer needs those
  credentials; see the questions)

### Task 6.2: Continuous L2/L3 topology discovery

- **RFP items:** `#2`, `#29`
- **Current state (Partial):**
  - Only ARP (`ipNetToMedia`), LLDP remote name and port, and the default gateway
    (`topology_discovery.py:30`).
  - Runs only on `POST /topology/discover`.
- **Target:**
  - **BRIDGE-MIB and Q-BRIDGE-MIB forwarding tables** (MAC → port), with ARP to join MAC and IP.
  - **CDP** (`CISCO-CDP-MIB`), **FDP** (`FOUNDRY-SN-SWITCH-GROUP-MIB` snFdp), and **SONMP**
    (`S5-ETH-MULTISEG-TOPOLOGY-MIB`).
  - LLDP made more precise using chassis ID and local port number.
  - **Learning subnets and segments** from `ipAddrTable` / `ipAddressTable` and `ipCidrRouteTable`.
  - **Scheduled, continuous** runs, with link confidence scores and ageing out of links no longer
    seen.
- **Codebase touchpoints and approach:**
  - `probe_device()` (`:52`) is split into one prober module per protocol.
  - `TopologyLink` gains `discovered_by`, `confidence`, `last_seen_at`; a new `Subnet` model is
    added.
  - A periodic runner in its own `topology_worker` loop, with the interval set in the UI.
  - Topology page: link type and protocol legend, plus a subnet layer.
- **Effort:** **Medium**

---

## Phase 7: Maps and device views (3 tasks)

**Theme:** visualisation: the diagram builder, geographic map and device panel view.

**How the tasks stay independent:**
- 7.1 extends the designer canvas (`topology_map*`, `DesignedCanvas.jsx`).
- 7.2 is a new map view with new device coordinate fields.
- 7.3 is a new tab on the device page.
- They share no files except the routes file `App.jsx`.

### Task 7.1: Visio-like diagram builder (shapes, stencils, images, multiple maps, XML export and import)

- **RFP items:** `#31`, `#32`
- **Current state (Partial):**
  - The React Flow designer (`DesignedCanvas.jsx`) only places real devices
    (`TopologyMapNode.device_id` can't be empty).
  - One map, "Default", with no map switcher (`models/topology_map.py`).
  - Built-in device icons (`isoIcons.jsx`).
- **Target:**
  - **Free shapes** (rectangle, ellipse, cloud, zone, text label, line or arrow), with stencil
    libraries per vendor (Cisco, Juniper, Fortinet, generic) in a palette.
  - **Image upload** for custom icons and backgrounds.
  - **Several maps**, with a switcher and per-map access.
  - **Export and import as XML** (documented schema, plus GraphML for other tools).
- **Codebase touchpoints and approach:**
  - `TopologyMapNode.device_id` becomes optional, and new `kind`, `style` (JSONB), `label`, `w/h`
    and `image_asset_id` columns are added.
  - New `MapAsset` table; image files go under `backend/storage/map_assets/`, checked for type and
    size, with SVG cleaned before use.
  - `routes/topology_map.py` gets map CRUD plus `GET /{id}/export.xml` and `POST /import`.
  - New React Flow node types next to `DesignedNode.jsx`.
- **Effort:** **Medium**

### Task 7.2: Geographic map view

- **RFP items:** `#28`
- **Current state (Partial):** discovered, flat and custom views exist. There are no coordinates
  and no map library.
- **Target:**
  - A map with device and site markers coloured by status, clustering, and links drawn between
    sites.
  - Coordinates set by hand, by CSV, or by geocoding `Device.location` / site.
  - Works offline with a self-hosted tile server option.
- **Codebase touchpoints and approach:**
  - New `Site` model (name, latitude, longitude, address).
  - `Device.site_id` plus optional latitude/longitude overrides.
  - Leaflet (or MapLibre) as a frontend dependency.
  - A "Geo" view added to the `Topology.jsx` view switcher (`:527`), reusing
    `components/topology/status.js`.
  - Configurable tile URL; see the questions about internet access.
- **Effort:** **Medium**

### Task 7.3: Device panel view (faceplate)

- **RFP items:** `#33`
- **Current state (Don't Have):** interface status data exists. The only hardware sensors
  collected are Fortinet's (`app/snmp/fortinet.py`).
- **Target:**
  - A **faceplate per model,** chosen automatically from `sysObjectID` or the ENTITY-MIB model.
  - Ports placed on the faceplate, coloured by status, with a hover tooltip.
  - **Animated fan icon and PSU LED status.**
  - Generic fallback (a port grid generated from `ifTable`) for models without a template.
- **Codebase touchpoints and approach:**
  - Faceplate templates as JSON + SVG in `frontend/src/faceplates/`, matched against
    `Device.attributes` / sysObjectID.
  - New collector (via K2) for ENTITY-SENSOR-MIB / ENTITY-STATE-MIB, `CISCO-ENVMON-MIB` and
    Juniper `jnxOperatingTable` fan and PSU data.
  - New "Panel" tab in `DeviceDetail.jsx` (tabs at `:220`).
  - Agree a first set of models (see the questions).
- **Effort:** **High** (the artwork for each model is the long tail)

---

## Phase 8: Advanced telemetry and inventory (4 tasks)

**Theme:** vendor- and technology-specific collection: WAN QoS probes, CBQoS, virtualisation and
inventory lifecycle.

**How the tasks stay independent:**
- Each task is its own K2 collector module, with its own tables, API router and device-page tab.
- They only meet at the collector registry.

### Task 8.1: WAN QoS probes: IP SLA, RPM, NQA, plus latency, jitter, loss and RTT

- **RFP items:** `#35`, `#36`
- **Current state (Don't Have):** the poller's `ping_host()` returns only up or down
  (`poller_worker.py:306`).
- **Target:**
  - Collect operations from **Cisco IP SLA** (`CISCO-RTTMON-MIB`), **Juniper RPM**
    (`DISMAN-PING-MIB` / `JUNIPER-PING-MIB`) and **Huawei NQA** (`NQA-MIB`), for ICMP, UDP-jitter,
    HTTP, TCP-connect, DNS and FTP operations.
  - Store response time, latency, jitter, packet loss and RTT per operation.
  - An NMS-side ICMP probe (RTT, loss, jitter) for every device, as a fallback that works with any
    vendor.
  - QoS graphs and threshold templates.
- **Codebase touchpoints and approach:**
  - New `app/snmp/ipsla.py`, `rpm.py` and `nqa.py` (same pattern as `fortinet.py`).
  - Operations are found by walking the vendor control tables.
  - Metrics are written as labelled `Metric` rows (`labels: {probe, type, target}`).
  - New "WAN QoS" device tab, plus a summary dashboard.
  - Probes must already be configured on the customer's devices (see the questions).
- **Effort:** **High**

### Task 8.2: CBQoS monitoring (including nested policies)

- **RFP items:** `#37`
- **Current state (Don't Have):** nothing.
- **Target:**
  - Walk `CISCO-CLASS-BASED-QOS-MIB`:
    - `cbQosServicePolicyTable`, `cbQosObjectsTable` (parent and child, for **nested policies**)
    - `cbQosCMStatsTable`: pre- and post-policy bytes and drops per class
    - `cbQosQueueingStatsTable`, `cbQosPoliceStatsTable`
  - Show the policy → class hierarchy tree per interface and direction.
  - Report how well each class is working: drops and use against bandwidth.
- **Codebase touchpoints and approach:**
  - New `app/snmp/cbqos.py` collector.
  - Hierarchy cached in a `cbqos_objects` table, rebuilt when the config changes (checked with
    `cbQosObjectsIndex` / `sysUpTime`).
  - Stats stored as labelled metrics.
  - New "QoS policies" tab with a tree and per-class charts.
  - The RFP answer should say this covers Cisco; other vendors are a roadmap item.
- **Effort:** **High**

### Task 8.3: VM, hypervisor and cluster monitoring

- **RFP items:** `#41`
- **Current state (Partial):** Linux through SNMP HOST-RESOURCES. VMware is only recognised by name
  in `discovery_worker.py` vendor patterns.
- **Target:**
  - **VMware** through the vCenter/ESXi API: hosts, VMs, clusters, datastores, CPU, memory,
    storage and state.
  - **Nutanix** through the Prism v3/v4 REST API.
  - **Citrix Hypervisor / XenServer** through XAPI.
  - **Linux KVM** through libvirt over SSH, or the existing SNMP.
  - A hypervisor → VM inventory tree, with cluster-level rollups.
- **Codebase touchpoints and approach:**
  - New `app/virt/` package with one connector per platform, implementing K2.
  - New credential types (`vcenter`, `prism`, `xapi`) in `models/credential.py`, encrypted with
    Fernet.
  - New `VirtualMachine` / `HypervisorHost` / `Cluster` tables.
  - VMs appear in Inventory as children of their host.
  - Python libraries: `pyvmomi` and `XenAPI`; Prism uses `aiohttp`, which is already installed.
- **Effort:** **High**

### Task 8.4: Inventory completeness and EoL/EoS

- **RFP items:** `#34`
- **Current state (Partial):** vendor, model, OS and installed software are collected; the
  ENTITY-MIB model name is read (`poller_worker.py:106`). Serial numbers, hardware and firmware
  versions, and modules are not.
- **Target:**
  - Collect the full ENTITY-MIB physical inventory: serial number, hardware, firmware and software
    revision, and modules.
  - EoL/EoS lookup from a **curated lifecycle table that admins can import (CSV)**, with an
    optional connector to the Cisco EoX API.
  - Inventory filters for "EoS within N days", plus a lifecycle report section.
- **Codebase touchpoints and approach:**
  - New `HardwareComponent` and `LifecycleRecord` models.
  - Collector added via K2.
  - New lifecycle sections in `reports/data.py` and in the `device_audit.py` device record.
  - Inventory columns and filters in `pages/Inventory.jsx`.
- **Effort:** **Medium**

---

## Phase 9: Reporting and dashboards (2 tasks)

**Theme:** what management sees and receives. Both build on Phase 1 rollups, which merged long
before.

**How the tasks stay independent:**
- 9.1 is the interactive dashboard builder.
- 9.2 schedules the existing report engine (`app/reports/service.py:generate()`).
- They share no code.

### Task 9.1: Dashboard builder, widgets and KPIs with green/amber/red zones

- **RFP items:** `#24` (email delivery excluded; scheduled export is in 9.2)
- **Current state (Partial):**
  - One fixed dashboard (`pages/Dashboard.jsx`, `routes/dashboard.py` with `/pulse` and
    `/summary`).
  - Reports export to PDF, CSV, XLSX and XML.
- **Target:**
  - **Predefined Availability, Performance and Capacity dashboards.**
  - **Drag-and-drop layout** with resizable widgets: table, summary tile, line, area, bar, pie,
    gauge, top-N, map, alarm list.
  - Fixed and dynamic filters, sort, search, group-by, and several thresholds per widget.
  - Export a widget or dashboard to PDF or XLSX.
  - **KPI definitions** with a metric expression, scope, **target value for a period**, and
    **amber and red thresholds**.
  - Shared and personal dashboards.
- **Codebase touchpoints and approach:**
  - New `Dashboard`, `DashboardWidget` (JSON config) and `KpiDefinition` models.
  - A widget data API on top of the Phase 1.2 aggregate and series endpoints.
  - `react-grid-layout` frontend dependency; `recharts` is already installed.
  - Exports reuse the `weasyprint` and `openpyxl` code in `app/reports/render.py`.
- **Effort:** **High**

### Task 9.2: Scheduled reports, saved to a folder or drive

- **RFP items:** `#25` (email excluded), `#24` (the scheduled-generation part; email excluded)
- **Current state (Partial):** reports are generated on demand into `REPORT_DIR`
  (`reports/service.py:25`), with a hash for tamper evidence.
- **Target:**
  - Report schedules (daily, weekly, monthly, cron) for a daily infrastructure summary and for
    custom reports.
  - **Delivery to a configured folder or drive** (local path, mounted NFS/SMB share, or SFTP), with
    naming templates and retention.
  - A new "daily infrastructure summary" report kind (availability, top alarms, utilisation,
    changes).
- **Codebase touchpoints and approach:**
  - New `ReportSchedule` and `DeliveryTarget` models.
  - Scheduler loop added to the existing `compliance_worker.py` process or a new `report_worker`.
  - New kind in `schemas/report.py`'s allowed list and in `reports/data.py`.
  - The delivery-target registry **leaves an `email` slot for later.**
- **Effort:** **Low–Medium**

---

## Phase 10: Scale-out and OT (2 tasks)

**Theme:** deployment architecture, meaning distributed collection and one-way OT ingestion. These
come last because they build on the Phase 1 scheduler, which is merged well before.

**How the tasks stay independent:**
- 10.1 is two-way: remote pollers talk to the central server over HTTPS.
- 10.2 is strictly one-way: its own sender and receiver, with no use of the 10.1 protocol.

### Task 10.1: Distributed (remote) pollers

- **RFP items:** `#43`, `#44` (technical capability; the "no extra cost" part is a commercial
  decision)
- **Current state (Don't Have):** one central poller, locked to a single instance with `flock`
  (`poller_worker.py:42`).
- **Target:**
  - A **remote poller** role that is installed per site or region.
  - Device-to-poller assignment by group or subnet.
  - Remote pollers buffer data locally and send it to the central server in batches; they keep
    working if the link to the centre drops.
  - Heartbeats and health; work moves to another poller when one fails.
  - Optional regional tier (remote → regional → central) for **multi-level** setups.
  - Adding pollers needs no licence step.
- **Codebase touchpoints and approach:**
  - New `PollerNode` model.
  - The single-instance lock becomes per poller node.
  - The remote role runs the 1.1 scheduler on its assigned devices and writes to a local
    SQLite/Redis buffer.
  - The central side gets an authenticated ingest API, `POST /api/collect/batch` (mutual TLS or a
    per-poller token).
  - The `poller_runs` observation windows are tracked per node, so availability stays correct.
  - Packaging: a `docker-compose.remote-poller.yml`.
- **Effort:** **High**

### Task 10.2: OT collection through a unidirectional gateway (data diode)

- **RFP items:** `#45`
- **Current state (Partial):**
  - UDP syslog can already cross a diode (`syslog_receiver.py`).
  - OT vendors are recognised (Siemens, Rockwell, Schneider, Moxa in `discovery_worker.py`).
  - SNMP polling needs two-way traffic and can't cross a diode.
- **Target:**
  - An **OT-side collector** inside the OT network. It polls OT devices (SNMP and ping, optionally
    Modbus or OPC UA health) and **pushes one-way**:
    - UDP datagrams with sequence numbers and forward error correction, **or**
    - file drops for diode vendors that replicate files.
  - A **central receiver** that ingests without ever acknowledging, detects gaps from the sequence
    numbers, and marks OT data as "one-way, unacknowledged".
  - The OT collector is configured offline, through a signed bundle carried across.
- **Codebase touchpoints and approach:**
  - New `ot_edge/` package that reuses the K2 collectors.
  - New `ot_receiver.py` compose role (UDP or file watcher) that writes `Metric`,
    `DeviceStateChange` and `Syslog` rows.
  - Source devices are tagged `zone=ot`.
  - Availability treats a missing sequence range as "unknown", not "down".
  - Diode vendor and transfer mode need confirming (see the questions).
- **Effort:** **High**

---

## Coverage & Exclusion Summary

### Covered by this plan (39 items)

| RFP # | Task | | RFP # | Task |
|---|---|---|---|---|
| 1 | 6.1 | | 23 | 1.2 |
| 2 | 6.2 | | 24 | 9.1, 9.2 *(email excluded)* |
| 4 | 6.1 | | 25 | 9.2 *(email excluded)* |
| 5 | 2.2 | | 26 | 5.2 |
| 6 | 3.2 | | 27 | 5.2 |
| 7 | 4.2 | | 28 | 7.2 |
| 8 | 2.2 | | 29 | 6.2 |
| 10 | 2.1 | | 31 | 7.1 |
| 11 | 2.2, 4.3, 4.4, 5.1 | | 32 | 7.1 |
| 12 | 4.1 | | 33 | 7.3 |
| 13 | 2.1 | | 34 | 8.4 |
| 14 | 5.1 *(email & SMS excluded)* | | 35 | 8.1 |
| 15 | 4.3 | | 36 | 8.1 |
| 16 | 4.4 | | 37 | 8.2 |
| 17 | 1.2 | | 39 | 5.2 |
| 18 | 1.1 | | 41 | 8.3 |
| 19 | 1.1 | | 43 | 10.1 |
| 20 | 3.1 | | 44 | 10.1 *(technical part; pricing is commercial)* |
| 21 | 3.3 | | 45 | 10.2 |
| 22 | 5.1 *(email & SMS excluded)* | | | |

### Skipped as already Complied (5 items)

`#3`, `#9`, `#30`, `#38`, `#42`

### Excluded: email and SMS (deferred)

| RFP # | What was excluded | What is still planned |
|---|---|---|
| **14** | E-mail and SMS channels | Batch file or script, SNMP trap, XML, pop-up, audio (5.1) |
| **22** | E-mail and SMS as time-of-day channels | Time-of-day routing, several recipients and actions, on the non-email channels (5.1) |
| **24** | "Send over email" for generated dashboards and reports | Everything else, including saving to a folder automatically (9.1, 9.2) |
| **25** | "Sent by email to any recipient" | Scheduled daily and custom reports saved to a folder or drive (9.2) |
| **40** | **The whole item.** It's only about sending syslog messages by email or SMS. | Nothing for now. The syslog-to-alarm path and the 5.1 channels are where it would plug in later. |

The 5.1 channel registry and the 9.2 delivery registry both leave named `email` / `sms` slots, so
adding them later won't need any rework.

### Count check

39 covered + 5 skipped + 1 excluded = **45**

---

## Questions and assumptions to confirm before Phase 1

1. **Kickoff contracts (K1–K4):** is it OK to do this short step before Phase 1? It's what makes
   the tasks truly independent.
2. **Severity levels (#11, #12g):** we propose **Critical / Major / Minor / Warning**, with
   **Information** as a non-alarm event level. #12g's "error / warning / information" maps to
   Major / Warning / Information. Confirm the names.
3. **Time-series storage (Task 1.2):** may we switch the Postgres image to **TimescaleDB** for
   continuous aggregates and compression? If not, we'll use plain Postgres rollup tables. Also
   confirm the retention per tier.
4. **Polling floor (Task 1.1):** what is the shortest allowed interval per component (we suggest
   60 s for interfaces and 30 s for availability), and what scale should we design for (devices,
   interfaces, sites)?
5. **Script execution (Task 5.1):** running batch files from alarms is a security risk. Is an
   admin-only, allow-listed script folder acceptable?
6. **Panel view (Task 7.3):** which vendor and model families must have real faceplates first?
   Everything else gets the generic port grid.
7. **Geo map tiles (Task 7.2):** does the customer site have internet access for map tiles, or do
   we need to ship an offline tile server?
8. **Probes (Task 8.1):** will the customer configure IP SLA / RPM / NQA operations on their
   devices, or do we also need to push that configuration?
9. **Hypervisors (Task 8.3):** which platforms and versions are in scope (vCenter version, Nutanix
   AOS/Prism Central, Citrix Hypervisor version, KVM)?
10. **OT diode (Task 10.2):** which diode vendor and model, which transfer mode (UDP, file,
    vendor-specific), and which OT protocols beyond SNMP and ping?
11. **EoL data (Task 8.4):** do we have Cisco EoX API access, or is a curated CSV that admins
    import enough?
12. **Discovery protocols (Task 6.1):** for WMI and JMX, is it enough to detect that the protocol is
    present (port and handshake), or do we also need to collect metrics with credentials? Full
    collection would move to Phase 8 effort.
13. **SNMPv3:** this isn't an RFP line item, but discovery and polling currently use only v2c even
    though v3 credentials can be saved. Should we add it to Task 6.1 (discovery) plus the K2 core
    collector?
14. **Order of work:** phases are numbered by dependency safety, not business priority. Tell us if
    the bid needs specific items (for example #20, #36, #39) earlier, and we'll move those tasks.
    That works because they're independent.
