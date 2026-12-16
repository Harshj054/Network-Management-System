"""Scheduled polling of third-party APIs for events (Task 4.3).

A `poll` source names a URL, how to authenticate (none, bearer token, basic,
or a custom header — the secret is Fernet-encrypted like device
credentials), where the items are (`items_path`, e.g. `$.result[*]`) and how
to map each item. Items already recorded with the same fingerprint, status
and message are skipped, so polling a list of open problems every few
minutes records each change once.
"""
from __future__ import annotations

import asyncio
import base64
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from app.events import jsonpath
from app.events.ingest import ingest

log = logging.getLogger("nms.events.poller")

TIMEOUT_S = 20
MAX_BYTES = 5 * 1024 * 1024


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def headers_for(source) -> dict:
    from app.core.security import decrypt_value
    secret = decrypt_value(source.secret_encrypted) if source.secret_encrypted else ""
    h = {"Accept": "application/json", "User-Agent": "NetOrbit-NMS-event-poller"}
    if source.auth_type == "bearer" and secret:
        h["Authorization"] = f"Bearer {secret}"
    elif source.auth_type == "basic":
        raw = f"{source.auth_username or ''}:{secret}".encode()
        h["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    elif source.auth_type == "header" and source.auth_header and secret:
        h[source.auth_header] = secret
    return h


def extract_items(body, items_path: str | None) -> list:
    if items_path:
        return jsonpath.find(body, items_path)
    if isinstance(body, list):
        return body
    return [body] if body not in (None, {}, []) else []


async def fetch(source) -> object:
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        async with http.get(source.url, headers=headers_for(source),
                            ssl=None if source.verify_tls else False) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status}")
            data = await resp.content.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise RuntimeError("response larger than 5 MB")
            import json
            return json.loads(data.decode(resp.charset or "utf-8"))


async def poll_source(source_id: int, *, redis=None, fetcher=fetch, at=None) -> dict:
    from app.core.database import AsyncSessionLocal
    from app.models.event import EventSource
    at = at or utcnow()
    async with AsyncSessionLocal() as session:
        src = await session.get(EventSource, source_id)
        if src is None or src.kind != "poll":
            return {"error": "not a poll source"}
        try:
            body = await fetcher(src)
            items = extract_items(body, src.items_path)
            res = await ingest(session, src, items, redis=redis, dedupe=True, at=at)
            src.last_status, src.last_error = "ok", None
            out = res.as_dict()
        except Exception as e:
            await session.rollback()
            src = await session.get(EventSource, source_id)
            src.last_status, src.last_error = "error", str(e)[:1000]
            out = {"error": str(e)[:300]}
        src.last_polled_at = at
        await session.commit()
        return out


async def run_due(*, redis=None, at=None) -> dict:
    from app.core.database import AsyncSessionLocal
    from app.models.event import EventSource
    at = at or utcnow()
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(select(
            EventSource.id, EventSource.last_polled_at, EventSource.poll_interval_s).where(
            EventSource.enabled.is_(True), EventSource.kind == "poll"))).all()
    due = [i for i, last, every in rows
           if last is None or (at - last).total_seconds() >= every - 2]
    results = await asyncio.gather(*(poll_source(i, redis=redis, at=at) for i in due))
    return {"polled": len(due), "failed": sum(1 for r in results if "error" in r)}
