# Audit Section — Design Plan

Status: **All five phases built and deployed** (2026-10-09). Audit section
redirected to the device estate at the user's correction (2026-10-12) — see
§19, which supersedes the Activity tab described in §14.
Target: `/audit` panel + `GET/POST /api/audit/*`

Decisions taken (2026-10-09): both activity trail and compliance posture in one
section; PDF + CSV/Excel export; append-only hash-chained trail; custom checks
with optional framework tags; internal/private deployment; SSH sessions audited
at open/close/duration/target/outcome with no terminal recording; audit records
kept indefinitely; **one regular table to start, partitioning revisited at
scale**.

See §13 for what Phase 1 actually shipped and where it departs from this plan.

---

## 1. Why this is not a logging feature

The NMS already has two things that look like audit and are not:

| Existing | What it records | Why it is not audit |
|---|---|---|
| `syslogs` | messages *devices* send us | device-sourced, unauthenticated, no actor, auto-registers unknown senders |
| `active_alerts` | threshold breaches | machine-generated state, deleted when stale |

Neither answers the only two questions an auditor asks:

1. **Who changed this, when, from where, and what was the value before?**
2. **Is the estate configured the way policy says it should be — prove it for every device.**

Nothing in the codebase answers (1) at all. Every mutating handler resolves the
authenticated user and then throws it away — `backend/app/api/routes/devices.py:174`,
`credentials.py:57`, `alerts.py:44` all bind it to `_`:

```python
_: User = Depends(require_role(["admin", "operator"])),
```

The identity is already in hand at every write. The whole activity trail is
recovering a value the code currently discards.

---

## 2. Scope: what is audited and what is deliberately not

**Audited (actor-attributable events)**

- auth: login success, login failure, logout, token rejected, account disabled hit
- devices: create, update (field-level before/after), delete, rescan, type/location change
- credentials: create, update, delete, device attachment/detachment (incl. SSH displacement)
- SSH terminal: session opened, closed, duration, target device, credential used
- config: backup triggered, backup succeeded/failed, config viewed, checksum changed
- alerts: acknowledge, delete, rule create/update/delete
- poller: start, stop, owner takeover
- discovery: scan started, range scanned, devices admitted
- agent scripts: script downloaded, with the manager/community it was templated with
- audit itself: report generated, report downloaded, chain verified, partition archived
- users: create, role change, deactivate, password change *(once user management exists)*

**Not audited, on purpose**

- metric samples (≈19 M rows, 30-day window) — the poller writes thousands per
  cycle; chaining them would serialise the poller and bury every human action
- read-only page views and list endpoints — volume without evidentiary value
- syslog ingestion — already its own table

The boundary is: *a human or an operator-triggered job changed something, or a
secret was used.* Poller/worker actions are audited only at the control level
(started, stopped, failed), never per sample.

---

## 3. Data model

Three new tables. One migration per concern so the trail can ship before the
compliance engine.

### 3.1 `audit_events` — the trail

```
seq           BIGSERIAL  PRIMARY KEY     -- chain order, gap-free, never reused
occurred_at   TIMESTAMPTZ NOT NULL       -- server clock, UTC, microsecond
actor_type    VARCHAR(16) NOT NULL       -- user | system | device | anonymous
actor_id      INTEGER NULL               -- users.id; NULL for system/anonymous
actor_name    VARCHAR(100) NOT NULL      -- denormalised: survives user deletion
source_ip     VARCHAR(45) NULL           -- X-Forwarded-For aware, see 4.3
user_agent    VARCHAR(255) NULL
action        VARCHAR(64) NOT NULL       -- device.update, auth.login.failed, ...
object_type   VARCHAR(32) NULL           -- device | credential | alert_rule | ...
object_id     VARCHAR(64) NULL           -- text, so IPs/names work as keys too
object_label  VARCHAR(255) NULL          -- "core-sw-01 (192.168.2.4)" at the time
outcome       VARCHAR(16) NOT NULL       -- success | failure | denied
detail        JSONB NOT NULL DEFAULT '{}'-- redacted before/after, see 4.4
prev_hash     CHAR(64) NOT NULL
row_hash      CHAR(64) NOT NULL
```

Indexes: `(occurred_at DESC)`, `(actor_id, occurred_at DESC)`,
`(object_type, object_id, occurred_at DESC)`, `(action, occurred_at DESC)`,
GIN on `detail` for free-text evidence search.

**One regular table to begin with.** Partitioning was in the first draft and
was dropped: retention is indefinite so growth is certain, but the chain is
ordered by `prev_hash` linkage and verified by a `seq`-ordered scan, neither of
which cares whether the rows live in one heap or twelve. The existing table can
later be attached as the first partition with no rehashing and no break in
verification, so the simpler shape costs nothing to leave. Table and index
growth should be watched, and a migration planned before size becomes the
reason to act rather than the trigger.

`seq` is **not** gap-free and must not be described as such: a rolled-back
transaction consumes a sequence value it never commits, and PostgreSQL makes no
contiguity promise. The verifier tolerates gaps by design.

### 3.2 `compliance_runs` / `compliance_findings` — the posture snapshot

A report must show what was true **when it was issued**, not re-evaluate at
read time. So every evaluation is persisted:

```
compliance_runs
  id, started_at, finished_at, trigger (manual|scheduled|api),
  actor_name, checks_version, devices_evaluated,
  counts: pass/fail/warn/error/skip, chain_head_hash

compliance_findings
  id, run_id FK CASCADE, check_id VARCHAR(32), severity, status,
  object_type, object_id, object_label,
  observed JSONB,          -- the measured value
  expected VARCHAR(255),   -- the policy, in words
  tags VARCHAR[],          -- ['CIS 1.1', 'ISO A.8.9']
  first_seen_run_id,       -- age of the finding, for "open > 90 days"
  waiver_id NULL FK
```

Indexes: `(run_id, severity)`, `(check_id, status)`, `(object_type, object_id)`.

### 3.3 `compliance_waivers` — accepted risk

Without this, operators learn to ignore the report. A waiver carries
`check_id`, optional `object_id`, `reason`, `approved_by`, `expires_at`.
Waived findings stay in the report under their own heading with the reason and
expiry — never silently hidden. Creating a waiver is an audited event.

---

## 4. Capture mechanism

Three paths, because no single one is both complete and precise.

### 4.1 Actor context (contextvars)

`app/core/audit_context.py` holds a `ContextVar[AuditActor]`. A dependency
added to the router — not to each handler — populates it from the already
resolved `get_current_user`, plus IP and user agent from the `Request`. Outside
a request (poller, config worker) the var is unset and resolves to
`system:<component>`. No handler signature changes.

### 4.2 Automatic DB-change capture (SQLAlchemy `after_flush`)

An event listener walks `session.new / session.dirty / session.deleted` for the
audited model classes and emits one event per object, using
`inspect(obj).attrs[field].history` for genuine before/after values. This
catches changes made anywhere, including code paths added later, and gives
field-level diffs that an ASGI middleware never could.

Explicit `await audit.record(...)` calls are added only for events that are not
DB rows: login success/failure, SSH session open/close, script download, config
viewed, report generated, permission denied.

Why not a request-logging middleware as the primary: it sees `PUT /api/devices/7`
and a status code. It cannot say *"location changed from 'Rack 4' to 'Rack 7'"*,
which is the sentence the audit exists to produce.

### 4.3 `source_ip` caveat

The frontend is served separately and there may be a reverse proxy. Reading
`X-Forwarded-For` blindly lets a client forge its own address. Plan: a
`TRUSTED_PROXIES` setting; the left-most XFF hop is used **only** when the
peer address is in that list, otherwise the peer address is recorded. Default
empty = always record the peer. Flagged because a forgeable field in an audit
trail is worse than an absent one.

