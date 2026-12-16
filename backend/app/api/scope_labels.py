"""Shared helpers for the Phase 4 routes: scope names and a Redis client."""
from fastapi import HTTPException, status

from app.models.device import Device
from app.models.sla import LinkGroup
from app.models.subnet_group import SubnetBranch, SubnetGroup

MODELS = {"group": SubnetGroup, "branch": SubnetBranch, "device": Device,
          "link_group": LinkGroup}


async def scope_label(db, t: str, sid: int | None) -> str:
    if t == "all":
        return "All devices"
    if t == "critical":
        return "Critical devices"
    obj = await db.get(MODELS[t], sid)
    nice = t.replace("_", " ").capitalize()
    if obj is None:
        return f"{nice} #{sid} (deleted)"
    return f"{nice}: {obj.label if t == 'device' else obj.name}"


async def check_scope(db, t: str, sid: int | None) -> None:
    model = MODELS.get(t)
    if model is not None and await db.get(model, sid) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            detail=f"{t.replace('_', ' ').capitalize()} not found")


async def redis_client():
    try:
        import redis.asyncio as aioredis
        from app.core.config import settings
        return aioredis.from_url(settings.REDIS_URL)
    except Exception:
        return None
