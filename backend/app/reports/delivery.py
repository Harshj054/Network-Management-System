"""Where scheduled reports are copied to (Task 9.2, RFP #25).

The registry names every kind, including `email`, which is a reserved slot:
it is listed so the UI and the API can show it, and refused on use, because
email delivery is out of scope until a later phase.

Local and share targets write only below an allowed root
(REPORT_DELIVERY_ROOTS, colon separated). An NFS or SMB share is mounted
into the container under one of those roots by whoever runs the stack; the
NMS never mounts anything itself. SFTP needs a pinned host key.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import re
from dataclasses import dataclass
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = BACKEND_ROOT / "storage" / "report_exports"


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    available: bool
    needs: tuple[str, ...]
    note: str = ""


KINDS = {
    "local": Kind("local", "Folder on the NMS server", True, ("path",)),
    "share": Kind("share", "Mounted network share (NFS / SMB)", True, ("path",),
                  "Mount the share into the container under an allowed root first."),
    "sftp": Kind("sftp", "SFTP server", True, ("host", "path", "credential_id", "host_key_sha256")),
    "email": Kind("email", "Email", False, (), "Reserved for a later phase; not available."),
}


class DeliveryError(RuntimeError):
    pass


def allowed_roots() -> list[Path]:
    raw = os.environ.get("REPORT_DELIVERY_ROOTS")
    roots = [Path(p) for p in raw.split(":") if p.strip()] if raw else [DEFAULT_ROOT]
    return [r.resolve() for r in roots]


def check_dir(path: str, create: bool = False) -> Path:
    """Resolve a target folder and refuse anything outside the allowed roots,
    including by way of a symlink."""
    if not path or "\x00" in path:
        raise DeliveryError("A folder path is required")
    p = Path(path)
    if not p.is_absolute():
        raise DeliveryError("Use an absolute folder path")
    roots = allowed_roots()

    def inside(x: Path) -> bool:
        return any(x == r or r in x.parents for r in roots)
    if create:
        for root in roots:
            if p == root or root in p.parents:
                root.mkdir(parents=True, exist_ok=True, mode=0o750)
                # The deepest folder that already exists must itself resolve
                # inside the root, or mkdir would follow a symlink out of it.
                a = p
                while not a.exists():
                    a = a.parent
                if not inside(a.resolve()):
                    raise DeliveryError("That folder resolves outside the allowed delivery roots")
                p.mkdir(parents=True, exist_ok=True, mode=0o750)
                break
    real = p.resolve()
    if not inside(real):
        raise DeliveryError("That folder is outside the allowed delivery roots: "
                            + ", ".join(str(r) for r in roots))
    return real


_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def render_name(template: str, **tokens) -> str:
    """Fill a filename template. Tokens: {name} {kind} {date} {time} {ref} {ext}.
    The result is one path component of safe characters."""
    safe = {k: _SAFE.sub("-", str(v)).strip("-.") or "x" for k, v in tokens.items()}
    try:
        name = template.format(**safe)
    except (KeyError, IndexError, ValueError) as e:
        raise DeliveryError(f"Unknown token in the filename template: {e}")
    name = _SAFE.sub("-", name).strip("-.")
    if not name or name in (".", ".."):
        raise DeliveryError("The filename template produced an empty name")
    return name[:150]


def validate_template(template: str) -> None:
    render_name(template, name="n", kind="k", date="2026-01-01", time="0600", ref="R000001",
                ext="pdf")


# ── local / share ──

def _write_local(folder: str, name: str, payload: bytes) -> str:
    d = check_dir(folder, create=True)
    final = d / name
    tmp = d / f".{name}.part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o640)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return str(final)


def _remove_local(path: str) -> None:
    p = Path(path)
    check_dir(str(p.parent))
    if p.is_symlink():
        raise DeliveryError("Refusing to remove a symlink")
    p.unlink(missing_ok=True)


# ── sftp ──

def fingerprint(key) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def _sftp(target, password: str | None, username: str | None, fn):
    import paramiko
    if not target.host:
        raise DeliveryError("The SFTP target has no host")
    sock = paramiko.Transport((target.host, target.port or 22))
    sock.banner_timeout = sock.auth_timeout = 20
    try:
        sock.start_client(timeout=20)
        seen = fingerprint(sock.get_remote_server_key())
        if not target.host_key_sha256:
            raise DeliveryError(f"No host key is pinned for this target. The server offered {seen}; "
                                "save it on the target if it is correct.")
        if seen != target.host_key_sha256.strip():
            raise DeliveryError(f"The server's host key {seen} does not match the pinned key")
        sock.auth_password(username or "", password or "")
        client = paramiko.SFTPClient.from_transport(sock)
        try:
            return fn(client)
        finally:
            client.close()
    finally:
        sock.close()


def _remote_path(folder: str, name: str) -> str:
    folder = (folder or ".").rstrip("/") or "/"
    if "\x00" in folder or ".." in folder.split("/"):
        raise DeliveryError("Invalid remote folder")
    return f"{folder}/{name}"


async def _secret(db, target) -> tuple[str | None, str | None]:
    if not target.credential_id:
        raise DeliveryError("The SFTP target needs an SSH credential")
    from app.core.security import decrypt_value
    from app.models.credential import Credential
    cred = await db.get(Credential, target.credential_id)
    if cred is None or cred.type != "ssh":
        raise DeliveryError("The SFTP target's credential must be an SSH credential")
    return cred.username, decrypt_value(cred.password) if cred.password else None


# ── public ──

async def deliver(db, target, name: str, payload: bytes) -> str:
    kind = KINDS.get(target.kind)
    if kind is None or not kind.available:
        raise DeliveryError(f"Delivery by {target.kind} is not available")
    if not target.enabled:
        raise DeliveryError("The delivery target is disabled")
    if target.kind in ("local", "share"):
        return await asyncio.to_thread(_write_local, target.path, name, payload)
    user, pw = await _secret(db, target)
    path = _remote_path(target.path, name)

    def put(client):
        tmp = path + ".part"
        client.putfo(io.BytesIO(payload), tmp, confirm=True)
        try:
            client.posix_rename(tmp, path)
        except IOError:
            client.rename(tmp, path)
        return f"sftp://{target.host}{path}"
    return await asyncio.to_thread(_sftp, target, pw, user, put)


async def remove(db, target, path: str) -> None:
    if target.kind in ("local", "share"):
        await asyncio.to_thread(_remove_local, path)
        return
    if target.kind == "sftp":
        user, pw = await _secret(db, target)
        remote = path.split(target.host, 1)[-1] if path.startswith("sftp://") else path
        await asyncio.to_thread(_sftp, target, pw, user, lambda c: c.remove(remote))
        return
    raise DeliveryError(f"Cannot remove from a {target.kind} target")


async def test(db, target) -> dict:
    """Write and remove a small file; for SFTP also report the host key."""
    name = render_name(".netorbit-delivery-test-{time}.txt", time=os.getpid())
    if target.kind == "sftp":
        user, pw = await _secret(db, target)
        import paramiko

        def probe():
            t = paramiko.Transport((target.host, target.port or 22))
            try:
                t.start_client(timeout=15)
                return fingerprint(t.get_remote_server_key())
            finally:
                t.close()
        seen = await asyncio.to_thread(probe)
        if not target.host_key_sha256:
            return {"ok": False, "host_key_sha256": seen,
                    "error": "Pin this host key on the target, then test again."}
    else:
        seen = None
    where = await deliver(db, target, name, b"NetOrbit delivery test\n")
    await remove(db, target, where)
    return {"ok": True, "host_key_sha256": seen, "wrote": where}
