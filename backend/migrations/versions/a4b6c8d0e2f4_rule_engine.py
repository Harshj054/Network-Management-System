"""Rule engine (Task 4.1, RFP #12 a-g): scoped rules and their N-of-M state.

Revision ID: a4b6c8d0e2f4
Revises: f3a5b7c9d1e3
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a4b6c8d0e2f4"
down_revision = "f3a5b7c9d1e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('rules',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('scope_type', sa.String(length=12), server_default='all', nullable=False),
    sa.Column('scope_id', sa.Integer(), nullable=True),
    sa.Column('device_filter', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('condition', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('repeat_n', sa.SmallInteger(), server_default='1', nullable=False),
    sa.Column('repeat_m', sa.SmallInteger(), server_default='1', nullable=False),
    sa.Column('severity', sa.String(length=10), server_default='warning', nullable=False),
    sa.Column('raise_message', sa.String(length=500), nullable=True),
    sa.Column('clear_message', sa.String(length=500), nullable=True),
    sa.Column('evaluate_every_s', sa.Integer(), server_default='60', nullable=False),
    sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_run_status', sa.String(length=200), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("(scope_type IN ('all','critical')) = (scope_id IS NULL)", name='ck_rule_scope_id'),
    sa.CheckConstraint("scope_type IN ('all','critical','group','branch','device','link_group')", name='ck_rule_scope'),
    sa.CheckConstraint("severity IN ('error','warning','info')", name='ck_rule_severity'),
    sa.CheckConstraint('evaluate_every_s BETWEEN 30 AND 86400', name='ck_rule_every'),
    sa.CheckConstraint('repeat_n >= 1 AND repeat_m >= repeat_n AND repeat_m <= 60', name='ck_rule_repeat'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('rule_states',
    sa.Column('rule_id', sa.Integer(), nullable=False),
    sa.Column('object_key', sa.String(length=300), nullable=False),
    sa.Column('device_id', sa.Integer(), nullable=True),
    sa.Column('history', sa.String(length=60), server_default='', nullable=False),
    sa.Column('firing', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('last_value', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['device_id'], ['devices.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['rule_id'], ['rules.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('rule_id', 'object_key')
    )


def downgrade() -> None:
    op.execute("DELETE FROM active_alerts WHERE source = 'engine'")
    op.drop_table("rule_states")
    op.drop_table("rules")