### 4.4 Redaction

`detail` is built from a **per-model allowlist**, not by dumping the row.
`Credential.password` and `Credential.community_string` are never recorded as
values; a change records `{"password": "<changed>"}`. Agent-script downloads
record that a community was templated and its length, not the string. This is
non-negotiable: `credentials` is the highest-value audit target and the easiest
place to accidentally build a plaintext secret store.

---

## 5. Tamper evidence

### 5.1 The chain

```python
canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False, default=str)
row_hash  = sha256((prev_hash + canonical).encode()).hexdigest()
```

`payload` is every column except `prev_hash`/`row_hash`. Genesis row uses
`prev_hash = "0" * 64`. Canonical form is pinned in the plan because any change
to field order or separators silently invalidates every historical row.

**Concurrency.** `prev_hash` is a read-modify-write on a single global head, so
two parallel writers would fork the chain. Each append takes
`pg_advisory_xact_lock(hashtext('nms_audit_chain'))` before reading the head.
Mutations are human-paced, so the serialisation cost is irrelevant — and it is
the reason §2 excludes metrics.

**Transaction coupling.** The audit row is written in the *same* transaction as
the change it describes. A rolled-back change leaves no audit row, and a
committed change cannot lose its row. The `seq` gap left by a rollback is
expected and the verifier tolerates gaps in `seq` while requiring an unbroken
`prev_hash` linkage.

### 5.2 Enforcement at the database

A chain only proves the rows are consistent with each other; the app must not
be *able* to rewrite them:

```sql
CREATE TRIGGER audit_events_immutable
  BEFORE UPDATE OR DELETE ON audit_events
  FOR EACH ROW EXECUTE FUNCTION nms_audit_reject();   -- RAISE EXCEPTION
```

No UPDATE or DELETE endpoint exists in the API at all. Partition drop runs as a
separate maintenance role.

### 5.3 The honest limitation — anchoring

A hash chain does **not** detect truncation: delete the newest 50 rows and the
remainder still verifies. Two mitigations:

1. **Daily anchor.** A job writes the current head `(seq, row_hash, event_count)`
   to `backend/audit_anchors/YYYY-MM.jsonl` outside the database and as an
   `audit.chain.anchored` event. Any truncation past an anchor is provable.
   A file on this host is a real control against an application compromise or
   a database user, and **no control at all against root on this machine**,
   who can rewrite the anchors as easily as the table. Phase 5 moves anchors to
   storage this host cannot retroactively edit — an append-only remote log,
   object storage with a retention lock, a second machine, or signing with a
   key held elsewhere. Anchoring starts in Phase 1 regardless, because an
   anchor log can only attest the period it has been running.
2. **Reports pin the chain.** Every generated report embeds the head hash, the
   event count and the verification result for its window. An issued report is
   therefore an external witness to the trail's state on that date.

Optional later: sign each anchor with an Ed25519 key held outside the DB.

### 5.4 Verification

`POST /api/audit/verify` streams rows by `seq` in 10 000-row batches,
recomputes, and returns `{ok, events_checked, head_seq, head_hash,
first_break_seq, anchors_matched}`. It is itself an audited event. The UI shows
a chain status badge and the last verification time.

---

## 6. Compliance engine

### 6.1 Check definition

Checks live in `backend/app/audit/checks/*.py`, registered by decorator:

```python
@check(id="CRED-02", title="Device has an SSH credential for config backup",
       severity="medium", scope="device", tags=["CIS 1.4", "ISO A.8.9"],
       expected="Every managed device has exactly one SSH credential attached")
async def ssh_credential_present(ctx): ...
```

`ctx` carries a pre-loaded snapshot (devices + credentials + latest metric
timestamps + backup recency + software) so the whole run is a handful of
queries, not N per device. A check returns findings; an exception inside one
check is recorded as `status="error"` for that check and does not abort the run.
`checks_version` is a hash of the registry, stored on the run, so two runs are
only comparable when they measured the same policy.

### 6.2 Initial check set

Grounded in data this NMS already holds. Four of these fail *right now* on this
deployment — marked ⚠.

**Access & secrets**
- ⚠ `USER-01` default `admin` / `admin123` still accepted (seeded at `app/main.py:36`) — **critical**
- `USER-02` admin-role account count and last-login age
- `USER-03` inactive accounts still enabled
- ⚠ `CRED-01` default SNMP community in use — the seeded `SNMP-Public` = `public` (`app/main.py:41`) — **high**
- `CRED-02` device with no SSH credential → config backup impossible
- `CRED-03` one credential attached to more than N devices (blast radius)
- `CRED-04` credential attached to no device (orphaned secret)
- ⚠ `CRED-05` credential name with leading/trailing whitespace (`"192.168.2.103 "` exists today) — **low**

**Monitoring coverage**
- `SNMP-01` device with `snmp_status != 'on'` → no telemetry at all
- `SNMP-02` device reachable by ping but SNMP-dead → agent not installed
- `SNMP-03` device missing host-resources MIB (no CPU/RAM) — e.g. device 904
- `SNMP-04` device with no metric sample in the last 2 polling cycles
- `LOG-01` device sending no syslog in 30 days

**Configuration management**
- `CFG-01` device never backed up
- `CFG-02` newest backup older than the policy window (default 30 days)
- `CFG-03` running-config checksum changed with no corresponding `config.backup`
  audit event in the window → **a change nobody recorded**, the single most
  valuable finding in the set
- `CFG-04` backup file referenced in `config_metadata` missing from disk

**Inventory hygiene**
- `INV-01` device with no `device_type`, `location` or `vendor`
- `INV-02` device down for more than 7 days — decommissioned but still polled
- `INV-03` device present in inventory but on no topology map
- `INV-04` duplicate hostname across distinct IPs
- `OS-01` OS/firmware string matching the configured EOL list

**Software**
- `SW-01` installed software matching a denylist (unauthorised software)
- `SW-02` software inventory never collected for a device

**Operations**
- `ALERT-01` critical alert unacknowledged beyond SLA
- `ALERT-02` metric collected estate-wide with no alert rule covering it
- `AUDIT-01` chain verification status and anchor coverage
- `RET-01` metric retention window differs from the configured policy

### 6.3 Scheduling

Reuses the existing screen-supervisor pattern (`run-poller-v2.sh`), not a new
daemon: `run-compliance-v2.sh` wakes on an interval, takes an `fcntl.flock`
singleton — the same lock discipline already in `poller_worker.py`, chosen
specifically because the two-owner bug in `/api/poller/status` is a known
hazard in this codebase and must not be reproduced here.

---

## 7. API surface

```
GET  /api/audit/events              filters: from,to,actor_id,action,object_type,
                                    object_id,outcome,q · keyset page via seq
GET  /api/audit/events/{seq}        one event, full detail
GET  /api/audit/actions             distinct action vocabulary (for filter UI)
GET  /api/audit/objects/{type}/{id}/history   everything ever done to one object
POST /api/audit/verify              chain verification
GET  /api/audit/chain               head seq/hash, event count, anchor status

GET  /api/audit/compliance/runs            run history with counts
POST /api/audit/compliance/runs            evaluate now  (admin)
GET  /api/audit/compliance/runs/{id}       findings, filterable by severity/tag/status
GET  /api/audit/compliance/checks          the registry, with current policy values
GET  /api/audit/compliance/trend           pass-rate per run, for the sparkline
POST /api/audit/compliance/waivers         create  (admin)
DELETE /api/audit/compliance/waivers/{id}  revoke  (admin)

POST /api/audit/reports                    generate: {kind, from, to, format, sections}
GET  /api/audit/reports                    list previously issued reports
GET  /api/audit/reports/{id}/download      the stored artefact
```

