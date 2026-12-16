from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.core.access import allowed_device_ids, refuse_if_restricted
from app.core.database import get_db
from app.core.security import encrypt_value
from app.api.deps import require_role
from app.models.credential import Credential
from app.models.user import User
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.schemas.credential import (
    CredentialCreate,
    CredentialDeviceAssign,
    CredentialDeviceAssignResult,
    CredentialOut,
    CredentialUpdate,
    ReplacedSsh,
)


def _encrypt_secrets(data: dict) -> dict:
    for key in ("password", "community_string", "priv_password"):
        if data.get(key):
            data[key] = encrypt_value(data[key])
    return data

router = APIRouter(prefix="/credentials", tags=["credentials"])


@router.get("", response_model=list[CredentialOut])
async def list_credentials(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin", "operator"])),
):
    result = await db.execute(select(Credential).order_by(Credential.id))
    return result.scalars().all()


@router.get("/{credential_id}", response_model=CredentialOut)
async def get_credential(
    credential_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin", "operator"])),
):
    result = await db.execute(select(Credential).where(Credential.id == credential_id))
    cred = result.scalar_one_or_none()
    if not cred:
        raise HTTPException(status_code=404, detail="Credential not found")
    return cred


@router.post("", response_model=CredentialOut, status_code=status.HTTP_201_CREATED)
async def create_credential(
    body: CredentialCreate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin"])),
):
    cred = Credential(**_encrypt_secrets(body.model_dump()))
    db.add(cred)
    await db.commit()
    await db.refresh(cred)
    return cred


@router.put("/{credential_id}", response_model=CredentialOut)
async def update_credential(
    credential_id: int,
    body: CredentialUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    # Credentials are shared across the estate, including devices it cannot see.
    refuse_if_restricted(user, "Ask an administrator to change credentials")
    result = await db.execute(select(Credential).where(Credential.id == credential_id))
    cred = result.scalar_one_or_none()
    if not cred:
        raise HTTPException(status_code=404, detail="Credential not found")
    updates = _encrypt_secrets(body.model_dump(exclude_unset=True))
    for field, value in updates.items():
        setattr(cred, field, value)
    await db.commit()
    await db.refresh(cred)
    return cred


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_credential(
    credential_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin"])),
):
    result = await db.execute(select(Credential).where(Credential.id == credential_id))
    cred = result.scalar_one_or_none()
    if not cred:
        raise HTTPException(status_code=404, detail="Credential not found")
    await db.delete(cred)
    await db.commit()


@router.get("/{credential_id}/devices", response_model=list[int])
async def list_credential_devices(
    credential_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    """Device ids this credential is currently attached to."""
    result = await db.execute(select(Credential).where(Credential.id == credential_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Credential not found")
    rows = await db.execute(
        select(device_credentials.c.device_id)
        .where(device_credentials.c.credential_id == credential_id)
        .order_by(device_credentials.c.device_id)
    )
    ids = list(rows.scalars().all())
    scope = await allowed_device_ids(db, user)
    return ids if scope is None else [i for i in ids if i in scope]


@router.put("/{credential_id}/devices", response_model=CredentialDeviceAssignResult)
async def assign_credential_devices(
    credential_id: int,
    body: CredentialDeviceAssign,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    """Attach this credential to exactly the given devices.

    Deliberately not done through PUT /devices/{id}: that endpoint takes the
    device's whole credential list and replaces it, so attaching an SSH
    profile through it silently detaches the device's SNMP profile. This
    works on one credential's links and leaves every other credential alone.

    For SSH the link is effectively one-per-device -- the terminal and the
    config worker each look up "the" SSH credential for a device -- so
    attaching one here detaches any other SSH profile from those devices and
    reports what it displaced.
    """
    refuse_if_restricted(user, "Ask an administrator to change credentials")
    result = await db.execute(select(Credential).where(Credential.id == credential_id))
    cred = result.scalar_one_or_none()
    if cred is None:
        raise HTTPException(status_code=404, detail="Credential not found")

    requested = set(body.device_ids)
    known = await db.execute(
        select(Device.id, Device.display_name, Device.hostname, Device.ip_address)
    )
    device_rows = {r.id: (r.display_name or r.hostname or r.ip_address) for r in known}
    target = requested & set(device_rows)
    unknown = sorted(requested - set(device_rows))

    current_rows = await db.execute(
        select(device_credentials.c.device_id)
        .where(device_credentials.c.credential_id == credential_id)
    )
    current = set(current_rows.scalars().all())

    to_attach = sorted(target - current)
    to_detach = sorted(current - target)
    unchanged = sorted(current & target)

    replaced: list[ReplacedSsh] = []
    if cred.type == "ssh" and to_attach:
        clash = await db.execute(
            select(
                device_credentials.c.device_id,
                Credential.id,
                Credential.name,
            )
            .join(Credential, Credential.id == device_credentials.c.credential_id)
            .where(device_credentials.c.device_id.in_(to_attach))
            .where(Credential.type == "ssh")
            .where(Credential.id != credential_id)
        )
        for device_id, old_id, old_name in clash.all():
            replaced.append(ReplacedSsh(
                device_id=device_id,
                device=device_rows.get(device_id, str(device_id)),
                previous_credential_id=old_id,
                previous_credential=old_name,
            ))
            await db.execute(
                device_credentials.delete().where(
                    device_credentials.c.device_id == device_id,
                    device_credentials.c.credential_id == old_id,
                )
            )

    if to_detach:
        await db.execute(
            device_credentials.delete().where(
                device_credentials.c.credential_id == credential_id,
                device_credentials.c.device_id.in_(to_detach),
            )
        )

    if to_attach:
        await db.execute(
            device_credentials.insert(),
            [{"device_id": d, "credential_id": credential_id} for d in to_attach],
        )

    # Recorded explicitly. This endpoint changes device_credentials through
    # Core insert/delete statements rather than the ORM relationship, so the
    # flush listener never sees it -- attaching a credential to forty devices
    # would otherwise leave no trace at all. The displaced SSH profiles are
    # the most important part: that side effect is silent in the UI unless
    # someone reads the result banner.
    if to_attach or to_detach or replaced:
        await audit.record(
            db, "credential.devices.assign",
            object_type="credential", object_id=credential_id,
            object_label=cred.name,
            detail={
                "credential_type": cred.type,
                "attached": [
                    {"device_id": d, "device": device_rows.get(d)} for d in to_attach
                ],
                "detached": [
                    {"device_id": d, "device": device_rows.get(d)} for d in to_detach
                ],
                "replaced_ssh": [
                    {
                        "device_id": r.device_id,
                        "device": r.device,
                        "previous_credential_id": r.previous_credential_id,
                        "previous_credential": r.previous_credential,
                    }
                    for r in replaced
                ],
                "unknown_device_ids": unknown,
            },
        )

    await db.commit()

    return CredentialDeviceAssignResult(
        credential_id=credential_id,
        attached=to_attach,
        detached=to_detach,
        unchanged=unchanged,
        replaced=replaced,
        unknown_device_ids=unknown,
    )
