"""Shared plumbing for the core collectors."""
from __future__ import annotations

from contextlib import asynccontextmanager

import aiosnmp

from app.collection.limits import limits_for


class BaseCollector:
    name = ""
    requires_snmp = True
    supports_targets = False

    @property
    def default_interval(self) -> int:
        return limits_for(self.name).default

    @property
    def min_interval(self) -> int:
        return limits_for(self.name).minimum

    @property
    def max_interval(self) -> int:
        return limits_for(self.name).maximum


@asynccontextmanager
async def snmp_session(ip: str, community: str, timeout: int = 4):
    """The same session parameters the legacy poll_device() used."""
    async with aiosnmp.Snmp(host=ip, community=community, port=161,
                            timeout=timeout, retries=1) as snmp:
        yield snmp


async def subtree_exists(snmp, prefix: str) -> bool:
    """Whether the agent implements anything under `prefix`, in one GETNEXT.

    The legacy loop answered this by walking the whole subtree (the Printer
    MIB on a printer is hundreds of rows) only to ask whether it was empty.
    """
    try:
        rows = await snmp.get_next(prefix)
    except Exception:
        return False
    if not rows or rows[0].value is None:
        return False
    oid = str(rows[0].oid).lstrip(".")
    return oid.startswith(prefix.lstrip(".") + ".")