Pagination is **keyset on `seq`**, not `OFFSET`. Deep offsets on a table that
only grows is the mistake that made `/metrics/latest` return a truncated page.

**Authorisation.** Read access requires a new `auditor` role: read-only
everywhere plus full audit read, no mutation rights. Without it the only way to
let a reviewer in is to make them `admin`, which defeats the purpose. `admin`
keeps full access; `operator` and `read-only` can see only their own events.

---

## 8. UI

New route `/audit`, lazy-loaded like every other page (`App.jsx:22-29`), under a
new sidebar section `Governance` → `Audit` (`Sidebar.jsx:34`), icon `ShieldCheck`.
Three tabs.

### Tab 1 — Activity
- filter bar: date range, actor, action, object, outcome, free text
- virtualised table: time · actor · action · object · outcome, severity-tinted
- row expands to the before/after diff, source IP, user agent, `seq` and `row_hash`
- chain status badge: `verified · 128 430 events · head 9f3c…` + Verify button
- "Export this view" → CSV honouring the current filters
- an object link jumps to that object's full history

### Tab 2 — Compliance
- header score: pass rate, delta vs previous run, last run time, Run now
- severity summary strip: critical / high / medium / low counts
- findings grouped by check, expandable to the affected devices
- each finding shows observed vs expected and its framework tags
- device drill-down: every failing check for one device
- trend sparkline over the last N runs
- waiver action with reason and expiry, inline

### Tab 3 — Reports
- generate form: kind (activity / compliance / combined), date range, section
  checkboxes, format
- issued-report list with who generated it, window, format, size, download
- generation runs in a background task with a progress toast — a 90-day activity
  PDF is not a request-cycle operation

Also: a **"History" button on `DeviceDetail`** and on each credential row. The
audit section is where you investigate; the device page is where you *notice*.

Styling uses the existing tokens only (`--bg-surface`, `--text-secondary`,
`--danger`, …) so both themes work with no new CSS.

---

## 9. Report generation

- **Template:** Jinja2 → HTML → **WeasyPrint** → PDF. Jinja2 is already a
  dependency; WeasyPrint is the one new one, and this host already has
  `libpango`/`libcairo`, so it installs cleanly. Chromium-headless rejected as
  a 300 MB dependency for one feature; ReportLab rejected because hand-placed
  coordinates for a table-heavy document is a maintenance tax.
- **CSV:** stdlib `csv`, one file per section, zipped when several are selected.
- **Excel:** `openpyxl`, one worksheet per section with a frozen header row.
- **Sections:** cover page (scope, window, generator, generation time) · executive
  summary · compliance score and severity breakdown · findings by check ·
  waivers with justifications · activity statistics (events by action and by
  actor) · privileged-action detail (credential and user changes in full) ·
  configuration-change log · **chain attestation** (head seq, head hash,
  verification result, anchors covering the window) · appendix: device roster.
- Artefacts stored under `backend/audit_reports/`, with a DB row carrying the
  file's own SHA-256. Generation and download are both audited. Reports are
  immutable: regenerating produces a new one.

---

## 10. Retention

`AUDIT_RETENTION_MONTHS`, default **0 = keep forever**. Deliberately decoupled
from `METRICS_RETENTION_DAYS=30`: the retention sweep in
`poller_worker.py` must never touch these tables, and the plan adds a test that
asserts that. When a limit is set, expiry is a partition detach → export to
`backend/audit_archive/` → drop, recorded as an anchored `audit.archive` event
naming the seq range and its hash boundaries.

`compliance_findings` is pruned differently: keep every run's counts forever,
keep full findings for the last N runs plus every run that produced an issued
report (so any report can be reproduced from its source rows).

---

## 11. Build order

| Phase | Ships | Rough size |
|---|---|---|
| **1. Trail core** | migration, `AuditEvent`, chain + advisory lock, immutability trigger, contextvars actor, `after_flush` capture for Device/Credential/AlertRule, explicit auth events, `GET /events`, verify endpoint | backbone — nothing is retrofittable later, so this lands first |
| **2. Activity UI** | `/audit` Activity tab, filters, diff expansion, chain badge, CSV export, `auditor` role, History buttons on DeviceDetail and Credentials | the panel becomes useful |
| **3. Compliance engine** | runs/findings migration, check registry, snapshot context, the §6.2 set, `POST /runs`, scheduler script | the posture half |
| **4. Compliance UI + waivers** | Compliance tab, drill-downs, trend, waiver flow | |
| **5. Reports** | WeasyPrint templates, CSV/XLSX writers, background generation, report store, chain attestation, anchoring job | the deliverable |

Phase 1 before everything else for one reason: an audit trail that starts on the
day it is switched on is honest, and one that claims to cover earlier activity
is not. Every day Phase 1 is delayed is a day with no evidence.

---

## 12. Risks and things I will get wrong without a decision

1. **Default credentials are live.** `USER-01` and `CRED-01` will fail on day
   one because `admin`/`admin123` and community `public` are seeded in
   `app/main.py`. The report will say so in writing. Worth fixing before the
   first report is issued rather than after.
2. **Backfill.** `devices.created_at` exists but no actor does. Pre-existing
   objects get a single synthetic `*.preexisting` event at the genesis of the
   chain, stating the trail began on date X. No invented actors.
3. **Clock.** `occurred_at` is the server clock. If the host clock moves, the
   chain stays valid but timestamps lie. Anchors record wall-clock vs monotonic
   drift so a jump is visible.
4. **WebSocket SSH.** `ws_ssh.py` authenticates by token in the URL, outside the
   normal dependency chain, so it needs its own explicit audit calls — easy to
   miss, and an unlogged interactive root shell is the worst possible gap.
5. **Keystroke recording is not in scope.** Session open/close/duration/target
   is audited; terminal contents are not. Full session capture is a separate
   decision with privacy and storage consequences — say the word and I will
   scope it.
6. **Volume.** ~50–500 events/day at this estate's size; a decade is single-digit
   millions. Not a concern, provided §2's exclusions hold.

---

## 13. Phase 1 — as built (2026-10-09)

Deployed to `nms_db_v2`. 44 tests pass against a real PostgreSQL instance.

### Files

| Path | What it is |
|---|---|
| `app/models/audit_event.py` | the table. No foreign keys, on purpose |
| `app/audit/canonical.py` | the hashed byte format, pinned as a wire format |
| `app/audit/context.py` | actor ContextVar, component detection, `client_ip` |
| `app/audit/redaction.py` | allowlist types, secret scrubbing, value bounds |
| `app/audit/registry.py` | which ORM classes are audited, and which fields |
| `app/audit/recorder.py` | chain append, flush listeners, `record()` |
| `app/audit/verify.py` | chain verification |
| `app/audit/anchor.py` | publishing the head outside the database |
| `app/api/routes/audit.py` | read-only query API |
| `app/schemas/audit.py` | response models |
| `migrations/versions/d3e4f5a6b7c8_*.py` | table, indexes, immutability triggers |
| `audit_verify.py` | CLI verification, exit codes for cron |
| `manage.py` | local user administration (there is no user API) |
| `tests/` | 44 tests, see `tests/README.md` |

### Departures from the plan above

**Capture installs itself on model import, not per entry point.** There are
five entry points today and the sixth will be written by someone who has not
read this document. A process that opens sessions without the listeners
registered commits changes with no trail, and that failure is invisible — no
error, no log line, no gap the UI can show. `app/models/__init__.py` therefore
calls `install()` as an import side effect, which is a deliberate trade of
purity for a property the feature cannot do without.

