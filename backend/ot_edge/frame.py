"""The wire format across the diode: authenticated, sequenced, self-repairing.

Every message (a batch of results, a syslog burst, a hello) is JSON,
zlib-compressed and cut into fragments that fit one UDP datagram. Each
fragment is a frame:

    magic "NOT1" | kind u8 | name_len u8 | name | epoch 8B | seq u64 |
    msg_id u64 | frag_idx u16 | frag_count u16 | payload_len u16 | payload |
    HMAC-SHA256(key, everything before)[:16]

* **seq** numbers data frames per sender run (`epoch` is random per start),
  so the receiver can tell "nothing was sent" from "something was lost".
* **Parity.** After each group of up to K data frames (groups never span two
  messages) the sender adds one parity frame: the XOR of the group's frames'
  data units. Any single loss in a group is rebuilt without a retransmission,
  which a diode cannot ask for. Its `seq` is the group's first seq and its
  `frag_count` the group size.
* **HMAC** with the per-node key from the signed bundle: the receiver drops
  anything it cannot authenticate, so a spoofed datagram on the central
  side's network cannot write telemetry.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import struct
import time
import zlib
from dataclasses import dataclass, field

MAGIC = b"NOT1"
KIND_DATA = 0
KIND_PARITY = 1
TAG_LEN = 16
MAX_DATAGRAM = 1200
DEFAULT_K = 8
# msg_id, frag_idx, frag_count, payload_len: the part of a frame parity covers.
_UNIT = struct.Struct(">QHHH")
_TAIL = struct.Struct(">8sQQHHH")   # epoch, seq, msg_id, frag_idx, frag_count, payload_len


class FrameError(ValueError):
    pass


class AuthError(FrameError):
    pass


@dataclass(frozen=True)
class Frame:
    kind: int
    node: str
    epoch: bytes
    seq: int
    msg_id: int
    frag_idx: int
    frag_count: int
    payload: bytes


def _header_len(node: str) -> int:
    return len(MAGIC) + 2 + len(node.encode()) + _TAIL.size


def chunk_size(node: str, max_datagram: int = MAX_DATAGRAM) -> int:
    """Payload bytes per data frame, leaving room for a parity frame of the
    same group (whose payload is a unit: payload plus the unit header)."""
    n = max_datagram - _header_len(node) - TAG_LEN - _UNIT.size
    if n < 64:
        raise FrameError("node name too long for the datagram size")
    return n


def encode(f: Frame, key: bytes) -> bytes:
    name = f.node.encode()
    if not 1 <= len(name) <= 64 or len(f.epoch) != 8:
        raise FrameError("bad node name or epoch")
    body = (MAGIC + bytes([f.kind, len(name)]) + name
            + _TAIL.pack(f.epoch, f.seq, f.msg_id, f.frag_idx, f.frag_count, len(f.payload))
            + f.payload)
    return body + hmac.new(key, body, hashlib.sha256).digest()[:TAG_LEN]


def peek_node(data: bytes) -> str:
    """The sender's name, before authentication (to choose the key)."""
    if len(data) < 6 or data[:4] != MAGIC:
        raise FrameError("not a frame")
    n = data[5]
    if len(data) < 6 + n:
        raise FrameError("truncated")
    try:
        return data[6:6 + n].decode()
    except UnicodeDecodeError:
        raise FrameError("bad node name")


def decode(data: bytes, key: bytes) -> Frame:
    node = peek_node(data)
    if len(data) < _header_len(node) + TAG_LEN:
        raise FrameError("truncated")
    body, tag = data[:-TAG_LEN], data[-TAG_LEN:]
    if not hmac.compare_digest(hmac.new(key, body, hashlib.sha256).digest()[:TAG_LEN], tag):
        raise AuthError("authentication failed")
    kind = body[4]
    off = 6 + body[5]
    epoch, seq, msg_id, idx, count, plen = _TAIL.unpack_from(body, off)
    payload = body[off + _TAIL.size:]
    if len(payload) != plen or kind not in (KIND_DATA, KIND_PARITY):
        raise FrameError("malformed frame")
    return Frame(kind, node, epoch, seq, msg_id, idx, count, payload)


def _unit(f: Frame) -> bytes:
    return _UNIT.pack(f.msg_id, f.frag_idx, f.frag_count, len(f.payload)) + f.payload


def _xor(units: list[bytes]) -> bytes:
    size = max(len(u) for u in units)
    acc = bytearray(size)
    for u in units:
        for i, b in enumerate(u):
            acc[i] ^= b
    return bytes(acc)


