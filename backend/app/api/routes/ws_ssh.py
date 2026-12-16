import asyncio
import re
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
DEFAULT_TELNET_PORT = 23


def telnet_enabled() -> bool:
    return os.environ.get("TELNET_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def _parse_port(value, default: int = DEFAULT_SSH_PORT) -> int | None:
    """The requested port, the protocol's default when none is given, None when invalid."""
    if value in (None, ""):
        return default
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


async def _admit(ws: WebSocket, device_id: int, proto: str):
    """Authenticate, check role and device access, choose the credential.

    Shared by the SSH and Telnet consoles so both apply the same rules and
    leave the same trail (`ssh.session.*` / `telnet.session.*`). Returns
    None after closing the socket when the session may not start.
    """
    label = "SSH" if proto == "ssh" else "Telnet"
    default_port = DEFAULT_SSH_PORT if proto == "ssh" else DEFAULT_TELNET_PORT
    try:
        auth_msg = await asyncio.wait_for(ws.receive_json(), timeout=5)
    except (asyncio.TimeoutError, ValueError):
        await ws.close(code=4001, reason="Expected auth message")
        return None

    token = auth_msg.get("token", "")
    ssh_user = auth_msg.get("ssh_user") or ""
    ssh_pass = auth_msg.get("ssh_pass") or ""
    ssh_port = _parse_port(auth_msg.get("ssh_port"), default_port)

    user = await _get_current_user(token)
    if not user:
        await audit.record_standalone(
            f"{proto}.session.denied",
            actor=_ws_actor(ws, None),
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_DENIED,
            detail={"reason": "invalid or expired token"},
        )
        await ws.close(code=4001, reason="Invalid or expired token")
        return None
    if user.role not in _ALLOWED_ROLES:
        await audit.record_standalone(
            f"{proto}.session.denied",
            actor=_ws_actor(ws, user),
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_DENIED,
            detail={"reason": "role may not open shells", "role": user.role},
        )
        await ws.close(code=4003, reason=f"Insufficient permissions for {label} access")
        return None

    actor = _ws_actor(ws, user)

    if proto == "telnet" and not telnet_enabled():
        await audit.record_standalone(
            "telnet.session.denied", actor=actor,
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_DENIED,
            detail={"reason": "telnet is disabled on this server"},
        )
        await ws.send_text("\r\n\x1b[31mError: Telnet is turned off on this server.\x1b[0m\r\n")
        await ws.close()
        return None

    device, cred = await _get_device_ssh(device_id)
    async with AsyncSessionLocal() as session:
        scope = await allowed_device_ids(session, user)
        writable = await allowed_device_ids(session, user, write=True)
    # Same answer as a device that does not exist.
    if scope is not None and device_id not in scope:
        device = None
    elif writable is not None and device_id not in writable:
        await audit.record_standalone(
            f"{proto}.session.denied", actor=actor,
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_DENIED,
            detail={"reason": "view-only access to this device"},
        )
        await ws.send_text("\r\n\x1b[31mError: You have view-only access to this device.\x1b[0m\r\n")
        await ws.close()
        return None
    if not device:
        await audit.record_standalone(
            f"{proto}.session.failed", actor=actor,
            object_type="device", object_id=device_id,
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "device not found"},
        )
        await ws.send_text("\r\n\x1b[31mError: Device not found.\x1b[0m\r\n")
        await ws.close()
        return None

    target = device.label

    if ssh_port is None:
        await audit.record_standalone(
            f"{proto}.session.failed", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "invalid port", "requested_port": str(auth_msg.get("ssh_port"))[:20]},
        )
        await ws.send_text(f"\r\n\x1b[31mError: {label} port must be a number from 1 to 65535.\x1b[0m\r\n")
        await ws.close()
        return None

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
    elif proto == "telnet":
        # Telnet can log in by hand at the device's own prompt.
        username, password, cred_source, cred_name = None, None, "interactive", None
    else:
        await audit.record_standalone(
            "ssh.session.failed", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "no credential available"},
        )
        await ws.send_text("\r\n\x1b[31mError: No SSH credentials provided and none saved for this device.\x1b[0m\r\n")
        await ws.close()
        return None

    session_context = {
        "username": username,
        "credential_source": cred_source,
        "credential": cred_name,
        "host": device.ip_address,
        "port": ssh_port,
        "protocol": proto,
    }
    return actor, device, target, username, password, ssh_port, session_context


@router.websocket("/ws/ssh/{device_id}")
async def ws_ssh(ws: WebSocket, device_id: int):
    await ws.accept()
    admitted = await _admit(ws, device_id, "ssh")
    if admitted is None:
        return
    actor, device, target, username, password, ssh_port, session_context = admitted
    session_context.pop("protocol", None)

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


# ── Telnet console (Task 5.2, RFP #26) ─────────────────────────────────────
#
# Same admission as SSH (role, device access, view-only refusal, audit), the
# same browser terminal. Telnet is cleartext, so it can be switched off with
# TELNET_ENABLED=false. The client speaks just enough of the protocol: it
# agrees to the server echoing and suppressing go-ahead, reports its window
# size and terminal type, and refuses every other option.

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
OPT_ECHO, OPT_SGA, OPT_TTYPE, OPT_NAWS = 1, 3, 24, 31
TELNET_CONNECT_TIMEOUT = 10
AUTO_LOGIN_SECONDS = 20


