"""Getting an anchor somewhere this host cannot retroactively edit.

A hash chain cannot detect truncation, so the head is published outside the
table. Publishing it to a file on the same host is a real control against
an application compromise or a database user, and no control at all against
root on this machine -- who can rewrite the anchor file as easily as the
rows. Closing that gap needs a target this host cannot reach back into.

Two independent mechanisms, because they fail differently:

* **Signing.** An Ed25519 signature over the anchor, with the private key
  readable only by the service account. Someone who can write the anchor
  file but cannot read the key can no longer forge an entry. If the key is
  on this host, root defeats this -- so the key belongs on a token, an HSM,
  or at minimum a path root has to go out of its way to reach.
* **Shipping.** The anchor is handed to an external sink: a command that
  copies it off-box, or an HTTP endpoint. Once it is on a second machine or
  in retention-locked storage, nothing on this host can alter the copy.

Neither is configured by default, because both need a decision about where
the trust actually sits, and a default that looks like protection without
providing any is worse than none. `audit_verify.py --anchor` reports which
are active.
"""
import json
import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger("nms.audit.anchor")

BACKEND_ROOT = Path(__file__).resolve().parents[2]

# Private key for signing anchors. Absent means anchors are unsigned.
SIGNING_KEY_PATH = Path(
    os.environ.get("AUDIT_ANCHOR_KEY", BACKEND_ROOT / "storage" / "anchor-ed25519.key")
)
# Comma-separated sinks. Each is either `command:<argv0> <args...>` (the
# anchor JSON arrives on stdin) or an http(s) URL (POSTed as JSON).
SINKS = [s.strip() for s in os.environ.get("AUDIT_ANCHOR_SINKS", "").split(",") if s.strip()]
SINK_TIMEOUT = int(os.environ.get("AUDIT_ANCHOR_SINK_TIMEOUT", "20"))


def canonical(record: dict) -> bytes:
    """The exact bytes that get signed.

    Excludes the signature fields themselves and anything added after
    signing, so a verifier can reproduce it from the stored record.
    """
    body = {k: v for k, v in record.items()
            if k not in ("signature", "public_key", "sinks", "file")}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


# ── signing ────────────────────────────────────────────────────────────────


def generate_key(path: Path | None = None) -> dict:
    """Create a signing key. Refuses to overwrite an existing one."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    target = Path(path or SIGNING_KEY_PATH)
    if target.exists():
        raise FileExistsError(
            f"{target} already exists. Replacing a signing key makes every "
            f"anchor signed with the old one unverifiable; move it aside "
            f"deliberately if that is what you intend."
        )

    key = ed25519.Ed25519PrivateKey.generate()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    target.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    os.chmod(target, 0o600)

    public = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()
    pub_path = target.with_suffix(".pub")
    pub_path.write_text(public + "\n")
    os.chmod(pub_path, 0o644)
    return {"key": str(target), "public_key": public, "public_key_file": str(pub_path)}


def _load_key():
    from cryptography.hazmat.primitives.asymmetric import ed25519

    if not SIGNING_KEY_PATH.is_file():
        return None
    raw = SIGNING_KEY_PATH.read_bytes()
    if len(raw) != 32:
        log.error("audit: %s is not a 32-byte Ed25519 key; anchors unsigned",
                  SIGNING_KEY_PATH)
        return None
    return ed25519.Ed25519PrivateKey.from_private_bytes(raw)


def sign(record: dict) -> dict:
    """Add a signature if a key is configured. Never fails the anchor."""
    try:
        key = _load_key()
    except Exception:
        log.exception("audit: could not load the anchor signing key")
        return record
    if key is None:
        return record

    from cryptography.hazmat.primitives import serialization

    record["signature"] = key.sign(canonical(record)).hex()
    record["public_key"] = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()
    return record


def verify_signature(record: dict) -> bool | None:
    """True, False, or None when the record carries no signature."""
    sig = record.get("signature")
    pub = record.get("public_key")
    if not sig or not pub:
        return None
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric import ed25519

        public = ed25519.Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub))
        try:
            public.verify(bytes.fromhex(sig), canonical(record))
            return True
        except InvalidSignature:
            return False
    except Exception:
        log.exception("audit: anchor signature could not be checked")
        return False


# ── shipping ───────────────────────────────────────────────────────────────


def ship(record: dict) -> list[dict]:
    """Hand the anchor to each configured sink.

    Failures are reported, not raised. An anchor that reached the local log
    but not the remote one is still better than no anchor, and the result
    says plainly which sinks took it so a silent shipping failure cannot
    masquerade as off-host protection.
    """
    if not SINKS:
        return []

    payload = json.dumps(record, sort_keys=True, separators=(",", ":"))
    results = []
    for sink in SINKS:
        try:
            if sink.startswith("command:"):
                argv = sink[len("command:"):].split()
                proc = subprocess.run(
                    argv, input=payload, text=True, capture_output=True,
                    timeout=SINK_TIMEOUT, check=False,
                )
                ok = proc.returncode == 0
                results.append({
                    "sink": argv[0], "kind": "command", "ok": ok,
                    "detail": (proc.stderr or proc.stdout or "")[:300].strip(),
                })
            elif sink.startswith(("http://", "https://")):
                import urllib.request

                req = urllib.request.Request(
                    sink, data=payload.encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                token = os.environ.get("AUDIT_ANCHOR_SINK_TOKEN")
                if token:
                    req.add_header("Authorization", f"Bearer {token}")
                with urllib.request.urlopen(req, timeout=SINK_TIMEOUT) as resp:
                    results.append({
                        "sink": sink.split("//")[-1].split("/")[0],
                        "kind": "http", "ok": 200 <= resp.status < 300,
                        "detail": f"HTTP {resp.status}",
                    })
            else:
                results.append({
                    "sink": sink, "kind": "unknown", "ok": False,
                    "detail": "Not a command: or http(s):// sink",
                })
        except Exception as exc:
            log.exception("audit: anchor sink %s failed", sink)
            results.append({
                "sink": sink.split(":")[0], "kind": "error", "ok": False,
                "detail": f"{type(exc).__name__}: {exc}"[:300],
            })

    for r in results:
        if not r["ok"]:
            log.error("audit: anchor NOT shipped to %s — %s", r["sink"], r["detail"])
    return results


def protection_status() -> dict:
    """What is actually protecting the anchors right now."""
    signed = SIGNING_KEY_PATH.is_file()
    return {
        "signing": signed,
        "signing_key": str(SIGNING_KEY_PATH) if signed else None,
        "sinks": [s.split(":")[0] if s.startswith("command:") else
                  s.split("//")[-1].split("/")[0] for s in SINKS],
        "off_host": bool(SINKS),
        "summary": _summary(signed, bool(SINKS)),
    }


def _summary(signed: bool, shipped: bool) -> str:
    if shipped and signed:
        return ("Anchors are signed and copied off this host. Altering the "
                "trail undetectably would require both the signing key and "
                "access to the external copy.")
    if shipped:
        return ("Anchors are copied off this host but not signed. The remote "
                "copy constrains this machine; an attacker who reaches the "
                "sink can still write a plausible entry.")
    if signed:
        return ("Anchors are signed but stay on this host. Someone who can "
                "write the anchor file cannot forge an entry without the "
                "key, but root here can read the key.")
    return ("Anchors are stored unsigned on this host. They detect tampering "
            "by the application or by a database user; they do not constrain "
            "root on this machine. Set AUDIT_ANCHOR_SINKS to copy them off-box, "
            "and AUDIT_ANCHOR_KEY to sign them.")
