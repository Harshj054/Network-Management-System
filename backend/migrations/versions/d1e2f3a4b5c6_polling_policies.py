"""Polling profiles, their windows, and polling policies (RFP #18, #19).

No rows are seeded. With no policy the poller uses each component's built-in
default (app/collection/limits.py), which reproduces the cadence it had
before policies existed.

Revision ID: d1e2f3a4b5c6
Revises: c9d0e1f2a3b4
"""
import sqlalchemy as sa
from alembic import op

revision = "d1e2f3a4b5c6"
down_revision = "c9d0e1f2a3b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "polling_profiles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("default_interval_seconds", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "polling_profile_windows",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("profile_id", sa.Integer(),
                  sa.ForeignKey("polling_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("days", sa.SmallInteger(), nullable=False),
        sa.Column("start_local", sa.Time(), nullable=False),
        sa.Column("end_local", sa.Time(), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=True),
        sa.Column("position", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.CheckConstraint("days > 0 AND days < 128", name="ck_polling_window_days"),
    )
    op.create_index("ix_polling_profile_windows_profile_id", "polling_profile_windows", ["profile_id"])

    op.create_table(
        "polling_policies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scope_type", sa.String(10), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("component", sa.String(16), nullable=False),
        sa.Column("target", sa.String(255), nullable=True),
        sa.Column("interval_seconds", sa.Integer(), nullable=True),
        sa.Column("profile_id", sa.Integer(),
                  sa.ForeignKey("polling_profiles.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("scope_type IN ('global','group','branch','critical','device')",
                           name="ck_polling_policy_scope_type"),
        sa.CheckConstraint("(scope_type IN ('global','critical')) = (scope_id IS NULL)",
                           name="ck_polling_policy_scope_id"),
        sa.CheckConstraint(
            "target IS NULL OR (scope_type = 'device' AND component IN ('interfaces','storage'))",
            name="ck_polling_policy_target"),
        sa.CheckConstraint("NOT enabled OR ((interval_seconds IS NULL) <> (profile_id IS NULL))",
                           name="ck_polling_policy_one_source"),
    )
    op.create_index("ix_polling_policies_profile_id", "polling_policies", ["profile_id"])
    # One policy per scope, component and target. Expressions, because
    # NULLs are distinct in a plain unique index.
    op.execute(
        "CREATE UNIQUE INDEX uq_polling_policy_scope ON polling_policies "
        "(scope_type, coalesce(scope_id, 0), component, coalesce(target, ''))"
    )


def downgrade() -> None:
    op.drop_table("polling_policies")
    op.drop_table("polling_profile_windows")
    op.drop_table("polling_profiles")