class TelnetFilter:
    """Strips option negotiation from the byte stream and answers it."""

    def __init__(self, cols: int = 120, rows: int = 40):
        self.cols, self.rows = cols, rows
        self._state = "data"
        self._cmd = 0
        self._sb: bytearray = bytearray()

    def _reply(self, cmd: int, opt: int) -> bytes:
        if cmd == WILL:
            return bytes([IAC, DO if opt in (OPT_ECHO, OPT_SGA) else DONT, opt])
        if cmd == DO:
            if opt == OPT_NAWS:
                size = self.cols.to_bytes(2, "big") + self.rows.to_bytes(2, "big")
                size = size.replace(b"\xff", b"\xff\xff")
                return bytes([IAC, WILL, OPT_NAWS, IAC, SB, OPT_NAWS]) + size + bytes([IAC, SE])
            if opt in (OPT_TTYPE, OPT_SGA):
                return bytes([IAC, WILL, opt])
            return bytes([IAC, WONT, opt])
        return b""          # WONT / DONT need no answer

    def feed(self, data: bytes) -> tuple[bytes, bytes]:
        """(text for the terminal, bytes to send back to the device)."""
        out, reply = bytearray(), bytearray()
        for b in data:
            st = self._state
            if st == "data":
                if b == IAC:
                    self._state = "iac"
                else:
                    out.append(b)
            elif st == "iac":
                if b == IAC:
                    out.append(IAC)
                    self._state = "data"
                elif b in (WILL, WONT, DO, DONT):
                    self._cmd, self._state = b, "opt"
                elif b == SB:
                    self._sb, self._state = bytearray(), "sb"
                else:
                    self._state = "data"
            elif st == "opt":
                reply += self._reply(self._cmd, b)
                self._state = "data"
            elif st == "sb":
                if b == IAC:
                    self._state = "sb_iac"
                else:
                    self._sb.append(b)
            elif st == "sb_iac":
                if b == SE:
                    if self._sb[:2] == bytes([OPT_TTYPE, 1]):      # SEND
                        reply += bytes([IAC, SB, OPT_TTYPE, 0]) + b"XTERM" + bytes([IAC, SE])
                    self._state = "data"
                else:
                    self._sb.append(b)
                    self._state = "sb"
        return bytes(out), bytes(reply)


def telnet_escape(data: bytes) -> bytes:
    """Bytes typed in the browser, with IAC doubled as the protocol requires."""
    return data.replace(b"\xff", b"\xff\xff")


_LOGIN_PROMPT = re.compile(rb"(login|username|user name)\s*:\s*$", re.I)
_PASSWORD_PROMPT = re.compile(rb"password\s*:\s*$", re.I)


@router.websocket("/ws/telnet/{device_id}")
async def ws_telnet(ws: WebSocket, device_id: int):
    await ws.accept()
    admitted = await _admit(ws, device_id, "telnet")
    if admitted is None:
        return
    actor, device, target, username, password, port, session_context = admitted
    host = device.ip_address

    await ws.send_text(f"\r\nConnecting to {host} port {port} over Telnet (unencrypted)...\r\n")
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port),
                                                TELNET_CONNECT_TIMEOUT)
    except (OSError, asyncio.TimeoutError) as e:
        reason = "timed out" if isinstance(e, asyncio.TimeoutError) else str(e)[:200]
        await audit.record_standalone(
            "telnet.session.failed", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            outcome=audit.OUTCOME_FAILURE,
            detail={**session_context, "reason": reason},
        )
        await ws.send_text(f"\r\n\x1b[31mTelnet connection failed: {reason}\x1b[0m\r\n")
        await ws.close()
        return

    await ws.send_text("\x1b[32mConnected.\x1b[0m\r\n")
    opened_at = time.monotonic()
    await audit.record_standalone(
        "telnet.session.open", actor=actor,
        object_type="device", object_id=device_id, object_label=target,
        detail=session_context,
    )
    tf = TelnetFilter()
    login = {"user_sent": username is None, "pass_sent": password is None,
             "until": time.monotonic() + AUTO_LOGIN_SECONDS, "tail": b""}

    async def device_to_ws():
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                text, reply = tf.feed(data)
                if reply:
                    writer.write(reply)
                if text:
                    await ws.send_text(text.decode("utf-8", errors="replace"))
                    # Optional auto-login with the chosen credential, only
                    # while the session is young and only at a prompt.
                    if time.monotonic() < login["until"] and not (
                            login["user_sent"] and login["pass_sent"]):
                        tail = (login["tail"] + text)[-200:]
                        login["tail"] = tail
                        if not login["user_sent"] and _LOGIN_PROMPT.search(tail):
                            writer.write(telnet_escape(username.encode()) + b"\r\n")
                            login["user_sent"], login["tail"] = True, b""
                        elif not login["pass_sent"] and _PASSWORD_PROMPT.search(tail):
                            writer.write(telnet_escape((password or "").encode()) + b"\r\n")
                            login["pass_sent"], login["tail"] = True, b""
                    await writer.drain()
        except Exception:
            pass

    async def ws_to_device():
        try:
            while True:
                msg = await ws.receive_text()
                writer.write(telnet_escape(msg.encode()))
                await writer.drain()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    pumps = [asyncio.create_task(device_to_ws()), asyncio.create_task(ws_to_device())]
    try:
        # Either side ending ends the session.
        await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in pumps:
            t.cancel()
        writer.close()
        try:
            await ws.send_text("\r\n\x1b[33mTelnet session closed.\x1b[0m\r\n")
            await ws.close()
        except Exception:
            pass
        await audit.record_standalone(
            "telnet.session.close", actor=actor,
            object_type="device", object_id=device_id, object_label=target,
            detail={**session_context,
                    "duration_seconds": round(time.monotonic() - opened_at, 1)},
        )
