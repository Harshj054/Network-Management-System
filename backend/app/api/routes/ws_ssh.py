import asyncio
import os
import time

import paramiko
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app import audit
from app.core.access import allowed_device_ids
from app.core.database import AsyncSessionLocal
from app.core.security import decode_access_token, decrypt_value
from app.models.device import Device
from app.models.credential import Credential
from app.models.device_credential import device_credentials
from app.models.user import User

router = APIRouter()

_ALLOWED_ROLES = {"admin", "operator"}
DEFAULT_SSH_PORT = 22


def _parse_port(value) -> int | None:
    """The requested SSH port, 22 when none is given, None when invalid."""
    if value in (None, ""):
        return DEFAULT_SSH_PORT
    if isinstance(value, bool):
        return None
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    if isinstance(value, float) and value != port:
        return None
    return port if 1 <= port <= 65535 else None


def _ws_actor(ws: WebSocket, user: User | None, claimed: str | None = None):
    """Actor for a WebSocket, which has no Request to bind in a dependency.

    This endpoint authenticates from a token in the first frame, outside the
    dependency chain that binds the actor for every other route, so it has
    to do it by hand. An unlogged interactive shell is the worst gap the
    trail could have, so this is explicit rather than inherited.
    """
    peer = getattr(getattr(ws, "client", None), "host", None)
    agent = ws.headers.get("user-agent")
    if user is None:
        return audit.anonymous_actor(source_ip=peer, user_agent=agent, claimed=claimed)
    return audit.AuditActor(
        type=audit.ACTOR_USER, id=user.id, name=user.username,
        source_ip=peer, user_agent=agent,
    )
_KNOWN_HOSTS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
    "storage",
    "ssh_known_hosts",
)


class _TrustOnFirstUsePolicy(paramiko.MissingHostKeyPolicy):
    """Accept and persist a host key the first time we see it for a host.

    On every later connection, paramiko checks against the persisted
    known_hosts entry itself (before this policy is ever consulted) and
    raises BadHostKeyException if the key changed -- that's the actual MITM
    detection. This policy only runs for genuinely new hosts.
    """

    def missing_host_key(self, client, hostname, key):
        os.makedirs(os.path.dirname(_KNOWN_HOSTS_PATH), exist_ok=True)
        client.get_host_keys().add(hostname, key.get_name(), key)
        client.get_host_keys().save(_KNOWN_HOSTS_PATH)


def _decrypt_field(val: str | None) -> str | None:
    if not val:
        return None
    try:
        return decrypt_value(val)
    except Exception:
        return val


async def _get_current_user(token: str) -> User | None:
    payload = decode_access_token(token)
    if not payload or not payload.get("sub"):
        return None
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(User).where(User.username == payload["sub"]))
        user = result.scalar_one_or_none()
        if user is None or not user.is_active or user.must_change_password:
            return None
        return user


async def _get_device_ssh(device_id: int):
    async with AsyncSessionLocal() as session:
        dev_r = await session.execute(select(Device).where(Device.id == device_id))
        device = dev_r.scalar_one_or_none()
        if not device:
            return None, None

        cred_r = await session.execute(
            select(Credential)
            .join(device_credentials, Credential.id == device_credentials.c.credential_id)
            .where(device_credentials.c.device_id == device_id)
            .where(Credential.type == "ssh")
            # Newest wins, and .first() rather than .scalar_one_or_none():
            # a device with two SSH profiles used to raise MultipleResultsFound
            # and take down the session instead of just picking one. The UI
            # keeps it to one, this makes the data state non-fatal.
            .order_by(Credential.id.desc())
        )
        cred = cred_r.scalars().first()
        return device, cred


