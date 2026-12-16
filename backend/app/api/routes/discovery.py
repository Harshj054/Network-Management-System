import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user, require_role
from app.core.access import refuse_if_restricted
from app.core.database import get_db
from app.core.membership import (
    SCAN_METHOD_CSV, check_scan_method, expand_scan_targets, scan_address_count,
)
from app.models.subnet_group import SubnetGroup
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
    "group_id": None, "grouped": None, "target_label": None,
    "detect_services": False, "probing": None, "csv_fields": None,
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


async def _run_scan_task(subnet: str, credential_id: int | None, group_id: int | None,
                         stop: asyncio.Event, detect_services: bool = False,
                         csv_rows: list[dict] | None = None):
    try:
        from discovery_worker import run_scan
        results = await run_scan(
            subnet, credential_id,
            on_result=_count_result, stop=stop,
            on_saving=lambda: _scan_state.update(phase="saving"),
            group_id=group_id,
            on_grouped=lambda counts: _scan_state.update(grouped=counts),
            detect_services=detect_services,
            on_probing=lambda n: _scan_state.update(phase="probing", probing=n),
            csv_rows=csv_rows,
            on_csv_applied=lambda r: _scan_state.update(csv_fields={
                k: v for k, v in r.items() if k not in ("unknown_ips",)}),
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
    if body.method == SCAN_METHOD_CSV:
        if not body.targets:
            raise HTTPException(status_code=400, detail="Choose a CSV file with at least one IP address")
        # One address per line. The existing parser already splits on newlines
        # and enforces the /16 cap; the UI has trimmed and deduplicated first.
        target = "\n".join(str(t).strip() for t in body.targets if str(t).strip())
        target_label = f"CSV · {len(body.targets):,} addresses"
    elif body.csv_rows:
        raise HTTPException(status_code=400, detail="CSV columns come with a CSV scan only")
    else:
        if not body.subnet or not body.subnet.strip():
            raise HTTPException(status_code=400, detail="Enter a target to scan")
        target = body.subnet.strip()
        target_label = target
    try:
        check_scan_method(body.method, target)
        # Validates and enforces the /16 limit before anything is expanded.
        expanded = expand_scan_targets(target)
        total = len(expanded) if body.method == SCAN_METHOD_CSV else scan_address_count(target)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if _scan_state["running"]:
        raise HTTPException(status_code=409, detail="A scan is already in progress")

    group_id = body.group_id
    if group_id is not None:
        group = (await db.execute(
            select(SubnetGroup).where(SubnetGroup.id == group_id)
        )).scalar_one_or_none()
        if group is None:
            raise HTTPException(status_code=404, detail="Group not found")

    csv_rows = [r.model_dump() for r in body.csv_rows] if body.csv_rows else None
    if csv_rows:
        # Validate the columns now, so a typo fails the request, not the scan.
        from app.api.routes.custom_fields import load_defs
        from app.core.custom_fields import STANDARD_FIELDS
        defs = await load_defs(db)
        for col in {k for r in csv_rows for k in r["values"]}:
            if not (col in STANDARD_FIELDS or (col.startswith("cf:") and col[3:] in defs)):
                raise HTTPException(status_code=422, detail=f"Unknown CSV column target {col!r}")
        if user.role != "admin":
            for r in csv_rows:
                r["values"].pop("display_name", None)
    # Recorded at the point of request, not on completion. A scan sweeps a
    # subnet with SNMP probes and admits whatever answers into the inventory,
    # so "who pointed a discovery scan at 10.0.0.0/8" is a question that has
    # to be answerable even if the scan is still running, crashes, or is
    # never looked at again. Devices it admits are audited individually by
    # the flush listener as device.create.
    await audit.record(
        db, "discovery.scan.start",
        object_type="subnet", object_id=target_label[:64], object_label=target_label[:255],
        detail={
            "subnet": target_label, "method": body.method or "any",
            "address_count": total, "credential_id": body.credential_id,
            "group_id": group_id, "detect_services": body.detect_services,
            "csv_columns": sorted({k for r in (body.csv_rows or []) for k in r.values}),
        },
    )
    await db.commit()

    _stop_event = asyncio.Event()
    _scan_state.update(
        running=True, results=[], subnet=target, method=body.method,
        progress=0, total=total, up_count=0, unknown_count=0,
        phase="scanning", started_at=time.time(), stopping=False, stopped=False,
        group_id=group_id, grouped=None, target_label=target_label,
        detect_services=body.detect_services, probing=None, csv_fields=None,
    )
    asyncio.get_event_loop().create_task(
        _run_scan_task(target, body.credential_id, group_id, _stop_event,
                       body.detect_services, csv_rows)
    )
    return {
        "status": "started", "subnet": target_label, "method": body.method,
        "total": total, "group_id": group_id, "target_label": target_label,
    }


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
        # Never echo a whole CSV back on every poll; the label is enough.
        "subnet": (None if _scan_state["method"] == SCAN_METHOD_CSV
                   else _scan_state["subnet"]),
        "target_label": _scan_state.get("target_label") or _scan_state["subnet"],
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
        "group_id": _scan_state.get("group_id"),
        "grouped": _scan_state.get("grouped"),
        "detect_services": _scan_state.get("detect_services", False),
        "probing": _scan_state.get("probing"),
        "csv_fields": _scan_state.get("csv_fields"),
    }


@router.get("/scan/results", response_model=list[ScanResult])
async def scan_results(user: User = Depends(get_current_user)):
    refuse_if_restricted(user, RESTRICTED_MESSAGE)
    return _scan_state["results"]
