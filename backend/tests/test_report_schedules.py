"""Task 9.2: scheduled reports delivered to a folder or drive, and the
Daily Infrastructure Summary report kind (email excluded)."""
import io
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app import audit
from app.api.deps import get_current_user
from app.api.routes import report_schedules as routes
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.metric import Metric
from app.models.report import Report
from app.models.report_schedule import ReportDelivery, ReportSchedule
from app.models.telemetry import LifecycleRecord
from app.models.user import User
from app.reports import delivery, schedule, service

IST_NOW = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)      # 15:30 IST, a Sunday


@pytest.fixture(autouse=True)
def dirs(tmp_path, monkeypatch):
    root = tmp_path / "exports"
    monkeypatch.setenv("REPORT_DELIVERY_ROOTS", f"{root}:{tmp_path / 'share'}")
    monkeypatch.setattr(service, "REPORT_DIR", tmp_path / "issued")
    monkeypatch.setattr(service, "BACKEND_ROOT", tmp_path)
    monkeypatch.setattr(schedule, "BACKEND_ROOT", tmp_path)
    return tmp_path


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="p9-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            auditor = User(username="p9-aud", role="auditor", is_active=True,
                           hashed_password=hash_password("Audit-pass-1"))
            op = User(username="p9-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            db.add_all([admin, auditor, op])
            await db.commit()
            return SimpleNamespace(admin=admin, auditor=auditor, op=op)
    return run(go())


def call(run, user, method, path, body=None):
    app = FastAPI()
    app.include_router(routes.router)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.request(method, path, json=body)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def test_schedule_times_periods_cron_and_names():
    s = SimpleNamespace(frequency="weekly", time_of_day="06:00", weekday=0, day_of_month=None, cron=None)
    assert schedule.next_run(s, IST_NOW) == datetime(2026, 12, 7, 0, 30, tzinfo=timezone.utc)
    s.frequency, s.day_of_month = "monthly", 1
    assert schedule.next_run(s, IST_NOW) == datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc)
    assert schedule.cron_next("*/20 9 * * 1-5", IST_NOW) == datetime(2026, 12, 7, 3, 30, tzinfo=timezone.utc)
    assert schedule.cron_next("0 0 29 2 *", IST_NOW).astimezone(schedule.IST).date().isoformat() == "2028-02-29"
    for bad in ("* * *", "61 * * * *", "* * * * 9", "*/0 * * * *"):
        with pytest.raises(ValueError):
            schedule.parse_cron(bad)
    start, end = schedule.period_for("previous_day", IST_NOW)
    assert (start.astimezone(schedule.IST).isoformat(), end - start) == \
        ("2026-12-05T00:00:00+05:30", timedelta(days=1))
    assert delivery.render_name("{name}/{date}..{ext}", name="a b", date="2026", ext="pdf") == "a-b-2026..pdf"
    with pytest.raises(delivery.DeliveryError):
        delivery.render_name("{nope}.{ext}", ext="pdf")


def test_local_delivery_stays_inside_the_allowed_roots(run, dirs):
    root = dirs / "exports"
    t = SimpleNamespace(kind="local", path=str(root / "daily"), enabled=True)
    where = run(delivery.deliver(None, t, "a.pdf", b"%PDF-1"))
    assert open(where, "rb").read() == b"%PDF-1" and oct(os.stat(where).st_mode)[-3:] == "640"
    for bad in ("/etc", str(root / ".." / "elsewhere"), "relative/path"):
        with pytest.raises(delivery.DeliveryError):
            run(delivery.deliver(None, SimpleNamespace(kind="local", path=bad, enabled=True), "x", b""))
    (dirs / "outside").mkdir()
    os.symlink(dirs / "outside", root / "link")
    with pytest.raises(delivery.DeliveryError):
        run(delivery.deliver(None, SimpleNamespace(kind="local", path=str(root / "link" / "sub"),
                                                   enabled=True), "x", b""))
    assert not (dirs / "outside" / "sub").exists()
    with pytest.raises(delivery.DeliveryError):
        run(delivery.deliver(None, SimpleNamespace(kind="email", enabled=True), "x", b""))


