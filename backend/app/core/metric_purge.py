"""Remove the metric history of deleted devices, in small batches.

`metrics` is by far the largest table (millions of rows; a device polled for a
week has thousands). It used to be tied to `devices` by ON DELETE CASCADE, so
deleting a device deleted its history inside the same transaction: a bulk
delete of a few hundred devices held the request open for minutes while
Postgres removed millions of rows.

The foreign key is gone (migration e5f6a7b8c9d0). A device is now deleted
immediately, and its samples are removed afterwards by this module, a batch at
a time with a commit after each, so no transaction is long and the poller's
inserts are never blocked for more than a moment.

Two callers:

* the devices API, right after a delete, for the ids it just removed;
* the poller, periodically, sweeping any samples whose device no longer
  exists. That catches a purge interrupted by a restart, and samples the
  poller itself wrote for a device that was deleted mid-cycle.

Recent samples go first, because the dashboard's live tiles read the last
hour or so of the table without joining `devices`; the long tail of older
history follows.
"""
import asyncio
import logging

from sqlalchemy import text

from app.core.database import AsyncSessionLocal

log = logging.getLogger(__name__)

BATCH_ROWS = 10_000
# Pause between batches, so a large purge yields disk time to everything else.
BATCH_PAUSE_SECONDS = 0.05
# The dashboard's widest unjoined window is a day; clear that part first.
RECENT_WINDOW = "1 day"

# Batches are picked by primary key, not ctid: `metrics` is partitioned by
# day (migration f2a3b4c5d6e7) and a ctid is only unique within one
# partition, so a ctid list would also delete unrelated rows that happen to
# sit at the same position in other days' partitions.
_PK = "timestamp, device_id, metric_name, label_hash"

_DELETE_RECENT = text(f"""
    DELETE FROM metrics
    WHERE ({_PK}) IN (
        SELECT {_PK} FROM metrics
        WHERE device_id = ANY(:ids)
          AND timestamp > now() - interval '{RECENT_WINDOW}'
        LIMIT :n
    )
""")

_DELETE_ANY = text(f"""
    DELETE FROM metrics
    WHERE ({_PK}) IN (
        SELECT {_PK} FROM metrics
        WHERE device_id = ANY(:ids)
        LIMIT :n
    )
""")

# The summary tiers carry the device's history too.
_ROLLUP_TABLES = ("metric_rollups_5m", "metric_rollups_1h", "metric_rollups_1d")
_ROLLUP_PK = "bucket, device_id, metric_name, label_hash"


def _delete_rollups(table: str):
    return text(f"""
        DELETE FROM {table}
        WHERE ({_ROLLUP_PK}) IN (
            SELECT {_ROLLUP_PK} FROM {table} WHERE device_id = ANY(:ids) LIMIT :n
        )
    """)

# Distinct device ids in `metrics`, found by hopping along the
# (device_id, timestamp) index one id at a time instead of reading the table:
# a few hundred index probes rather than a scan of millions of rows.
_ORPHAN_IDS = text("""
    WITH RECURSIVE ids AS (
        (SELECT device_id FROM metrics ORDER BY device_id LIMIT 1)
        UNION ALL
        SELECT (SELECT m.device_id FROM metrics m
                WHERE m.device_id > ids.device_id
                ORDER BY m.device_id LIMIT 1)
        FROM ids WHERE ids.device_id IS NOT NULL
    )
    SELECT device_id FROM ids
    WHERE device_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM devices d WHERE d.id = ids.device_id)
""")


async def _delete_in_batches(statement, ids: list[int], max_batches: int | None) -> tuple[int, bool]:
    """Run `statement` until it deletes less than a full batch.

    Returns (rows deleted, finished). `finished` is False when `max_batches`
    stopped it with rows still left.
    """
    total = 0
    batches = 0
    while True:
        async with AsyncSessionLocal() as session:
            result = await session.execute(statement, {"ids": ids, "n": BATCH_ROWS})
            await session.commit()
        deleted = result.rowcount or 0
        total += deleted
        batches += 1
        if deleted < BATCH_ROWS:
            return total, True
        if max_batches is not None and batches >= max_batches:
            return total, False
        await asyncio.sleep(BATCH_PAUSE_SECONDS)


async def purge_device_metrics(device_ids, max_batches: int | None = None) -> int:
    """Delete every metric sample of `device_ids`, recent ones first.

    Only call this for devices that no longer exist. `max_batches` bounds the
    work per call (counted separately for each of the two phases); the poller
    uses it so a sweep never holds up a poll cycle for long.
    """
    ids = sorted({int(i) for i in device_ids})
    if not ids:
        return 0
    recent, finished = await _delete_in_batches(_DELETE_RECENT, ids, max_batches)
    older = 0
    if finished:
        older, finished = await _delete_in_batches(_DELETE_ANY, ids, max_batches)
    rolled = 0
    if finished:
        for table in _ROLLUP_TABLES:
            n, _ = await _delete_in_batches(_delete_rollups(table), ids, max_batches)
            rolled += n
    return recent + older + rolled


async def purge_orphan_metrics(max_batches: int | None = None) -> int:
    """Delete samples belonging to devices that no longer exist."""
    async with AsyncSessionLocal() as session:
        ids = [r[0] for r in (await session.execute(_ORPHAN_IDS)).all()]
    if not ids:
        return 0
    return await purge_device_metrics(ids, max_batches=max_batches)


# Strong references to running purge tasks: the event loop keeps only weak
# ones, and a task that is garbage collected stops mid-purge.
_tasks: set[asyncio.Task] = set()


async def _purge_logged(ids: list[int]) -> None:
    try:
        deleted = await purge_device_metrics(ids)
        if deleted:
            log.info("Removed %d metric samples of %d deleted device(s)", deleted, len(ids))
    except Exception:
        # Not lost: the poller's periodic orphan sweep finishes the job.
        log.exception("Purging metrics of %d deleted device(s) failed; the poller will retry", len(ids))


def purge_in_background(device_ids) -> None:
    """Start removing the history of just-deleted devices without waiting."""
    ids = sorted({int(i) for i in device_ids})
    if not ids:
        return
    task = asyncio.get_running_loop().create_task(_purge_logged(ids))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def purge_orphan_rollups(max_batches: int | None = None) -> int:
    """Delete summary rows of devices that no longer exist.

    Raw samples age out in 30 days, rollups are kept for years, so a device
    deleted while its purge was interrupted would otherwise linger in the
    yearly view. Run by the rollup worker.
    """
    total = 0
    for table in _ROLLUP_TABLES:
        orphans = text(f"""
            WITH RECURSIVE ids AS (
                (SELECT device_id FROM {table} ORDER BY device_id LIMIT 1)
                UNION ALL
                SELECT (SELECT m.device_id FROM {table} m
                        WHERE m.device_id > ids.device_id
                        ORDER BY m.device_id LIMIT 1)
                FROM ids WHERE ids.device_id IS NOT NULL
            )
            SELECT device_id FROM ids
            WHERE device_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM devices d WHERE d.id = ids.device_id)
        """)
        async with AsyncSessionLocal() as session:
            ids = [r[0] for r in (await session.execute(orphans)).all()]
        if ids:
            n, _ = await _delete_in_batches(_delete_rollups(table), sorted(ids), max_batches)
            total += n
    return total
