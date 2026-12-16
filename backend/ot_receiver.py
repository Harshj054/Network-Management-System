"""Central receiver for OT edges behind a data diode (Task 10.2).

    python ot_receiver.py            # UDP on OT_RECEIVER_PORT, files in OT_DROP_DIR

Listens on UDP and watches a drop folder (for diodes that replicate files),
and never sends a single byte back: there is no acknowledgement, no
retransmission request, no reply of any kind. What arrives is authenticated
(HMAC with the node's key), put back in order, repaired from parity where
one frame of a group was lost, and handed to the central poller through the
same `collect_batches` inbox remote pollers use -- so OT results become the
same metric rows, state transitions and syslog rows as everything else.

Loss is reported, never guessed at:

* An unrecoverable missing sequence range becomes an `ot_stream_gaps` row.
* The node's observation window (`poller_runs`) is closed at the last
  message before the hole and a new one starts at the first after it. The
  time in between is therefore unobserved -- availability reports it as
  unknown, not as the devices being down. (Availability ignores holes
  shorter than its STALE_RUN_SECONDS resolution, 180 s.)
* Windows are derived here, from what actually arrived. The edge's own
  claim of when it was watching (in its hello) is kept for display only:
  an edge that watched but whose data never crossed has given us nothing
  to stand on.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select, update

from app import audit
from app.core.database import AsyncSessionLocal
from app.core.security import decrypt_value
from app.models.poller_node import OtStreamGap, PollerNode
from app.pollers import ingest
from ot_edge import frame

log = logging.getLogger("ot_receiver")

PORT = int(os.environ.get("OT_RECEIVER_PORT", "5515"))
DROP_DIR = os.environ.get("OT_DROP_DIR", "/app/storage/ot_inbox")
REORDER_SECONDS = float(os.environ.get("OT_REORDER_SECONDS", "2"))
TICK_SECONDS = 1.0
RELOAD_SECONDS = 60.0
UNKNOWN_RELOAD_SECONDS = 10.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_at(v, ceiling: datetime) -> datetime:
    """The edge's timestamp, never later than now (its clock is not ours)."""
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return ceiling
    return min(d, ceiling)


@dataclass
class _Node:
    id: int
    name: str
    key: bytes
    state: dict = field(default_factory=dict)
    pending_gap: int | None = None