def test_targets_and_schedules_api(run, people, dirs):
    st, kinds = call(run, people.auditor, "GET", "/report-targets/kinds")
    assert {k["key"]: k["available"] for k in kinds["kinds"]} == \
        {"local": True, "share": True, "sftp": True, "email": False}
    assert call(run, people.op, "GET", "/report-targets")[0] == 403
    assert call(run, people.auditor, "POST", "/report-targets",
                {"name": "x", "kind": "local", "path": str(dirs / "exports")})[0] == 403
    assert call(run, people.admin, "POST", "/report-targets", {"name": "mail", "kind": "email"})[0] == 422
    assert call(run, people.admin, "POST", "/report-targets",
                {"name": "etc", "kind": "local", "path": "/etc"})[0] == 422
    assert call(run, people.admin, "POST", "/report-targets",
                {"name": "s", "kind": "sftp", "host": "files.example", "path": "/in"})[0] == 422
    st, t = call(run, people.admin, "POST", "/report-targets",
                 {"name": "Daily folder", "kind": "local", "path": str(dirs / "exports" / "daily")})
    assert st == 201
    st, res = call(run, people.admin, "POST", f"/report-targets/{t['id']}/test")
    assert res["ok"] and not os.listdir(dirs / "exports" / "daily")

    body = {"name": "Daily summary", "kind": "daily_summary", "fmt": "xlsx", "frequency": "daily",
            "time_of_day": "06:30", "period": "previous_day", "target_id": t["id"],
            "retention_count": 1}
    assert call(run, people.admin, "POST", "/report-schedules",
                {**body, "frequency": "cron", "cron": "bad"})[0] == 422
    assert call(run, people.admin, "POST", "/report-schedules",
                {**body, "frequency": "weekly"})[0] == 422
    assert call(run, people.admin, "POST", "/report-schedules",
                {**body, "sections": ["findings"]})[0] == 422
    assert call(run, people.admin, "POST", "/report-schedules",
                {**body, "filename_template": "{name}.pdf"})[0] == 422
    assert call(run, people.admin, "POST", "/report-schedules", {**body, "kind": "device"})[0] == 422
    st, s = call(run, people.admin, "POST", "/report-schedules", body)
    assert st == 201 and s["next_run_at"]
    st, p = call(run, people.auditor, "POST", "/report-schedules/preview", {**body, "frequency": "cron",
                                                                           "cron": "0 6 * * 1"})
    assert len(p["next_runs"]) == 5
    assert call(run, people.admin, "DELETE", f"/report-targets/{t['id']}")[0] == 409

    async def acts():
        async with AsyncSessionLocal() as db:
            return [e.action for e in (await db.execute(select(AuditEvent).where(
                AuditEvent.action.like("report_%") | AuditEvent.action.like("delivery_%"))
                .order_by(AuditEvent.seq))).scalars()]
    assert run(acts()) == ["delivery_target.create", "report_target.test", "report_schedule.create"]


def _seed(run):
    async def go():
        async with AsyncSessionLocal() as db:
            a = Device(ip_address="10.90.0.1", hostname="core", status="up", model="WS-C3750X-48P-S")
            b = Device(ip_address="10.90.0.2", hostname="edge", status="down", is_critical=True)
            db.add_all([a, b, LifecycleRecord(product_id="WS-C3750X", match_type="prefix",
                                              last_day_of_support=datetime(2021, 10, 31).date())])
            await db.flush()
            start, _ = schedule.period_for("previous_day", IST_NOW)
            db.add(ActiveAlert(device_id=b.id, message="Device unreachable", severity="critical",
                               triggered_at=start + timedelta(hours=2),
                               first_seen_at=start + timedelta(hours=2)))
            db.add(ActiveAlert(device_id=a.id, message="noise", severity="major", suppressed_by="rule:1",
                               triggered_at=start + timedelta(hours=3),
                               first_seen_at=start + timedelta(hours=3)))
            for h in range(3):
                db.add(Metric(timestamp=start + timedelta(hours=h), device_id=a.id,
                              metric_name="cpu_utilization", metric_value=40 + 10 * h))
            await db.commit()
    run(go())


