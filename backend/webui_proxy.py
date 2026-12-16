"""Device web UI proxy: the NMS server fetches the device's pages for the browser.

The browser never connects to the device. It talks to this proxy on one of
the WEBUI_PROXY_PORTS (3100-3149), and the proxy makes every request to the
device itself, from the NMS server. Each port is one session (see
app.core.webui_sessions): one device, one user, one protocol and port.

Why a port per session rather than a path under the NMS:
* Security. A device page is foreign code. On the NMS's own origin its
  scripts could read the user's login from the browser's storage; on another
  port it is another origin and cannot.
* Fidelity. Device pages use absolute paths ("/login.cgi", "/js/app.js").
  When the whole origin belongs to one device, those work unchanged; under a
  path prefix every one of them would need rewriting.

Per request the proxy:
* admits only the browser holding the session's cookie (set by /__nms/auth);
* forwards to the device with the device's own Host, Origin and Referer;
* accepts self-signed device certificates (most devices have one);
* strips the headers that stop a page from being framed;
* rewrites top.location jumps in device HTML so login stays inside the frame;
* rewrites redirects to the device back onto the proxy, following a switch
  to another protocol or port on the same device (HTTP 80 -> HTTPS 443);
* renames the device's cookies with a per-port prefix: browsers share cookies
  across all ports of a host, so two devices' "session" cookies would
  otherwise overwrite each other;
* relays WebSockets, which some device UIs use for live views.

Run: python webui_proxy.py   (the container role "webproxy").
"""
import asyncio
import html
import ipaddress
import logging
import re
import ssl
import time
import warnings
from urllib.parse import urlsplit

import aiohttp
import redis.asyncio as aioredis
from aiohttp import web

from app.core import webui_sessions
from app.core.config import settings
from app.core.webui_html import (
    HTML_TYPES,
    REWRITTEN_DROP_HEADERS,
    decompress,
    rewrite_html,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s webui-proxy: %(message)s")
log = logging.getLogger("webui-proxy")

AUTH_PATH = "/__nms/auth"
COOKIE_PREFIX = "nmsw"  # device cookies become nmsw<port>_<name>

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "proxy-connection",
}
# Response headers that would stop the page from showing inside the NMS.
FRAME_BLOCKERS = {"x-frame-options"}
# Set by aiohttp itself on the way out, or meaningless after proxying.
DROP_RESPONSE = HOP_BY_HOP | FRAME_BLOCKERS | {"content-length", "strict-transport-security"}

# A session is extended at most this often, not on every asset request.
TOUCH_EVERY = 30.0

_last_touch: dict[int, float] = {}


def _auth_cookie(proxy_port: int) -> str:
    return f"{COOKIE_PREFIX}{proxy_port}_auth"


def _device_prefix(proxy_port: int) -> str:
    return f"{COOKIE_PREFIX}{proxy_port}_c_"


def _device_cookies(header: str, prefix: str) -> list[str]:
    """This port's cookies as the browser sent them, prefix removed.

    Keep the raw value, quotes included: FortiGate rejects its own
    /static/ files when its quoted APS/CSRF cookies are normalised by a
    cookie parser.
    """
    found = []
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.startswith(prefix):
            found.append(f"{name[len(prefix):]}={value}")
    return found


def _host_for_url(ip: str) -> str:
    return f"[{ip}]" if ":" in ip else ip


def _origin(scheme: str, ip: str, port: int) -> str:
    default = {"http": 80, "https": 443}[scheme]
    host = _host_for_url(ip)
    return f"{scheme}://{host}" if port == default else f"{scheme}://{host}:{port}"


