"""Groups: named sets of subnets, ranges, addresses and devices, and their access.

The tables and these URLs keep the name `subnet_groups` from when a group was one
subnet. On screen they are just "Groups".

Writes are administrator-only. Reads are open to any account that can see the
group, because other pages offer groups as a filter to everyone. Entries and
accounts are only returned to accounts that can see all devices.
"""
import csv
import io
import ipaddress
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user, require_role
from app.core.access import (
    LEVEL_OPERATE,
    LEVEL_VIEW,
    allowed_device_ids,
    branch_device_ids,
    current_grants,
    descendants,
    load_membership,
    load_rules,
    refuse_if_restricted,
)
from app.core.database import get_db
from app.core.membership import (
    KIND_DEVICE,
    Rules,
    build_rules,
    compute_membership,
    find_conflicts,
    parse_entry,
    split_entries,
)
from app.core.security import hash_password
from app.models.device import Device
from app.models.subnet_group import (
    SubnetBranch,
    SubnetBranchDevice,
    SubnetGroup,
    SubnetGroupEntry,
    SubnetGroupUser,
)
from app.models.user import User
from app.schemas.subnet_group import (
    AssignDevices,
    BranchCreate,
    BranchOut,
    BranchUpdate,
    DeviceBrief,
    EntryIn,
    EntryOut,
    GrantAccess,
    GrantUpdate,
    GroupAccountOut,
    GroupCreate,
    GroupDetail,
    GroupOut,
    GroupUpdate,
    ImportGroup,
    ImportProblem,
    ImportRequest,
    ImportResult,
    PreviewEntry,
    PreviewOut,
    PreviewRequest,
)

router = APIRouter(prefix="/subnet-groups", tags=["groups"])

admin_only = require_role(["admin"])
# Creating a group is also offered in Discovery, so operators may create one.
group_creator = require_role(["admin", "operator"])

# Held while entries are checked and saved, so two administrators cannot each
# pass the overlap check and then save overlapping groups.
ENTRY_WRITE_LOCK = 7_204_115


def _ip_sort_key(ip_text: str):
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return (9, 0)
    return (ip.version, int(ip))


def _brief(device: Device, branch_id: int | None = None) -> DeviceBrief:
    return DeviceBrief(
        id=device.id, ip_address=device.ip_address, hostname=device.hostname,
        display_name=device.display_name, vendor=device.vendor,
        device_type=device.device_type, status=device.status,
        snmp_status=device.snmp_status, branch_id=branch_id,
    )


async def _get_group(db: AsyncSession, group_id: int) -> SubnetGroup:
    group = await db.get(SubnetGroup, group_id)
    if group is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Group not found")
    return group


async def _grant_for(db: AsyncSession, user: User, group_id: int) -> SubnetGroupUser | None:
    return next((g for g in await current_grants(db, user) if g.group_id == group_id), None)


