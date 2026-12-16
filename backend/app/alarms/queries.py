"""What "open alarm" means, in one place.

Open = not cleared (`resolved_at IS NULL`) and not suppressed (`state =
'active'`). Every count, badge and compliance check reads alarms through
here, so the dashboard, a device page and a compliance run can never
disagree about how many problems there are. Suppressed alarms are kept and
listed (Suppressed tab, history, exports) but never counted (decision 20).
"""
from __future__ import annotations

from sqlalchemy import and_, select

from app.models.active_alert import ActiveAlert

# For raw SQL. `alias` is the table alias, or "" for none.
def open_sql(alias: str = "") -> str:
    p = f"{alias}." if alias else ""
    return f"{p}resolved_at IS NULL AND {p}state = 'active'"


OPEN_SQL = open_sql()


def is_open_clause():
    return and_(ActiveAlert.resolved_at.is_(None), ActiveAlert.state == "active")


def is_suppressed_clause():
    return and_(ActiveAlert.resolved_at.is_(None), ActiveAlert.state == "suppressed")


def open_alarms(*columns):
    """`SELECT ... FROM active_alerts WHERE <open>`; add your own filters."""
    stmt = select(*columns) if columns else select(ActiveAlert)
    return stmt.where(is_open_clause())
