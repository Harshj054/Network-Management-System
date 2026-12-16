from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class Syslog(Base):
    __tablename__ = "syslogs"

    timestamp = Column(DateTime(timezone=True), primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True)
    facility = Column(Integer, nullable=True)
    severity = Column(String(20), nullable=False)
    message = Column(Text, nullable=False)
    # Parsed from the header (Task 5.2): RFC 5424 APP-NAME / MSGID, or the
    # RFC 3164 tag ("sshd[123]:") and a Cisco-style mnemonic ("%LINK-3-UPDOWN").
    app_name = Column(String(48), nullable=True)
    msgid = Column(String(64), nullable=True)


def _utcnow():
    return datetime.now(timezone.utc)


class SyslogSavedFilter(Base):
    """A named set of Logs-page filters; private unless shared."""
    __tablename__ = "syslog_saved_filters"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_syslog_filter_name"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    shared = Column(Boolean, nullable=False, default=False, server_default="false")
    filters = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)