async def _get_readable_group(db: AsyncSession, user: User, group_id: int) -> SubnetGroup:
    group = await _get_group(db, group_id)
    if user.restricted and await _grant_for(db, user, group_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Group not found")
    return group


async def _get_branch(db: AsyncSession, group_id: int, branch_id: int) -> SubnetBranch:
    branch = await db.get(SubnetBranch, branch_id)
    if branch is None or branch.group_id != group_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Branch not found")
    return branch


async def _load_branches(db: AsyncSession, group_id: int) -> list[SubnetBranch]:
    rows = await db.execute(
        select(SubnetBranch).where(SubnetBranch.group_id == group_id).order_by(SubnetBranch.name)
    )
    return list(rows.scalars().all())


async def _assignments(db: AsyncSession, group_id: int) -> dict[int, int]:
    rows = await db.execute(
        select(SubnetBranchDevice.device_id, SubnetBranchDevice.branch_id)
        .where(SubnetBranchDevice.group_id == group_id)
    )
    return dict(rows.all())


async def _name_taken(db: AsyncSession, name: str, exclude_id: int | None = None) -> bool:
    stmt = select(SubnetGroup.id).where(func.lower(SubnetGroup.name) == name.lower())
    if exclude_id is not None:
        stmt = stmt.where(SubnetGroup.id != exclude_id)
    return (await db.execute(stmt)).first() is not None


async def _branch_name_taken(
    db: AsyncSession, group_id: int, parent_id: int | None, name: str,
    exclude_id: int | None = None,
) -> bool:
    stmt = select(SubnetBranch.id).where(
        SubnetBranch.group_id == group_id,
        SubnetBranch.parent_id.is_(None) if parent_id is None
        else SubnetBranch.parent_id == parent_id,
        func.lower(SubnetBranch.name) == name.lower(),
    )
    if exclude_id is not None:
        stmt = stmt.where(SubnetBranch.id != exclude_id)
    return (await db.execute(stmt)).first() is not None


# ── Reading entries ──

class _Entry:
    """A parsed entry, in the shape build_rules reads."""

    def __init__(self, kind, value, device_id, exclude, address_count=None):
        self.kind, self.value, self.device_id = kind, value, device_id
        self.exclude, self.address_count = exclude, address_count

    @property
    def key(self):
        return (self.kind, self.value, self.device_id, self.exclude)


def _read_entries(entries: list[EntryIn], devices: dict[int, Device]):
    """Parse entries in order: (normalised entry or None, error or None) for each."""
    out = []
    seen = set()
    for item in entries:
        if item.device_id is not None:
            if item.device_id not in devices:
                out.append((None, "This device no longer exists"))
                continue
            entry = _Entry(KIND_DEVICE, None, item.device_id, item.exclude)
        else:
            try:
                parsed = parse_entry(item.value or "")
            except ValueError as exc:
                out.append((None, str(exc)))
                continue
            entry = _Entry(
                parsed.kind, parsed.value, None, item.exclude, parsed.address_count,
            )
        if entry.key in seen:
            out.append((None, "This is already in the list"))
            continue
        seen.add(entry.key)
        out.append((entry, None))
    return out


async def _all_devices(db: AsyncSession) -> dict[int, Device]:
    rows = (await db.execute(select(Device))).scalars().all()
    return {d.id: d for d in rows}


async def _other_groups(db: AsyncSession, exclude_id: int | None) -> dict[str, Rules]:
    rules = await load_rules(db)
    names = dict((await db.execute(select(SubnetGroup.id, SubnetGroup.name))).all())
    return {names[gid]: r for gid, r in rules.items() if gid != exclude_id and gid in names}


def _entry_counts(entry, devices: dict[int, Device]) -> int:
    if entry.kind == KIND_DEVICE:
        return 1 if entry.device_id in devices else 0
    rules = build_rules([_Entry(entry.kind, entry.value, None, False)])
    return sum(1 for d in devices.values() if rules.has_ip(d.ip_address))


def _device_label(device: Device) -> str:
    if device.label == device.ip_address:
        return device.ip_address
    return f"{device.label} ({device.ip_address})"


def _entry_out(entry, devices: dict[int, Device]) -> EntryOut:
    device = devices.get(entry.device_id) if entry.device_id else None
    count = None
    if entry.kind != KIND_DEVICE:
        count = parse_entry(entry.value).address_count
    return EntryOut(
        kind=entry.kind, value=entry.value, device_id=entry.device_id,
        device_label=_device_label(device) if device else None,
        exclude=entry.exclude, address_count=count,
        device_count=_entry_counts(entry, devices),
    )


async def _checked_entries(
    db: AsyncSession, entries: list[EntryIn], exclude_id: int | None,
    allow_empty: bool = False,
) -> list[_Entry]:
    """Parse and validate entries for saving, or raise saying what is wrong."""
    devices = await _all_devices(db)
    read = _read_entries(entries, devices)
    for _, error in read:
        if error and error != "This is already in the list":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=error)
    parsed = [e for e, _ in read if e is not None]
    if not allow_empty and not any(not e.exclude for e in parsed):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Add at least one IP address, range, subnet or device",
        )
    conflicts = find_conflicts(
        build_rules(parsed), await _other_groups(db, exclude_id),
        {d.id: d.ip_address for d in devices.values()},
        {d.id: d.label for d in devices.values()},
    )
    if conflicts:
        more = f" (and {len(conflicts) - 1} more)" if len(conflicts) > 1 else ""
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{conflicts[0]}{more}")
    return parsed


