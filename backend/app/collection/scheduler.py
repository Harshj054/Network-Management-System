"""The per-object polling scheduler (RFP #18, #19).

Replaces the legacy "poll everything, sleep 30 s, repeat" loop with a queue
of jobs, one per (device, component, target set), each due at its own time:

* **Plan.** Every policy is resolved (app/collection/policy.py) into jobs.
  Interfaces or mounts that resolve to the same interval share a job; those
  with their own interval get one each, and are excluded from the device's
  catch-all job so nothing is written twice.
* **Queue.** A heap of due times. New jobs are spread across their first
  interval instead of all firing at once, and run at a fixed rate after
  that, so the period no longer stretches by the length of a cycle.
* **Dispatch.** Jobs run through their K2 collector under the same two
  semaphores the legacy loop used. A job still running when it comes due
  again is skipped and counted as an overrun, never stacked.
* **Re-plan.** On a settings change (Redis `polling_config`), at the next
  profile window boundary, and every five minutes regardless. A job whose
  interval shrinks is brought forward at once; one that grows keeps its
  already-scheduled run.
* **Results** are applied by a single writer task in small batches, so
  device rows and alert evaluation are never touched concurrently.
"""
from __future__ import annotations

import asyncio
import heapq
import json
import logging
import os
import time
import zlib
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Awaitable, Callable

from sqlalchemy import insert, select

from app.collection import apply as apply_mod
from app.core import realtime
from app.collection import contract
from app.collection.contract import (
    AVAILABILITY, COMPONENTS, INTERFACES, INVENTORY, PROCESSES, STORAGE, SYSTEM,
    TARGETED_COMPONENTS, VENDOR, CollectContext, CollectResult, DeviceRef,
)
from app.collection.policy import (
    DeviceScope, PolicyIndex, PolicyRow, ProfileDef, Resolution, WindowDef, resolve,
)
from app.core import windows

log = logging.getLogger("poller")

CONFIG_CHANNEL = "polling_config"
STATUS_KEY = "polling:status:{}"
SCHEDULER_KEY = "polling:scheduler"

# Down after this many consecutive failed pings, or this long failing,
# whichever comes first. Time-based so a device on a slow schedule is not
# left "up" for three of its intervals.
FAIL_THRESHOLD = 3
FAIL_SECONDS = 90
# After a failed ping, check again this soon (or at the normal interval if
# that is sooner) until the device is confirmed down.
RECHECK_SECONDS = 20
FULL_REPLAN_SECONDS = 300
WRITER_FLUSH_SECONDS = 1.0
WRITER_MAX_BATCH = 500
# The legacy loop's bounds on concurrent SNMP sessions and forked pings.
SNMP_CONCURRENCY = int(os.environ.get("POLLER_SNMP_CONCURRENCY", "512"))
PING_CONCURRENCY = int(os.environ.get("POLLER_PING_CONCURRENCY", "128"))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── Plan ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Snapshot:
    """Everything a plan is built from, loaded in one go."""
    devices: dict[int, DeviceRef]
    scopes: dict[int, DeviceScope]
    index: PolicyIndex


@dataclass(frozen=True)
class JobSpec:
    key: tuple
    device_id: int
    component: str
    targets: frozenset | None
    exclude: frozenset
    interval: int
    resolution: Resolution

    @property
    def label(self) -> str:
        if self.targets is None:
            return f"{self.component}:*"
        return f"{self.component}:" + ",".join(sorted(self.targets))


