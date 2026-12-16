import asyncio
import json
import time

import redis.asyncio as aioredis
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.core.access import allowed_device_ids
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.security import decode_access_token
from app.models.user import User

router = APIRouter()

# Access can change during a long-lived connection. HTTP requests re-check on
# every call, so this keeps the live feed no more than a moment behind them.
SCOPE_REFRESH_SECONDS = 30


async def _refuse(ws: WebSocket, reason: str) -> None:
    """Close, tolerating a client that already left, as a page reload does."""
    try:
        await ws.close(code=4001, reason=reason)
    except RuntimeError:
        pass


async def _authenticate(ws: WebSocket) -> User | None:
    """The token arrives as the first message, as on the SSH socket.

    Not in the URL, where it would be written to access logs.
    """
    try:
        first = await asyncio.wait_for(ws.receive_json(), timeout=5)
        payload = decode_access_token(first.get("token", "")) or {}
    except (asyncio.TimeoutError, ValueError, AttributeError, WebSocketDisconnect):
        return None
    if not payload.get("sub"):
        return None
    async with AsyncSessionLocal() as session:
        user = (await session.execute(
            select(User).where(User.username == payload["sub"])
        )).scalar_one_or_none()
    if user is None or not user.is_active or user.must_change_password:
        return None
    return user


async def _current_scope(user: User) -> tuple[bool, set[int] | None, bool]:
    """(still allowed to connect, device ids, status updates only), re-read from
    the database. An auditor gets no alerts or syslog messages on this feed, as
    on the HTTP routes that serve them."""
    async with AsyncSessionLocal() as session:
        fresh = await session.get(User, user.id)
        if fresh is None or not fresh.is_active or fresh.must_change_password:
            return False, None, True
        return True, await allowed_device_ids(session, fresh), fresh.role == "auditor"


def _visible(raw: str, scope: set[int] | None, status_only: bool = False,
             user_id: int | None = None) -> bool:
    # Personal notices (Task 5.1) go only to the people they name.
    if '"notification"' in raw:
        try:
            event = json.loads(raw)
        except ValueError:
            return False
        if isinstance(event, dict) and event.get("type") == "notification":
            return not status_only and user_id in (event.get("user_ids") or [])
    if scope is None and not status_only:
        return True
    try:
        event = json.loads(raw)
        if status_only and event.get("type") != "poll_result":
            return False
        return scope is None or event.get("device_id") in scope
    except (ValueError, AttributeError):
        return False


@router.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    await ws.accept()

    user = await _authenticate(ws)
    if user is None:
        await _refuse(ws, "Invalid or expired token")
        return

    allowed, scope, status_only = await _current_scope(user)
    if not allowed:
        await _refuse(ws, "Invalid or expired token")
        return
    checked_at = time.monotonic()

    redis_client = aioredis.from_url(settings.REDIS_URL)
    pubsub = redis_client.pubsub()
    await pubsub.subscribe("nms_realtime")

    try:
        while True:
            if time.monotonic() - checked_at > SCOPE_REFRESH_SECONDS:
                allowed, scope, status_only = await _current_scope(user)
                checked_at = time.monotonic()
                if not allowed:
                    await _refuse(ws, "Access changed")
                    return

            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg and msg["type"] == "message":
                data = msg["data"]
                if isinstance(data, bytes):
                    data = data.decode()
                if _visible(data, scope, status_only, user.id):
                    await ws.send_text(data)
            else:
                await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await pubsub.unsubscribe("nms_realtime")
        await pubsub.close()
        await redis_client.close()
