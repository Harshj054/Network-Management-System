"""Test harness for the audit trail.

Runs against a real PostgreSQL database, not SQLite or a mock. Everything
worth testing here is PostgreSQL behaviour: the advisory lock that stops the
chain forking, the BEFORE UPDATE/DELETE trigger, the TRUNCATE guard, JSONB
round-tripping without changing the hash. A fake database would pass tests
that the real one fails.

    createdb nms_audit_test && alembic upgrade head   # see tests/README.md
    ./venv/bin/python -m pytest tests -q

Sync test functions driving a single shared event loop, rather than
pytest-asyncio: the async engine's connection pool is bound to the loop that
created it, so a per-test `asyncio.run` would hand each test a pool full of
connections belonging to a closed loop. One loop for the session also keeps
this suite free of a new dependency.
"""
import asyncio
import base64
import os
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

TEST_DB = os.environ.get(
    "AUDIT_TEST_DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/nms_audit_test",
)

# Set before app.core.config is imported: Settings() is built at import time.
os.environ["DATABASE_URL"] = TEST_DB
os.environ.setdefault("SECRET_KEY", "test-only-secret-key")
os.environ.setdefault(
    "FERNET_KEY", base64.urlsafe_b64encode(b"0" * 32).decode()
)
os.environ.setdefault("NMS_COMPONENT", "pytest")

from app import audit  # noqa: E402
from app.core.database import AsyncSessionLocal, engine  # noqa: E402
from app.models.audit_event import AuditEvent  # noqa: E402

audit.install()


def pytest_configure(config):
    if "nms_audit_test" not in TEST_DB:
        raise pytest.UsageError(
            f"Refusing to run: DATABASE_URL does not look like a test database "
            f"({TEST_DB}). These tests disable the audit immutability trigger "
            f"and truncate audit_events."
        )


@pytest.fixture(scope="session")
def loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.run_until_complete(engine.dispose())
    loop.close()


@pytest.fixture(scope="session")
def run(loop):
    """Drive a coroutine to completion on the shared loop."""
    return loop.run_until_complete


@pytest.fixture(autouse=True)
def clean(run):
    """Empty the audited tables between tests.

    Has to disable the immutability trigger to do it, which is the point: the
    only way to clear this table is an action the application has no path to
    and which requires table ownership. If this fixture ever stops needing
    the ALTER, the protection has been lost.
    """
    async def _wipe():
        from sqlalchemy import text
        async with engine.begin() as conn:
            await conn.execute(
                text("ALTER TABLE audit_events DISABLE TRIGGER USER")
            )
            await conn.execute(text("TRUNCATE audit_events RESTART IDENTITY"))
            await conn.execute(
                text("ALTER TABLE audit_events ENABLE TRIGGER USER")
            )
            # compliance_findings before compliance_waivers: the foreign
            # key between them is RESTRICT, which is the point -- a waiver
            # cannot be deleted while a finding cites it.
            tables: list[str] = []
            for table in ("compliance_findings", "compliance_runs",
                          "compliance_waivers",
                          "polling_policies", "polling_profile_windows",
                          "polling_profiles",
                          "maintenance_occurrences", "maintenance_windows",
                          "sla_status", "sla_performance_targets", "sla_definitions",
                          "link_group_members", "link_groups", "interface_state_changes",
                          "device_state_changes", "poller_runs",
                          "rule_states", "rules", "metric_baselines", "baseline_profiles",
                          "events", "classification_rules", "event_sources",
                          "notification_inbox", "notification_log",
                          "notification_policies", "notification_channels",
                          "notification_preferences", "syslog_saved_filters",
                          "alarm_activity", "stakeholder_rules", "assignment_rules",
                          "team_members", "teams", "deadline_policies",
                          "threshold_bindings", "threshold_levels",
                          "threshold_profiles", "suppression_rules", "alarm_settings",
                          "device_credentials", "active_alerts", "alert_rules",
                          "installed_software", "metrics",
                          "metric_rollups_5m", "metric_rollups_1h",
                          "metric_rollups_1d", "metric_rollup_state",
                          "topology_map_shapes", "map_assets",
                          "topology_map_edges", "topology_map_nodes",
                          "topology_maps", "topology_links",
                          "device_services", "mac_forwarding_entries", "subnets",
                          "custom_field_definitions", "site_links", "sites",
                          "topology_settings",
                          "report_deliveries", "report_schedules", "delivery_targets",
                          "ot_stream_gaps", "collect_batches", "poller_assignments",
                          "poller_nodes",
                          "kpi_definitions", "dashboard_widgets", "dashboards",
                          "virt_vms", "virt_hosts", "virt_clusters", "virt_connections",
                          "lifecycle_records", "hardware_components", "cbqos_objects",
                          "qos_probes",
                          "devices", "credentials", "users"):
                tables.append(table)
            # One statement: TRUNCATE commits each table's files separately,
            # and ninety of them one at a time made every test pay seconds.
            await conn.execute(text(f"TRUNCATE {', '.join(tables)} CASCADE"))
            # The topology settings singleton the Phase 6 migration seeds.
            await conn.execute(text("INSERT INTO topology_settings (id) VALUES (1)"))
            # The default deadline policies the migration seeds (Task 4.4).
            from app.alarms.workflow import DEFAULT_DEADLINES
            for (sev, imp), (resp, res) in DEFAULT_DEADLINES.items():
                await conn.execute(text(
                    "INSERT INTO deadline_policies (severity, impact, response_minutes, "
                    "resolution_minutes) VALUES (:s, :i, :a, :b)"),
                    {"s": sev, "i": imp, "a": resp, "b": res})

    run(_wipe())
    # The alarm pipeline caches settings and rules per process, and keeps
    # holds and flood counters in memory when there is no Redis: a fresh
    # one per test.
    from app.alarms.pipeline import set_pipeline
    set_pipeline(None)
    # Maintenance windows (K3) are cached per process; never the host's Redis.
    from app.maintenance import service as maint
    maint.CACHE = maint.Cache()
    maint.CACHE._redis = False
    yield


@pytest.fixture(autouse=True)
def isolated_anchors(tmp_path, monkeypatch):
    """Point the anchor log at a temporary directory for every test.

    Without this the suite reads backend/audit_anchors from the host, so a
    real anchor recorded against the production chain makes check_anchors()
    report a mismatch inside the test database -- and AUDIT-01 then fails
    for reasons that have nothing to do with the test. Found exactly that
    way. Tests must not read production state.
    """
    from app.audit import anchor
    monkeypatch.setattr(anchor, "ANCHOR_DIR", tmp_path / "anchors")
    yield


@pytest.fixture
def session(run):
    """A fresh AsyncSession, closed afterwards."""
    sessions = []

    def _make():
        s = AsyncSessionLocal()
        sessions.append(s)
        return s

    yield _make
    for s in sessions:
        run(s.close())


@pytest.fixture
def events(run):
    """Read the trail back, oldest first."""
    from sqlalchemy import select

    def _read():
        async def _q():
            async with AsyncSessionLocal() as s:
                rows = await s.execute(
                    select(AuditEvent).order_by(AuditEvent.seq)
                )
                return rows.scalars().all()

        return run(_q())

    return _read


@pytest.fixture
def as_user():
    """Bind an authenticated actor for the duration of a with-block."""
    def _ctx(name="alice", user_id=7, ip="10.1.2.3"):
        return audit.use_actor(
            audit.AuditActor(
                type=audit.ACTOR_USER, id=user_id, name=name,
                source_ip=ip, user_agent="pytest",
            )
        )

    return _ctx
