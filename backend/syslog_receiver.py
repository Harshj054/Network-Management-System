"""
Standalone async syslog receiver daemon (UDP port 514).

Run:  sudo python syslog_receiver.py
      sudo python syslog_receiver.py --port 1514   (non-privileged port for testing)

Architecture:
  1. Binds a UDP socket on port 514 (or configurable).
  2. Parses incoming RFC 3164 / RFC 5424 syslog messages.
  3. Correlates source IP with devices table.
  4. Stores parsed log in syslogs table.
  5. Evaluates severity for alert generation.
  6. Publishes alerts to Redis Pub/Sub "nms_realtime".
"""

import argparse
import hashlib
import asyncio
import json
import logging
import re
from datetime import datetime, timezone

import redis.asyncio as aioredis
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.device import Device
from app.models.syslog import Syslog
from app.alarms.contract import AlarmEvent, Severity, raise_alarm
from app.core import realtime
from app.models.alert_rule import AlertRule

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("syslog_receiver")

SEVERITY_NAMES = {
    0: "emergency", 1: "alert", 2: "critical", 3: "error",
    4: "warning", 5: "notice", 6: "info", 7: "debug",
}
SEVERITY_LEVELS = {v: k for k, v in SEVERITY_NAMES.items()}

# RFC 3164 pattern: <PRI>TIMESTAMP HOSTNAME MSG
RFC3164_RE = re.compile(
    r"<(\d{1,3})>"
    r"(\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})?\s*"
    r"(\S+)?\s*"
    r"(.*)"
)

# Device IP cache to avoid constant DB lookups
_device_cache: dict[str, int] = {}
_cache_expiry = 0


async def refresh_device_cache():
    global _device_cache, _cache_expiry
    now = asyncio.get_event_loop().time()
    if now < _cache_expiry:
        return
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Device.id, Device.ip_address))
        _device_cache = {row.ip_address: row.id for row in result}
    _cache_expiry = now + 60  # refresh every 60s


# RFC 5424: <PRI>1 TIMESTAMP HOSTNAME APP-NAME PROCID MSGID STRUCTURED-DATA MSG
RFC5424_RE = re.compile(
    r"<(\d{1,3})>1 (\S+) (\S+) (\S+) (\S+) (\S+) (-|(?:\[(?:[^\]\\]|\\.)*\])+)\s?(.*)",
    re.S,
)
# RFC 3164 tag at the start of the message: "sshd[1234]: ..." or "kernel: ...".
TAG_RE = re.compile(r"^([A-Za-z0-9_.\-/]{1,48})(?:\[\d+\])?:\s")
# Cisco-style mnemonic: "%LINK-3-UPDOWN:" (facility LINK, mnemonic UPDOWN).
MNEMONIC_RE = re.compile(r"%([A-Z0-9_]{1,30})-(\d)-([A-Z0-9_]{1,30})\b")


def _nil(v: str | None) -> str | None:
    return None if v in (None, "", "-") else v


def header_fields(message: str, hostname: str | None = None) -> tuple[str | None, str | None]:
    """(app_name, msgid) from an RFC 3164 message: the tag, else the Cisco
    facility; the Cisco mnemonic (FACILITY-SEV-MNEMONIC) as the message id."""
    app = None
    m = TAG_RE.match(message)
    if m:
        app = m.group(1)
    elif hostname and hostname.endswith(":") and TAG_RE.match(hostname + " "):
        app = TAG_RE.match(hostname + " ").group(1)
    msgid = None
    c = MNEMONIC_RE.search(message[:200])
    if c:
        msgid = f"{c.group(1)}-{c.group(2)}-{c.group(3)}"
        app = app or c.group(1)
    if app and app.isdigit():       # a Cisco sequence number ("123:"), not a program
        app = c.group(1) if c else None
    return (app[:48] if app else None), (msgid[:64] if msgid else None)


def parse_syslog(data: bytes, source_ip: str) -> dict | None:
    try:
        text = data.decode("utf-8", errors="replace").strip()
    except Exception:
        return None

    m5 = RFC5424_RE.match(text)
    if m5:
        pri = int(m5.group(1))
        severity_num = pri & 0x07
        message = (m5.group(8) or "").lstrip("\ufeff").strip()
        app, msgid = _nil(m5.group(4)), _nil(m5.group(6))
        if msgid is None or app is None:
            a2, m2 = header_fields(message)
            app, msgid = app or a2, msgid or m2
        return {
            "facility": pri >> 3,
            "severity_num": severity_num,
            "severity": SEVERITY_NAMES.get(severity_num, "info"),
            "hostname": _nil(m5.group(3)) or source_ip,
            "message": message,
            "app_name": app[:48] if app else None,
            "msgid": msgid[:64] if msgid else None,
        }

    m = RFC3164_RE.match(text)
    if not m:
        app, msgid = header_fields(text)
        return {
            "facility": 1,
            "severity_num": 6,
            "severity": "info",
            "hostname": source_ip,
            "message": text,
            "app_name": app,
            "msgid": msgid,
        }

    pri = int(m.group(1))
    facility = pri >> 3
    severity_num = pri & 0x07
    severity = SEVERITY_NAMES.get(severity_num, "info")
    hostname = m.group(3) or source_ip
    message = (m.group(4) or "").strip()
    app, msgid = header_fields(message, m.group(3))

    return {
        "facility": facility,
        "severity_num": severity_num,
        "severity": severity,
        "hostname": hostname,
        "message": message,
        "app_name": app,
        "msgid": msgid,
    }