class OtReceiver:
    def __init__(self, *, reorder_seconds: float = REORDER_SECONDS, mono=time.monotonic,
                 wall=_now):
        self.re = frame.Reassembler(reorder_seconds=reorder_seconds)
        self.mono, self.wall = mono, wall
        self.nodes: dict[str, _Node] = {}
        self.unknown_node = 0
        self.malformed = 0
        self._last_reload = float("-inf")

    # ── nodes and keys ──

    async def load_nodes(self) -> None:
        import base64
        self._last_reload = self.mono()
        async with AsyncSessionLocal() as session:
            rows = (await session.execute(select(PollerNode).where(
                PollerNode.role == "ot_edge", PollerNode.enabled.is_(True)))).scalars().all()
        fresh: dict[str, _Node] = {}
        for n in rows:
            if not n.ot_key_enc:
                continue
            try:
                key = base64.b64decode(decrypt_value(n.ot_key_enc))
            except Exception:
                log.error(f"OT node {n.name}: its key cannot be decrypted; ignoring it")
                continue
            old = self.nodes.get(n.name)
            if old is not None and old.id == n.id:
                old.key = key
                fresh[n.name] = old
                continue
            state = dict(n.ot_state or {})
            fresh[n.name] = _Node(id=n.id, name=n.name, key=key, state=state)
            # Resume where we stopped, so what was sent while this process was
            # down is reported as a gap instead of silently skipped.
            if state.get("epoch") and state.get("next_seq") is not None:
                self.re.resume(n.name, bytes.fromhex(state["epoch"]), int(state["next_seq"]))
        for gone in set(self.nodes) - set(fresh):
            self.re.streams.pop(gone, None)
        self.nodes = fresh

    # ── input ──

    async def datagram(self, data: bytes) -> bool:
        """One frame. False if it was dropped (unknown sender, bad HMAC, malformed)."""
        try:
            name = frame.peek_node(data)
        except frame.FrameError:
            self.malformed += 1
            return False
        node = self.nodes.get(name)
        if node is None and self.mono() - self._last_reload >= UNKNOWN_RELOAD_SECONDS:
            await self.load_nodes()
            node = self.nodes.get(name)
        if node is None:
            self.unknown_node += 1
            return False
        try:
            f = frame.decode(data, node.key)
        except frame.AuthError:
            node.state["bad_hmac"] = node.state.get("bad_hmac", 0) + 1
            await self._save_state(node)
            return False
        except frame.FrameError:
            self.malformed += 1
            return False
        await self.handle(self.re.feed(f, self.mono()))
        return True

    async def file(self, path: str, quarantine: str) -> bool:
        """A dropped file: deleted once read, quarantined if anything in it was rejected."""
        try:
            with open(path, "rb") as fh:
                frames = frame.unpack_file(fh.read())
            ok = all([await self.datagram(f) for f in frames]) and bool(frames)
        except (OSError, frame.FrameError):
            ok = False
        if ok:
            os.unlink(path)
        else:
            os.makedirs(quarantine, exist_ok=True)
            shutil.move(path, os.path.join(quarantine, os.path.basename(path)))
            log.warning(f"Quarantined {os.path.basename(path)}")
        return ok

    async def tick(self) -> None:
        await self.handle(self.re.flush(self.mono()))

    # ── events ──

    async def handle(self, events: list) -> None:
        for ev in events:
            node = self.nodes.get(ev.node)
            if node is None:
                continue
            with audit.use_actor(audit.system_actor("ot_receiver")):
                if isinstance(ev, frame.NewEpoch):
                    await self._new_epoch(node, ev)
                elif isinstance(ev, frame.Recovered):
                    await self._recovered(node, ev)
                elif isinstance(ev, frame.Gap):
                    await self._gap(node, ev)
                elif isinstance(ev, frame.Delivered):
                    await self._delivered(node, ev)

    async def _new_epoch(self, node: _Node, ev) -> None:
        # The edge restarted (new random epoch). Its previous run ended with
        # the last message we had from it; a tail lost before the restart
        # cannot be measured and is simply not observed time.
        s = node.state
        s.update({"epoch": ev.epoch.hex(), "epochs": s.get("epochs", 0) + 1, "run_index": 0,
                  "run": None, "last_seq": None})
        node.pending_gap = None
        await self._save_state(node)

    async def _recovered(self, node: _Node, ev) -> None:
        node.state["fec_recovered"] = node.state.get("fec_recovered", 0) + 1
        async with AsyncSessionLocal() as session:
            session.add(OtStreamGap(node_id=node.id, epoch=ev.epoch.hex(), from_seq=ev.seq,
                                    to_seq=ev.seq, recovered=True, packets=1,
                                    detected_at=self.wall()))
            await session.commit()

    async def _gap(self, node: _Node, ev) -> None:
        s = node.state
        run = s.get("run") or {}
        async with AsyncSessionLocal() as session:
            row = OtStreamGap(node_id=node.id, epoch=ev.epoch.hex(), from_seq=ev.from_seq,
                              to_seq=ev.to_seq, packets=ev.packets, recovered=False,
                              from_at=_parse_at(run["last_seen_at"], self.wall()) if run else None,
                              detected_at=self.wall())
            session.add(row)
            await session.commit()
            node.pending_gap = row.id
        s["gaps"] = s.get("gaps", 0) + 1
        s["lost_packets"] = s.get("lost_packets", 0) + ev.packets
        # Close the window: the next message opens a new run, and the time
        # between is nobody's observation.
        s["run"] = None
        s["run_index"] = s.get("run_index", 0) + 1
        log.warning(f"OT node {node.name}: seq {ev.from_seq}-{ev.to_seq} lost ({ev.packets} frames)")
        await self._save_state(node)

    async def _delivered(self, node: _Node, ev) -> None:
        now = self.wall()
        msg = ev.message if isinstance(ev.message, dict) else {}
        at = _parse_at(msg.get("at"), now)
        s = node.state
        epoch = ev.epoch.hex()
        run = s.get("run")
        if not run:
            run = {"run_key": f"ot:{epoch}:{s.get('run_index', 0)}", "started_at": at.isoformat()}
        run["last_seen_at"] = max(at, _parse_at(run.get("last_seen_at") or at.isoformat(), now)).isoformat()
        s["run"] = run
        kind = msg.get("t")
        async with AsyncSessionLocal() as session:
            if node.pending_gap is not None:
                await session.execute(update(OtStreamGap).where(OtStreamGap.id == node.pending_gap)
                                      .values(to_at=at))
                node.pending_gap = None
            if kind == "data":
                body = {"batch_id": f"ot:{epoch}:{ev.msg_id}", "items": msg.get("items") or [],
                        "syslog": msg.get("syslog") or [], "runs": [run]}
                try:
                    created = await ingest.store_batch(session, node.id, body, source="diode",
                                                       via="diode")
                except ValueError as e:
                    log.warning(f"OT node {node.name}: message {ev.msg_id} rejected: {e}")
                    created = False
                    await ingest.upsert_runs(session, node.id, [run])
                if not created:
                    s["duplicates"] = s.get("duplicates", 0) + 1
            else:
                await ingest.upsert_runs(session, node.id, [run])
                if kind == "hello":
                    s["edge"] = msg.get("stats") or {}
                    s["edge_claimed_run"] = msg.get("run")
            s.update({"last_seq": ev.last_seq, "received": s.get("received", 0) + 1,
                      "last_message_at": at.isoformat(), "epoch": epoch})
            await session.execute(update(PollerNode).where(PollerNode.id == node.id).values(
                last_heartbeat_at=now, ot_state=self._state_doc(node)))
            await session.commit()

    def _state_doc(self, node: _Node) -> dict:
        epoch, next_seq = self.re.position(node.name)
        doc = dict(node.state)
        doc.update({"transport": "one-way", "acknowledged": False,
                    "next_seq": next_seq if epoch is not None and epoch.hex() == doc.get("epoch") else
                    doc.get("next_seq")})
        stream = self.re.streams.get(node.name)
        if stream is not None:
            doc["duplicate_frames"] = stream.duplicates
        return doc

    async def _save_state(self, node: _Node) -> None:
        async with AsyncSessionLocal() as session:
            await session.execute(update(PollerNode).where(PollerNode.id == node.id)
                                  .values(ot_state=self._state_doc(node)))
            await session.commit()