def _page(status: int, title: str, message: str) -> web.Response:
    body = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center;
         font: 14px/1.55 system-ui, -apple-system, Segoe UI, sans-serif;
         background: #f6f7f9; color: #1d2330; }}
  main {{ max-width: 520px; padding: 28px 32px; background: #fff; border: 1px solid #e3e6eb;
         border-radius: 10px; box-shadow: 0 1px 3px rgba(0,0,0,.06); }}
  h1 {{ margin: 0 0 8px; font-size: 16px; }}
  p {{ margin: 0; color: #4a5263; }}
  code {{ font: 12.5px ui-monospace, Menlo, Consolas, monospace; color: #1d2330; }}
</style></head><body><main><h1>{html.escape(title)}</h1><p>{message}</p></main></body></html>"""
    return web.Response(status=status, text=body, content_type="text/html",
                        headers={"Cache-Control": "no-store"})


def _local_port(request: web.Request) -> int:
    return request.transport.get_extra_info("sockname")[1]


async def _session_for(request: web.Request) -> dict | None:
    redis = request.app["redis"]
    proxy_port = _local_port(request)
    session = await webui_sessions.load(redis, proxy_port)
    if not session:
        return None
    token = request.cookies.get(_auth_cookie(proxy_port))
    if not token or token != session["token"]:
        return None
    now = time.monotonic()
    if now - _last_touch.get(proxy_port, 0) > TOUCH_EVERY:
        _last_touch[proxy_port] = now
        await webui_sessions.touch(redis, proxy_port, session)
    return session


# ── Request and response rewriting ──────────────────────────────────────

def _upstream_headers(request: web.Request, session: dict) -> dict:
    proxy_port = session["proxy_port"]
    origin = _origin(session["up_scheme"], session["ip"], session["up_port"])
    out = {}
    for name, value in request.headers.items():
        low = name.lower()
        # Keep Content-Length: without it aiohttp streams the body chunked,
        # which FortiGate's /logincheck rejects with 302 /error/1.
        if low in HOP_BY_HOP or low in {"host", "cookie"}:
            continue
        if low in {"origin", "referer"}:
            # The device sees requests coming from itself, as when browsed directly.
            parts = urlsplit(value)
            value = origin + (parts.path or "") + (f"?{parts.query}" if parts.query else "") \
                if low == "referer" else origin
        out[name] = value
    out["Host"] = urlsplit(origin).netloc

    # Only this port's device cookies, under their original names.
    cookies = _device_cookies(request.headers.get("Cookie", ""), _device_prefix(proxy_port))
    if cookies:
        out["Cookie"] = "; ".join(cookies)
    return out


_CSP_FRAME = re.compile(r"(^|;)\s*frame-ancestors[^;]*", re.IGNORECASE)


def _rewrite_set_cookie(value: str, proxy_port: int) -> str | None:
    """Prefix the name; drop Domain (it names the device) and Secure (the
    proxy speaks plain HTTP to the browser, where a Secure cookie is never
    stored); relax SameSite=None, which browsers reject without Secure."""
    name_value, _, attrs = value.partition(";")
    name, eq, val = name_value.partition("=")
    if not eq or not name.strip():
        return None
    kept = []
    for attr in attrs.split(";"):
        a = attr.strip()
        if not a:
            continue
        key = a.split("=", 1)[0].strip().lower()
        if key in {"domain", "secure"}:
            continue
        if key == "samesite":
            a = "SameSite=Lax"
        kept.append(a)
    return "; ".join([f"{_device_prefix(proxy_port)}{name.strip()}={val}"] + kept)


async def _rewrite_location(value: str, session: dict) -> str:
    """Redirects to the device come back to the proxy. A redirect to another
    protocol or port on the same device moves the session there; anything
    else (another host) is left alone and leaves the proxy."""
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        return value  # already relative
    try:
        same_host = ipaddress.ip_address((parts.hostname or "").strip("[]")) == ipaddress.ip_address(session["ip"])
    except ValueError:
        same_host = False
    if not same_host or parts.scheme not in ("http", "https"):
        return value
    port = parts.port or {"http": 80, "https": 443}[parts.scheme]
    if (parts.scheme, port) != (session["up_scheme"], session["up_port"]):
        session["up_scheme"], session["up_port"] = parts.scheme, port
        # Shared through Redis, so every request after this one follows.
        # The session dict is this request's copy; save it as the record.
        log.info("port %s now follows %s://%s:%s", session["proxy_port"], parts.scheme, session["ip"], port)
    path = parts.path or "/"
    return path + (f"?{parts.query}" if parts.query else "") + (f"#{parts.fragment}" if parts.fragment else "")


async def _follow(redis, session: dict, was: tuple) -> None:
    """Record that the device moved this session to another protocol/port.

    Re-read first: the user may have picked another target in the NMS while
    this request was in flight, and writing back this request's older copy
    would undo that choice."""
    latest = await webui_sessions.load(redis, session["proxy_port"])
    if not latest or latest["token"] != session["token"]:
        return
    if (latest["up_scheme"], latest["up_port"]) != was:
        return  # changed meanwhile; the newer choice wins
    latest["up_scheme"], latest["up_port"] = session["up_scheme"], session["up_port"]
    await webui_sessions.save(redis, latest)


def _why(exc: BaseException, scheme: str) -> str:
    """The connection failure in words, not the library's message."""
    if isinstance(exc, (asyncio.TimeoutError, aiohttp.ServerTimeoutError)):
        return "the device did not answer within 10 seconds"
    if isinstance(exc, aiohttp.ClientConnectorCertificateError):
        return "its HTTPS certificate could not be used"
    if isinstance(exc, aiohttp.ClientSSLError):
        return "the HTTPS handshake failed (the port may not speak HTTPS)"
    if isinstance(exc, aiohttp.ServerDisconnectedError):
        return "the device closed the connection (the port may not speak this protocol)"
    if isinstance(exc, aiohttp.ClientConnectorError) and isinstance(getattr(exc, "os_error", None), ssl.SSLError):
        return "the HTTPS handshake failed (the port may not speak HTTPS; try HTTP)"
    if isinstance(exc, aiohttp.ClientOSError) and exc.errno == 104:
        return ("the device reset the connection"
                + (" (the port may speak HTTPS rather than HTTP; try HTTPS)" if scheme == "http" else ""))
    if isinstance(exc, aiohttp.ClientConnectorError):
        err = getattr(exc, "os_error", None)
        errno = getattr(err, "errno", None)
        if errno == 111:
            return "the connection was refused (nothing is listening on that port)"
        if errno in (113, 101):
            return "there is no route to the device from the NMS server"
        if errno == 110:
            return "the device did not answer"
        return "the connection failed"
    return str(exc) or exc.__class__.__name__


# ── Handlers ────────────────────────────────────────────────────────────

async def handle_auth(request: web.Request) -> web.StreamResponse:
    proxy_port = _local_port(request)
    session = await webui_sessions.load(request.app["redis"], proxy_port)
    token = request.query.get("t", "")
    if not session or not token or token != session["token"]:
        return _page(401, "This web UI link has expired",
                     "Open the device's Web UI again from the NMS.")
    resp = web.Response(status=302, headers={"Location": "/"})
    # HttpOnly: the device page's scripts cannot read it. SameSite=Lax is
    # enough: the NMS and this port are the same site (ports do not count).
    resp.set_cookie(_auth_cookie(proxy_port), token, httponly=True, samesite="Lax", path="/")
    resp.headers["Cache-Control"] = "no-store"
    return resp


async def handle(request: web.Request) -> web.StreamResponse:
    if request.path == AUTH_PATH:
        return await handle_auth(request)

    session = await _session_for(request)
    if session is None:
        return _page(401, "This web UI session has ended",
                     "Sessions end after a while without use. Open the device's Web UI again from the NMS.")

    origin = _origin(session["up_scheme"], session["ip"], session["up_port"])
    target = origin + request.rel_url.raw_path_qs
    up_state = (session["up_scheme"], session["up_port"])

    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _relay_websocket(request, session, origin)

    client: aiohttp.ClientSession = request.app["client"]
    try:
        upstream = await client.request(
            request.method, target,
            headers=_upstream_headers(request, session),
            data=request.content if request.can_read_body else None,
            allow_redirects=False,
        )
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        reason = _why(exc, session["up_scheme"])
        return _page(502, f"Could not reach {session['ip']}",
                     f"The NMS server could not connect to <code>{html.escape(origin)}</code>: "
                     f"{html.escape(reason)}.<br><br>The device may have no web interface on this "
                     f"protocol and port. Choose another one in the NMS.")

    async with upstream:
        body = None
        content_type = upstream.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type in HTML_TYPES:
            encoding = upstream.headers.get("Content-Encoding", "").strip().lower()
            if not encoding:
                body = rewrite_html(await upstream.read())
            elif encoding in ("gzip", "deflate"):
                decoded = decompress(await upstream.read(), encoding)
                if decoded is not None:
                    body = rewrite_html(decoded)
        resp = web.StreamResponse(status=upstream.status, reason=upstream.reason)
        for name, value in upstream.headers.items():
            low = name.lower()
            if low in DROP_RESPONSE or (body is not None and low in REWRITTEN_DROP_HEADERS):
                continue
            if low == "set-cookie":
                rewritten = _rewrite_set_cookie(value, session["proxy_port"])
                if rewritten:
                    resp.headers.add("Set-Cookie", rewritten)
                continue
            if low == "location":
                value = await _rewrite_location(value, session)
            elif low in {"content-security-policy", "content-security-policy-report-only"}:
                value = _CSP_FRAME.sub(r"\1", value).strip("; ")
                if not value:
                    continue
            resp.headers.add(name, value)
        if (session["up_scheme"], session["up_port"]) != up_state:
            await _follow(request.app["redis"], session, up_state)

        await resp.prepare(request)
        if body is not None:
            await resp.write(body)
        else:
            async for chunk in upstream.content.iter_chunked(64 * 1024):
                await resp.write(chunk)
        await resp.write_eof()
        return resp


async def _relay_websocket(request: web.Request, session: dict, origin: str) -> web.StreamResponse:
    ws_origin = origin.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    target = ws_origin + request.rel_url.raw_path_qs
    headers = {k: v for k, v in _upstream_headers(request, session).items()
               if k.lower() not in {"sec-websocket-key", "sec-websocket-version",
                                    "sec-websocket-extensions", "sec-websocket-protocol"}}
    protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
    client: aiohttp.ClientSession = request.app["client"]
    try:
        upstream = await client.ws_connect(target, headers=headers, protocols=protocols, ssl=False)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        return web.Response(status=502, text=f"WebSocket to the device failed: {exc}")

    down = web.WebSocketResponse(protocols=[upstream.protocol] if upstream.protocol else ())
    await down.prepare(request)

    async def pump(src, dst):
        async for msg in src:
            if msg.type == aiohttp.WSMsgType.TEXT:
                await dst.send_str(msg.data)
            elif msg.type == aiohttp.WSMsgType.BINARY:
                await dst.send_bytes(msg.data)
            else:
                break

    tasks = [asyncio.create_task(pump(down, upstream)), asyncio.create_task(pump(upstream, down))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await upstream.close()
        await down.close()
    return down


# ── Server ──────────────────────────────────────────────────────────────

async def _startup(app: web.Application) -> None:
    app["redis"] = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    insecure = ssl.create_default_context()
    # Device certificates are almost always self-signed; this leg is between
    # the NMS server and the device, chosen by an authorised user.
    insecure.check_hostname = False
    insecure.verify_mode = ssl.CERT_NONE
    # Old device firmware often only speaks TLS 1.0/1.1 and weak ciphers.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)  # TLS 1.0 is the point
            insecure.minimum_version = ssl.TLSVersion.TLSv1
        insecure.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError):
        pass
    app["client"] = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=insecure, limit=200),
        timeout=aiohttp.ClientTimeout(total=None, connect=10, sock_read=120),
        auto_decompress=False,   # bodies pass through as the device sent them
        cookie_jar=aiohttp.DummyCookieJar(),  # cookies belong to the browser
    )


async def _cleanup(app: web.Application) -> None:
    await app["client"].close()
    await app["redis"].aclose()


async def main() -> None:
    app = web.Application(client_max_size=1024 ** 3)  # firmware uploads
    app.router.add_route("*", "/{tail:.*}", handle)
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    ports = webui_sessions.proxy_ports()
    for port in ports:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("serving device web UIs on ports %s-%s", ports[0], ports[-1])
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
