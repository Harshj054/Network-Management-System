from datetime import datetime

from pydantic import BaseModel, Field


class UserOut(BaseModel):
    id: int
    username: str
    role: str
    is_active: bool
    must_change_password: bool = False
    device_scope: str = "all"
    restricted: bool = False

    model_config = {"from_attributes": True}


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class ChangePassword(BaseModel):
    current_password: str
    new_password: str


class LoginRequest(BaseModel):
    username: str
    password: str


class AccountGrant(BaseModel):
    """One group grant shown on the account detail page."""
    group_id: int
    group_name: str
    access_level: str
    branch_id: int | None = None
    branch_name: str | None = None
    expires_at: datetime | None = None
    expired: bool = False
    granted_at: datetime | None = None
    device_count: int = 0


class AccountListItem(BaseModel):
    """An account plus everything needed to manage it from the Accounts page."""
    id: int
    username: str
    role: str
    is_active: bool
    must_change_password: bool
    device_scope: str
    groups: list[str] = []
    grants: list[AccountGrant] = []
    last_login: datetime | None = None


class BulkActiveRequest(BaseModel):
    user_ids: list[int] = Field(min_length=1, max_length=1000)
    is_active: bool
