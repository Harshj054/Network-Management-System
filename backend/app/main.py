import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from app import audit
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password, encrypt_value
from app.models.user import User
from app.models.credential import Credential
from app.models.alert_rule import AlertRule
from app.models.device import Device
from app.api.routes.health import router as health_router
from app.api.routes.auth import router as auth_router
from app.api.routes.devices import router as devices_router
from app.api.routes.diagnostics import router as diagnostics_router
from app.api.routes.credentials import router as credentials_router
from app.api.routes.discovery import router as discovery_router
from app.api.routes.topology import router as topology_router
from app.api.routes.topology_map import router as topology_map_router
from app.api.routes.metrics import router as metrics_router
from app.api.routes.metrics_summary import router as metrics_summary_router
from app.api.routes.thresholds import router as thresholds_router
from app.api.routes.maintenance import router as maintenance_router
from app.api.routes.sla import router as sla_router
from app.api.routes.links import router as links_router
from app.api.routes.rules import router as rules_router
from app.api.routes.baselines import router as baselines_router
from app.api.routes.events import router as events_router
from app.api.routes.workflow import router as workflow_router
from app.api.routes.notifications import router as notifications_router
from app.api.routes.custom_fields import router as custom_fields_router
from app.api.routes.services import router as services_router
from app.api.routes.map_builder import router as map_builder_router
from app.api.routes.geo import router as geo_router, tiles_router as geo_tiles_router
from app.api.routes.panel import router as panel_router
from app.api.routes.telemetry import router as telemetry_router
from app.api.routes.lifecycle import router as lifecycle_router
from app.api.routes.report_schedules import router as report_schedules_router
from app.api.routes.virt import router as virt_router, device_router as virt_device_router
from app.api.routes.dashboards import router as dashboards_router
from app.api.routes.pollers import router as pollers_router, collect_router
from app.api.routes.ot import router as ot_router
from app.api.routes.ws import router as ws_router
from app.api.routes.ws_ssh import router as ws_ssh_router
from app.api.routes.dashboard import router as dashboard_router
from app.api.routes.poller import router as poller_router
from app.api.routes.alerts import router as alerts_router
from app.api.routes.syslogs import router as syslogs_router
from app.api.routes.snmp import router as snmp_router
from app.api.routes.agent_scripts import router as agent_scripts_router
from app.api.routes.audit import router as audit_router
from app.api.routes.device_audit import router as device_audit_router
from app.api.routes.compliance import router as compliance_router
from app.api.routes.reports import router as reports_router
from app.api.routes.subnet_groups import router as subnet_groups_router
from app.api.routes.users import router as users_router
from app.api.routes.polling import router as polling_router


async def _seed_audit_genesis(session):
    """Record, once, that the trail begins here.

    Everything in the database predates the audit. Rather than invent events
    for it -- which would be a fabricated trail, the one thing this feature
    cannot do -- a single event states the start date and what already
    existed. An auditor reading backwards hits this row and knows that the
    absence of earlier events is a known boundary, not a gap.
    """
    from sqlalchemy import func

    from app.models.audit_event import AuditEvent

    existing = await session.execute(select(func.count()).select_from(AuditEvent))
    if existing.scalar_one():
        return

    counts = {}
    for label, model in (("devices", Device), ("credentials", Credential),
                         ("users", User), ("alert_rules", AlertRule)):
        counts[label] = (
            await session.execute(select(func.count()).select_from(model))
        ).scalar_one()

    await audit.record(
        session, "audit.trail.initialised",
        actor=audit.system_actor(),
        detail={
            "note": "The audit trail starts at this event. Changes made before "
                    "it were not recorded and cannot be reconstructed.",
            "pre_existing": counts,
        },
    )


# run-backend-v2.sh respins uvicorn three seconds after it exits. A process
# that starts, serves, and dies in a loop would therefore write a start event
# every few seconds -- into a table that is append-only by design and kept
# indefinitely by policy, so the rows could never be cleaned up afterwards.
# Collapsing repeats inside this window still makes a crash loop obvious
# (twelve start events an hour is not a healthy service) without letting it
# fill the trail.
SERVICE_START_QUIET_SECONDS = 300