**`status` and `snmp_status` are not audited.** They are poller-owned
telemetry, rewritten for all 1017 devices on every 30-second cycle
(`poller_worker.py:556-560`). Auditing them would add thousands of
machine-authored rows a day and bury the handful a person caused — the failure
mode that makes audit logs go unread. Verified in production: zero
poller-authored events across several cycles. Availability history stays in
`metrics` and `active_alerts`, which is where the compliance checks read it.

**Secret changes are a list, not a mapping.** `scrub()` strips any key whose
*name* looks like a secret, so `{"password": "<changed>"}` had its own marker
redacted by the backstop. The record is now
`[{"field": "password", "change": "<changed>"}]`, which keeps the field name
legible without exempting any subtree from scrubbing. An exemption would have
been the first thing to go wrong later.

**The component is detected, not configured.** `NMS_COMPONENT` still wins, but
the workers run under long-lived screen supervisors whose environment was
fixed when the supervisor started — editing a run script does not reach a
running loop. Found in practice: the restarted poller had no `NMS_COMPONENT`
and would have recorded its changes as `system:api`. The fallback reads the
entry point's own filename.

**A failed audit write rolls back the change.** The alternative — commit, log
the audit failure — produces exactly the silent unrecorded change this feature
exists to prevent.

### Two unrelated hazards found and fixed on the way

**`alembic.ini` pointed at the wrong database.** It shipped
`sqlalchemy.url = .../nms_db`, but this application runs against `nms_db_v2`.
`nms_db` belongs to a different product and its `alembic_version` holds
`o1p2q3r4s5t6`, a revision that exists in no migration tree here, so
`alembic upgrade head` either failed on an unknown revision or targeted a
database this application does not own. `migrations/env.py` now takes
`settings.DATABASE_URL`, so alembic and the app agree by construction.

**`config.py` defaulted to the same wrong database.** Every run script exports
`DATABASE_URL`, so the API and poller were fine — but any script run without
it was not. `manage.py list-users` read the other product's user table on its
first run here. The default now names `nms_db_v2`, and both CLIs print the
database they are pointed at before doing anything.

Related: `nms_db_v2` is shared with that other product, which owns ~15
populated tables absent from `Base.metadata` — including `audit_sessions`,
`audit_commands`, `audit_file_transfers`, `login_logs` and `operation_logs`.
`alembic revision --autogenerate` proposed dropping every one of them, and the
drop looked entirely routine in the generated script. `env.py` now filters
reflected tables this application does not declare. This is why the recent
migrations in the tree are hand-written.

### Actions recorded today

```
auth.login              auth.login.failed       auth.login.denied
auth.access.denied      device.create           device.update
device.delete           credential.create       credential.update
credential.delete       alert.update            alert.delete
alert_rule.create       alert_rule.update       alert_rule.delete
user.create             user.update             user.delete
config_backup.create    config_backup.delete    ssh.session.open
ssh.session.close       ssh.session.failed      ssh.session.denied
audit.chain.verified    audit.chain.anchored    audit.trail.initialised
```

Still to wire in Phase 2, each a one-line `record()` call: config backup
trigger and view, agent-script download, discovery scan start, poller
start/stop, and the credential-device assignment endpoint (which changes links
through Core statements the ORM listener does not see).

### Phase 1 exit conditions

| Condition | Status |
|---|---|
| Critical mutation tests pass | create, update, delete, link changes, no-op updates |
| Rollback tests pass | rolled-back change leaves no event; captures do not leak into the next flush; a failed audit write rolls back the change |
| Concurrent writes preserve the chain | 12 parallel writers, no shared predecessor, chain verifies |
| No tested event exposes secrets | password and community scanned for across every byte of every row, in the ORM path and the free-form `record()` path |

---

## 14. Phase 2 — as built (2026-10-09)

68 tests pass. Frontend builds clean; the Audit chunk is 17.4 kB and lazy, so
it adds nothing to first paint.

### Files

| Path | What it is |
|---|---|
| `app/api/routes/audit.py` | `EventFilters` dependency, `/actors`, `/events.csv`, permission matrix |
| `frontend/src/pages/Audit.jsx` | the section, three tabs |
| `frontend/src/components/audit/ActivityTab.jsx` | filters, keyset paging, row expansion, export |
| `frontend/src/components/audit/EventDetail.jsx` | before/after rendering per detail shape |
| `frontend/src/components/audit/ChainStatus.jsx` | integrity badge, Verify, Anchor |
| `frontend/src/components/audit/ObjectHistory.jsx` | per-object history dialog |
| `frontend/src/components/audit/eventMeta.js` | icons, labels, namespaces, links |
| `tests/test_audit_permissions.py` | 24 tests, the phase exit condition |

### The permission matrix

| Role | Events visible | Detail | Verify / anchor | Bulk export |
|---|---|---|---|---|
| admin | all | full | yes | yes |
| auditor | all | full | yes | yes |
| operator | own only | full | no | own only |
| read-only | own only | withheld | no | no |

Three choices worth stating:

**"Own only" rather than "none"** for operator and read-only. Answering "what
did I just do?" is useful and harmless; watching every other account is
neither, and would turn the trail into a surveillance tool for anyone who can
log in.

**Detail withheld from read-only, not the event.** The before/after payload
carries old values, inventory detail and the shape of credential changes. The
fact and the subject are not sensitive; the content is. A withheld event still
shows who acted, on what, and the outcome, with an explicit note rather than
an empty panel.

**Export refused to read-only, not stripped.** A paginated read of one's own
events is a different act from pulling the set down as a file, and the second
is the one that shows up in exfiltration. Taking an export is itself recorded
as `audit.export`, with the filter that produced it, the row count and the
chain head it was taken at.

Fetching another user's event by `seq` returns **404, not 403** — a 403 would
confirm the event exists, which is itself information about what someone else
did.

### Departures and findings

**The export is server-side and refuses to truncate.** A client-side export
would serialise whatever the browser had loaded — one page — and label it as
the result of the filter, in a file that goes into an audit pack as evidence.
So `GET /audit/events.csv` applies the same `EventFilters` as the view, and
if more than `MAX_EXPORT_ROWS` match it returns **413 with an explanation**
rather than a file silently cut off at the cap. A truncated evidence file with
nothing in it to say so is a misleading document, and misleading documents are
what this feature exists to prevent.

**`EventFilters` uses `Annotated`, not `Query()` defaults.** With `Query`
objects as defaults, instantiating the class anywhere other than through
FastAPI's dependency resolution — a test, a report generator, a scheduled
export — binds a `Query` instance as the filter value, and the first string
operation on it raises `TypeError`. Found by the permission tests, which call
the handlers directly. Phase 5's report generator would have hit the same wall.

**Alert updates are now human-only.** Found in production data within minutes
of deploying Phase 2: the poller clearing a threshold alert produced
`alert.update` authored by `system:poller`, which reads exactly like somebody
changed the alert. `ModelAudit` gained `actor_types`, and `ActiveAlert` is
restricted to `{"user"}` — an operator's acknowledgement still records,
because that request carries a user actor, while the poller's own
housekeeping does not. Same class of problem as the `status`/`snmp_status`
churn in Phase 1, and the same resolution: machine writes to a table are
telemetry, human writes to it are acts.

**The action vocabulary is read from the data.** Icons, labels and the filter
dropdowns are derived from `GET /audit/actions` and keyed by namespace, so an
action added on the server appears correctly in the UI with no frontend
change. Only a handful of exact actions override the namespace icon, and only
where it would actively mislead (a failed login should not wear the same icon
as a successful one).

