"""One-way senders: UDP datagrams or file drops. Neither reads anything back."""
from __future__ import annotations

import asyncio
import os
import socket
import time

from ot_edge import frame


class UdpSender:
    """Fire-and-forget datagrams, paced so a burst does not overrun the diode.

    `rate_pps` caps frames per second (diodes and their buffers are often the
    narrowest link; a loss there is a gap nobody can repair beyond parity).
    The socket is never read: on a real diode nothing comes back.
    """

    def __init__(self, host: str, port: int, *, rate_pps: int = 2000):
        self.addr = (host, int(port))
        self.rate_pps = max(1, int(rate_pps))
        fam = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.sock = socket.socket(fam, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sent = 0
        self.errors = 0

    async def send(self, frames: list[bytes]) -> None:
        interval = 1.0 / self.rate_pps
        for i, f in enumerate(frames):
            try:
                self.sock.sendto(f, self.addr)
                self.sent += 1
            except (BlockingIOError, OSError):
                # Counted, not retried: a retry would reorder nothing useful
                # and the receiver repairs single losses from parity anyway.
                self.errors += 1
            if (i + 1) % 32 == 0:
                await asyncio.sleep(interval * 32)

    def close(self) -> None:
        self.sock.close()


class FileDropSender:
    """One file per message, written atomically for file-replicating diodes.

    Written as `.part` and renamed, so the diode never ships half a file.
    Names sort by time and sequence, and carry the epoch so two runs of the
    edge never collide.
    """

    def __init__(self, directory: str):
        self.dir = directory
        os.makedirs(directory, exist_ok=True)
        self.sent = 0
        self.errors = 0

    async def send(self, frames: list[bytes]) -> None:
        if not frames:
            return
        head = frame.decode_unverified_header(frames[0])
        name = f"ot-{int(time.time() * 1000):013d}-{head['epoch']}-{head['seq']:012d}.otd"
        tmp = os.path.join(self.dir, f".{name}.part")
        try:
            with open(tmp, "wb") as fh:
                fh.write(frame.pack_file(frames))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, os.path.join(self.dir, name))
            self.sent += len(frames)
        except OSError:
            self.errors += 1

    def close(self) -> None:
        pass


def make_sender(transport: dict):
    mode = (transport or {}).get("mode", "udp")
    if mode == "udp":
        return UdpSender(transport["host"], transport["port"],
                         rate_pps=transport.get("rate_pps") or 2000)
    if mode == "file":
        return FileDropSender(transport["dir"])
    raise ValueError(f"unknown transport {mode!r}")
