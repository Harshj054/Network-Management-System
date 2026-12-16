"""A remote or regional poller (Task 10.1).

Runs the same K2 scheduler and collectors as the central poller, on the
devices the central server assigns to this node, and differs only at the
two ends:

* **Plan in.** The plan's inputs (devices, credentials, policies, profiles,
  maintenance) come from `GET /api/collect/config`, cached in the local
  buffer so a restart with the link down keeps polling what it polled
  before.
* **Results out.** Instead of writing to a database, results become ingest
  items (app/pollers/ingest.py) in the local buffer, and a sender drains the
  buffer to `POST /api/collect/batch` in order, deleting a batch only once
  the upstream has stored it.

A heartbeat every HEARTBEAT_SECONDS renews the node's lease (the per-node
lock: a second instance with the same node is refused), reports health and
buffer depth, and carries this node's observation windows, including those
recorded while the link was down, so central availability counts them.

A **regional** node additionally listens for its child nodes (relay.py):
their batches are stored in the same buffer and forwarded upstream as-is,
so remote -> regional -> central keeps working when either hop drops.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import ssl
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from app.collection.contract import AVAILABILITY, SYSTEM
from app.collection.scheduler import RECHECK_SECONDS, Scheduler, Snapshot
from app.collection.policy import PolicyIndex
from app.core import http_client
from app.pollers.ingest import encode_item
from app.pollers.snapshot import from_config
from app.remote.buffer import Buffer

log = logging.getLogger("remote_poller")

VERSION = "10.1"
HEARTBEAT_SECONDS = 30
CONFIG_SECONDS = 60
FLUSH_SECONDS = 5
FLUSH_ITEMS = 2000
SEND_BATCHES = 20
MAX_BACKOFF = 60
MAX_RUNS_SENT = 20


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Settings:
    central_url: str
    node: str
    token: str
    storage: str = "/app/storage/remote"
    ca_file: str | None = None
    client_cert: str | None = None
    client_key: str | None = None
    verify_tls: bool = True
    buffer_max_bytes: int = 512 * 1024 * 1024
    relay_port: int | None = None
    relay_host: str = "0.0.0.0"
    relay_tls_cert: str | None = None
    relay_tls_key: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.environ.get("POLLER_TOKEN", "").strip()
        token_file = os.environ.get("POLLER_TOKEN_FILE")
        if not token and token_file and os.path.exists(token_file):
            token = open(token_file).read().strip()
        port = os.environ.get("POLLER_RELAY_PORT")
        return cls(
            central_url=os.environ["POLLER_UPSTREAM_URL"].rstrip("/"),
            node=os.environ["POLLER_NODE"].strip(),
            token=token,
            storage=os.environ.get("POLLER_STORAGE", "/app/storage/remote"),
            ca_file=os.environ.get("POLLER_CA_FILE") or None,
            client_cert=os.environ.get("POLLER_CLIENT_CERT") or None,
            client_key=os.environ.get("POLLER_CLIENT_KEY") or None,
            verify_tls=os.environ.get("POLLER_VERIFY_TLS", "true").lower() != "false",
            buffer_max_bytes=int(os.environ.get("POLLER_BUFFER_MAX_MB", "512")) * 1024 * 1024,
            relay_port=int(port) if port else None,
            relay_host=os.environ.get("POLLER_RELAY_HOST", "0.0.0.0"),
            relay_tls_cert=os.environ.get("POLLER_RELAY_TLS_CERT") or None,
            relay_tls_key=os.environ.get("POLLER_RELAY_TLS_KEY") or None,
        )


class UpstreamError(RuntimeError):
    pass


class Upstream:
    """The next hop up: the central API, or a regional poller's relay."""

    def __init__(self, s: Settings):
        self.base = s.central_url
        self.token = s.token
        ctx = ssl.create_default_context(cafile=s.ca_file) if s.ca_file else ssl.create_default_context()
        if not s.verify_tls:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        if s.client_cert:
            ctx.load_cert_chain(s.client_cert, s.client_key)
        self.context = ctx

    def headers(self, extra: dict | None = None) -> dict:
        h = {"User-Agent": f"nms-remote-poller/{VERSION}"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        h.update(extra or {})
        return h

    async def request(self, method: str, path: str, body: bytes | None = None,
                      headers: dict | None = None, timeout: float = 60) -> tuple[int, dict, bytes]:
        try:
            return await http_client.request(method, self.base + path, body=body,
                                             headers=headers if headers is not None else self.headers(),
                                             timeout=timeout, context=self.context)
        except Exception as e:  # network, TLS, timeout
            raise UpstreamError(f"{type(e).__name__}: {e}") from e

    async def json(self, method: str, path: str, obj=None) -> tuple[int, object]:
        body = json.dumps(obj).encode() if obj is not None else None
        h = self.headers({"Content-Type": "application/json"} if body else None)
        status, _, data = await self.request(method, path, body=body, headers=h)
        try:
            return status, json.loads(data or b"null")
        except ValueError:
            return status, {"raw": data[:200].decode(errors="replace")}


class RemoteScheduler(Scheduler):
    """The K2 scheduler with a buffer where the database would be."""

    def __init__(self, node: "RemoteNode"):
        super().__init__(None, loader=node.snapshot, availability_alarms=False)
        self.node = node

    async def _refresh_suppressed(self) -> None:
        # Maintenance comes with the config document (refreshed every
        # CONFIG_SECONDS); there is no database to ask.
        cfg = self.node.config or {}
        self._suppressed = set(cfg.get("suppressed") or ())
        self._suppressed_parts = {int(k): frozenset(v) for k, v in
                                  (cfg.get("suppressed_parts") or {}).items()}

    async def process_batch(self, batch: list) -> None:
        items = []
        for job, at, result in batch:
            spec = job.spec
            ref = self.devices.get(spec.device_id)
            status = None
            if spec.component == AVAILABILITY and ref is not None:
                # Decided here, where every ping is seen; central applies it.
                status = self.decide_status(ref.id, ref.status, result, at)
                if not result.reachable and status != "down":
                    self.bring_forward(job, self.mono() + min(spec.interval, RECHECK_SECONDS))
                self.devices[ref.id] = replace(ref, status=status)
            elif spec.component == SYSTEM and ref is not None:
                if result.snmp_ok:
                    rt = self.runtime[ref.id]
                    rt.fail_count = 0
                    rt.first_fail_at = None
                self.devices[ref.id] = replace(ref, snmp_status="on" if result.snmp_ok else "off")
            try:
                job_doc = self.job_status(job)
            except Exception:
                job_doc = None
            items.append(encode_item(spec.device_id, spec.component, spec.interval, at, result,
                                     status=status, job=job_doc))
        self.node.queue_items(items)


class RemoteNode:
    def __init__(self, s: Settings, upstream: Upstream | None = None, buffer: Buffer | None = None):
        self.s = s
        self.upstream = upstream or Upstream(s)
        self.buffer = buffer or Buffer(os.path.join(s.storage, f"{s.node}.sqlite3"),
                                       s.buffer_max_bytes)
        self.instance_id = uuid.uuid4().hex
        self.config: dict | None = self.buffer.get("config")
        self.lease_ok = True
        self.lease_message: str | None = None
        self.upstream_ok: bool | None = None
        self.last_upstream_error: str | None = None
        self.last_sent_at: str | None = None
        self.pending: list[dict] = []
        self.scheduler = RemoteScheduler(self)
        self.started = _now()
        now = self.started.isoformat()
        self.window = {"run_key": f"{s.node}-{self.instance_id[:12]}", "started_at": now,
                    "last_seen_at": now, "cycles": 0}
        self._backoff = 1.0
        self._stopping = False
        self._tick_runs()

    # plan
    async def snapshot(self) -> Snapshot:
        if not self.lease_ok or not self.config:
            return Snapshot(devices={}, scopes={}, index=PolicyIndex())
        if self.config.get("poll_interval_seconds"):
            os.environ["POLL_INTERVAL_SECONDS"] = str(self.config["poll_interval_seconds"])
        return from_config(self.config)

    def set_config(self, cfg: dict) -> bool:
        changed = (self.config or {}).get("assignment") != cfg.get("assignment") or \
            json.dumps(self.config, sort_keys=True, default=str) != json.dumps(cfg, sort_keys=True, default=str)
        self.config = cfg
        self.buffer.set("config", cfg)
        if changed:
            self.scheduler.request_replan()
        return changed

    async def fetch_config(self) -> bool:
        status, body = await self.upstream.json("GET", f"/api/collect/config?instance_id={self.instance_id}")
        if status == 409:
            self._lose_lease(body)
            return False
        if status != 200 or not isinstance(body, dict):
            raise UpstreamError(f"config: HTTP {status}")
        from_config(body)  # validate before adopting it
        self.set_config(body)
        return True

    def _lose_lease(self, body) -> None:
        if self.lease_ok:
            log.error("Another instance holds this poller node; polling paused")
        self.lease_ok = False
        self.lease_message = (body or {}).get("detail") if isinstance(body, dict) else None
        self.scheduler.request_replan()

    # results
    def queue_items(self, items: list[dict]) -> None:
        self.pending.extend(items)
        if len(self.pending) >= FLUSH_ITEMS:
            self.flush()

    def flush(self) -> int:
        """Move queued items into the durable outbox as one batch."""
        if not self.pending:
            return 0
        items, self.pending = self.pending, []
        batch_id = uuid.uuid4().hex
        body = {"batch_id": batch_id, "node": self.s.node, "instance_id": self.instance_id,
                "sent_at": _now().isoformat(), "runs": self.runs_to_send(), "items": items}
        raw = gzip.compress(json.dumps(body, default=str).encode(), compresslevel=5)
        ats = [i.get("at") for i in items if i.get("at")]
        self.buffer.add(batch_id, "own", raw,
                        {"Content-Type": "application/json", "Content-Encoding": "gzip"},
                        items=len(items), first_at=min(ats) if ats else None,
                        last_at=max(ats) if ats else None)
        return len(items)

    async def send_once(self) -> int:
        """Send buffered batches oldest-first until one fails. Returns how many went."""
        sent = 0
        for row in self.buffer.peek(SEND_BATCHES):
            headers = dict(row["headers"])
            if row["kind"] == "relay":
                via = [v for v in (headers.pop("X-Poller-Via", "") or "").split(",") if v]
                headers["X-Poller-Via"] = ",".join(via + [self.s.node])
                headers["X-Poller-Via-Token"] = self.s.token
                headers["User-Agent"] = f"nms-remote-poller/{VERSION}"
            else:
                headers = self.upstream.headers(headers)
            try:
                status, _, data = await self.upstream.request("POST", "/api/collect/batch",
                                                              body=row["body"], headers=headers)
            except UpstreamError as e:
                self._upstream_down(str(e))
                break
            if status == 200:
                self.buffer.delete(row["id"])
                sent += 1
                self._upstream_up()
                continue
            if status in (400, 413, 422):
                # The upstream will never take this batch; keeping it would
                # block everything behind it. Counted as dropped.
                log.error(f"Batch {row['batch_id']} refused (HTTP {status}): "
                          f"{data[:200].decode(errors='replace')}")
                self.buffer.delete(row["id"])
                d = self.buffer.get("rejected", {"batches": 0, "items": 0})
                self.buffer.set("rejected", {"batches": d["batches"] + 1,
                                             "items": d["items"] + (row["items"] or 0)})
                continue
            self.buffer.bump(row["id"])
            self._upstream_down(f"batch: HTTP {status}")
            break
        if sent:
            self.last_sent_at = _now().isoformat()
        return sent

    def _upstream_up(self) -> None:
        if self.upstream_ok is False:
            log.info("Upstream reachable again; sending buffered results")
        self.upstream_ok = True
        self.last_upstream_error = None
        self._backoff = 1.0

    def _upstream_down(self, err: str) -> None:
        if self.upstream_ok is not False:
            log.warning(f"Upstream unavailable ({err}); buffering locally")
        self.upstream_ok = False
        self.last_upstream_error = err[:300]
        self._backoff = min(self._backoff * 2, MAX_BACKOFF)

    # observation windows
    def _tick_runs(self) -> None:
        self.window["last_seen_at"] = _now().isoformat()
        self.window["cycles"] += 1
        runs = [r for r in self.buffer.get("runs", []) if r["run_key"] != self.window["run_key"]]
        runs.append(dict(self.window))
        self.buffer.set("runs", runs[-MAX_RUNS_SENT:])

    def runs_to_send(self) -> list[dict]:
        return self.buffer.get("runs", [])[-MAX_RUNS_SENT:]

    # heartbeat
    def stats(self) -> dict:
        return {**self.buffer.stats(), "devices": len(self.scheduler.devices),
                "jobs": len(self.scheduler.jobs), "role": "regional" if self.s.relay_port else "remote",
                "upstream_ok": self.upstream_ok, "last_upstream_error": self.last_upstream_error,
                "last_sent_at": self.last_sent_at, "pending_items": len(self.pending),
                "started_at": self.started.isoformat(),
                "rejected": self.buffer.get("rejected", {"batches": 0, "items": 0}),
                "config_at": (self.config or {}).get("generated_at")}

    async def heartbeat(self) -> dict | None:
        self._tick_runs()
        status, body = await self.upstream.json("POST", "/api/collect/heartbeat", {
            "instance_id": self.instance_id, "version": VERSION, "runs": self.runs_to_send(),
            "stats": self.stats()})
        if status == 409:
            self._lose_lease(body)
            return None
        if status != 200:
            raise UpstreamError(f"heartbeat: HTTP {status}")
        if not self.lease_ok:
            log.info("Lease acquired; polling resumes")
            self.lease_ok = True
            self.scheduler.request_replan()
        self._upstream_up()
        if isinstance(body, dict) and body.get("assignment") != (self.config or {}).get("assignment"):
            await self.fetch_config()
        return body

    # loops
    async def _loop(self, seconds: float, fn, name: str) -> None:
        while not self._stopping:
            try:
                await fn()
            except UpstreamError as e:
                self._upstream_down(str(e))
            except Exception as e:
                log.warning(f"{name} failed: {e!r}")
            await asyncio.sleep(seconds)

    async def _send_loop(self) -> None:
        while not self._stopping:
            try:
                self.flush()
                sent = await self.send_once()
            except Exception as e:
                log.warning(f"Sender failed: {e!r}")
                sent = 0
            await asyncio.sleep(0.2 if sent >= SEND_BATCHES else
                                (FLUSH_SECONDS if self.upstream_ok is not False else self._backoff))

    async def run(self) -> None:
        log.info(f"Remote poller {self.s.node} starting (instance {self.instance_id[:12]}, "
                 f"upstream {self.s.central_url})")
        if self.config:
            log.info(f"Using cached assignment of {len(self.config.get('devices') or [])} devices "
                     "until the upstream answers")
        tasks = [
            asyncio.create_task(self._loop(HEARTBEAT_SECONDS, self.heartbeat, "Heartbeat")),
            asyncio.create_task(self._loop(CONFIG_SECONDS, self.fetch_config, "Config refresh")),
            asyncio.create_task(self._send_loop()),
            asyncio.create_task(self.scheduler.run()),
        ]
        if self.s.relay_port:
            from app.remote.relay import serve
            tasks.append(asyncio.create_task(serve(self)))
        try:
            await asyncio.gather(*tasks)
        finally:
            self._stopping = True
            self.flush()
