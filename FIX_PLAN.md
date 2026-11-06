# NMS V1 — Fix Plan

Tracks remediation of the [full audit](../instruction.txt) findings. Check items off as you fix them (`- [x]`). Ordered so earlier phases unblock or de-risk later ones — don't skip ahead on Phase 0/1, several later fixes assume they're done.

Progress: **13 / 58** items complete. Phase 0 + Phase 1 done and verified live (2026-07-09). See notes at the bottom of each item for what was actually done.

---

## Phase 0 — Safety net (do this first, before touching anything else)

- [x] Add a `.gitignore` at repo root: `backend/.env`, `backend/storage/`, `backend/venv/`, `frontend/node_modules/`, `frontend/dist/`, `__pycache__/`, `*.pyc`
- [x] Confirm `backend/storage/poller.log` and `backend/storage/configs/*` are actually removed from git tracking (`git rm --cached`), not just gitignored going forward — also untracked `backend/venv` (4900+ files) which turned out to be tracked too
- [x] Take a DB backup (`pg_dump nms_db`) before making schema/data changes below — saved to `backend/storage/backups/` (gitignored, stays local)
- [x] Kill all running poller processes and confirm exactly one is running before starting Phase 1 (`ps aux | grep poller_worker`) — had to stop via `/api/poller/start`'s watchdog, not just `pkill`, or it respawned

---

## Phase 1 — Critical (fix before anything else; treat current deploy as compromised until done)

- [x] **Rotate FERNET_KEY.** Generate a new key, re-encrypt all `credentials.password`/community strings under it, purge the old key from git history (`git filter-repo` or BFG — not just a new commit), store the new key outside the repo (env var injected at deploy, not `.env` committed)
  `backend/.env`, `backend/app/core/config.py` — rotated via `backend/scripts/rotate_fernet_key.py`, verified the poller re-decrypts and polls successfully with the new key. **Not done:** purging the old key from git history — needs `git filter-repo`, which rewrites shared history, so it's left as a manual step for you to run when ready (flagged in the plan as needing explicit confirmation).
- [x] **Rotate JWT SECRET_KEY.** Replace the hardcoded default with a real random secret loaded from environment only, no fallback string in code
  `backend/app/core/config.py:7` — field is now required (no default), startup fails fast if unset. Verified old tokens signed with the hardcoded secret are rejected (401) and new logins work.
- [x] **Add a PID-lock/singleton guard to poller_worker.py.** Write a PID file on start, check-and-exit if a live process already holds it (flock is more robust than a bare PID file check)
  `backend/poller_worker.py` — used `fcntl.flock` (non-blocking, auto-releases on crash) on `backend/storage/poller.lock`. Verified live: starting a second instance while one is running exits immediately with a clear log line.
- [x] **Fix `_poller_process` losing track across `uvicorn --reload`.** Either persist the subprocess PID to disk so the API route can reconcile after a reload, or stop using `--reload` in any environment where the poller is spawned via the API
  `backend/app/api/routes/poller.py:16-31` — `poller_start` now checks the spawned subprocess's returncode ~1.5s after spawn and reports `running: false` if the lock rejected it, instead of falsely claiming success. Verified live against the exact repro (CLI-started poller + API losing track after a restart).
- [x] **Add a partial unique index on active_alert** — `(device_id, alert_rule_id) WHERE resolved_at IS NULL` — via an Alembic migration, so the DB itself prevents the duplicate-alert state that crashes evaluation
  `backend/app/models/active_alert.py` — migration `34e0d093f2a5`. Found and resolved 2 pre-existing duplicate pairs before applying (expected, given the poller bug history). Verified the constraint rejects a duplicate insert.
- [x] **Change `scalar_one_or_none()` to tolerate/self-heal duplicates** even after the constraint is in place — e.g. `scalars().first()` with a cleanup pass that resolves extras — as defense in depth, not just reliance on the new constraint
  `backend/poller_worker.py:271-278` — now uses `scalars().all()` + picks the most recent, with a warning log if duplicates are ever seen again. Verified with a live full poll cycle — no crash, alert resolved correctly.
- [x] **Fix CORS config** — drop `allow_origins=["*"]` combined with `allow_credentials=True`; use an explicit origin allowlist from config
  `backend/app/main.py:58-64` — added `ALLOWED_ORIGINS` setting (default `http://localhost:3000`). Verified: requests from an arbitrary origin get no `Access-Control-Allow-Origin` header; the real frontend origin does.
- [x] **Stop sending SSH credentials and JWT as WebSocket query params.** Move `token`, `ssh_user`, `ssh_pass` into the first WS message payload instead of the URL
  `frontend/src/components/SshTerminal.jsx:63-69`, `backend/app/api/routes/ws_ssh.py:42-97` — auth now goes as the first JSON message over the socket. Verified live through the browser: backend log shows the WS path with no query string, full connect flow works end to end.