**Compliance and Reports tabs are visible and explicitly empty.** Hiding them
would leave a reviewer unable to tell "this system has no findings" from
"this system does not yet check". Each says which it is.

### Actions now recorded

Phase 1's set, plus the call sites that needed explicit instrumentation:

```
credential.devices.assign    config.backup.trigger    config.view
agent_script.download        discovery.scan.start     poller.start
poller.stop                  audit.export
```

`credential.devices.assign` is the one that mattered most: that endpoint
changes `device_credentials` with Core insert/delete statements, so the flush
listener never saw it — attaching a credential to forty devices, and
displacing forty SSH profiles as a side effect, left no trace at all.

`agent_script.download` records the manager address and that a community was
supplied, never the community itself. An audit row is immutable and kept
indefinitely, so recording it would create a permanent plaintext copy of a
live credential in the one table nobody can clean up.

### Phase 2 exit condition

| Condition | Status |
|---|---|
| Each role sees only the events it is authorised to see | 24 tests, including the filter-widening and fetch-by-seq bypasses |
| Each role sees only the detail it is authorised to see | detail withheld from read-only on the list and single-event routes |
| Bulk export honours the same scope | operator export scoped to own events, read-only refused, export recorded |

---

## 15. Operational findings (2026-10-09, post-reboot)

### The NMS did not survive a reboot

The host rebooted at **07:01 for a kernel update** (`7.0.0-34` → `7.0.0-38`).
Nothing brought the stack back: no systemd unit, no cron entry, no
`/etc/rc.local`. The three `screen` sessions that run the backend, the poller
and the frontend are started by hand and do not survive a reboot, so the
entire NMS was down from 07:01 until it was noticed — no API, no collection,
no alerting, and a hole in every metric series. The reboot history shows four
of these, so it recurs.

Fixed with `start-screens-v2.sh` plus a `@reboot` entry in root's crontab.
Deliberately screen-based rather than systemd units: that is how the
deployment already works, `screen -r nms_v2_backend` is how its logs are
read, and each session runs the existing `run-*.sh` supervisor so the
environment stays defined in one place. The script is idempotent, waits for
PostgreSQL with `pg_isready` before starting anything (`@reboot` fires before
the database is necessarily accepting connections), and logs to
`backend/storage/boot-start.log`. Tested cold: all three sessions torn down,
script run, all three back with API and UI returning 200.

To undo: `crontab -e` and remove the `@reboot` line.

### `service.start` closes the gap this exposed

An eight-minute hole in the trail with nothing in it to say why is
indistinguishable from eight minutes in which nothing happened, or from eight
minutes somebody removed. The API now records `service.start` on every
startup, so a gap has an explanation inside the trail rather than only in
somebody's memory.

Repeats inside a five-minute window are collapsed. `run-backend-v2.sh`
respins uvicorn three seconds after it exits, so a crash loop would otherwise
write a row every few seconds into a table that is append-only by design and
retained indefinitely by policy — rows nobody could ever remove. Twelve start
events an hour still makes a loop obvious without letting it flood the trail.

### Two things noticed, not changed

**Graceful shutdown can hang.** `SIGINT` to uvicorn left it at *"Waiting for
background tasks to complete"* for over 60 seconds and it needed `SIGKILL`.
`run-backend-v2.sh` waits for uvicorn to exit before respinning, so a hung
drain keeps the backend down for as long as it lasts. Likely the poller
watchdog task or an open `/api/ws/events` WebSocket. Pre-existing, worth a
look, not touched here.

**`npm exec vite --config …` silently ignores the config.** Without the `--`
separator npm consumes `--config` for itself and vite starts on its own
defaults — `localhost:5173` instead of `192.168.2.190:5000` — so the UI comes
up where nobody is looking, with no error. `start-screens-v2.sh` uses
`npm exec -- vite …`.

### The server is not slow because of this work

Measured with the stack down and then up, 8 cores:

| | CPU busy |
|---|---|
| Box with the NMS stopped | **5.2%** |
| Box with the NMS running | **7.0%** |
| The entire NMS (poller + API + its PostgreSQL) | **0.85%** |

Load average settled to 0.74 once the post-reboot start-up storm cleared
(it peaked at 5.09 during it). No OOM kills in the previous boot, which ran
1 day 18 hours. Disk is doing ~23 writes/s and no reads. Poller cycle is
105.6s for 1017 devices, holding 475 file descriptors against a limit of
1,048,576. The audit trail added 2 rows in 15 minutes.

The heaviest single tenant is **k3s + containerd at 2.6%**, and this host also
runs ArgoCD, Docker, Loki, Traefik, MariaDB, Redis, a Datadog agent, an
Amazon CloudWatch agent, a PHP scheduler and a second ITSM application. The
box is ~93% idle; the slowness was the reboot storm, plus the test suite,
headless Chromium screenshots and Vite builds this work was running at the
time — all transient, none of them the NMS itself.

---

## 16. Phase 3 — as built (2026-10-09)

The compliance engine. 84 tests pass. A full run over 1017 devices and 27
checks takes **3.7 seconds**.

### Files

| Path | What it is |
|---|---|
| `app/models/compliance.py` | `ComplianceRun`, `ComplianceFinding` |
| `app/compliance/registry.py` | the `@check` decorator, `Finding`, `checks_version` |
| `app/compliance/policy.py` | policy loading, defaults, per-check overrides |
| `app/compliance/context.py` | the snapshot every check reads |
| `app/compliance/runner.py` | execution, error isolation, capping, persistence |
| `app/compliance/checks/*.py` | 27 checks in six modules |
| `app/api/routes/compliance.py` | runs, findings, catalogue, trend |
| `compliance_policy.yml` | thresholds, denylists and framework tags |
| `compliance_worker.py` + `run-compliance-v2.sh` | hourly scheduled runs |
| `tests/test_compliance.py` | 15 tests, the phase exit condition |

### First run against the live estate

```
27 checks over 1017 devices · 7 failing, 7 warning, 10 passing, 3 skipped, 0 errors
```

| Check | Severity | What it found |
|---|---|---|
| `USER-01` | critical | `admin` still accepts the password seeded in `app/main.py` |
| `CRED-01` | high | `SNMP-Public` is community `public`, and **1017 devices are polled with it** |
| `ALERT-01` | high | 4 critical alerts past SLA — one on `soc7` open **3215 hours** |
| `SNMP-01` | high | ~470 devices answer ping, have a credential, and run no agent |
| `CFG-01` | medium | 5 network devices have never been backed up |
| `CRED-02` | medium | the same 5 have no SSH credential, so they cannot be |
| `CRED-03` | medium | one credential spans the whole inventory |

Three checks report **skip**, not pass: `OS-01` and `SW-01` have empty
pattern lists, and `LOG-01` has no syslog anywhere to measure. An empty list
means "nothing configured", and reporting that as a clean pass would be a
false assurance.

### Design decisions

**Checks read a snapshot, never the database.** A per-check, per-device query
over a thousand devices and twenty-seven checks is twenty-seven thousand
round trips — the engine would get slower every time somebody added a check,
which is exactly the pressure that stops people adding them. The snapshot is
a fixed handful of queries however many checks exist, and it is time-bounded:
"last metric per device" over the recent window is an index range on the
primary key, where the same question over the whole 19-million-row table is a
full scan.

**`checks_version` hashes the registry *and* the policy.** The same code with
a tightened threshold measures something different. Without the policy in the
hash, a stricter rule would look like the estate degrading between two
"comparable" runs. The trend endpoint marks each point comparable or not so a
chart can break the line instead of implying a like-for-like move.

**A passing check writes a row.** "No findings" and "the check did not run"
are identical in an empty table, and an auditor has to be able to tell them
apart.