def test_scheduled_daily_summary_is_generated_delivered_and_pruned(run, people, dirs):
    _seed(run)

    async def mk():
        async with AsyncSessionLocal() as db:
            from app.models.report_schedule import DeliveryTarget
            t = DeliveryTarget(name="folder", kind="share", path=str(dirs / "share" / "noc"))
            db.add(t)
            await db.flush()
            s = ReportSchedule(name="Daily summary", kind="daily_summary", fmt="xlsx", frequency="daily",
                               time_of_day="06:00", period="previous_day", target_id=t.id,
                               filename_template="{name}-{date}-{ref}.{ext}", retention_count=1,
                               next_run_at=IST_NOW - timedelta(minutes=1))
            db.add(s)
            await db.commit()
            return s.id
    sid = run(mk())
    r = run(schedule.run_due(now=IST_NOW))
    assert r == {"due": 1, "ran": 1, "failed": 0}

    async def state():
        async with AsyncSessionLocal() as db:
            s = await db.get(ReportSchedule, sid)
            rep = await db.get(Report, s.last_report_id)
            dels = (await db.execute(select(ReportDelivery).order_by(ReportDelivery.id))).scalars().all()
            return s, rep, dels
    s, rep, dels = run(state())
    assert s.last_status == "ok" and s.next_run_at > IST_NOW and rep.status == "ready"
    assert rep.kind == "daily_summary" and rep.requested_by == "schedule:Daily summary"
    assert rep.title == "Daily summary — 06 Dec 2026"
    name = os.path.basename(dels[0].path)
    assert name == f"daily-summary-2026-12-06-R{rep.id:06d}.xlsx"

    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(open(dels[0].path, "rb").read()))
    over = {r[0].value: r[1].value for r in wb["At a glance"].iter_rows(min_row=2)}
    assert over["alarms_raised"] == 1 and over["down"] == 1 and over["past_end_of_support"] == 1
    util = [[c.value for c in r] for r in wb["Utilisation"].iter_rows(min_row=2)]
    assert util[0][:2] == ["cpu", "core"] and util[0][3] == 50.0
    assert [r[0].value for r in wb["Alarms"].iter_rows(min_row=2)][0] == "critical"

    # Second run: retention keeps one file, removes the first.
    run(schedule.run_schedule(sid, now=IST_NOW + timedelta(days=1), trigger="manual"))
    s, rep2, dels = run(state())
    assert [d.status for d in dels] == ["removed", "delivered"]
    assert not os.path.exists(dels[0].path) and os.path.exists(dels[1].path)
    assert os.listdir(dirs / "share" / "noc") == [os.path.basename(dels[1].path)]

    async def acts():
        async with AsyncSessionLocal() as db:
            return [(e.action, e.actor_type, (e.detail or {}).get("status")) for e in (await db.execute(
                select(AuditEvent).where(AuditEvent.action == "report_schedule.run")
                .order_by(AuditEvent.seq))).scalars()]
    assert run(acts()) == [("report_schedule.run", "system", "ok")] * 2


def test_pdf_daily_summary_and_failed_delivery_is_recorded(run, people, dirs):
    _seed(run)

    async def mk():
        async with AsyncSessionLocal() as db:
            from app.models.report_schedule import DeliveryTarget
            t = DeliveryTarget(name="gone", kind="local", path=str(dirs / "exports" / "x"), enabled=False)
            db.add(t)
            await db.flush()
            s = ReportSchedule(name="Weekly pdf", kind="daily_summary", fmt="pdf", frequency="weekly",
                               weekday=0, period="previous_week", target_id=t.id)
            db.add(s)
            await db.commit()
            return s.id
    sid = run(mk())
    r = run(schedule.run_schedule(sid, now=IST_NOW))
    assert r["status"] == "partial" and "disabled" in r["error"]

    async def rep():
        async with AsyncSessionLocal() as db:
            s = await db.get(ReportSchedule, sid)
            return await db.get(Report, s.last_report_id)
    report = run(rep())
    assert report.status == "ready"
    assert (dirs / report.file_path).read_bytes().startswith(b"%PDF")