def build_jobs(snap: Snapshot, now: datetime) -> tuple[list[JobSpec], datetime | None]:
    """Resolve every device and component into jobs.

    Returns the jobs and the earliest instant any of them could resolve
    differently (a profile window boundary), when the plan must be rebuilt.
    """
    jobs: list[JobSpec] = []
    soonest: datetime | None = None

    def note(res: Resolution):
        nonlocal soonest
        if res.valid_until and (soonest is None or res.valid_until < soonest):
            soonest = res.valid_until

    for dev_id, dev in snap.devices.items():
        scope = snap.scopes.get(dev_id) or DeviceScope(device_id=dev_id)
        for component in COMPONENTS:
            collector = contract.REGISTRY.get(component)
            if collector is None:
                continue
            if collector.requires_snmp and not dev.snmp_community:
                continue
            base = resolve(snap.index, scope, component, None, now)
            note(base)
            excluded: set[str] = set()
            grouped: dict[int, tuple[set[str], Resolution]] = {}
            if component in TARGETED_COMPONENTS:
                for target in snap.index.device_targets(dev_id, component):
                    res = resolve(snap.index, scope, component, target, now)
                    note(res)
                    if res.interval == base.interval:
                        continue        # rides along with the catch-all job
                    excluded.add(target)
                    if res.interval is not None:
                        names, _ = grouped.setdefault(res.interval, (set(), res))
                        names.add(target)
            if base.interval is not None:
                jobs.append(JobSpec(
                    key=(dev_id, component, "*"), device_id=dev_id, component=component,
                    targets=None, exclude=frozenset(excluded), interval=base.interval,
                    resolution=base,
                ))
            for interval, (names, res) in grouped.items():
                frozen = frozenset(names)
                jobs.append(JobSpec(
                    key=(dev_id, component, tuple(sorted(frozen))), device_id=dev_id,
                    component=component, targets=frozen, exclude=frozenset(),
                    interval=interval, resolution=res,
                ))
    return jobs, soonest


def stagger(key: tuple, interval: int) -> float:
    """A stable offset in [0, interval) so jobs do not all start together."""
    return (zlib.crc32(repr(key).encode()) % max(interval * 1000, 1)) / 1000.0


# ── Runtime state ───────────────────────────────────────────────────────────

@dataclass
class Job:
    spec: JobSpec
    next_due: float                    # monotonic
    version: int = 0
    running: bool = False
    last_run_mono: float | None = None
    last_run_wall: datetime | None = None
    last_duration: float | None = None
    last_error: str | None = None
    last_method: str | None = None
    overruns: int = 0
    skipped: int = 0


@dataclass
class DeviceRuntime:
    fail_count: int = 0
    first_fail_at: datetime | None = None
    reachable: bool | None = None


def merge_plan(jobs: dict[tuple, Job], specs: list[JobSpec], now_mono: float) -> dict[tuple, Job]:
    """Carry run history into a new plan.

    Shrinking an interval takes effect at once: the job is pulled forward to
    `last run + new interval`. Growing one keeps the run already queued.
    """
    merged: dict[tuple, Job] = {}
    for spec in specs:
        old = jobs.get(spec.key)
        if old is None:
            merged[spec.key] = Job(spec=spec, next_due=now_mono + stagger(spec.key, spec.interval))
            continue
        old.version += 1
        if spec.interval != old.spec.interval and old.last_run_mono is not None:
            old.next_due = min(old.next_due, old.last_run_mono + spec.interval)
        old.spec = spec
        merged[spec.key] = old
    return merged


# ── Scheduler ───────────────────────────────────────────────────────────────

Loader = Callable[[], Awaitable[Snapshot]]


