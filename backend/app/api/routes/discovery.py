import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user, require_role
from app.core.access import refuse_if_restricted
from app.core.database import get_db
from app.core.membership import check_scan_method, expand_scan_targets, scan_address_count
from app.models.user import User
from app.schemas.topology import ScanRequest, ScanResult

router = APIRouter(prefix="/discovery", tags=["discovery"])

RESTRICTED_MESSAGE = "Ask an administrator to run discovery"

# One scan at a time, held in this process (the api runs a single worker).
# `phase` is "scanning" while hosts are probed, then "saving" while results
# go into inventory.
_scan_state: dict = {
    "running": False, "results": [], "subnet": None, "method": None,
    "progress": 0, "total": 0, "up_count": 0, "unknown_count": 0,
    "phase": None, "started_at": None, "stopping": False, "stopped": False,
}
_stop_event: asyncio.Event | None = None


def _concurrency() -> int:
    from discovery_worker import SCAN_CONCURRENCY
    return SCAN_CONCURRENCY


def _count_result(result: dict) -> None:
    _scan_state["progress"] += 1
    if result.get("status") == "up":
        _scan_state["up_count"] += 1
    else:
        _scan_state["unknown_count"] += 1


async def _run_scan_task(subnet: str, credential_id: int | None, stop: asyncio.Event):
    try:
        from discovery_worker import run_scan
        results = await run_scan(
            subnet, credential_id,
            on_result=_count_result, stop=stop,
            on_saving=lambda: _scan_state.update(phase="saving"),
        )
        _scan_state["results"] = results
        _scan_state["progress"] = len(results)
        _scan_state["up_count"] = sum(1 for r in results if r["status"] == "up")
        _scan_state["unknown_count"] = sum(1 for r in results if r["status"] != "up")
        _scan_state["stopped"] = stop.is_set()
    except Exception as e:
        _scan_state["results"] = [{"ip": subnet[:64], "status": "error", "detail": str(e)}]
    finally:
        _scan_state.update(running=False, phase=None, stopping=False)


@router.post("/scan")
async def trigger_scan(
    body: ScanRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    global _stop_event
    refuse_if_restricted(user, RESTRICTED_MESSAGE)
    target = body.subnet.strip()
    try:
        check_scan_method(body.method, target)
        # Validates and enforces the /16 limit before anything is expanded.
        expand_scan_targets(target)
        total = scan_address_count(target)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if _scan_state["running"]:
        raise HTTPException(status_code=409, detail="A scan is already in progress")

    # Recorded at the point of request, not on completion. A scan sweeps a
    # subnet with SNMP probes and admits whatever answers into the inventory,
    # so "who pointed a discovery scan at 10.0.0.0/8" is a question that has
    # to be answerable even if the scan is still running, crashes, or is
    # never looked at again. Devices it admits are audited individually by
    # the flush listener as device.create.
    await audit.record(
        db, "discovery.scan.start",
        object_type="subnet", object_id=target[:64], object_label=target[:255],
        detail={
            "subnet": target, "method": body.method or "any",
            "address_count": total, "credential_id": body.credential_id,
        },
    )
    await db.commit()

    _stop_event = asyncio.Event()
    _scan_state.update(
        running=True, results=[], subnet=target, method=body.method,
        progress=0, total=total, up_count=0, unknown_count=0,
        phase="scanning", started_at=time.time(), stopping=False, stopped=False,
    )
    asyncio.get_event_loop().create_task(_run_scan_task(target, body.credential_id, _stop_event))
    return {"status": "started", "subnet": target, "method": body.method, "total": total}


@router.post("/scan/stop")
async def stop_scan(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    refuse_if_restricted(user, RESTRICTED_MESSAGE)
    if not _scan_state["running"] or _stop_event is None:
        raise HTTPException(status_code=409, detail="No scan is running")
    if not _stop_event.is_set():
        await audit.record(
            db, "discovery.scan.stop",
            object_type="subnet",
            object_id=(_scan_state["subnet"] or "")[:64],
            object_label=(_scan_state["subnet"] or "")[:255],
            detail={
                "subnet": _scan_state["subnet"],
                "checked": _scan_state["progress"], "total": _scan_state["total"],
            },
        )
        await db.commit()
        _stop_event.set()
        _scan_state["stopping"] = True
    return {"status": "stopping"}


@router.get("/scan/status")
async def scan_status(user: User = Depends(get_current_user)):
    refuse_if_restricted(user, RESTRICTED_MESSAGE)
    started = _scan_state["started_at"]
    return {
        "running": _scan_state["running"],
        "subnet": _scan_state["subnet"],
        "method": _scan_state["method"],
        "phase": _scan_state["phase"],
        "progress": _scan_state["progress"],
        "total": _scan_state["total"],
        "concurrency": _concurrency(),
        "elapsed_seconds": round(time.time() - started, 1) if started and _scan_state["running"] else None,
        "stopping": _scan_state["stopping"],
        "stopped": _scan_state["stopped"],
        "results_count": len(_scan_state["results"]),
        "up_count": _scan_state.get("up_count", 0),
        "unknown_count": _scan_state.get("unknown_count", 0),
    }


@router.get("/scan/results", response_model=list[ScanResult])
async def scan_results(user: User = Depends(get_current_user)):
    refuse_if_restricted(user, RESTRICTED_MESSAGE)
    return _scan_state["results"]
