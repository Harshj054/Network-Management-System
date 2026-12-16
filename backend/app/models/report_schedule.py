"""Task 9.2: report schedules and where their files are delivered."""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, ForeignKey, Integer, String, Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.database import Base


def _now():
    return datetime.now(timezone.utc)


class DeliveryTarget(Base):
    """A folder or drive a scheduled report is copied to.

    kind: local (a directory under an allowed root), share (an NFS/SMB share
    mounted into the container under an allowed root), sftp, and email,
    which is a reserved slot that cannot be created yet.
    """
    __tablename__ = "delivery_targets"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    kind = Column(String(8), nullable=False)
    path = Column(String(500), nullable=True)            # local/share directory, or sftp remote dir
    host = Column(String(255), nullable=True)
    port = Column(Integer, nullable=True)
    credential_id = Column(Integer, ForeignKey("credentials.id", ondelete="RESTRICT"), nullable=True)
    host_key_sha256 = Column(String(100), nullable=True)  # pinned SFTP host key fingerprint
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    last_test_at = Column(DateTime(timezone=True), nullable=True)
    last_test_ok = Column(Boolean, nullable=True)
    last_test_error = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class ReportSchedule(Base):
    __tablename__ = "report_schedules"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    kind = Column(String(16), nullable=False)            # daily_summary | estate | combined | activity | compliance
    fmt = Column(String(8), nullable=False, default="pdf")
    sections = Column(ARRAY(String(32)), nullable=False, server_default="{}")
    params = Column(JSONB, nullable=False, default=dict, server_default="{}")
    frequency = Column(String(8), nullable=False)        # daily | weekly | monthly | cron
    time_of_day = Column(String(5), nullable=False, default="06:00")   # HH:MM, IST
    weekday = Column(Integer, nullable=True)             # 0 = Monday
    day_of_month = Column(Integer, nullable=True)        # 1..28
    cron = Column(String(64), nullable=True)             # five fields, IST
    period = Column(String(16), nullable=False, default="previous_day")
    target_id = Column(Integer, ForeignKey("delivery_targets.id", ondelete="RESTRICT"), nullable=True)
    filename_template = Column(String(200), nullable=False,
                               default="{name}-{date}.{ext}", server_default="{name}-{date}.{ext}")
    retention_count = Column(Integer, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    next_run_at = Column(DateTime(timezone=True), nullable=True, index=True)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_status = Column(String(12), nullable=True)      # ok | failed | partial
    last_error = Column(Text, nullable=True)
    last_report_id = Column(Integer, ForeignKey("reports.id", ondelete="SET NULL"), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class ReportDelivery(Base):
    """One copy of one report to one target. Retention only ever removes
    files listed here, so it cannot delete anything the NMS did not write."""
    __tablename__ = "report_deliveries"

    id = Column(Integer, primary_key=True)
    schedule_id = Column(Integer, ForeignKey("report_schedules.id", ondelete="CASCADE"),
                         nullable=True, index=True)
    report_id = Column(Integer, ForeignKey("reports.id", ondelete="SET NULL"), nullable=True)
    target_id = Column(Integer, ForeignKey("delivery_targets.id", ondelete="SET NULL"), nullable=True)
    path = Column(String(700), nullable=True)
    status = Column(String(10), nullable=False)          # delivered | failed | removed
    error = Column(Text, nullable=True)
    bytes = Column(BigInteger, nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    removed_at = Column(DateTime(timezone=True), nullable=True)