class Scheduler:
    def __init__(self, redis_client, *, alert_evaluator=None, availability_alarms: bool = False,
                 housekeeping: list[tuple[float, Callable[[], Awaitable[None]]]] = (),
                 loader: Loader | None = None,
                 mono: Callable[[], float] = time.monotonic,
                 clock: Callable[[], datetime] = utcnow):
        self.redis = redis_client
        self.alert_evaluator = alert_evaluator
        # Raise "Device unreachable" through K1 when availability says down
        # (step 2.0). Off by default so a scheduler built in a test does not
        # open alarms; poller_worker turns it on.
        self.availability_alarms = availability_alarms
        self._down_alarmed: set[int] | None = None
        self._down_loaded = 0.0
        self.housekeeping = list(housekeeping)
        self.loader = loader or load_snapshot
        self.mono = mono
        self.clock = clock

        self.jobs: dict[tuple, Job] = {}
        self.devices: dict[int, DeviceRef] = {}
        self.runtime: dict[int, DeviceRuntime] = defaultdict(DeviceRuntime)
        self.collector_state: dict[tuple[int, str], dict] = {}
        self.heap: list = []
        self._seq = 0
        self.results: asyncio.Queue = asyncio.Queue()
        self.wake = asyncio.Event()
        self.replan_requested = True
        self.next_replan_mono: float | None = None
        self.last_full_replan = 0.0
        self.ping_sem = asyncio.Semaphore(PING_CONCURRENCY)
        self.snmp_sem = asyncio.Semaphore(SNMP_CONCURRENCY)
        self._suppressed: set[int] = set()
        self._suppressed_parts: dict[int, frozenset[str]] = {}
        # Interface up/down history for link SLAs (Task 3.3).
        from app.sla.interface_state import InterfaceStateTracker
        self.interface_tracker = InterfaceStateTracker()
        self._suppressed_at = 0.0
        self._tasks: set[asyncio.Task] = set()
        self.pending_poll_now: set[int] = set()
        self.stopping = False

    # ── queue ──

    def _push(self, job: Job) -> None:
        self._seq += 1
        heapq.heappush(self.heap, (job.next_due, self._seq, job.spec.key, job.version))

    def _reschedule(self, job: Job, now: float) -> None:
        job.next_due += job.spec.interval
        if job.next_due <= now:
            # Fell behind (a long stall, or a run that overran): skip the
            # missed slots rather than firing them back to back.
            job.next_due = now + job.spec.interval
        job.version += 1
        self._push(job)

    def bring_forward(self, job: Job, due: float) -> None:
        if due < job.next_due:
            job.next_due = due
            job.version += 1
            self._push(job)
            self.wake.set()

    # ── planning ──

    async def replan(self) -> None:
        snap = await self.loader()
        now_mono, now = self.mono(), self.clock()
        specs, soonest = build_jobs(snap, now)
        removed_devices = set(self.devices) - set(snap.devices)
        self.devices = snap.devices
        self.jobs = merge_plan(self.jobs, specs, now_mono)
        self.heap = []
        for job in self.jobs.values():
            self._push(job)
        for dev_id in removed_devices:
            self.runtime.pop(dev_id, None)
            for k in [k for k in self.collector_state if k[0] == dev_id]:
                self.collector_state.pop(k, None)
        self.next_replan_mono = (
            now_mono + max((soonest - now).total_seconds(), 0.0) if soonest else None
        )
        self.replan_requested = False
        self.last_full_replan = now_mono
        for dev_id in list(self.pending_poll_now):
            self.poll_now(dev_id)
        self.pending_poll_now.clear()
        log.info(
            f"Polling plan: {len(self.jobs)} jobs over {len(self.devices)} devices"
            + (f"; next schedule change {soonest.isoformat()}" if soonest else "")
        )
        await self._publish_plan_status()

    def request_replan(self) -> None:
        self.replan_requested = True
        self.wake.set()

    def poll_now(self, device_id: int) -> int:
        now = self.mono()
        count = 0
        for job in self.jobs.values():
            if job.spec.device_id == device_id:
                self.bring_forward(job, now)
                count += 1
        return count

    # ── main loop ──

    async def run(self) -> None:
        self._spawn(self._writer_loop())
        self._spawn(self._config_listener())
        for every, fn in self.housekeeping:
            self._spawn(self._every(every, fn))
        while not self.stopping:
            await self.tick()
            await self._sleep_until_next()

    async def tick(self) -> None:
        now = self.mono()
        if (self.replan_requested
                or (self.next_replan_mono is not None and now >= self.next_replan_mono)
                or now - self.last_full_replan >= FULL_REPLAN_SECONDS):
            try:
                await self.replan()
            except Exception as e:
                log.error(f"Polling plan rebuild failed: {e!r}")
                self.replan_requested = False
                self.last_full_replan = now
        await self._refresh_suppressed()
        now = self.mono()
        while self.heap and self.heap[0][0] <= now:
            _, _, key, version = heapq.heappop(self.heap)
            job = self.jobs.get(key)
            if job is None or job.version != version:
                continue
            self._dispatch(job, now)

    def _dispatch(self, job: Job, now: float) -> None:
        spec = job.spec
        self._reschedule(job, now)
        if spec.device_id in self._suppressed or spec.component in self._suppressed_parts.get(
                spec.device_id, ()):
            # Maintenance (K3, Task 3.1): not run, no metrics, no transitions.
            job.skipped += 1
            return
        if job.running:
            job.overruns += 1
            log.debug(f"  overrun: {spec.label} on device {spec.device_id}")
            return
        dev = self.devices.get(spec.device_id)
        if dev is None:
            return
        if spec.component != AVAILABILITY:
            rt = self.runtime[spec.device_id]
            # Same gate as the legacy loop: do not spend SNMP timeouts on a
            # host that is not answering, unless it answers SNMP anyway.
            if rt.reachable is False and dev.snmp_status != "on":
                job.skipped += 1
                return
        job.running = True
        self._spawn(self._run_job(job, dev))

    async def _run_job(self, job: Job, dev: DeviceRef) -> None:
        spec = job.spec
        collector = contract.REGISTRY[spec.component]
        sem = self.ping_sem if spec.component == AVAILABILITY else self.snmp_sem
        ctx = CollectContext(
            device=dev, now=self.clock(), targets=spec.targets, exclude=spec.exclude,
            state=self.collector_state.setdefault((dev.id, spec.component), {}),
        )
        started = self.mono()
        timeout = max(120, spec.interval * 2)
        try:
            async with sem:
                ctx.now = self.clock()
                result = await asyncio.wait_for(collector.collect(ctx), timeout=timeout)
        except asyncio.TimeoutError:
            result = CollectResult(error=f"timed out after {timeout}s")
        except Exception as e:
            result = CollectResult(error=repr(e))
        finally:
            job.running = False
        job.last_run_mono = started
        job.last_run_wall = ctx.now
        job.last_duration = self.mono() - started
        job.last_error = result.error
        job.last_method = (result.extras or {}).get("method")
        await self.results.put((job, ctx.now, result))

    async def _sleep_until_next(self) -> None:
        now = self.mono()
        delay = 1.0
        if self.heap:
            delay = min(delay, max(self.heap[0][0] - now, 0.0))
        if self.next_replan_mono is not None:
            delay = min(delay, max(self.next_replan_mono - now, 0.0))
        self.wake.clear()
        try:
            await asyncio.wait_for(self.wake.wait(), timeout=max(delay, 0.01))
        except asyncio.TimeoutError:
            pass

    async def _refresh_suppressed(self) -> None:
        now = self.mono()
        if now - self._suppressed_at < 1.0:
            return
        self._suppressed_at = now
        try:
            at = self.clock()
            self._suppressed = await windows.suppressed_devices(at)
            self._suppressed_parts = await windows.suppressed_components(at)
        except Exception as e:
            log.warning(f"Suppression check failed, polling everything: {e!r}")
            self._suppressed = set()
            self._suppressed_parts = {}

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _every(self, seconds: float, fn) -> None:
        while not self.stopping:
            try:
                await fn()
            except Exception as e:
                log.warning(f"Housekeeping {getattr(fn, '__name__', fn)} failed: {e!r}")
            await asyncio.sleep(seconds)

    # ── settings changes and "poll now" ──

    async def _config_listener(self) -> None:
        if self.redis is None:
            return
        while not self.stopping:
            try:
                pubsub = self.redis.pubsub()
                await pubsub.subscribe(CONFIG_CHANNEL)
                async for message in pubsub.listen():
                    if message.get("type") != "message":
                        continue
                    self.handle_config_message(message.get("data"))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning(f"Polling config listener lost Redis ({e!r}); retrying")
                await asyncio.sleep(5)

    def handle_config_message(self, raw) -> None:
        try:
            msg = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        except Exception:
            msg = {"type": "config"}
        if msg.get("type") == "poll_now" and msg.get("device_id") is not None:
            dev_id = int(msg["device_id"])
            if not self.poll_now(dev_id):
                # A device added since the last plan: plan it, then poll it.
                self.pending_poll_now.add(dev_id)
                self.request_replan()
        else:
            self.request_replan()

    # ── results ──

    async def _writer_loop(self) -> None:
        while not self.stopping:
            batch = [await self.results.get()]
            deadline = self.mono() + WRITER_FLUSH_SECONDS
            while len(batch) < WRITER_MAX_BATCH:
                remaining = deadline - self.mono()
                if remaining <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(self.results.get(), timeout=remaining))
                except asyncio.TimeoutError:
                    break
            try:
                await self.process_batch(batch)
            except Exception as e:
                log.error(f"Applying {len(batch)} poll results failed: {e!r}")

    def decide_status(self, dev_id: int, current: str, result: CollectResult,
                      now: datetime) -> str:
        rt = self.runtime[dev_id]
        rt.reachable = bool(result.reachable)
        decided = (result.extras or {}).get("decided_status")
        if decided in ("up", "down"):
            # Phase 10: a remote poller or OT edge counted the failures
            # itself (it saw every ping); its decision is applied as-is.
            rt.fail_count = 0 if decided == "up" else FAIL_THRESHOLD
            rt.first_fail_at = None if decided == "up" else (rt.first_fail_at or now)
            return decided
        if result.reachable:
            rt.fail_count = 0
            rt.first_fail_at = None
            return "up"
        rt.fail_count += 1
        rt.first_fail_at = rt.first_fail_at or now
        failing_for = (now - rt.first_fail_at).total_seconds()
        if rt.fail_count >= FAIL_THRESHOLD or failing_for >= FAIL_SECONDS:
            return "down"
        return current

    async def process_batch(self, batch: list) -> None:
        from app.core.database import AsyncSessionLocal
        from app.models.device import Device
        from app.models.metric import Metric

        # 1. Metric rows, one session per device as before, so a bad row
        #    loses only its own device's samples.
        by_device: dict[int, list[dict]] = defaultdict(list)
        for job, _, result in batch:
            for m in result.metrics:
                lbl = {k: (v.replace(chr(0), "") if isinstance(v, str) else v)
                       for k, v in m["labels"].items()}
                by_device[job.spec.device_id].append({**m, "labels": lbl})
        for dev_id, rows in by_device.items():
            async with AsyncSessionLocal() as session:
                try:
                    await session.execute(insert(Metric), rows)
                    await session.commit()
                except Exception as e:
                    log.warning(f"  Metrics insert failed for device {dev_id}: {e!r}")

        # 1b. Interface state transitions (Task 3.3).
        iface_rows = [m for job, _, result in batch if job.spec.component == INTERFACES
                      for m in result.metrics if m.get("metric_name") == "if_oper_status"]
        if iface_rows:
            try:
                await self.interface_tracker.observe(iface_rows)
            except Exception as e:
                log.warning(f"  Interface state tracking failed: {e!r}")

        # 2. Device rows.
        dev_ids = {job.spec.device_id for job, _, _ in batch}
        touched: dict[int, SimpleNamespace] = {}
        system_metrics: list[dict] = []
        alarm_metrics: list[dict] = []
        reachability: list[tuple] = []
        async with AsyncSessionLocal() as session:
            rows = (await session.execute(select(Device).where(Device.id.in_(dev_ids)))).scalars().all()
            devices = {d.id: d for d in rows}
            for job, at, result in batch:
                dev = devices.get(job.spec.device_id)
                if dev is None:
                    continue
                component = job.spec.component
                changed = False
                if component == AVAILABILITY:
                    status = self.decide_status(dev.id, dev.status, result, at)
                    changed |= apply_mod.apply_status(session, dev, status, at)
                    changed |= apply_mod.apply_ttl_guess(dev, result.ttl)
                    if not result.reachable and status != "down":
                        recheck = min(job.spec.interval, RECHECK_SECONDS)
                        self.bring_forward(job, self.mono() + recheck)
                    touched[dev.id] = SimpleNamespace(status=True)
                    reachability.append((dev.id, dev.status, bool(dev.is_critical), dev.label,
                                         dev.ip_address, at))
                    alarm_metrics.extend(result.metrics)
                elif component == SYSTEM:
                    changed |= apply_mod.apply_snmp_status(dev, bool(result.snmp_ok))
                    if result.snmp_ok:
                        # Answering SNMP keeps an ICMP-blocking host from
                        # being counted down, exactly as before.
                        rt = self.runtime[dev.id]
                        rt.fail_count = 0
                        rt.first_fail_at = None
                    system_metrics.extend(result.metrics)
                    alarm_metrics.extend(result.metrics)
                    touched.setdefault(dev.id, SimpleNamespace(status=False))
                elif component in (INTERFACES, STORAGE):
                    alarm_metrics.extend(result.metrics)
                elif component == INVENTORY and dev.snmp_status == "on":
                    changed |= apply_mod.apply_inventory(dev, (result.extras or {}).get("facts") or {})
                elif component == VENDOR:
                    changed |= apply_mod.apply_vendor(dev, result.extras or {})
                elif component == PROCESSES:
                    await apply_mod.apply_software(
                        session, dev, (result.extras or {}).get("software") or [], at)
                else:
                    hook = getattr(contract.REGISTRY.get(component), "apply", None)
                    if hook is not None:
                        try:
                            async with session.begin_nested():
                                changed |= bool(await hook(session, dev, result, at))
                        except Exception as e:
                            log.warning(f"  {component} apply failed for device {dev.id}: {e!r}")
                if changed:
                    dev.updated_at = at
                ref = self.devices.get(dev.id)
                if ref is not None:
                    self.devices[dev.id] = replace(
                        ref, status=dev.status, snmp_status=dev.snmp_status,
                        device_type=dev.device_type)
            await session.commit()
            snapshot = {d.id: (d.ip_address, d.hostname, d.status) for d in devices.values()}

        # 3. Alarms. Reachability first, so a device that just went down is
        #    the parent its children's alarms fold under (Task 2.1).
        if self.availability_alarms and reachability:
            try:
                await self._availability_alarms(reachability)
            except Exception as e:
                log.error(f"  Availability alarm error: {e!r}")
        # Thresholds see system, interfaces, storage and availability rows.
        if self.alert_evaluator and alarm_metrics:
            device_map = {i: (SimpleNamespace(ip_address=ip), None)
                          for i, (ip, _, _) in snapshot.items()}
            try:
                await self.alert_evaluator(alarm_metrics, device_map, self.redis)
            except Exception as e:
                log.error(f"  Alert evaluation error: {e!r}")

        # 4. Live updates for the UI, in the shape the legacy loop published.
        if self.redis is not None:
            metrics_by_dev: dict[int, dict] = defaultdict(dict)
            for m in system_metrics:
                if not m.get("labels"):
                    metrics_by_dev[m["device_id"]][m["metric_name"]] = m["metric_value"]
            for dev_id in touched:
                if dev_id not in snapshot:
                    continue
                ip, hostname, status = snapshot[dev_id]
                await realtime.publish(self.redis, realtime.PollResult(
                    device_id=dev_id, ip_address=ip, hostname=hostname, status=status,
                    timestamp=self.clock().isoformat(), metrics=metrics_by_dev.get(dev_id, {})))
            await self._publish_job_status([job for job, _, _ in batch])

    async def _availability_alarms(self, items: list[tuple]) -> None:
        """"Device unreachable" while availability says down (K1, step 2.0).

        Critical for devices marked critical, Major for the rest (decision
        11). Reconciled against what is open rather than raised only on the
        transition, so devices already down when this runs are alarmed once
        and a restart does not raise them again.
        """
        from app.alarms.contract import AlarmEvent, Severity, clear_alarm, raise_alarm
        from app.core.database import AsyncSessionLocal
        from app.models.active_alert import ActiveAlert
        now = self.mono()
        if self._down_alarmed is None or now - self._down_loaded > 300:
            async with AsyncSessionLocal() as session:
                self._down_alarmed = set((await session.execute(
                    select(ActiveAlert.device_id).where(
                        ActiveAlert.source == "availability",
                        ActiveAlert.resolved_at.is_(None)))).scalars().all())
            self._down_loaded = now
        for dev_id, status, critical, label, ip, at in items:
            key = unreachable_key(dev_id)
            if status == "down" and dev_id not in self._down_alarmed:
                await raise_alarm(AlarmEvent(
                    source="availability", device_id=dev_id,
                    severity=Severity.CRITICAL if critical else Severity.MAJOR,
                    message=f"Device unreachable: {label} ({ip})", at=at,
                    rule_ref="unreachable", dedup_key=key), redis=self.redis)
                self._down_alarmed.add(dev_id)
            elif status == "up" and dev_id in self._down_alarmed:
                await clear_alarm(key, at, f"Device reachable again: {label} ({ip})",
                                  redis=self.redis)
                self._down_alarmed.discard(dev_id)

    # ── status for the API ──

    def job_status(self, job: Job) -> dict:
        spec, res = job.spec, job.spec.resolution
        now_mono, now = self.mono(), self.clock()
        return {
            "label": spec.label,
            "component": spec.component,
            "targets": sorted(spec.targets) if spec.targets is not None else None,
            "exclude": sorted(spec.exclude),
            "interval": spec.interval,
            "source": {"scope_type": res.scope_type, "scope_id": res.scope_id,
                       "policy_id": res.policy_id, "profile_id": res.profile_id},
            "window": res.window,
            "last_run": job.last_run_wall.isoformat() if job.last_run_wall else None,
            "next_run": (now + timedelta(seconds=max(job.next_due - now_mono, 0))).isoformat(),
            "duration_ms": round(job.last_duration * 1000) if job.last_duration is not None else None,
            "method": job.last_method,
            "overruns": job.overruns,
            "skipped": job.skipped,
            "error": job.last_error,
        }

    async def _publish_job_status(self, jobs: list[Job]) -> None:
        if self.redis is None or not jobs:
            return
        try:
            pipe = self.redis.pipeline()
            for job in jobs:
                key = STATUS_KEY.format(job.spec.device_id)
                if getattr(job, "remote", False):
                    # A remote poller's job: its own status record, if it sent one.
                    status = getattr(job, "status", None)
                    if not isinstance(status, dict) or not status.get("label"):
                        continue
                    pipe.hset(key, str(status["label"])[:200], json.dumps(status))
                else:
                    pipe.hset(key, job.spec.label, json.dumps(self.job_status(job)))
                pipe.expire(key, 86400)
            await pipe.execute()
        except Exception as e:
            log.debug(f"  Job status publish failed: {e!r}")

    async def _publish_plan_status(self) -> None:
        if self.redis is None:
            return
        try:
            by_device: dict[int, list[Job]] = defaultdict(list)
            for job in self.jobs.values():
                by_device[job.spec.device_id].append(job)
            pipe = self.redis.pipeline()
            for dev_id, jobs in by_device.items():
                key = STATUS_KEY.format(dev_id)
                pipe.delete(key)
                for job in jobs:
                    pipe.hset(key, job.spec.label, json.dumps(self.job_status(job)))
                pipe.expire(key, 86400)
            pipe.set(SCHEDULER_KEY, json.dumps({
                "mode": "v2", "jobs": len(self.jobs), "devices": len(self.devices),
                "planned_at": self.clock().isoformat(),
            }))
            await pipe.execute()
        except Exception as e:
            log.debug(f"  Plan status publish failed: {e!r}")


