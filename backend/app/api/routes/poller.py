import asyncio
import errno
import fcntl
import os
import sys

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import require_role
from app.core.access import refuse_if_restricted
from app.core.database import get_db
from app.models.user import User

router = APIRouter(prefix="/poller", tags=["poller"])

_poller_process: asyncio.subprocess.Process | None = None
_watchdog_task: asyncio.Task | None = None
_poller_interval: int = 30

# The poller writes its pid here and holds an exclusive flock on it for as
# long as it runs (poller_worker.acquire_singleton_lock). That file is the
# only thing the two possible owners of the poller share.
_LOCK_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
    "storage", "poller.lock",
)


def _poller_from_lockfile() -> int | None:
    """Pid of a running poller this process did not start, or None.

    In production the poller is owned by the screen supervisor
    (run-poller-v2.sh), not by the API. `_poller_process` is therefore null
    even while the poller is running happily, and the dashboard reported
    "SNMP poller: stopped" against a poller that had been up for days.

    Reading the lockfile answers for both owners. The pid is checked with
    signal 0 because the file outlives a crash -- a stale pid would
    otherwise report a dead poller as running, which is the same class of
    lie in the opposite direction.
    """
    try:
        with open(_LOCK_PATH) as fh:
            pid = int(fh.read().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except OSError as exc:
        # EPERM means it exists but belongs to another user: still running.
        if exc.errno == errno.EPERM:
            return pid
        # Under Docker the poller runs in its own container, so its pid is
        # not visible from here. The flock it holds on the shared storage
        # volume still is, and it is released when the poller exits.
        return pid if _lock_is_held() else None
    return pid


def _lock_is_held() -> bool:
    try:
        fh = open(_LOCK_PATH)
    except OSError:
        return False
    with fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fh, fcntl.LOCK_UN)
        return False


async def _spawn_poller(interval: int) -> asyncio.subprocess.Process:
    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    venv_python = os.path.join(backend_dir, "venv", "bin", "python")
    if not os.path.exists(venv_python):
        # The Docker image installs packages into the system interpreter.
        venv_python = sys.executable
    script = os.path.join(backend_dir, "poller_worker.py")
    log_path = os.path.join(backend_dir, "storage", "poller.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)

    log_file = open(log_path, "a")
    proc = await asyncio.create_subprocess_exec(
        venv_python, script, "--interval", str(interval),
        cwd=backend_dir,
        stdout=log_file,
        stderr=log_file,
        start_new_session=True,
    )
    return proc


async def _watchdog_loop(interval: int):
    """Auto-restart the poller if it crashes."""
    global _poller_process
    while True:
        if _poller_process is None:
            break
        retcode = _poller_process.returncode
        if retcode is not None:
            _poller_process = await _spawn_poller(interval)
        await asyncio.sleep(5)


@router.get("/status")
async def poller_status(_: User = Depends(require_role(["admin", "operator"]))):
    global _poller_process
    if _poller_process and _poller_process.returncode is None:
        return {"running": True, "pid": _poller_process.pid, "owner": "api"}
    pid = _poller_from_lockfile()
    if pid is not None:
        # Started outside the API, so /start and /stop do not apply to it.
        return {"running": True, "pid": pid, "owner": "external"}
    running = _watchdog_task is not None and not _watchdog_task.done()
    return {
        "running": running,
        "pid": None if not running else "restarting",
        "owner": "api" if running else None,
    }


@router.post("/start")
async def poller_start(
    interval: int = 30,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    refuse_if_restricted(user, "Ask an administrator to control the poller")
    global _poller_process, _watchdog_task, _poller_interval

    if _poller_process and _poller_process.returncode is None:
        return {"running": True, "pid": _poller_process.pid, "detail": "Already running"}

    _poller_interval = interval
    _poller_process = await _spawn_poller(interval)

    # The poller acquires a singleton file lock on startup and exits fast
    # (sub-second) if another instance already holds it -- e.g. one started
    # via the documented CLI flow outside this API. Give it a moment and
    # check whether it actually stayed up before reporting success.
    await asyncio.sleep(1.5)
    if _poller_process.returncode is not None:
        stopped_process = _poller_process
        _poller_process = None
        return {
            "running": False,
            "detail": "Poller exited immediately after spawn -- likely another instance already holds the singleton lock. Check storage/poller.log.",
            "exit_code": stopped_process.returncode,
        }

    if _watchdog_task and not _watchdog_task.done():
        _watchdog_task.cancel()
    _watchdog_task = asyncio.create_task(_watchdog_loop(interval))

    # Who started the collector, and with what interval. This matters more
    # here than it looks: the poller is also the process that prunes metrics
    # by METRICS_RETENTION_DAYS, and an API-spawned poller inherits whatever
    # environment this process has -- so a start from here can change how
    # much history the system keeps.
    await audit.record(
        db, "poller.start",
        object_type="poller", object_label=f"interval {interval}s",
        detail={"interval_seconds": interval, "pid": _poller_process.pid,
                "spawned_by": "api"},
    )
    await db.commit()

    return {"running": True, "pid": _poller_process.pid}


@router.post("/stop")
async def poller_stop(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    refuse_if_restricted(user, "Ask an administrator to control the poller")
    global _poller_process, _watchdog_task

    if _watchdog_task and not _watchdog_task.done():
        _watchdog_task.cancel()
        _watchdog_task = None

    if _poller_process and _poller_process.returncode is None:
        pid = _poller_process.pid
        _poller_process.terminate()
        try:
            await asyncio.wait_for(_poller_process.wait(), timeout=5)
        except asyncio.TimeoutError:
            _poller_process.kill()
        _poller_process = None
        # Stopping collection creates a gap in every metric series and
        # silences every threshold alert. An unexplained blind spot in the
        # monitoring record is exactly what an auditor asks about, so the
        # trail has to be able to say who caused it.
        await audit.record(
            db, "poller.stop",
            object_type="poller", object_label=f"pid {pid}",
            detail={"stopped_pid": pid},
        )
        await db.commit()
        return {"running": False, "stopped_pid": pid}

    _poller_process = None
    await audit.record(
        db, "poller.stop",
        object_type="poller",
        outcome=audit.OUTCOME_FAILURE,
        detail={"detail": "was not running"},
    )
    await db.commit()
    return {"running": False, "detail": "Was not running"}
