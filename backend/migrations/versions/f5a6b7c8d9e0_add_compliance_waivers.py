"""add compliance_waivers and wire findings to them

Revision ID: f5a6b7c8d9e0
Revises: e4f5a6b7c8d9
Create Date: 2026-10-09 00:00:03.000000

Waivers are revoked, never deleted: who accepted which risk, and who later
withdrew that acceptance, is audit material in its own right. The foreign
key from findings is RESTRICT rather than SET NULL so the database enforces
that -- a deleted waiver would orphan the justification for a finding that
an already-issued report describes as accepted.

`waived` joins the status vocabulary. A waived finding is neither a pass nor
a failure: it is a failure somebody has signed for, and the report shows it
under its own heading with the reason and the expiry. Folding it into pass
would hide it; leaving it as fail would mean the waiver did nothing.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'f5a6b7c8d9e0'
down_revision: Union[str, Sequence[str], None] = 'e4f5a6b7c8d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'compliance_waivers',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('check_id', sa.String(32), nullable=False),
        sa.Column('object_type', sa.String(32), nullable=True),
        sa.Column('object_id', sa.String(64), nullable=True),
        sa.Column('object_label', sa.String(255), nullable=True),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('approved_by', sa.String(100), nullable=False),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_by', sa.String(100), nullable=True),
        sa.Column('revoke_reason', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_compliance_waivers_id', 'compliance_waivers', ['id'])
    op.create_index('ix_compliance_waivers_check', 'compliance_waivers', ['check_id'])
    # The lookup a run does: active waivers only, newest first.
    op.execute(
        "CREATE INDEX ix_compliance_waivers_active "
        "ON compliance_waivers (check_id, object_type, object_id) "
        "WHERE revoked_at IS NULL"
    )

    op.add_column(
        'compliance_findings',
        sa.Column('waiver_id', sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        'fk_compliance_findings_waiver', 'compliance_findings',
        'compliance_waivers', ['waiver_id'], ['id'], ondelete='RESTRICT',
    )
    op.create_index(
        'ix_compliance_findings_waiver', 'compliance_findings', ['waiver_id']
    )

    op.drop_constraint('ck_compliance_findings_status', 'compliance_findings',
                       type_='check')
    op.create_check_constraint(
        'ck_compliance_findings_status', 'compliance_findings',
        "status IN ('pass', 'fail', 'warn', 'error', 'skip', 'waived')",
    )

    op.add_column('compliance_runs',
                  sa.Column('checks_waived', sa.Integer(), nullable=False,
                            server_default='0'))
    op.add_column('compliance_runs',
                  sa.Column('count_waived', sa.Integer(), nullable=False,
                            server_default='0'))


def downgrade() -> None:
    op.drop_column('compliance_runs', 'count_waived')
    op.drop_column('compliance_runs', 'checks_waived')

    # Any finding recorded as waived has to become something again, and
    # `fail` is the honest answer: the waiver that justified it is about to
    # stop existing.
    op.execute("UPDATE compliance_findings SET status = 'fail' WHERE status = 'waived'")
    op.drop_constraint('ck_compliance_findings_status', 'compliance_findings',
                       type_='check')
    op.create_check_constraint(
        'ck_compliance_findings_status', 'compliance_findings',
        "status IN ('pass', 'fail', 'warn', 'error', 'skip')",
    )

    op.drop_index('ix_compliance_findings_waiver', table_name='compliance_findings')
    op.drop_constraint('fk_compliance_findings_waiver', 'compliance_findings',
                       type_='foreignkey')
    op.drop_column('compliance_findings', 'waiver_id')
    op.drop_table('compliance_waivers')
