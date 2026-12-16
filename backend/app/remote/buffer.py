"""The remote poller's local store-and-forward buffer (SQLite).

Results are written here before anything is sent, and deleted only once the
upstream has answered 200 for that batch, so a link that is down for hours
loses nothing until the buffer reaches its size cap. At the cap the oldest
batches go first and the loss is counted and reported upstream with the next
heartbeat (stats.dropped_*), rather than silently.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time


class Buffer:
    def __init__(self, path: str, max_bytes: int = 512 * 1024 * 1024):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT UNIQUE NOT NULL,
            kind TEXT NOT NULL, body BLOB NOT NULL, headers TEXT NOT NULL,
            items INTEGER NOT NULL DEFAULT 0, first_at TEXT, last_at TEXT,
            created REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0)""")
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    # kv
    def get(self, key: str, default=None):
        with self._lock:
            row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value) -> None:
        with self._lock:
            self.db.execute("INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) "
                            "DO UPDATE SET value = excluded.value", (key, json.dumps(value)))

    # outbox
    def add(self, batch_id: str, kind: str, body: bytes, headers: dict, items: int = 0,
            first_at: str | None = None, last_at: str | None = None) -> bool:
        with self._lock:
            try:
                self.db.execute(
                    "INSERT INTO outbox(batch_id, kind, body, headers, items, first_at, last_at, created)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (batch_id, kind, body, json.dumps(headers), items, first_at, last_at, time.time()))
            except sqlite3.IntegrityError:
                return False
        self._enforce_cap()
        return True

    def peek(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, batch_id, kind, body, headers, items, attempts FROM outbox "
                "ORDER BY id LIMIT ?", (limit,)).fetchall()
        return [{"id": r[0], "batch_id": r[1], "kind": r[2], "body": r[3],
                 "headers": json.loads(r[4]), "items": r[5], "attempts": r[6]} for r in rows]

    def delete(self, row_id: int) -> None:
        with self._lock:
            self.db.execute("DELETE FROM outbox WHERE id = ?", (row_id,))

    def bump(self, row_id: int) -> None:
        with self._lock:
            self.db.execute("UPDATE outbox SET attempts = attempts + 1 WHERE id = ?", (row_id,))

    def _size(self) -> int:
        return self.db.execute("SELECT coalesce(sum(length(body)), 0) FROM outbox").fetchone()[0]

    def _enforce_cap(self) -> None:
        with self._lock:
            while self._size() > self.max_bytes:
                row = self.db.execute("SELECT id, items, first_at, last_at FROM outbox "
                                      "ORDER BY id LIMIT 1").fetchone()
                if row is None:
                    break
                self.db.execute("DELETE FROM outbox WHERE id = ?", (row[0],))
                d = self.db.execute("SELECT value FROM kv WHERE key = 'dropped'").fetchone()
                dropped = json.loads(d[0]) if d else {"batches": 0, "items": 0, "last": None}
                dropped["batches"] += 1
                dropped["items"] += row[1] or 0
                dropped["last"] = {"first_at": row[2], "last_at": row[3]}
                self.db.execute("INSERT INTO kv(key, value) VALUES ('dropped', ?) ON CONFLICT(key) "
                                "DO UPDATE SET value = excluded.value", (json.dumps(dropped),))

    def stats(self) -> dict:
        with self._lock:
            n, items, size, oldest = self.db.execute(
                "SELECT count(*), coalesce(sum(items), 0), coalesce(sum(length(body)), 0), min(created)"
                " FROM outbox").fetchone()
            relay = self.db.execute("SELECT count(*) FROM outbox WHERE kind = 'relay'").fetchone()[0]
        dropped = self.get("dropped", {"batches": 0, "items": 0, "last": None})
        return {"buffered_batches": n, "buffered_items": items, "buffered_bytes": size,
                "relayed_batches": relay,
                "oldest_buffered_seconds": round(time.time() - oldest) if oldest else 0,
                "dropped_batches": dropped["batches"], "dropped_items": dropped["items"],
                "last_dropped": dropped.get("last")}