def pack_message(msg: dict) -> bytes:
    return zlib.compress(json.dumps(msg, separators=(",", ":"), default=str).encode(), 6)


def unpack_message(raw: bytes) -> dict:
    # Bounded: a message is at most 65535 fragments of ~1 KB.
    d = zlib.decompressobj()
    out = d.decompress(raw, 128 * 1024 * 1024)
    if d.unconsumed_tail:
        raise FrameError("message too large")
    return json.loads(out)


class Encoder:
    """Turns messages into frames for one sender run (one epoch)."""

    def __init__(self, node: str, key: bytes, *, k: int = DEFAULT_K, epoch: bytes | None = None,
                 max_datagram: int = MAX_DATAGRAM, start_seq: int = 0):
        import os
        self.node, self.key, self.k = node, key, max(1, int(k))
        self.epoch = epoch or os.urandom(8)
        self.seq = start_seq
        self.msg_id = 0
        self.chunk = chunk_size(node, max_datagram)

    def frames(self, msg: dict) -> list[bytes]:
        raw = pack_message(msg)
        parts = [raw[i:i + self.chunk] for i in range(0, len(raw), self.chunk)] or [b""]
        if len(parts) > 65535:
            raise FrameError("message too large")
        self.msg_id += 1
        out: list[bytes] = []
        group: list[Frame] = []
        for idx, part in enumerate(parts):
            f = Frame(KIND_DATA, self.node, self.epoch, self.seq, self.msg_id, idx, len(parts), part)
            self.seq += 1
            out.append(encode(f, self.key))
            group.append(f)
            if len(group) == self.k or idx == len(parts) - 1:
                parity = Frame(KIND_PARITY, self.node, self.epoch, group[0].seq, 0, 0, len(group),
                               _xor([_unit(g) for g in group]))
                out.append(encode(parity, self.key))
                group = []
        return out


# ── receiving ───────────────────────────────────────────────────────────────

@dataclass
class Delivered:
    node: str
    epoch: bytes
    msg_id: int
    first_seq: int
    last_seq: int
    message: dict


@dataclass
class Gap:
    node: str
    epoch: bytes
    from_seq: int
    to_seq: int

    @property
    def packets(self) -> int:
        return self.to_seq - self.from_seq + 1


@dataclass
class Recovered:
    node: str
    epoch: bytes
    seq: int


@dataclass
class NewEpoch:
    node: str
    epoch: bytes
    previous: bytes | None


@dataclass
class _Stream:
    epoch: bytes
    next_seq: int                              # lowest seq not yet delivered or given up
    units: dict = field(default_factory=dict)  # seq -> Frame (kept a while for parity)
    parity: dict = field(default_factory=dict)  # group start -> (n, payload)
    blocked_since: float | None = None
    msg: dict | None = None                    # message being assembled
    duplicates: int = 0
    malformed: int = 0