**An error is not a pass.** A check that raises is caught, recorded as an
`error` finding against that check, and the run continues. A run that aborts
halfway produces a report that looks clean in the areas it never reached.
The finding says in words: *treat it as unchecked, not as passing.*

**A disabled check is skipped, not omitted** — for the same reason.

**The community string is never written to a finding.** `CRED-01` records
that a credential uses a well-known community and how many devices are
exposed; it does not record which string. A report that quotes the credential
it is complaining about has published it to everyone who reads the report.

### Two problems the first run exposed, and the fixes

**1027 "failures" is not a report.** `SNMP-01` matched 1010 devices,
`SNMP-02` 474 and `INV-01` 1016 — the handful of findings that mattered were
buried. Two changes:

- **`SNMP-01` and `SNMP-02` no longer overlap.** Both were reporting the same
  ~470 devices, once at high and once at medium. `SNMP-01` is now *reachable,
  credentialled, not answering*; `SNMP-02` is *reachable with no credential at
  all*. `SNMP-01` also stopped reporting devices that are simply switched off,
  which was restating their down status at high severity.
- **A per-check cap** (`max_findings_per_check`, default 50). Beyond it the
  check lists the first N by label — deterministic, so two runs over an
  unchanged estate list the same objects — and adds one summary finding
  carrying the true total. The total is stated, never quietly dropped.

The headline is now **checks**, not findings: `checks_failing`,
`checks_warning`, `checks_passing` on the run. "Seven checks failing" is
actionable; "1027 findings" is a number that rises with the size of the
estate and tells nobody what to do.

**"Worst first" was only sorting one page.** `LIMIT` was applied in SQL and
the sort in Python afterwards, so on a large run the critical findings could
be left out of the top of the list entirely — caught against the live estate,
where `USER-01` was missing from the first six rows of a worst-first query.
Ordering is now a SQL `ORDER BY`, with a regression test that asks for one
row and checks it is the same row the unlimited query put first.

### Two testing problems found

**The suite was reading production state.** `check_anchors()` reads
`backend/audit_anchors` from the host, so a real anchor recorded against the
production chain made `AUDIT-01` fail inside the test database for reasons
unrelated to the test. An autouse fixture now points the anchor directory at
`tmp_path` for every test.

**`CheckSpec` is frozen**, so the "one broken check does not abort the rest"
test cannot monkeypatch a spec in place — it swaps the registry entry with
`dataclasses.replace`. That is the dataclass doing its job: a check must not
be redefinable at runtime.

### Scheduling

`compliance_worker.py` takes an `fcntl.flock` singleton, the same discipline
`poller_worker.py` uses. Two concurrent runs would not corrupt anything — the
tables are ordinary — but they would write two runs seconds apart with
near-identical findings and make the trend chart show the scheduler rather
than the estate. The poller's two-owner problem is a known hazard here and
was not worth reproducing. A failed run logs and continues rather than
exiting, because a worker that stops on the first error silently stops
producing evidence.

Added to `start-screens-v2.sh` as a fourth session, so it survives a reboot
along with the rest.

### Phase 3 exit condition

| Condition | Status |
|---|---|
| Checks produce repeatable results | two runs over an unchanged estate agree on version, counts and the exact finding set |
| Errors do not abort unrelated checks | a raising check records `error` and the other 26 still run |
| Findings trace to the device and the policy | every finding carries `object_type`/`object_id`/`object_label`, the `expected` rule in words, and the policy's framework tags |

---

## 17. Phase 4 — as built (2026-10-09)

Compliance UI and waivers. 97 tests pass.

### The property that matters

A waiver approved today must not alter what a report issued last month
said. Waivers are therefore resolved and **stored on the finding when the
run is written**, never joined in at read time. Verified against the live
estate:

```
CFG-01 in the NEW run 5          CFG-01 in the OLD run 4
  fail    192.168.2.3              fail    192.168.2.12   waiver=None
  fail    192.168.2.4              fail    192.168.2.3
  waived  192.168.2.12  waiver=1   fail    192.168.2.4
```

Revoking is equally non-retroactive in the other direction: the run made
while the waiver was in force still says `waived`.

### Design

**`waived` is its own status**, ranked between `warn` and `skip`. Folding it
into pass would hide it; leaving it as fail would mean the waiver did
nothing. A check only counts as accepted when *all* of its findings are —
which is why one waived device left `checks_failing` unchanged while
`count_waived` rose.

**Revoked, never deleted.** No delete endpoint exists, and the foreign key
from findings is `ON DELETE RESTRICT`, so the database enforces it. Who
accepted which risk and who later withdrew it is the record an auditor asks
for.

**Waivers apply before capping.** Ordering matters: a check with sixty
waived failures would otherwise still cap at fifty and emit a summary
claiming sixty objects affected — counting risks somebody had already
signed for.

**Open-ended waivers need explicit acknowledgement**, and the UI makes it a
second deliberate action. A waiver with no end date never comes back for
review; it is a permanent exception that looks like a decision. A reason
under ten characters is refused outright.

**Waiver events are attributed explicitly**, not through the ambient actor
contextvar. `get_current_user` always sets it in production, but for the one
field in this feature where attribution carries the most weight — who signed
for a risk — the event and the row's `approved_by` should agree by
construction rather than by both reading the same variable.

### Found while building it

- **The suite leaked waivers between tests.** `compliance_waivers` was
  missing from the cleanup fixture, so an expired-waiver test inherited a
  live one from an earlier test and failed for the wrong reason.
- **`CheckSpec` being frozen** blocked monkeypatching a spec in place; the
  test swaps the registry entry with `dataclasses.replace` instead. That is
  the dataclass doing its job — a check must not be redefinable at runtime.

---

## 18. Phase 5 — as built (2026-10-09)

Reports and independently protected anchors. 118 tests pass.

### Files

| Path | What it is |
|---|---|
| `app/models/report.py` | the issued-document record |
| `app/reports/data.py` | one gather, nine sections |
| `app/reports/render.py` | PDF, CSV bundle, workbook |
| `app/reports/service.py` | generation, storage, checksum, verification |
| `app/reports/templates/` | `report.html` + `report.css` (print stylesheet) |
| `app/api/routes/reports.py` | issue, list, verify, download |
| `app/audit/anchor_sinks.py` | Ed25519 signing and off-host shipping |
| `frontend/src/components/audit/ReportsTab.jsx` | the Reports tab |
| `tests/test_reports.py` | 14 tests, the phase exit condition |

### First report against the live estate

A combined PDF: **44 pages, 162 KB**, pinned to compliance run 5 and audit
chain head 46. The attestation page states the head hash, that 47 rows were
rehashed and verified, that two anchors still match — and, in a box of its
own, what that does and does not prove.

### Design

**One gather, three renderers.** The PDF, the CSV bundle and the workbook
read the same `ReportData`. Three renderers each running their own queries
would eventually disagree, and a disagreement between two formats of the
same report destroys confidence in both.

**Reports read a stored run, never recompute.** A report that re-evaluated
at generation time would disagree with the run it cites and would change if
the estate were fixed in between. `compliance_run_id` is pinned, not
"latest".

**Immutable, checksummed, refused when altered.** The row carries the file's
SHA-256. `GET /{id}/verify` re-hashes the stored file; `GET /{id}/download`
runs the same check first and returns **409 rather than serving** a document
the system already knows has changed. A file handed over as evidence must
not be one we know has been altered.

**Generation is a background task** that marks the row `failed` with the
exception on error. A report stuck on "generating" forever is
indistinguishable from one still running, and somebody waits for it.

**Admin and auditor only.** A report concentrates credential weaknesses,
account names, source addresses and the full device roster into one portable
file — a higher concentration than any single page in the UI.

