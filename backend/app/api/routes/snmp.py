"""On-demand SNMP queries.

The poller writes metrics on a schedule; this router serves the complementary
need — reading a single OID from a device *right now*, for the MIB browser.

Mounted under the versioned prefix, so the public path is:
    GET /api/v1/snmp/get?ip=...&oid=...&community=...

pysnmp is used here rather than the aiosnmp client the poller uses, because
aiosnmp discards the ASN.1 tag when it decodes a response — it cannot tell a
TimeTicks from a Counter32. A MIB browser has to report the real SMI type, so
this path pays pysnmp's slightly higher per-request cost to get it.
"""

import asyncio
import ipaddress
import re
from datetime import datetime, timezone

import json
import time

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from pysnmp.hlapi.asyncio import (
    CommunityData,
    ContextData,
    ObjectIdentity,
    ObjectType,
    SnmpEngine,
    UdpTransportTarget,
    bulkWalkCmd,
    getCmd,
    walkCmd,
)

from app import audit
from app.api.deps import OPERATIONS_ROLES, require_role
from app.core.access import allowed_device_ids
from app.core.database import get_db
from app.models.device import Device
from app.models.user import User

router = APIRouter(prefix="/snmp", tags=["snmp"])

# Dotted-decimal OID, with or without a leading dot. Rejects anything that
# could be smuggled into the request (names, wildcards, shell metacharacters).
OID_PATTERN = re.compile(r"^\.?\d+(\.\d+)+$")

SNMP_PORT = 161
SNMP_TIMEOUT_SECONDS = 4
SNMP_RETRIES = 1
# Hard ceiling on the whole exchange, so a wedged agent can never pin a worker.
REQUEST_DEADLINE_SECONDS = SNMP_TIMEOUT_SECONDS * (SNMP_RETRIES + 1) + 2

# pysnmp resolves some values to textual conventions; report the underlying
# SMI type so the UI shows what the MIB actually declares.
TYPE_ALIASES = {
    "DisplayString": "OctetString",
    "Integer": "Integer32",
    "Integer32": "Integer32",
    "Unsigned32": "Unsigned32",
}

# Agent responses that mean "I answered, but there is nothing here". These come
# back as a normal varbind rather than an error-status, so they need catching.
ABSENT_VALUE_TYPES = {
    "NoSuchObject": "No such object on this device — the MIB is not implemented.",
    "NoSuchInstance": "No such instance — check the OID's instance suffix (scalar OIDs usually end in .0).",
    "EndOfMibView": "End of MIB view — the OID is past the end of this agent's tree.",
}


class SnmpGetResponse(BaseModel):
    """Successful single-OID read."""

    status: str = "success"
    ip: str
    oid: str
    value: str
    data_type: str
    timestamp: str


def _validate_ip(ip: str) -> str:
    try:
        return str(ipaddress.ip_address(ip.strip()))
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"'{ip}' is not a valid IP address.",
        )


def _validate_oid(oid: str) -> str:
    candidate = oid.strip()
    if not OID_PATTERN.match(candidate):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"'{oid}' is not a valid numeric OID (expected dotted decimal, e.g. 1.3.6.1.2.1.1.3.0).",
        )
    return candidate.lstrip(".")


def _format_timeticks(ticks: int) -> str:
    """Render TimeTicks (hundredths of a second) the way SNMP tools do."""
    hundredths = ticks % 100
    total_seconds = ticks // 100
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    clock = f"{hours:02d}:{minutes:02d}:{seconds:02d}.{hundredths:02d}"
    if days:
        return f"{days} day{'s' if days != 1 else ''}, {clock}"
    return clock


def _format_octet_string(value) -> str:
    """OctetStrings carry text (sysDescr) or binary (a MAC in ifPhysAddress).

    Text is returned as-is; binary is rendered as colon-separated hex so it
    stays readable instead of arriving as mojibake.
    """
    raw = bytes(value.asOctets())
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ":".join(f"{b:02X}" for b in raw)
    if text and all(c.isprintable() or c in "\r\n\t" for c in text):
        return text.strip()
    return ":".join(f"{b:02X}" for b in raw)