@router.websocket("/ws/ssh/{device_id}")
async def ws_ssh(ws: WebSocket, device_id: int):
    await ws.accept()

    try:
        auth_msg = await asyncio.wait_for(ws.receive_json(), timeout=5)
    except (asyncio.TimeoutError, ValueError):
        await ws.close(code=4001, reason="Expected auth message")
        return

    token = auth_msg.get("token", "")
    ssh_user = auth_msg.get("ssh_user") or ""
    ssh_pass = auth_msg.get("ssh_pass") or ""
    ssh_port = _parse_port(auth_msg.get("ssh_port"))

    user = await _get_current_user(token)
    if not user:
        await audit.record_standalone(
            "ssh.session.denied",
            actor=_ws_actor(ws, None),
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_DENIED,
            detail={"reason": "invalid or expired token"},
        )
        await ws.close(code=4001, reason="Invalid or expired token")
        return
    if user.role not in _ALLOWED_ROLES:
        await audit.record_standalone(
            "ssh.session.denied",
            actor=_ws_actor(ws, user),
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_DENIED,
            detail={"reason": "role may not open shells", "role": user.role},
        )
        await ws.close(code=4003, reason="Insufficient permissions for SSH access")
        return

    actor = _ws_actor(ws, user)

    device, cred = await _get_device_ssh(device_id)
    async with AsyncSessionLocal() as session:
        scope = await allowed_device_ids(session, user)
        writable = await allowed_device_ids(session, user, write=True)
    # Same answer as a device that does not exist.
    if scope is not None and device_id not in scope:
        device = None
    elif writable is not None and device_id not in writable:
        await audit.record_standalone(
            "ssh.session.denied", actor=actor,
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_DENIED,
            detail={"reason": "view-only access to this device"},
        )
        await ws.send_text("\r\n\x1b[31mError: You have view-only access to this device.\x1b[0m\r\n")
        await ws.close()
        return
    if not device:
        await audit.record_standalone(
            "ssh.session.failed", actor=actor,
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "device not found"},
        )
        await ws.send_text("\r\n\x1b[31mError: Device not found.\x1b[0m\r\n")
        await ws.close()
        return

    target = device.label

    if ssh_port is None:
        await audit.record_standalone(
            "ssh.session.failed", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "invalid port", "requested_port": str(auth_msg.get("ssh_port"))[:20]},
        )
        await ws.send_text("\r\n\x1b[31mError: SSH port must be a number from 1 to 65535.\x1b[0m\r\n")
        await ws.close()
        return

    # Use inline credentials if provided, otherwise fall back to saved profile
    if ssh_user:
        username = ssh_user
        password = ssh_pass
        cred_source = "inline"
        cred_name = None
    elif cred:
        username = cred.username or "admin"
        password = _decrypt_field(cred.password) or ""
        cred_source = "saved profile"
        cred_name = cred.name
    else:
        await audit.record_standalone(
            "ssh.session.failed", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "no credential available"},
        )
        await ws.send_text("\r\n\x1b[31mError: No SSH credentials provided and none saved for this device.\x1b[0m\r\n")
        await ws.close()
        return

    # The login name and which profile was used are recorded; the password is
    # not, and `ssh_pass` never reaches a detail dict. redaction.scrub() would
    # strip it by key name if it did, but relying on that would be sloppy.
    session_context = {
        "username": username,
        "credential_source": cred_source,
        "credential": cred_name,
        "host": device.ip_address,
        "port": ssh_port,
    }

    host = device.ip_address
    await ws.send_text(f"\r\nConnecting to {host} port {ssh_port} as {username}...\r\n")

    ssh_client = paramiko.SSHClient()
    if os.path.exists(_KNOWN_HOSTS_PATH):
        ssh_client.load_host_keys(_KNOWN_HOSTS_PATH)
    ssh_client.set_missing_host_key_policy(_TrustOnFirstUsePolicy())

    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(
            None,
            lambda: ssh_client.connect(
                hostname=host,
                # paramiko keys known_hosts by "[host]:port" for any port but
                # 22, so each port's host key is trusted and checked separately.
                port=ssh_port,
                username=username,
                password=password,
                timeout=10,
                look_for_keys=False,
                allow_agent=False,
            ),
        )
    except paramiko.BadHostKeyException as e:
        await audit.record_standalone(
            "ssh.session.failed", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            outcome=audit.OUTCOME_FAILURE,
            detail={**session_context, "reason": "host key mismatch -- possible MITM"},
        )
        await ws.send_text(
            f"\r\n\x1b[31mHost key for {host} port {ssh_port} does not match the previously trusted key -- "
            f"possible MITM. Connection refused. ({e})\x1b[0m\r\n"
        )
        await ws.close()
        return
    except Exception as e:
        await audit.record_standalone(
            "ssh.session.failed", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            outcome=audit.OUTCOME_FAILURE,
            # str(e) on a paramiko auth error is "Authentication failed." and
            # carries no secret, but it is scrubbed like everything else.
            detail={**session_context, "reason": str(e)[:200]},
        )
        await ws.send_text(f"\r\n\x1b[31mSSH connection failed: {e}\x1b[0m\r\n")
        await ws.close()
        return

    chan = await loop.run_in_executor(
        None,
        lambda: ssh_client.invoke_shell(term="xterm", width=120, height=40),
    )

    await ws.send_text("\r\n\x1b[32mConnected.\x1b[0m\r\n")

    opened_at = time.monotonic()
    await audit.record_standalone(
        "ssh.session.open", actor=actor,
        object_type="device", object_id=device_id, object_label=target,
        detail=session_context,
    )

    async def ssh_to_ws():
        try:
            while True:
                data = await loop.run_in_executor(None, lambda: chan.recv(4096) if chan.recv_ready() else b"")
                if data:
                    await ws.send_text(data.decode("utf-8", errors="replace"))
                else:
                    if chan.exit_status_ready():
                        break
                    await asyncio.sleep(0.05)
        except Exception:
            pass

    async def ws_to_ssh():
        try:
            while True:
                msg = await ws.receive_text()
                await loop.run_in_executor(None, lambda m=msg: chan.send(m.encode()))
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    try:
        await asyncio.gather(ssh_to_ws(), ws_to_ssh())
    finally:
        chan.close()
        ssh_client.close()
        # In a finally block so the close event is written however the
        # session ended -- clean exit, dropped browser tab, or an exception
        # in either pump. A session that opens and never closes in the trail
        # reads as one still running.
        await audit.record_standalone(
            "ssh.session.close", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            detail={
                **session_context,
                "duration_seconds": round(time.monotonic() - opened_at, 1),
            },
        )
