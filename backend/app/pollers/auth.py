"""How a poller node proves who it is (Task 10.1).

Two ways, chosen per node:

* **token** -- `Authorization: Bearer nmsp_...`. Only the SHA-256 of the
  token is stored; it is shown once, at creation or rotation.
* **mtls** -- mutual TLS terminated by a reverse proxy in front of the API,
  which passes `X-Client-Cert-Verify: SUCCESS` and the certificate's CN in
  `X-Client-Cert-CN`. Those headers are believed only from an address in
  AUDIT_TRUSTED_PROXIES; from anyone else they are ignored, or any client
  could claim any certificate.

A regional poller relaying a child's batch adds `X-Poller-Via` (the hop
chain) and `X-Poller-Via-Token` (its own token). The child is still
authenticated by its own credential; the relay must be one of its ancestors.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import HTTPException, Request
from sqlalchemy import select

TOKEN_PREFIX = "nmsp_"


def new_token() -> tuple[str, str, str]:
    """(token, sha256 hex, display prefix)."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return token, hash_token(token), token[:12]


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization") or ""
    if h.lower().startswith("bearer "):
        t = h[7:].strip()
        return t if t.startswith(TOKEN_PREFIX) else None
    return None


def _from_trusted_proxy(request: Request) -> bool:
    from app.core.config import settings
    peer = getattr(getattr(request, "client", None), "host", None)
    return bool(peer) and peer in settings.trusted_proxies_set


async def _by_token(db, token: str):
    from app.models.poller_node import PollerNode
    digest = hash_token(token)
    node = (await db.execute(select(PollerNode).where(PollerNode.token_hash == digest))).scalar_one_or_none()
    # Constant-time compare against what was found, so timing says nothing.
    if node is None or not hmac.compare_digest(node.token_hash or "", digest):
        return None
    return node


async def authenticate(request: Request, db):
    from app.models.poller_node import PollerNode
    node = None
    token = _bearer(request)
    if token:
        node = await _by_token(db, token)
        if node is not None and node.auth_mode == "mtls":
            node = None
    elif (_from_trusted_proxy(request)
          and request.headers.get("x-client-cert-verify") == "SUCCESS"
          and request.headers.get("x-client-cert-cn")):
        cn = request.headers["x-client-cert-cn"].strip()
        node = (await db.execute(select(PollerNode).where(PollerNode.cert_cn == cn))).scalar_one_or_none()
        if node is not None and node.auth_mode == "token":
            node = None
    if node is None:
        raise HTTPException(401, "Unknown poller node or credential")
    if not node.enabled:
        raise HTTPException(403, "This poller node is disabled")
    return node


async def check_via(request: Request, db, node) -> str | None:
    """Validate a relay hop. Returns the via chain to record, or None if direct."""
    via = (request.headers.get("x-poller-via") or "").strip()
    if not via:
        return None
    names = [v.strip() for v in via.split(",") if v.strip()][:8]
    token = (request.headers.get("x-poller-via-token") or "").strip()
    hop = await _by_token(db, token) if token.startswith(TOKEN_PREFIX) else None
    if hop is None or not hop.enabled or not names or hop.name != names[-1]:
        raise HTTPException(403, "The relaying poller could not be authenticated")
    from app.models.poller_node import PollerNode
    ancestors: set[str] = set()
    current = node.parent_id
    while current is not None and len(ancestors) < 16:
        parent = await db.get(PollerNode, current)
        if parent is None or parent.name in ancestors:
            break
        ancestors.add(parent.name)
        current = parent.parent_id
    if any(n not in ancestors for n in names):
        raise HTTPException(403, "A relay must be one of the node's upstream pollers")
    return ",".join(names)[:255]
