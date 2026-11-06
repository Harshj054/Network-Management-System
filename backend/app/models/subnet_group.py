from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, text
from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class SubnetGroup(Base):
    """A named set of addresses and devices, and the access to it.

    Membership comes from its entries, not a stored list of devices: a device
    discovered in one of its ranges next month joins without anyone updating it.

    Only a bcrypt hash of the default password is kept. It becomes the password
    of each account created in the group, so no plaintext has to be stored for
    later additions, and each of those accounts must replace it at first login.
    """

    __tablename__ = "subnet_groups"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    default_password_hash = Column(String(255), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class SubnetGroupEntry(Base):
    """One subnet, range, address or specific device in a group, or an exclusion.

    See app/core/membership.py for what these mean together.
    """

    __tablename__ = "subnet_group_entries"

    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, ForeignKey("subnet_groups.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(10), nullable=False)
    # Normalised: "10.0.0.0/24", "10.0.0.3-10.0.0.16" or "10.0.0.50". Empty for a device.
    value = Column(String(100), nullable=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=True)
    exclude = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class SubnetBranch(Base):
    """A named subdivision of a group. `parent_id` nests branches to any depth."""

    __tablename__ = "subnet_branches"

    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, ForeignKey("subnet_groups.id", ondelete="CASCADE"), nullable=False)
    parent_id = Column(Integer, ForeignKey("subnet_branches.id", ondelete="CASCADE"), nullable=True)
    name = Column(String(100), nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class SubnetBranchDevice(Base):
    """Which branch a device sits in. At most one per group, hence the key."""

    __tablename__ = "subnet_branch_devices"

    group_id = Column(Integer, ForeignKey("subnet_groups.id", ondelete="CASCADE"), primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True)
    branch_id = Column(Integer, ForeignKey("subnet_branches.id", ondelete="CASCADE"), nullable=False)


class SubnetGroupUser(Base):
    """An account's access to a group, or to one branch of it."""

    __tablename__ = "subnet_group_users"

    group_id = Column(Integer, ForeignKey("subnet_groups.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    granted_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    # 'view' or 'operate'. Narrows the account's role and can never widen it.
    access_level = Column(String(10), nullable=False, default="view", server_default="view")
    # Deleting the branch deletes the grant, rather than widening it to the group.
    branch_id = Column(Integer, ForeignKey("subnet_branches.id", ondelete="CASCADE"), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
