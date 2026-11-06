from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

GroupAccountRole = Literal["operator", "auditor"]
UserRole = Literal["admin", "operator", "auditor"]
DeviceScope = Literal["all", "groups"]
AccessLevel = Literal["view", "operate"]


class EntryIn(BaseModel):
    """A subnet, range or address in `value`, or a specific device in `device_id`."""

    value: str | None = Field(None, max_length=100)
    device_id: int | None = None
    exclude: bool = False


class EntryOut(BaseModel):
    kind: str
    value: str | None = None
    device_id: int | None = None
    device_label: str | None = None
    exclude: bool = False
    address_count: int | None = None
    device_count: int = 0


class BranchOut(BaseModel):
    id: int
    parent_id: int | None
    name: str
    device_count: int = 0


class GroupOut(BaseModel):
    id: int
    name: str
    description: str | None
    entries: list[EntryOut]
    device_count: int
    user_count: int
    branches: list[BranchOut]
    created_at: datetime
    updated_at: datetime


class DeviceBrief(BaseModel):
    id: int
    ip_address: str
    hostname: str | None
    display_name: str | None
    vendor: str | None
    device_type: str | None
    status: str
    snmp_status: str
    branch_id: int | None = None


class GroupAccountOut(BaseModel):
    id: int
    username: str
    role: str
    is_active: bool
    must_change_password: bool
    access_level: str
    branch_id: int | None = None
    expires_at: datetime | None = None
    expired: bool = False


class GroupDetail(GroupOut):
    devices: list[DeviceBrief]
    users: list[GroupAccountOut]


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    entries: list[EntryIn] = Field(max_length=2000)
    description: str | None = None
    default_password: str = Field(min_length=8, max_length=72)


class GroupUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    entries: list[EntryIn] | None = Field(None, max_length=2000)
    description: str | None = None
    default_password: str | None = Field(None, min_length=8, max_length=72)


class PreviewRequest(BaseModel):
    entries: list[EntryIn] = Field(max_length=2000)
    # When editing: this group's own addresses are not a conflict.
    group_id: int | None = None


class PreviewEntry(EntryOut):
    error: str | None = None


class PreviewOut(BaseModel):
    entries: list[PreviewEntry]
    conflicts: list[str]
    address_count: int
    device_count: int
    devices: list[DeviceBrief]
    # When editing: what this change would take away.
    leaving_count: int = 0
    users_affected: int = 0


class ImportRequest(BaseModel):
    csv: str = Field(max_length=2_000_000)
    default_password: str | None = Field(None, max_length=72)
    dry_run: bool = True


class ImportProblem(BaseModel):
    line: int | None = None
    message: str


class ImportGroup(BaseModel):
    name: str
    entries: list[str]
    device_count: int


class ImportResult(BaseModel):
    groups: list[ImportGroup]
    problems: list[ImportProblem]
    created: int = 0


class BranchCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    parent_id: int | None = None


class BranchUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    parent_id: int | None = None
    move: bool = False  # parent_id=None is a real value: "move to the top level"


class AssignDevices(BaseModel):
    device_ids: list[int] = Field(max_length=20000)
    branch_id: int | None = None  # None takes them out of any branch


class GrantAccess(BaseModel):
    """Grant an existing account (`user_id`), or create one (`username`, `role`)."""

    user_id: int | None = None
    username: str | None = Field(None, min_length=2, max_length=100, pattern=r"^[A-Za-z0-9._@-]+$")
    role: GroupAccountRole = "auditor"
    reset_password: bool = False
    # Empty means whatever the account's role allows.
    access_level: AccessLevel | None = None
    branch_id: int | None = None
    expires_at: datetime | None = None


class GrantUpdate(BaseModel):
    access_level: AccessLevel | None = None
    branch_id: int | None = None
    expires_at: datetime | None = None


class AdminUserOut(BaseModel):
    id: int
    username: str
    role: str
    is_active: bool
    must_change_password: bool
    device_scope: str
    groups: list[str]


class AdminUserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=100, pattern=r"^[A-Za-z0-9._@-]+$")
    role: UserRole = "auditor"
    device_scope: DeviceScope = "groups"
    password: str = Field(min_length=8, max_length=72)


class AdminUserUpdate(BaseModel):
    role: UserRole | None = None
    is_active: bool | None = None
    device_scope: DeviceScope | None = None


class ResetPassword(BaseModel):
    new_password: str = Field(min_length=8, max_length=72)