class _Udp(asyncio.DatagramProtocol):
    """Receive only. The transport is deliberately not kept: there is no
    code path in this process that could send on it."""

    def __init__(self, queue: asyncio.Queue):
        self.queue = queue

    def connection_made(self, transport):
        pass

    def datagram_received(self, data, addr):
        try:
            self.queue.put_nowait(data)
        except asyncio.QueueFull:
            pass  # counted as loss downstream, like any other


async def _watch(rx: OtReceiver, directory: str) -> None:
    quarantine = os.path.join(directory, "quarantine")
    while True:
        try:
            names = sorted(n for n in os.listdir(directory)
                           if n.endswith(".otd") and not n.startswith("."))
            for n in names:
                await rx.file(os.path.join(directory, n), quarantine)
        except FileNotFoundError:
            os.makedirs(directory, exist_ok=True)
        except Exception as e:
            log.error(f"Drop folder scan failed: {e!r}")
        await asyncio.sleep(1.0)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    rx = OtReceiver()
    await rx.load_nodes()
    queue: asyncio.Queue = asyncio.Queue(maxsize=100000)
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(lambda: _Udp(queue), local_addr=("0.0.0.0", PORT))
    os.makedirs(DROP_DIR, exist_ok=True)
    asyncio.create_task(_watch(rx, DROP_DIR))
    log.info(f"OT receiver: UDP {PORT}, drop folder {DROP_DIR}, {len(rx.nodes)} OT node(s); "
             "one-way, nothing is ever acknowledged")
    last_tick = last_reload = time.monotonic()
    while True:
        try:
            data = await asyncio.wait_for(queue.get(), timeout=TICK_SECONDS)
            await rx.datagram(data)
        except asyncio.TimeoutError:
            pass
        except Exception as e:
            log.error(f"Datagram handling failed: {e!r}")
        now = time.monotonic()
        if now - last_tick >= TICK_SECONDS:
            last_tick = now
            try:
                await rx.tick()
            except Exception as e:
                log.error(f"Tick failed: {e!r}")
        if now - last_reload >= RELOAD_SECONDS:
            last_reload = now
            try:
                await rx.load_nodes()
            except Exception as e:
                log.error(f"Reloading OT nodes failed: {e!r}")


if __name__ == "__main__":
    asyncio.run(main())