class Reassembler:
    """Per-sender ordering, FEC repair, message assembly and loss detection.

    Frames may arrive out of order or twice. A missing seq is waited for
    `reorder_seconds` (or until `max_pending` frames pile up behind it);
    then parity is tried a last time and whatever is still missing is
    reported as a `Gap` -- never retried, since nobody can be asked.
    Pure: time comes in as an argument, so tests drive it explicitly.
    """

    def __init__(self, *, reorder_seconds: float = 2.0, max_pending: int = 4096):
        self.reorder_seconds = reorder_seconds
        self.max_pending = max_pending
        self.streams: dict[str, _Stream] = {}

    def resume(self, node: str, epoch: bytes, next_seq: int) -> None:
        """Continue from persisted state (receiver restart): what was sent
        meanwhile and is gone shows up as a gap rather than silently."""
        self.streams[node] = _Stream(epoch=epoch, next_seq=next_seq)

    def position(self, node: str):
        s = self.streams.get(node)
        return (s.epoch, s.next_seq) if s else (None, None)

    def feed(self, f: Frame, now: float | None = None) -> list:
        now = time.monotonic() if now is None else now
        events: list = []
        s = self.streams.get(f.node)
        if s is None or s.epoch != f.epoch:
            events.append(NewEpoch(f.node, f.epoch, s.epoch if s else None))
            # Every run numbers from 0. Starting there (not at the first frame
            # that happens to arrive) lets early frames arrive out of order,
            # and reports a run whose beginning never arrived -- this side
            # started late, or the first frames were lost -- as a gap.
            s = self.streams[f.node] = _Stream(epoch=f.epoch, next_seq=0)
        if f.kind == KIND_PARITY:
            if f.seq + f.frag_count <= s.next_seq or f.seq in s.parity:
                s.duplicates += 1
            else:
                s.parity[f.seq] = (f.frag_count, f.payload)
                events += self._repair(s, f.node, f.seq)
        else:
            if f.seq < s.next_seq or f.seq in s.units:
                s.duplicates += 1
            else:
                s.units[f.seq] = f
                for start in [g for g in s.parity if g <= f.seq < g + s.parity[g][0]]:
                    events += self._repair(s, f.node, start)
        events += self._advance(s, f.node, now)
        return events

    def flush(self, now: float | None = None) -> list:
        now = time.monotonic() if now is None else now
        events: list = []
        for node, s in self.streams.items():
            events += self._advance(s, node, now)
        return events

    def _repair(self, s: _Stream, node: str, start: int) -> list:
        n, payload = s.parity[start]
        seqs = range(start, start + n)
        missing = [q for q in seqs if q not in s.units and q >= s.next_seq]
        held = [q for q in seqs if q in s.units]
        if len(missing) != 1 or len(held) != n - 1:
            return []
        unit = _xor([payload] + [_unit(s.units[q]) for q in held])
        try:
            msg_id, idx, count, plen = _UNIT.unpack_from(unit, 0)
            data = unit[_UNIT.size:_UNIT.size + plen]
            if len(data) != plen:
                raise FrameError("bad parity")
        except Exception:
            s.malformed += 1
            return []
        q = missing[0]
        s.units[q] = Frame(KIND_DATA, node, s.epoch, q, msg_id, idx, count, data)
        return [Recovered(node, s.epoch, q)]

    def _advance(self, s: _Stream, node: str, now: float) -> list:
        events: list = []
        while True:
            while s.next_seq in s.units:
                events += self._assemble(s, node, s.units[s.next_seq])
                s.next_seq += 1
                s.blocked_since = None
            ahead = [q for q in s.units if q > s.next_seq]
            if not ahead:
                s.blocked_since = None
                break
            if s.blocked_since is None:
                s.blocked_since = now
            if now - s.blocked_since < self.reorder_seconds and len(ahead) < self.max_pending:
                break
            # Give up on the hole: last chance for parity, then report it.
            for start in list(s.parity):
                events += self._repair(s, node, start)
            if s.next_seq in s.units:
                continue
            resume = min(ahead)
            events.append(Gap(node, s.epoch, s.next_seq, resume - 1))
            s.msg = None   # the message spanning the hole is lost
            s.next_seq = resume
            s.blocked_since = None
        self._prune(s)
        return events

    def _assemble(self, s: _Stream, node: str, f: Frame) -> list:
        if f.frag_idx == 0:
            s.msg = {"id": f.msg_id, "count": f.frag_count, "parts": [f.payload],
                     "first": f.seq}
        elif s.msg is None or s.msg["id"] != f.msg_id or len(s.msg["parts"]) != f.frag_idx:
            s.msg = None
            return []
        else:
            s.msg["parts"].append(f.payload)
        if len(s.msg["parts"]) < s.msg["count"]:
            return []
        m, s.msg = s.msg, None
        try:
            message = unpack_message(b"".join(m["parts"]))
        except Exception:
            s.malformed += 1
            return []
        return [Delivered(node, s.epoch, m["id"], m["first"], f.seq, message)]

    @staticmethod
    def _prune(s: _Stream) -> None:
        # Delivered frames are kept for one window so a late parity can still
        # use them to rebuild a neighbour; older ones go.
        floor = s.next_seq - 4 * 256
        for q in [q for q in s.units if q < floor]:
            del s.units[q]
        for g in [g for g, (n, _) in s.parity.items() if g + n <= floor]:
            del s.parity[g]


# File drops: one file per message, frames length-prefixed.

def pack_file(frames: list[bytes]) -> bytes:
    return b"".join(struct.pack(">H", len(f)) + f for f in frames)


def unpack_file(data: bytes) -> list[bytes]:
    out, off = [], 0
    while off < len(data):
        if off + 2 > len(data):
            raise FrameError("truncated file")
        (n,) = struct.unpack_from(">H", data, off)
        off += 2
        if off + n > len(data):
            raise FrameError("truncated file")
        out.append(data[off:off + n])
        off += n
    return out


def decode_unverified_header(data: bytes) -> dict:
    """Epoch (hex) and seq of a frame, for naming files. Not authenticated."""
    node = peek_node(data)
    epoch, seq, *_ = _TAIL.unpack_from(data, 6 + len(node.encode()))
    return {"node": node, "epoch": epoch.hex(), "seq": seq}
