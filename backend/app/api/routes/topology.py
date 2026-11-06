from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import allowed_device_ids, ensure_can_change, refuse_if_restricted
from app.core.database import get_db
from app.api.deps import ACTION_ROLES, get_current_user, require_role
from app.models.topology_link import TopologyLink
from app.models.user import User
from app.schemas.topology import LinkCreate, LinkOut

router = APIRouter(prefix="/topology", tags=["topology"])


@router.post("/discover")
async def discover_topology(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    if user.role != "auditor":
        refuse_if_restricted(user, "Ask an administrator to run topology discovery")
    from topology_discovery import run_topology_discovery
    result = await run_topology_discovery()
    scope = await allowed_device_ids(db, user)
    if scope is None:
        return result
    # The run rebuilds the discovered links of the whole estate. An account
    # limited to its groups hears only about the links it can see.
    links = await db.execute(
        select(TopologyLink).where(
            TopologyLink.link_type == "discovered",
            TopologyLink.source_device_id.in_(scope),
            TopologyLink.target_device_id.in_(scope),
        )
    )
    return {"discovered": len(links.scalars().all())}


@router.get("/links", response_model=list[LinkOut])
async def list_links(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(select(TopologyLink).order_by(TopologyLink.id))
    links = result.scalars().all()
    scope = await allowed_device_ids(db, user)
    if scope is None:
        return links
    return [l for l in links if l.source_device_id in scope and l.target_device_id in scope]


@router.post("/links", response_model=LinkOut, status_code=status.HTTP_201_CREATED)
async def create_link(
    body: LinkCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    await ensure_can_change(db, user, body.source_device_id, body.target_device_id)
    link = TopologyLink(**body.model_dump())
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return link


@router.delete("/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(
    link_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    result = await db.execute(select(TopologyLink).where(TopologyLink.id == link_id))
    link = result.scalar_one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Link not found")
    await ensure_can_change(db, user, link.source_device_id, link.target_device_id)
    await db.delete(link)
    await db.commit()
