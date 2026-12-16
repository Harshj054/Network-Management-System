"""Statistical (sigma) thresholds (Task 4.2, RFP #7): profiles and cached baselines.

Revision ID: b5c7d9e1f3a5
Revises: a4b6c8d0e2f4
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b5c7d9e1f3a5"
down_revision = "a4b6c8d0e2f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('baseline_profiles',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('metric_name', sa.String(length=100), nullable=False),
    sa.Column('scope_type', sa.String(length=10), server_default='all', nullable=False),
    sa.Column('scope_id', sa.Integer(), nullable=True),
    sa.Column('target_pattern', sa.String(length=200), nullable=True),
    sa.Column('method', sa.String(length=14), server_default='hour_of_week', nullable=False),
    sa.Column('resolution', sa.String(length=3), server_default='1h', nullable=False),
    sa.Column('lookback_days', sa.SmallInteger(), server_default='14', nullable=False),
    sa.Column('evaluate_every_s', sa.Integer(), server_default='300', nullable=False),
    sa.Column('polarity', sa.String(length=8), server_default='rising', nullable=False),
    sa.Column('sigma_set', sa.Float(), server_default='3', nullable=False),
    sa.Column('sigma_reset', sa.Float(), server_default='2', nullable=False),
    sa.Column('min_samples', sa.Integer(), server_default='6', nullable=False),
    sa.Column('min_stddev', sa.Float(), server_default='0', nullable=False),
    sa.Column('severity', sa.String(length=10), server_default='warning', nullable=False),
    sa.Column('last_computed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_evaluated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("(scope_type IN ('all','critical')) = (scope_id IS NULL)", name='ck_baseline_scope_id'),
    sa.CheckConstraint("method IN ('hour_of_week','rolling')", name='ck_baseline_method'),
    sa.CheckConstraint("polarity IN ('rising','falling','both')", name='ck_baseline_polarity'),
    sa.CheckConstraint("resolution IN ('5m','1h')", name='ck_baseline_resolution'),
    sa.CheckConstraint("scope_type IN ('all','critical','group','branch','device')", name='ck_baseline_scope'),
    sa.CheckConstraint("severity IN ('critical','major','minor','warning')", name='ck_baseline_severity'),
    sa.CheckConstraint('evaluate_every_s BETWEEN 60 AND 86400', name='ck_baseline_every'),
    sa.CheckConstraint('lookback_days BETWEEN 1 AND 90', name='ck_baseline_lookback'),
    sa.CheckConstraint('sigma_set > 0 AND sigma_reset >= 0 AND sigma_reset <= sigma_set', name='ck_baseline_sigma'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('metric_baselines',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('profile_id', sa.Integer(), nullable=False),
    sa.Column('device_id', sa.Integer(), nullable=False),
    sa.Column('metric_name', sa.String(length=100), nullable=False),
    sa.Column('label_hash', sa.String(length=16), server_default='', nullable=False),
    sa.Column('labels', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('slot', sa.SmallInteger(), nullable=False),
    sa.Column('mean', sa.Float(), nullable=False),
    sa.Column('stddev', sa.Float(), nullable=False),
    sa.Column('samples', sa.Integer(), nullable=False),
    sa.Column('computed_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['device_id'], ['devices.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['profile_id'], ['baseline_profiles.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('profile_id', 'device_id', 'label_hash', 'slot', name='uq_metric_baseline')
    )
    op.create_index("ix_metric_baselines_lookup", "metric_baselines",
                    ["profile_id", "device_id", "label_hash"])


def downgrade() -> None:
    op.execute("DELETE FROM active_alerts WHERE source = 'baseline'")
    op.drop_table("metric_baselines")
    op.drop_table("baseline_profiles")
