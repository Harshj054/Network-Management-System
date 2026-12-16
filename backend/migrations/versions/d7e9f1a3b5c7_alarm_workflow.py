"""Alarm workflow (Task 4.4, RFP #16, #11): teams, assignment rules,
deadline policies, stakeholder rules, alarm activity, and the workflow
columns on active_alerts. Existing alarms are left unassigned with no deadline.

Revision ID: d7e9f1a3b5c7
Revises: c6d8e0f2a4b6
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d7e9f1a3b5c7"
down_revision = "c6d8e0f2a4b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('teams',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('team_members',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('team_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('role', sa.String(length=6), server_default='member', nullable=False),
    sa.CheckConstraint("role IN ('member','lead')", name='ck_team_member_role'),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('team_id', 'user_id', name='uq_team_member')
    )
    op.create_index(op.f('ix_team_members_team_id'), 'team_members', ['team_id'], unique=False)
    op.create_index(op.f('ix_team_members_user_id'), 'team_members', ['user_id'], unique=False)
    op.create_table('assignment_rules',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('priority', sa.Integer(), server_default='100', nullable=False),
    sa.Column('scope_type', sa.String(length=10), server_default='all', nullable=False),
    sa.Column('scope_id', sa.Integer(), nullable=True),
    sa.Column('severities', postgresql.ARRAY(sa.String(length=10)), nullable=True),
    sa.Column('sources', postgresql.ARRAY(sa.String(length=20)), nullable=True),
    sa.Column('categories', postgresql.ARRAY(sa.String(length=16)), nullable=True),
    sa.Column('team_id', sa.Integer(), nullable=True),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('set_impact', sa.String(length=6), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("scope_type IN ('all','critical','group','branch','device')", name='ck_assign_scope'),
    sa.CheckConstraint("set_impact IS NULL OR set_impact IN ('high','medium','low')", name='ck_assign_impact'),
    sa.CheckConstraint('team_id IS NOT NULL OR user_id IS NOT NULL', name='ck_assign_target'),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('deadline_policies',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('severity', sa.String(length=10), nullable=False),
    sa.Column('impact', sa.String(length=6), nullable=False),
    sa.Column('response_minutes', sa.Integer(), nullable=False),
    sa.Column('resolution_minutes', sa.Integer(), nullable=False),
    sa.CheckConstraint("impact IN ('high','medium','low')", name='ck_deadline_impact'),
    sa.CheckConstraint("severity IN ('critical','major','minor','warning')", name='ck_deadline_severity'),
    sa.CheckConstraint('response_minutes > 0 AND resolution_minutes >= response_minutes', name='ck_deadline_minutes'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('severity', 'impact', name='uq_deadline_policy')
    )
    op.create_table('stakeholder_rules',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('scope_type', sa.String(length=10), server_default='all', nullable=False),
    sa.Column('scope_id', sa.Integer(), nullable=True),
    sa.Column('severities', postgresql.ARRAY(sa.String(length=10)), nullable=True),
    sa.Column('sources', postgresql.ARRAY(sa.String(length=20)), nullable=True),
    sa.Column('on_events', postgresql.ARRAY(sa.String(length=10)), server_default='{raised}', nullable=False),
    sa.Column('team_id', sa.Integer(), nullable=True),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("scope_type IN ('all','critical','group','branch','device')", name='ck_stakeholder_scope'),
    sa.CheckConstraint('team_id IS NOT NULL OR user_id IS NOT NULL', name='ck_stakeholder_target'),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('alarm_activity',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('alert_id', sa.Integer(), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('actor_user_id', sa.Integer(), nullable=True),
    sa.Column('actor', sa.String(length=60), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['alert_id'], ['active_alerts.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_alarm_activity_alert', 'alarm_activity', ['alert_id', 'at'], unique=False)
    op.add_column("active_alerts", sa.Column("impact", sa.String(6), nullable=True))
    op.add_column("active_alerts", sa.Column(
        "assignee_team_id", sa.Integer(),
        sa.ForeignKey("teams.id", ondelete="SET NULL", name="fk_active_alerts_team"),
        nullable=True))
    op.add_column("active_alerts", sa.Column(
        "assignee_user_id", sa.Integer(),
        sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_active_alerts_assignee"),
        nullable=True))
    for col in ("assigned_at", "response_due_at", "due_at", "overdue_at", "workflow_at"):
        op.add_column("active_alerts", sa.Column(col, sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_active_alerts_due_open", "active_alerts", ["due_at"],
                    postgresql_where=sa.text("resolved_at IS NULL AND due_at IS NOT NULL"))
    op.create_index("ix_active_alerts_assignee_open", "active_alerts",
                    ["assignee_user_id", "assignee_team_id"],
                    postgresql_where=sa.text("resolved_at IS NULL"))
    # Alarms from before the workflow existed are marked as seen, so they are
    # not assigned retroactively or flagged overdue against their old start.
    op.execute("UPDATE active_alerts SET workflow_at = now()")
    # Default deadlines (minutes): response / resolution, per severity and impact.
    rows = []
    base = {"critical": (15, 240), "major": (30, 480), "minor": (120, 1440),
            "warning": (240, 2880)}
    factor = {"high": 1, "medium": 2, "low": 4}
    for sev, (resp, res) in base.items():
        for imp, f in factor.items():
            rows.append({"severity": sev, "impact": imp, "response_minutes": resp * f,
                         "resolution_minutes": res * f})
    op.bulk_insert(sa.table("deadline_policies", sa.column("severity"), sa.column("impact"),
                            sa.column("response_minutes"), sa.column("resolution_minutes")),
                   rows)


def downgrade() -> None:
    op.drop_index("ix_active_alerts_assignee_open", table_name="active_alerts")
    op.drop_index("ix_active_alerts_due_open", table_name="active_alerts")
    for col in ("workflow_at", "overdue_at", "due_at", "response_due_at",
                "assigned_at", "assignee_user_id", "assignee_team_id", "impact"):
        op.drop_column("active_alerts", col)
    op.drop_table("alarm_activity")
    op.drop_table("stakeholder_rules")
    op.drop_table("deadline_policies")
    op.drop_table("assignment_rules")
    op.drop_table("team_members")
    op.drop_table("teams")
