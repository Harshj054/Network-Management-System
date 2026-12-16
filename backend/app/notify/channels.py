"""Channel registry and delivery (Task 5.1).

Each kind has a config validator and a deliverer. `email` and `sms` are named
slots with no deliverer: the API refuses to create them and the dispatcher
skips them, so they can be filled in later without changing anything else.

Every deliverer takes (channel config, secret, context, recipients) and
returns a detail dict, or raises DeliveryError.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlparse

from app.notify import render as R

SEVERITIES = ("critical", "major", "minor", "warning")
SOUNDS = ("siren", "alarm", "beep", "chime", "bell")
DEFAULT_AUDIO = {
    "critical": {"enabled": True, "sound": "siren", "volume": 0.9},
    "major": {"enabled": True, "sound": "alarm", "volume": 0.8},
    "minor": {"enabled": True, "sound": "beep", "volume": 0.6},
    "warning": {"enabled": True, "sound": "chime", "volume": 0.5},
}

BACKEND_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SCRIPT_MAX_TIMEOUT = 120
SCRIPT_MAX_ARGS = 20
OUTPUT_CAP = 2000
NMS_ENTERPRISE_OID = "1.3.6.1.4.1.8072.9999.5"   # NET-SNMP experimental arc
OID = re.compile(r"^\d+(\.\d+)+$")


class DeliveryError(Exception):
    pass


class ConfigError(ValueError):
    pass


def script_dir() -> Path:
    return Path(os.environ.get("NOTIFY_SCRIPT_DIR") or BACKEND_ROOT / "storage" / "notify_scripts")


def allowed_scripts() -> list[str]:
    """The allow-list is the directory: executable regular files placed there
    by someone with access to the server. The UI can pick, never upload."""
    d = script_dir()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.iterdir()):
        if (SCRIPT_NAME.match(p.name) and p.is_file() and not p.is_symlink()
                and os.access(p, os.X_OK)):
            out.append(p.name)
    return out


# ── Validators ─────────────────────────────────────────────────────────────

def _v_popup(c: dict) -> dict:
    return {"title": str(c.get("title") or R.DEFAULT_TITLE)[:200],
            "text": str(c.get("text") or R.DEFAULT_TEXT)[:2000]}


def _v_audio(c: dict) -> dict:
    return {"title": str(c.get("title") or R.DEFAULT_TITLE)[:200],
            "text": str(c.get("text") or R.DEFAULT_TEXT)[:2000]}


def _v_script(c: dict) -> dict:
    name = str(c.get("script") or "")
    if name not in allowed_scripts():
        raise ConfigError(f"'{name}' is not an allow-listed script in {script_dir()}")
    args = c.get("args") or []
    if not isinstance(args, list) or len(args) > SCRIPT_MAX_ARGS:
        raise ConfigError(f"args must be a list of at most {SCRIPT_MAX_ARGS} strings")
    timeout = int(c.get("timeout_s") or 30)
    if not 1 <= timeout <= SCRIPT_MAX_TIMEOUT:
        raise ConfigError(f"timeout_s must be 1 to {SCRIPT_MAX_TIMEOUT}")
    return {"script": name, "args": [str(a)[:500] for a in args], "timeout_s": timeout}


def _v_trap(c: dict) -> dict:
    host = str(c.get("host") or "").strip()
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        if not re.match(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$", host):
            raise ConfigError("host must be an IP address or host name")
    port = int(c.get("port") or 162)
    if not 1 <= port <= 65535:
        raise ConfigError("port must be 1 to 65535")
    ent = str(c.get("enterprise_oid") or NMS_ENTERPRISE_OID).strip().lstrip(".")
    if not OID.match(ent):
        raise ConfigError("enterprise_oid must be a numeric OID")
    return {"host": host, "port": port, "enterprise_oid": ent}


def _v_webhook(c: dict) -> dict:
    url = str(c.get("url") or "").strip()
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ConfigError("url must be an http:// or https:// address")
    fmt = c.get("format") or "json"
    if fmt not in ("json", "xml"):
        raise ConfigError("format is json or xml")
    method = (c.get("method") or "POST").upper()
    if method not in ("POST", "PUT"):
        raise ConfigError("method is POST or PUT")
    template = c.get("template") or None
    if template:
        ctx = {k: "x" for k in R.VARIABLES}
        if fmt == "json":
            try:
                R.render_json(template, ctx)
            except ValueError as e:
                raise ConfigError(f"the JSON template does not render to valid JSON: {e}")
    headers = c.get("headers") or {}
    if not isinstance(headers, dict) or len(headers) > 20 or any(
            not re.match(r"^[A-Za-z0-9-]{1,64}$", str(k)) for k in headers):
        raise ConfigError("headers must be at most 20 name: value pairs")
    auth_header = c.get("auth_header") or None
    if auth_header and not re.match(r"^[A-Za-z0-9-]{1,64}$", auth_header):
        raise ConfigError("auth_header must be a header name")
    timeout = int(c.get("timeout_s") or 10)
    if not 1 <= timeout <= 30:
        raise ConfigError("timeout_s must be 1 to 30")
    return {"url": url, "method": method, "format": fmt, "template": template,
            "headers": {str(k): str(v)[:500] for k, v in headers.items()},
            "auth_header": auth_header, "verify_tls": bool(c.get("verify_tls", True)),
            "timeout_s": timeout}


# ── Deliverers ─────────────────────────────────────────────────────────────

async def _d_script(cfg: dict, secret: str | None, ctx: dict, recipients: list) -> dict:
    name = cfg["script"]
    if name not in allowed_scripts():
        raise DeliveryError(f"script '{name}' is no longer allow-listed")
    path = script_dir() / name
    argv = [str(path)] + [R.render(a, ctx) for a in cfg.get("args", [])]
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
    env.update({f"NMS_{k.upper()}": "" if v is None else str(v)[:1000]
                for k, v in ctx.items() if k != "SEVERITY"})
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL, cwd=str(script_dir()), env=env,
        start_new_session=True)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), cfg.get("timeout_s", 30))
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise DeliveryError(f"script timed out after {cfg.get('timeout_s', 30)} s")
    text = (out or b"").decode("utf-8", errors="replace")[:OUTPUT_CAP]
    if proc.returncode != 0:
        raise DeliveryError(f"script exited {proc.returncode}: {text[-300:]}")
    return {"exit_code": 0, "output": text}


async def _d_trap(cfg: dict, secret: str | None, ctx: dict, recipients: list) -> dict:
    from pysnmp.hlapi.asyncio import (
        CommunityData, ContextData, NotificationType, ObjectIdentity, ObjectType, SnmpEngine,
        UdpTransportTarget, sendNotification,
    )
    from pysnmp.proto.rfc1902 import Integer32, OctetString
    ent = cfg["enterprise_oid"]
    trap_oid = f"{ent}.0.1"
    values = [
        (1, Integer32(int(ctx.get("alarm_id") or 0))),
        (2, OctetString(ctx.get("severity") or "")),
        (3, OctetString(str(ctx.get("message") or "")[:900])),
        (4, OctetString(ctx.get("device_ip") or "")),
        (5, OctetString(str(ctx.get("device") or "")[:200])),
        (6, OctetString(ctx.get("source") or "")),
        (7, OctetString(ctx.get("event") or "")),
        (8, OctetString(ctx.get("triggered_at") or "")),
        (9, OctetString(ctx.get("category") or "")),
    ]
    nt = NotificationType(ObjectIdentity(trap_oid)).addVarBinds(
        *[ObjectType(ObjectIdentity(f"{ent}.1.{n}"), v) for n, v in values])
    engine = SnmpEngine()
    try:
        target = UdpTransportTarget((cfg["host"], cfg["port"]), timeout=3, retries=0)
        err, _, _, _ = await asyncio.wait_for(sendNotification(
            engine, CommunityData(secret or "public", mpModel=1), target, ContextData(),
            "trap", nt, lookupMib=False), 10)
    except asyncio.TimeoutError:
        raise DeliveryError("sending the trap timed out")
    except OSError as e:
        raise DeliveryError(f"could not send the trap: {e}")
    finally:
        engine.transportDispatcher.closeDispatcher()
    if err:
        raise DeliveryError(f"trap not sent: {err}")
    return {"to": f"{cfg['host']}:{cfg['port']}", "trap_oid": trap_oid}


async def _d_webhook(cfg: dict, secret: str | None, ctx: dict, recipients: list) -> dict:
    import aiohttp
    if cfg["format"] == "xml":
        body, ctype = R.render_xml(cfg.get("template"), ctx), "application/xml"
    else:
        body, ctype = R.render_json(cfg.get("template"), ctx), "application/json"
    headers = {"Content-Type": ctype, "User-Agent": "NetOrbit-NMS-notifier",
               **{k: R.render(v, ctx) for k, v in (cfg.get("headers") or {}).items()}}
    if cfg.get("auth_header") and secret:
        headers[cfg["auth_header"]] = secret
    timeout = aiohttp.ClientTimeout(total=cfg.get("timeout_s", 10))
    try:
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.request(cfg["method"], cfg["url"], data=body.encode(),
                                 headers=headers, ssl=None if cfg.get("verify_tls", True) else False,
                                 allow_redirects=False) as resp:
                text = (await resp.text(errors="replace"))[:500]
                if resp.status >= 300:
                    raise DeliveryError(f"HTTP {resp.status}: {text[:200]}")
                return {"status": resp.status, "response": text}
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        raise DeliveryError(f"webhook failed: {type(e).__name__} {e}"[:300])


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    available: bool
    validate: Callable[[dict], dict] | None
    deliver: Callable[..., Awaitable[dict]] | None = None
    personal: bool = False         # delivered to people in the UI (popup, audio)
    secret_label: str | None = None
    note: str = ""


REGISTRY: dict[str, Kind] = {
    "popup": Kind("popup", "UI pop-up", True, _v_popup, personal=True,
                  note="A dialog that stays on screen until the person acknowledges it."),
    "audio": Kind("audio", "Audio alert", True, _v_audio, personal=True,
                  note="Plays each person's own sound for the alarm's severity."),
    "script": Kind("script", "Script", True, _v_script, _d_script,
                   note="Runs an allow-listed program with arguments and a timeout."),
    "snmp_trap": Kind("snmp_trap", "SNMP v2c trap", True, _v_trap, _d_trap,
                      secret_label="Community", note="Forwards the alarm as an SNMPv2c trap."),
    "webhook": Kind("webhook", "Webhook (JSON / XML)", True, _v_webhook, _d_webhook,
                    secret_label="Auth header value",
                    note="POSTs or PUTs a JSON or XML document built from a template."),
    # Reserved slots: not implemented in this phase.
    "email": Kind("email", "Email", False, None, note="Reserved: not implemented."),
    "sms": Kind("sms", "SMS", False, None, note="Reserved: not implemented."),
}


def validate(kind: str, config: dict) -> dict:
    k = REGISTRY.get(kind)
    if k is None:
        raise ConfigError(f"unknown channel kind '{kind}'")
    if not k.available:
        raise ConfigError(f"{k.label} delivery is not available in this version")
    return k.validate(config or {})
