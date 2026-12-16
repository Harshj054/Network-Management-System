"""Web UI sessions: which device each proxy port is currently showing.

A device's web UI is fetched by the NMS server and served to the browser from
a port of its own (WEBUI_PROXY_PORTS, 3100-3149 by default), never from the
NMS's port. Being a different origin is the security boundary: the NMS keeps
the user's login in the browser's storage for its own origin, and a device
page served from that origin could read it with a script.

One port is one session: one device and one user, showing one protocol and
port on the device at a time. The api allocates it (POST /devices/{id}/webui-session) and the
proxy (webui_proxy.py) serves it; they share the record through Redis.

    webui:port:<proxy port>              the session (JSON)
    webui:reuse:<user>:<device>          the proxy port, so one user's views
                                         of one device share one port: switching
                                         protocol or port retargets it rather
                                         than taking another

Both expire after IDLE_SECONDS without a request, which frees the port.
"""
import json
import os
import secrets
import time

IDLE_SECONDS = int(os.environ.get("WEBUI_IDLE_SECONDS", "1800"))


def proxy_ports() -> list[int]:
    spec = os.environ.get("WEBUI_PROXY_PORTS", "3100-3149").strip()
    lo, _, hi = spec.partition("-")
    lo, hi = int(lo), int(hi or lo)
    if not (1 <= lo <= hi <= 65535) or hi - lo > 999:
        raise ValueError(f"WEBUI_PROXY_PORTS must be a range like 3100-3149, got {spec!r}")
    return list(range(lo, hi + 1))


def port_key(port: int) -> str:
    return f"webui:port:{port}"


def reuse_key(user_id: int, device_id: int) -> str:
    return f"webui:reuse:{user_id}:{device_id}"


async def open_session(redis, *, user_id: int, device_id: int, ip: str,
                       scheme: str, port: int) -> dict | None:
    """The session for this user and device, pointed at this target: reused
    if still alive, otherwise created on the first free proxy port. None when
    all are taken."""
    rkey = reuse_key(user_id, device_id)
    existing = await redis.get(rkey)
    if existing:
        raw = await redis.get(port_key(int(existing)))
        if raw:
            session = json.loads(raw)
            if session.get("user_id") == user_id and session.get("device_id") == device_id:
                # Opening again starts over at what was chosen, even if the
                # device had redirected this session to another protocol/port.
                session["scheme"], session["port"] = scheme, port
                session["up_scheme"], session["up_port"] = scheme, port
                await save(redis, session)
                await touch(redis, int(existing), session)
                return session

    session = {
        "token": secrets.token_urlsafe(32),
        "user_id": user_id,
        "device_id": device_id,
        "ip": ip,
        # What was asked for when the session was last opened.
        "scheme": scheme,
        "port": port,
        # Where requests go now. Starts the same, and follows the device if it
        # redirects to another protocol or port (HTTP 80 -> HTTPS 443).
        "up_scheme": scheme,
        "up_port": port,
        "created": int(time.time()),
    }
    for proxy_port in proxy_ports():
        # NX: taken atomically, so two requests can never get the same port.
        if await redis.set(port_key(proxy_port), json.dumps({**session, "proxy_port": proxy_port}),
                           ex=IDLE_SECONDS, nx=True):
            session["proxy_port"] = proxy_port
            await redis.set(rkey, proxy_port, ex=IDLE_SECONDS)
            return session
    return None


async def load(redis, proxy_port: int) -> dict | None:
    raw = await redis.get(port_key(proxy_port))
    return json.loads(raw) if raw else None


async def save(redis, session: dict) -> None:
    """Rewrite a session (the proxy follows a device's redirect to another
    protocol or port), keeping its expiry going."""
    await redis.set(port_key(session["proxy_port"]), json.dumps(session), ex=IDLE_SECONDS)


async def touch(redis, proxy_port: int, session: dict) -> None:
    await redis.expire(port_key(proxy_port), IDLE_SECONDS)
    await redis.expire(reuse_key(session["user_id"], session["device_id"]), IDLE_SECONDS)