**`file_path` is not in the API response.** A server filesystem path has no
business in a response body; the tests read the model for it.

### Independently protected anchors

The honest gap from Phase 1 was that anchors lived on the same host they
attest. Two independent mechanisms now, because they fail differently:

- **Signing.** `audit_verify.py --init-key` generates an Ed25519 key at mode
  0600. Anchors are signed before being written or shipped, so every copy
  carries the same signature over the same bytes, and `check_anchors()`
  reports a forged entry as a failure. Someone who can write the anchor file
  but cannot read the key can no longer insert a plausible entry. **If the
  key stays on this host, root here still defeats it** — move it to a token
  or an external path and point `AUDIT_ANCHOR_KEY` at it.
- **Shipping.** `AUDIT_ANCHOR_SINKS` takes `command:<argv>` (the anchor JSON
  arrives on stdin — rsync, `aws s3 cp`, ssh, anything) or an `https://`
  endpoint. Shipping happens *after* the local write, so a sink that is down
  cannot cost the local anchor; a failed sink is logged loudly and reported
  on the record, because a silent shipping failure masquerading as off-host
  protection is worse than no sink at all.

Neither is on by default. Both require a decision about where the trust
actually sits, and a default that looks like protection without providing
any is worse than none. The posture is stated in plain words everywhere it
matters — `audit_verify.py`, the `check_anchors()` note, and the report's
attestation page:

```
Anchors are signed and copied off this host. Altering the trail
undetectably would require both the signing key and access to the
external copy.
```

Verified end to end with a stand-in sink: the head was signed, written
locally, and the same `head_seq`/`head_hash` arrived in the external file.

### Two bugs found by the tests

**Excel rejects `:` in sheet names.** "Appendix: device roster" failed deep
inside openpyxl and took the whole report with it. I had guarded the 31-
character cap and not the punctuation.

**`ReportVerify` was missing `sha256`**, so a successful verification raised
an `AttributeError` on the field the caller actually wants.

### Phase 5 exit condition

| Condition | Status |
|---|---|
| An issued report can be retrieved later | listed and fetched by id after generation, in all three formats |
| Its integrity can be checked | re-hashed against the recorded checksum; an altered file is detected and the download refused with 409 |
| Its findings match the saved run | every open finding in the stored run appears in the exported file, and the run id and `checks_version` are carried in it |

---

## 19. Redirection — the Devices tab replaces Activity (2026-10-12)

The user corrected the brief. The original request was read as "audit =
activity trail", and what was wanted was the **device estate**: the thousand-
odd devices in the inventory, presented for review. In their words: *"Our
current audit section is showing the system logs, like who is logged in when
and other details. What exactly I want in the audit panel is this: we have
listed around 1,000-and-something devices in the inventory panel. I want to
show all those device details in our audit panel."*

Four questions were asked before any code was written, and the answers fix
this section's shape:

| Question | Answer |
|---|---|
| Fate of the three tabs | **Devices replaces Activity.** The trail keeps recording; it is no longer browsable as a tab. |
| Per-device data | Identity + reachability; monitoring + alert posture; software + topology. **Credentials and config backup were not selected.** |
| Primary layout | **Per-device dossier** — search a device, get one full page. |
| Blank hostname/vendor/model | **Show blank, do not judge.** No completeness score, no findings. |

The dossier preview shown alongside the layout question included Credentials
and Backups lines, but the data-scope question did not tick that group. The
explicit scope answer was honoured: neither appears. Flagged to the user as a
small addition if wanted.

### 19.1 What the estate actually holds

Measured before designing anything, because it determined what the panel
could honestly show:

| Field | Devices with a value (of 1017) |
|---|---|
| IP address | 1017 |
| `os_info` | 554 |
| hostname | 73 |
| location | 70 |
| vendor | 69 |
| device_type | 23 |
| model | **2** |

Attached data: software inventory on 8 devices, config backup on 1, SNMP
answering on 6, 106 alerts, 1060 topology links, 1018 credential assignments.

This is why the panel reports and does not grade. A completeness score over
this estate would be a single-digit percentage attached to no policy, and it
would be quoted. Judgements stay in the Compliance tab, where each one is
bound to a run id and a `checks_version` that can be cited afterwards.

### 19.2 Endpoints

`app/api/routes/device_audit.py`, prefix `/api/audit/devices`:

* `GET ""` — the roster. Offset paging (unlike the trail's keyset: the estate
  is bounded, arbitrary column sorts are wanted, and a total is shown).
  Filters `q`, `status`, `snmp_status`, `device_type`, `vendor`, `location`,
  `missing`, `with_alerts`; sort over 11 columns; returns `total` and
  `total_unfiltered` so the UI can say "72 of 1017" rather than leaving the
  reader unsure whether a filter is on.
* `GET "/facets"` — distinct values actually present, with counts, so the
  filter lists never offer a vendor the estate does not have.
* `GET "/{device_id}"` — the dossier: identity, monitoring, software,
  topology, history count.

Change history is **not** duplicated here: the dossier returns a count and
the UI opens the existing `/audit/objects/device/{id}/history`, which already
carries the trail's permission matrix. The count is filtered by the same rule
(imported from `audit.py`, not restated — a permission rule copied into a
second file is one that will diverge), so an operator cannot learn how much
someone else did to a device by reading a number.

### 19.3 Four decisions that cost measurement

**Blanks are blank.** `None`, never `""`, never `"unknown"`. A placeholder
reads as a recorded value once the table is exported, which is exactly the
confusion the user's answer was guarding against.

**Both spellings of absent are one thing.** Found on live data: 944 devices
have a `NULL` hostname and **one has `''`**. Without `NULLIF`, the empty one
sorted ahead of every real hostname and appeared in the vendor filter as an
option with a blank label. Now normalised on output, in the sort key, in the
facet grouping, and in the `untagged` filter predicate — so a facet count and
the result of selecting that facet always agree. Four regression tests.

**A multi-series metric has no single latest value.** `if_in_bytes` on this
estate carries 41 series, one per interface. Reporting any one of them as the
metric's value attributes a number to the device that belongs to one port.
`last_value` is populated only when `series == 1`; otherwise the series count
is shown and the value is withheld with a tooltip saying why.

**"Polled" means inside the window, not ever.** 24 hours, matching the
compliance engine. A device polled once six months ago reports
`polled: false` with its last datapoint still shown — "has been polled" and
"is being polled" are different answers and the panel gives both.

### 19.4 Query cost

Measured on the live 19.4M-row `metrics` table:

| Call | Time |
|---|---|
| roster, 50 rows | 20–29 ms |
| roster, 200 rows | 29–59 ms |
| dossier, typical device | 27–43 ms |
| dossier, most instrumented device | 575 ms |

The roster takes five queries per page regardless of page size, never N+1.
Last-polled uses a correlated `max(timestamp)` per device — an index-only
backward scan on `ix_metrics_device_time`, about 0.5 ms for fifty devices,
where a `GROUP BY` over the same predicate would aggregate tens of thousands
of rows per device.

The dossier's floor is one unavoidable aggregate over that device's window —
191k rows on the worst device. Two earlier shapes were measured and dropped:
a query per metric name (15 round trips) and a `DISTINCT ON` over the window
(a second full scan, ~900 ms). Fetching the latest values by the exact
timestamps the aggregate already found reads about fifteen rows instead.

### 19.5 Frontend

* `components/audit/DevicesTab.jsx` — roster, filter card, sortable columns
  with blanks last in **both** directions (a sort by a mostly-empty column
  otherwise opens with a page of empty cells), row click opens the dossier.
