"""Event ingestion and classification (Task 4.3, RFP #15, #11): sources,
classification rules and the append-only event log.

Revision ID: c6d8e0f2a4b6
Revises: b5c7d9e1f3a5
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c6d8e0f2a4b6"
down_revision = "b5c7d9e1f3a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('event_sources',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('kind', sa.String(length=4), server_default='push', nullable=False),
    sa.Column('api_key_hash', sa.String(length=64), nullable=True),
    sa.Column('api_key_prefix', sa.String(length=16), nullable=True),
    sa.Column('url', sa.String(length=1000), nullable=True),
    sa.Column('auth_type', sa.String(length=8), server_default='none', nullable=False),
    sa.Column('auth_username', sa.String(length=200), nullable=True),
    sa.Column('auth_header', sa.String(length=100), nullable=True),
    sa.Column('secret_encrypted', sa.Text(), nullable=True),
    sa.Column('poll_interval_s', sa.Integer(), server_default='300', nullable=False),
    sa.Column('items_path', sa.String(length=200), nullable=True),
    sa.Column('mapping', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('default_category', sa.String(length=16), nullable=True),
    sa.Column('verify_tls', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('last_polled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_status', sa.String(length=20), nullable=True),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('last_event_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("auth_type IN ('none','bearer','basic','header')", name='ck_event_source_auth'),
    sa.CheckConstraint("kind IN ('push','poll')", name='ck_event_source_kind'),
    sa.CheckConstraint('poll_interval_s BETWEEN 30 AND 86400', name='ck_event_source_interval'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('api_key_hash'),
    sa.UniqueConstraint('name')
    )
    op.create_table('classification_rules',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('priority', sa.Integer(), server_default='100', nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=True),
    sa.Column('match_severities', postgresql.ARRAY(sa.String(length=30)), nullable=True),
    sa.Column('message_regex', sa.Text(), nullable=True),
    sa.Column('host_regex', sa.Text(), nullable=True),
    sa.Column('match_fields', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('action', sa.String(length=5), server_default='alarm', nullable=False),
    sa.Column('set_severity', sa.String(length=10), nullable=True),
    sa.Column('set_category', sa.String(length=16), nullable=True),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("action IN ('alarm','store','drop')", name='ck_classif_action'),
    sa.CheckConstraint("set_severity IS NULL OR set_severity IN ('critical','major','minor','warning','info')", name='ck_classif_sev'),
    sa.CheckConstraint('char_length(message_regex) <= 200', name='ck_classif_regex_len'),
    sa.ForeignKeyConstraint(['source_id'], ['event_sources.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('events',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=True),
    sa.Column('source_name', sa.String(length=120), nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('external_id', sa.String(length=200), nullable=True),
    sa.Column('device_id', sa.Integer(), nullable=True),
    sa.Column('host', sa.String(length=255), nullable=True),
    sa.Column('raw_severity', sa.String(length=30), nullable=True),
    sa.Column('severity', sa.String(length=10), nullable=False),
    sa.Column('category', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('message', sa.Text(), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('classification_rule_id', sa.Integer(), nullable=True),
    sa.Column('action', sa.String(length=8), nullable=False),
    sa.Column('alert_id', sa.Integer(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_events_device_received', 'events', ['device_id', 'received_at'], unique=False)
    op.create_index('ix_events_received', 'events', ['received_at'], unique=False)
    op.create_index('ix_events_source_received', 'events', ['source_id', 'received_at'], unique=False)
    # The operational category of an alarm raised from an event.
    op.add_column("active_alerts", sa.Column("category", sa.String(16), nullable=True))
    op.create_index("ix_classification_rules_order", "classification_rules", ["priority", "id"])
    # Append-only: history is never rewritten. Retention deletes are still allowed.
    op.execute("""
        CREATE FUNCTION events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'events is append-only';
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER trg_events_append_only BEFORE UPDATE ON events
        FOR EACH ROW EXECUTE FUNCTION events_append_only();
    """)


def downgrade() -> None:
    op.execute("DELETE FROM active_alerts WHERE source = 'event'")
    op.drop_column("active_alerts", "category")
    op.execute("DROP TRIGGER IF EXISTS trg_events_append_only ON events")
    op.execute("DROP FUNCTION IF EXISTS events_append_only()")
    op.drop_table("events")
    op.drop_table("classification_rules")
    op.drop_table("event_sources")