def _new_entry_rows(group_id: int, entries: list[_Entry]) -> list[SubnetGroupEntry]:
    return [
        SubnetGroupEntry(
            group_id=group_id, kind=e.kind, value=e.value,
            device_id=e.device_id, exclude=e.exclude,
        )
        for e in entries
    ]


# ── Building responses ──

async def _group_entries(db: AsyncSession, group_id: int) -> list[SubnetGroupEntry]:
    rows = await db.execute(
        select(SubnetGroupEntry).where(SubnetGroupEntry.group_id == group_id)
        .order_by(SubnetGroupEntry.id)
    )
    return list(rows.scalars().all())


async def _group_out(
    db: AsyncSession, group: SubnetGroup, members: dict[int, set[int]],
    devices: dict[int, Device], user: User, visible: set[int] | None,
) -> GroupOut:
    in_group = members.get(group.id, set())
    if visible is not None:
        in_group = in_group & visible
    assigned = await _assignments(db, group.id)
    counts: dict[int, int] = {}
    for device_id, branch_id in assigned.items():
        if device_id in in_group:
            counts[branch_id] = counts.get(branch_id, 0) + 1

    branches = await _load_branches(db, group.id)
    grant = await _grant_for(db, user, group.id) if user.restricted else None
    if grant is not None and grant.branch_id is not None:
        allowed = descendants(branches, grant.branch_id)
        branches = [b for b in branches if b.id in allowed]

    user_count = (await db.execute(
        select(func.count()).select_from(SubnetGroupUser)
        .where(SubnetGroupUser.group_id == group.id)
    )).scalar_one()

    return GroupOut(
        id=group.id, name=group.name, description=group.description,
        # Which addresses a group covers is administration, not what it contains.
        entries=[] if user.restricted else [
            _entry_out(e, devices) for e in await _group_entries(db, group.id)
        ],
        device_count=len(in_group), user_count=0 if user.restricted else user_count,
        branches=[
            BranchOut(
                id=b.id,
                parent_id=b.parent_id if grant is None or b.id != grant.branch_id else None,
                name=b.name, device_count=counts.get(b.id, 0),
            )
            for b in branches
        ],
        created_at=group.created_at, updated_at=group.updated_at,
    )


def _account_out(u: User, grant: SubnetGroupUser) -> GroupAccountOut:
    return GroupAccountOut(
        id=u.id, username=u.username, role=u.role,
        is_active=bool(u.is_active), must_change_password=u.must_change_password,
        access_level=grant.access_level, branch_id=grant.branch_id,
        expires_at=grant.expires_at,
        expired=bool(grant.expires_at and grant.expires_at <= datetime.now(timezone.utc)),
    )


async def _detail(db: AsyncSession, group: SubnetGroup, user: User) -> GroupDetail:
    members = await load_membership(db)
    devices = await _all_devices(db)
    visible = await allowed_device_ids(db, user)
    base = await _group_out(db, group, members, devices, user, visible)

    in_group = members.get(group.id, set())
    if visible is not None:
        in_group = in_group & visible
    assigned = await _assignments(db, group.id)
    listed = sorted(
        (devices[i] for i in in_group if i in devices),
        key=lambda d: _ip_sort_key(d.ip_address),
    )

    users: list[GroupAccountOut] = []
    if user.role == "admin":
        rows = await db.execute(
            select(User, SubnetGroupUser)
            .join(SubnetGroupUser, SubnetGroupUser.user_id == User.id)
            .where(SubnetGroupUser.group_id == group.id).order_by(User.username)
        )
        users = [_account_out(u, g) for u, g in rows.all()]

    return GroupDetail(
        **base.model_dump(),
        devices=[_brief(d, assigned.get(d.id)) for d in listed],
        users=users,
    )


# ── Groups ──

