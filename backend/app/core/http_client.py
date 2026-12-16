"""A small blocking HTTP(S) client run in a thread, for connectors.

Standard library only, so the connectors behave the same in the image and
in the test virtualenv. Responses are capped in size; redirects are not
followed (a connector talks to one configured endpoint).
"""
from __future__ import annotations

import asyncio
import json
import ssl
import urllib.error
import urllib.request

MAX_BYTES = 32 * 1024 * 1024


class HttpError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _context(verify: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def request_sync(method: str, url: str, *, headers: dict | None = None, body: bytes | None = None,
                 verify: bool = True, timeout: float = 30,
                 context: ssl.SSLContext | None = None) -> tuple[int, dict, bytes]:
    """`context` overrides `verify` (a remote poller's CA bundle and client certificate)."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context or _context(verify)), _NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as r:
            data = r.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise HttpError(r.status, "Response too large")
            return r.status, dict(r.headers), data
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(65536) if e.fp else b""


async def request(method: str, url: str, **kw) -> tuple[int, dict, bytes]:
    return await asyncio.to_thread(request_sync, method, url, **kw)


async def get_json(url: str, **kw):
    status, _, data = await request("GET", url, **kw)
    if status != 200:
        raise HttpError(status, f"HTTP {status} from {url.split('?')[0]}")
    return json.loads(data or b"null")
