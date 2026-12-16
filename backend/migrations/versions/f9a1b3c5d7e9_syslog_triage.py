"""Syslog triage (Task 5.2, RFP #39): parsed APP-NAME and MSGID on syslogs,
and saved Logs-page filters. Existing rows keep NULL in the new columns.

Revision ID: f9a1b3c5d7e9
Revises: e8f0a2b4c6d8
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f9a1b3c5d7e9"
down_revision = "e8f0a2b4c6d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("syslogs", sa.Column("app_name", sa.String(48), nullable=True))
    op.add_column("syslogs", sa.Column("msgid", sa.String(64), nullable=True))
    op.create_table(
        "syslog_saved_filters",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("shared", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("filters", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "name", name="uq_syslog_filter_name"),
    )
    op.create_index("ix_syslog_saved_filters_user_id", "syslog_saved_filters", ["user_id"])


def downgrade() -> None:
    op.drop_table("syslog_saved_filters")
    op.drop_column("syslogs", "msgid")
    op.drop_column("syslogs", "app_name")