def _format_value(value, type_name: str) -> str:
    if type_name == "TimeTicks":
        return _format_timeticks(int(value))
    if hasattr(value, "asOctets") and type_name in ("OctetString", "Opaque"):
        return _format_octet_string(value)
    return value.prettyPrint()


async def _check_scope(db: AsyncSession, user: User, target_ip: str) -> int | None:
    device_id = (await db.execute(
        select(Device.id).where(Device.ip_address == target_ip)
    )).scalar_one_or_none()
    scope = await allowed_device_ids(db, user)
    if scope is not None and device_id not in scope:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    return device_id


@router.get("/get", response_model=SnmpGetResponse)
async def snmp_get(
    ip: str = Query(..., description="IP address of the target device"),
    oid: str = Query(..., description="Numeric OID, e.g. 1.3.6.1.2.1.1.3.0"),
    community: str = Query("public", description="SNMP v2c community string"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    """Read a single OID from a device over SNMP v2c (UDP/161).

    Failure modes map to distinct HTTP statuses so the UI can tell an
    unreachable device from a wrong OID:
      400 — malformed IP or OID
      404 — the agent answered, but the OID is not present
      502 — the agent replied with an error status
      504 — timeout, or the host could not be reached
    """
    target_ip = _validate_ip(ip)
    target_oid = _validate_oid(oid)

    await _check_scope(db, user, target_ip)

    if not community.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A community string is required for SNMP v2c.",
        )

    engine = SnmpEngine()
    try:
        transport = UdpTransportTarget(
            (target_ip, SNMP_PORT),
            timeout=SNMP_TIMEOUT_SECONDS,
            retries=SNMP_RETRIES,
        )
        error_indication, error_status, error_index, varbinds = await asyncio.wait_for(
            getCmd(
                engine,
                CommunityData(community, mpModel=1),  # mpModel=1 -> SNMP v2c
                transport,
                ContextData(),
                ObjectType(ObjectIdentity(target_oid)),
            ),
            timeout=REQUEST_DEADLINE_SECONDS,
        )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=f"The SNMP request to {target_ip} did not complete in time.",
        )
    except OSError as exc:
        # Network-layer failures: no route to host, socket permission denied.
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=f"Could not reach {target_ip} over SNMP: {exc}",
        )
    finally:
        # Release the UDP socket; without this the dispatcher leaks one per call.
        engine.transportDispatcher.closeDispatcher()

    if error_indication:
        # Covers timeouts and unreachable hosts — pysnmp reports both here.
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=f"No SNMP response from {target_ip}: {error_indication}. "
                   "The device may be unreachable, or the community string may be wrong.",
        )

    if error_status:
        reason = error_status.prettyPrint()
        if reason == "noSuchName":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"OID {target_oid} does not exist on {target_ip}.",
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SNMP agent at {target_ip} returned '{reason}' at varbind {error_index}.",
        )

    if not varbinds:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"The agent at {target_ip} returned no value for {target_oid}.",
        )

    answered_oid, value = varbinds[0]
    raw_type = value.__class__.__name__

    absent = ABSENT_VALUE_TYPES.get(raw_type)
    if absent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=absent)

    data_type = TYPE_ALIASES.get(raw_type, raw_type)

    return SnmpGetResponse(
        status="success",
        ip=target_ip,
        # Echo the OID the agent answered with — for a GET it matches the
        # request, but it is the authoritative answer.
        oid=str(answered_oid).lstrip("."),
        value=_format_value(value, data_type),
        data_type=data_type,
        timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


# ── Walk (Task 5.2, RFP #27) ────────────────────────────────────────────────
#
# GETNEXT or GETBULK through one subtree, streamed as NDJSON so the browser
# shows rows as they arrive. Bounded three ways: a row cap (default 1,000,
# at most 10,000), a wall-clock deadline, and the subtree itself (the walk
# stops at the first OID outside it). Closing the request stops the walk.

WALK_DEFAULT_ROWS = 1000
WALK_MAX_ROWS = 10000
WALK_DEADLINE_SECONDS = 120
_walks = asyncio.Semaphore(4)


def _row(oid, value) -> dict:
    raw_type = value.__class__.__name__
    data_type = TYPE_ALIASES.get(raw_type, raw_type)
    return {"oid": str(oid).lstrip("."), "type": data_type,
            "value": _format_value(value, data_type)}


async def walk_rows(ip: str, oid: str, community: str, *, bulk: bool, max_rows: int,
                    max_repetitions: int = 25, deadline: float = WALK_DEADLINE_SECONDS,
                    port: int = SNMP_PORT):
    """Yield row dicts, then one {"done": true, ...} summary."""
    engine = SnmpEngine()
    started = time.monotonic()
    rows, truncated, error = 0, False, None
    prefix = oid + "."
    try:
        transport = UdpTransportTarget((ip, port), timeout=SNMP_TIMEOUT_SECONDS,
                                       retries=SNMP_RETRIES)
        auth = CommunityData(community, mpModel=1)
        if bulk:
            gen = bulkWalkCmd(engine, auth, transport, ContextData(), 0, max_repetitions,
                              ObjectType(ObjectIdentity(oid)), lexicographicMode=False,
                              lookupMib=False)
        else:
            gen = walkCmd(engine, auth, transport, ContextData(),
                          ObjectType(ObjectIdentity(oid)), lexicographicMode=False,
                          lookupMib=False)
        async for err_ind, err_status, err_index, varbinds in gen:
            if err_ind:
                error = f"No SNMP response from {ip}: {err_ind}" if rows == 0 else str(err_ind)
                break
            if err_status:
                error = f"The agent returned '{err_status.prettyPrint()}'"
                break
            stop = False
            for name, value in varbinds:
                name_s = str(name).lstrip(".")
                if value.__class__.__name__ in ABSENT_VALUE_TYPES or not (
                        name_s == oid or name_s.startswith(prefix)):
                    stop = True
                    break
                yield _row(name_s, value)
                rows += 1
                if rows >= max_rows:
                    truncated = stop = True
                    break
            if stop:
                break
            if time.monotonic() - started > deadline:
                error = f"Stopped after {deadline} seconds"
                break
    except OSError as exc:
        error = f"Could not reach {ip} over SNMP: {exc}"
    finally:
        engine.transportDispatcher.closeDispatcher()
    yield {"done": True, "rows": rows, "truncated": truncated, "error": error,
           "seconds": round(time.monotonic() - started, 2)}


@router.get("/walk")
async def snmp_walk(
    ip: str = Query(..., description="IP address of the target device"),
    oid: str = Query("1.3.6.1.2.1.1", description="Subtree to walk"),
    community: str = Query("public", description="SNMP v2c community string"),
    mode: str = Query("bulk", pattern="^(bulk|next)$"),
    max_rows: int = Query(WALK_DEFAULT_ROWS, ge=1, le=WALK_MAX_ROWS),
    max_repetitions: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    """Walk a subtree. NDJSON: one {"oid","type","value"} per line, then a
    final {"done": true, "rows", "truncated", "error", "seconds"}."""
    target_ip = _validate_ip(ip)
    target_oid = _validate_oid(oid)
    if not community.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="A community string is required for SNMP v2c.")
    device_id = await _check_scope(db, user, target_ip)
    if _walks.locked():
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="Too many SNMP walks are running. Try again shortly.")
    await audit.record(db, "snmp.walk", object_type="device",
                       object_id=str(device_id) if device_id else None, object_label=target_ip,
                       detail={"ip_address": target_ip, "oid": target_oid, "mode": mode,
                               "max_rows": max_rows})
    await db.commit()

    async def body():
        async with _walks:
            async for row in walk_rows(target_ip, target_oid, community, bulk=mode == "bulk",
                                       max_rows=max_rows, max_repetitions=max_repetitions):
                yield json.dumps(row) + "\n"

    return StreamingResponse(body(), media_type="application/x-ndjson",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})