async def _record_service_start(session, version: str) -> None:
    """Record that the service came up, so gaps in the trail are explainable.

    Without this, the hole left by the 2026-10-09 07:01 kernel-update reboot
    -- eight minutes with no API, no collection and no events -- is
    indistinguishable from eight minutes in which nothing happened, or from
    eight minutes somebody removed. An auditor asks about unexplained blind
    spots in a monitoring record, and "the service was not running" is a far
    better answer than silence.
    """
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import desc

    from app.models.audit_event import AuditEvent

    component = audit.context.COMPONENT
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=SERVICE_START_QUIET_SECONDS)
    recent = await session.execute(
        select(AuditEvent.seq)
        .where(AuditEvent.action == "service.start")
        .where(AuditEvent.object_label == component)
        .where(AuditEvent.occurred_at >= cutoff)
        .order_by(desc(AuditEvent.seq))
        .limit(1)
    )
    if recent.scalar_one_or_none() is not None:
        return

    await audit.record(
        session, "service.start",
        actor=audit.system_actor(),
        object_type="service", object_label=component,
        detail={
            "component": component,
            "version": version,
            "note": "Events stop while the service is down, so a gap in the "
                    "trail before this event is explained by it.",
            "repeat_suppression_seconds": SERVICE_START_QUIET_SECONDS,
        },
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Registers the flush listeners that capture ORM changes. Before this
    # call, changes commit unaudited -- so it happens before anything else
    # in startup touches the database.
    audit.install()

    async with AsyncSessionLocal() as session:
        # First boot only: create the initial administrator when no account
        # exists at all. Checking for any user, not for the name "admin",
        # means a renamed or deleted admin is not silently recreated with
        # the default password on the next restart.
        result = await session.execute(select(User.id).limit(1))
        if result.scalar_one_or_none() is None:
            session.add(User(
                username=settings.INITIAL_ADMIN_USERNAME,
                hashed_password=hash_password(settings.INITIAL_ADMIN_PASSWORD),
                role="admin",
                is_active=True,
            ))
            logging.getLogger("nms").warning(
                "First boot: created administrator %r. Change its password after signing in.",
                settings.INITIAL_ADMIN_USERNAME,
            )

        # Seed default SNMP credential
        result = await session.execute(select(Credential).where(Credential.name == "SNMP-Public"))
        if result.scalar_one_or_none() is None:
            session.add(Credential(name="SNMP-Public", type="snmp_v2c", community_string=encrypt_value("public")))

        # Seed default alert rules
        result = await session.execute(select(AlertRule))
        if not result.scalars().first():
            for metric, op, threshold, sev in [
                ("cpu_utilization", ">", 90, "critical"),
                ("cpu_utilization", ">", 75, "warning"),
                ("memory_utilization", ">", 85, "critical"),
                ("memory_utilization", ">", 70, "warning"),
                ("syslog_severity", "<=", 3, "critical"),
            ]:
                session.add(AlertRule(metric_name=metric, operator=op, threshold=threshold, severity=sev))

        await session.commit()

        await _seed_audit_genesis(session)

        await _record_service_start(session, app.version)
        await session.commit()
    yield


app = FastAPI(title="NetOrbit API", version="0.5.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(devices_router, prefix="/api")
app.include_router(diagnostics_router, prefix="/api")
app.include_router(credentials_router, prefix="/api")
app.include_router(discovery_router, prefix="/api")
app.include_router(topology_router, prefix="/api")
app.include_router(topology_map_router, prefix="/api")
app.include_router(metrics_router, prefix="/api")
app.include_router(metrics_summary_router, prefix="/api")
app.include_router(ws_router, prefix="/api")
app.include_router(ws_ssh_router, prefix="/api")
app.include_router(poller_router, prefix="/api")
app.include_router(dashboard_router, prefix="/api")
app.include_router(alerts_router, prefix="/api")
app.include_router(syslogs_router, prefix="/api")
app.include_router(agent_scripts_router, prefix="/api")
app.include_router(audit_router, prefix="/api")
app.include_router(device_audit_router, prefix="/api")
app.include_router(compliance_router, prefix="/api")
app.include_router(reports_router, prefix="/api")
app.include_router(subnet_groups_router, prefix="/api")
app.include_router(users_router, prefix="/api")
app.include_router(polling_router, prefix="/api")
app.include_router(thresholds_router, prefix="/api")
app.include_router(maintenance_router, prefix="/api")
app.include_router(sla_router, prefix="/api")
app.include_router(links_router, prefix="/api")
app.include_router(rules_router, prefix="/api")
app.include_router(baselines_router, prefix="/api")
app.include_router(events_router, prefix="/api")
app.include_router(workflow_router, prefix="/api")
app.include_router(notifications_router, prefix="/api")
app.include_router(custom_fields_router, prefix="/api")
app.include_router(services_router, prefix="/api")
app.include_router(map_builder_router, prefix="/api")
app.include_router(geo_router, prefix="/api")
app.include_router(geo_tiles_router, prefix="/api")
app.include_router(panel_router, prefix="/api")
app.include_router(telemetry_router, prefix="/api")
app.include_router(lifecycle_router, prefix="/api")
app.include_router(report_schedules_router, prefix="/api")
app.include_router(virt_router, prefix="/api")
app.include_router(virt_device_router, prefix="/api")
app.include_router(dashboards_router, prefix="/api")
app.include_router(pollers_router, prefix="/api")
app.include_router(collect_router, prefix="/api")
app.include_router(ot_router, prefix="/api")
# Versioned prefix, so the MIB browser's endpoint is /api/v1/snmp/get
app.include_router(snmp_router, prefix="/api/v1")