* `components/audit/DeviceDossier.jsx` — four sections in a fixed order, all
  four rendered even when empty. A section that vanishes when it has nothing
  in it leaves the reader unable to tell "nothing is installed" from "we
  never looked", and on this estate the software inventory covers 8 of 1017
  devices, so an absent Software section would be the normal case and would
  say nothing.
* `components/audit/deviceMeta.js` — the blank renderer and label maps.
* `ActivityTab.jsx` **deleted**. `ChainStatus` moved to the Reports tab
  rather than deleted with it: every report records the chain head it was
  drawn against, and the chain status is what says whether that chain still
  verifies. Losing it would have removed the tamper-evidence display from the
  UI entirely.

`ObjectHistory`, `EventDetail` and `eventMeta` stay — they are still reached
from a device's own record, from the Credentials page, and now from the
dossier, which is where "what happened to this box" is actually asked.

### 19.6 Tests

`tests/test_device_audit.py`, 27 tests against real PostgreSQL. Beyond the
query behaviour, three encode the decisions rather than the code:

* `test_unrecorded_fields_are_none_not_placeholders`
* `test_roster_carries_no_score_or_verdict` — asserts no `score`, `grade`,
  `verdict`, `compliant`, `completeness`, `health`, `risk` or `rating` field
  exists on the payload, so a future addition has to argue with a test.
* `test_history_count_follows_the_trail_permission_matrix`

`metrics` was added to the `clean` fixture's truncate list; it had never been
needed before because nothing in the suite inserted metrics.

### 19.7 Still true after this change

The activity trail records exactly as before: same hash chain, same
immutability triggers, same anchors, same per-device history. Only the
browsing surface was removed, at the user's instruction. Compliance and
Reports are untouched and still read from it.

---

## 20. Device exports, and three UI defects (2026-10-12)

Two requests: export the device views as documents, and fix the Devices tab
UI, which the user reported as "a bit broken".

### 20.1 What was broken

Reproduced in headless Chromium driven over CDP, not inferred from reading
the code. All three are fixed and re-measured.

**The table could not be scrolled, and 37 of 50 rows plus the pagination
controls were unreachable.** The page itself does not scroll — the layout is
`flex` with `min-h-0` — so the card has to consume the remaining space and
scroll internally. `TableContainer` does that with `fill`, which was
missing, so the card grew to its content height and ran off the bottom of
the viewport. The footer was also passed as a child rather than as the
`footer` prop, which puts it *inside* the scrolling region.

| | before | after |
|---|---|---|
| scroll region scrolls | no | yes |
| scroll region height | 2238px | 420px |
| footer position | y=2596 | y=785 (viewport 857) |
| footer reachable | **no** | yes |

`Inventory.jsx` carries a comment explaining exactly this, written when the
same mistake was made there. Worth reading the comments in a component
before using it.

**One Escape closed two stacked dialogs.** Opening a device's change history
from its dossier and pressing Escape once dismissed both: 2 overlays → 0.
Each open `Modal` registers its key handler on `document` in the capture
phase, and `stopPropagation` does not separate two listeners on the *same*
node — only `stopImmediatePropagation` would, and that depends on
registration order rather than on which dialog is on top. Fixed with a
module-level stack in `Modal.jsx`; each handler returns early unless it is
topmost, and the same gate gates Tab trapping, so the dialog underneath can
no longer drag focus out of the one above it. Now 2 → 1 → 0, one keypress
each. Scroll lock is released only by the last dialog out.

**The filter row was 20px out of line.** `items-end` aligns the bottom of
each field *including* its help text, so the two fields that had help sat
above the five that did not — measured at 269 against 289. Help removed
from the row; the placeholder already said what the search matched.

Also: the dossier header read "10.200.10.1 / 10.200.10.1 · 3 of 8 fields",
because with no hostname the title *is* the IP. That is the common case
here, not an edge case. And Hostname was the only unconstrained column, so
it absorbed all the slack and opened a dead gap next to Vendor.

### 20.2 Exports

Asked which of PDF/XML/Excel was meant, what should be exportable, and
whether exports should be immediate downloads or go through the reports
pipeline. Answers: **all three formats**, **both the roster and a single
device**, and **through the pipeline**.

Through the pipeline means an export is stored, given a reference, hashed,
pinned to the audit chain head it was drawn against, listed in the Reports
tab, and verifiable and re-downloadable later. The cost is that it is not
instant, and the dialog says so rather than leaving it to be discovered.

Two new report kinds, `estate` and `device`, and a new format, `xml`:

* `reports.params` (new column) records **what the report was a report
  of** — the roster filters, or the device id. A filtered document that
  states "72 devices" without stating the filter cannot be read correctly a
  year later and cannot be reproduced. The filters are printed in the
  document, not only stored.
* Section vocabularies are per kind. Offering "Findings by check" on a
  device export would put an empty heading in an issued document, and an
  empty heading reads as "nothing found" rather than "not part of this
  report". Rejected with a 400 both ways.
* `build_roster()` and `build_dossier()` were extracted from the route
  handlers so the report and the screen run the *same* query. A report with
  its own copy of those queries would drift from the table it claims to
  reproduce, and the drift would be found by whoever is comparing them.
* `build_dossier()` takes `all_history: bool` rather than a `User`, so the
  generator — which runs detached from any request — does not have to
  invent a user to satisfy a signature. The permission decision stays in
  the route.

### 20.3 "Not recorded" in three formats

This is the distinction the whole section exists to preserve, and each
format has to carry it differently:

| Format | How absence is written | Why |
|---|---|---|
| XML | empty element with `recorded="false"` | an empty element alone is ambiguous — it could be a recorded empty string |
| XLSX / CSV | a genuinely empty cell | spreadsheets are sorted and filtered, and an em-dash sorts like any other character |
| PDF | an em-dash | nobody filters a PDF, and an empty cell there reads as a layout fault |

The first version flattened `None` to `""` inside the shared `_sheets()`
helper. That was right for the spreadsheets and silently cost the XML the
one distinction the report is about — caught by inspecting the generated
XML rather than by a test, which is why there are now four tests on it.
`None` now survives to each renderer, which decides for itself.

The multi-series rule travels too: `if_in_bytes` with 41 series exports as
`recorded="false"` with a note, in every format, for the same reason it is
blank on screen.

### 20.4 Caught by the database

`INSERT` was rejected by `ck_reports_kind`, a CHECK constraint restricting
`kind` to the original three values. The constraint did its job: the
alternative was a row no renderer could handle, discovered later and
further away. Widened by migration, along with `ck_reports_fmt` for `xml`.
The downgrade deletes rows using the new values first, because there is no
reading of them the old schema supports.

### 20.5 Verified

Six documents issued through the live API against the real estate — two
kinds × three formats — all `ready`, all verifying byte-for-byte, each
pinned to a chain head:

```
REF        KIND     FMT   STATUS      BYTES  CHAIN VERIFY
R000004    estate   pdf   ready      74,494    138 ok     {'status': 'up', 'vendor': 'untagged'}
R000005    estate   xml   ready     303,028    140 ok
R000006    estate   xlsx  ready      34,348    141 ok
R000007    device   pdf   ready      65,400    142 ok     {'device_id': 954}
R000008    device   xml   ready     115,115    142 ok
R000009    device   xlsx  ready      25,818    142 ok
```

Plus one issued from the browser with a live filter applied: the dialog
reported "1 of 1,017 devices match the current filters", and R000010
appeared in the Reports tab at chain seq 145.

The estate PDF is 27 pages, the device PDF 21. The cover text is kind-aware:
the compliance wording promises findings read from a pinned run, and an
estate report has no run behind it, so claiming one would describe a
property the document does not have.
