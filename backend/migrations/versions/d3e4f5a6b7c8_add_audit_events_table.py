"""add audit_events table

Revision ID: d3e4f5a6b7c8
Revises: c2d3e4f5a6b7
Create Date: 2026-10-09 00:00:01.000000

The append-only, hash-chained activity trail.

One regular table, not a partitioned one. Retention is indefinite, so growth
is certain and partitioning will eventually be wanted -- but the chain is
ordered by prev_hash linkage and verified by a seq-ordered scan, neither of
which cares whether the rows live in one heap or twelve. Partitioning can
therefore be introduced later by attaching the existing table as the first
partition, with no re-hashing and no break in verification. Starting simple
avoids paying for routing and per-partition index maintenance before there is
anything to route.

Named `audit_events` deliberately: this database is shared with another
application that already owns `audit_sessions`, `audit_commands` and
`audit_file_transfers`. Those tables are not touched here.

Hand-written, like c2d3e4f5a6b7, because autogenerate against this database
proposes dropping every table it does not find in Base.metadata -- which is
most of them.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'd3e4f5a6b7c8'
down_revision: Union[str, Sequence[str], None] = 'c2d3e4f5a6b7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Rejects any attempt to change or remove a row that has been written. The
# application has no UPDATE or DELETE path for this table, so in normal
# operation this never fires; it exists for the cases the application cannot
# police -- a later code change, a migration, or someone at a psql prompt.
#
# Not a defence against a superuser, who can drop the trigger. It raises the
# cost of tampering from "one UPDATE" to "an schema change", and a dropped
# trigger is itself detectable.
_REJECT_FN = """
CREATE OR REPLACE FUNCTION nms_audit_reject() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION
        'audit_events is append-only: % on seq % was rejected',
        TG_OP, COALESCE(OLD.seq, NEW.seq)
        USING ERRCODE = 'integrity_constraint_violation',
              HINT = 'Audit rows cannot be modified or deleted. '
                     'To retire old events, use the approved export-then-archive '
                     'procedure, which records what it removed.';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        'audit_events',
        # BIGSERIAL: the value is allocated with an explicit nextval() before
        # the row is hashed, because seq is part of the hashed content. Gaps
        # are expected -- a rolled-back transaction consumes a value it never
        # commits -- and the verifier tolerates them.
        sa.Column('seq', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),

        sa.Column('actor_type', sa.String(16), nullable=False),
        # No FK to users.id, on purpose: ON DELETE CASCADE would erase the
        # trail of a deleted user and SET NULL would rewrite immutable rows.
        # actor_name carries the identity forward instead.
        sa.Column('actor_id', sa.Integer(), nullable=True),
        sa.Column('actor_name', sa.String(100), nullable=False),
        sa.Column('source_ip', sa.String(45), nullable=True),
        sa.Column('user_agent', sa.String(255), nullable=True),

        sa.Column('action', sa.String(64), nullable=False),
        sa.Column('object_type', sa.String(32), nullable=True),
        sa.Column('object_id', sa.String(64), nullable=True),
        sa.Column('object_label', sa.String(255), nullable=True),
        sa.Column('outcome', sa.String(16), nullable=False),

        sa.Column('detail', postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),

        sa.Column('prev_hash', sa.CHAR(64), nullable=False),
        sa.Column('row_hash', sa.CHAR(64), nullable=False),

        sa.PrimaryKeyConstraint('seq'),
        # The rows are immutable and kept forever, so a typo in a vocabulary
        # column is permanent. Cheap to constrain, impossible to repair.
        sa.CheckConstraint(
            "actor_type IN ('user', 'system', 'anonymous')",
            name='ck_audit_events_actor_type',
        ),
        sa.CheckConstraint(
            "outcome IN ('success', 'failure', 'denied')",
            name='ck_audit_events_outcome',
        ),
    )

    # Newest-first is the default view of the Activity tab.
    op.execute(
        "CREATE INDEX ix_audit_events_occurred_at "
        "ON audit_events (occurred_at DESC)"
    )
    # "What did this person do?" -- partial, because system events have no
    # actor_id and are the bulk of the rows nobody filters by actor.
    op.execute(
        "CREATE INDEX ix_audit_events_actor "
        "ON audit_events (actor_id, occurred_at DESC) "
        "WHERE actor_id IS NOT NULL"
    )
    # "What happened to this device?" -- backs the history drill-down.
    op.execute(
        "CREATE INDEX ix_audit_events_object "
        "ON audit_events (object_type, object_id, occurred_at DESC) "
        "WHERE object_type IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX ix_audit_events_action "
        "ON audit_events (action, occurred_at DESC)"
    )
    # Containment and key-existence queries over the before/after payload,
    # for evidence searches like "every event that changed snmp_status".
    op.execute(
        "CREATE INDEX ix_audit_events_detail "
        "ON audit_events USING gin (detail jsonb_path_ops)"
    )

    op.execute(_REJECT_FN)
    op.execute(
        "CREATE TRIGGER audit_events_immutable "
        "BEFORE UPDATE OR DELETE ON audit_events "
        "FOR EACH ROW EXECUTE FUNCTION nms_audit_reject()"
    )

    # TRUNCATE bypasses row-level triggers entirely, so it needs its own
    # statement-level guard. Without this the whole trail is one word long.
    op.execute(
        "CREATE TRIGGER audit_events_no_truncate "
        "BEFORE TRUNCATE ON audit_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION nms_audit_reject()"
    )


def downgrade() -> None:
    # Reachable only by an operator who has decided to remove the audit
    # feature. It destroys the trail, which is why the triggers come off
    # first -- DROP TABLE is not blocked by them, but being explicit about
    # the order documents that this is a deliberate teardown and not a
    # routine rollback.
    op.execute("DROP TRIGGER IF EXISTS audit_events_no_truncate ON audit_events")
    op.execute("DROP TRIGGER IF EXISTS audit_events_immutable ON audit_events")
    op.drop_table('audit_events')
    op.execute("DROP FUNCTION IF EXISTS nms_audit_reject()")
