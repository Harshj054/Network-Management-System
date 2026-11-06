"""add reports

Revision ID: a6b7c8d9e0f1
Revises: f5a6b7c8d9e0
Create Date: 2026-10-09 00:00:04.000000

Issued reports, with the checksum of the file and the audit chain state it
was drawn against.

Reports are immutable: regenerating produces a new row and a new file.
A report that can be edited in place is a draft with a date on it, and the
whole value of an issued document is that it still says what it said.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'a6b7c8d9e0f1'
down_revision: Union[str, Sequence[str], None] = 'f5a6b7c8d9e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'reports',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('requested_by', sa.String(100), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('fmt', sa.String(8), nullable=False),
        sa.Column('title', sa.String(255), nullable=False),
        sa.Column('period_start', sa.DateTime(timezone=True), nullable=True),
        sa.Column('period_end', sa.DateTime(timezone=True), nullable=True),
        sa.Column('sections', postgresql.ARRAY(sa.String(32)), nullable=False,
                  server_default=sa.text("'{}'::varchar[]")),
        # SET NULL rather than CASCADE: deleting old compliance runs must
        # not delete the record that a report was issued from them.
        sa.Column('compliance_run_id', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(16), nullable=False, server_default='pending'),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('file_path', sa.String(500), nullable=True),
        sa.Column('file_bytes', sa.Integer(), nullable=True),
        sa.Column('file_sha256', sa.String(64), nullable=True),
        sa.Column('chain_head_seq', sa.Integer(), nullable=True),
        sa.Column('chain_head_hash', sa.String(64), nullable=True),
        sa.Column('chain_verified', sa.Boolean(), nullable=True),
        sa.Column('anchors_ok', sa.Boolean(), nullable=True),
        sa.Column('counts', postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.ForeignKeyConstraint(['compliance_run_id'], ['compliance_runs.id'],
                                ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.CheckConstraint("kind IN ('activity', 'compliance', 'combined')",
                           name='ck_reports_kind'),
        sa.CheckConstraint("fmt IN ('pdf', 'csv', 'xlsx')", name='ck_reports_fmt'),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed')",
                           name='ck_reports_status'),
    )
    op.create_index('ix_reports_id', 'reports', ['id'])
    op.execute("CREATE INDEX ix_reports_created ON reports (created_at DESC)")


def downgrade() -> None:
    op.drop_table('reports')
