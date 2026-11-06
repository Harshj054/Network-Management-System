"""Allow the device-estate report kinds and the XML format

The reports table constrains `kind` and `fmt` at the database rather than
only in Pydantic, which is why adding the estate kinds failed on insert
instead of producing a row nothing could render. Widening the constraints
is the deliberate half of that design.

New kinds: `estate` (the device roster, under a recorded set of filters)
and `device` (one device's full record). New format: `xml`.

Revision ID: c8d9e0f1a2b3
Revises: b7c8d9e0f1a2
"""
from alembic import op

revision = "c8d9e0f1a2b3"
down_revision = "b7c8d9e0f1a2"
branch_labels = None
depends_on = None

KINDS = ("activity", "compliance", "combined", "estate", "device")
FMTS = ("pdf", "csv", "xlsx", "xml")

OLD_KINDS = ("activity", "compliance", "combined")
OLD_FMTS = ("pdf", "csv", "xlsx")


def _in(values) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.drop_constraint("ck_reports_kind", "reports", type_="check")
    op.create_check_constraint(
        "ck_reports_kind", "reports", f"kind IN ({_in(KINDS)})"
    )
    op.drop_constraint("ck_reports_fmt", "reports", type_="check")
    op.create_check_constraint(
        "ck_reports_fmt", "reports", f"fmt IN ({_in(FMTS)})"
    )


def downgrade() -> None:
    # Rows using the new values would violate the narrower constraint, so
    # they go first. Downgrading a reports table means discarding the
    # reports that only the newer schema could describe; there is no
    # reading of them that the old schema supports.
    op.execute(f"DELETE FROM reports WHERE kind NOT IN ({_in(OLD_KINDS)})")
    op.execute(f"DELETE FROM reports WHERE fmt NOT IN ({_in(OLD_FMTS)})")
    op.drop_constraint("ck_reports_kind", "reports", type_="check")
    op.create_check_constraint(
        "ck_reports_kind", "reports", f"kind IN ({_in(OLD_KINDS)})"
    )
    op.drop_constraint("ck_reports_fmt", "reports", type_="check")
    op.create_check_constraint(
        "ck_reports_fmt", "reports", f"fmt IN ({_in(OLD_FMTS)})"
    )
