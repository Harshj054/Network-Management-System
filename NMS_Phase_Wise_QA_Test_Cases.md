# NMS Phase-Wise QA Test Cases — NetOrbit NMS (V3)

## 1. Document purpose

This document is the manual test procedure for the RFP gap development
phases 1–10 (23 tasks) of the NetOrbit NMS V3 instance. Each test case
says where to go, what to click, what to enter and what result to
expect. It is a procedure, not an execution report: no case is marked
as passed here. Record results in section 8.

Sources used: the phase plan `docs/rfp-development-phase-plan.md`
(requirement numbers "#N" refer to the RFP items listed there) and the
current frontend/backend code. Labels in **bold** are the exact text
shown in the application.

## 2. Application and test environment prerequisites

| Item | Value / how to check |
|---|---|
| Web UI | `http://192.168.2.190:5000` (Chrome or Firefox, latest) |
| API (for API tests) | `http://192.168.2.190:5010/api` — send `Authorization: Bearer <token>`; get a token with `curl -s -X POST http://192.168.2.190:5010/api/auth/login/json -H 'Content-Type: application/json' -d '{"username":"qa-admin","password":"<password>"}'` and copy `access_token` (never paste tokens into tickets) |
| Containers running | On the NMS host: `docker ps --filter name=nms_v3_ --format '{{.Names}} {{.Status}}'` must list `nms_v3_db`, `nms_v3_redis`, `nms_v3_backend`, `nms_v3_poller`, `nms_v3_rollup`, `nms_v3_compliance`, `nms_v3_event_poller`, `nms_v3_notifier`, `nms_v3_topology`, `nms_v3_syslog`, `nms_v3_webproxy`, `nms_v3_frontend` as **Up** (backend **healthy**). `nms_v3_ot_receiver` is only needed for Phase 10.2. |
| PostgreSQL | `docker exec -it nms_v3_db psql -U <db_user> -d nms_db_v3 -c 'select 1;'` returns `1`. Use only `SELECT` queries in this document. |
| Poller is running | `docker logs --since 5m nms_v3_poller` shows recent poll activity and no repeating tracebacks. |
| SNMP reachability | From the NMS host: `snmpget -v2c -c qa-public <LAB_LINUX_IP> 1.3.6.1.2.1.1.5.0` returns the lab device's `sysName`. UDP 161 must be open from the NMS host to the lab targets. |
| Syslog | Lab targets can send UDP 514 to the NMS host (container `nms_v3_syslog`). |
| Time zone | Schedules (polling windows, maintenance, reports) use **IST (Asia/Kolkata)**. |
| Email / SMS | Not implemented anywhere by design — see section 7. |

**Lab targets (placeholders — replace with your lab values, never production devices):**

| Name | Type | Address | SNMP |
|---|---|---|---|
| QA-LNX-01 | Ubuntu with `snmpd` | `<LAB_LINUX_IP>` | v2c community `qa-public` (read-only) |
| QA-WIN-01 | Windows Server with SNMP service, WinRM 5985 enabled | `<LAB_WIN_IP>` | v2c community `qa-public` |
| QA-RTR-01 | Lab Cisco / Juniper / Huawei router (Phase 8 only) | `<LAB_CISCO_IP>` | v2c `qa-public` |
| QA-DEAD-01 | Unreachable address | `192.0.2.10` (TEST-NET, never answers) | — |

Linux `snmpd` minimum config for QA-LNX-01 (`/etc/snmp/snmpd.conf`):
`agentAddress udp:161` and `rocommunity qa-public <NMS_HOST_IP>/32`, then `sudo systemctl restart snmpd`.

## 3. Test accounts and roles

The application has three roles. Accounts can also be limited to groups.

| Test account | Role | Can see | Purpose |
|---|---|---|---|
| `qa-admin` | **admin** | All devices | Full access; all create/edit/delete tests |
| `qa-operator` | **operator** | All devices | Day-to-day operations; no admin-only pages (**Groups**, **Accounts**, **Polling**, **Thresholds**, **Event sources**, **Alarm workflow**) |
| `qa-auditor` | **auditor** | All devices | Read-only checks; must be refused on every change |
| `qa-limited` | **operator** | **Only the groups it is added to** (group `QA-GROUP`) | Device-scope checks; estate-wide pages are hidden |

How to create them (once, as an existing admin):
1. Open **Organisation → Accounts**.
2. Click **New account**.
3. Enter **Username** (e.g. `qa-operator`), choose **Role**, choose **Can see** (**All devices** or **Only the groups it is added to**), enter a **Temporary password**.
4. Click **Create account**. The account must change the password at first login.

## 4. Test data setup and cleanup

