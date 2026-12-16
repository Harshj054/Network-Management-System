"""Reading SNMP tables column by column, keyed by the row index.

Parsers in this package take the result of `walk_table` (plain dicts), so
they can be tested without an agent: {index: {column: raw value}}.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.collection.snmp_helpers import _snmp_bulk_walk_under


async def walk_table(snmp, entry_oid: str, columns) -> dict[str, dict[int, Any]]:
    out: dict[str, dict[int, Any]] = defaultdict(dict)
    entry = entry_oid.strip(".")
    for col in columns:
        prefix = f"{entry}.{col}"
        for r in await _snmp_bulk_walk_under(snmp, prefix):
            idx = str(r.oid).strip(".")[len(prefix) + 1:]
            if idx:
                out[idx][col] = r.value
    return dict(out)


def text(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).decode("utf-8", errors="replace")
    v = str(v).replace("\x00", "").strip()
    return v or None


def num(v) -> float | None:
    if v is None or isinstance(v, (bytes, bytearray)):
        try:
            return float(bytes(v).decode()) if v else None
        except (ValueError, TypeError, UnicodeDecodeError):
            return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def ip_text(v) -> str | None:
    """InetAddress / IpAddress octets as dotted text; anything else as text."""
    if isinstance(v, (bytes, bytearray)):
        b = bytes(v)
        if len(b) == 4:
            return ".".join(str(x) for x in b)
        if len(b) == 16:
            import ipaddress
            return str(ipaddress.IPv6Address(b))
        return text(b)
    return text(v)


def split_strings(index: str, count: int) -> tuple[list[str], list[str]] | None:
    """Decode `count` length-prefixed SnmpAdminString index parts.

    DISMAN-PING (and NQA) rows are indexed by owner and test name, each sent
    as its length followed by one sub-identifier per byte. Returns the
    strings and whatever index parts are left over, or None if malformed.
    """
    parts = [int(p) for p in index.split(".") if p != ""]
    out = []
    for _ in range(count):
        if not parts:
            return None
        n, parts = parts[0], parts[1:]
        if n > len(parts):
            return None
        out.append(bytes(parts[:n]).decode("utf-8", errors="replace"))
        parts = parts[n:]
    return out, [str(p) for p in parts]


def encode_strings(*names: str) -> str:
    """The inverse of split_strings, for building test fixtures."""
    out = []
    for n in names:
        b = n.encode()
        out.append(str(len(b)))
        out.extend(str(x) for x in b)
    return ".".join(out)
