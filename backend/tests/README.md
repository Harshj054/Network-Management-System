# Audit trail tests

These run against a real PostgreSQL database. Nothing here is mocked, because
everything worth testing is PostgreSQL behaviour: the advisory lock that stops
the chain forking under concurrent writers, the `BEFORE UPDATE OR DELETE`
trigger, the separate `TRUNCATE` guard, and JSONB round-tripping without
changing a hash. A fake database would pass tests that the real one fails.

## Setup

```bash
cd backend
createdb -U postgres -h localhost nms_audit_test
DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/nms_audit_test" \
  ./venv/bin/python -m alembic upgrade head
```

## Running

```bash
./venv/bin/python -m pytest tests -q
```

`conftest.py` points `DATABASE_URL` at `nms_audit_test` before anything
imports `app.core.config`, and refuses to start if the URL does not name a
test database. The suite truncates `audit_events` between tests, which
requires disabling the immutability trigger — so pointing it at a real
database would destroy the trail it is supposed to protect.

Override the target with `AUDIT_TEST_DATABASE_URL` if you need a different
host; the name must still contain `nms_audit_test`.

Takes around two minutes. Most of that is bcrypt and the deliberate
concurrency test, not slow queries.

**Do not run two copies at once against the same database.** The `clean`
fixture truncates `audit_events` between tests, so a second suite sharing the
database has its rows deleted mid-test and fails in the fixture with a
`DBAPIError` that looks nothing like the real cause. Point the second run at
its own database with `AUDIT_TEST_DATABASE_URL`.

## What each file holds

| File | Covers |
|---|---|
| `test_audit_canonical.py` | the hashed byte format: key order, timezones, which fields are covered, the pinned literal hash |
| `test_audit_capture.py` | automatic ORM capture: create/update/delete, before/after values, link changes, what is deliberately *not* captured |
| `test_audit_integrity.py` | the claims the UI makes: rollback safety, no secrets, chain verification, tamper detection, the database defences, concurrent writers |
| `test_audit_anchor.py` | truncation detection, which chain verification alone cannot do |
| `test_audit_wiring.py` | that capture cannot be forgotten by a new entry point |

## Three tests that are not what they look like

**`test_truncating_the_tail_is_not_detected_by_verification`** asserts that
verification *passes* on a truncated chain. It is not a bug being tolerated,
it is the documented limit of a hash chain, pinned so nobody later presents a
green verification badge as proof that no events are missing. Anchors are the
answer to that question, and `test_audit_anchor.py` covers them.

**`test_poller_status_churn_produces_no_events`** asserts that *nothing* is
recorded when a device's `status` flips. `poller_worker` rewrites that column
for every device on every 30-second cycle; auditing it would add thousands of
machine-authored rows a day and bury the handful a person caused. Keeping the
trail readable is a correctness property, not a nicety.

**`test_a_failed_audit_write_rolls_back_the_change`** asserts that a broken
audit path takes the user's change down with it. The friendlier behaviour —
commit the change, log the audit failure — produces exactly the silent
unrecorded change the feature exists to make impossible.

## Changing the hash format

`test_hash_is_stable_across_runs` pins a literal digest. If an edit to
`app/audit/canonical.py` makes it fail, every row already written has stopped
verifying. The fix is not to update the literal: it is a chain-version column
and a verifier that knows which rule applied to which range of `seq`.