**Setup (once):**
1. Log in as `qa-admin`.
2. Open **Access → Credentials**, click **Add credential**. Enter **Profile name** `QA-SNMP-v2c`, **Credential type** SNMP v2c, **Community string** `qa-public`. Click **Create profile**.
3. Open **Network → Inventory**, click **Add device**. Enter **IP address** `<LAB_LINUX_IP>`, **Hostname** `QA-LNX-01`, select credential `QA-SNMP-v2c`, click **Add device**. Repeat for `QA-WIN-01` and (Phase 8) `QA-RTR-01`.
4. Add `QA-DEAD-01` (`192.0.2.10`) the same way — it is used for unreachable/timeout tests.
5. Open **Organisation → Groups** and create group `QA-GROUP` containing `QA-LNX-01` only (used for the `qa-limited` account).
6. Wait one polling cycle (default 5 minutes; see the device's **Polling** tab for the actual interval) and confirm QA-LNX-01 shows **Online** in Inventory.

**Naming rule:** every object created during testing starts with `QA-` or `qa-` so it can be found and removed.

**Cleanup (after the test run):**
- Delete `QA-*` devices from **Inventory** (select → delete), `QA-*` rules, maintenance windows, SLA targets, thresholds, dashboards, report schedules, poller nodes and credential profiles from their pages.
- Disable test accounts in **Accounts** (select → **Disable**).
- Audit events are immutable by design and are not cleaned up.
- Stop any lab-side senders (syslog loops, remote poller containers) you started.

## 5. Phase-wise test cases

## 5.1 Phase 1: Data collection foundation

Conventions for this section: `<LAB_LINUX_IP>` = placeholder for the lab Linux snmpd target (device "QA-LNX-01", community "qa-public"). `192.0.2.10` never answers. `$TOKEN` = Bearer token from `POST http://192.168.2.190:5010/api/auth/login`. API base `http://192.168.2.190:5010/api`. All times shown in the UI are IST (Asia/Kolkata).

### Task 1.1: Per-object polling scheduler with time windows (RFP #18, #19)

#### TC-P1.1-01: Global polling interval is applied and inherited by a device
- **Related phase/task (Req #):** Phase 1 / Task 1.1 (#18)
- **Priority:** High
- **Preconditions:** QA-LNX-01 added in Inventory and polled successfully at least once. Poller container `nms_v3_poller` running. No device/group-level polling override exists for QA-LNX-01.
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Organisation → Polling**, tab **Global defaults**.
  3. In the **Collection schedule** card, click the pencil for "Interfaces" (label `Edit Interfaces`).
  4. In the dialog set **Every** = `1 min` and click **Save**.
  5. Open **Network → Inventory**, click the IP of QA-LNX-01, open tab **Polling**.
  6. Note the row "Interfaces": **Polls every** and the badge in the **From** column.
  7. Wait 3 minutes. On the **Performance** tab check that new samples for the device are arriving about once per minute.
- **Expected result:** Toast "Polling updated." appears after step 4. The device Polling tab shows Interfaces polls every `1 min` with **From** badge showing the inherited level (not "Set here"). The **Poller jobs** card shows the Interfaces job with Every = `1 min` and a recent **Last run**.
- **Pass criteria:** Interval shown matches 1 min, is marked as inherited, and fresh samples appear at roughly 1-minute spacing (allow one cycle of jitter).
- **Fail if:** Device tab shows a different interval, shows "Set here" without an override, or samples keep arriving at the old interval after 3 minutes.

#### TC-P1.1-02: Most specific level wins (global < group < device < interface)
- **Related phase/task (Req #):** Phase 1 / Task 1.1 (#18)
- **Priority:** High
- **Preconditions:** TC-P1.1-01 done (global Interfaces = 1 min). QA-LNX-01 belongs to a group (e.g. "QA-LAB") visible under Organisation → Groups; the device has at least one interface row reported.
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Organisation → Groups**, select group "QA-LAB", open its **Polling** tab (Navigation not verified for the exact group-page click path; component is `GroupPollingTab`).
  3. Edit the "Interfaces" row, set **Every** = `5 min`, **Save**.
  4. Open **Network → Inventory** → QA-LNX-01 → tab **Polling**. Check "Interfaces" row.
  5. Click the pencil `Edit All components`, set **Every** = `2 min`, **Save**. Re-check "Interfaces" row.
  6. In the **Interfaces (N)** card pick one interface (e.g. eth0), click its pencil (`Edit eth0`), set **Every** = `30 s`, **Save**.
  7. Check the eth0 row and the row of another interface.
  8. Click the pencil on eth0 again and use the reset/inherit option (the dialog toast on reset is "Back to the inherited setting.").
- **Expected result:** After step 3 the device shows 5 min with From = group. After step 5 the device row shows 2 min, From = "Set here" for the device (device beats group). After step 6 only eth0 shows 30 s; other interfaces keep 2 min. After step 8 eth0 returns to the inherited value.
- **Pass criteria:** Each step shows the most specific level winning, and the badge names the correct source.
- **Fail if:** A broader level overrides a narrower one, other interfaces change when only eth0 was edited, or reset does not revert.

#### TC-P1.1-03: Interval bounds validation (UI and API)
- **Related phase/task (Req #):** Phase 1 / Task 1.1 (#18)
- **Priority:** Medium
- **Preconditions:** Admin token. Limits per component: availability 10-300 s, system/interfaces/vendor 30-3600 s, storage 60-3600 s, processes 300-3600 s.
- **Test steps:**
  1. Log in as **admin**, open **Organisation → Polling → Global defaults**.
  2. Click the pencil for "Interfaces", choose **Every** = `Custom…`, enter **Seconds** = `5`, click **Save**.
  3. Enter **Seconds** = `99999`, click **Save**.
  4. API test: `curl -s -X POST http://192.168.2.190:5010/api/polling/policies -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"scope_type":"global","component":"interfaces","interval_seconds":5}'`
  5. API test: `curl -s http://192.168.2.190:5010/api/polling/limits -H "Authorization: Bearer $TOKEN"`
- **Expected result:** Steps 2-3: the dialog shows an inline error "Choose between 30 s and 1 h." and nothing is saved. Step 4: HTTP 422. Step 5: JSON list with minimum/maximum per component matching the numbers above.
- **Pass criteria:** Out-of-range values are rejected at both UI and API; no policy row is created.
- **Fail if:** A value below minimum or above maximum is saved, or the API returns 200/201.

#### TC-P1.1-04: Schedule profile with business hours (IST) changes the effective interval
- **Related phase/task (Req #):** Phase 1 / Task 1.1 (#19)
- **Priority:** High
- **Preconditions:** Admin login. Current IST time known. QA-LNX-01 polling normally.
- **Test steps:**
  1. Log in as **admin**, open **Organisation → Polling**, tab **Schedule profiles**.
  2. Click **New profile**.
  3. Set **Name** = `QA Business`, **Timezone** = `Asia/Kolkata (IST)`, **Outside every window** = `15 min`.
  4. In the first window set Name `Business hours`, **From** = a time 2 minutes before now (IST), **To** = a time 30 minutes after now, **Every** = `1 min`, days: click all seven day buttons (Mon..Sun highlighted).
  5. Click **Save**. Toast: "Profile created."
  6. In the table check column **Right now** for QA Business.
  7. Go to tab **Global defaults**, edit "All components", choose the profile **QA Business** (field **Profile**), **Save**.
  8. Wait 2 minutes. Open QA-LNX-01 → **Polling** tab and read the effective interval and the schedule text.
- **Expected result:** Row shows `Business hours: Every day HH:MM–HH:MM · 1 min`, **Otherwise** `15 min`, **Right now** `1 min (Business hours)` with "until <IST time>". After step 7 **Used by** is no longer "Unused". Device Polling tab shows the 1 min interval and a schedule label for the profile.
- **Pass criteria:** The effective interval is 1 min inside the window, and the "until" time equals the window end in IST.
- **Fail if:** The window is evaluated in a wrong timezone (offset of 5:30 h), the Right-now value is the default interval during the window, or Save fails.

#### TC-P1.1-05: Profile window crossing midnight and time window boundary
- **Related phase/task (Req #):** Phase 1 / Task 1.1 (#19)
- **Priority:** Medium
- **Preconditions:** Admin login.
- **Test steps:**
  1. Open **Organisation → Polling → Schedule profiles → New profile**.
  2. Name `QA Night`, window **From** = `22:00`, **To** = `06:00`, **Every** = `15 min`, keep days Mon-Fri.
  3. Observe the hint under the day buttons.
  4. Deselect all day buttons of the window and click **Save**.
  5. Re-select days, click **Add window** until 50 windows exist (optional boundary), then check the button.
  6. Save with **Name** empty.
- **Expected result:** Step 3 shows "Runs past midnight into the next day". Step 4 shows error "Every window needs at least one day." Step 5: **Add window** becomes disabled at 50 windows. Step 6 shows "Give the profile a name."
- **Pass criteria:** All three validation messages appear, nothing is saved on error.
- **Fail if:** An empty-day window or an unnamed profile is saved, or the midnight hint is missing.

#### TC-P1.1-06: Profile in use cannot be deleted
- **Related phase/task (Req #):** Phase 1 / Task 1.1 (#19)
- **Priority:** Medium
- **Preconditions:** TC-P1.1-04 done (QA Business attached to a policy).
- **Test steps:**
  1. Open **Organisation → Polling → Schedule profiles**.
  2. Click the trash icon `Delete QA Business`; in the dialog "Delete profile?" click **Delete**.
  3. Remove the policy that uses it (Global defaults → edit All components → inherit/reset), then repeat step 2.
- **Expected result:** Step 2: toast error with the server message and the list of users of the profile; the profile remains. Step 3: toast "Profile deleted." and the row disappears.
- **Pass criteria:** Deletion blocked while in use, allowed once unused (API returns 409 then 204).
- **Fail if:** A profile in use is deleted, or an unused one cannot be.

#### TC-P1.1-07: RBAC for polling settings
- **Related phase/task (Req #):** Phase 1 / Task 1.1
- **Priority:** High
- **Preconditions:** Accounts: one admin, one operator, one auditor, one group-restricted operator (device_scope=groups).
- **Test steps:**
  1. Log in as **operator**. Confirm the sidebar has no **Polling** entry; open QA-LNX-01 → tab **Polling**, edit "All components" and **Save**.
  2. As **operator**, API test: `curl -s -o /dev/null -w "%{http_code}" -X POST http://192.168.2.190:5010/api/polling/profiles -H "Authorization: Bearer $OPTOKEN" -H "Content-Type: application/json" -d '{"name":"x","timezone":"Asia/Kolkata","default_interval_seconds":900,"windows":[]}'`
  3. As **operator**, API test: POST `/api/polling/policies` with `{"scope_type":"global","component":"interfaces","interval_seconds":60}`.
  4. Log in as **auditor**; open QA-LNX-01 and check whether tab **Polling** is present; API test: GET `/api/polling/limits`.
  5. Log in as the **group-restricted** operator and try to open a device outside the groups, then API GET `/api/polling/policies?scope_type=device&scope_id=<ID_OUTSIDE>`.
- **Expected result:** Step 1: device-level change succeeds. Step 2: 403 (profiles are admin-only). Step 3: 403 "Only an administrator can change estate, group or branch polling". Step 4: no Polling tab for auditor; /polling/limits returns 403. Step 5: 403/404, no data.
- **Pass criteria:** Operators change only device-scope polling; auditors have no write path; restricted users cannot reach out-of-scope devices.
- **Fail if:** Any non-admin can create profiles or global/group policies, or an auditor sees an edit control.

#### TC-P1.1-08: Unreachable device keeps polling bounded (down-device circuit breaker) and does not block others
- **Related phase/task (Req #):** Phase 1 / Task 1.1
- **Priority:** Medium
- **Preconditions:** Add device "QA-DOWN-01" with IP `192.0.2.10`. Global Availability interval = 30 s. QA-LNX-01 polling at 1 min.
- **Test steps:**
  1. Open **Network → Inventory** and watch QA-DOWN-01 status.
  2. Wait 3 minutes (FAIL_THRESHOLD = 3 consecutive failed polls at 30 s plus margin).
  3. Open **Operations → Alerts**, tab **Active**.
  4. In parallel confirm QA-LNX-01 still gets new samples (Performance tab).
  5. Open **Organisation → Pollers** and check poller status.
- **Expected result:** QA-DOWN-01 turns Down after about 3 failed polls (not on the first failure); a device-down alarm appears for it. QA-LNX-01 samples keep arriving on schedule. Poller shows healthy.
- **Pass criteria:** Down state only after 3 consecutive failures; other devices unaffected.
- **Fail if:** The down device stalls the poller, QA-LNX-01 stops updating, or the device flips Down on the first missed poll.

#### TC-P1.1-09: Per-device "Poll now" and persistence across poller restart
- **Related phase/task (Req #):** Phase 1 / Task 1.1
- **Priority:** Medium
- **Preconditions:** Admin login; QA-LNX-01 with its own interface override from TC-P1.1-02 (eth0 = 30 s). Permission to restart the lab poller container is needed from the test lead; this is an operational step, not part of the app.
- **Test steps:**
  1. Open QA-LNX-01 → tab **Polling**, click **Poll now**.
  2. Observe toast "Polling now. Results arrive within a few seconds." and **Last run** time in **Poller jobs** after ~10 s.
  3. Ask the lab operator to restart `nms_v3_poller`; wait 2 minutes.
  4. Reload the Polling tab.
- **Expected result:** Step 2 last-run times update. After restart all overrides (device and eth0 intervals, profile) are still shown unchanged and polling resumes at those intervals.
- **Pass criteria:** Settings persist in the DB; jobs resume without manual action.
- **Fail if:** Overrides vanish, or no samples arrive after restart.

#### TC-P1.1-10: Audit trail of polling changes (integration)
- **Related phase/task (Req #):** Phase 1 / Task 1.1
- **Priority:** Low
- **Preconditions:** TC-P1.1-02 and -04 done.
- **Test steps:**
  1. Log in as **admin**, open **Governance → Audit**.
  2. Look for events about polling policy and polling profile changes by the admin in the last hour.
- **Expected result:** An audit event exists per create/update/delete of policy and profile, with actor and time.
- **Pass criteria:** Every mutation from the earlier cases is listed.
- **Fail if:** Any polling mutation is missing from Audit.

### Task 1.2: Metric rollups, retention tiers and aggregation API (RFP #23, #17)

#### TC-P1.2-01: Data retention panel shows the three summary tiers and a healthy summariser
- **Related phase/task (Req #):** Phase 1 / Task 1.2 (#23)
- **Priority:** High
- **Preconditions:** `rollup` worker container running for at least 1 hour with QA-LNX-01 polled.
- **Test steps:**
  1. Log in as **admin**, open **Organisation → Polling**, tab **Data retention**.
  2. Read the table columns **Detail level**, **Used for**, **Kept for**, **Oldest data**, **Summarised up to**, **Behind by**, **Disk**.
  3. Click the refresh icon.
- **Expected result:** Four rows: raw plus 5-minute, hourly and daily levels. **Kept for** per level; **Summarised up to** is within a few minutes of now for the 5-minute level; no "Last pass failed" tag and no warning callout "The summariser has not reported".
- **Pass criteria:** All tiers listed, summariser reporting, "Behind by" small.
- **Fail if:** A tier is missing, the callout about a missing summariser appears while the worker runs, or Behind by grows continuously.

#### TC-P1.2-02: Retention periods match the configured values
- **Related phase/task (Req #):** Phase 1 / Task 1.2 (#23)
- **Priority:** Medium
- **Preconditions:** Know the env values configured for the rollup worker.
- **Test steps:**
  1. Open **Polling → Data retention** and read **Kept for** per level.
  2. Compare with the env settings `METRICS_RETENTION_DAYS` (raw), `METRICS_RETENTION_5M_DAYS`, `METRICS_RETENTION_1H_DAYS`, `METRICS_RETENTION_1D_DAYS` (Backend test: read from `.env` / compose file).
  3. API test: `curl -s http://192.168.2.190:5010/api/metrics/rollup-status -H "Authorization: Bearer $TOKEN"`
- **Expected result:** UI and API show the same retention days as configured. Code defaults are raw 30, 5m 35, 1h 400, 1d 1825 days.
- **Pass criteria:** Displayed values equal configured values. See Open question 1 about the RFP's 90-day figure for the 5-minute tier.
- **Fail if:** UI differs from env, or a tier ignores its env override.

#### TC-P1.2-03: Series endpoint picks the tier from the requested span and every point has avg/min/max/last
- **Related phase/task (Req #):** Phase 1 / Task 1.2 (#23)
- **Priority:** High
- **Preconditions:** QA-LNX-01 id known (`<DEV_ID>`), at least a few hours of data.
- **Test steps:**
  1. API test: `curl -s "http://192.168.2.190:5010/api/metrics/series?device_id=<DEV_ID>&metrics=cpu_utilization&preset=day" -H "Authorization: Bearer $TOKEN"`
  2. Repeat with `preset=week`, `preset=month`, `preset=year`.
  3. Repeat with `tier=raw` and `tier=1h`.
  4. Repeat with `metrics=no_such_metric`, and with `metrics=` (empty).
- **Expected result:** Each response states the chosen tier and points with avg, min, max and last. Coarser tiers for longer presets (day = fine, year = daily). Forced tier is honoured. Empty metric list: 422 "Name at least one metric".
- **Pass criteria:** Tier selection grows coarser with the span; min <= avg <= max for every point.
- **Fail if:** Year preset returns raw rows, any point misses a field, or min > avg or avg > max.

#### TC-P1.2-04: Daily/weekly/monthly/yearly graph presets in the UI
- **Related phase/task (Req #):** Phase 1 / Task 1.2 (#23)
- **Priority:** High
- **Preconditions:** QA-LNX-01 has traffic on at least one interface.
- **Test steps:**
  1. Log in as **admin**, open **Network → Inventory** → QA-LNX-01, tab **Performance** (the bandwidth panel).
  2. Switch the range control through every preset available (Day, Week, Month, Year as labelled in the panel).
  3. Pick an interface in the interface selector and repeat.
- **Expected result:** The chart reloads for each preset without error; longer presets show smoother, summarised data; hover shows avg and max (and min) values.
- **Pass criteria:** All four presets render and differ in resolution.
- **Fail if:** A preset shows an error, an empty chart despite data, or identical raw resolution for Year.
- **Note:** Exact button labels in `BandwidthPanel.jsx` were not verified; use the labels visible in the UI.

#### TC-P1.2-05: Aggregation by interface, device, group, branch and location
- **Related phase/task (Req #):** Phase 1 / Task 1.2 (#17)
- **Priority:** High
- **Preconditions:** QA-LNX-01 in a group with at least one branch; device has Location filled in.
- **Test steps:**
  1. API test: `curl -s "http://192.168.2.190:5010/api/metrics/aggregate?group_by=interface&preset=week" -H "Authorization: Bearer $TOKEN"`
  2. Repeat with `group_by=device`, `group_by=group`, `group_by=location`.
  3. Repeat with `group_by=branch` without `group_id`, then with `&group_id=<GID>`.
  4. Repeat with `group_by=bogus`.
  5. Repeat with `group_by=interface&interfaces=eth*&top=1`.
  6. UI: open **Network → Traffic** and look for the same figures (Navigation not verified for the aggregation view; component `TrafficView.jsx`).
- **Expected result:** Each row has average, minimum, maximum and 95th percentile of inbound and outbound bit/s. `group_by=branch` without group_id gives 422 "Grouping by branch needs a group_id". `group_by=bogus` gives 422 listing valid values. `top=1` returns one row; `interfaces=eth*` filters names.
- **Pass criteria:** Each grouping returns data; validation errors as described.
- **Fail if:** A grouping returns 500, branch works without group_id, or a restricted user sees devices outside their scope.

#### TC-P1.2-06: Rebuild summaries (admin) with validation and audit
- **Related phase/task (Req #):** Phase 1 / Task 1.2 (#23)
- **Priority:** Medium
- **Preconditions:** Admin login; rollup worker running.
- **Test steps:**
  1. Open **Polling → Data retention**, card **Rebuild summaries**.
  2. Set **From (IST)** later than **To (IST)** and look at the **Rebuild…** button.
  3. Set From = 2 hours ago, To = 1 hour ago, click **Rebuild…**, confirm in "Rebuild summaries?" with **Rebuild**.
  4. Wait up to 1 minute and refresh.
  5. Open **Governance → Audit**.
  6. As **operator** API test: `curl -s -o /dev/null -w "%{http_code}" -X POST http://192.168.2.190:5010/api/metrics/rollups/rebuild -H "Authorization: Bearer $OPTOKEN" -H "Content-Type: application/json" -d '{}'`
- **Expected result:** Step 2: button disabled. Step 3: toast "Rebuild queued. The summariser runs it within a minute."; after ~1 min the line "Last rebuild by <user>: ... queued/done in N s" appears. Audit shows a rebuild event. Operator gets 403.
- **Pass criteria:** Rebuild completes without a gap in the graph for the range; audit entry present; operator blocked.
- **Fail if:** The rebuild never completes, creates duplicate/missing buckets, or an operator can trigger it.

#### TC-P1.2-07: Summaries survive a rollup-worker outage (catch-up)
- **Related phase/task (Req #):** Phase 1 / Task 1.2 (#23)
- **Priority:** Medium
- **Preconditions:** Lab operator may stop and start the rollup container (operational step outside the app). Test lead approval needed.
- **Test steps:**
  1. Note **Summarised up to** in **Polling → Data retention**.
  2. Stop the rollup container for 15 minutes; meanwhile poller keeps running.
  3. Observe the callout "The summariser has not reported..." and growing **Behind by**.
  4. Start the container, wait 5 minutes.
- **Expected result:** Callout appears during outage; after restart **Behind by** falls back to a few minutes and the 5-minute series for the outage period is filled.
- **Pass criteria:** No permanent gap in `/api/metrics/series?preset=day`.
- **Fail if:** The gap remains after catch-up, or duplicate buckets appear.

## 5.2 Phase 2: Alarm core

### Task 2.1: Alarm pipeline: de-duplication, hold, suppression, flood control, correlation (RFP #10, #13)

#### TC-P2.1-01: De-duplication with occurrence counter
- **Related phase/task (Req #):** Phase 2 / Task 2.1 (#10)
- **Priority:** High
- **Preconditions:** QA-LNX-01 polled; a threshold profile exists that the lab can trigger (see TC-P2.2-02) or use device-down on QA-DOWN-01 (192.0.2.10) with a toggled condition. Hold timers at default.
- **Test steps:**
  1. Trigger an alarm on QA-LNX-01 (e.g. profile with set point below the current CPU value).
  2. Open **Operations → Alerts**, tab **Active**. Note the alarm row.
  3. Keep the condition true for at least 3 polling cycles.
  4. Refresh the Active tab and expand the row (button `Show activity and related alarms`).
- **Expected result:** Exactly one row for the problem; a tag `×N` (N > 1) appears next to the message; expanded text shows first and last seen times. No second row per cycle.
- **Pass criteria:** One active row; N grows with repeats.
- **Fail if:** A new row per poll cycle or N stays 1.

#### TC-P2.1-02: Hold timers: raise after / clear after
- **Related phase/task (Req #):** Phase 2 / Task 2.1 (#10)
- **Priority:** High
- **Preconditions:** Admin; threshold alarm configured for a metric the tester controls (e.g. CPU on QA-LNX-01 by running a CPU load on the lab host).
- **Test steps:**
  1. Open **Operations → Alerts**, tab **Settings**, card **Raise and clear holds**.
  2. Set **Raise after** = `120`, **Clear after** = `120`; click **Save settings**. Toast "Alarm settings saved".
  3. Start a CPU load on the lab host for 60 s only, then stop it. Watch the Active tab for 5 minutes.
  4. Start the load for 5 minutes. Note the time the alarm appears.
  5. Stop the load. Note the time the alarm clears.
  6. In the per-source table set **Threshold** raise = `0` and repeat step 4.
- **Expected result:** Step 3: no alarm (condition shorter than hold). Step 4: alarm appears roughly 120 s after the condition starts (plus up to one poll interval). Step 5: clears about 120 s after the condition ends. Step 6: alarm appears on the first poll.
- **Pass criteria:** Raise and clear delays match the configured hold within one poll interval.
- **Fail if:** Alarm raises immediately with a 120 s hold, never clears, or the per-source override is ignored.

#### TC-P2.1-03: Suppression rule hides matching alarms with a reason
- **Related phase/task (Req #):** Phase 2 / Task 2.1 (#10)
- **Priority:** High
- **Preconditions:** Admin login; an alarm source producing messages on QA-LNX-01.
- **Test steps:**
  1. Open **Operations → Alerts → Settings**; card **Suppression rules**.
  2. Click to add a rule. Fill **Name** = `QA suppress lnx`, **Applies to** = `One device` → **Device** = QA-LNX-01, **Action** = `Suppress`, tick one **Severity** (Warning), **Message pattern** = `(?i)cpu`.
  3. Click **Save** (toast "Suppression rule created" with "It applies to new alarms from now on.").
  4. Generate a Warning CPU alarm on QA-LNX-01.
  5. Check tabs **Active** and **Suppressed**.
  6. Edit the rule and enter an invalid regex such as `(` in **Message pattern**, save.
  7. Switch the rule off with its **On** switch and generate a new alarm.
- **Expected result:** Step 5: alarm absent from Active, present in Suppressed with "Why hidden" naming the rule. Step 6: server rejects the pattern with an error message and the rule is unchanged. Step 7: new alarm appears in Active.
- **Pass criteria:** Matching alarms only suppressed while the rule is enabled; non-matching alarms (other severity/device) stay active.
- **Fail if:** Non-matching alarms are hidden, the suppressed alarm has no reason, or an invalid regex is accepted.

#### TC-P2.1-04: Suppression rule "Drop" action and time window
- **Related phase/task (Req #):** Phase 2 / Task 2.1 (#10)
- **Priority:** Medium
- **Preconditions:** Admin login.
- **Test steps:**
  1. In **Suppression rules** create `QA drop` with **Action** = `Drop`, **From (IST)** = now, **Until (IST)** = now + 10 minutes, applies to QA-LNX-01.
  2. Generate an alarm during the window; check Active and Suppressed tabs.
  3. After the window ends, generate another alarm.
- **Expected result:** During the window the alarm is not shown in either list (dropped). After the window it appears in Active.
- **Pass criteria:** Behaviour follows the time window in IST.
- **Fail if:** Dropped alarms appear in Suppressed, or the rule keeps acting after Until.

#### TC-P2.1-05: Flood control rolls bursts into one summary alarm
- **Related phase/task (Req #):** Phase 2 / Task 2.1 (#13)
- **Priority:** Medium
- **Preconditions:** Admin; a way to generate many alarms from one device (e.g. many interface threshold bindings on a switch, or syslog messages sent to the syslog receiver with a matching rule).
- **Test steps:**
  1. Open **Alerts → Settings**, card with **Per device, max alarms**.
  2. Set **Per device, max alarms** = `3`, **Per device, window** = `60`, **Quiet before ending** = `60`. Click **Save settings**.
  3. Generate 10 distinct alarms on QA-LNX-01 within 60 s.
  4. Review the Active tab; filter Source "Flood summary".
  5. Stop generation, wait 2 minutes.
  6. Try **Per device, max alarms** = `0` and `Per device, window` = `1`, Save.
- **Expected result:** About 3 individual alarms plus one "Flood summary" alarm; further ones held back. After quiet period the summary clears. Step 6: input limited by min/max (1-10000, 5-3600) so values are rejected or clamped with an error.
- **Pass criteria:** One summary alarm per burst; clears after the quiet period.
- **Fail if:** All 10 appear with no summary, summary never clears, or out-of-range values are saved.

#### TC-P2.1-06: Parent-child correlation folds child alarms under a down parent
- **Related phase/task (Req #):** Phase 2 / Task 2.1 (#13)
- **Priority:** High
- **Preconditions:** Two devices: parent "QA-PARENT" (reachable) and child "QA-LNX-01". Correlation enabled in Settings (switch "Fold alarms under a down parent").
- **Test steps:**
  1. Open QA-LNX-01 → tab **Thresholds**, card **Upstream parent**.
  2. In **Parent device** pick QA-PARENT, click **Save**. Toast "Parent set".
  3. Make the parent unreachable (change its IP in Inventory to 192.0.2.10 or block it in the lab), wait for the parent to go Down (about 3 polls).
  4. Make the child raise an alarm (CPU threshold).
  5. Open **Alerts → Active**; find the parent alarm; check its tag and expand it. Also open the **Suppressed** tab.
  6. Restore the parent; wait the grace period (default setting **Grace after the parent recovers**).
  7. Set **Parent device** back to "No parent (top of the tree)" and **Save** (toast "Parent removed").
- **Expected result:** Parent alarm row shows a tag `N related hidden`; expanding lists the child alarm(s) ("N alarms hidden behind ..."); the child appears in Suppressed with reason referring to the parent. After recovery and grace, the child alarm returns to Active if its condition still holds.
- **Pass criteria:** Child alarms are linked to the parent while it is down, and released after recovery.
- **Fail if:** Child alarms show as normal Active rows while the parent is down, or stay hidden after parent recovery plus grace.

#### TC-P2.1-07: Alert page filters and RBAC for alarm settings
- **Related phase/task (Req #):** Phase 2 / Task 2.1
- **Priority:** Medium
- **Preconditions:** Accounts admin, operator, auditor.
- **Test steps:**
  1. Log in as **operator**, open **Operations → Alerts**; check visible tabs.
  2. API test: `curl -s -o /dev/null -w "%{http_code}" -X PUT http://192.168.2.190:5010/api/alerts/settings -H "Authorization: Bearer $OPTOKEN" -H "Content-Type: application/json" -d '{}'`
  3. Same for `POST /api/alerts/suppression-rules`.
  4. Log in as **auditor**; open Alerts; check the row action menu.
  5. As **admin**, check tabs: Active, Suppressed, History, Events, Rules, Settings.
- **Expected result:** Tab **Settings** only visible to admin. Operator PUT/POST returns 403 (Backend test: confirm route role in `alerts.py`). Auditor sees alarms but no Acknowledge/Clear/Take actions.
- **Pass criteria:** Settings and suppression rules are admin-only; auditor read-only.
- **Fail if:** Operator or auditor can change settings or clear alarms.

### Task 2.2: Threshold model v2 (RFP #5, #8, #11)

#### TC-P2.2-01: Create a threshold profile with set/reset points, polarity and messages
- **Related phase/task (Req #):** Phase 2 / Task 2.2 (#5, #8)
- **Priority:** High
- **Preconditions:** Admin login.
- **Test steps:**
  1. Open **Operations → Thresholds**, tab **Profiles**, click **New profile**.
  2. **Name** = `QA CPU`, **Metric** = CPU utilisation, **Alarm when the value** = `Rises to the set point or above`.
  3. In the **Levels** table set Warning: **Set at** `75`, **Clear at** `70`; add a second level Critical: **Set at** `90`, **Clear at** `85`.
  4. **Raise message** = `{device}: {metric} {value}{unit} (>= {set})`; **Clear message** = `{device}: {metric} back to {value}{unit}`.
  5. Click **Save**.
- **Expected result:** Toast "Profile created". Row appears in **Profiles** table with metric, both levels in **Levels**, **Used by** = 0, **On** switch on. The placeholders list (e.g. `{device}`) is shown under the message fields.
- **Pass criteria:** Profile saved with both levels and both messages.
- **Fail if:** Save fails for valid input, or levels/messages are lost.

#### TC-P2.2-02: Level validation (hysteresis, ordering, duplicates)
- **Related phase/task (Req #):** Phase 2 / Task 2.2 (#5, #8)
- **Priority:** High
- **Preconditions:** Profile editor open (New profile), Metric = CPU utilisation, polarity rising.
- **Test steps:**
  1. Warning: **Set at** `75`, **Clear at** `80` (reset above set).
  2. Fix; then set Critical **Set at** `70` (below Warning's 75).
  3. Add a second Warning level (duplicate severity).
  4. Clear **Name** and click **Save**.
  5. Switch polarity to `Falls to the set point or below` with set `20`, clear `10`.
  6. API test: `curl -s -X POST http://192.168.2.190:5010/api/thresholds/profiles -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"name":"bad","metric_name":"cpu_utilization","polarity":"rising","levels":[{"severity":"warning","set_value":75,"reset_value":80}]}'`
- **Expected result:** Inline messages: "Warning: the reset point must not be above the set point"; "Critical must be set above Warning"; "Warning is listed twice"; "Give the profile a name." Step 5: "the reset point must not be below the set point". Step 6: 422.
- **Pass criteria:** Every invalid combination is blocked and explained in the UI and by the API.
- **Fail if:** Invalid levels are saved.

#### TC-P2.2-03: Four-level severity set
- **Related phase/task (Req #):** Phase 2 / Task 2.2 (#11)
- **Priority:** Medium
- **Preconditions:** Admin login.
- **Test steps:**
  1. In the profile editor open the **Severity** drop-down in the Levels table.
  2. Compare with severity choices in **Alerts → Settings → Suppression rules** (checkboxes) and the **Severity** filter on Alerts.
  3. API test: POST a profile with `"severity":"emergency"`.
- **Expected result:** Choices include Critical, Major, Minor, Warning (and Info as a display value in the UI scale, verify whether Info is selectable). Free text severity is rejected by the API (422).
- **Pass criteria:** Severity is a fixed set, same names everywhere.
- **Fail if:** Arbitrary strings are accepted or names differ between screens.

#### TC-P2.2-04: Global binding triggers alarm, hysteresis holds, then clears
- **Related phase/task (Req #):** Phase 2 / Task 2.2 (#5, #8)
- **Priority:** High
- **Preconditions:** Profile `QA CPU` (TC-P2.2-01), hold timers set to 0 raise / 0 clear for the test. Ability to create CPU load on QA-LNX-01 that can be set between 70 and 75 %.
- **Test steps:**
  1. Open **Operations → Thresholds**, tab **Global defaults**; for CPU utilisation choose profile `QA CPU` (dialog title "CPU utilisation — global level", option `QA CPU`), click **Save**. Toast "Threshold updated".
  2. Drive CPU above 75 % for 3 polling cycles. Check **Alerts → Active**.
  3. Lower CPU to about 72 % (between reset 70 and set 75). Wait 2 cycles.
  4. Lower CPU below 70 %. Wait 2 cycles.
  5. Open the alarm in **History**.
- **Expected result:** Step 2: Warning alarm with the raise message text, placeholders replaced by device name and value. Step 3: alarm remains (hysteresis). Step 4: alarm clears and the clear message is recorded. Escalation to Critical when above 90 %, and back down to Warning when value drops below 85.
- **Pass criteria:** Alarm text has real values (no literal `{device}`); alarm persists in the hysteresis band; clears only below the reset point.
- **Fail if:** Alarm flaps at 75, clears at 72, or shows raw placeholders.

#### TC-P2.2-05: Scope override: device overrides global; "Don't alarm"; remove override
- **Related phase/task (Req #):** Phase 2 / Task 2.2 (#5)
- **Priority:** High
- **Preconditions:** TC-P2.2-04 done. Second profile `QA CPU lax` with Warning set 95 / clear 90.
- **Test steps:**
  1. Open QA-LNX-01 → tab **Thresholds**. Find the CPU row; column **In force** should show `QA CPU` inherited from global.
  2. Click **Override** on that row, choose `QA CPU lax` (dialog shows options Inherit / profiles / "Don't alarm"), **Save**.
  3. Drive CPU to ~80 %. Check Alerts.
  4. Click **Change**, choose **Don't alarm**, **Save**; check the row bell icon (tooltip "Not alarming").
  5. Click **Change**, choose **Inherit**, **Save**.
- **Expected result:** Step 2: **In force** shows `QA CPU lax`, source device. Step 3: no alarm at 80 %. Step 4: no alarm at any level, bell crossed. Step 5: back to inheriting global; alarm at 80 % returns.
- **Pass criteria:** Narrowest scope wins at each step.
- **Fail if:** Global profile still alarms despite device override or "Don't alarm".

#### TC-P2.2-06: Interface and disk level thresholds (labelled metrics)
- **Related phase/task (Req #):** Phase 2 / Task 2.2 (#5)
- **Priority:** High
- **Preconditions:** QA-LNX-01 reports at least one interface and one mount point.
- **Test steps:**
  1. Open QA-LNX-01 → **Thresholds**; locate an interface metric (e.g. interface utilisation/discards) and expand the row with `Show objects`.
  2. Click **Override** for a single interface (e.g. eth0), pick a profile, **Save**.
  3. Create the same for a mount point (e.g. `/`) disk metric.
  4. Cause the condition on eth0 only (generate traffic or errors), check **Alerts → Active**.
  5. Confirm no alarm for other interfaces.
- **Expected result:** Alarm text mentions device and interface name (`{ifName}` or interface) or mount; only eth0 alarms. Per-object bells in the Alarm column reflect state.
- **Pass criteria:** Labelled objects alarm individually.
- **Fail if:** Interface/disk thresholds never evaluate (the pre-2.2 behaviour) or all interfaces alarm.

#### TC-P2.2-07: Group scope, bulk apply and profile deletion rules
- **Related phase/task (Req #):** Phase 2 / Task 2.2 (#5)
- **Priority:** Medium
- **Preconditions:** Group "QA-LAB" with QA-LNX-01. Profile `QA CPU` bound.
- **Test steps:**
  1. Open **Organisation → Groups**, select QA-LAB, open tab **Thresholds** (Navigation not verified beyond the tab key `thresholds`); bind CPU to `QA CPU lax`.
  2. Open **Operations → Thresholds**, tab **Bulk apply**. Metric = CPU utilisation, **Do** = `Apply "QA CPU"`, click **Select shown**, then apply (button text in the card; verify at runtime). Toast "Thresholds updated" with "N bindings changed."
  3. Try without a metric or without devices.
  4. Back on **Profiles**, open the actions of `QA CPU` → **Delete** while it is in use; read the result.
  5. Use **Duplicate** on a profile.
- **Expected result:** Step 3 errors: "Choose a metric." / "Select at least one device." Step 4: delete refused or confirmed with a clear warning about bindings (verify behaviour and record). Duplicate opens the editor prefilled.
- **Pass criteria:** Group binding is shown with device inheriting; bulk apply changes the stated number of bindings.
- **Fail if:** Bulk apply changes unselected devices or silent failure.

#### TC-P2.2-08: Preview ("Try it on") shows historic transitions without creating alarms
- **Related phase/task (Req #):** Phase 2 / Task 2.2
- **Priority:** Low
- **Preconditions:** Device has at least 24 h of history; admin.
- **Test steps:**
  1. In the profile editor use the preview card: **Try it on** = QA-LNX-01, **Over** = `Last 24 h`.
  2. Read the list of transitions ("Raised ...", "Cleared from ...").
  3. Check **Alerts → History** afterwards.
- **Expected result:** Transitions listed for the chosen window; nothing new appears in Alerts.
- **Pass criteria:** Preview is read-only.
- **Fail if:** Preview creates alarms or errors out on valid input.

#### TC-P2.2-09: Threshold RBAC
- **Related phase/task (Req #):** Phase 2 / Task 2.2
- **Priority:** Medium
- **Preconditions:** Operator, auditor accounts.
- **Test steps:**
  1. As **operator** confirm **Thresholds** is absent from the sidebar and `/thresholds` redirects away.
  2. As **operator**, API test: POST `/api/thresholds/profiles` (valid body) and POST `/api/thresholds/bindings` for a device scope.
  3. As **auditor**, open QA-LNX-01 → **Thresholds** tab and look for **Override** buttons; API GET `/api/thresholds/profiles`.
- **Expected result:** Profile creation 403 for operator; device binding allowed for operator (per route role). Auditor: no edit buttons; API GET returns 403 (route allows admin/operator only; record exact behaviour).
- **Pass criteria:** Profile management admin-only; auditor cannot edit.
- **Fail if:** Auditor can modify, or operator can create/delete profiles.

## 5.3 Phase 3: Service levels and time windows

### Task 3.1: Maintenance windows (RFP #20)

#### TC-P3.1-01: Schedule a one-off window and see it take effect
- **Related phase/task (Req #):** Phase 3 / Task 3.1 (#20)
- **Priority:** High
- **Preconditions:** QA-LNX-01 polled every minute; admin login.
- **Test steps:**
  1. Open **Operations → Maintenance**.
  2. Click **Schedule maintenance**.
  3. **Name** = `QA one-off`, **Change ticket / reason** = `CHG-QA-1`, **Covers** = `Chosen devices` → select QA-LNX-01.
  4. Leave **What it pauses**: Polling, Alarms, SLA clock ticked. **Components**: whole device.
  5. **Starts (IST)** = 2 minutes from now, **Hours** = 0, **Minutes** = 10, **Repeats** = `Once`.
  6. Check the "Next occurrences" preview and click **Save**. Toast "Maintenance window scheduled".
  7. Wait until start + 1 minute. Open **Maintenance → Windows** and **Network → Inventory**.
  8. On QA-LNX-01 check the Performance tab for new samples during the window.
- **Expected result:** Window listed with state "Scheduled", then "In progress". The device shows a "Maintenance" badge in Inventory (card) and device detail. No new metrics during the window; no new alarm for the device.
- **Pass criteria:** Badge appears and polling stops for the covered components for the window duration.
- **Fail if:** Samples continue, no badge, or state does not change at start time.

#### TC-P3.1-02: End now, resume and delete
- **Related phase/task (Req #):** Phase 3 / Task 3.1 (#20)
- **Priority:** High
- **Preconditions:** TC-P3.1-01 window "In progress".
- **Test steps:**
  1. In **Maintenance → Windows** open the actions menu (`Actions for QA one-off`) and choose **End now**; confirm with **End now**.
  2. Wait one polling interval; check samples and the badge.
  3. Try **End now** again via API: `curl -s -X POST http://192.168.2.190:5010/api/maintenance/<ID>/end -H "Authorization: Bearer $TOKEN"`.
  4. Action menu → **Delete** → confirm **Delete**.
- **Expected result:** Toast "Maintenance ended". Polling and alarms resume within a poll cycle; badge disappears. Second end: 409 "This window is not running". Delete toast "Maintenance window deleted".
- **Pass criteria:** Normal operation resumes at once; deleted windows leave the list.
- **Fail if:** Device remains un-polled after End now.

#### TC-P3.1-03: Recurring window (weekly, with end rule) and the 30-day calendar
- **Related phase/task (Req #):** Phase 3 / Task 3.1 (#20)
- **Priority:** High
- **Preconditions:** Admin login.
- **Test steps:**
  1. **Schedule maintenance**; **Name** = `QA weekly`, device QA-LNX-01, **Starts (IST)** = tomorrow 02:00, duration 1 h 0 m.
  2. **Repeats** = `Weekly`, **Every N weeks** = 1, tick two weekday boxes (e.g. Tue, Thu), **Ends** = `After N times`, **Times** = 4.
  3. Read "Next occurrences" in the editor; **Save**.
  4. Open tab **Next 30 days**.
  5. Edit the window, set **Repeats** = `Monthly`, **On day** = `Last day of the month`; check preview.
- **Expected result:** Preview and calendar list the expected occurrences in IST at 02:00-03:00, exactly 4 in total for step 2. Calendar groups by day with name, time span, "1 device" text. Monthly last-day option shows correct month-end dates.
- **Pass criteria:** Occurrence dates match the rule.
- **Fail if:** Count wrong, times shifted by timezone offset, or calendar empty for a scheduled window.

#### TC-P3.1-04: Validation of the window form
- **Related phase/task (Req #):** Phase 3 / Task 3.1
- **Priority:** Medium
- **Preconditions:** Admin login.
- **Test steps:**
  1. **Schedule maintenance**, leave **Name** empty, **Save**.
  2. Name filled, **Covers** = `Groups` with no group selected, **Save**.
  3. Untick all components and the whole-device option, **Save**.
  4. Set **Hours** = 0 and **Minutes** = 0, **Save**.
  5. API test: GET `/api/maintenance/occurrences?start=2026-01-01T00:00:00Z&end=2027-12-31T00:00:00Z` (range over 400 days).
- **Expected result:** Errors: "Give the window a name."; "Choose at least one group."; "Choose the components the window covers, or the whole device."; "The window must last at least a minute."; API 400/422 "Choose a range of up to 400 days".
- **Pass criteria:** Each invalid form rejected; nothing saved.
- **Fail if:** Any invalid window is saved.

#### TC-P3.1-05: Alarm-only window (polling continues) and component-level window
- **Related phase/task (Req #):** Phase 3 / Task 3.1 (#20)
- **Priority:** Medium
- **Preconditions:** Alarm configured to trigger on QA-LNX-01 (CPU load).
- **Test steps:**
  1. Create window `QA alarms only` for QA-LNX-01 with **What it pauses**: only Alarms (untick Polling and SLA clock), starting now, 15 minutes.
  2. Drive CPU above threshold; check Performance tab samples and Alerts tabs.
  3. Create a second window covering only component Interfaces (untick whole device), check which metrics keep arriving.
- **Expected result:** Window 1: samples continue; the alarm is held in **Suppressed** (reason maintenance) rather than Active; after the window ends it moves to Active if still true. Window 2: interface samples stop while CPU samples continue.
- **Pass criteria:** Only the ticked effects apply.
- **Fail if:** Unticked effects are applied, or alarms fire as Active during the window.

#### TC-P3.1-06: Maintenance excluded from availability/SLA
- **Related phase/task (Req #):** Phase 3 / Task 3.1 (#20)
- **Priority:** High
- **Preconditions:** SLA covering QA-LNX-01 exists (see TC-P3.2-01); window with SLA clock paused.
- **Test steps:**
  1. Note the SLA standing for QA-LNX-01 (**Compliance**, **Maintenance excluded**) on **Operations → SLA**, SLA targets, click the SLA row for "by device".
  2. Create a window now for 15 minutes with SLA clock ticked, and make QA-LNX-01 unreachable during it (block ICMP/SNMP or change its IP).
  3. After the window ends and the next SLA evaluation (every 5 minutes), review the standing.
- **Expected result:** The 15 minutes appear in **Maintenance excluded**; the downtime does not count in **Bad time / allowed** and **Compliance** is not reduced for that period.
- **Pass criteria:** Down time inside the window is not charged.
- **Fail if:** Compliance drops by the window's downtime.

#### TC-P3.1-07: RBAC and scope for maintenance
- **Related phase/task (Req #):** Phase 3 / Task 3.1
- **Priority:** Medium
- **Preconditions:** Admin, operator, auditor accounts; restricted operator.
- **Test steps:**
  1. As **auditor** open **Maintenance**: check **Schedule maintenance** button and action menus.
  2. As **operator**, open the editor; check the **Covers** options and its help text.
  3. As **operator** API test: POST `/api/maintenance` with `"scope_type":"all"`.
  4. As **operator**, try editing an admin-created group window via API PUT.
- **Expected result:** Auditor: no button, no row actions. Operator: only `Chosen devices`, help "Group, branch and estate-wide windows are for administrators." API estate-wide create: 403 "Only an administrator can schedule group, branch or estate-wide maintenance"; edit of group window: 403 "Only an administrator can change this window".
- **Pass criteria:** As listed.
- **Fail if:** Operator creates estate-wide windows or auditor can change anything.

### Task 3.2: SLA targets and breach alerting (RFP #6)

#### TC-P3.2-01: Create an availability SLA and see standing per device
- **Related phase/task (Req #):** Phase 3 / Task 3.2 (#6)
- **Priority:** High
- **Preconditions:** QA-LNX-01 and QA-DOWN-01 monitored; admin login.
- **Test steps:**
  1. Open **Operations → SLA**, tab **SLA targets**.
  2. Click **New SLA**.
  3. **Name** = `QA SLA 99.9`, **Applies to** = `One device` → **Device** = QA-LNX-01, **Period** = `Calendar month`, **Hours counted** = `24 × 7`, **Availability target %** = `99.9`, **Warn at % of budget** = `80`, **Breach severity** = `Major`, **Raise alarms** on, **Enabled** on.
  4. Click **Save**.
  5. Wait up to 5 minutes (evaluation every 5 minutes).
  6. Click the SLA row to open "QA SLA 99.9 — by device".
- **Expected result:** SLA row shows target and **Standing (so far)** after evaluation. The by-device table shows **Standing**, **Compliance**, **Budget used**, **Bad time / allowed**, **Remaining**, **Maintenance excluded**. Healthy device shows Within (ok).
- **Pass criteria:** Standing is computed for the device within 5 minutes and the numbers are consistent (remaining = allowed - used).
- **Fail if:** "No standings yet" persists beyond two evaluation cycles or numbers are inconsistent.

#### TC-P3.2-02: SLA form validation and duplicates
- **Related phase/task (Req #):** Phase 3 / Task 3.2 (#6)
- **Priority:** Medium
- **Preconditions:** `QA SLA 99.9` exists.
- **Test steps:**
  1. **New SLA** with no name, **Save**.
  2. Name given, **Applies to** = `A group` with no group chosen, **Save**.
  3. Clear **Availability target %** and have no performance target, **Save**.
  4. Add a **Performance targets** row, leave **Value** empty, **Save**.
  5. Create a second SLA named exactly `QA SLA 99.9`.
  6. Enter **Availability target %** = `101`.
- **Expected result:** Errors "Give the SLA a name."; "Choose the group."; "Set an availability target or at least one performance target."; "Every performance target needs a value."; API 409 "An SLA with that name exists"; 101 refused by the field range 0-100.
- **Pass criteria:** All rejected.
- **Fail if:** Any is saved.

#### TC-P3.2-03: Performance targets and business-hours calendar
- **Related phase/task (Req #):** Phase 3 / Task 3.2 (#6)
- **Priority:** Medium
- **Preconditions:** QA-LNX-01 with CPU metric.
- **Test steps:**
  1. **New SLA** `QA perf`, device QA-LNX-01, **Hours counted** = `Business hours`, set **From (IST)** 09:00, **To (IST)** 18:00, tick Mon-Fri.
  2. Clear the availability target. Under **Performance targets** pick Metric = CPU utilisation, **Must be** `≤`, **Value** = `80`, **% of intervals** = `95`.
  3. Save and wait for the next evaluation.
  4. Drive CPU > 80 % for most of a 5-minute interval inside business hours; later repeat outside business hours.
- **Expected result:** Standing shows performance compliance (by 5-minute intervals). Load outside business hours is not counted. Help text "Measured on 5-minute intervals; ..." visible.
- **Pass criteria:** Bad intervals counted only in business hours.
- **Fail if:** Off-hours load lowers compliance.

#### TC-P3.2-04: Early warning and breach alarms go through the alarm pipeline
- **Related phase/task (Req #):** Phase 3 / Task 3.2 (#6)
- **Priority:** High
- **Preconditions:** SLA `QA SLA 99.9` on QA-DOWN-01 (unreachable device 192.0.2.10) with period = Calendar month; **Warn at % of budget** = 50; **Raise alarms** on.
- **Test steps:**
  1. Let QA-DOWN-01 be down for several minutes (at 99.9 % monthly the budget is about 43 minutes; to speed up, use a **Period** = `Week` and target such as 99.99 % whose budget is about 1 minute).
  2. After the next evaluation, open **Operations → Alerts → Active** and filter source "SLA".
  3. Compare to the by-device standing ("At risk", then "Breached").
  4. Edit the SLA, untick **Raise alarms**, save, wait one evaluation.
  5. Delete the SLA (action menu → **Delete**, confirm).
- **Expected result:** An early-warning alarm (Warning) while budget used passes the threshold, then a breach alarm with the configured severity (Major) when exhausted. Step 4: alarms stop being raised / existing ones clear at the next evaluation. Step 5: toast "SLA deleted" with "Its open alarms clear at the next evaluation."
- **Pass criteria:** Alarm severities and timing follow the settings; alarm is deduplicated (one row with ×N, not one per evaluation).
- **Fail if:** No alarm at breach, duplicates each 5 minutes, or alarms remain after deleting the SLA (after one evaluation).

#### TC-P3.2-05: Per-device SLA tab and period switch
- **Related phase/task (Req #):** Phase 3 / Task 3.2 (#6)
- **Priority:** Medium
- **Preconditions:** SLA covering QA-LNX-01 exists.
- **Test steps:**
  1. Open **Network → Inventory** → QA-LNX-01 → tab **SLA**.
  2. Read card **Service levels**: columns SLA, Target, Standing, Compliance, Budget used, Remaining, Excluded.
  3. On **Operations → SLA**, toggle **This period** / **Last period**.
  4. Open a device with no SLA coverage and view its SLA tab.
- **Expected result:** Device tab matches the figures on the SLA page. Step 4: empty state "No SLA covers this device" with link to the **Service levels** page.
- **Pass criteria:** Same numbers in both places.
- **Fail if:** Values disagree.

#### TC-P3.2-06: SLA RBAC
- **Related phase/task (Req #):** Phase 3 / Task 3.2
- **Priority:** Medium
- **Preconditions:** Operator, auditor, group-restricted admin.
- **Test steps:**
  1. As **operator** and **auditor** open **Operations → SLA** and check for **New SLA** and the action menus.
  2. As **operator**, API test: `curl -s -o /dev/null -w "%{http_code}" -X POST http://192.168.2.190:5010/api/sla -H "Authorization: Bearer $OPTOKEN" -H "Content-Type: application/json" -d '{"name":"x","scope_type":"all","period":"month","availability_target_pct":99}'`
  3. Same for DELETE `/api/sla/<ID>` and POST `/api/sla/<ID>/evaluate`.
- **Expected result:** No **New SLA** button for non-admins (read only); API 403 for create/update/delete/evaluate.
- **Pass criteria:** Only unrestricted admins change SLAs.
- **Fail if:** Non-admin can change an SLA.

### Task 3.3: Primary/secondary link SLA (RFP #21)

#### TC-P3.3-01: Create a link group with primary and secondary interfaces
- **Related phase/task (Req #):** Phase 3 / Task 3.3 (#21)
- **Priority:** High
- **Preconditions:** QA-LNX-01 has at least two interfaces (eth0, and a second such as eth1 or a dummy interface); interface status polled.
- **Test steps:**
  1. Open **Operations → SLA**, tab **Link groups**.
  2. Click **New link group**.
  3. **Name** = `QA WAN`, **Site** = `QA lab`, **Period** = `Month`, **Combined target %** = `99.9`, **"All links down" severity** = `Critical`, **Alarm when all links are down** on, **Enabled** on.
  4. First link: **Role** = `Primary`, **Device** = QA-LNX-01, **Interface** = eth0, **ISP** = `ISP-A`, **Circuit ID** = `CKT-1`, **ISP SLA %** = `99.5`.
  5. Click **Add link**: **Role** = `Secondary`, same device, eth1, **ISP** = `ISP-B`, **Circuit ID** = `CKT-2`, **ISP SLA %** = `99`.
  6. **Save**.
- **Expected result:** Toast "Link group created". Row shows **Now** state, **Links**, **Combined this period** and **Per link** figures. Roles shown as tags (Primary/Secondary).
- **Pass criteria:** Group saved with both members and ISP details.
- **Fail if:** Save fails for valid input or members/ISP data are lost on reopen.

#### TC-P3.3-02: Link group validation
- **Related phase/task (Req #):** Phase 3 / Task 3.3 (#21)
- **Priority:** Medium
- **Preconditions:** Editor open.
- **Test steps:**
  1. **Save** with empty name.
  2. Name given, a link row without Interface chosen, **Save**.
  3. Set all link roles to `Secondary`/`Backup`, **Save**.
  4. Try **Combined target %** = `150`.
  5. Try to remove the only remaining link (the remove `X` button state).
- **Expected result:** "Give the group a name."; "Choose a device and interface for every link."; "Mark one link as primary."; field range 0-100; the last link cannot be removed (button disabled).
- **Pass criteria:** All blocked.
- **Fail if:** Saved with no primary, or empty member.

#### TC-P3.3-03: Combined vs per-link downtime figures
- **Related phase/task (Req #):** Phase 3 / Task 3.3 (#21)
- **Priority:** High
- **Preconditions:** `QA WAN` exists; lab operator can bring the two interfaces up and down (for example `ip link set eth1 down` on the lab host; operational step on the lab Linux host, not in the app). Poll interval for interfaces = 1 min.
- **Test steps:**
  1. Note figures in the **Link groups** table, then open the group (detail shows **Link / Now / Availability / Down / Outages / Maintenance** columns and an **Outage log**).
  2. Take only the primary down for about 5 minutes, then up.
  3. Take only the secondary down for about 5 minutes, then up.
  4. Take both down together for about 5 minutes, then up.
  5. After each, wait 2 poll cycles and use **From (IST)**, **To (IST)** with **Show** to cover the test period.
- **Expected result:** Step 2: primary Down about 5 min with an outage in its row; combined row shows no downtime. Step 3: same for secondary. Step 4: both members show 5 min down; combined row shows 5 min and an "All links down" entry in the **Outage log**; **Now** state changes to down and back. A critical "all links down" alarm appears in Alerts (source Link) during step 4 only.
- **Pass criteria:** Combined downtime counts only overlapping downtime; per-link figures count each link alone; accuracy within about 2 poll intervals.
- **Fail if:** Combined shows downtime for a single-link outage, or per-link figures miss outages.

#### TC-P3.3-04: Per-link ISP target breach and maintenance exclusion
- **Related phase/task (Req #):** Phase 3 / Task 3.3 (#21)
- **Priority:** Medium
- **Preconditions:** `QA WAN` with primary ISP SLA % = 99.5 and Period = Week (edit group to shorten the budget).
- **Test steps:**
  1. Keep the primary down long enough to exceed 0.5 % of the week budget (about 50 minutes; or set ISP SLA % to 99.99 to shorten).
  2. Check the **Per link** column state/colour for the primary and any Link alarms.
  3. Create a maintenance window covering QA-LNX-01 (SLA clock on) during a further outage and compare the **Maintenance** column.
- **Expected result:** Primary figure shows below target (breach) while the combined figure may still be fine; **Maintenance** column shows the excluded time; excluded time not charged.
- **Pass criteria:** Per-ISP breach independent of combined; maintenance time excluded.
- **Fail if:** Maintenance time counts as downtime.

#### TC-P3.3-05: Link group on device page, edit, delete, RBAC
- **Related phase/task (Req #):** Phase 3 / Task 3.3 (#21)
- **Priority:** Medium
- **Preconditions:** `QA WAN` exists; operator and auditor accounts.
- **Test steps:**
  1. Open QA-LNX-01 → tab **SLA**; check card **Link groups**.
  2. As **operator**, edit `QA WAN` (change **Site**) and save; then delete it.
  3. As **auditor**, open Link groups and look for **New link group** and actions.
  4. As **auditor**, API test: POST `/api/links` (Navigation: confirm route prefix in `links.py` before running; Backend test).
- **Expected result:** Device tab lists the group; operator can create/edit/delete (toast "Link group saved" / "Link group deleted"); auditor read-only.
- **Pass criteria:** Roles match: admin/operator write, auditor read.
- **Fail if:** Auditor can write.

## 5.4 Phase 4: Rules and event management

Conventions for this section: UI at http://192.168.2.190:5000, API at http://192.168.2.190:5010/api. `$TOKEN` = Bearer token from `POST /api/auth/login/json`. Lab device "QA-LNX-01" (<LAB_LINUX_IP>) must be in Inventory and polled (CPU/memory metrics present). Rule engine and baselines run on the poller/backend schedule, so "Evaluate now" (Rules) is used to avoid long waits. All times are IST. Syslog container is `nms_v3_syslog` (compose service port `${SYSLOG_PORT:-514}/udp`).

### Task 4.1: Rule engine (scoped rules, min/max/avg, repeat counters, custom messages)

#### TC-P4.1-01: Create a metric rule with scope, aggregate and custom messages
- **Related phase/task (Req #):** Phase 4 / Task 4.1 (RFP #12 a, d, f, g)
- **Priority:** High
- **Preconditions:** QA-LNX-01 polled with cpu_utilization data; admin account.
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Operations → Rules**.
  3. Click **New rule**.
  4. Set **Name** = `QA-CPU-AVG`, scope = Device → QA-LNX-01 (scope selector), **Condition on** = "A metric value over a window", **Metric** = `cpu_utilization`, **Aggregate** = `avg`, **Window (min)** = 5, **Is** = `>`, **Value** = 0 (always true for test), **Breaches (N)** = 1, **Of evaluations (M)** = 1, **Severity** = Error, **Evaluate every** = 30 s.
  5. Set **Raise message** = `QA raise {message}`, **Clear message** = `QA clear` (check the placeholders hint under the fields).
  6. Click **Create rule**.
  7. Row action menu (Actions for QA-CPU-AVG) → **Evaluate now**.
  8. Open **Operations → Alerts → Active**.
- **Expected result:** Toast "Rule created". Rule row shows Applies to = QA-LNX-01, Condition text, Severity badge Major with sub-text "error", Repeat "1 of 1". Toast "Rule evaluated" with "1 raised". An active alarm with source "Rule engine" and the custom raise text appears for QA-LNX-01.
- **Pass criteria:** Alarm text uses the custom Raise message; severity Major (error mapped to Major).
- **Fail if:** Rule not saved, alarm missing, default text used instead of custom text, or severity not Major.

#### TC-P4.1-02: Severity mapping and "information" never raises an alarm
- **Related phase/task (Req #):** Phase 4 / Task 4.1 (RFP #12 g)
- **Priority:** Medium
- **Preconditions:** TC-P4.1-01 rule exists.
- **Test steps:**
  1. As **admin**, open **Rules**; read the toolbar text "Severity mapping: error → Major, warning → Warning, information → Info".
  2. Action menu on QA-CPU-AVG → **Edit**; set **Severity** = Information; **Save rule**; then **Evaluate now**.
  3. Check **Alerts → Active**.
  4. Edit again, set **Severity** = Warning; **Save rule**; **Evaluate now**.
- **Expected result:** With Information, the row shows a grey "info" tag and no new alarm is created (the earlier alarm is cleared or not re-raised). With Warning, a Warning-severity alarm is raised.
- **Pass criteria:** error→Major, warning→Warning, information→no alarm.
- **Fail if:** An information rule produces an alarm, or mapping differs from the toolbar text.

#### TC-P4.1-03: N-of-M repeat counter and validation
- **Related phase/task (Req #):** Phase 4 / Task 4.1 (RFP #12 e)
- **Priority:** High
- **Preconditions:** admin; QA-LNX-01 metrics.
- **Test steps:**
  1. As **admin**, **Rules → New rule**; fill valid name/scope/condition.
  2. Set **Breaches (N)** = 3 and **Of evaluations (M)** = 2; click **Create rule**.
  3. Fix to N = 3, M = 5, Value = 0 (always breach), **Evaluate every** = 30 s; **Create rule**.
  4. Click the new rule row to open the state panel ("<rule> — objects (fires at 3 of the last 5)").
  5. Action menu → **Evaluate now** once, observe; repeat twice more (allow >=30 s? Evaluate-now may count as an evaluation: otherwise wait one scheduled interval, 30 s, between runs).
- **Expected result:** Step 2 shows error "M (evaluations) must be at least N (breaches)." and nothing is saved. In the state panel the "Last 5" column shows dots (breach/ok/no evaluation); State stays OK until 3 breaches in the last 5 evaluations, then shows Firing and an alarm is raised.
- **Pass criteria:** No alarm before the 3rd breach; alarm after it.
- **Fail if:** Alarm raised on first breach, validation missing, or counts not shown.

#### TC-P4.1-04: Device filter and scope with live preview
- **Related phase/task (Req #):** Phase 4 / Task 4.1 (RFP #12 a, b)
- **Priority:** Medium
- **Preconditions:** At least two devices with different vendor/type values.
- **Test steps:**
  1. As **admin**, **Rules → New rule**.
  2. Scope = "all"; click **Add filter** under "Only devices where (all must hold)"; set Field = `vendor`, Test = `eq`, Value = a vendor of QA-LNX-01.
  3. Fill a metric condition and watch the **Preview** block.
  4. Change the value to a non-existent vendor.
  5. Add a second filter with Field `attributes.site`, Test `exists`.
  6. Change the scope type to `group`, pick a group; then `link_group`.
- **Expected result:** Preview lists only matching devices/objects and updates when filters change; non-matching vendor yields an empty preview; `exists` disables the Value box; scope types offered are all, critical, group, branch, device, link_group.
- **Pass criteria:** Preview reflects filters and scope.
- **Fail if:** Preview ignores the filter or shows unrelated devices.

#### TC-P4.1-05: Alarm-state condition rule
- **Related phase/task (Req #):** Phase 4 / Task 4.1 (RFP #12 c)
- **Priority:** Medium
- **Preconditions:** At least one open threshold alarm (create via **Thresholds** or lower a CPU threshold) on QA-LNX-01.
- **Test steps:**
  1. As **admin**, **Rules → New rule**; **Condition on** = "The state of existing alarms".
  2. **Alarm sources** chip = threshold; **At least severity** = Any; **Open alarms** `>=` **Count** = 1; scope device QA-LNX-01.
  3. **Create rule**; **Evaluate now**.
  4. Clear the underlying threshold alarm (Alerts → Clear) and **Evaluate now** again.
- **Expected result:** First evaluation raises a rule alarm (source "Rule engine"); after the threshold alarm is gone, the rule alarm clears with the Clear message.
- **Pass criteria:** Rule follows the alarm count.
- **Fail if:** No alarm while a threshold alarm is open, or alarm stays after it clears.

#### TC-P4.1-06: RBAC and delete cleanup for rules
- **Related phase/task (Req #):** Phase 4 / Task 4.1
- **Priority:** High
- **Preconditions:** QA-CPU-AVG firing; operator and auditor accounts.
- **Test steps:**
  1. Log in as **operator**; open **Rules**.
  2. Log in as **auditor**; open **Rules**.
  3. API test: `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $OPERATOR_TOKEN" -H "Content-Type: application/json" -d '{}' http://192.168.2.190:5010/api/rules`
  4. As **admin**, action menu on QA-CPU-AVG → **Delete** → confirm "Delete".
  5. Open **Governance → Audit**.
- **Expected result:** Operator and auditor see the list but no **New rule** button and no Actions column; API returns 403 for the operator. After admin delete: toast "Rule deleted – Its open alarms were cleared."; the rule's alarms disappear from Active; Audit shows create/update/delete entries for the rule.
- **Pass criteria:** Read-only for non-admin; delete clears alarms; audited.
- **Fail if:** Non-admin can mutate, alarms remain, or no audit entry.

### Task 4.2: Statistical (sigma) thresholds and evaluation parameters

#### TC-P4.2-01: Create a dynamic threshold profile
- **Related phase/task (Req #):** Phase 4 / Task 4.2 (RFP #7)
- **Priority:** High
- **Preconditions:** QA-LNX-01 with at least several hours of cpu_utilization data (hour-of-week baselines need more history; use Rolling for a quick test).
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Operations → Dynamic thresholds** (/baselines).
  3. Click **New profile** (modal title "New dynamic threshold").
  4. **Name** = `QA-CPU-SIGMA`, **Metric** = `cpu_utilization`, scope device QA-LNX-01, **Baseline** = Rolling, **Resolution** = 5 minutes, **Lookback (days)** = 1, **Evaluate every** = 1 min, **Polarity** = Above (rising), **Set at (σ)** = 3, **Reset at (σ)** = 2, **Severity** = warning, **Minimum samples** and **Minimum σ** left default.
  5. Click **Create**.
- **Expected result:** Toast "Profile created – Baselines are (re)built on the next evaluation." Row shows Metric, Applies to, "Rolling · 5m · 1 d / every 1 min", "↑ 3σ / 2σ", severity badge.
- **Pass criteria:** All parameters persist and display correctly after page reload.
- **Fail if:** Values lost, or profile not listed.

#### TC-P4.2-02: Validation of sigma parameters
- **Related phase/task (Req #):** Phase 4 / Task 4.2
- **Priority:** High
- **Preconditions:** admin.
- **Test steps:**
  1. **New profile**; leave **Name** empty and click **Create**.
  2. Fill name and metric; set **Set at (σ)** = 2 and **Reset at (σ)** = 3; **Create**.
  3. Set **Set at (σ)** = 11 (max 10) and 0 (min 0.1); try **Lookback (days)** = 0 and 91.
  4. Scope type = group without selecting a group; **Create**.
- **Expected result:** Errors: "Name and metric are required."; "The reset point must be at or inside the set point (reset σ ≤ set σ)."; out-of-range values rejected (browser limit or API 422); "Choose the group."
- **Pass criteria:** Invalid input never saved.
- **Fail if:** Any invalid profile is stored.

#### TC-P4.2-03: Baseline series, recompute and sigma breach alarm
- **Related phase/task (Req #):** Phase 4 / Task 4.2
- **Priority:** High
- **Preconditions:** TC-P4.2-01 profile; ability to generate CPU load on QA-LNX-01 (e.g. `stress-ng --cpu 0 --timeout 600s` on the lab host).
- **Test steps:**
  1. As **admin**, open **Dynamic thresholds**; click the profile row.
  2. In the panel "QA-CPU-SIGMA — series now (<slot>)" click **Recompute**.
  3. Note Mean, σ, z columns for QA-LNX-01 cpu_utilization.
  4. Start CPU load on QA-LNX-01; wait at least 2 poll cycles plus one evaluation interval (about 5 min).
  5. Click **Recompute** or reload; check **Alerts → Active**.
  6. Stop the load; wait 2 poll cycles + 1 evaluation.
- **Expected result:** Toast "Baselines rebuilt" with series count. The series table shows Value/Mean/σ/z. When z exceeds 3 an alarm with source "Dynamic threshold" is raised; once z falls to 2σ or below (reset) it clears.
- **Pass criteria:** Raised at set point, cleared at reset point (hysteresis).
- **Fail if:** Alarm not raised above 3σ, or clears above the reset point.

#### TC-P4.2-04: Baseline band drawn on device charts
- **Related phase/task (Req #):** Phase 4 / Task 4.2
- **Priority:** Medium
- **Preconditions:** Profile for cpu_utilization with built baselines on QA-LNX-01.
- **Test steps:**
  1. Open **Inventory** and click the IP of QA-LNX-01 (/inventory/{id}).
  2. Scroll to the CPU chart and choose a time range of 24 hours.
- **Expected result:** CPU chart shows a shaded band and caption text "baseline ±3σ (QA-CPU-SIGMA)".
- **Pass criteria:** Band and caption visible and consistent with the profile.
- **Fail if:** No band although baselines exist.

#### TC-P4.2-05: Edit/delete profile, RBAC
- **Related phase/task (Req #):** Phase 4 / Task 4.2
- **Priority:** Medium
- **Preconditions:** Profile firing or having baselines; operator/auditor accounts.
- **Test steps:**
  1. As **operator**, open **Dynamic thresholds**.
  2. API test: `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $OPERATOR_TOKEN" -H "Content-Type: application/json" -d '{}' http://192.168.2.190:5010/api/baselines`
  3. As **admin**, Actions → **Edit**, change **Polarity** to Either side, **Save**; the row shows ↕.
  4. Actions → **Delete** → confirm.
- **Expected result:** Operator: no New profile button/Actions; API 403. Admin edit toast "Profile saved". Delete toast "Profile deleted – Its baselines and open alarms are gone."; audit entries exist.
- **Pass criteria:** Admin-only mutation; cleanup complete.
- **Fail if:** Non-admin mutation succeeds or open alarms remain after delete.

### Task 4.3: Event ingestion and classification

#### TC-P4.3-01: Create a pushed event source and capture API key once
- **Related phase/task (Req #):** Phase 4 / Task 4.3 (RFP #15)
- **Priority:** High
- **Preconditions:** admin.
- **Test steps:**
  1. Log in as **admin**; open **Operations → Event sources**.
  2. Tab **Sources** → **New source**.
  3. **Name** = `QA-PUSH`, **Kind** = "Pushed to us (REST, API key)", **Default category** = "Guess from the message", **Enabled** on; click **Create**.
  4. In modal "API key for “QA-PUSH”" read the notice "Shown once. Only its hash is stored…", click **Copy** and **Copy example**, then **I have saved it**.
  5. Reopen the Actions menu and look for the key.
- **Expected result:** Toast "Source created"; key shown only once; the list shows `<prefix>…` only; Kind tag "Pushed". Editing the source shows **Kind** disabled.
- **Pass criteria:** Full key never retrievable again.
- **Fail if:** Key shown again in UI or API (`GET /api/events/sources`).

#### TC-P4.3-02: REST ingest, authentication and limits (API test)
- **Related phase/task (Req #):** Phase 4 / Task 4.3 (RFP #15)
- **Priority:** High
- **Preconditions:** `$KEY` from TC-P4.3-01.
- **Test steps:**
  1. `curl -s -X POST http://192.168.2.190:5010/api/events/ingest -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"message":"QA Service down","severity":"major","host":"QA-LNX-01"}'`
  2. Same with `-H "Authorization: Bearer $KEY"` and body `{"events":[{"message":"QA a"},{"message":"QA b"}]}`.
  3. Same without a key header; then with `X-API-Key: wrong`.
  4. Disable the source (Edit → Enabled off) and repeat step 1.
  5. Send a JSON list of 501 events (e.g. generated with `python3 -c 'import json;print(json.dumps([{"message":f"m{i}"} for i in range(501)]))' > /tmp/big.json` and `-d @/tmp/big.json`).
  6. Re-enable the source; resend the identical step 1 payload twice.
- **Expected result:** 1 and 2: HTTP 200 with `{"source":"QA-PUSH", ...counts}`. 3: 401 "API key required" / "Invalid API key". 4: 403 "This event source is disabled". 5: 413 "At most 500 events per request". 6: second send counts as a duplicate (no second alarm).
- **Pass criteria:** Codes and messages as listed.
- **Fail if:** Unauthenticated request accepted, or limit not enforced.

#### TC-P4.3-03: Events tab on Alerts with category filters
- **Related phase/task (Req #):** Phase 4 / Task 4.3
- **Priority:** High
- **Preconditions:** Events from TC-P4.3-02 present.
- **Test steps:**
  1. Open **Operations → Alerts** and click tab **Events**.
  2. Use the category chip group (performance, capacity, availability, security, configuration, information, other), the **Severity** dropdown ("Any severity"), **Outcome** ("Raised alarm / Cleared alarm / Recorded only") and **Source** dropdown; type in **Search events…**.
  3. Click the expand arrow on a row ("Show payload").
- **Expected result:** Table columns Severity, Category, Source, Device / host, Message, Outcome, Received (IST). Filters narrow the list; chip counts shown; payload expands. Event history persists after the alarm is cleared. The same events appear under Active as "Third-party event" source.
- **Pass criteria:** Filters work and event history is separate from active alarms.
- **Fail if:** Event missing, filter ignored, or history vanishes when the alarm clears.

#### TC-P4.3-04: Classification rules: drop noise, set severity and category
- **Related phase/task (Req #):** Phase 4 / Task 4.3 (RFP #15, #11 automatic handling)
- **Priority:** High
- **Preconditions:** QA-PUSH source and key.
- **Test steps:**
  1. **Event sources → Classification** tab → **New rule**.
  2. Rule 1: **Name** `QA-drop-noise`, **Priority** 10, **Source** QA-PUSH, **Message pattern (RE2)** `heartbeat`, **Then** = "Drop (noise)", **Create**.
  3. Rule 2: **Name** `QA-sec`, **Priority** 20, **Message pattern (RE2)** `login failed`, **Then** = "Raise an alarm", **Set severity** = critical, **Set category** = security, **Create**.
  4. Send via curl: `{"message":"heartbeat ok"}` and `{"message":"login failed for admin","severity":"info"}`.
  5. Open **Alerts → Events**.
  6. Try invalid regex `(` in **Message pattern (RE2)** and Create.
- **Expected result:** Heartbeat is dropped (no event row or alarm, or Outcome indicates drop per implementation); "login failed" event appears severity critical, category security, Outcome "Raised alarm". Invalid regex is rejected with an error in the modal.
- **Pass criteria:** Priority order honored; set values applied.
- **Fail if:** Noise raised an alarm, or severity/category not overridden.

#### TC-P4.3-05: Polled source with JSONPath mapping and Test mapping tool
- **Related phase/task (Req #):** Phase 4 / Task 4.3 (RFP #15)
- **Priority:** Medium
- **Preconditions:** A lab JSON endpoint <QA_EVENT_API_URL> (e.g. a local static file server returning `{"result":[{"msg":"QA polled","sev":"high","host":"QA-LNX-01","id":"1"}]}`); never a real third-party service.
- **Test steps:**
  1. **Event sources → Test mapping** tab: paste the sample JSON in **Sample JSON**, **Items path** = `$.result[*]`, **Mapping (JSON)** = `{"message":"$.msg","severity":"$.sev","host":"$.host","external_id":"$.id"}`, click **Test**.
  2. **Sources → New source**: **Kind** = "Polled from a third-party API", **URL** = <QA_EVENT_API_URL>, **Authentication** = None, **Poll every** = 30 s, **Items path** and mapping as above, **Create**.
  3. Actions → **Poll now**.
  4. Create another polled source with URL `ftp://x`; also one with Authentication = Bearer token and a **Secret**.
- **Expected result:** Test shows mapped rows (Message, Severity, Category, Then, Status, Device, Fingerprint). Poll now toast "Polled — 1 received · N alarms · 0 already known"; second Poll now shows 1 already known. `ftp://x` rejected with "A polled source needs an http:// or https:// URL." Secret is stored and not shown again (edit shows "Remove the stored secret" switch).
- **Pass criteria:** Mapping works; dedupe works; secret never displayed.
- **Fail if:** Poll fails with correct config, duplicates re-alarm, or secret visible.

#### TC-P4.3-06: Event source RBAC and rotate key
- **Related phase/task (Req #):** Phase 4 / Task 4.3
- **Priority:** Medium
- **Preconditions:** QA-PUSH exists; operator/auditor accounts.
- **Test steps:**
  1. As **admin**, Actions on QA-PUSH → **Rotate API key**; copy new key.
  2. Send an ingest request with the old key, then with the new key.
  3. Log in as **operator**; confirm **Event sources** is not in the sidebar, then type `http://192.168.2.190:5000/event-sources` in the address bar (expected: redirected to the Dashboard `/`).
  4. API test: `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $OPERATOR_TOKEN" -H "Content-Type: application/json" -d '{"name":"x","kind":"push"}' http://192.168.2.190:5010/api/events/sources`
  5. As operator: `GET /api/events` (history).
- **Expected result:** Old key 401, new key 200. Event sources menu item hidden for non-admins; source create returns 403; operator can read events history (200).
- **Pass criteria:** Admin-only config; read access for operators/auditors; rotation immediate.
- **Fail if:** Old key still works or operator can create a source.

### Task 4.4: Event workflow: deadlines, team assignment, stakeholder rules

#### TC-P4.4-01: Create team with members
- **Related phase/task (Req #):** Phase 4 / Task 4.4 (RFP #16)
- **Priority:** High
- **Preconditions:** admin, plus operator user `qa_operator`.
- **Test steps:**
  1. As **admin**, open **Operations → Alarm workflow**.
  2. Tab **Teams** → **New team**.
  3. **Name** = `QA-NOC`, **Description** any; in **Members** choose "Add a person…" = qa_operator, click **Add**, set Role = Lead; **Create**.
  4. Try to create a second team with an empty name.
- **Expected result:** Toast "Team created"; row shows Team, Members, Open alarms. Empty name error "Give the team a name."
- **Pass criteria:** Team persists with member roles.
- **Fail if:** Members lost on reload.

#### TC-P4.4-02: Assignment rule auto-assigns a new alarm
- **Related phase/task (Req #):** Phase 4 / Task 4.4 (RFP #16, #11 designated person)
- **Priority:** High
- **Preconditions:** TC-P4.4-01; ability to raise a fresh alarm (curl ingest from TC-P4.3 with severity critical, or a threshold breach).
- **Test steps:**
  1. **Alarm workflow → Assignment rules** → **New rule**.
  2. **Name** `QA-assign-crit`, **Priority** 1, **Severities** chip = critical, **Sources** none, **Team** = QA-NOC, **Set impact** = high; **Save**. (Try Save with neither Team nor Person: error "Choose a team or a person.")
  3. Send a critical event via ingest with a unique message.
  4. Open **Alerts → Active**; look at the new alarm; filter **Assignee** = Unassigned vs Anyone.
- **Expected result:** New alarm shows Team QA-NOC, Impact "high", Lifecycle "assigned"; a non-matching (warning) alarm stays unassigned.
- **Pass criteria:** Only matching alarms assigned.
- **Fail if:** Alarm not enriched, or non-matching alarms assigned.

#### TC-P4.4-03: Deadlines grid, due time and overdue flag
- **Related phase/task (Req #):** Phase 4 / Task 4.4 (RFP #16)
- **Priority:** High
- **Preconditions:** admin.
- **Test steps:**
  1. **Alarm workflow → Deadlines**; the grid has rows per severity (critical, major, minor, warning) and columns Impact high/medium/low with response and resolution minutes.
  2. Fill only a response box in one cell and click **Save deadlines**; then set resolution < response (e.g. response 5, resolution 2); then valid values for critical/high: response 1, resolution 2 (minutes).
  3. Raise a new critical/high alarm (as TC-P4.4-02).
  4. Wait 3 minutes without acknowledging; open **Alerts → Active**; tick **Overdue**.
- **Expected result:** Errors "Every cell needs both times" and "Resolution must be at least response". Valid save toast "Deadlines saved – They apply to new alarms." Alarm shows "due …" text; after 1 min a "Response overdue" tag, after 2 min "Overdue"; appears in the Overdue filter.
- **Pass criteria:** Flags appear at the configured times.
- **Fail if:** No flag, or old alarms retroactively changed.

#### TC-P4.4-04: Alarm lifecycle actions and notes
- **Related phase/task (Req #):** Phase 4 / Task 4.4 (RFP #16)
- **Priority:** High
- **Preconditions:** An open alarm; operator account.
- **Test steps:**
  1. As **operator**, **Alerts → Active**, open the row Actions menu.
  2. Choose **Take**; then **Acknowledge**; then **Assign…** (Team QA-NOC, Person qa_operator, Note optional) → submit; then **Set impact…** = Low; then **Add note…** with empty text, then with "QA note".
  3. Check the alarm's activity history — API test (no UI timeline found): `curl -H "Authorization: Bearer $TOKEN" http://192.168.2.190:5010/api/alerts/<ID>/activity`
  4. Use **Lifecycle** filter (New / Acknowledged / Assigned).
  5. Choose **Clear**.
- **Expected result:** Toasts "Alarm taken — it is assigned to you", "Alarm acknowledged — it is yours", "Alarm assigned", "Impact changed – Deadlines moved to match.", "Note added". Empty note: "Write a note." Lifecycle column follows new → acknowledged → assigned; due time recalculated on impact change. Entries are audited.
- **Pass criteria:** Every transition recorded with user and time.
- **Fail if:** Impact change leaves old due time, or notes missing.

#### TC-P4.4-05: Stakeholder rule records who should be told
- **Related phase/task (Req #):** Phase 4 / Task 4.4 (RFP #16, #11)
- **Priority:** Medium
- **Preconditions:** QA-NOC team.
- **Test steps:**
  1. **Alarm workflow → Stakeholders** → **New rule** (modal "New stakeholder rule").
  2. **Name** `QA-stake`, **Record on** chips = raised, overdue; **Team** = QA-NOC; **Save**.
  3. Raise a matching alarm.
  4. Verify the record via `GET /api/alerts/<ID>/activity` (API test) or in the notifications policy with "Also the alarm’s assigned person or team".
- **Expected result:** Table column "Should be told" lists QA-NOC; activity shows stakeholder entries on raise and overdue. No message is delivered by this task (delivery is Task 5.1).
- **Pass criteria:** Records created for selected events only.
- **Fail if:** No record, or recorded for unselected events.

#### TC-P4.4-06: Workflow RBAC and team deletion
- **Related phase/task (Req #):** Phase 4 / Task 4.4
- **Priority:** Medium
- **Preconditions:** operator, auditor accounts.
- **Test steps:**
  1. As **operator** confirm **Alarm workflow** is not in the sidebar.
  2. API test as operator: `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $OPERATOR_TOKEN" -H "Content-Type: application/json" -d '{"name":"x"}' http://192.168.2.190:5010/api/teams`
  3. As **auditor** open **Alerts → Active**, open row actions.
  4. As **admin**, Actions on QA-NOC → **Delete** → confirm.
- **Expected result:** Team creation returns 403 for operator. Auditor sees no Take/Assign/Note/Acknowledge/Clear actions. Delete shows "Team deleted"; alarms formerly assigned to it lose the team (verify in Alerts). Audit shows team events.
- **Pass criteria:** Admin-only config; auditor read-only.
- **Fail if:** Auditor can change an alarm.

## 5.5 Phase 5: Notification delivery and operator tools

### Task 5.1: Notification dispatcher (non-email channels) with time-of-day routing

Preconditions common to this task: the `notifier` container (`nms_v3_notifier`) is running; a lab webhook listener at <QA_WEBHOOK_URL> (e.g. `python3 -m http.server`-style listener that logs POST bodies on the lab network); lab SNMP trap receiver <QA_TRAP_HOST> (e.g. `snmptrapd -f -Lo`) if SNMP trap is tested.

#### TC-P5.1-01: Webhook channel create and "Send a test"
- **Related phase/task (Req #):** Phase 5 / Task 5.1 (RFP #14, #22)
- **Priority:** High
- **Preconditions:** admin; listener running.
- **Test steps:**
  1. Log in as **admin**; open **Operations → Notifications**; tab **Channels** → **New channel**.
  2. **Name** `QA-webhook`, **Kind** = XML or JSON webhook (the kind dropdown label), **URL** = <QA_WEBHOOK_URL>, **Method** POST, **Format** JSON, edit **Body template** using the variables listed under "Template variables", **Timeout (s)** = 5; **Create**.
  3. Actions → **Send a test**.
  4. Edit the channel: **Format** = XML; send a test again.
  5. Edit: set URL to an unreachable `http://192.0.2.10:9/` and **Send a test**.
- **Expected result:** Toast "Channel created". Test modal "Test: QA-webhook" shows success and the listener receives a JSON body then an XML body. The unreachable URL shows a failure reason in the modal (timeout/refused) within the timeout. Kind cannot be changed on edit.
- **Pass criteria:** Template renders; failures reported without crashing.
- **Fail if:** Test claims success when nothing arrived, or hangs beyond the timeout.

#### TC-P5.1-02: Email and SMS are reserved, not implemented
- **Related phase/task (Req #):** Phase 5 / Task 5.1 (RFP #14, #22)
- **Priority:** Medium
- **Preconditions:** admin.
- **Test steps:**
  1. **Notifications → Channels → New channel**; open the **Kind** dropdown.
- **Expected result:** Kinds for pop-up, audio, script, SNMP trap, webhook are selectable; `email` and `sms` entries (if listed) are disabled with " — reserved: not implemented".
- **Pass criteria:** No usable email/SMS channel.
- **Fail if:** Email or SMS can be created.

#### TC-P5.1-03: Policy with time windows routes to the correct channel
- **Related phase/task (Req #):** Phase 5 / Task 5.1 (time-of-day routing)
- **Priority:** High
- **Preconditions:** Two webhook channels `QA-hook-day` and `QA-hook-night` with distinct paths on the listener; one lab alarm source (critical ingest from TC-P4.3-02).
- **Test steps:**
  1. **Notifications → Policies** (the **New policy** button is disabled until a channel exists) → **New policy**.
  2. **Name** `QA-day`, **Priority** 1, **Severities** = critical, **Notify on** = raised, **People** = qa_operator.
  3. In **When (IST)** click **Add time window**; set days Mon-Sun, **From (HH:MM)** = current IST time minus 10 min, **Until (HH:MM)** = current time plus 20 min. Step 1 channel = QA-hook-day. **Save**.
  4. Create policy `QA-night` with a window covering the opposite times (outside now), channel QA-hook-night.
  5. Send a critical event via ingest.
  6. Open the **Delivery log** tab and select Period "Last hour".
  7. Edit QA-day so its window is in the past, send another critical event.
- **Expected result:** First event hits QA-hook-day only (listener) and the log shows status "sent" for policy QA-day; nothing for QA-night. After step 7 the day channel is not used (log shows no delivery / "skipped" depending on policy match).
- **Pass criteria:** Routing follows IST time window.
- **Fail if:** Both channels fire, or the window is evaluated in a different timezone.

#### TC-P5.1-04: Escalation steps and stop-on-acknowledge
- **Related phase/task (Req #):** Phase 5 / Task 5.1
- **Priority:** High
- **Preconditions:** Webhook channels A and B.
- **Test steps:**
  1. **New policy** `QA-esc`; Step 1 = channel A, Delay 0; click **Add escalation step**: Delay = 2 minutes, **Stop when** = acknowledged, Channels = B.
  2. Raise a matching alarm; do not acknowledge; wait 3 minutes.
  3. Raise a second matching alarm; acknowledge it (Alerts → Acknowledge) within 1 minute; wait 3 minutes.
  4. Check **Delivery log** (columns When, Policy, Channel, Event, Alarm, Status, Tries, Detail), filtered by **Alarm #**.
- **Expected result:** Alarm 1: A at once and B after ~2 min. Alarm 2: A only; B never sent because it was acknowledged. Maximum 10 steps (button disabled at 10).
- **Pass criteria:** Escalation fires only for unacknowledged alarms.
- **Fail if:** B sent for the acknowledged alarm, or step delay ignored.

#### TC-P5.1-05: Throttle and max-per-hour
- **Related phase/task (Req #):** Phase 5 / Task 5.1
- **Priority:** Medium
- **Preconditions:** Webhook channel and policy.
- **Test steps:**
  1. Edit policy: **Throttle (minutes)** = 5, **Max alarms per hour** = 2; **Save**.
  2. Send the same event class three times quickly (distinct messages, same device) and a fourth distinct alarm.
  3. Open **Delivery log**; use **Status** filter = throttled.
- **Expected result:** Deliveries beyond the throttle/hour cap are logged as "throttled" and nothing is posted to the listener for them.
- **Pass criteria:** Log and listener agree.
- **Fail if:** More than allowed deliveries reach the listener.

#### TC-P5.1-06: Script channel runs only allow-listed scripts
- **Related phase/task (Req #):** Phase 5 / Task 5.1
- **Priority:** High
- **Preconditions:** Server admin places an executable `qa_notify.sh` (writes `$@` to a file) in the notify script directory (`NOTIFY_SCRIPT_DIR`, default `/app/storage/notify_scripts`, in the notifier container); Backend test: no path traversal.
- **Test steps:**
  1. **New channel** Kind = script (run a batch file or script). Before adding the file, note the warning "No allow-listed scripts…".
  2. After adding the file, choose **Script** = qa_notify.sh, **Timeout (s)** = 5, **Add argument** `{message}` and `{device}` style values from the template hint.
  3. **Send a test**.
  4. API test: `curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"name":"evil","kind":"script","config":{"script":"../../bin/sh","args":[]}}' http://192.168.2.190:5010/api/notifications/channels`
  5. Make the script `sleep 30` and test again.
- **Expected result:** Script runs with arguments filled in; output file shows them. Traversal path rejected (4xx). The long script is killed at the timeout and reported as failed/timeout.
- **Pass criteria:** Only listed scripts run; timeout enforced.
- **Fail if:** Arbitrary path executes, or the script runs past timeout.

#### TC-P5.1-07: SNMP v2c trap forwarding
- **Related phase/task (Req #):** Phase 5 / Task 5.1
- **Priority:** Medium
- **Preconditions:** `snmptrapd` on <QA_TRAP_HOST> UDP 162 with community `qa-comm`.
- **Test steps:**
  1. **New channel** Kind = SNMP trap; **Trap receiver** = <QA_TRAP_HOST>, **Port** = 162, secret field (community) = `qa-comm`, **Enterprise OID** default; **Create**.
  2. **Send a test**.
  3. Try **Port** = 70000 and an empty **Trap receiver**.
- **Expected result:** snmptrapd logs a v2c trap with community qa-comm; the community is stored ("secret stored") and not displayed. Invalid port/host rejected.
- **Pass criteria:** Trap received.
- **Fail if:** No trap, or community visible in API response.

#### TC-P5.1-08: Pop-up and per-user audio alerts
- **Related phase/task (Req #):** Phase 5 / Task 5.1
- **Priority:** Medium
- **Preconditions:** Popup channel and policy with People = qa_operator; browser with audio.
- **Test steps:**
  1. As **admin** create a channel of the pop-up kind and a policy using it for critical alarms to qa_operator.
  2. Log in as **qa_operator** in a second browser; open any page; raise a critical alarm.
  3. In the pop-up ("Alarm notification") click **Acknowledge** (or **Acknowledge all**); the dialog also offers **Open alerts**.
  4. Open **Notifications → My alert sounds**: toggle a severity row, pick a **Sound**, move **Volume**, click **Preview**, tick **Mute all alert sounds**, click **Save**.
  5. Raise another alarm.
- **Expected result:** Pop-up persists until acknowledged and the alarm becomes acknowledged. Toast "Alert sounds saved". Sound plays per severity; with mute on, no sound but pop-up remains. Operators/auditors see only the "My alert sounds" tab.
- **Pass criteria:** Persistent pop-up and mutable sound per user.
- **Fail if:** Pop-up disappears on its own, or mute ignored.

#### TC-P5.1-09: Notification RBAC and audit
- **Related phase/task (Req #):** Phase 5 / Task 5.1
- **Priority:** Medium
- **Preconditions:** operator, auditor accounts.
- **Test steps:**
  1. Log in as **operator** and open **Notifications**.
  2. API test: `curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $OPERATOR_TOKEN" http://192.168.2.190:5010/api/notifications/channels` and the same for POST `/api/notifications/policies`.
  3. As **admin**, delete a channel in use by a policy (Actions → Delete).
  4. Check **Governance → Audit**.
- **Expected result:** Operator sees only "My alert sounds"; channel/policy endpoints deny (403). Deletion succeeds or is blocked with a clear message; "Used by" column lists policies. Audit records channel/policy create/edit/delete.
- **Pass criteria:** Config admin-only; secrets not in audit details.
- **Fail if:** Secret/community value appears in the audit log or API.

### Task 5.2: Diagnostics and syslog triage tools

#### TC-P5.2-01: Telnet console beside SSH
- **Related phase/task (Req #):** Phase 5 / Task 5.2 (RFP #26)
- **Priority:** High
- **Preconditions:** A lab host with telnetd on port 23 (<LAB_TELNET_IP>) added to Inventory; admin/operator; auditor account.
- **Test steps:**
  1. Open **Inventory** → click the device IP → tab **SSH console**.
  2. In the connect form choose protocol radio **Telnet**; read the warning "Telnet is unencrypted…".
  3. Check the **Port** placeholder (23) and leave **Username** empty; click **Connect**; log in at the device prompt; run `whoami`.
  4. Switch the radio back to **SSH** (placeholder port 22) and connect to QA-LNX-01 with valid credentials.
  5. Log in as **auditor** and try the console; try API/WS directly if known.
  6. As admin, check **Governance → Audit** for the sessions.
- **Expected result:** Telnet shell works interactively; SSH unaffected. Auditor cannot open a console (same role check as SSH). Both sessions are audited (protocol noted).
- **Pass criteria:** Telnet usable with plain-text warning shown; role checks equal SSH.
- **Fail if:** Auditor can connect, or session not audited.

#### TC-P5.2-02: SNMP walk / bulk walk with row cap
- **Related phase/task (Req #):** Phase 5 / Task 5.2 (RFP #27)
- **Priority:** High
- **Preconditions:** QA-LNX-01 (or a lab SNMP device) with SNMP enabled and community known.
- **Test steps:**
  1. Open **Network → MIB Browser**; choose the target device and community; select a node in the tree.
  2. In the **Walk** card, set **Subtree OID** = `1.3.6.1.2.1.2.2`, **Method** = "GETBULK (fast)", **Row limit** = 50; click **Walk**.
  3. Use **Filter rows** and **CSV**.
  4. Repeat with **Method** = GETNEXT and **Row limit** = 5; click **Stop** during a long walk (OID `1.3.6.1.2.1`).
  5. Enter an invalid OID like `abc` (Walk is disabled) and a OID on an unreachable device (192.0.2.10).
  6. API test: `curl -s -H "Authorization: Bearer $TOKEN" "http://192.168.2.190:5010/api/snmp/walk?ip=<LAB_LINUX_IP>&oid=1.3.6.1.2.1.2.2&max_rows=20001"`.
- **Expected result:** Rows stream in (OID, Type, Value) and stop at the row limit with a summary showing the cap reached; Stop aborts; CSV downloads. Invalid OID cannot start. Unreachable target shows an error callout. `max_rows` above 10000 is rejected with 422.
- **Pass criteria:** Cap and stop honored.
- **Fail if:** Output exceeds the cap or UI hangs.

#### TC-P5.2-03: Continuous reachability monitor
- **Related phase/task (Req #):** Phase 5 / Task 5.2 (RFP #39)
- **Priority:** High
- **Preconditions:** QA-LNX-01 reachable and shell access to block ICMP (`iptables -A INPUT -p icmp -j DROP`) for loss testing, restored afterwards.
- **Test steps:**
  1. **Inventory** → QA-LNX-01 → click **Monitor reachability** (modal "Reachability monitor <IP>").
  2. Set **Interval (s)** = 1, **Duration (s)** = 30; click **Start**.
  3. Watch stats Sent, Received, Loss %, Min/Avg/Max RTT, Jitter.
  4. Midway, block ICMP on the target for ~10 s then restore.
  5. Click **Stop**, then **Export CSV**.
  6. Repeat with interval 0.4 and duration 4 (below the min 0.5 and 5), and 60.5 / 3601.
  7. Close the modal while running.
- **Expected result:** Counters update live; loss rises during the block and RTT/jitter values show. CSV contains the samples. Out-of-range values are blocked (min 0.5/max 60 s, 5-3600 s). Closing the modal stops the stream (the backend monitor releases; verify by starting again).
- **Pass criteria:** Live stats, loss detected, CSV export.
- **Fail if:** Stats frozen, or monitor keeps pinging after close.

#### TC-P5.2-04: Ping and traceroute streaming
- **Related phase/task (Req #):** Phase 5 / Task 5.2 (RFP #39)
- **Priority:** Medium
- **Preconditions:** QA-LNX-01 is placed on the **Network map** tab of **Network → Topology**.
- **Test steps:**
  1. Open **Network → Topology**, tab **Network map**, and click the QA-LNX-01 node to open its side panel.
  2. Click **Ping device**.
  3. The "Ping <IP>" window streams output; click **Run again**, **Copy**, **Close**.
  4. Close it and click **Trace route** in the same panel.
  5. API test: `curl -N -H "Authorization: Bearer $TOKEN" http://192.168.2.190:5010/api/devices/<ID>/diagnostics/ping` and with `/diagnostics/bogus`.
- **Expected result:** Output streams line by line; Copy shows toast "Copied". Unknown tool returns 404/422. Tools respect group restrictions (a user restricted away from the device gets 403/404).
- **Pass criteria:** Streaming output visible before completion.
- **Fail if:** Output only appears at the end, or unknown tool executes something.

#### TC-P5.2-05: Syslog filters: facility, app name, message ID, OS type
- **Related phase/task (Req #):** Phase 5 / Task 5.2 (RFP #39)
- **Priority:** High
- **Preconditions:** Send test syslogs from a lab host: `logger -n 192.168.2.190 -P 514 -t sshd -p auth.warning "QA test message auth"`, `logger -n 192.168.2.190 -P 514 -t cron -p cron.info "QA test message cron"`, and an RFC 5424 message with MSGID if available (`logger -n 192.168.2.190 -P 514 --rfc5424 -t QA-APP --msgid QA-MSG-1 "QA rfc5424"`). The sender must be a monitored device IP.
- **Test steps:**
  1. Open **Operations → Logs**.
  2. Set **Time range** = Last 1 hour and **Search** (Keyword "QA test message").
  3. Use **Facility (none = all)** chip auth (or authpriv), then cron.
  4. Type `sshd` in **App name**, then `QA-MSG-1` in **Message ID**; use the facet suggestions.
  5. Pick a chip in **Device OS type (none = all)** matching QA-LNX-01.
  6. Select **Severity** chips; click **Reset**.
  7. Click **CSV**; check the columns.
- **Expected result:** Table columns Timestamp, Device, Severity, Facility, App, Message ID, Message. Each filter narrows the rows accordingly and combinations AND together; Reset restores all rows. CSV has columns including App and Message ID.
- **Pass criteria:** New columns populated from tag/APP-NAME/MSGID and filters work.
- **Fail if:** App/MSGID blank for messages that contain them, or filter returns unrelated rows.

#### TC-P5.2-06: Saved syslog filters (private and shared)
- **Related phase/task (Req #):** Phase 5 / Task 5.2
- **Priority:** Medium
- **Preconditions:** TC-P5.2-05 messages; operator and admin accounts.
- **Test steps:**
  1. As **operator**, set App name = `sshd` and click **Save as…**; modal "Save filter": **Name** = `QA-sshd`, leave sharing off; **Save**.
  2. Reload **Logs**; choose "QA-sshd" from **Saved filters…**.
  3. Change a filter and click **Update**; confirm.
  4. Save another filter `QA-shared` with **Share with everyone who can read logs** on.
  5. As **admin** open **Logs → Saved filters** list; as another user check visibility of both.
  6. Click the delete icon ("Delete saved filter") and confirm "Delete".
- **Expected result:** Saved filter restores all criteria. Private filter is not visible to others; shared appears as "QA-shared (shared) · owner". Only owner (or per API rule) can update/delete. Toasts "Filter saved", "Filter deleted".
- **Pass criteria:** Persistence and visibility rules hold.
- **Fail if:** Private filter visible to others, or duplicate names unhandled with an unclear error.

#### TC-P5.2-07: Syslog access scope by group (RBAC)
- **Related phase/task (Req #):** Phase 5 / Task 5.2
- **Priority:** Medium
- **Preconditions:** A group-restricted user with access only to a group not containing QA-LNX-01.
- **Test steps:**
  1. Log in as the restricted user; open **Logs**; search "QA test message".
  2. API test: `curl -s -H "Authorization: Bearer $RESTRICTED_TOKEN" "http://192.168.2.190:5010/api/syslogs?app_name=sshd&limit=1001"`.
- **Expected result:** No messages from out-of-scope devices are shown; `limit` above 1000 returns 422.
- **Pass criteria:** Group scoping applies to the new filters.
- **Fail if:** Out-of-scope device logs are visible.

## 5.6 Phase 6: Discovery

Test data: lab Linux "QA-LNX-01" <LAB_LINUX_IP> (snmpd, community "qa-public"), lab Windows "QA-WIN-01" <LAB_WIN_IP> (WinRM 5985), lab subnet <LAB_SUBNET>/28, unreachable 192.0.2.10. URL http://192.168.2.190:5000, API http://192.168.2.190:5010/api. Menu path to Discovery and Topology is not verified in this document; use the left navigation or go directly to the page URL.

### Task 6.1: Discovery inputs and protocol/service detection

#### TC-P6.1-01: Scan a single IP with "Detect services and protocols" (happy path)
- **Related phase/task (Req #):** Phase 6 / Task 6.1 (RFP #1, #4)
- **Priority:** High
- **Preconditions:** QA-LNX-01 already exists in Inventory as a device. Admin account available.
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Discovery**. In **Scan configuration**, under **Scan by**, choose **Single IP**.
  3. Enter `<LAB_LINUX_IP>` in the field with placeholder `192.168.1.10`.
  4. Tick **Detect services and protocols**.
  5. Click **Run active scan**.
  6. When the scan completes, look at the results table.
  7. Open **Inventory**, open QA-LNX-01, click the **Services** tab.
- **Expected result:** Progress card shows "Detecting services on ..." then a "Discovery complete" toast. The results table has a **Services** column listing SSH (and any other open service such as HTTP/SNMPv3). QA-LNX-01 **Services** tab (heading "Protocols and services") shows rows with columns Service, Port, Banner, Detail, First seen, Last seen, and a **Roles:** line.
- **Pass criteria:** Services shown in the scan results match the Services tab; SSH port 22 appears with a banner.
- **Fail if:** No Services column, the scan hangs, or the Services tab is empty although port 22 is open.

#### TC-P6.1-02: Service detection off by default and services not saved for unknown IPs
- **Related phase/task (Req #):** Phase 6 / Task 6.1 (RFP #4)
- **Priority:** Medium
- **Preconditions:** An IP that is up but NOT in Inventory (use another lab host). Admin account.
- **Test steps:**
  1. Log in as **admin**, open **Discovery**.
  2. Confirm **Detect services and protocols** is unticked by default. Scan the QA-LNX-01 IP with it unticked.
  3. Check results table for a Services column.
  4. Delete nothing; instead scan the not-yet-inventoried IP with the option ticked.
  5. After the scan, open **Inventory** and the new device's **Services** tab.
- **Expected result:** Step 3: no services/roles shown (column is hidden when no result carries services). Step 5: the host is added as a device by the scan (or, if still absent, no services exist for it) and the **Services** tab shows "No services recorded" until **Scan now** is used.
- **Pass criteria:** Option is opt-in; services are persisted only against an existing device record.
- **Fail if:** Services are recorded with the option off, or a server error appears.

#### TC-P6.1-03: Scan an unreachable address
- **Related phase/task (Req #):** Phase 6 / Task 6.1
- **Priority:** Medium
- **Preconditions:** Admin account.
- **Test steps:**
  1. Log in as **admin**, open **Discovery**, **Scan by** = **Single IP**, enter `192.0.2.10`, tick **Detect services and protocols**.
  2. Click **Run active scan**.
- **Expected result:** Scan finishes; summary card **No response** counts 1, **Hosts responding** 0; no services listed; address tracked as unknown.
- **Pass criteria:** No crash or indefinite spinner; scan completes within a reasonable time.
- **Fail if:** The scan never completes or an unreachable host is shown as responding.

#### TC-P6.1-04: Subnet and IP range scan with small lab target
- **Related phase/task (Req #):** Phase 6 / Task 6.1 (RFP #1)
- **Priority:** Medium
- **Preconditions:** Lab subnet <LAB_SUBNET>/28.
- **Test steps:**
  1. Log in as **admin**, open **Discovery**.
  2. **Scan by** = **Subnet**, enter `<LAB_SUBNET>/28` (placeholder `192.168.1.0/24`), click **Run active scan**.
  3. After completion, choose **IP range**, enter start and end addresses (placeholders `192.168.50.0` / `192.168.100.255`) covering 4-6 lab addresses, run again.
  4. While one scan is running, click **Stop scan** on a repeat run.
- **Expected result:** Results list one row per address; **Addresses scanned** equals the number scanned (16 for /28 including network/broadcast handling as implemented). **Stop scan** shows "Stopping…" then toast "Discovery stopped" and card title "Addresses checked".
- **Pass criteria:** Counts match the target size; stop works.
- **Fail if:** Count mismatch, scan cannot be stopped, or the page errors.

#### TC-P6.1-05: Invalid input validation
- **Related phase/task (Req #):** Phase 6 / Task 6.1
- **Priority:** Medium
- **Preconditions:** Admin account.
- **Test steps:**
  1. Log in as **admin**, open **Discovery**.
  2. **Single IP**: enter `999.1.1.1` and try **Run active scan**.
  3. **Subnet**: enter `10.0.0.0/8` (very large) and try to run.
  4. **IP range**: start above end.
  5. **CSV file**: no file chosen, try to run.
- **Expected result:** An inline danger message appears (or the button is disabled) for each case; large scans ask for confirmation before starting; no scan begins for invalid input.
- **Pass criteria:** Each invalid input is rejected with a readable message.
- **Fail if:** A scan starts for invalid input or a raw stack trace / 500 is shown.

#### TC-P6.1-06: CSV import without header (IP only)
- **Related phase/task (Req #):** Phase 6 / Task 6.1 (RFP #1)
- **Priority:** Medium
- **Preconditions:** File `ips.csv` containing: `<LAB_LINUX_IP>`, `<LAB_WIN_IP>`, a duplicate of the first, a blank line.
- **Test steps:**
  1. Log in as **admin**, open **Discovery**, **Scan by** = **CSV file**.
  2. Click the info icon (label "Show CSV format help") and read the format help ("One IP per line, no header").
  3. Choose `ips.csv`.
  4. Click **Run active scan**.
- **Expected result:** File name shown with address count "· 2 addresses" (duplicate removed, blank ignored); scan runs for 2 targets.
- **Pass criteria:** Count is 2; results contain exactly those two IPs.
- **Fail if:** Duplicates scanned twice or blank line causes an error.

#### TC-P6.1-07: CSV with header row mapped to custom fields (column mapper)
- **Related phase/task (Req #):** Phase 6 / Task 6.1 (RFP #1)
- **Priority:** High
- **Preconditions:** A custom field (e.g. `asset_tag`) is defined via **Network → Inventory → Custom fields** (admin, or unrestricted operator). QA-LNX-01 exists in inventory. File `hdr.csv`:
  `ip,location,asset_tag,owner` / `<LAB_LINUX_IP>,DC1 rack 4,A-1001,Network team`.
- **Test steps:**
  1. Log in as **admin**, open **Discovery**, **Scan by** = **CSV file**, choose `hdr.csv`.
  2. In the **Columns** section, confirm the mapper suggests IP address for `ip`, standard field for `location`, custom field for `asset_tag`; adjust `owner` to Ignore or a custom field if offered.
  3. Click **Run active scan**.
  4. Open **Inventory**, open QA-LNX-01.
- **Expected result:** Mapper presents each header; after scan the device shows location "DC1 rack 4" and the custom value A-1001 (custom fields section on the device and filterable/exportable in Inventory).
- **Pass criteria:** Values saved on the device; visible in Inventory.
- **Fail if:** Values dropped, wrong column mapped, or IP column not recognised.

#### TC-P6.1-08: CSV file validation (size, unreadable, no IPs)
- **Related phase/task (Req #):** Phase 6 / Task 6.1
- **Priority:** Low
- **Preconditions:** (a) a file over 2 MB; (b) a CSV with only invalid text lines; (c) a binary file renamed `.csv`.
- **Test steps:**
  1. Log in as **admin**, open **Discovery**, **CSV file**.
  2. Select each file in turn.
- **Expected result:** (a) rejected as too large; (b) message "Add at least one IP address to the CSV." or a per-line error listed in a red callout; (c) "The file could not be read. Try saving it as plain text CSV." Run button does not start a scan.
- **Pass criteria:** Clear message each time.
- **Fail if:** Silent failure or scan started.

#### TC-P6.1-09: Services tab and manual "Scan now" on Windows host
- **Related phase/task (Req #):** Phase 6 / Task 6.1 (RFP #4)
- **Priority:** High
- **Preconditions:** QA-WIN-01 exists in Inventory with WinRM 5985 reachable.
- **Test steps:**
  1. Log in as **admin**, open **Inventory**, open QA-WIN-01, click tab **Services**.
  2. Click **Scan now**.
  3. Review the rows.
- **Expected result:** Button shows loading; table gains rows for WinRM (port 5985) and typically RPC/WMI; **Roles:** list updates; **Last seen** is current.
- **Pass criteria:** WinRM 5985 listed after scan.
- **Fail if:** Scan errors or the known open port is missed.

#### TC-P6.1-10: RBAC on service scan and discovery
- **Related phase/task (Req #):** Phase 6 / Task 6.1
- **Priority:** High
- **Preconditions:** Users with roles operator, auditor, and a group-restricted user.
- **Test steps:**
  1. Log in as **operator**: open QA-LNX-01 **Services** tab; confirm **Scan now** is visible and works.
  2. Log in as **auditor**: open the same tab.
  3. Log in as auditor and try the Discovery page scan.
  4. Log in as the **group-restricted** user and try **Run active scan**.
  5. API test (auditor token): `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer <AUDITOR_TOKEN>" http://192.168.2.190:5010/api/devices/<ID>/services/scan`.
- **Expected result:** Operator can scan; auditor sees the table without **Scan now**; scan POST for auditor returns 403; restricted user is refused with a message (scans by restricted users are blocked server-side).
- **Pass criteria:** Roles enforced in UI and API.
- **Fail if:** Auditor or restricted user can trigger a scan.

#### TC-P6.1-11: Audit trail for discovery scan
- **Related phase/task (Req #):** Phase 6 / Task 6.1
- **Priority:** Low
- **Preconditions:** TC-P6.1-01 executed.
- **Test steps:**
  1. Log in as **admin**, open **Governance** then **Audit**.
  2. Filter for the time of the scan.
- **Expected result:** An entry exists for the discovery scan (and service scan) with actor admin and target.
- **Pass criteria:** Entry present with correct actor.
- **Fail if:** No audit record.

### Task 6.2: Continuous L2/L3 topology discovery

#### TC-P6.2-01: Run topology discovery now
- **Related phase/task (Req #):** Phase 6 / Task 6.2 (RFP #2, #29)
- **Priority:** High
- **Preconditions:** At least QA-LNX-01 and one more SNMP device in Inventory with SNMP polling working.
- **Test steps:**
  1. Log in as **admin**, open **Topology**, select the **Live discovery** tab.
  2. Click the primary discovery button in the toolbar (label shown while running is a spinner; confirm the exact idle text on screen).
  3. Wait for the green result text "N links (M new)".
- **Expected result:** A result summary appears and links/devices render in the graph; no red error text.
- **Pass criteria:** Run completes with a links count >= 0 and no error.
- **Fail if:** Red error text, endless spinner.

#### TC-P6.2-02: Schedule dialog - view and save settings
- **Related phase/task (Req #):** Phase 6 / Task 6.2
- **Priority:** High
- **Preconditions:** Admin account.
- **Test steps:**
  1. Log in as **admin**, open **Topology**, click **Schedule** (tooltip "Discovery schedule, age-out and map tiles").
  2. Dialog "Topology discovery" opens (description mentions LLDP, CDP, FDP, SONMP, MAC forwarding tables, ARP and routes).
  3. Tick **Run topology discovery automatically**, set **Every (minutes)** = 5, **Remove links not seen for (hours)** = 24, **Default minimum confidence (%)** = 50. Click **Save**.
  4. Reopen the dialog; also click **Run now** and review the stats line (devices walked, links, subnets, MAC entries, per-protocol counts).
  5. Wait ~6 minutes and reopen: check **Last run** / **Next run**.
- **Expected result:** Values persist after reopen; **Last run** updates after a scheduled run without any manual click; per-protocol counts show (LLDP/CDP/etc. as applicable).
- **Pass criteria:** Persistence and automatic run observed.
- **Fail if:** Values revert, no scheduled run occurs, or stats stay empty.

#### TC-P6.2-03: Schedule field validation
- **Related phase/task (Req #):** Phase 6 / Task 6.2
- **Priority:** Medium
- **Preconditions:** Admin account.
- **Test steps:**
  1. Open the **Schedule** dialog as **admin**.
  2. Enter **Every (minutes)** = 1 (min is 5), then 99999 (max 10080); **Remove links not seen for (hours)** = 0; **Default minimum confidence (%)** = 150. Click **Save** each time.
- **Expected result:** Out-of-range values are rejected (error shown or clamped) and not saved.
- **Pass criteria:** Reopen shows previous valid values.
- **Fail if:** Out-of-range values saved.

#### TC-P6.2-04: RBAC on the Schedule dialog
- **Related phase/task (Req #):** Phase 6 / Task 6.2
- **Priority:** High
- **Preconditions:** operator and auditor accounts.
- **Test steps:**
  1. Log in as **operator**, open **Topology**, **Schedule**.
  2. Log in as **auditor**, open the same dialog.
  3. API test: `curl -s -o /dev/null -w "%{http_code}" -X PUT -H "Authorization: Bearer <OPERATOR_TOKEN>" -H "Content-Type: application/json" -d '{"enabled":true,"interval_minutes":10}' http://192.168.2.190:5010/api/topology/settings`
- **Expected result:** Text "Only administrators can change these settings." shown, inputs disabled, **Save** hidden. Operator sees **Run now**; auditor does not. PUT by non-admin returns 403.
- **Pass criteria:** Only admin can change settings.
- **Fail if:** Non-admin can save.

#### TC-P6.2-05: Link legend and confidence/protocol display
- **Related phase/task (Req #):** Phase 6 / Task 6.2
- **Priority:** Medium
- **Preconditions:** TC-P6.2-01 completed with discovered links.
- **Test steps:**
  1. Open **Topology** > **Live discovery**.
  2. Locate the legend (link type and protocol) and hover/click a link.
- **Expected result:** Legend lists protocols (LLDP, CDP, etc.) with colours; link detail/tooltip shows protocol and confidence. Navigation to the confidence slider not verified.
- **Pass criteria:** Legend matches protocols seen in run stats.
- **Fail if:** Legend missing or colours do not match links.

#### TC-P6.2-06: Subnets tab - learned and manual subnets
- **Related phase/task (Req #):** Phase 6 / Task 6.2
- **Priority:** High
- **Preconditions:** TC-P6.2-01 completed; admin account.
- **Test steps:**
  1. Open **Topology** > **Subnets** tab.
  2. Type a CIDR fragment in the filter (aria-label "Filter subnets"). Expand a row ("Devices in <cidr>").
  3. As admin, use the pencil (Edit) and trash (Delete) buttons; add a subnet via the form with field **Subnet (CIDR)** using `198.51.100.0/24`; try an invalid value `abc`.
  4. Click the refresh icon ("Refresh subnets").
- **Expected result:** Learned subnets listed with device lists; empty state text "Subnets are learned from interface addresses and routing tables when topology discovery runs." when none. Invalid CIDR rejected. Manual subnet saved and appears after refresh.
- **Pass criteria:** CRUD works for admin; invalid CIDR rejected.
- **Fail if:** Invalid CIDR saved or errors on delete.

#### TC-P6.2-07: Aged-out links disappear (integration)
- **Related phase/task (Req #):** Phase 6 / Task 6.2
- **Priority:** Medium
- **Preconditions:** A discovered link exists between two lab devices; ability to disconnect/disable one lab device's neighbor (lab only).
- **Test steps:**
  1. In **Schedule**, set **Remove links not seen for (hours)** = 1 and automatic runs on, **Every (minutes)** = 5.
  2. Make the neighbor unseen (shut the neighbour port or stop LLDP on the lab device).
  3. Wait over 1 hour (or until age-out) and let scheduled runs happen.
  4. Check the dialog result line "aged out" count and the **Live discovery** graph.
- **Expected result:** The link count reports aged out >= 1 and the link disappears from the graph.
- **Pass criteria:** Stale link removed; others retained.
- **Fail if:** Stale link remains indefinitely or live links removed.

#### TC-P6.2-08: Audit of discovery settings
- **Related phase/task (Req #):** Phase 6 / Task 6.2
- **Priority:** Low
- **Preconditions:** TC-P6.2-02 saved.
- **Test steps:**
  1. Open **Governance** > **Audit**.
- **Expected result:** An entry for the topology settings update by admin exists.
- **Pass criteria:** Present.
- **Fail if:** Missing.

## 5.7 Phase 7: Maps and device views

### Task 7.1: Visio-like diagram builder

#### TC-P7.1-01: Place free shapes on the canvas
- **Related phase/task (Req #):** Phase 7 / Task 7.1 (RFP #31)
- **Priority:** High
- **Preconditions:** Admin account; map "main" exists.
- **Test steps:**
  1. Log in as **admin**, open **Topology**, tab **Network map**.
  2. In the shape toolbar, click **Rectangle**, click the canvas. Repeat for **Ellipse**, **Cloud**, **Zone**, **Text**, **Line**, **Arrow** (line/arrow need two points).
  3. Select a shape: in the editor type a caption in the field with placeholder "Text", change fill, click **Front** / **Back**, then **Delete** one shape.
  4. Reload the page.
- **Expected result:** Each tool places the correct shape; editing applies; after reload shapes persist in the same positions; deleted shape stays deleted.
- **Pass criteria:** All 7 kinds render and persist.
- **Fail if:** A shape type is missing or lost on reload.

#### TC-P7.1-02: Vendor stencils
- **Related phase/task (Req #):** Phase 7 / Task 7.1
- **Priority:** Medium
- **Preconditions:** Admin account.
- **Test steps:**
  1. Open **Network map**, click **Stencils**.
  2. Confirm the popover groups items by vendor (Cisco, Juniper, Fortinet, generic).
  3. Click one stencil, click the canvas to place it; set a caption.
- **Expected result:** Stencil placed with its icon and caption; persists after reload.
- **Pass criteria:** Vendors listed; placement works.
- **Fail if:** Popover empty or placement fails.

#### TC-P7.1-03: Image upload - valid and invalid
- **Related phase/task (Req #):** Phase 7 / Task 7.1
- **Priority:** High
- **Preconditions:** `ok.png` (<1 MB), `big.png` (>4 MB), `bad.txt` renamed `bad.png`, an SVG with a `<script>` element.
- **Test steps:**
  1. Open **Network map**, click **Images** (empty state "No images yet.", help text "PNG, JPEG, GIF or WebP, up to 4 MB").
  2. Upload `ok.png`; place it on the canvas.
  3. Upload `big.png`, `bad.png`, and the SVG.
  4. Delete the uploaded image with its delete button while it is placed on a shape, then after removing the shape.
- **Expected result:** ok.png appears in the list and can be placed. big.png, fake png and SVG are rejected with a message. Deleting an image used by a shape returns "Used by N shape(s); remove them first"; after removing shapes deletion succeeds.
- **Pass criteria:** Only valid images accepted; in-use image protected.
- **Fail if:** Invalid file accepted or script-bearing content served.

#### TC-P7.1-04: Multiple maps - create, switch, edit, delete
- **Related phase/task (Req #):** Phase 7 / Task 7.1 (RFP #32)
- **Priority:** High
- **Preconditions:** Admin account.
- **Test steps:**
  1. In the map selector (aria-label "Map") click **New map** (icon button); enter **Name** "QA-Map-2", **Description**; click **Save**.
  2. Place a rectangle on QA-Map-2; switch to "main" and confirm it is not there.
  3. Click **Edit map** (pencil) to rename, set colour / **Grid** switch; Save.
  4. Try **Save** with empty Name.
  5. Click **Delete map** for QA-Map-2; in the dialog click **Delete map**.
  6. Try deleting the last remaining map.
- **Expected result:** Maps are independent; **Save** is disabled for empty name; deletion confirms and removes the map; deleting the last map is refused ("The last map cannot be deleted").
- **Pass criteria:** Isolation between maps; last-map guard.
- **Fail if:** Shapes leak between maps or last map deleted.

#### TC-P7.1-05: Export map as NMS XML and draw.io
- **Related phase/task (Req #):** Phase 7 / Task 7.1
- **Priority:** High
- **Preconditions:** A map with devices, a link and several shapes.
- **Test steps:**
  1. Open **Network map**. In the **Export…** dropdown pick **NMS map XML**; then again pick **draw.io (diagrams.net)**.
  2. Open the downloaded files in a text editor; open the draw.io file at diagrams.net (offline desktop app preferred).
- **Expected result:** Two files download; XML contains devices, edges, shapes; draw.io renders the same layout.
- **Pass criteria:** Files well-formed and complete.
- **Fail if:** Empty/invalid XML or no download.
- **Note:** GraphML export is a requirement in the plan but no GraphML option exists in the dropdown (see Open questions).

#### TC-P7.1-06: Import map XML (new map and replace)
- **Related phase/task (Req #):** Phase 7 / Task 7.1
- **Priority:** High
- **Preconditions:** XML exported in TC-P7.1-05.
- **Test steps:**
  1. Click **Import**, choose the NMS XML file. Dialog "Import a map": **Into** = **A new map**, leave **Name** blank (placeholder "Taken from the file"); click **Import**.
  2. Repeat with **Into** = **Replace "<map>"** on a scratch map.
  3. Import the draw.io file.
  4. Import a malformed file (`<foo>` text saved as .xml) and a non-XML file.
- **Expected result:** Toast "Imported N devices, M links and K shapes"; new map has same content; replace overwrites the scratch map. Malformed file shows an error and creates nothing.
- **Pass criteria:** Round-trip content equal; bad files rejected.
- **Fail if:** Server error 500 or partial map created.

#### TC-P7.1-07: Clear the canvas
- **Related phase/task (Req #):** Phase 7 / Task 7.1
- **Priority:** Low
- **Preconditions:** Scratch map with devices.
- **Test steps:**
  1. Click **Clear**; dialog "Clear the canvas?" appears; first click Cancel/close, then repeat and click **Clear canvas**.
  2. Open **Inventory** and confirm the devices still exist.
- **Expected result:** Map emptied (devices and links removed from diagram), inventory unchanged.
- **Pass criteria:** Diagram cleared only.
- **Fail if:** Devices deleted from inventory.

#### TC-P7.1-08: RBAC on maps
- **Related phase/task (Req #):** Phase 7 / Task 7.1
- **Priority:** High
- **Preconditions:** operator, auditor, restricted users.
- **Test steps:**
  1. Log in as **auditor**, open **Network map**; check which toolbar controls (shape tools, **Import**, delete map) are visible.
  2. As **operator**, try deleting a map.
  3. API test: `curl -s -o /dev/null -w "%{http_code}" -X DELETE -H "Authorization: Bearer <AUDITOR_TOKEN>" http://192.168.2.190:5010/api/topology/maps/<ID>`.
- **Expected result:** Per the UI, auditor is read-only (no editing controls). Map delete is admin/operator only on the server. 
- **Pass criteria:** Auditor cannot modify through UI; delete refused by API.
- **Fail if:** Auditor can modify or delete maps (note ACTION_ROLES includes auditor for create/shape endpoints; see Open questions).

#### TC-P7.1-09: Integration - Add subnet and device links on a custom map
- **Related phase/task (Req #):** Phase 7 / Task 7.1
- **Priority:** Low
- **Preconditions:** Admin; lab devices in Inventory.
- **Test steps:**
  1. Open **Network map**; use **Add subnet** (dialog appears) to add devices of <LAB_SUBNET>/28.
  2. Connect two devices with a link; place a Zone shape behind them.
  3. Reload and switch maps and back.
- **Expected result:** Devices, link and zone persist on that map only.
- **Pass criteria:** Persistence.
- **Fail if:** Items missing after reload.

### Task 7.2: Geographic map view

#### TC-P7.2-01: Open Geo tab and offline basemap
- **Related phase/task (Req #):** Phase 7 / Task 7.2 (RFP #28)
- **Priority:** High
- **Preconditions:** Geo tiles setting = **None** (default), no internet needed.
- **Test steps:**
  1. Log in as **admin**, open **Topology**, click tab **Geo**.
  2. Inspect legend (status colours, "Site link", "Derived", **Device links** checkbox), zoom +/-, **Fit**.
- **Expected result:** An offline country-outline basemap renders; if empty, message "Nothing on the map yet." with hints. No external network requests (check browser Network tab).
- **Pass criteria:** Map renders offline.
- **Fail if:** Blank grey page or requests to internet tile servers when set to None.

#### TC-P7.2-02: Create site with coordinates
- **Related phase/task (Req #):** Phase 7 / Task 7.2
- **Priority:** High
- **Preconditions:** Admin.
- **Test steps:**
  1. In **Geo**, open right panel **Sites & placement**; click add site; fill **Name** "QA-Site-A", **Code**, **Address**, **Latitude** 28.6139, **Longitude** 77.2090; click **Save**.
  2. Create another site "QA-Site-B" using the **Pick on map** crosshair ("Click the map to place the site…").
  3. Try **Save** with empty Name, and duplicate Name "QA-Site-A".
  4. Try latitude 123 and longitude "abc".
- **Expected result:** Sites appear as markers; empty Name disables **Save**; duplicate returns "A site with this name already exists"; invalid coordinates rejected.
- **Pass criteria:** Sites persist after refresh icon and reload.
- **Fail if:** Invalid coordinates saved or duplicate allowed.

#### TC-P7.2-03: Place device on a site and by coordinates
- **Related phase/task (Req #):** Phase 7 / Task 7.2
- **Priority:** High
- **Preconditions:** Sites from TC-P7.2-02; QA-LNX-01 in Inventory.
- **Test steps:**
  1. **Sites & placement** > "Place a device": **Device** = QA-LNX-01, **Site** = QA-Site-A; click **Save placement**.
  2. Place QA-WIN-01 with **Device latitude/longitude** (override) and no site.
  3. Click markers; in the **Details** tab click **Open device**.
- **Expected result:** Markers coloured by status; clicking opens Details with device name and an **Open device** link to `/inventory/<id>`; multiple devices at one site cluster.
- **Pass criteria:** Placement persists.
- **Fail if:** Marker missing or wrong status colour.

#### TC-P7.2-04: Site links
- **Related phase/task (Req #):** Phase 7 / Task 7.2
- **Priority:** Medium
- **Preconditions:** Two sites.
- **Test steps:**
  1. In **Site links**, choose **From site** and **To site**, **Link kind**, **Label**; click add.
  2. Try choosing the same site on both ends (button disabled) and adding the same pair again.
  3. Delete the link (trash icon "Delete link").
- **Expected result:** Line drawn between sites (legend "Site link"); same pair returns "These sites are already linked"; deletion removes line.
- **Pass criteria:** As above.
- **Fail if:** Duplicate or self-link accepted.

#### TC-P7.2-05: Fill coordinates from device location
- **Related phase/task (Req #):** Phase 7 / Task 7.2
- **Priority:** Medium
- **Preconditions:** A device whose location (sysLocation) contains a site name or coordinates (e.g. "QA-Site-A" or "28.61,77.20"). One device without a location.
- **Test steps:**
  1. In **Sites & placement** click **Fill from device locations**.
  2. Check summary and map.
- **Expected result:** Devices with parsable location get placed; others stay unplaced and the map note shows "N devices have no location".
- **Pass criteria:** Only parsable locations placed; no outbound lookup.
- **Fail if:** Wrong placement or network lookup attempted.

#### TC-P7.2-06: Tile source setting (None / Local tile folder / Tile server URL)
- **Related phase/task (Req #):** Phase 7 / Task 7.2
- **Priority:** Medium
- **Preconditions:** Admin; for Local, a tile folder placed on the server (path to be confirmed); for URL an internal tile server.
- **Test steps:**
  1. Topology > **Schedule** > fieldset **Geo map tiles**; select **Tile server URL**, enter `https://tiles.example.org/{z}/{x}/{y}.png` and attribution (placeholder "© map data contributors"); **Save**.
  2. Open **Geo**; observe Network tab for tile requests.
  3. Set **Local tile folder**; open **Geo** and zoom to levels with and without tiles.
  4. Set back to **None**.
- **Expected result:** URL mode requests tiles from the configured host; local mode serves tiles from the NMS server and for missing tiles falls back to outline basemap (server returns 404 "Tile not available offline"); None draws outlines only.
- **Pass criteria:** Each mode behaves as described.
- **Fail if:** Settings not persisted or tiles requested from wrong source.

#### TC-P7.2-07: RBAC on Geo
- **Related phase/task (Req #):** Phase 7 / Task 7.2
- **Priority:** High
- **Preconditions:** operator, auditor, restricted user; at least one site.
- **Test steps:**
  1. As **auditor** open **Geo**: the panel tab reads **Sites** (not "Sites & placement") and no add/edit controls.
  2. As **operator**: add and edit a site; try deleting (trash icon should be absent).
  3. As **admin**: delete a site; confirm dialog "Delete site <name>?".
  4. API test: `curl -s -o /dev/null -w "%{http_code}" -X DELETE -H "Authorization: Bearer <OPERATOR_TOKEN>" http://192.168.2.190:5010/api/geo/sites/<ID>` (prefix to be confirmed) expects 403.
  5. As restricted user, confirm only permitted devices show.
- **Expected result:** As described.
- **Pass criteria:** Roles enforced.
- **Fail if:** Non-admin can delete sites.

### Task 7.3: Device panel view (faceplate)

#### TC-P7.3-01: Panel tab with generic port grid
- **Related phase/task (Req #):** Phase 7 / Task 7.3 (RFP #33)
- **Priority:** High
- **Preconditions:** QA-LNX-01 polled with interfaces within the last hour.
- **Test steps:**
  1. Log in as **admin**, open **Inventory** > QA-LNX-01 > tab **Panel**.
  2. Hover over ports.
- **Expected result:** A generic port grid (title "Generic port grid") with ports coloured by up/down state; tooltip shows interface name, status and speed.
- **Pass criteria:** Ports match **Interfaces** tab state.
- **Fail if:** Panel blank while interfaces exist, or colours do not match.

#### TC-P7.3-02: Empty state when no interfaces
- **Related phase/task (Req #):** Phase 7 / Task 7.3
- **Priority:** Medium
- **Preconditions:** A device without polled interfaces (new device or unreachable 192.0.2.10 added as a device).
- **Test steps:**
  1. Open the device > **Panel**.
- **Expected result:** Empty state "No ports to draw" - "The poller has not reported interfaces for this device in the last hour."
- **Pass criteria:** Message shown.
- **Fail if:** Error or crash.

#### TC-P7.3-03: Model-specific faceplate with fans and power supplies
- **Related phase/task (Req #):** Phase 7 / Task 7.3
- **Priority:** Medium
- **Preconditions:** A device matching a faceplate template (e.g. supported Cisco/Juniper/Fortinet lab or simulator). Not available in the stated lab data; see Blocked.
- **Test steps:**
  1. Open the device > **Panel**.
  2. Inspect the title (model label vs "Generic port grid"), "Hardware" strip and card "Fans and power supplies" (sections **Fans**, **Power supplies**).
  3. Hover over fan/PSU icons.
- **Expected result:** Template label shown; fan/PSU icons coloured by status with tooltip "<name>: <status>"; "None reported" where no sensors.
- **Pass criteria:** Sensors match device state.
- **Fail if:** Wrong template or missing sensors on a device that reports them.

#### TC-P7.3-04: Panel auto-refresh and tab navigation
- **Related phase/task (Req #):** Phase 7 / Task 7.3
- **Priority:** Low
- **Preconditions:** QA-LNX-01.
- **Test steps:**
  1. Open **Panel**; bring down a lab interface (e.g. `sudo ip link set <iface> down` on the lab Linux host only).
  2. Wait one polling cycle; check panel (refresh control if present).
  3. Bring interface back up.
- **Expected result:** Port turns down-colour then returns to up.
- **Pass criteria:** State follows reality within one cycle.
- **Fail if:** Stale state persists.

#### TC-P7.3-05: Panel read access for auditor and restricted users
- **Related phase/task (Req #):** Phase 7 / Task 7.3
- **Priority:** Medium
- **Preconditions:** auditor and restricted users; restricted user lacks access to QA-LNX-01.
- **Test steps:**
  1. As **auditor** open QA-LNX-01 > **Panel**.
  2. As the restricted user, open `/inventory/<id of QA-LNX-01>` directly.
- **Expected result:** Auditor can view. Restricted user is denied (404/403 style message), no panel data leaked.
- **Pass criteria:** Visibility follows group access.
- **Fail if:** Restricted user sees panel.

## 5.8 Phase 8: Advanced telemetry and inventory

Conventions: URL `http://192.168.2.190:5000`, API `http://192.168.2.190:5010/api`. `$TOKEN` is a bearer token from `POST /api/auth/login/json`. Lab placeholders: `<LAB_CISCO_IP>`, `<LAB_JUNIPER_IP>`, `<LAB_HUAWEI_IP>` (SNMP community `qa-public`), `<LAB_VCENTER_URL>` (read-only account), unreachable `192.0.2.10`. Every mutation must appear under **Governance → Audit**.

### Task 8.1: WAN QoS probes (IP SLA, RPM, NQA, NMS ICMP)

#### TC-P8.1-01: WAN QoS page shows vendor probes and NMS ICMP probes
- **Related phase/task (Req #):** Phase 8 / Task 8.1 (RFP #35, #36)
- **Priority:** High
- **Preconditions:** Lab device(s) added to Inventory with SNMP community `qa-public`. Vendor probes need vendor hardware: an IP SLA operation on `<LAB_CISCO_IP>`, an RPM probe on `<LAB_JUNIPER_IP>` and an NQA test instance on `<LAB_HUAWEI_IP>`. Poller has run at least 2 cycles. Without vendor hardware, only the NMS ICMP rows can be verified (note the rest as Blocked).
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Network → WAN QoS**.
  3. Read the metric cards **Probes**, **Failing** and one card per source (Cisco IP SLA, Juniper RPM, Huawei NQA, NMS ICMP).
  4. Scroll to **All probes** and read the columns Device, Source, Probe, Type, Target, State, RTT, Jitter, Loss, Response, Last seen.
  5. Click a device name in a row.
- **Expected result:** The page title is "WAN QoS". Each configured probe appears with its Source tag, an operation Type (for example "UDP jitter", "ICMP echo") and numeric RTT/Jitter/Loss/Response values with units (ms, %). The "All probes (N)" count equals the Probes card. Clicking a device name opens the device on its **WAN QoS** tab. Cards **Highest loss**, **Highest jitter**, **Highest RTT**, **Slowest response** list at most 5 rows each.
- **Pass criteria:** Every configured vendor probe and every polled device's NMS ICMP probe is listed with plausible values; no page error.
- **Fail if:** A configured probe is missing after 2 poll cycles, values show "—" for a probe that is up, or the device link opens a different tab.

#### TC-P8.1-02: Filters, search and the NMS ICMP toggle
- **Related phase/task (Req #):** Phase 8 / Task 8.1 (RFP #35)
- **Priority:** Medium
- **Preconditions:** TC-P8.1-01 data present (NMS ICMP rows at minimum).
- **Test steps:**
  1. Log in as **operator**.
  2. Open **Network → WAN QoS**.
  3. Set the **Source** dropdown to "NMS ICMP"; note the count in **All probes**.
  4. Set **Source** back to "All sources" and untick **Include NMS ICMP probes**.
  5. Re-tick it. Set **Operation** to "ICMP echo".
  6. Type a device name fragment in the search box (placeholder "Device, probe or target").
  7. Click **Refresh**.
- **Expected result:** Source filter restricts rows to that source only. Unticking **Include NMS ICMP probes** removes all "NMS ICMP" rows. The Operation filter restricts to the chosen type. Search narrows rows by device, IP, probe or target text and the "All probes (N)" heading updates. Refresh reloads without losing filters.
- **Pass criteria:** Each filter changes the rows as described and the count in the heading matches the visible rows.
- **Fail if:** A filter has no effect, NMS rows remain when excluded, or the count disagrees with the rows.

#### TC-P8.1-03: Device "WAN QoS" tab, time window and failing probe
- **Related phase/task (Req #):** Phase 8 / Task 8.1 (RFP #35, #36)
- **Priority:** High
- **Preconditions:** A device with probe history of at least 24 h. For the failing case, a device that cannot reach its probe target, or the unreachable `192.0.2.10` added as a device (no vendor hardware needed for its NMS ICMP probe to fail).
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Network → Inventory**, open a lab device, click the **WAN QoS** tab.
  3. Read the **WAN QoS probes** table (Source, Probe, Type, Target, State, RTT, Jitter, Loss, Latency, Response, Last seen).
  4. Change the window using the segmented control (aria label "Window").
  5. Click a probe row to open its chart.
  6. Open the device for `192.0.2.10` and its **WAN QoS** tab.
  7. Open **Network → WAN QoS** and look for the Failing probes card.
- **Expected result:** Probe rows show values and State badge (ok/failed/unknown). Selecting a window redraws the chart with series labelled "RTT (ms)", "Jitter (ms)", "Loss (%)", "Latency (ms)" or "Response (ms)". The unreachable device shows a failed NMS ICMP probe (loss near 100 %, State failed) and appears under **Failing probes** and the **Failing** card count increases. A device with no probes shows "No probes yet".
- **Pass criteria:** Chart and table agree; failing probe is flagged on both the device tab and the estate page.
- **Fail if:** The unreachable device shows state ok, the chart stays empty while table has values, or the window has no effect.

#### TC-P8.1-04: WAN QoS API validation and RBAC
- **Related phase/task (Req #):** Phase 8 / Task 8.1
- **Priority:** Medium
- **Preconditions:** API test. Tokens for admin and auditor. `<DEV_ID>` is a device id.
- **Test steps:**
  1. `curl -s -H "Authorization: Bearer $TOKEN" "http://192.168.2.190:5010/api/wan-qos/summary?source=nqa&include_nms=false"` as **auditor**.
  2. `curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $TOKEN" "http://192.168.2.190:5010/api/devices/<DEV_ID>/wan-qos?hours=0"`.
  3. Repeat with `hours=721`, then `hours=24`.
  4. Call `/api/devices/999999/wan-qos?hours=24`.
  5. Call `/api/wan-qos/summary` with no Authorization header.
- **Expected result:** Step 1 returns 200 with `probes`, `failing`, `worst`, `by_source` keys (read allowed for auditor). `hours` outside 1-720 returns 422; `hours=24` returns 200. Unknown device returns 404. No token returns 401.
- **Pass criteria:** Status codes as listed.
- **Fail if:** Out-of-range `hours` is accepted, unauthenticated call returns data, or an unknown device returns 200.

#### TC-P8.1-05: Group-restricted user sees only permitted devices' probes
- **Related phase/task (Req #):** Phase 8 / Task 8.1
- **Priority:** Medium
- **Preconditions:** A group-restricted user whose group contains device A but not device B; both have probes.
- **Test steps:**
  1. Log in as the **group-restricted user**.
  2. Open **Network → WAN QoS** and search for device B's name.
  3. In the address bar open `/inventory/<B_ID>?tab=wanqos`.
- **Expected result:** Device B's probes never appear in any table or card (including "Highest ..." lists and counts). The direct link to device B is refused (not found/forbidden message) rather than showing probe data. Device A's probes are visible.
- **Pass criteria:** No data leak for device B.
- **Fail if:** Device B's probes, counts or names appear anywhere.

### Task 8.2: CBQoS monitoring (nested policies)

#### TC-P8.2-01: "QoS policies" tab shows policy to class hierarchy per interface and direction
- **Related phase/task (Req #):** Phase 8 / Task 8.2 (RFP #37)
- **Priority:** High
- **Preconditions:** Requires Cisco hardware (`<LAB_CISCO_IP>`) with a service-policy attached to an interface, including a nested policy (a parent policy-map with a shaper whose child policy has several classes), SNMP community `qa-public` with read access to `CISCO-CLASS-BASED-QOS-MIB`. Poller has run at least 2 cycles.
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Network → Inventory**, open the Cisco device, click the **QoS policies** tab.
  3. Read the header "QoS policies" and the "Structure read ..." text.
  4. Expand the policy on the interface; check the direction tag (input/output).
  5. Expand the parent policy and its child policy.
- **Expected result:** A tree per interface and direction is shown. Node types are labelled Policy, Class, Match, Queueing, WRED, Shaping, Police, Set. The nested child policy appears under the parent class. Per-class stats text shows pre/post bps, drop bps, drop % and util % where reported. "Structure read <relative time>" is shown.
- **Pass criteria:** Hierarchy matches `show policy-map interface` on the router, including nesting.
- **Fail if:** Nested child policy is flattened or missing, direction is wrong, or class names differ from the router.

#### TC-P8.2-02: Per-class chart (pre-policy, post-policy, dropped)
- **Related phase/task (Req #):** Phase 8 / Task 8.2
- **Priority:** Medium
- **Preconditions:** TC-P8.2-01 setup; traffic flowing through the class for at least 10 minutes (generate with iperf from lab hosts).
- **Test steps:**
  1. Log in as **operator**.
  2. Open the Cisco device's **QoS policies** tab.
  3. Select a class node to open its chart.
  4. Hover over the chart lines.
  5. Increase traffic until the class drops packets and wait 2 poll cycles.
- **Expected result:** Chart shows legend entries "Pre-policy", "Post-policy", "Dropped", Y axis in bps/kbps/Mbps. The tooltip shows timestamp and rate. Dropped line rises when the class is congested. A class with no samples shows "No samples in the last 6 hours."
- **Pass criteria:** Values trend with the real traffic and with router counters.
- **Fail if:** Chart stays empty with active traffic or dropped never rises when router shows drops.

#### TC-P8.2-03: Device without CBQoS and non-Cisco device
- **Related phase/task (Req #):** Phase 8 / Task 8.2
- **Priority:** Medium
- **Preconditions:** A lab device with no service-policy (a Juniper or Huawei router placeholder is fine, no Cisco hardware needed).
- **Test steps:**
  1. Log in as **admin**.
  2. Open the Juniper/Huawei device, click **QoS policies**.
- **Expected result:** Empty state titled "No class-based QoS policies"; no error banner; other tabs unaffected.
- **Pass criteria:** Clean empty state.
- **Fail if:** Error toast, spinner that never ends, or fabricated rows.

#### TC-P8.2-04: Policy structure change is picked up
- **Related phase/task (Req #):** Phase 8 / Task 8.2
- **Priority:** Medium
- **Preconditions:** Cisco hardware as TC-P8.2-01, console access to change config.
- **Test steps:**
  1. Log in as **admin** and note the "Structure read" time and class list on the **QoS policies** tab.
  2. On the router add a new class (for example `class QA-TEST`) to the child policy.
  3. Wait 2 poll cycles, reopen the **QoS policies** tab.
  4. Remove the class on the router, wait 2 cycles, reload the tab.
- **Expected result:** New class appears after the rebuild with a newer "Structure read" time; after removal it disappears.
- **Pass criteria:** Tree follows the router config in both directions.
- **Fail if:** Stale tree persists after 3 cycles.

#### TC-P8.2-05: QoS API validation and RBAC
- **Related phase/task (Req #):** Phase 8 / Task 8.2
- **Priority:** Low
- **Preconditions:** API test; auditor token.
- **Test steps:**
  1. `curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $TOKEN" "http://192.168.2.190:5010/api/devices/<DEV_ID>/qos-policies/series?interface=1&direction=output"` (no `path`).
  2. Repeat with `path=x&interface=1&direction=output&hours=0`, then `hours=721`.
  3. Call `/api/devices/<DEV_ID>/qos-policies` as **auditor**.
- **Expected result:** Missing `path` returns 422; `hours` outside 1-720 returns 422; auditor read returns 200.
- **Pass criteria:** As listed.
- **Fail if:** Missing/invalid parameters are accepted.

### Task 8.3: VM, hypervisor and cluster monitoring

#### TC-P8.3-01: Add a VMware connection, test it, poll it
- **Related phase/task (Req #):** Phase 8 / Task 8.3 (RFP #41)
- **Priority:** High
- **Preconditions:** `<LAB_VCENTER_URL>` host name/IP (no scheme), read-only vCenter account. As **admin**, a credential of type `vcenter` already exists under the Credentials page (confirm creation path there; credentials are stored encrypted).
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Network → Virtualization**.
  3. Click **Add connection**.
  4. Enter **Name** "qa-vcenter", **Platform** "VMware vSphere", **Address** the lab host, leave **Port** blank, **Credential (type vcenter)** the lab credential, **Poll every (seconds)** 300, **Verify the TLS certificate** as appropriate, **Enabled** on.
  5. Click **Save**.
  6. In the Connections table, click **Test** on the new row.
  7. Click **Poll now**.
- **Expected result:** Toast "Connection saved". Row shows Name, Platform, Address, Credential, Interval. **Test** gives a success toast; **Poll now** gives a toast naming counts of clusters/hosts/VMs. The cards **Connections**, **Hosts**, **VMs** (with "N on · N off") update. **Last poll** shows a time instead of "Never".
- **Pass criteria:** Counts equal what vSphere reports for the account's scope.
- **Fail if:** Poll fails with valid credentials, counts differ from vCenter, or the secret is visible anywhere in the UI.

#### TC-P8.3-02: Hypervisor to VM tree, filter, rollups
- **Related phase/task (Req #):** Phase 8 / Task 8.3
- **Priority:** High
- **Preconditions:** TC-P8.3-01 completed.
- **Test steps:**
  1. Log in as **operator**.
  2. Open **Network → Virtualization**; scroll to **Clusters, hosts and virtual machines**.
  3. Expand a cluster, then a host.
  4. Click **On** in the power-state control (All/On/Off/Suspended); then **Off**; then **All**.
  5. Type a VM name in the search box ("VM, host or IP").
  6. Check the "Busiest host (CPU)" card.
- **Expected result:** Cluster, host and VM hierarchy shown with state, CPU and memory; filters restrict VMs by power state; search matches VM, host or IP; summary cards remain consistent (VMs = on + off + suspended). Busiest host card names the highest-CPU host.
- **Pass criteria:** Tree matches vCenter inventory; filters work.
- **Fail if:** VMs appear under the wrong host, filter returns wrong states, or rollups disagree with tree.

#### TC-P8.3-03: Connection form validation
- **Related phase/task (Req #):** Phase 8 / Task 8.3
- **Priority:** High
- **Preconditions:** Admin; at least one credential of a wrong type (for example SNMP) exists.
- **Test steps:**
  1. Log in as **admin**; open **Virtualization → Add connection**.
  2. Leave **Name** empty and observe **Save**.
  3. Fill Name; set **Address** to `https://vc.lab/path`, choose a credential, click **Save**.
  4. Set **Address** `vc.lab`, **Port** `70000`, click **Save**.
  5. Set **Poll every (seconds)** to `30`, then `100000`.
  6. Change **Platform** to "Nutanix Prism": observe that the Credential label becomes "Credential (type prism)".
  7. Create a second connection with the same name as an existing one.
  8. Edit an existing connection and check the **Platform** control.
- **Expected result:** **Save** is disabled until Name, Address and Credential are set. A scheme/path in Address is rejected ("host name or IP address only"). Port must be 1-65535. Interval must be 60-86400. Credential list only offers the matching type (vcenter, prism, xapi, ssh for KVM); a mismatched type via API gives 422. Duplicate name gives 409 "A connection with this name already exists". Platform is disabled when editing.
- **Pass criteria:** Every invalid input is refused with a visible message and nothing is saved.
- **Fail if:** An invalid value is saved, or platform can be changed on edit.

#### TC-P8.3-04: Unreachable endpoint and wrong credentials
- **Related phase/task (Req #):** Phase 8 / Task 8.3
- **Priority:** Medium
- **Preconditions:** Admin; a connection pointing at `192.0.2.10`, and one pointing at the lab vCenter with a wrong password credential.
- **Test steps:**
  1. Log in as **admin**; open **Virtualization**.
  2. Click **Test** on the unreachable connection.
  3. Click **Poll now** on the same row.
  4. Click **Test** on the wrong-password connection.
- **Expected result:** Error toasts "<name>: test failed" / "<name>: poll failed" with a reason; the page stays responsive; no password in the message; previously polled data for other connections remains.
- **Pass criteria:** Clear, non-sensitive failure and no crash.
- **Fail if:** Test reports success, UI hangs, or the secret appears in a message.

#### TC-P8.3-05: RBAC for the Virtualization page
- **Related phase/task (Req #):** Phase 8 / Task 8.3
- **Priority:** High
- **Preconditions:** Connection exists. Users: operator, auditor, group-restricted.
- **Test steps:**
  1. Log in as **operator**; open **Virtualization**; look for **Add connection**, **Test**, Edit and Delete icons and **Poll now**.
  2. Log in as **auditor**; repeat.
  3. Log in as the **group-restricted user**; open **Virtualization** and click **Poll now** if shown.
  4. API as auditor: `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $TOKEN" http://192.168.2.190:5010/api/virt/connections/<ID>/test`.
- **Expected result:** Operator sees **Poll now** only (no Add/Test/Edit/Delete). Auditor sees none of the action buttons. Group-restricted user sees only VMs/hosts for permitted devices, and polling a whole estate is refused (403 "Polling a whole virtual estate needs unrestricted device access"). The API call as auditor returns 403.
- **Pass criteria:** Controls and API match the role.
- **Fail if:** A non-admin can add, edit, test or delete a connection.

#### TC-P8.3-06: Device "Virtual machines" / "Virtual host" tab and Inventory link
- **Related phase/task (Req #):** Phase 8 / Task 8.3
- **Priority:** Medium
- **Preconditions:** A polled hypervisor host or VM that matches an Inventory device (by IP or name).
- **Test steps:**
  1. Log in as **admin**; open the host device from **Inventory**.
  2. Click the **Virtual machines** tab (for a VM device it is **Virtual host**).
  3. In **Inventory**, look for virtual devices shown as children of their host.
- **Expected result:** The tab appears only for devices that are hosts/VMs; lists VMs (or the parent host) with state and resources. Devices with no virtual role show no such tab.
- **Pass criteria:** Tab visibility and contents correct.
- **Fail if:** Tab shown on unrelated devices or lists wrong VMs.

#### TC-P8.3-07: Delete a connection and persistence
- **Related phase/task (Req #):** Phase 8 / Task 8.3
- **Priority:** Medium
- **Preconditions:** Connection "qa-vcenter" exists.
- **Test steps:**
  1. Log in as **admin**; open **Virtualization**; reload the browser.
  2. Confirm connection and tree persist.
  3. Click the Delete icon on the row; read "Delete this connection?"; click **Delete**.
  4. Open **Governance → Audit**.
- **Expected result:** Data persists across reload. After delete the row, and its clusters/hosts/VMs, disappear. Audit shows entries for create, test/poll (if audited), and delete by the admin.
- **Pass criteria:** Persistence and audit entries present.
- **Fail if:** Orphan VMs remain, or no audit entry exists.

### Task 8.4: Inventory completeness and EoL/EoS

#### TC-P8.4-01: Device "Hardware" tab shows serial, model and modules
- **Related phase/task (Req #):** Phase 8 / Task 8.4 (RFP #34)
- **Priority:** High
- **Preconditions:** Lab device exposing ENTITY-MIB (Cisco/Juniper/Huawei placeholder) polled at least once with `qa-public`.
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Network → Inventory**, open the lab device, click the **Hardware** tab.
  3. Read "Hardware and lifecycle": Chassis serial, Model, Model lifecycle, Worst module.
  4. Read the component table columns Class, Name, Model, Serial, HW, FW, SW, FRU, Lifecycle, Last seen.
- **Expected result:** Chassis serial and model match the device (`show inventory`). Components list modules with serial and revisions. A device without ENTITY-MIB shows "Chassis serial: Not reported" and the empty state "No physical inventory".
- **Pass criteria:** Values equal device output.
- **Fail if:** Serial missing though ENTITY-MIB returns it, or values belong to another device.

#### TC-P8.4-02: Add a lifecycle record, validation and duplicates
- **Related phase/task (Req #):** Phase 8 / Task 8.4
- **Priority:** High
- **Preconditions:** Admin. Model string of a lab device known (for example from the Hardware tab).
- **Test steps:**
  1. Log in as **admin**; open **Network → Lifecycle**.
  2. Click **Add record**.
  3. Confirm **Save** is disabled with empty **Product ID**.
  4. Enter **Product ID** the lab model (lower case), **Match** "Exact", **Vendor**, **Description**, set **End of sale** to a past date and **Last day of support** to a date 100 days in the future, **Replacement** text.
  5. Click **Save**.
  6. Add another record with the same Product ID.
  7. Add a record with **Bulletin URL** `ftp://x`.
- **Expected result:** Toast "Lifecycle record saved". Product ID is stored upper-case. Status shows "Past end of sale". Duplicate gives error "A record for this product ID already exists" (409). A non-http(s) Bulletin URL is rejected (422).
- **Pass criteria:** Valid record saved; invalid ones refused with a message.
- **Fail if:** Duplicate or bad URL saved.

#### TC-P8.4-03: CSV import with dry-run check, then import
- **Related phase/task (Req #):** Phase 8 / Task 8.4
- **Priority:** High
- **Preconditions:** Admin. Template downloaded via **CSV template**; prepare a CSV with 3 valid rows and 1 row with a bad date, and a text file over 5 MB.
- **Test steps:**
  1. Log in as **admin**; open **Lifecycle**; click **CSV template** and open the file.
  2. Click **Import CSV**; choose the prepared file; click **Check file**.
  3. Read the preview and error list.
  4. Click **Import N rows**.
  5. Repeat the import with the same file.
  6. Try the oversized file via **Check file**.
- **Expected result:** **Check file** shows valid count, row errors and a preview (table with Product ID, Match, Vendor, End of sale, Last day of support, Replacement) without saving. **Import N rows** enables only when valid rows exist; toast "Imported: 3 created, 0 updated, 1 rejected". Second import reports 0 created / 3 updated. Oversized file is refused ("The file is larger than 5 MB").
- **Pass criteria:** Counts as stated; bad row not stored.
- **Fail if:** Dry run writes data, or bad row imported.

#### TC-P8.4-04: Devices by lifecycle status and summary cards
- **Related phase/task (Req #):** Phase 8 / Task 8.4
- **Priority:** High
- **Preconditions:** Lifecycle records matching at least two lab devices with different statuses (one past end of sale, one supported).
- **Test steps:**
  1. Log in as **auditor**; open **Lifecycle**.
  2. Read cards **Past end of support**, **Past end of sale**, **EoL announced**, **Support ends ≤ 365 days**, **Devices with a record**.
  3. In **Devices by lifecycle status**, choose each segment of the status control.
  4. Check which action buttons are visible.
- **Expected result:** Cards count devices per status; "Devices with a record" reads "N / total". The table (Device, Model, Serial, Location, Status, End of sale, Last day of support, Replacement) filters per segment. Auditor sees **CSV template** only; no Import CSV, Cisco EoX sync, Add record, Edit or Delete.
- **Pass criteria:** Card counts equal the filtered row counts; read-only for auditor.
- **Fail if:** Counts mismatch or auditor sees write controls.

#### TC-P8.4-05: Inventory lifecycle filter, N-days filter, columns and CSV export
- **Related phase/task (Req #):** Phase 8 / Task 8.4
- **Priority:** High
- **Preconditions:** TC-P8.4-04 data; one device with Last day of support 100 days ahead, one with 500 days ahead.
- **Test steps:**
  1. Log in as **operator**; open **Network → Inventory**.
  2. Confirm columns **Serial**, **End of sale**, **Last day of support**.
  3. Open the dropdown with aria label "Lifecycle filter" and pick "End of support within N days"; set the Days box to 365.
  4. Change Days to 30, then 0.
  5. Pick "Past end of sale", then "No lifecycle record", then "Any lifecycle".
  6. Click **Export CSV**.
- **Expected result:** With 365 days only the 100-day device is listed (not the 500-day one); with 30 it disappears. Each status option narrows the list correctly. Past dates are highlighted (end of sale warning, end of support danger). The exported CSV has columns Serial, End of sale and honours the active filter.
- **Pass criteria:** Filtering and CSV content correct.
- **Fail if:** N-days filter ignores N or CSV omits the lifecycle columns.

#### TC-P8.4-06: Cisco EoX sync (integration)
- **Related phase/task (Req #):** Phase 8 / Task 8.4
- **Priority:** Low
- **Preconditions:** Needs outbound access to the Cisco API and a credential of type `cisco_eox` with client ID and secret; otherwise Blocked.
- **Test steps:**
  1. Log in as **admin**; open **Lifecycle**; click **Cisco EoX sync**.
  2. With no credential chosen, check **Sync now**.
  3. Choose the **Cisco EoX credential** and click **Sync now**.
- **Expected result:** **Sync now** is disabled until a credential is chosen. A valid credential creates/updates records with source marking the EoX origin; a bad credential or unreachable API shows a failure message (502 "Cisco EoX lookup failed").
- **Pass criteria:** Records created for lab Cisco models or a clear error.
- **Fail if:** Silent success with no records or secret shown.

#### TC-P8.4-07: Lifecycle RBAC and audit (API test)
- **Related phase/task (Req #):** Phase 8 / Task 8.4
- **Priority:** Medium
- **Preconditions:** API test; operator and admin tokens.
- **Test steps:**
  1. As **operator**: `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"product_id":"QA-1"}' http://192.168.2.190:5010/api/lifecycle/records`.
  2. Repeat as **admin**; then `DELETE /api/lifecycle/records/<ID>`.
  3. Open **Governance → Audit**.
- **Expected result:** Operator gets 403; admin gets 201 then 204. Audit lists create and delete by admin, and import events as `lifecycle.import`.
- **Pass criteria:** As above.
- **Fail if:** Operator can write or mutations are not audited.

## 5.9 Phase 9: Reporting and dashboards

### Task 9.1: Dashboard builder, widgets and KPIs (green/amber/red)

#### TC-P9.1-01: Predefined dashboards open and export
- **Related phase/task (Req #):** Phase 9 / Task 9.1 (RFP #24)
- **Priority:** High
- **Preconditions:** Devices polled with some metric history.
- **Test steps:**
  1. Log in as **auditor**.
  2. Open **Overview → Dashboards**.
  3. Under **Predefined** open Availability, Performance and Capacity in turn.
  4. On one, click **Refresh**, then **PDF**, then **Excel**.
  5. Check for edit controls.
- **Expected result:** The three predefined dashboards render widgets with data. **PDF** and **Excel** download files containing the dashboard name and widget data. Auditor sees no **Clone to edit**, **New dashboard**, or **Edit**.
- **Pass criteria:** Files open and contain data; read-only for auditor.
- **Fail if:** Download is empty/corrupt or auditor sees edit controls.

#### TC-P9.1-02: Clone predefined, then create a dashboard
- **Related phase/task (Req #):** Phase 9 / Task 9.1
- **Priority:** High
- **Preconditions:** Operator account.
- **Test steps:**
  1. Log in as **operator**; open **Dashboards**.
  2. Open a predefined dashboard, click **Clone to edit**.
  3. Return to **Dashboards**; confirm it is listed under **My dashboards**.
  4. Click **New dashboard**; leave **Name** empty and observe **Save**; then enter Name "QA board", **Description**, tick **Shared**; save.
  5. Reopen it via the list; note the title and the empty state "No widgets yet".
- **Expected result:** Toast "Copy created — you can edit it now"; dashboard created with toast "Dashboard created". Empty dashboard shows "No widgets yet" with **Add widget**.
- **Pass criteria:** Both dashboards appear under My dashboards.
- **Fail if:** Clone modifies the predefined one or Name can be empty.

#### TC-P9.1-03: Add each widget type, drag, resize, persist
- **Related phase/task (Req #):** Phase 9 / Task 9.1
- **Priority:** High
- **Preconditions:** Dashboard "QA board" owned by the user.
- **Test steps:**
  1. Log in as **operator**; open "QA board"; click **Edit**.
  2. Click **Add widget**; pick **Type** "Summary tile", **Title** "Tile", Source "Devices"; save. Repeat for Table, Line chart, Area chart, Bar chart, Pie chart, Gauge, Top N, Map, Alarm list and KPI.
  3. Drag two widgets to new positions; resize one.
  4. Click **Done**; reload the browser.
  5. Click **Edit**, open a widget, click delete and confirm "Delete widget?".
- **Expected result:** Each type renders (toast "Widget added"). Layout changes are saved (no "Layout not saved" toast) and persist after reload. Delete removes the widget with the toast; widgets cannot overlap the 12-column grid.
- **Pass criteria:** All 11 types render and layout persists.
- **Fail if:** A type fails to render, layout reverts after reload, or deletion removes another widget.

#### TC-P9.1-04: Widget options, thresholds and filter bar
- **Related phase/task (Req #):** Phase 9 / Task 9.1
- **Priority:** Medium
- **Preconditions:** Dashboard with a Gauge and a Top N widget on source Metric `cpu_utilization`.
- **Test steps:**
  1. Log in as **operator**; open the dashboard; click **Edit**, open the Gauge widget.
  2. Set **Gauge min** 0, **Gauge max** 100. Under **Thresholds** add rows: `>` 70 level amber, `>` 90 level red.
  3. Set **Period** 24h, **Aggregation** max, **Group by** device; set **Sort by**, **Order** "Descending", **Limit** 5, **Search** a device fragment.
  4. Try **Limit** 0 and a value above the shown max (Top N max 50).
  5. Use the filter bar (Period, Device group, Location, Device type, Vendor, Site, Device IDs) to restrict by vendor.
  6. In the filter settings of the dashboard, set a fixed filter; then try to override it via filter bar.
- **Expected result:** Gauge colors by threshold (green/amber/red). Top N shows at most the limit. Out-of-range Limit is rejected. Dynamic filters change data without saving; a fixed filter cannot be overridden (422 "These filters are fixed on this dashboard"). Invalid Device IDs (`a,b`) produce an error "device_ids must be comma-separated numbers".
- **Pass criteria:** Visual zones and filtering behave as configured.
- **Fail if:** Threshold colors wrong, fixed filter overridden, or invalid input saved.

#### TC-P9.1-05: KPI definition with green/amber/red zones
- **Related phase/task (Req #):** Phase 9 / Task 9.1
- **Priority:** High
- **Preconditions:** Operator; devices with availability data.
- **Test steps:**
  1. Log in as **operator**; open **Overview → KPIs**.
  2. Click **New KPI**.
  3. Enter **Name** "QA availability", **Source** Availability, **Period** month, **Direction** "Higher is better", **Unit** "%", **Target (green)** 99.9, **Amber** 99.5, **Red** 99; save.
  4. Create another with Direction "Higher is better" and Target 90, Amber 95, Red 99 (wrong order) and look at the hint and **Save**.
  5. Add a **Period-bound targets** override (From/To dates, own Target/Amber/Red); save.
  6. Compare **Green/Amber/Red/No data** cards with the table Status column.
- **Expected result:** First KPI saves ("KPI created") and shows a zone badge with value vs target and "amber 99.5 % · red 99 %". Wrong order shows hint "Higher is better: target ≥ amber ≥ red." and **Save** is disabled. An override within its dates is used and the row shows "override". Zone cards equal the count of KPIs per badge. A KPI with no data lands in **No data**.
- **Pass criteria:** Zone assignment matches the thresholds.
- **Fail if:** Wrong zone for a value, ordering not enforced, or counts disagree.

#### TC-P9.1-06: KPI widget on a dashboard, sharing and visibility
- **Related phase/task (Req #):** Phase 9 / Task 9.1 (integration)
- **Priority:** Medium
- **Preconditions:** KPI from TC-P9.1-05; dashboard owned by operator A; second operator B; an auditor.
- **Test steps:**
  1. As **operator A**, edit the dashboard, **Add widget** Type "KPI", **KPI** "QA availability"; save.
  2. In Dashboards, toggle sharing so the toast says "Shared with everyone".
  3. Log in as **operator B**, open **Dashboards**, find it under **Shared with me**; try to open **Edit**; try **Clone**.
  4. Log in as **auditor**; open the same dashboard.
  5. Operator A toggles sharing off ("No longer shared"); B and auditor reopen the list.
- **Expected result:** KPI widget shows the same zone as the KPIs page. B can view and clone but not edit/delete (403 "Only the owner or an admin can change this dashboard" via API). Auditor can view and export only. After un-sharing it disappears for B and the auditor.
- **Pass criteria:** Sharing semantics match; KPI zone consistent.
- **Fail if:** Non-owner can edit, or unshared dashboard stays visible.

#### TC-P9.1-07: Dashboard and KPI API validation, RBAC, audit
- **Related phase/task (Req #):** Phase 9 / Task 9.1
- **Priority:** Medium
- **Preconditions:** API test; operator and auditor tokens.
- **Test steps:**
  1. `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"name":""}' http://192.168.2.190:5010/api/dashboards`.
  2. As **auditor** repeat with `{"name":"x"}`.
  3. `GET /api/dashboards/predefined/availability/export?format=doc`; then `format=pdf`.
  4. `POST /api/kpis` as operator with `{"name":"k","source":"metric","period":"month","aggregation":"avg","target":1,"amber":2,"red":3,"direction":"higher"}`.
  5. Check **Governance → Audit** for dashboard and KPI create/delete.
- **Expected result:** Empty name returns 422. Auditor create returns 403. `format=doc` returns 422, `pdf` returns 200 with `application/pdf`. A metric KPI without `metric_name` or with wrong threshold order returns 422. Mutations are audited.
- **Pass criteria:** Codes as listed.
- **Fail if:** Auditor can create, or invalid KPI saved.

### Task 9.2: Scheduled reports saved to a folder or drive

#### TC-P9.2-01: Create a local-folder delivery target and test it
- **Related phase/task (Req #):** Phase 9 / Task 9.2 (RFP #25)
- **Priority:** High
- **Preconditions:** Admin. Allowed delivery root from `REPORT_DELIVERY_ROOTS` (default `/app/storage/report_exports`, shown in the form help).
- **Test steps:**
  1. Log in as **admin**.
  2. Open **Governance → Report schedules**, tab **Delivery targets**.
  3. Click **New target**.
  4. Enter **Name** "qa-local", **Kind** "Local" (confirm exact option text in the dropdown), **Folder** `/app/storage/report_exports/qa`, **Enabled** on; **Save**.
  5. Click **Test** on the row.
  6. Create another with **Folder** `/etc`.
  7. Open the **Kind** dropdown and look at the Email option.
- **Expected result:** Toast "Delivery target saved"; **Test** gives "Target works" with a "Wrote <file>" detail and shows a Last test result. `/etc` is refused (must be inside the configured roots). The Email kind is shown disabled ("Reserved for a later phase; not available").
- **Pass criteria:** Test file exists in the folder; out-of-root path refused; email unavailable.
- **Fail if:** Path outside roots accepted or email selectable.

#### TC-P9.2-02: Daily infrastructure summary schedule, Run now, delivery history
- **Related phase/task (Req #):** Phase 9 / Task 9.2
- **Priority:** High
- **Preconditions:** Target "qa-local" works.
- **Test steps:**
  1. Log in as **admin**; open **Report schedules**, tab **Schedules**; click **New schedule**.
  2. **Name** "qa-daily"; **Report** "Daily infrastructure summary"; **Format** PDF; observe **Sections** (Overview, Availability, Alarms, Utilisation, Changes, Lifecycle (EoL / EoS)).
  3. **Frequency** Daily, **Time (IST)** 06:00, **Covers** "Previous day (IST)", **Deliver to** "qa-local", **Keep last N files** 3, **File name** `{name}-{date}.{ext}`.
  4. Click **Preview next runs**, then **Save**.
  5. Click **Run now** on the row; wait ~1 minute.
  6. Row menu → **Deliveries**.
  7. Run it 4 times in total.
- **Expected result:** Preview lists upcoming run times in IST. Toast "Schedule saved" then "Run started". **Deliveries** shows When, Status (delivered), Target, File, Size, Report. A PDF named like `qa-daily-<IST date>.pdf` exists in the folder and opens with the chosen sections. After 4 runs only 3 files remain on the target (older ones marked removed in history). The report also appears in the Reports list.
- **Pass criteria:** File delivered, named per template, retention honoured.
- **Fail if:** No file, wrong name, retention ignored, or Run now errors.

#### TC-P9.2-03: Schedule frequency options and validation
- **Related phase/task (Req #):** Phase 9 / Task 9.2
- **Priority:** Medium
- **Preconditions:** Admin.
- **Test steps:**
  1. Open **New schedule**.
  2. Pick **Frequency** Weekly: confirm **Day** list (Monday...Sunday) appears; Monthly: confirm **Day of month**; **Cron expression**: confirm **Cron (IST)** field.
  3. Enter **Day of month** 31, then 0.
  4. Enter **Cron (IST)** `61 25 * * *`, click **Preview next runs**.
  5. Enter `30 6 * * 1-5`, preview again.
  6. Set **File name** to `report.txt` (no `{ext}`), then to `{bad}.{ext}`.
  7. Set **Keep last N files** 0.
  8. Save with a name that already exists.
- **Expected result:** Fields appear per frequency. Day of month must be 1-28. Invalid cron is rejected with a message; valid cron shows next weekdays 06:30 IST. A file name template without `{ext}` is rejected ("must end with {ext}"); unknown tokens rejected; retention 0 rejected (min 1). Duplicate name gives 409 "A schedule with this name already exists".
- **Pass criteria:** Each invalid input refused, nothing saved.
- **Fail if:** Invalid schedule saved.

#### TC-P9.2-04: Other report kinds and formats, previous-period windows
- **Related phase/task (Req #):** Phase 9 / Task 9.2
- **Priority:** Medium
- **Preconditions:** Admin; target "qa-local".
- **Test steps:**
  1. Create schedules for each **Report**: Device estate, Compliance and activity, Compliance only, Audit activity only.
  2. For one, select **Format** XLSX and for another CSV and XML.
  3. Use **Run now** on each, then open **Deliveries**.
  4. Open the files.
- **Expected result:** Each run delivers a file with the matching extension and content. Daily summary xlsx contains the sections chosen. **Covers** options listed: Previous day (IST), Last 24 hours, Previous week (Mon–Sun, IST), Last 7 days, Previous calendar month, Last 30 days.
- **Pass criteria:** All kinds/formats deliver readable files.
- **Fail if:** A run is stuck or yields an empty/corrupt file.

#### TC-P9.2-05: SFTP and SMB/NFS-mounted delivery
- **Related phase/task (Req #):** Phase 9 / Task 9.2
- **Priority:** Medium
- **Preconditions:** Needs an SFTP server reachable from the NMS and an SSH credential, plus a mounted share under an allowed root; otherwise Blocked.
- **Test steps:**
  1. Log in as **admin**; open **Delivery targets → New target**; choose the SFTP kind; fill **Host**, **Port** 22, **Remote folder**, **SSH credential**; leave **Pinned host key** blank; save.
  2. Click **Test**; in the "Pin this host key?" dialog click **Pin this key**.
  3. Run a schedule using this target.
  4. Change the server's host key (or pin a wrong `SHA256:...` value) and Test again.
  5. Try deleting a target that a schedule uses.
- **Expected result:** First test reads the key and offers pinning (toast "Host key pinned"); later runs upload the file. A changed key makes the upload fail ("refused if the key changes"). Deleting a target in use is blocked with 409 "Used by schedule(s): ...".
- **Pass criteria:** Upload works with pinned key and is refused on mismatch.
- **Fail if:** Upload proceeds with a changed key or an in-use target is deleted.

#### TC-P9.2-06: Failed delivery, disabled target and schedule
- **Related phase/task (Req #):** Phase 9 / Task 9.2
- **Priority:** Medium
- **Preconditions:** Schedule using "qa-local".
- **Test steps:**
  1. Make the folder unwritable (or point a target at a non-existent path under the root), click **Run now**, open **Deliveries**.
  2. Untick **Enabled** on the target; open the schedule's edit form and look at **Deliver to**.
  3. Untick **Enabled** on the schedule and save.
- **Expected result:** Failed delivery recorded with Status failed and reason; the report itself is still generated. Disabled target shows "(disabled)" and cannot be chosen. Disabled schedule shows no upcoming scheduled run.
- **Pass criteria:** Failures visible, no crash.
- **Fail if:** Failure silently reported as delivered.

#### TC-P9.2-07: RBAC and audit for Report schedules
- **Related phase/task (Req #):** Phase 9 / Task 9.2
- **Priority:** High
- **Preconditions:** Users admin, operator, auditor; schedule exists.
- **Test steps:**
  1. Log in as **auditor**; open **Governance → Report schedules**.
  2. Check subtitle and action buttons; open **Deliveries** from the row menu.
  3. Log in as **operator**; try to open Report schedules via the sidebar and by URL.
  4. API as auditor: `curl -s -o /dev/null -w "%{http_code}" -X POST -H "Authorization: Bearer $TOKEN" http://192.168.2.190:5010/api/report-schedules/<ID>/run`.
  5. As admin, create/edit/delete a schedule and target; open **Governance → Audit**.
- **Expected result:** Auditor sees "Recurring reports and where they are delivered (read only)", no **New schedule**/**New target**/**Run now**/Edit/Delete, but may view Deliveries. Operator cannot access the page (hidden/denied). Auditor API run returns 403. Admin mutations appear in Audit.
- **Pass criteria:** As above.
- **Fail if:** Auditor or operator can mutate, or mutations are not audited.

## 5.10 Phase 10: Scale-out and OT

Conventions: UI = http://192.168.2.190:5000 ; API = http://192.168.2.190:5010/api. Lab-only data: node names `qa-remote-01`, `qa-regional-01`, `qa-ot-edge-01`; remote host "QA-REMOTE-01" (docker-capable lab VM); lab device `<LAB_LINUX_IP>`. Never assign or mark production devices. Tokens are written `<NODE_TOKEN>` / `<ADMIN_JWT>` (never record real values in this document).

### Task 10.1: Distributed (remote) pollers

#### TC-P10.1-01: Create a remote node, token shown once, Pollers page visible
- **Related phase/task (Req #):** Phase 10 / Task 10.1 (RFP #43, #44)
- **Priority:** High
- **Preconditions:** Admin account; no node named `qa-remote-01`.
- **Test steps:**
  1. Log in as **admin**.
  2. Open sidebar **Organisation -> Pollers** (page title "Pollers"; tabs **Nodes**, **Assignments**, **Device placement**).
  3. Click **Add poller**. Enter Name `qa-remote-01`, Role **Remote**, Upstream **Central server**, "If this node goes silent" **To upstream**, "Silent after (seconds)" 120, Authentication **Token**, Enabled on. Click **Save**.
  4. In the modal "Token for qa-remote-01" read the warning, click the copy button for the token, then click **Done**.
  5. Re-open the node row actions (Rotate token) and confirm the old token is not shown again anywhere (Edit modal, row).
- **Expected result:** Node row appears in "Poller nodes" with Role tag "Remote", Upstream "central", Status "Never seen". Modal shows a callout "This token is shown once" plus copy-ready commands (`docker compose ... docker-compose.remote-poller.yml up -d`). After **Done**, the token cannot be viewed again. Topology card lists the node under central.
- **Pass criteria:** Node created, token visible exactly once, status "Never seen" until a poller connects.
- **Fail if:** Token is retrievable later, node is missing, or page shows an error.

#### TC-P10.1-02: Node form validation (API and UI)
- **Related phase/task (Req #):** Phase 10 / Task 10.1
- **Priority:** Medium
- **Preconditions:** `qa-remote-01` exists (TC-P10.1-01). Admin JWT available as `<ADMIN_JWT>`.
- **Test steps:**
  1. Log in as **admin**, open **Organisation -> Pollers -> Nodes -> Add poller**.
  2. Enter Name `QA Remote 01` (capitals/spaces). Observe the help text "Lower-case letters, digits and '-'" and try **Save**.
  3. Enter Name `qa-remote-01` (duplicate) and **Save**.
  4. Choose Authentication **Mutual TLS** and leave "Client certificate CN" empty; check Save state.
  5. Choose Role **OT edge**; confirm the Upstream and failover fields are replaced by "Diode transport" and the info callout about data diodes.
  6. API test (negative cases):
     `curl -s -o /dev/null -w "%{http_code}\n" -X POST http://192.168.2.190:5010/api/pollers/nodes -H "Authorization: Bearer <ADMIN_JWT>" -H "Content-Type: application/json" -d '{"name":"Bad Name","role":"remote"}'`
     `... -d '{"name":"qa-x","role":"remote","failover_mode":"bogus"}'`
     `... -d '{"name":"qa-remote-01","role":"remote"}'`
     `... -d '{"name":"qa-x","role":"remote","auth_mode":"mtls"}'`
- **Expected result:** UI blocks or shows a danger callout for the invalid name, duplicate name ("A poller node with that name exists"), and missing CN. API returns 422 (bad name, bad failover_mode, mtls without CN) and 409 (duplicate name).
- **Pass criteria:** Every invalid request is rejected with the stated code and no node is created.
- **Fail if:** Any invalid node is saved, or a 500 is returned.

#### TC-P10.1-03: RBAC on the Pollers page and APIs
- **Related phase/task (Req #):** Phase 10 / Task 10.1
- **Priority:** High
- **Preconditions:** Accounts for admin, operator, auditor, and a read-only/viewer role if one exists. `qa-remote-01` exists.
- **Test steps:**
  1. Log in as **operator**. Open **Organisation -> Pollers**.
  2. Check the header buttons and the row action icons.
  3. Repeat as **auditor**.
  4. Repeat as a role that is neither admin/operator/auditor (if present): check whether the sidebar item exists.
  5. API test as operator: `curl -s -o /dev/null -w "%{http_code}\n" -X POST http://192.168.2.190:5010/api/pollers/nodes/<NODE_ID>/rotate-token -H "Authorization: Bearer <OPERATOR_JWT>"` and `curl ... -X POST http://192.168.2.190:5010/api/pollers/nodes -H "Authorization: Bearer <OPERATOR_JWT>" -H "Content-Type: application/json" -d '{"name":"qa-x","role":"remote"}'`; also `GET /api/pollers/nodes` as operator.
- **Expected result:** Operator and auditor see Nodes, Assignments and Device placement tabs read-only: no **Add poller**, no **OT public key** button, no Rotate token / Release lease / Edit / Delete / Download bundle icons, no row checkboxes in Device placement. Write APIs return 403; `GET /api/pollers/nodes` returns 200. Other roles have no access (403 or hidden item); exact sidebar visibility for them: Navigation not verified.
- **Pass criteria:** Only admin can mutate; operator and auditor can view.
- **Fail if:** A non-admin sees or can use any mutation control or API.

#### TC-P10.1-04: Remote poller enrols, heartbeats and reports data
- **Related phase/task (Req #):** Phase 10 / Task 10.1 (RFP #43)
- **Priority:** High
- **Preconditions:** QA-REMOTE-01 can reach http://192.168.2.190:5010 and has the `docker-compose.remote-poller.yml` and backend image. Node `qa-remote-01` exists with a fresh token (use **Rotate token** to get one). Lab device `<LAB_LINUX_IP>` is already in the NMS.
- **Test steps:**
  1. Log in as **admin**, open **Pollers -> Assignments -> Add**. Poller `qa-remote-01`, Scope **Device**, pick the lab device through "Find a device by name or IP", Priority 100, **Save**.
  2. On QA-REMOTE-01 run (token never echoed in shell history; use a file):
     `mkdir -p remote-poller && printf '%s' '<NODE_TOKEN>' > remote-poller/token && chmod 600 remote-poller/token`
     `POLLER_NODE=qa-remote-01 POLLER_UPSTREAM_URL=http://192.168.2.190:5010 docker compose -p nms_remote -f docker-compose.remote-poller.yml up -d`
  3. Wait about 60 s, press **Refresh** on the Pollers page. Click the node name to open its detail modal.
  4. Open the lab device's **Device Detail** page and read the badge near the header.
  5. API test (node auth): `curl -s -o /dev/null -w "%{http_code}\n" http://192.168.2.190:5010/api/collect/config -H "Authorization: Bearer <NODE_TOKEN>"` (expect 200) and the same without the header (expect 401).
- **Expected result:** Node Status becomes "Healthy", Version and Address are filled, "Link" shows tag "OK", "Devices" shows `1 / 1`. Detail modal shows "Last batch" relative time, "Recent batches" rows with Applied counts and no Error, and "Observation windows" rows. Device Detail badge reads "Polled by qa-remote-01" (accent tag, links to /pollers). Metrics for the device keep updating in the device graphs, polled from the remote host. Config call without a token returns 401.
- **Pass criteria:** Heartbeat, config and batch ingestion work and the badge reflects ownership.
- **Fail if:** Status stays "Never seen", batches show Error, the badge still says "central", or metrics stop.

#### TC-P10.1-05: Assignment precedence (device > longest subnet > group > central) and duplicate scope
- **Related phase/task (Req #):** Phase 10 / Task 10.1
- **Priority:** High
- **Preconditions:** Two nodes `qa-remote-01` and `qa-regional-01` (role Regional, upstream Central) exist. At least one lab device in a lab subnet, e.g. `<LAB_SUBNET_CIDR>` containing `<LAB_LINUX_IP>`, and one subnet group containing it.
- **Test steps:**
  1. As **admin**: **Pollers -> Assignments -> Add**: poller `qa-regional-01`, Scope **Subnet (CIDR)** `<LAB_SUBNET_CIDR>` (e.g. /24), **Save**.
  2. Add a second subnet rule for `qa-remote-01` with a longer prefix that still contains the lab device (e.g. /28 or /32 of `<LAB_LINUX_IP>`), **Save**.
  3. Open **Device placement**, search the device by IP, read the "Owner" and "Rule" columns.
  4. Add a Scope **Device** rule for `qa-regional-01` for the same device; **Refresh** the placement table.
  5. Try to add the identical Device rule again.
  6. Delete the device rule (trash icon, confirm **Delete**) and check placement again.
  7. Try Subnet value `10.0.0.1` (not CIDR) and `not-a-cidr`.
- **Expected result:** Step 3: owner is `qa-remote-01` (longest prefix). Step 4: owner changes to `qa-regional-01` (device rule wins). Step 5: error "That scope is already assigned to a poller" (409). Step 6: owner falls back to `qa-remote-01`. Step 7: error "Not a subnet in CIDR form" (422) and the Save is rejected.
- **Pass criteria:** Ownership follows device > longest-prefix subnet > group > central and duplicates/invalid CIDRs are rejected.
- **Fail if:** A shorter prefix or wrong rule owns the device, or duplicates are accepted.

#### TC-P10.1-06: Failover to upstream and recovery (poller.failover / poller.recovered audit)
- **Related phase/task (Req #):** Phase 10 / Task 10.1 (RFP #44)
- **Priority:** High
- **Preconditions:** TC-P10.1-04 passed; `qa-remote-01` Healthy with failover "To upstream" and "Silent after (seconds)" 120; the lab device is assigned to it. Auditor/admin can open the audit log (Navigation not verified; the exact audit-log page path is not covered by this section).
- **Test steps:**
  1. On QA-REMOTE-01 stop the poller: `docker compose -p nms_remote -f docker-compose.remote-poller.yml stop`.
  2. Note the time. In the UI open **Pollers -> Nodes**, keep pressing **Refresh**.
  3. After more than 120 s plus up to ~30 s watcher delay, check the node Status, the metric cards "Failed over" and "Not polled", then the lab device in **Device placement** (state filter **Failed over**) and the Device Detail badge.
  4. Check the audit log for action `poller.failover`.
  5. Restart: `docker compose -p nms_remote -f docker-compose.remote-poller.yml start`.
  6. Within ~1 minute check node Status, placement and badge again, and the audit log for `poller.recovered`.
  7. Repeat once with node Failover set to **None (wait)** (Edit, Save): stop the poller and observe.
- **Expected result:** After the silence window the node Status turns "Silent"; the device row shows tag "Failed over" and "Polling now" `central` (the upstream); the badge reads "Failed over to central"; central begins polling the device (new metrics arrive). `poller.failover` is audited. After restart, node returns to "Healthy", the device goes back to the node, badge returns to "Polled by qa-remote-01", `poller.recovered` is audited. With **None (wait)** the device shows "Not polled" and the badge "Not polled (qa-remote-01 offline)".
- **Pass criteria:** Failover and recovery occur within the stated window and both are audited.
- **Fail if:** The device is never polled during the outage in To-upstream mode, recovery does not hand it back, or audit entries are absent.

#### TC-P10.1-07: Local buffering when the link to central drops, ordered delivery after restore
- **Related phase/task (Req #):** Phase 10 / Task 10.1 (RFP #43)
- **Priority:** High
- **Preconditions:** `qa-remote-01` Healthy and polling the lab device from QA-REMOTE-01. Ability to block traffic from QA-REMOTE-01 to 192.168.2.190:5010 (lab firewall rule), not a production firewall.
- **Test steps:**
  1. On QA-REMOTE-01 block upstream: `sudo iptables -I OUTPUT -d 192.168.2.190 -p tcp --dport 5010 -j DROP`.
  2. Wait 5 to 10 minutes. The poller container must keep running (`docker ps`).
  3. Look at the local buffer: `ls -la remote-poller/` (SQLite file grows).
  4. In the UI open the node detail modal (node name) and the table row: check "Link", "Buffer". (The central view may show stale statistics while blocked; this is expected.)
  5. Remove the block: `sudo iptables -D OUTPUT -d 192.168.2.190 -p tcp --dport 5010 -j DROP`.
  6. Wait ~2 minutes; refresh the node detail. Check the "Recent batches" table and the lab device's metric graph for the blocked period.
- **Expected result:** During the outage the container stays up and data is stored locally (buffer file grows). After restore, the node detail shows "Buffered" draining to 0 items, "Upstream link" OK, several "Recent batches" rows (Applied counts), and the device graph shows data points with their original timestamps for the outage window (backfilled, in order). "Dropped (buffer full)" stays "none" as long as POLLER_BUFFER_MAX_MB (default 512) is not reached.
- **Pass criteria:** No data lost during a short outage; backfilled data arrives in time order.
- **Fail if:** The poller exits, the graph has a hole for the outage, or timestamps are all the reconnect time.

#### TC-P10.1-08: Lease protection (409), release lease, rotate token, disable node
- **Related phase/task (Req #):** Phase 10 / Task 10.1
- **Priority:** Medium
- **Preconditions:** `qa-remote-01` running on QA-REMOTE-01 and Healthy (instance holds the lease). Admin account.
- **Test steps:**
  1. API test (simulate a second instance of the same node, using the same token):
     `curl -s -w "\n%{http_code}\n" -X POST http://192.168.2.190:5010/api/collect/heartbeat -H "Authorization: Bearer <NODE_TOKEN>" -H "Content-Type: application/json" -d '{"instance_id":"qa-second-instance"}'`
     (body fields as accepted by the heartbeat schema; adjust to the HeartbeatIn model if 422).
  2. In the UI, **Pollers -> Nodes**: row for the node shows "lease conflict" tag after refresh; open the detail modal and read "Lease conflicts" and "Lease holder".
  3. Click the **Release lease** icon on the row. Expect toast "Lease released".
  4. Repeat the heartbeat curl from step 1; then restore the real poller (it will re-take the lease at its next heartbeat or be refused until released).
  5. Click **Rotate token**, copy the new token. On QA-REMOTE-01, without updating the token file, wait 1 to 2 minutes, then check `docker logs` and the node Status.
  6. Write the new token to `remote-poller/token`, restart the container, confirm Healthy again.
  7. Use the old token with `GET /api/collect/config` (expect 401).
  8. Edit the node, turn **Enabled** off, **Save**; check Status.
- **Expected result:** Step 1 returns 409 ("Another instance holds this poller node"). Release lease works and is audited as `poller_node.release_lease`; rotate is audited as `poller_node.rotate_token`. After rotation the old token gets 401 and the poller logs auth failures until the new token is deployed; then recovers. Disabled node shows Status "Disabled" and its devices fail over per its mode.
- **Pass criteria:** Exactly one instance per node; token rotation invalidates the old token immediately.
- **Fail if:** Two instances can poll the same node at once, the old token still works, or rotate/release are not audited.

#### TC-P10.1-09: Regional tier (remote -> regional -> central)
- **Related phase/task (Req #):** Phase 10 / Task 10.1 (multi-level setup)
- **Priority:** Medium
- **Preconditions:** Two docker-capable lab hosts or compose projects (regional relay host, remote host). Not verified in lab.
- **Test steps:**
  1. As **admin** create node `qa-regional-01` (Role **Regional**, Upstream Central server). Note the extra instruction in the token modal about POLLER_RELAY_PORT.
  2. Create `qa-remote-01` with Role **Remote** and **Upstream** `qa-regional-01`.
  3. Run the regional poller with POLLER_RELAY_PORT set and published; run the remote poller with POLLER_UPSTREAM_URL pointing at the regional relay.
  4. In the UI check the Topology card tree and the Upstream column. Open the remote node detail, then "Recent batches" "Via" column.
  5. Try to edit `qa-regional-01` so its upstream is `qa-remote-01` (loop); and try to set a node's Upstream to a Remote node.
  6. Failover: on `qa-remote-01` set "If this node goes silent" **To a named node** and choose "Fail over to" a node; check that OT edges are not offered as targets.
- **Expected result:** Tree shows central, qa-regional-01, qa-remote-01 nested; batches from the remote show a relay chain in "Via". Loop/invalid upstream attempts are rejected (422: "That upstream would create a loop", "A node's upstream must be a regional poller (or central)"). OT edges are not selectable failover targets (API: "Work cannot fail over to an OT edge").
- **Pass criteria:** Data from the remote arrives centrally via the regional node; invalid topologies are rejected.
- **Fail if:** Loops are accepted or data does not arrive via the relay.

#### TC-P10.1-10: Delete node and assignments cleanup; Device placement filters
- **Related phase/task (Req #):** Phase 10 / Task 10.1
- **Priority:** Low
- **Preconditions:** Node `qa-remote-01` with at least one assignment.
- **Test steps:**
  1. As **admin** open **Device placement**; use the Poller dropdown (All pollers / Central / node), State dropdown (Any state / Owned by a remote poller / Failed over / Not polled / OT without an edge) and the "Name or IP" search; verify each narrows the table.
  2. Go to **Nodes**, click **Delete** (trash) on `qa-remote-01`; read the confirm dialog "Delete this poller node?" and cancel, then confirm.
  3. Check **Assignments** and the lab device placement/badge.
- **Expected result:** Filters work. After deletion the node and its assignments disappear (cascade), the lab device returns to "central" and the badge to "Polled by central"; central polls it again.
- **Pass criteria:** Deletion leaves no orphan rules and no device left unpolled.
- **Fail if:** Orphan assignments remain or the device becomes "Not polled".

### Task 10.2: OT collection through a unidirectional gateway (data diode)

#### TC-P10.2-01: Create an OT edge, central public key, role restrictions
- **Related phase/task (Req #):** Phase 10 / Task 10.2 (RFP #45)
- **Priority:** High
- **Preconditions:** Admin account. Compose profile `ot` receiver may not yet be running.
- **Test steps:**
  1. Log in as **admin**, open **Organisation -> Pollers**. Click **OT public key**; in the modal "Central public key for OT edges" use the copy button and **Done**.
  2. Click **Add poller**: Name `qa-ot-edge-01`, Role **OT edge**, Diode transport **UDP datagrams** (or file option as listed in the form). Note the info callout. **Save**.
  3. Read the "OT edge qa-ot-edge-01 created" modal (steps, "Download bundle" instruction). Click **Done**.
  4. On the node row confirm: Upstream shows "diode -> central", Link "no return path", Failover "never"; no **Release lease** icon; **Download bundle** icon is present.
  5. API test: `curl -s http://192.168.2.190:5010/api/pollers/ot/public-key -H "Authorization: Bearer <ADMIN_JWT>"` returns a PEM public key identical to step 1.
  6. API test: try to use an OT edge on the 10.1 channel: `curl -s -w "%{http_code}" -X POST http://192.168.2.190:5010/api/collect/batch -H "Authorization: Bearer <OT_NODE_TOKEN_IF_ANY>" ...` and `GET /api/collect/config` (use the token if a token was issued).
  7. Try creating an OT edge with a Upstream/parent set via API: `-d '{"name":"qa-ot-bad","role":"ot_edge","parent_id":<NODE_ID>}'`; and a non-OT node with `"ot_transport":"udp"`.
- **Expected result:** Key shown as PEM; node created with OT badge "one-way". `/api/collect/*` as an OT edge returns 403 ("An OT edge is configured by a signed bundle, never online" / "sends one-way through the diode receiver"). API rejects OT edge with an upstream (422 "An OT edge reports straight to the central receiver") and non-OT node with a diode transport (422 "Only an OT edge has a diode transport").
- **Pass criteria:** OT edge cannot use the two-way protocol and cannot be given an upstream.
- **Fail if:** An OT edge can heartbeat/batch, or the invalid combinations are saved.

#### TC-P10.2-02: Export signed bundle (admin only) with validation and audit
- **Related phase/task (Req #):** Phase 10 / Task 10.2 (offline signed bundle)
- **Priority:** High
- **Preconditions:** `qa-ot-edge-01` exists; lab devices exist.
- **Test steps:**
  1. As **admin**, **Pollers -> Nodes**, click **Download bundle** on `qa-ot-edge-01` (modal "Signed bundle for qa-ot-edge-01").
  2. Transport **UDP datagrams**: leave "Receiver address (as seen from the OT side)" empty and check that **Sign and download** is disabled; then enter host `192.168.2.190`, "UDP port" 5515.
  3. Set "FEC group size" 8, "Expires after (days)" 30, "Forward syslog on UDP port" (optional), leave the key-rotation switch off, click **Sign and download**.
  4. Note the toast "Bundle downloaded" warning about secrets. Open the saved file locally and confirm it is JSON with a signature (do not share the file; it contains the stream key and SNMP communities).
  5. Switch Transport to **File drop**; check "Outbound folder on the edge" is required.
  6. Download again with the "Rotate the stream key" switch on; note the Bundle serial in the node detail ("Diode stream" section).
  7. API test, validation: `curl -s -w "%{http_code}" -X POST http://192.168.2.190:5010/api/pollers/nodes/<OT_NODE_ID>/ot-bundle -H "Authorization: Bearer <ADMIN_JWT>" -H "Content-Type: application/json" -d '{"transport":{"mode":"udp"}}'` and `{"fec_k":99}`; as operator `... -H "Authorization: Bearer <OPERATOR_JWT>" -d '{}'`; and against a remote node id.
  8. Check the audit log for `ot.bundle.export`.
  9. Log in as **operator** and confirm no **Download bundle** icon.
- **Expected result:** Bundle downloads as a file. Missing host/port -> 422 "A UDP transport needs the receiver host and port"; file mode without dir -> 422; `fec_k` > 64 -> 422; operator -> 403; non-OT node -> 400 "Only an OT edge node has a diode bundle". Bundle serial increases on each export. `ot.bundle.export` audit entry is recorded and contains no key material.
- **Pass criteria:** Signed bundle only for admins; validation enforced; audited.
- **Fail if:** Bundle is obtainable by non-admins, secrets appear in the audit entry, or serial does not increase.

#### TC-P10.2-03: Mark devices as OT zone; central/remote never poll them
- **Related phase/task (Req #):** Phase 10 / Task 10.2
- **Priority:** High
- **Preconditions:** A lab device `<LAB_LINUX_IP>` (not production) polled by central. `qa-ot-edge-01` exists but has no assignment yet.
- **Test steps:**
  1. As **admin**, open **Pollers -> Device placement**, search the device, tick its checkbox (aria-label "Select <name>").
  2. Click **Mark as OT (behind diode)**; note the toast "Marked 1 device(s) as OT".
  3. Read the device row: Zone, "Polling now", and the "Not polled" tag; overview card "OT without an edge" and state filter **OT without an edge**.
  4. Open the **Device Detail** page and read the badge.
  5. Wait one poll interval and check the device's metrics stop being updated by central.
  6. Add an assignment (Assignments tab -> **Add**) with Poller `qa-ot-edge-01`, Scope **Device** this device. Check placement.
  7. Select the device again, click **Clear OT zone**.
  8. API test as operator: `curl -s -o /dev/null -w "%{http_code}\n" -X PUT http://192.168.2.190:5010/api/pollers/ot/zone -H "Authorization: Bearer <OPERATOR_JWT>" -H "Content-Type: application/json" -d '{"device_ids":[<ID>],"zone":"ot"}'` and as admin with `"zone":"it"` and `"device_ids":[]`.
- **Expected result:** Step 3: device "Not polled", "OT without an edge" count 1, badge "Not polled (no OT edge)" (or "OT - one-way"). No central/remote polling for it. Step 6: owner becomes `qa-ot-edge-01` and the placement shows the edge as polling (data arrives only through the diode). Clear returns it to central polling; toast "Cleared OT zone on 1 device(s)". Operator -> 403; invalid zone or empty list -> 422.
- **Pass criteria:** OT devices are never polled by central or a remote poller, only by an OT edge.
- **Fail if:** Central keeps polling the OT device, or non-admin can change the zone.

#### TC-P10.2-04: Receiver ingests one-way, never replies (UDP)
- **Related phase/task (Req #):** Phase 10 / Task 10.2 (RFP #45)
- **Priority:** High
- **Preconditions:** Compose profile `ot` enabled (receiver service in docker-compose.yml, command `ot_receiver`, UDP 5515; container `nms_v3_ot_receiver`, check with `docker ps --filter name=nms_v3_ot_receiver`). A lab OT-edge host able to run `docker-compose.ot-edge.yml`, with bundle and central public key (TC-P10.2-02, TC-P10.2-01). Real diode hardware is not available: use a plain lab network path (not verified with a real diode).
- **Test steps:**
  1. Start the receiver: `docker compose --profile ot up -d ot_receiver`; confirm: `docker ps --filter name=ot_receiver` and `docker logs <receiver_container> --tail 20`.
  2. On the OT edge lab host place `bundle.json` and `central.pub` in `./ot-edge`, then `docker compose -f docker-compose.ot-edge.yml up -d`.
  3. While it runs, capture on the central host: `sudo tcpdump -ni any udp port 5515 -c 30` and verify packets only flow edge to receiver; also run `sudo tcpdump -ni any 'src 192.168.2.190 and dst port not 5010' -c 20` while the edge is sending and confirm no UDP back to the edge.
  4. In the UI, **Pollers -> Nodes**, click `qa-ot-edge-01` to open the detail modal; read "Diode stream" (Epoch, Last sequence, Received, Rebuilt by FEC, Lost packets, Gaps, Bad HMAC (dropped), Last message, Bundle serial) and "Recent batches" (Via).
  5. API test: `curl -s http://192.168.2.190:5010/api/pollers/nodes/<OT_NODE_ID>/ot-status -H "Authorization: Bearer <ADMIN_JWT>"` and check `"direction":"one-way"`, `"acknowledged":false`.
  6. Open the OT device's graphs and Device Detail.
- **Expected result:** Node Status "Healthy" with a "one-way" badge; Received and Last sequence increase; metrics and availability for the OT device appear in the NMS, delivered through the receiver. No reply datagrams from the receiver to the edge. `ot-status` returns direction one-way and acknowledged false.
- **Pass criteria:** OT data appears centrally without any acknowledgement on the wire.
- **Fail if:** The receiver emits any packet toward the edge, or no data arrives.

#### TC-P10.2-05: Packet loss, FEC recovery and gaps shown as "unknown", never "down"
- **Related phase/task (Req #):** Phase 10 / Task 10.2 (gap detection, availability)
- **Priority:** High
- **Preconditions:** TC-P10.2-04 passed with live data from an OT device (lab).
- **Test steps:**
  1. Induce small loss on the receiver host (lab only): `sudo tc qdisc add dev <IFACE> root netem loss 3%`; wait 5 minutes; read "Rebuilt by FEC" and "Lost packets" in the node detail.
  2. Remove it and create a sustained outage: `sudo iptables -I INPUT -p udp --dport 5515 -j DROP` for about 3 minutes, then `sudo iptables -D INPUT -p udp --dport 5515 -j DROP`.
  3. Wait ~1 minute (OT_REORDER_SECONDS default 2). Open the node detail: table with columns Sequences, From, To, Packets, Outcome; note rows with tag "Lost"; hover the tag.
  4. API test: `curl -s "http://192.168.2.190:5010/api/pollers/nodes/<OT_NODE_ID>/ot-gaps" -H "Authorization: Bearer <ADMIN_JWT>"`.
  5. Open the OT device's availability view/report for the period (Navigation to the availability screen not verified in this section) and look at the outage window. Also check the device was not recorded as having a down state change.
  6. Inject a bad frame: `printf 'junk' | nc -u -w1 192.168.2.190 5515`; check "Bad HMAC (dropped)" in the node detail.
- **Expected result:** Small random loss is repaired by FEC ("Rebuilt by FEC" grows). The outage produces gap rows (Lost); tooltip reads "Counted as unobserved (unknown), never as device down". Availability shows the window as unknown/unobserved, not down, and no false "down" state change or alert is generated. The junk packet increments "Bad HMAC (dropped)" (or is discarded) without affecting data.
- **Pass criteria:** Missing sequence ranges are unknown, never down; bad frames dropped.
- **Fail if:** Outage counts as downtime or raises device-down alerts, or the junk frame is accepted.

#### TC-P10.2-06: File-drop transport
- **Related phase/task (Req #):** Phase 10 / Task 10.2
- **Priority:** Medium
- **Preconditions:** A second OT edge `qa-ot-edge-02` with Diode transport file drop; receiver running with OT_DROP_DIR (default `/app/storage/ot_inbox`). A lab folder replicates files from the edge outbound folder to the receiver inbox (simulate with `rsync`/`cp` in one direction only).
- **Test steps:**
  1. As **admin** export a bundle for `qa-ot-edge-02` choosing Transport **File drop** and "Outbound folder on the edge" `/ot/outbox`; run the edge.
  2. Copy files one-way to the receiver drop directory (e.g. `docker cp` or a bind-mounted folder).
  3. In the UI open the node detail and verify counters and "Recent batches" (source via diode).
  4. Copy the same files a second time (replay) and observe counters.
  5. Corrupt a file (flip bytes) and copy it.
- **Expected result:** Items are ingested, counters rise. Replayed frames are not applied twice (no duplicate metric rows; dedupe by sequence/batch id). The corrupted file is rejected (Bad HMAC counter / error), data from other files unaffected.
- **Pass criteria:** File ingest works one-way and tolerates replay/corruption.
- **Fail if:** Duplicate data, crash of the receiver, or acceptance of the corrupted file.

#### TC-P10.2-07: Bundle security (tampering, rotation, expiry, key rotation)
- **Related phase/task (Req #):** Phase 10 / Task 10.2 (signed bundle, anti-rollback)
- **Priority:** High
- **Preconditions:** TC-P10.2-04 running edge; a lab copy of an older bundle (earlier serial) and the current one.
- **Test steps:**
  1. Stop the edge. Edit the current `bundle.json` (change one character in a payload field) and start the edge; read `docker logs nms_ot_edge`.
  2. Restore the original and start with a bundle signed by a different/unknown key (e.g. use `central.pub` from another lab instance).
  3. Start the edge with the older bundle (lower serial) after it has run with a newer one.
  4. Export a new bundle with "Rotate the stream key" on, but keep the old bundle running on the edge; check the receiver detail "Bad HMAC (dropped)" and node data freshness. Then deploy the new bundle and restart the edge.
  5. Export a bundle with "Expires after (days)" 1 and verify the expiry is enforced (only if the system clock can be moved on the lab edge host; otherwise mark blocked).
- **Expected result:** Tampered or wrongly signed bundles are refused by the edge (logged signature failure), older serials are refused (anti-rollback). After key rotation the old edge's frames are dropped and counted as Bad HMAC until the new bundle is installed, then data resumes. Expired bundle is refused.
- **Pass criteria:** Only the current, correctly signed bundle is accepted.
- **Fail if:** A modified or rolled-back bundle runs, or the old key continues to be accepted after rotation.

#### TC-P10.2-08: OT node persistence across restart and RBAC on read endpoints
- **Related phase/task (Req #):** Phase 10 / Task 10.2
- **Priority:** Medium
- **Preconditions:** `qa-ot-edge-01` has received data (TC-P10.2-04), gap rows exist (TC-P10.2-05).
- **Test steps:**
  1. Restart the receiver: `docker compose --profile ot restart ot_receiver`.
  2. Reopen the node detail; compare Epoch, Last sequence, Received, Gaps with the values before.
  3. Confirm data continues to arrive and no false gap covers the restart window beyond the actual downtime (a gap during receiver downtime is expected and is "Lost"/unknown).
  4. As **auditor** and **operator** open **Pollers**, click the OT node name and view the detail; confirm no bundle/rotate controls. API: `GET /api/pollers/nodes/<OT_NODE_ID>/ot-status` and `/ot-gaps?...` as operator (expect 200); `GET /api/pollers/ot/public-key` as operator (expected per route role; record the actual status).
- **Expected result:** Counters and gap history persist (stored in the database); streaming resumes; read-only users can view status and gaps but cannot export bundles or change zones.
- **Pass criteria:** State survives a restart; non-admins are read-only.
- **Fail if:** History is lost, or non-admins can export or change data.

## 6. End-to-end test scenarios

Each scenario reuses steps from the phase test cases above. Run them
after the individual cases for the tasks involved pass.

### E2E-01: New device → SNMP polling → database → API → UI

- **Related phase/task:** 1.1, 1.2, 6.1, 8.4
- **Priority:** High
- **Preconditions:** QA-LNX-01 answers `snmpget -v2c -c qa-public <LAB_LINUX_IP> 1.3.6.1.2.1.1.5.0` from the NMS host. Credential profile `QA-SNMP-v2c` exists. QA-LNX-01 is **not** in Inventory yet.
- **Test steps:**
  1. Log in as **qa-admin**.
  2. Open **Network → Inventory** and click **Add device**.
  3. Enter **IP address** `<LAB_LINUX_IP>`, **Hostname** `QA-LNX-01`, select `QA-SNMP-v2c`, click **Add device**.
  4. Wait one polling cycle (default 5 minutes; check the device's **Polling** tab for the actual interval).
  5. Click the device IP to open `/inventory/<id>`. Check the **Performance**, **Interfaces** and **Storage** tabs.
  6. Open the **Services** tab and click **Scan now**.
  7. Backend test: `docker exec -it nms_v3_db psql -U <db_user> -d nms_db_v3 -c "select metric_name, max(timestamp) from metrics where device_id=<id> group by 1 order by 2 desc limit 5;"`
  8. Refresh the browser (F5) on the device page.
- **Expected result:** Inventory shows QA-LNX-01 **Online** with the **SNMP** badge **on**. The **Name** column shows its hostname and the **Operating system** column is filled. **Performance** charts show CPU, memory and uptime points timestamped within the last cycle. **Services** lists at least **SSH** (port 22) with its banner and a "Last checked" time. The SQL returns rows whose `max(timestamp)` is within the last polling interval. All values remain after the refresh.
- **Pass criteria:** All of the following agree on the same device and time window: the Inventory status, the Performance charts, the Services table and the `metrics` rows.
- **Fail if:** The device stays **Offline** or "Pending poll" after 2 cycles, the charts are empty while DB rows exist, or the data disappears after the refresh.

### E2E-02: Unreachable device → alarm → recovery

- **Related phase/task:** 1.1, 2.1, 2.2, 5.1
- **Priority:** High
- **Preconditions:** E2E-01 passed. A webhook notification channel and policy that send to `<QA_WEBHOOK_URL>` exist (see the Task 5.1 cases). You have lab access to stop `snmpd` and to block ICMP on QA-LNX-01.
- **Test steps:**
  1. On QA-LNX-01 run `sudo systemctl stop snmpd` and `sudo iptables -I INPUT -s <NMS_HOST_IP> -j DROP`.
  2. Wait the down-detection time shown on the device's **Polling** tab (status checks), plus one cycle.
  3. Open **Operations → Alerts**.
  4. Wait one more cycle and refresh **Alerts**.
  5. On QA-LNX-01 run `sudo iptables -D INPUT -s <NMS_HOST_IP> -j DROP` and `sudo systemctl start snmpd`.
  6. Wait one cycle and refresh **Alerts** and **Inventory**.
- **Expected result:**
  - After step 2: Inventory shows QA-LNX-01 **Offline**, and exactly one active device-down alarm exists for it. No duplicate alarms are created.
  - After step 4: that same alarm's occurrence count rises and its last-seen time updates. The webhook listener logs one POST for the raise.
  - After step 6: the alarm clears and the device shows **Online** again. The listener logs a clear notification if the policy includes clears.
  - The poller keeps running throughout: `docker ps` shows `nms_v3_poller` **Up** with an unchanged start time.
- **Pass criteria:** There is one alarm for the whole outage, it clears on recovery, and the poller never restarts.
- **Fail if:** Duplicate alarms appear, the alarm never clears, the poller crashes or restarts, or other devices' polling stops.

### E2E-03: Threshold breach → hold → alarm → maintenance suppression

- **Related phase/task:** 2.1, 2.2, 3.1, 4.1
- **Priority:** High
- **Preconditions:** QA-LNX-01 is polled normally. The `stress-ng` package is installed on QA-LNX-01.
- **Test steps:**
  1. As **qa-admin**, create a CPU threshold for QA-LNX-01 with a set point of 50 %, as in the Task 2.2 cases.
  2. On QA-LNX-01 run `stress-ng --cpu 0 --timeout 900s`.
  3. Watch **Operations → Alerts** until the alarm appears.
  4. Create a maintenance window for QA-LNX-01 that starts now and lasts 30 minutes (IST), as in the Task 3.1 cases.
  5. Stop `stress-ng`, start it again, and watch **Alerts** for one hold period.
  6. Delete the maintenance window and the QA threshold.
- **Expected result:**
  - The alarm is raised only after the configured hold duration, not on the first breaching sample.
  - The alarm text and severity match the threshold's message and level.
  - While the maintenance window is active, no new alarm or notification is raised for QA-LNX-01.
  - Governance → **Audit** shows the threshold and maintenance create and delete events made by `qa-admin`.
- **Pass criteria:** The hold, the threshold message and the suppression all behave as configured, and the audit trail is complete.
- **Fail if:** The alarm fires before the hold time, fires during maintenance, or the audit events are missing.

### E2E-04: Discovery → services → device page → dashboard/report

- **Related phase/task:** 6.1, 9.1, 9.2
- **Priority:** Medium
- **Preconditions:** QA-WIN-01 (WinRM 5985) and QA-LNX-01 are in Inventory. A local report folder target exists (see the Task 9.2 cases).
- **Test steps:**
  1. Open **Network → Discovery**. Scan `<LAB_SUBNET>/28` with **Detect services and protocols** ticked.
  2. In the results table, read the **Services** column for both lab IPs.
  3. Open QA-WIN-01 from **Inventory** and open the **Services** tab.
  4. Create a dashboard containing a widget for QA-LNX-01 CPU (see the Task 9.1 cases).
  5. Run a report schedule now and open the produced file in the target folder.
- **Expected result:**
  - In the discovery results, QA-WIN-01 shows **winrm** (plus **wmi** and **smb** if open), and QA-LNX-01 shows **ssh**.
  - QA-WIN-01's **Services** tab lists **WinRM** on 5985 and role **Windows management**.
  - The dashboard widget shows current CPU values.
  - The report file exists in the folder with today's IST date and contains QA-LNX-01 rows.
- **Pass criteria:** The same services appear in the discovery results and on the device's **Services** tab, and the dashboard and report show the device's data.
- **Fail if:** The service results differ between the two views, or the report file is missing or empty.

### E2E-05: Remote poller outage → buffer → failover → recovery

- **Related phase/task:** 10.1
- **Priority:** Medium
- **Preconditions:** Run TC-P10.1 setup first: node `qa-remote-01` exists, QA-LNX-01 is assigned to it, and the remote poller container is running on QA-REMOTE-01.
- **Test steps:**
  1. Open **Organisation → Pollers** and confirm `qa-remote-01` is healthy and polls QA-LNX-01. The device page shows a "Polled by" badge.
  2. On QA-REMOTE-01, block the NMS host: `sudo iptables -I OUTPUT -d <NMS_HOST_IP> -j DROP`.
  3. Wait at least 150 seconds (failover after 120 s, plus about 30 s for re-planning).
  4. Refresh **Pollers** and the device page.
  5. Remove the block: `sudo iptables -D OUTPUT -d <NMS_HOST_IP> -j DROP`. Wait 2 minutes.
- **Expected result:**
  - During the block, the node shows as unhealthy and QA-LNX-01 is polled by its failover target (central). The "Polled by" badge reflects the failover target.
  - **Governance → Audit** shows `poller.failover`.
  - After the block is removed, the node returns to healthy, the badge shows `qa-remote-01` again, `poller.recovered` is audited, and the buffered results arrive with no gap in the device's charts.
- **Pass criteria:** The failover and recovery are both audited, and the device has no gap in data.
- **Fail if:** QA-LNX-01 shows **Offline** only because its remote node went silent, or the buffered data never arrives.

## 7. Not Ready for UI Testing / Blocked Tests

### Excluded by design (no test possible)

| RFP # | Item | Reason |
|---|---|---|
| 14 | E-mail and SMS notification channels | Excluded from scope; only reserved, disabled slots exist in the channel list |
| 22 | E-mail/SMS as time-of-day channels | Excluded; time-of-day routing is tested on the non-email channels (Task 5.1) |
| 24 | "Send over email" for dashboards/reports | Excluded; saving to a folder is tested (Tasks 9.1, 9.2) |
| 25 | Reports "sent by email to any recipient" | Excluded; folder/drive delivery is tested (Task 9.2) |
| 40 | Syslog messages sent by email or SMS | Whole item excluded |

### Phases 1-3

- Task 1.1: Per-component intervals for the interface level and storage are present, but no UI for a per-interface bulk edit was verified beyond the checkbox/bulk dialog ("Select interfaces" via `BulkPollingDialog`; not tested in this document). Maintenance integration with scheduler is tested in TC-P3.1-01.
- Task 1.1: The RFP calls for a "Polling section on device and group pages"; group page path (Groups → select group → Polling tab) was not click-verified in code (`GroupPanel.jsx` key `polling`).
- Task 1.2: Group/branch/location aggregation is available via API (`/api/metrics/aggregate`); a dedicated UI for group/branch/location aggregation was not found (Traffic page possibly partial; Navigation not verified).
- Task 1.2: Day/week/month/year button labels in `BandwidthPanel.jsx` not read; verify at runtime (TC-P1.2-04).
- Task 2.1: Parent from topology is offered as a link "Suggest from topology" in the device Thresholds tab; automatic parent derivation from topology_links was not verified.
- Task 2.1: Hold timers per severity (RFP) are implemented per source (settings table "Source / Raise (s) / Clear (s)"), not per severity.
- Task 2.2: "Override threshold" action on interface rows in DeviceDetail is on the Thresholds tab (Override/Change), not on the Interfaces tab rows.
- Task 3.1: "Maintenance" badge in Topology status colours not verified (badge found only in Inventory card and DeviceDetail).
- Task 3.3: RFP report sections for link SLA (`reports/data.py`) were not checked; no report test case written.
- Task 3.2: Email/SMS breach notifications are out of scope.

### Phases 4-5

- Email and SMS notification channels: not implemented anywhere (only reserved, disabled slots in the channel registry); RFP #14/#22 email and SMS parts are Excluded.
- Aggregation links (`link_group` scope) in Rules (4.1a): depends on Task 3.3 link groups being populated; test only if link groups exist.
- Rule engine based on rollups (4.1/4.2 "raw or rollups"): depends on Task 1.2 rollup data; hour-of-week baselines need >= 1 week of history for realistic results (use Rolling for QA).
- Time-based cases (4.4 overdue, 5.1 escalation delay, 4.2 sigma breach) require waits of several minutes and a controllable lab alarm source.
- Script channel (5.1) needs an operator with shell access to the notifier container to place the script; path is container-internal.
- SNMP trap channel needs a lab trap receiver (<QA_TRAP_HOST>) and Telnet needs a lab telnetd target (<LAB_TELNET_IP>).
- (Resolved) Ping/traceroute UI (5.2): **Network → Topology → Network map** → click a device node → **Ping device** / **Trace route**.
- Activity/notes timeline for an alarm (4.4): UI element to view the history was not confirmed; use the API.

### Phases 6-7

- GraphML export (Task 7.1 target) has no option in the Export dropdown (only NMS map XML and draw.io): not testable.
- Model-specific faceplate/fan/PSU tests (TC-P7.3-03) need a lab device with a matching template and ENTITY/ENVMON sensors; the stated lab set has neither.
- CDP/FDP/SONMP/BRIDGE-MIB coverage needs network gear (or snmpsim) in the lab; only LLDP/ARP on Linux is realistic.
- JMX, SOAP/REST, LDAP/Kerberos, SMTP, POP3 detection need dedicated lab services; only SSH/HTTP/WinRM verified with current lab hosts.
- (Resolved) Custom fields are defined from **Network → Inventory → Custom fields**.
- (Resolved) Discovery page is **Network → Discovery** in the sidebar (hidden for group-restricted accounts). The Topology discovery button label remains unverified.

### Phases 8-9

- Cisco IP SLA, Juniper RPM, Huawei NQA probes (TC-P8.1-01/03 vendor rows) need vendor hardware with configured probes.
- CBQoS (TC-P8.2-01, 02, 04) needs Cisco hardware with a nested service-policy.
- TC-P8.3-01/02/06 need the lab vCenter and read-only account; Nutanix, XenServer and KVM have no lab target listed, so are not covered.
- TC-P8.4-06 needs outbound Cisco EoX API access and credentials.
- TC-P9.2-05 needs an SFTP server and an SMB/NFS mount.
- Email delivery and email schedule slot are intentionally unavailable (not tested beyond being disabled).

### Phase 10

- mTLS authentication (Authentication "Mutual TLS" / "Token or mutual TLS"): needs a TLS proxy that sets `X-Client-Cert-Verify` and `X-Client-Cert-CN`; none is configured. Only form validation (CN required) can be tested now.
- Real remote host across a WAN, and real diode hardware: not verified; lab uses a docker VM and a plain network path, so diode-specific behaviour (physical one-way) cannot be proven.
- TC-P10.1-09 (regional tier) needs two lab hosts; TC-P10.2-07 step 5 (bundle expiry) needs a movable clock on the lab edge host.
- Bundle contains stream key and SNMP communities: keep downloaded files out of the repository and test reports.

### Open questions for the product owner / developers

#### Phases 1-3

1. The RFP says the 5-minute tier is kept 90 days; code default is 35 days (`METRICS_RETENTION_5M_DAYS`), 1-hour 400 days (RFP: 13 months), 1-day 1825 days. Which values does the lab expect?
2. Is "Info" a valid selectable severity for threshold levels (UI severity scale has 5 names: Critical, Major, Minor, Warning, Info), or only the four-level set?
3. May the test lead approve stopping/restarting the `nms_v3_poller` and rollup containers (TC-P1.1-09, TC-P1.2-07)?
4. Does a "Delete" of an in-use threshold profile cascade, block, or require confirmation? (TC-P2.2-07 records observed behaviour.)
5. Do auditors need read access to Thresholds and Polling data via API (currently routes allow admin/operator only)?
6. Is a second interface available on the lab Linux target for the link-group tests?

#### Phases 4-5

1. Does a "Drop (noise)" classification leave an event record (Outcome "Recorded only") or discard it entirely?
2. Is "Evaluate now" counted as one of the N-of-M evaluations, or only scheduled runs?
3. Can an in-use notification channel be deleted, or is it blocked?
4. Which roles may open the Telnet console (assumed same as SSH: admin/operator)? Confirm in `ws_ssh.py`.
5. (Resolved) Alarm activity API is `GET /api/alerts/{id}/activity`.
6. Syslog UDP host port is `${SYSLOG_PORT:-514}`: confirm the value in `.env`; the live container is `nms_v3_syslog`.
7. Are the stakeholder "Record on" values only recorded, or does Task 5.1 deliver them when "Also the alarm’s assigned person or team" is on?

#### Phases 6-7

- Is the Discovery sidebar item named "Discovery"? (route not confirmed here.)
- Map/shape/asset endpoints use ACTION_ROLES (admin, operator, auditor): should auditor be able to create maps or upload images through the API? UI may hide this.
- The `/subnets` route redirects to `/groups`; the Subnets view is the Topology **Subnets** tab.
- Is GraphML export planned or dropped?
- How large a subnet is allowed without a confirmation prompt (threshold in Discovery.jsx not checked)?

#### Phases 8-9

- (Resolved) Credential type labels in **Access → Credentials**: **SNMP v2c**, **SNMP v3**, **SSH** (used for KVM), **VMware vCenter/ESXi**, **Nutanix Prism**, **Citrix XAPI**, **Cisco EoX API**.
- Delivery target **Kind** option texts (local/share/sftp) come from the API list `/report-targets/kinds`; exact display names not verified.
- Whether the Dashboard's fixed-filter editing sits in "Dashboard settings" (Filters section) was inferred from the settings modal.
- (Resolved) Operators do not see **Report schedules** in the sidebar; opening `/report-schedules` directly redirects them to the Dashboard (`/`).
- Which dashboard/KPI/virt/lifecycle actions are audited by name (action strings) was only confirmed for `lifecycle.import` and `dashboard.export`.

#### Phase 10

- Does the audit-log screen have a fixed navigation path? Not covered here: "Navigation not verified".
- Which roles besides admin/operator/auditor exist, and do they see the Pollers sidebar item?
- Does `GET /api/pollers/ot/public-key` allow operators, or admin only? (UI shows the button for admin only.)
- Heartbeat body fields for the lease curl in TC-P10.1-08: verify against HeartbeatIn.
- Availability screen path for confirming "unknown" time windows.

## 8. Test execution summary

Status values: Not Run / Pass / Fail / Blocked.

| Test Case ID | Title | Status | Actual result | Defect/reference |
|---|---|---|---|---|
| TC-P1.1-01 | Global polling interval is applied and inherited by a device | Not Run | | |
| TC-P1.1-02 | Most specific level wins (global < group < device < interface) | Not Run | | |
| TC-P1.1-03 | Interval bounds validation (UI and API) | Not Run | | |
| TC-P1.1-04 | Schedule profile with business hours (IST) changes the effective interval | Not Run | | |
| TC-P1.1-05 | Profile window crossing midnight and time window boundary | Not Run | | |
| TC-P1.1-06 | Profile in use cannot be deleted | Not Run | | |
| TC-P1.1-07 | RBAC for polling settings | Not Run | | |
| TC-P1.1-08 | Unreachable device keeps polling bounded (down-device circuit breaker) and does not block others | Not Run | | |
| TC-P1.1-09 | Per-device "Poll now" and persistence across poller restart | Not Run | | |
| TC-P1.1-10 | Audit trail of polling changes (integration) | Not Run | | |
| TC-P1.2-01 | Data retention panel shows the three summary tiers and a healthy summariser | Not Run | | |
| TC-P1.2-02 | Retention periods match the configured values | Not Run | | |
| TC-P1.2-03 | Series endpoint picks the tier from the requested span and every point has avg/min/max/last | Not Run | | |
| TC-P1.2-04 | Daily/weekly/monthly/yearly graph presets in the UI | Not Run | | |
| TC-P1.2-05 | Aggregation by interface, device, group, branch and location | Not Run | | |
| TC-P1.2-06 | Rebuild summaries (admin) with validation and audit | Not Run | | |
| TC-P1.2-07 | Summaries survive a rollup-worker outage (catch-up) | Not Run | | |
| TC-P2.1-01 | De-duplication with occurrence counter | Not Run | | |
| TC-P2.1-02 | Hold timers: raise after / clear after | Not Run | | |
| TC-P2.1-03 | Suppression rule hides matching alarms with a reason | Not Run | | |
| TC-P2.1-04 | Suppression rule "Drop" action and time window | Not Run | | |
| TC-P2.1-05 | Flood control rolls bursts into one summary alarm | Not Run | | |
| TC-P2.1-06 | Parent-child correlation folds child alarms under a down parent | Not Run | | |
| TC-P2.1-07 | Alert page filters and RBAC for alarm settings | Not Run | | |
| TC-P2.2-01 | Create a threshold profile with set/reset points, polarity and messages | Not Run | | |
| TC-P2.2-02 | Level validation (hysteresis, ordering, duplicates) | Not Run | | |
| TC-P2.2-03 | Four-level severity set | Not Run | | |
| TC-P2.2-04 | Global binding triggers alarm, hysteresis holds, then clears | Not Run | | |
| TC-P2.2-05 | Scope override: device overrides global; "Don't alarm"; remove override | Not Run | | |
| TC-P2.2-06 | Interface and disk level thresholds (labelled metrics) | Not Run | | |
| TC-P2.2-07 | Group scope, bulk apply and profile deletion rules | Not Run | | |
| TC-P2.2-08 | Preview ("Try it on") shows historic transitions without creating alarms | Not Run | | |
| TC-P2.2-09 | Threshold RBAC | Not Run | | |
| TC-P3.1-01 | Schedule a one-off window and see it take effect | Not Run | | |
| TC-P3.1-02 | End now, resume and delete | Not Run | | |
| TC-P3.1-03 | Recurring window (weekly, with end rule) and the 30-day calendar | Not Run | | |
| TC-P3.1-04 | Validation of the window form | Not Run | | |
| TC-P3.1-05 | Alarm-only window (polling continues) and component-level window | Not Run | | |
| TC-P3.1-06 | Maintenance excluded from availability/SLA | Not Run | | |
| TC-P3.1-07 | RBAC and scope for maintenance | Not Run | | |
| TC-P3.2-01 | Create an availability SLA and see standing per device | Not Run | | |
| TC-P3.2-02 | SLA form validation and duplicates | Not Run | | |
| TC-P3.2-03 | Performance targets and business-hours calendar | Not Run | | |
| TC-P3.2-04 | Early warning and breach alarms go through the alarm pipeline | Not Run | | |
| TC-P3.2-05 | Per-device SLA tab and period switch | Not Run | | |
| TC-P3.2-06 | SLA RBAC | Not Run | | |
| TC-P3.3-01 | Create a link group with primary and secondary interfaces | Not Run | | |
| TC-P3.3-02 | Link group validation | Not Run | | |
| TC-P3.3-03 | Combined vs per-link downtime figures | Not Run | | |
| TC-P3.3-04 | Per-link ISP target breach and maintenance exclusion | Not Run | | |
| TC-P3.3-05 | Link group on device page, edit, delete, RBAC | Not Run | | |
| TC-P4.1-01 | Create a metric rule with scope, aggregate and custom messages | Not Run | | |
| TC-P4.1-02 | Severity mapping and "information" never raises an alarm | Not Run | | |
| TC-P4.1-03 | N-of-M repeat counter and validation | Not Run | | |
| TC-P4.1-04 | Device filter and scope with live preview | Not Run | | |
| TC-P4.1-05 | Alarm-state condition rule | Not Run | | |
| TC-P4.1-06 | RBAC and delete cleanup for rules | Not Run | | |
| TC-P4.2-01 | Create a dynamic threshold profile | Not Run | | |
| TC-P4.2-02 | Validation of sigma parameters | Not Run | | |
| TC-P4.2-03 | Baseline series, recompute and sigma breach alarm | Not Run | | |
| TC-P4.2-04 | Baseline band drawn on device charts | Not Run | | |
| TC-P4.2-05 | Edit/delete profile, RBAC | Not Run | | |
| TC-P4.3-01 | Create a pushed event source and capture API key once | Not Run | | |
| TC-P4.3-02 | REST ingest, authentication and limits (API test) | Not Run | | |
| TC-P4.3-03 | Events tab on Alerts with category filters | Not Run | | |
| TC-P4.3-04 | Classification rules: drop noise, set severity and category | Not Run | | |
| TC-P4.3-05 | Polled source with JSONPath mapping and Test mapping tool | Not Run | | |
| TC-P4.3-06 | Event source RBAC and rotate key | Not Run | | |
| TC-P4.4-01 | Create team with members | Not Run | | |
| TC-P4.4-02 | Assignment rule auto-assigns a new alarm | Not Run | | |
| TC-P4.4-03 | Deadlines grid, due time and overdue flag | Not Run | | |
| TC-P4.4-04 | Alarm lifecycle actions and notes | Not Run | | |
| TC-P4.4-05 | Stakeholder rule records who should be told | Not Run | | |
| TC-P4.4-06 | Workflow RBAC and team deletion | Not Run | | |
| TC-P5.1-01 | Webhook channel create and "Send a test" | Not Run | | |
| TC-P5.1-02 | Email and SMS are reserved, not implemented | Not Run | | |
| TC-P5.1-03 | Policy with time windows routes to the correct channel | Not Run | | |
| TC-P5.1-04 | Escalation steps and stop-on-acknowledge | Not Run | | |
| TC-P5.1-05 | Throttle and max-per-hour | Not Run | | |
| TC-P5.1-06 | Script channel runs only allow-listed scripts | Not Run | | |
| TC-P5.1-07 | SNMP v2c trap forwarding | Not Run | | |
| TC-P5.1-08 | Pop-up and per-user audio alerts | Not Run | | |
| TC-P5.1-09 | Notification RBAC and audit | Not Run | | |
| TC-P5.2-01 | Telnet console beside SSH | Not Run | | |
| TC-P5.2-02 | SNMP walk / bulk walk with row cap | Not Run | | |
| TC-P5.2-03 | Continuous reachability monitor | Not Run | | |
| TC-P5.2-04 | Ping and traceroute streaming | Not Run | | |
| TC-P5.2-05 | Syslog filters: facility, app name, message ID, OS type | Not Run | | |
| TC-P5.2-06 | Saved syslog filters (private and shared) | Not Run | | |
| TC-P5.2-07 | Syslog access scope by group (RBAC) | Not Run | | |
| TC-P6.1-01 | Scan a single IP with "Detect services and protocols" (happy path) | Not Run | | |
| TC-P6.1-02 | Service detection off by default and services not saved for unknown IPs | Not Run | | |
| TC-P6.1-03 | Scan an unreachable address | Not Run | | |
| TC-P6.1-04 | Subnet and IP range scan with small lab target | Not Run | | |
| TC-P6.1-05 | Invalid input validation | Not Run | | |
| TC-P6.1-06 | CSV import without header (IP only) | Not Run | | |
| TC-P6.1-07 | CSV with header row mapped to custom fields (column mapper) | Not Run | | |
| TC-P6.1-08 | CSV file validation (size, unreadable, no IPs) | Not Run | | |
| TC-P6.1-09 | Services tab and manual "Scan now" on Windows host | Not Run | | |
| TC-P6.1-10 | RBAC on service scan and discovery | Not Run | | |
| TC-P6.1-11 | Audit trail for discovery scan | Not Run | | |
| TC-P6.2-01 | Run topology discovery now | Not Run | | |
| TC-P6.2-02 | Schedule dialog - view and save settings | Not Run | | |
| TC-P6.2-03 | Schedule field validation | Not Run | | |
| TC-P6.2-04 | RBAC on the Schedule dialog | Not Run | | |
| TC-P6.2-05 | Link legend and confidence/protocol display | Not Run | | |
| TC-P6.2-06 | Subnets tab - learned and manual subnets | Not Run | | |
| TC-P6.2-07 | Aged-out links disappear (integration) | Not Run | | |
| TC-P6.2-08 | Audit of discovery settings | Not Run | | |
| TC-P7.1-01 | Place free shapes on the canvas | Not Run | | |
| TC-P7.1-02 | Vendor stencils | Not Run | | |
| TC-P7.1-03 | Image upload - valid and invalid | Not Run | | |
| TC-P7.1-04 | Multiple maps - create, switch, edit, delete | Not Run | | |
| TC-P7.1-05 | Export map as NMS XML and draw.io | Not Run | | |
| TC-P7.1-06 | Import map XML (new map and replace) | Not Run | | |
| TC-P7.1-07 | Clear the canvas | Not Run | | |
| TC-P7.1-08 | RBAC on maps | Not Run | | |
| TC-P7.1-09 | Integration - Add subnet and device links on a custom map | Not Run | | |
| TC-P7.2-01 | Open Geo tab and offline basemap | Not Run | | |
| TC-P7.2-02 | Create site with coordinates | Not Run | | |
| TC-P7.2-03 | Place device on a site and by coordinates | Not Run | | |
| TC-P7.2-04 | Site links | Not Run | | |
| TC-P7.2-05 | Fill coordinates from device location | Not Run | | |
| TC-P7.2-06 | Tile source setting (None / Local tile folder / Tile server URL) | Not Run | | |
| TC-P7.2-07 | RBAC on Geo | Not Run | | |
| TC-P7.3-01 | Panel tab with generic port grid | Not Run | | |
| TC-P7.3-02 | Empty state when no interfaces | Not Run | | |
| TC-P7.3-03 | Model-specific faceplate with fans and power supplies | Not Run | | |
| TC-P7.3-04 | Panel auto-refresh and tab navigation | Not Run | | |
| TC-P7.3-05 | Panel read access for auditor and restricted users | Not Run | | |
| TC-P8.1-01 | WAN QoS page shows vendor probes and NMS ICMP probes | Not Run | | |
| TC-P8.1-02 | Filters, search and the NMS ICMP toggle | Not Run | | |
| TC-P8.1-03 | Device "WAN QoS" tab, time window and failing probe | Not Run | | |
| TC-P8.1-04 | WAN QoS API validation and RBAC | Not Run | | |
| TC-P8.1-05 | Group-restricted user sees only permitted devices' probes | Not Run | | |
| TC-P8.2-01 | "QoS policies" tab shows policy to class hierarchy per interface and direction | Not Run | | |
| TC-P8.2-02 | Per-class chart (pre-policy, post-policy, dropped) | Not Run | | |
| TC-P8.2-03 | Device without CBQoS and non-Cisco device | Not Run | | |
| TC-P8.2-04 | Policy structure change is picked up | Not Run | | |
| TC-P8.2-05 | QoS API validation and RBAC | Not Run | | |
| TC-P8.3-01 | Add a VMware connection, test it, poll it | Not Run | | |
| TC-P8.3-02 | Hypervisor to VM tree, filter, rollups | Not Run | | |
| TC-P8.3-03 | Connection form validation | Not Run | | |
| TC-P8.3-04 | Unreachable endpoint and wrong credentials | Not Run | | |
| TC-P8.3-05 | RBAC for the Virtualization page | Not Run | | |
| TC-P8.3-06 | Device "Virtual machines" / "Virtual host" tab and Inventory link | Not Run | | |
| TC-P8.3-07 | Delete a connection and persistence | Not Run | | |
| TC-P8.4-01 | Device "Hardware" tab shows serial, model and modules | Not Run | | |
| TC-P8.4-02 | Add a lifecycle record, validation and duplicates | Not Run | | |
| TC-P8.4-03 | CSV import with dry-run check, then import | Not Run | | |
| TC-P8.4-04 | Devices by lifecycle status and summary cards | Not Run | | |
| TC-P8.4-05 | Inventory lifecycle filter, N-days filter, columns and CSV export | Not Run | | |
| TC-P8.4-06 | Cisco EoX sync (integration) | Not Run | | |
| TC-P8.4-07 | Lifecycle RBAC and audit (API test) | Not Run | | |
| TC-P9.1-01 | Predefined dashboards open and export | Not Run | | |
| TC-P9.1-02 | Clone predefined, then create a dashboard | Not Run | | |
| TC-P9.1-03 | Add each widget type, drag, resize, persist | Not Run | | |
| TC-P9.1-04 | Widget options, thresholds and filter bar | Not Run | | |
| TC-P9.1-05 | KPI definition with green/amber/red zones | Not Run | | |
| TC-P9.1-06 | KPI widget on a dashboard, sharing and visibility | Not Run | | |
| TC-P9.1-07 | Dashboard and KPI API validation, RBAC, audit | Not Run | | |
| TC-P9.2-01 | Create a local-folder delivery target and test it | Not Run | | |
| TC-P9.2-02 | Daily infrastructure summary schedule, Run now, delivery history | Not Run | | |
| TC-P9.2-03 | Schedule frequency options and validation | Not Run | | |
| TC-P9.2-04 | Other report kinds and formats, previous-period windows | Not Run | | |
| TC-P9.2-05 | SFTP and SMB/NFS-mounted delivery | Not Run | | |
| TC-P9.2-06 | Failed delivery, disabled target and schedule | Not Run | | |
| TC-P9.2-07 | RBAC and audit for Report schedules | Not Run | | |
| TC-P10.1-01 | Create a remote node, token shown once, Pollers page visible | Not Run | | |
| TC-P10.1-02 | Node form validation (API and UI) | Not Run | | |
| TC-P10.1-03 | RBAC on the Pollers page and APIs | Not Run | | |
| TC-P10.1-04 | Remote poller enrols, heartbeats and reports data | Not Run | | |
| TC-P10.1-05 | Assignment precedence (device > longest subnet > group > central) and duplicate scope | Not Run | | |
| TC-P10.1-06 | Failover to upstream and recovery (poller.failover / poller.recovered audit) | Not Run | | |
| TC-P10.1-07 | Local buffering when the link to central drops, ordered delivery after restore | Not Run | | |
| TC-P10.1-08 | Lease protection (409), release lease, rotate token, disable node | Not Run | | |
| TC-P10.1-09 | Regional tier (remote -> regional -> central) | Not Run | | |
| TC-P10.1-10 | Delete node and assignments cleanup; Device placement filters | Not Run | | |
| TC-P10.2-01 | Create an OT edge, central public key, role restrictions | Not Run | | |
| TC-P10.2-02 | Export signed bundle (admin only) with validation and audit | Not Run | | |
| TC-P10.2-03 | Mark devices as OT zone; central/remote never poll them | Not Run | | |
| TC-P10.2-04 | Receiver ingests one-way, never replies (UDP) | Not Run | | |
| TC-P10.2-05 | Packet loss, FEC recovery and gaps shown as "unknown", never "down" | Not Run | | |
| TC-P10.2-06 | File-drop transport | Not Run | | |
| TC-P10.2-07 | Bundle security (tampering, rotation, expiry, key rotation) | Not Run | | |
| TC-P10.2-08 | OT node persistence across restart and RBAC on read endpoints | Not Run | | |
| E2E-01 | New device → SNMP polling → database → API → UI | Not Run | | |
| E2E-02 | Unreachable device → alarm → recovery | Not Run | | |
| E2E-03 | Threshold breach → hold → alarm → maintenance suppression | Not Run | | |
| E2E-04 | Discovery → services → device page → dashboard/report | Not Run | | |
| E2E-05 | Remote poller outage → buffer → failover → recovery | Not Run | | |
