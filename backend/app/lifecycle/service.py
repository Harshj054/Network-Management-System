"""EoL/EoS lifecycle records and matching (Task 8.4, RFP #34).

A record names a product ID exactly, or a PID prefix ("WS-C3750" covers the
whole family). Devices match on their model; modules on the ENTITY-MIB
model name. Status, most severe first:

    end_of_support   last day of support has passed
    end_of_sale      end of sale has passed (support continues)
    announced        an end-of-life notice exists, both dates in the future
    supported        a record exists with no dates reached
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime

from sqlalchemy import and_, func, or_, select

from app.models.telemetry import LifecycleRecord

DATE_FIELDS = ("announced", "end_of_sale", "end_of_sw_maintenance", "end_of_security",
               "last_day_of_support")
HEADERS = {
    "product_id": ("product_id", "pid", "product", "model", "part_number", "eoxexternalannouncement_pid"),
    "vendor": ("vendor", "manufacturer"),
    "match_type": ("match_type", "match"),
    "description": ("description", "product_description", "name"),
    "announced": ("announced", "eol_announcement", "eol_announced", "announcement_date"),
    "end_of_sale": ("end_of_sale", "eos", "end_of_sale_date", "last_date_of_sale"),
    "end_of_sw_maintenance": ("end_of_sw_maintenance", "end_of_sw_maintenance_releases",
                              "end_of_software_maintenance"),
    "end_of_security": ("end_of_security", "end_of_security_vulnerability_support",
                        "end_of_vulnerability_support"),
    "last_day_of_support": ("last_day_of_support", "ldos", "eol", "end_of_life", "end_of_support",
                            "last_date_of_support"),
    "replacement": ("replacement", "migration_pid", "replacement_pid", "migration_product_id"),
    "url": ("url", "link", "bulletin_url"),
    "notes": ("notes", "comment", "comments"),
}
MAX_ROWS = 20000


def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (h or "").strip().lower()).strip("_")


def parse_date(v) -> date | None:
    v = (v or "").strip()
    if not v or v.lower() in ("n/a", "na", "-", "none", "tbd"):
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y", "%d-%b-%Y",
                "%b %d, %Y", "%B %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date {v!r}; use YYYY-MM-DD")


def parse_csv(raw: bytes) -> tuple[list[dict], list[dict]]:
    """Rows ready to upsert, and the rows refused with a reason."""
    try:
        textual = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        textual = raw.decode("latin-1")
    reader = csv.reader(io.StringIO(textual))
    try:
        header = next(reader)
    except StopIteration:
        return [], []
    keys = [_norm(h) for h in header]
    col: dict[str, int] = {}
    for field, aliases in HEADERS.items():
        for i, k in enumerate(keys):
            if k in aliases and field not in col:
                col[field] = i
    if "product_id" not in col:
        raise ValueError("The CSV needs a product_id (or PID / model) column")
    rows, errors = [], []
    for n, line in enumerate(reader, start=2):
        if n > MAX_ROWS + 1:
            errors.append({"line": n, "error": f"Only the first {MAX_ROWS} rows are read"})
            break
        if not any(c.strip() for c in line):
            continue
        get = lambda f: (line[col[f]].strip() if f in col and col[f] < len(line) else "")  # noqa: E731
        pid = get("product_id").upper()
        if not pid or len(pid) > 100:
            errors.append({"line": n, "error": "Missing or over-long product ID"})
            continue
        match = (get("match_type") or "exact").lower()
        if pid.endswith("*"):
            pid, match = pid.rstrip("*"), "prefix"
        if match not in ("exact", "prefix") or not pid:
            errors.append({"line": n, "error": "match_type must be exact or prefix"})
            continue
        row = {"product_id": pid, "match_type": match, "source": "csv"}
        try:
            for f in DATE_FIELDS:
                row[f] = parse_date(get(f))
        except ValueError as e:
            errors.append({"line": n, "error": str(e)})
            continue
        for f, limit in (("vendor", 100), ("description", 255), ("replacement", 100),
                         ("url", 500), ("notes", 2000)):
            v = get(f)
            row[f] = v[:limit] if v else None
        if row["url"] and not re.match(r"^https?://", row["url"], re.I):
            row["url"] = None
        if not any(row[f] for f in DATE_FIELDS):
            errors.append({"line": n, "error": "No lifecycle dates on this row"})
            continue
        rows.append(row)
    return rows, errors


def status_of(rec, today: date | None = None) -> str:
    today = today or date.today()
    if rec is None:
        return "unknown"
    g = rec.get if isinstance(rec, dict) else (lambda k: getattr(rec, k, None))
    if g("last_day_of_support") and g("last_day_of_support") <= today:
        return "end_of_support"
    if g("end_of_sale") and g("end_of_sale") <= today:
        return "end_of_sale"
    if g("announced") or g("end_of_sale") or g("last_day_of_support"):
        return "announced"
    return "supported"


def matches(model_expr):
    """SQL: a lifecycle record applies to the given model expression."""
    L = LifecycleRecord
    um = func.upper(func.trim(model_expr))
    return or_(and_(L.match_type == "exact", L.product_id == um),
               and_(L.match_type == "prefix", func.starts_with(um, L.product_id)))


def best_record_subquery(model_expr):
    """The most specific record for a model: exact before prefix, longer
    prefix before shorter."""
    L = LifecycleRecord
    return (select(L.id).where(matches(model_expr))
            .order_by((L.match_type == "exact").desc(), func.length(L.product_id).desc())
            .limit(1).correlate_except(L).scalar_subquery())


def date_subquery(model_expr, column: str):
    L = LifecycleRecord
    return (select(getattr(L, column)).where(L.id == best_record_subquery(model_expr))
            .correlate_except(L).scalar_subquery())


def device_filter(value: str, model_expr):
    """Inventory filter values: end_of_sale, end_of_support, announced,
    any (has a record), none (no record), eos_within:N, eol_within:N."""
    v = (value or "").strip().lower()
    today = date.today()
    eos = date_subquery(model_expr, "end_of_sale")
    ldos = date_subquery(model_expr, "last_day_of_support")
    has = best_record_subquery(model_expr).isnot(None)
    if v == "any":
        return has
    if v == "none":
        return best_record_subquery(model_expr).is_(None)
    if v == "end_of_support":
        return ldos <= today
    if v == "end_of_sale":
        return and_(eos <= today, or_(ldos.is_(None), ldos > today))
    if v == "past_end_of_sale":
        return eos <= today
    if v == "announced":
        return and_(has, or_(eos.is_(None), eos > today), or_(ldos.is_(None), ldos > today))
    m = re.fullmatch(r"(eos|eol)_within:(\d{1,4})", v)
    if m:
        from datetime import timedelta
        limit = today + timedelta(days=int(m.group(2)))
        col = eos if m.group(1) == "eos" else ldos
        return and_(col.isnot(None), col <= limit)
    return None


async def upsert(db, rows: list[dict]) -> dict:
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    created = updated = 0
    existing = {(r.product_id, r.match_type) for r in (await db.execute(select(
        LifecycleRecord.product_id, LifecycleRecord.match_type))).all()}
    for row in rows:
        key = (row["product_id"], row["match_type"])
        stmt = pg_insert(LifecycleRecord).values(**row)
        cols = {k: getattr(stmt.excluded, k) for k in row if k not in ("product_id", "match_type")}
        cols["updated_at"] = func.now()
        await db.execute(stmt.on_conflict_do_update(constraint="uq_lifecycle_pid", set_=cols))
        if key in existing:
            updated += 1
        else:
            created += 1
            existing.add(key)
    return {"created": created, "updated": updated}