def unreachable_key(device_id: int) -> str:
    return f"availability:{device_id}:unreachable:"


# ── Loading ─────────────────────────────────────────────────────────────────

async def load_snapshot(device_ids: set[int] | None = None) -> Snapshot:
    """Devices, their SNMP communities, scopes and every policy, from the DB.

    `device_ids` restricts the plan to those devices (Phase 10: the central
    poller skips devices a remote poller or OT edge owns; a remote poller's
    config is built from the same function).
    """
    from app.core.access import load_membership
    from app.core.database import AsyncSessionLocal
    from app.core.security import decrypt_value
    from app.models.credential import Credential
    from app.models.device import Device
    from app.models.device_credential import device_credentials
    from app.models.polling import PollingPolicy, PollingProfile
    from app.models.subnet_group import SubnetBranch, SubnetBranchDevice

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            select(Device, Credential)
            .join(device_credentials, Device.id == device_credentials.c.device_id, isouter=True)
            .join(Credential, Credential.id == device_credentials.c.credential_id, isouter=True)
            .order_by(Device.id)
        )).all()
        policies = (await session.execute(select(PollingPolicy))).scalars().all()
        profiles = (await session.execute(select(PollingProfile))).scalars().all()
        membership = await load_membership(session)
        branch_parent = dict((await session.execute(
            select(SubnetBranch.id, SubnetBranch.parent_id))).all())
        branch_of = {(g, d): b for g, d, b in (await session.execute(
            select(SubnetBranchDevice.group_id, SubnetBranchDevice.device_id,
                   SubnetBranchDevice.branch_id))).all()}

        devices: dict[int, Device] = {}
        communities: dict[int, str] = {}
        for dev, cred in rows:
            devices.setdefault(dev.id, dev)
            if (dev.id not in communities and cred is not None
                    and cred.type in ("snmp_v2c", "snmp_v3") and cred.community_string):
                try:
                    communities[dev.id] = decrypt_value(cred.community_string)
                except Exception:
                    communities[dev.id] = cred.community_string
        # The legacy loop's first-install behaviour: with no SNMP credential
        # linked anywhere, every device is tried with "public".
        if devices and not communities:
            communities = {d: "public" for d in devices}

        group_of = {d: g for g, members in membership.items() for d in members}
        refs: dict[int, DeviceRef] = {}
        scopes: dict[int, DeviceScope] = {}
        for dev_id, dev in devices.items():
            if device_ids is not None and dev_id not in device_ids:
                continue
            refs[dev_id] = DeviceRef(
                id=dev_id, ip=dev.ip_address, snmp_community=communities.get(dev_id),
                status=dev.status or "unknown", snmp_status=dev.snmp_status or "unknown",
                device_type=dev.device_type,
            )
            gid = group_of.get(dev_id)
            chain: list[int] = []
            b = branch_of.get((gid, dev_id)) if gid is not None else None
            while b is not None and b not in chain:
                chain.append(b)
                b = branch_parent.get(b)
            scopes[dev_id] = DeviceScope(device_id=dev_id, group_id=gid,
                                         branch_chain=tuple(chain),
                                         is_critical=bool(dev.is_critical))

        index = PolicyIndex.build(
            [PolicyRow(id=p.id, scope_type=p.scope_type, scope_id=p.scope_id,
                       component=p.component, target=p.target,
                       interval=p.interval_seconds, profile_id=p.profile_id,
                       enabled=p.enabled) for p in policies],
            [profile_def(p) for p in profiles],
        )
    return Snapshot(devices=refs, scopes=scopes, index=index)