async def process_syslog(source_ip: str, parsed: dict, redis_client: aioredis.Redis):
    await refresh_device_cache()

    device_id = _device_cache.get(source_ip)
    if device_id is None:
        # Auto-register unknown source as new device
        async with AsyncSessionLocal() as session:
            dev = Device(ip_address=source_ip, hostname=parsed.get("hostname"), status="up")
            session.add(dev)
            await session.commit()
            await session.refresh(dev)
            device_id = dev.id
            _device_cache[source_ip] = device_id
            log.info(f"Auto-registered device {source_ip} (id={device_id})")

    now = datetime.now(timezone.utc)

    # Store syslog
    async with AsyncSessionLocal() as session:
        syslog_entry = Syslog(
            timestamp=now,
            device_id=device_id,
            facility=parsed["facility"],
            severity=parsed["severity"],
            message=parsed["message"],
            app_name=parsed.get("app_name"),
            msgid=parsed.get("msgid"),
        )
        session.add(syslog_entry)
        await session.commit()

    # Evaluate alert conditions (K1). emerg/alert/crit -> Critical, err ->
    # Major; warning and below are not alarms (decision 10). Repeats of the
    # same message fold into one alarm with a count (Task 2.1).
    alert_generated = False
    severity = Severity.from_syslog(parsed["severity_num"])
    if severity is not None:
        outcome = await raise_alarm(AlarmEvent(
            source="syslog", device_id=device_id, severity=severity,
            message=f"Syslog {parsed['severity'].upper()}: {parsed['message'][:200]}",
            at=now, rule_ref="syslog", dedup_key=syslog_dedup_key(device_id, severity, parsed["message"]),
        ), redis=redis_client)
        alert_generated = outcome.action == "inserted"

    # Always publish syslog event for live feed
    await realtime.publish(redis_client, realtime.SyslogEvent(
        device_id=device_id, ip_address=source_ip, severity=parsed["severity"],
        message=parsed["message"][:500], timestamp=now.isoformat()))

    if alert_generated:
        log.warning(f"ALERT from {source_ip}: {parsed['severity']} — {parsed['message'][:80]}")


# What varies between repeats of "the same" message: numbers, addresses,
# hex. Masked before the message becomes part of the de-duplication key, so
# "Gi0/1 down, 3 retries" and "Gi0/1 down, 4 retries" are one alarm.
_MASKS = (
    (re.compile(r"\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.I), "<mac>"),
    (re.compile(r"\b(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}\b", re.I), "<mac>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"\b(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}\b", re.I), "<ip6>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<hex>"),
    (re.compile(r"\b[0-9a-f]{8,}\b", re.I), "<hex>"),
    (re.compile(r"(?<![A-Za-z/])\d+(?:\.\d+)?"), "<n>"),
)


def normalise_message(message: str) -> str:
    """The shape of a syslog message with its varying parts masked.

    Interface names keep their numbers (Gi0/1 and Gi0/2 are different
    problems): a digit run directly after a letter or slash is not masked.
    """
    out = message.strip()
    for pattern, mask in _MASKS:
        out = pattern.sub(mask, out)
    return re.sub(r"\s+", " ", out).lower()


def syslog_dedup_key(device_id: int, severity, message: str) -> str:
    digest = hashlib.sha1(normalise_message(message).encode()).hexdigest()[:20]
    return f"syslog:{device_id}:{Severity.parse(severity).value}:{digest}"


class SyslogProtocol(asyncio.DatagramProtocol):
    def __init__(self, redis_client: aioredis.Redis, loop: asyncio.AbstractEventLoop):
        self.redis_client = redis_client
        self.loop = loop

    def datagram_received(self, data: bytes, addr: tuple):
        source_ip = addr[0]
        parsed = parse_syslog(data, source_ip)
        if parsed:
            self.loop.create_task(process_syslog(source_ip, parsed, self.redis_client))

    def error_received(self, exc):
        log.error(f"UDP error: {exc}")


async def main(port: int):
    log.info(f"Syslog receiver starting on UDP port {port}")
    redis_client = aioredis.from_url(settings.REDIS_URL)

    try:
        await redis_client.ping()
        log.info("Redis connected")
    except Exception as e:
        log.warning(f"Redis unavailable ({e})")

    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        lambda: SyslogProtocol(redis_client, loop),
        local_addr=("0.0.0.0", port),
    )

    log.info(f"Listening for syslog on UDP 0.0.0.0:{port}")
    try:
        await asyncio.sleep(float("inf"))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        transport.close()
        await redis_client.close()
        log.info("Syslog receiver stopped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NMS Syslog Receiver")
    parser.add_argument("--port", type=int, default=514)
    args = parser.parse_args()
    asyncio.run(main(args.port))
