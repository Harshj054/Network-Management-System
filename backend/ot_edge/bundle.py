"""The OT edge's configuration, carried across the air gap and signed.

Nothing can reach an OT edge from the central side, so its configuration --
which devices to poll, with which SNMP communities, where to send, and the
key that authenticates what it sends -- travels as a file. The central
server signs it with Ed25519; the edge accepts it only if it verifies
against the central public key pinned on the edge at install time.

* **Rollback.** Each bundle has a serial. The edge remembers the highest it
  accepted and refuses a lower one, so an old bundle (with a retired key or
  a device list someone wanted gone) cannot be replayed. The same serial is
  accepted again only if it is byte-for-byte the same bundle, so restarting
  the edge with its current bundle works.
* **Expiry** (optional) bounds how long a lost bundle stays usable.

The bundle holds secrets (the HMAC key, SNMP communities): it is written
0600 and should be handled like a credential.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)

ALG = "ed25519"
FORMAT = 1


class BundleError(ValueError):
    pass


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()


# ── central side ────────────────────────────────────────────────────────────

def default_key_path() -> str:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.environ.get("OT_SIGNING_KEY_PATH") or os.path.join(here, "storage", "ot_signing_key.pem")


def load_or_create_signing_key(path: str | None = None) -> Ed25519PrivateKey:
    """The central signing key, generated on first use and kept 0600."""
    path = path or default_key_path()
    if os.path.exists(path):
        with open(path, "rb") as fh:
            key = serialization.load_pem_private_key(fh.read(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise BundleError("signing key is not Ed25519")
        return key
    os.makedirs(os.path.dirname(path), exist_ok=True)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    tmp = f"{path}.tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    try:
        os.link(tmp, path)          # never overwrite a key another process just made
    except FileExistsError:
        os.unlink(tmp)
        return load_or_create_signing_key(path)
    os.unlink(tmp)
    return key


def public_pem(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def make_bundle(key: Ed25519PrivateKey, *, node: str, serial: int, hmac_key: bytes,
                transport: dict, targets: dict, fec_k: int = 8,
                expires_at: datetime | None = None, syslog_port: int | None = None,
                created_at: datetime | None = None) -> dict:
    payload = {
        "format": FORMAT,
        "node": node,
        "serial": int(serial),
        "created_at": (created_at or datetime.now(timezone.utc)).isoformat(),
        "expires_at": expires_at.isoformat() if expires_at else None,
        "transport": transport,
        "key": base64.b64encode(hmac_key).decode(),
        "fec_k": int(fec_k),
        "syslog_port": syslog_port,
        "targets": targets,
    }
    sig = key.sign(canonical(payload))
    return {"alg": ALG, "bundle": payload, "signature": base64.b64encode(sig).decode()}


# ── edge side ───────────────────────────────────────────────────────────────

def load_public_key(pem: bytes | str) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(pem.encode() if isinstance(pem, str) else pem)
    if not isinstance(key, Ed25519PublicKey):
        raise BundleError("trusted key is not Ed25519")
    return key


def verify(doc: dict, public_key: Ed25519PublicKey, *, now: datetime | None = None) -> dict:
    """The bundle's payload if the signature and expiry hold; raises otherwise."""
    from cryptography.exceptions import InvalidSignature

    if not isinstance(doc, dict) or doc.get("alg") != ALG or not isinstance(doc.get("bundle"), dict):
        raise BundleError("not a signed OT bundle")
    payload = doc["bundle"]
    try:
        public_key.verify(base64.b64decode(doc.get("signature") or ""), canonical(payload))
    except (InvalidSignature, ValueError):
        raise BundleError("signature does not verify against the trusted central key")
    if payload.get("format") != FORMAT:
        raise BundleError(f"unsupported bundle format {payload.get('format')!r}")
    if payload.get("expires_at"):
        exp = datetime.fromisoformat(payload["expires_at"])
        if (now or datetime.now(timezone.utc)) >= exp:
            raise BundleError("bundle has expired")
    return payload


def accept(doc: dict, public_key: Ed25519PublicKey, state_dir: str, *,
           now: datetime | None = None) -> dict:
    """verify(), then enforce the serial against what this edge accepted before."""
    payload = verify(doc, public_key, now=now)
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, "accepted_bundle.json")
    digest = hashlib.sha256(canonical(payload)).hexdigest()
    last = None
    if os.path.exists(path):
        with open(path) as fh:
            last = json.load(fh)
    serial = int(payload["serial"])
    if last is not None:
        if serial < last["serial"]:
            raise BundleError(f"bundle serial {serial} is older than the accepted {last['serial']}")
        if serial == last["serial"] and digest != last["sha256"]:
            raise BundleError(f"a different bundle with serial {serial} was already accepted")
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"serial": serial, "sha256": digest, "node": payload["node"]}, fh)
    os.replace(tmp, path)
    return payload
