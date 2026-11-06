"""Downloadable end-device setup scripts.

These are the scripts an operator runs *on the device being monitored*, not
on the NMS host: they install and configure the SNMP agent, lock it to this
manager, open the firewall, and optionally forward syslog here.

The files on disk are the generic, un-personalised form -- they require
--manager and --community and refuse to run without them, deliberately, so a
copy that leaks out of this deployment cannot be run blind against the wrong
network. What this router adds is personalisation: when the caller supplies
a manager address and community, the served copy has those values filled in
as the script's defaults, so the operator can run it with no arguments.
The validation inside the script still executes against the injected values.
"""
from pathlib import Path
import ipaddress
import re

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import OPERATIONS_ROLES, require_role
from app.core.database import get_db
from app.models.user import User

router = APIRouter(prefix="/agent-scripts", tags=["agent-scripts"])

SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "agent_scripts"

# Mirrors the validation inside both scripts. Applied here too because these
# values are substituted into a file the operator will run as root.
COMMUNITY_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")


class _Script:
    def __init__(self, key, filename, platform, label, description, media_type):
        self.key = key
        self.filename = filename
        self.platform = platform
        self.label = label
        self.description = description
        self.media_type = media_type


SCRIPTS = {
    "linux": _Script(
        "linux", "nms-agent-setup.sh", "Linux",
        "Linux setup script",
        "Installs and configures snmpd on Debian/Ubuntu, RHEL/Rocky/Alma, "
        "SUSE and Arch. Opens UDP/161 to this server only, exposes the MIBs "
        "NetOrbit polls, and can forward syslog.",
        "text/x-shellscript",
    ),
    "windows": _Script(
        "windows", "nms-agent-setup.bat", "Windows",
        "Windows setup script",
        "Enables the built-in Windows SNMP Service (client and server SKUs), "
        "sets a read-only community restricted to this server, registers the "
        "Host Resources agent so CPU, storage and processes report, and can "
        "forward the event log as syslog.",
        "application/bat",
    ),
    "windows-syslog": _Script(
        "windows-syslog", "nms-syslog-forward.ps1", "Windows",
        "Windows syslog forwarder",
        "The PowerShell event-log forwarder on its own. The Windows setup "
        "script already embeds this; download it separately only to inspect "
        "or deploy it by hand.",
        "text/plain",
    ),
}


def _validate(manager: str | None, community: str | None) -> None:
    if manager is not None:
        try:
            ipaddress.IPv4Address(manager)
        except ipaddress.AddressValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"'{manager}' is not a valid IPv4 address.",
            )
    if community is not None and not COMMUNITY_RE.match(community):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Community may contain only letters, digits and _ . @ - "
                   "(max 64 characters).",
        )


def _personalise(
    key: str, body: str, manager: str | None, community: str | None,
    syslog: bool, syslog_port: int,
) -> str:
    """Fill the script's own default variables with the caller's values.

    Done by replacing the empty initialisers rather than appending an
    override block, so the script keeps a single source of truth for each
    setting and `--help` still describes the real behaviour.
    """
    if not manager or not community:
        return body

    if key == "linux":
        subs = [
            ('MANAGER=""', f'MANAGER="{manager}"'),
            ('COMMUNITY=""', f'COMMUNITY="{community}"'),
        ]
        if syslog:
            subs.append(("WITH_SYSLOG=0", "WITH_SYSLOG=1"))
            subs.append((f"SYSLOG_PORT=514", f"SYSLOG_PORT={syslog_port}"))
        banner = (
            f"\n# Pre-filled for this NMS deployment: manager {manager}.\n"
            f"# Arguments still override these; run with --help for the full list.\n"
        )
        marker = "set -o pipefail\n"
    elif key == "windows":
        subs = [
            ('set "MANAGER="', f'set "MANAGER={manager}"'),
            ('set "COMMUNITY="', f'set "COMMUNITY={community}"'),
        ]
        if syslog:
            subs.append(('set "WITH_SYSLOG=0"', 'set "WITH_SYSLOG=1"'))
            subs.append((f'set "SYSLOG_PORT=514"', f'set "SYSLOG_PORT={syslog_port}"'))
        banner = (
            f"\n:: Pre-filled for this NMS deployment: manager {manager}.\n"
            f":: Arguments still override these; run with /? for the full list.\n"
        )
        marker = "setlocal EnableExtensions EnableDelayedExpansion\n"
    else:
        return body

    for old, new in subs:
        if old not in body:
            # A script edited out from under this mapping should fail loudly
            # rather than be served half-personalised.
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Script template is out of sync: could not find {old!r}.",
            )
        body = body.replace(old, new, 1)

    return body.replace(marker, marker + banner, 1)


@router.get("")
async def list_agent_scripts(_: User = Depends(require_role(OPERATIONS_ROLES))):
    """Catalogue for the dashboard's download panel."""
    out = []
    for s in SCRIPTS.values():
        path = SCRIPTS_DIR / s.filename
        out.append({
            "key": s.key,
            "filename": s.filename,
            "platform": s.platform,
            "label": s.label,
            "description": s.description,
            "available": path.is_file(),
            "size_bytes": path.stat().st_size if path.is_file() else 0,
        })
    return out


@router.get("/{key}")
async def download_agent_script(
    key: str,
    manager: str | None = Query(
        None, description="NMS address to pre-fill. Omit for the generic script."
    ),
    community: str | None = Query(
        None, description="SNMP v2c community to pre-fill."
    ),
    syslog: bool = Query(False, description="Pre-enable syslog forwarding."),
    syslog_port: int = Query(514, ge=1, le=65535),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(OPERATIONS_ROLES)),
):
    script = SCRIPTS.get(key)
    if script is None:
        raise HTTPException(status_code=404, detail=f"No such script: {key}")

    _validate(manager, community)

    path = SCRIPTS_DIR / script.filename
    # SCRIPTS is a fixed allowlist, so `key` can never walk the filesystem;
    # this re-check only catches a bad entry in the table itself.
    if not path.is_file() or path.parent != SCRIPTS_DIR:
        raise HTTPException(
            status_code=404, detail=f"{script.filename} is missing from the server."
        )

    body = _personalise(
        key, path.read_text(encoding="utf-8"),
        manager, community, syslog, syslog_port,
    )

    # .bat must keep CRLF or cmd.exe mis-parses continuation lines.
    if script.filename.endswith((".bat", ".ps1")):
        body = body.replace("\r\n", "\n").replace("\n", "\r\n")

    # The community string is NOT recorded. It is a live SNMP credential, it
    # is templated into the file the caller is downloading, and an audit row
    # is immutable and kept indefinitely -- so recording it would create a
    # permanent plaintext copy of a secret in the one table nobody can clean
    # up. That it was set, and the manager address it was bound to, is enough
    # to answer "who handed out an agent script pointed at our collector".
    await audit.record(
        db, "agent_script.download",
        object_type="agent_script", object_id=key, object_label=script.filename,
        detail={
            "manager": manager,
            "community_supplied": bool(community),
            "syslog": syslog,
            "syslog_port": syslog_port if syslog else None,
            "bytes": len(body),
        },
    )
    await db.commit()

    return PlainTextResponse(
        content=body,
        media_type=script.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{script.filename}"',
            # The body varies with the query string; keep caches honest.
            "Cache-Control": "no-store",
        },
    )