def profile_def(p) -> ProfileDef:
    return ProfileDef(
        id=p.id, name=p.name, tz=p.timezone, default_interval=p.default_interval_seconds,
        windows=tuple(WindowDef(name=w.name, days=w.days, start=w.start_local,
                                end=w.end_local, interval=w.interval_seconds,
                                position=w.position) for w in p.windows),
    )


async def sweep_orphan_policies() -> int:
    """Delete policies whose device, group or branch no longer exists.

    Policies have no foreign key (their target table depends on scope_type),
    so nothing cascades. A leftover row is harmless -- no device, no job --
    but it would clutter the API and could re-attach to a reused id.
    """
    from sqlalchemy import delete, not_

    from app.core.database import AsyncSessionLocal
    from app.models.device import Device
    from app.models.polling import PollingPolicy
    from app.models.subnet_group import SubnetBranch, SubnetGroup

    removed = 0
    async with AsyncSessionLocal() as session:
        for scope_type, model in (("device", Device), ("group", SubnetGroup),
                                  ("branch", SubnetBranch)):
            result = await session.execute(
                delete(PollingPolicy)
                .where(PollingPolicy.scope_type == scope_type)
                .where(not_(PollingPolicy.scope_id.in_(select(model.id))))
            )
            removed += result.rowcount or 0
        await session.commit()
    if removed:
        log.info(f"  Removed {removed} polling policies of deleted objects")
    return removed