@router.post("/preview", response_model=PreviewOut)
async def preview_entries(
    body: PreviewRequest,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """What a list of entries would contain, and anything stopping it being saved."""
    devices = await _all_devices(db)
    read = _read_entries(body.entries, devices)

    out = []
    for item, (entry, error) in zip(body.entries, read):
        if entry is None:
            out.append(PreviewEntry(
                kind="error", value=item.value, device_id=item.device_id,
                exclude=item.exclude, error=error,
            ))
        else:
            out.append(PreviewEntry(**_entry_out(entry, devices).model_dump()))

    parsed = [e for e, _ in read if e is not None]
    rules = build_rules(parsed)
    conflicts = find_conflicts(
        rules, await _other_groups(db, body.group_id),
        {d.id: d.ip_address for d in devices.values()},
        {d.id: d.label for d in devices.values()},
    )

    # Membership as saved, with other groups' claims taken into account.
    all_rules = await load_rules(db)
    new_id = body.group_id if body.group_id is not None else -1
    all_rules[new_id] = rules
    members = compute_membership(
        {new_id: rules, **{k: v for k, v in all_rules.items() if k != new_id}},
        [(d.id, d.ip_address) for d in devices.values()],
    ).get(new_id, set())

    leaving, affected = 0, 0
    if body.group_id is not None:
        current = (await load_membership(db)).get(body.group_id, set())
        leaving = len(current - members)
        if leaving:
            affected = (await db.execute(
                select(func.count()).select_from(SubnetGroupUser)
                .where(SubnetGroupUser.group_id == body.group_id)
            )).scalar_one()

    listed = sorted(
        (devices[i] for i in members), key=lambda d: _ip_sort_key(d.ip_address),
    )
    return PreviewOut(
        entries=out, conflicts=conflicts,
        address_count=sum(last - first + 1 for _, first, last in rules.addresses),
        device_count=len(listed), devices=[_brief(d) for d in listed[:200]],
        leaving_count=leaving, users_affected=affected,
    )


@router.get("", response_model=list[GroupOut])
async def list_groups(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = select(SubnetGroup).order_by(SubnetGroup.name)
    if user.restricted:
        granted = [g.group_id for g in await current_grants(db, user)]
        stmt = stmt.where(SubnetGroup.id.in_(granted))
    groups = (await db.execute(stmt)).scalars().all()
    members = await load_membership(db)
    devices = await _all_devices(db)
    visible = await allowed_device_ids(db, user)
    return [await _group_out(db, g, members, devices, user, visible) for g in groups]


@router.post("", response_model=GroupDetail, status_code=status.HTTP_201_CREATED)
async def create_group(
    body: GroupCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(group_creator),
):
    refuse_if_restricted(user, "Ask an administrator to create groups")
    name = body.name.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Enter a group name")
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": ENTRY_WRITE_LOCK})
    if await _name_taken(db, name):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A group with this name already exists")
    entries = await _checked_entries(db, body.entries, None, allow_empty=True)
    group = SubnetGroup(
        name=name,
        description=(body.description or "").strip() or None,
        default_password_hash=hash_password(body.default_password),
        created_by=user.id,
    )
    db.add(group)
    await db.flush()
    db.add_all(_new_entry_rows(group.id, entries))
    await db.commit()
    await db.refresh(group)
    return await _detail(db, group, user)


def _read_csv(raw: str):
    """(line, group, entry text, description) for each row, and any problems."""
    rows, problems = [], []
    for number, cells in enumerate(csv.reader(io.StringIO(raw.strip())), start=1):
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        if number == 1 and cells[0].lower() in ("group", "name", "group name"):
            continue
        if len(cells) < 2 or not cells[0] or not cells[1]:
            problems.append(ImportProblem(
                line=number, message="Each row needs a group name and an IP entry",
            ))
            continue
        rows.append((number, cells[0], cells[1], cells[2] if len(cells) > 2 else ""))
    return rows, problems


@router.post("/import", response_model=ImportResult)
async def import_groups(
    body: ImportRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(admin_only),
):
    """Create several groups from CSV: `group,entries,description`, all or nothing.

    A group can span several rows. Entries in one cell are separated by spaces or
    semicolons, and a leading `!` makes one an exclusion. With `dry_run` nothing
    is saved, which is how the screen shows the result before committing to it.
    """
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": ENTRY_WRITE_LOCK})
    rows, problems = _read_csv(body.csv)

    planned: dict[str, dict] = {}
    for line, name, cell, description in rows:
        group = planned.setdefault(name.lower(), {
            "name": name[:100], "description": description, "entries": [], "lines": [],
        })
        group["description"] = group["description"] or description
        for token in split_entries(cell):
            exclude = token.startswith("!")
            value = token.lstrip("!")
            try:
                parsed = parse_entry(value)
            except ValueError as exc:
                problems.append(ImportProblem(line=line, message=str(exc)))
                continue
            entry = _Entry(parsed.kind, parsed.value, None, exclude, parsed.address_count)
            if entry.key not in {e.key for e in group["entries"]}:
                group["entries"].append(entry)
        group["lines"].append(line)

    devices = await _all_devices(db)
    ips = {d.id: d.ip_address for d in devices.values()}
    labels = {d.id: d.label for d in devices.values()}
    others = await _other_groups(db, None)
    results: list[ImportGroup] = []

    for group in planned.values():
        line = group["lines"][0]
        if await _name_taken(db, group["name"]):
            problems.append(ImportProblem(
                line=line, message=f"A group named {group['name']} already exists",
            ))
            continue
        if not any(not e.exclude for e in group["entries"]):
            problems.append(ImportProblem(
                line=line, message=f"{group['name']} has nothing to include",
            ))
            continue
        rules = build_rules(group["entries"])
        for conflict in find_conflicts(rules, others, ips, labels):
            problems.append(ImportProblem(line=line, message=f"{group['name']}: {conflict}"))
        # Later rows in this file must not overlap earlier ones either.
        others[group["name"]] = rules
        results.append(ImportGroup(
            name=group["name"],
            entries=[("!" if e.exclude else "") + e.value for e in group["entries"]],
            device_count=sum(1 for d in devices.values() if rules.has_ip(d.ip_address)),
        ))

    if not planned and not problems:
        problems.append(ImportProblem(message="The file has no rows to import"))
    if not body.dry_run and not problems and len(body.default_password or "") < 8:
        problems.append(ImportProblem(message="Set a default password of at least 8 characters"))
    if body.dry_run or problems:
        return ImportResult(groups=results, problems=problems)

    hashed = hash_password(body.default_password)
    for group in planned.values():
        row = SubnetGroup(
            name=group["name"],
            description=group["description"] or None,
            default_password_hash=hashed,
            created_by=user.id,
        )
        db.add(row)
        await db.flush()
        db.add_all(_new_entry_rows(row.id, group["entries"]))
    await db.commit()
    return ImportResult(groups=results, problems=[], created=len(planned))


@router.get("/{group_id}", response_model=GroupDetail)
async def get_group(
    group_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await _detail(db, await _get_readable_group(db, user, group_id), user)


@router.get("/{group_id}/device-ids", response_model=list[int])
async def group_device_ids(
    group_id: int,
    branch_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Devices in the group, or in one branch and the branches beneath it."""
    await _get_readable_group(db, user, group_id)
    ids = (await load_membership(db)).get(group_id, set())
    if branch_id is not None:
        await _get_branch(db, group_id, branch_id)
        ids = ids & await branch_device_ids(db, group_id, branch_id)
    visible = await allowed_device_ids(db, user)
    return sorted(ids if visible is None else ids & visible)


@router.put("/{group_id}", response_model=GroupDetail)
async def update_group(
    group_id: int,
    body: GroupUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(admin_only),
):
    group = await _get_group(db, group_id)
    fields = body.model_fields_set

    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Enter a group name")
        if await _name_taken(db, name, exclude_id=group_id):
            raise HTTPException(status.HTTP_409_CONFLICT, detail="A group with this name already exists")
        group.name = name
    if "description" in fields:
        group.description = (body.description or "").strip() or None
    if body.default_password is not None:
        # Applies to accounts created from now on. Existing ones keep theirs.
        group.default_password_hash = hash_password(body.default_password)

    if body.entries is not None:
        await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": ENTRY_WRITE_LOCK})
        parsed = await _checked_entries(db, body.entries, group_id)
        current = await _group_entries(db, group_id)
        wanted = {e.key: e for e in parsed}
        # Only real differences touch rows, so the trail shows what changed.
        for row in current:
            key = (row.kind, row.value, row.device_id, row.exclude)
            if key in wanted:
                del wanted[key]
            else:
                await db.delete(row)
        db.add_all(_new_entry_rows(group_id, list(wanted.values())))
        await db.flush()

        # A device the entries no longer cover has left the group and its branches.
        keep = (await load_membership(db)).get(group_id, set())
        stale = [d for d in await _assignments(db, group_id) if d not in keep]
        if stale:
            await db.execute(delete(SubnetBranchDevice).where(
                SubnetBranchDevice.group_id == group_id,
                SubnetBranchDevice.device_id.in_(stale),
            ))
    await db.commit()
    await db.refresh(group)
    return await _detail(db, group, user)


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_group(
    group_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Removes the group and its branches. Devices and accounts stay."""
    await db.delete(await _get_group(db, group_id))
    await db.commit()


# ── Branches ──

@router.post("/{group_id}/branches", response_model=BranchOut, status_code=status.HTTP_201_CREATED)
async def create_branch(
    group_id: int,
    body: BranchCreate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    await _get_group(db, group_id)
    if body.parent_id is not None:
        await _get_branch(db, group_id, body.parent_id)
    name = body.name.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Enter a branch name")
    if await _branch_name_taken(db, group_id, body.parent_id, name):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A branch with this name already exists here")
    branch = SubnetBranch(group_id=group_id, parent_id=body.parent_id, name=name)
    db.add(branch)
    await db.commit()
    await db.refresh(branch)
    return BranchOut(id=branch.id, parent_id=branch.parent_id, name=branch.name)


@router.put("/{group_id}/branches/{branch_id}", response_model=BranchOut)
async def update_branch(
    group_id: int,
    branch_id: int,
    body: BranchUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    branch = await _get_branch(db, group_id, branch_id)
    parent_id = branch.parent_id
    if body.move:
        if body.parent_id is not None:
            await _get_branch(db, group_id, body.parent_id)
            if body.parent_id in descendants(await _load_branches(db, group_id), branch_id):
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    detail="A branch cannot be moved inside itself",
                )
        parent_id = body.parent_id
    name = branch.name if body.name is None else body.name.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Enter a branch name")
    if await _branch_name_taken(db, group_id, parent_id, name, exclude_id=branch_id):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A branch with this name already exists here")
    branch.name, branch.parent_id = name, parent_id
    await db.commit()
    await db.refresh(branch)
    return BranchOut(id=branch.id, parent_id=branch.parent_id, name=branch.name)


@router.delete("/{group_id}/branches/{branch_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_branch(
    group_id: int,
    branch_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Removes the branch and those beneath it. Their devices stay in the group.

    Access limited to one of them goes too, rather than widening to the group.
    """
    await db.delete(await _get_branch(db, group_id, branch_id))
    await db.commit()


@router.put("/{group_id}/assignments", status_code=status.HTTP_204_NO_CONTENT)
async def assign_devices(
    group_id: int,
    body: AssignDevices,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Put devices in one branch, or take them out of any branch."""
    group = await _get_group(db, group_id)
    if body.branch_id is not None:
        await _get_branch(db, group_id, body.branch_id)
    if not body.device_ids:
        return

    members = (await load_membership(db)).get(group_id, set())
    outside = set(body.device_ids) - members
    if outside:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"{len(outside)} of these devices are not in {group.name}",
        )

    ids = sorted(set(body.device_ids))
    await db.execute(delete(SubnetBranchDevice).where(
        SubnetBranchDevice.group_id == group_id,
        SubnetBranchDevice.device_id.in_(ids),
    ))
    if body.branch_id is not None:
        db.add_all([
            SubnetBranchDevice(group_id=group_id, device_id=i, branch_id=body.branch_id)
            for i in ids
        ])
    await audit.record(
        db, "subnet_group.devices.assign",
        object_type="subnet_group", object_id=group.id, object_label=group.name,
        detail={"device_count": len(ids), "branch_id": body.branch_id},
    )
    await db.commit()


# ── Access ──

def _resolve_level(account_role: str, requested: str | None) -> str:
    """A grant can narrow what the account's role allows, never widen it."""
    allowed = LEVEL_OPERATE if account_role == "operator" else LEVEL_VIEW
    if requested is None:
        return allowed
    if requested == LEVEL_OPERATE and allowed != LEVEL_OPERATE:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="An auditor account can only have view access. Change its role first.",
        )
    return requested


def _checked_expiry(expires_at: datetime | None) -> datetime | None:
    if expires_at is None:
        return None
    aware = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
    if aware <= datetime.now(timezone.utc):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Choose an expiry in the future")
    return aware


@router.post("/{group_id}/users", response_model=GroupAccountOut, status_code=status.HTTP_201_CREATED)
async def grant_access(
    group_id: int,
    body: GrantAccess,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Grant an account access, creating it with the group's default password.

    Granting restricts the account to its groups, so a group means what it says
    for existing accounts too. Admins see every device by role, so a grant would
    change nothing for them, and that is refused rather than letting the access
    list imply a limit that does not exist.
    """
    group = await _get_group(db, group_id)

    if (body.user_id is None) == (body.username is None):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Choose an account or enter a new username")
    if body.branch_id is not None:
        await _get_branch(db, group_id, body.branch_id)
    expires_at = _checked_expiry(body.expires_at)

    created = body.username is not None
    if created:
        taken = await db.execute(
            select(User.id).where(func.lower(User.username) == body.username.lower())
        )
        if taken.first() is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="This username is already taken")
        level = _resolve_level(body.role, body.access_level)
        account = User(
            username=body.username, role=body.role, is_active=True,
            hashed_password=group.default_password_hash,
            must_change_password=True, device_scope="groups",
        )
        db.add(account)
        await db.flush()
    else:
        account = await db.get(User, body.user_id)
        if account is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Account not found")
        if account.role == "admin":
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Admin accounts already see every device",
            )
        if await db.get(SubnetGroupUser, (group_id, account.id)) is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="This account already has access")
        level = _resolve_level(account.role, body.access_level)
        account.device_scope = "groups"
        if body.reset_password:
            account.hashed_password = group.default_password_hash
            account.must_change_password = True

    grant = SubnetGroupUser(
        group_id=group_id, user_id=account.id, access_level=level,
        branch_id=body.branch_id, expires_at=expires_at,
    )
    db.add(grant)
    await audit.record(
        db, "subnet_group.access.grant",
        object_type="subnet_group", object_id=group.id, object_label=group.name,
        detail={
            "user_id": account.id, "username": account.username, "account_created": created,
            "access_level": level, "branch_id": body.branch_id,
            "expires_at": expires_at.isoformat() if expires_at else None,
        },
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This account already has access") from exc
    return _account_out(account, grant)


@router.put("/{group_id}/users/{user_id}", response_model=GroupAccountOut)
async def update_access(
    group_id: int,
    user_id: int,
    body: GrantUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Change a grant's level, branch or expiry. A field left out stays as it is."""
    group = await _get_group(db, group_id)
    grant = await db.get(SubnetGroupUser, (group_id, user_id))
    account = await db.get(User, user_id)
    if grant is None or account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="This account has no access to the group")

    fields = body.model_fields_set
    if "access_level" in fields:
        grant.access_level = _resolve_level(account.role, body.access_level)
    if "branch_id" in fields:
        if body.branch_id is not None:
            await _get_branch(db, group_id, body.branch_id)
        grant.branch_id = body.branch_id
    if "expires_at" in fields:
        grant.expires_at = _checked_expiry(body.expires_at)

    await audit.record(
        db, "subnet_group.access.update",
        object_type="subnet_group", object_id=group.id, object_label=group.name,
        detail={
            "user_id": user_id, "access_level": grant.access_level,
            "branch_id": grant.branch_id,
            "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
        },
    )
    await db.commit()
    await db.refresh(grant)
    return _account_out(account, grant)


@router.delete("/{group_id}/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_access(
    group_id: int,
    user_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    group = await _get_group(db, group_id)
    grant = await db.get(SubnetGroupUser, (group_id, user_id))
    if grant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="This account has no access to the group")
    await db.delete(grant)
    await audit.record(
        db, "subnet_group.access.revoke",
        object_type="subnet_group", object_id=group.id, object_label=group.name,
        detail={"user_id": user_id},
    )
    await db.commit()
