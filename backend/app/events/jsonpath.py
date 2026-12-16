"""The small JSONPath subset event mappings need.

    $                 the item itself
    $.a.b             object keys
    $['a b']          quoted keys
    $.items[0]        an index
    $.items[*]        every element (only for items_path)

Anything else is rejected when the source is saved, not at poll time.
"""
from __future__ import annotations

import re
from typing import Any

_TOKEN = re.compile(r"""\.([A-Za-z_@$][\w@$-]*)|\[(\d+|\*)\]|\[['"]([^'"]+)['"]\]""")


class PathError(ValueError):
    pass


def parse(path: str) -> list:
    if not isinstance(path, str) or not path.startswith("$"):
        raise PathError(f"{path!r} must start with $")
    if len(path) > 200:
        raise PathError("path is too long")
    out, pos = [], 1
    while pos < len(path):
        m = _TOKEN.match(path, pos)
        if not m:
            raise PathError(f"cannot read {path!r} at position {pos}")
        if m.group(1) is not None:
            out.append(m.group(1))
        elif m.group(2) is not None:
            out.append("*" if m.group(2) == "*" else int(m.group(2)))
        else:
            out.append(m.group(3))
        pos = m.end()
    return out


def find(data: Any, path: str) -> list:
    """Every value at `path` (a list; empty when nothing matches)."""
    cur = [data]
    for step in parse(path):
        nxt = []
        for node in cur:
            if step == "*":
                if isinstance(node, list):
                    nxt.extend(node)
                elif isinstance(node, dict):
                    nxt.extend(node.values())
            elif isinstance(step, int):
                if isinstance(node, list) and -len(node) <= step < len(node):
                    nxt.append(node[step])
            elif isinstance(node, dict) and step in node:
                nxt.append(node[step])
        cur = nxt
    return cur


def first(data: Any, path) -> Any:
    """The first non-empty value of a path, or of the first path in a list
    that has one. A value not starting with $ is a literal."""
    for p in path if isinstance(path, list) else [path]:
        if not isinstance(p, str) or not p.startswith("$"):
            if p not in (None, ""):
                return p
            continue
        for v in find(data, p):
            if v not in (None, "", [], {}):
                return v
    return None