- [x] **Harden `/api/ws/ssh` authorization**: re-query the user on connect (reject disabled/deleted users, not just valid-signature tokens), add a `require_role` check, replace `AutoAddPolicy()` with real host-key verification/pinning, restrict or audit-log the inline `ssh_user`/`ssh_pass` override path
  `backend/app/api/routes/ws_ssh.py` — re-queries `is_active` on every connect (verified: deactivating a user mid-session-token-lifetime now gets rejected), added an admin/operator-only role check (verified: `read-only` role rejected with code 4003, `operator` passes), and replaced `AutoAddPolicy` with a trust-on-first-use policy that persists to `backend/storage/ssh_known_hosts` and rejects on a later key mismatch (chose TOFU over strict `RejectPolicy` so the terminal doesn't become unusable without a separate "trust host" UI — flagged in the plan as a judgment call, this is the resolution).

---

## Phase 2 — High

- [ ] Force a password change on first admin login instead of leaving the seeded `admin/admin123` live indefinitely
  `backend/app/main.py:33`
- [ ] Add rate limiting / lockout to `/api/auth/login` (e.g. `slowapi`, or a simple failed-attempt counter + lockout on the `User` model)
  `backend/app/api/routes/auth.py:15-34`
- [ ] Add authentication to `/api/ws/events` (same token check pattern as `ws_ssh.py`, at minimum)
  `backend/app/api/routes/ws.py:12-37`
- [ ] Add a concurrency cap (semaphore) to the poller's device fan-out, matching the pattern already used in rescan (20) and discovery (50)
  `backend/poller_worker.py:339-344`
- [ ] Add a circuit breaker / reduced-frequency path for devices down N consecutive cycles — skip the full metric walk, keep a lightweight ping-only check
  `backend/poller_worker.py:107-229`
- [ ] Re-verify cycle time returns to ~30s once the semaphore + circuit breaker above land (this was a direct symptom of both issues)
  `backend/poller_worker.py`
- [ ] Fix the shadowed `ping_host` — rename the local bool-returning version so it stops colliding with the imported tuple-returning one, then fix the TTL-fallback call site to match whichever contract is actually intended
  `backend/poller_worker.py:21, 48-57, 438`
- [ ] Fix `npm run lint` to actually pass — work through the 23 errors, paying particular attention to the `set-state-in-effect` flags (real cascading-render risk, not style nitpicks)
  `frontend/` (run `npx eslint .` to get the current list)
- [ ] Replace empty `.catch(() => {})` blocks with real error state + user-visible feedback (toast/banner), at least on the pages users actively rely on: Inventory, DeviceDetail, Alerts, Discovery
  `Inventory.jsx`, `Discovery.jsx`, `DeviceDetail.jsx`, `Alerts.jsx`, `Logs.jsx`, `Topology.jsx`
- [ ] Add confirmation dialogs before delete actions (device, credential, alert rule, topology link)
  `Inventory.jsx`, `Credentials.jsx`, `Alerts.jsx`, `Topology.jsx`
- [ ] Add `AbortController` cancellation to DeviceDetail's per-tab fetches so stale responses can't overwrite the current tab/device
  `frontend/src/pages/DeviceDetail.jsx:67-92`
- [ ] Review xterm hardening options for the SSH terminal (disable dangerous OSC handlers like clipboard-write) since device output here is less trusted than a local shell
  `frontend/src/components/SshTerminal.jsx:78`
- [ ] Move the JWT out of `localStorage` into an httpOnly cookie (requires a matching backend change to set/read the cookie instead of expecting a bearer header from JS)
  `frontend/src/api.js:8`, `frontend/src/context/AuthContext.jsx`, `backend/app/api/deps.py`

---

## Phase 3 — Medium

- [ ] Make `trigger_backup` actually asynchronous — use the `BackgroundTasks` scaffold that's already there instead of blocking the request for ~90s
  `backend/app/api/routes/config.py:24-38`
- [ ] Remove or explicitly gate the hardcoded `"public"` SNMP fallback community — fail loudly (or require explicit opt-in) instead of silently scanning every device unauthenticated
  `backend/poller_worker.py:327-331`
- [ ] Batch the alert-evaluation existence checks instead of one SELECT per (rule × device) pair, and give each device its own session like metric storage already does
  `backend/poller_worker.py:262-301`
- [ ] Log and surface per-device failures from rescan instead of silently dropping them from the response
  `backend/app/api/routes/devices.py:82-130`
- [ ] Add missing indexes: `active_alert.device_id`/`alert_rule_id`, `config_metadata.device_id`, `topology_link.source_device_id`/`target_device_id`, reorder `syslog` PK to `(device_id, timestamp)`, `credential.type`
  new Alembic migration
- [ ] Standardize REST response shapes: correct status codes (202 for async-kicked-off jobs), `response_model` on all list endpoints, real pagination (offset/cursor) instead of hardcoded caps — start with `list_devices`, which currently has no limit at all
  `devices.py`, `discovery.py`, `metrics.py`, `syslogs.py`, `alerts.py`
- [ ] Add a `SIGTERM` handler to the poller for clean shutdown (finish in-flight transaction, close Redis) — pairs with the Phase 1 PID-lock work
  `backend/poller_worker.py:500-531`
- [ ] Fix `snmp_status` to render as a real 3-state (on / off / unknown) everywhere it's used, not collapsed to on/off
  `Inventory.jsx:279`, `Topology.jsx:74,128`
- [ ] Delete `Header.jsx` (dead code) or actually wire it in if the search/notification functionality is wanted — don't leave both Header and Sidebar half-implementing the same thing
  `frontend/src/components/Layout/Header.jsx`
- [ ] Add pagination (server-side) or virtualization to the Inventory table; add "load more"/pagination to Logs instead of the hard 500-row cap
  `Inventory.jsx`, `Logs.jsx`
- [ ] Fix the Credentials "reveal" toggle — either remove it or replace with a static "Encrypted" label, since it currently implies an action that does nothing
  `Credentials.jsx:82-91`
- [ ] Extract a shared `useApi`/`useFetch` hook and migrate the 6+ pages that hand-roll the same loading/error boilerplate onto it
  `frontend/src/hooks/`
- [ ] Add exponential backoff (capped) to the WebSocket reconnect loop, and surface connection state in the UI (a small "reconnecting…" indicator) instead of silently retrying forever
  `frontend/src/hooks/useWebSocket.js:23-25`
- [x] ~~Make the config-backup fallback username fail loudly instead of silently trying `"admin"`~~ — obsolete: the configuration backup feature was removed entirely (2026-10-24)
- [ ] Commit `PageLoader.jsx` (currently untracked — invisible to anyone else who clones the repo)
  `frontend/src/components/PageLoader.jsx`

---

## Phase 4 — Low (cleanup, no urgency)

- [ ] Add DB-level `CHECK` constraints or enums for `credential.type`, `device.status`, `alert_rule.operator`/`severity`
- [ ] Return 404 from `get_device_software` for a nonexistent device instead of `200 []`
- [ ] Stop swallowing the real DB exception in `/api/health` — return the actual failure reason
- [ ] Either write a real test suite (start with alert evaluation — the piece that broke longest) or drop the unused `pytest`/`pytest-cov`/`coverage` pins
- [ ] Add `alembic upgrade head` to the documented startup procedure so schema drift can't silently happen
- [ ] Add `aria-label`s to icon-only buttons (delete/scan/logout/theme-toggle) across the app
- [ ] Remove leftover debug `console.error` calls
  `Inventory.jsx`, `Topology.jsx`
- [ ] Add `autoComplete="off"` to the SSH credential form fields
  `SshTerminal.jsx`
- [ ] Set up a frontend test runner (vitest + React Testing Library is the natural fit given Vite) and write at least smoke tests for Inventory/DeviceDetail/Login

---

## Phase 5 — SNMP coverage (4 → 1015 devices)

Do this after Phase 1-2 land — no point scaling monitoring on top of a poller that's still duplicating itself.

- [ ] Build bulk credential-assignment UI (assign one SNMP community to a subnet/vendor group instead of one-by-one)
- [ ] Add SNMPv3 (auth/priv) support alongside the existing v2c community-string flow
- [ ] Build a coverage-diagnosis view: no credential vs. wrong community vs. SNMP disabled vs. unreachable, instead of one collapsed OFF badge
- [ ] Add CSV/CIDR bulk device import with credential + polling-template assignment

---

## Phase 6 — Feature roadmap (industry-grade NMS)

Longer-term, roughly in the order they'd matter to an actual NOC:

- [ ] Enforce RBAC consistently everywhere (roles already exist in the `users` table — the SSH terminal is the current worst gap)
- [ ] Notification channels: email/Slack/PagerDuty/webhook on alert fire
- [ ] Alert ack/snooze, escalation policies, maintenance windows
- [ ] Metric retention/rollup jobs (1m → 5m → 1h → 1d) — raw metrics table will grow unbounded otherwise
- [ ] Config compliance: scheduled diff against a golden config, alert on unauthorized change
- [ ] Audit log (who deleted a device, changed a credential, opened an SSH session)
- [ ] Scheduled reports (uptime SLA, alert summary) via PDF/email
- [ ] Device groups/tags/site hierarchy for organizing the inventory beyond a flat table
- [ ] Service-to-service API keys, separate from user JWTs
- [ ] Documented DB backup/restore strategy
- [ ] Containerized deploy (Docker Compose: backend/frontend/poller/discovery/postgres/redis) — the "run 3 things in separate terminals" model is how the duplicate-poller bug happened in the first place
- [ ] Structured JSON logging with per-cycle/request IDs — plain-text logs are why the duplicate-poller bug took weeks to notice

---

## Notes

- Update the progress counter at the top as you go: `X / 58`.
- If a fix reveals a new issue not on this list, add it under the relevant phase rather than a new file — keep this as the single source of truth.
