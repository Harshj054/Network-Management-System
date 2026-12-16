from app.models.user import User
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.models.topology_link import TopologyLink
from app.models.topology_map import (
    MapAsset, TopologyMap, TopologyMapEdge, TopologyMapNode, TopologyMapShape,
)
from app.models.discovery import (
    CustomFieldDefinition, DeviceService, MacForwardingEntry, Subnet, TopologySettings,
)
from app.models.geo import Site, SiteLink
from app.models.metric import Metric
from app.models.alert_rule import AlertRule
from app.models.active_alert import ActiveAlert
from app.models.syslog import Syslog, SyslogSavedFilter
from app.models.installed_software import InstalledSoftware
from app.models.availability import DeviceStateChange, PollerRun
from app.models.compliance import ComplianceRun, ComplianceFinding, ComplianceWaiver
# Imported explicitly, though app.audit.recorder below also pulls it in:
# migrations/env.py filters autogenerate to tables present in
# Base.metadata, so a model registered only as a side effect of another
# import is one refactor away from being proposed for deletion.
from app.models.audit_event import AuditEvent
from app.models.report import Report
from app.models.subnet_group import (
    SubnetGroup, SubnetGroupEntry, SubnetBranch, SubnetBranchDevice, SubnetGroupUser,
)
from app.models.polling import PollingPolicy, PollingProfile, PollingProfileWindow
from app.models.threshold import ThresholdBinding, ThresholdLevel, ThresholdProfile
from app.models.alarm import AlarmSettings, SuppressionRule
from app.models.maintenance import MaintenanceOccurrence, MaintenanceWindow
from app.models.rule_engine import Rule, RuleState
from app.models.baseline import BaselineProfile, MetricBaseline
from app.models.event import ClassificationRule, Event, EventSource
from app.models.workflow import (
    AlarmActivity, AssignmentRule, DeadlinePolicy, StakeholderRule, Team, TeamMember,
)
from app.models.notification import (
    NotificationChannel, NotificationInbox, NotificationLog, NotificationPolicy,
    NotificationPreference,
)
from app.models.sla import (
    InterfaceStateChange, LinkGroup, LinkGroupMember, SlaDefinition, SlaPerformanceTarget,
    SlaStatus,
)
from app.models.telemetry import CbqosObject, HardwareComponent, LifecycleRecord, QosProbe
from app.models.virt import Cluster, HypervisorHost, VirtConnection, VirtualMachine
from app.models.dashboards import Dashboard, DashboardWidget, KpiDefinition
from app.models.report_schedule import DeliveryTarget, ReportDelivery, ReportSchedule
from app.models.poller_node import CollectBatch, OtStreamGap, PollerAssignment, PollerNode
from app.models.metric_rollup import (
    MetricRollup1d, MetricRollup1h, MetricRollup5m, MetricRollupState,
)

__all__ = [
    "User", "Credential", "Device", "device_credentials",
    "TopologyLink", "TopologyMap", "TopologyMapNode", "TopologyMapEdge", "Metric", "AlertRule", "ActiveAlert", "Syslog",
    "InstalledSoftware", "DeviceStateChange", "PollerRun",
    "ComplianceRun", "ComplianceFinding", "ComplianceWaiver", "AuditEvent", "Report",
    "SubnetGroup", "SubnetGroupEntry", "SubnetBranch", "SubnetBranchDevice", "SubnetGroupUser",
    "PollingPolicy", "PollingProfile", "PollingProfileWindow",
    "MetricRollup5m", "MetricRollup1h", "MetricRollup1d", "MetricRollupState",
    "ThresholdProfile", "ThresholdLevel", "ThresholdBinding", "AlarmSettings", "SuppressionRule",
    "MaintenanceWindow", "MaintenanceOccurrence",
    "SlaDefinition", "SlaPerformanceTarget", "SlaStatus",
    "InterfaceStateChange", "LinkGroup", "LinkGroupMember",
    "Rule", "RuleState", "BaselineProfile", "MetricBaseline",
    "EventSource", "ClassificationRule", "Event",
    "Team", "TeamMember", "AssignmentRule", "DeadlinePolicy", "StakeholderRule", "AlarmActivity",
    "NotificationChannel", "NotificationPolicy", "NotificationLog", "NotificationInbox",
    "NotificationPreference", "SyslogSavedFilter",
    "TopologyMapShape", "MapAsset", "CustomFieldDefinition", "DeviceService",
    "MacForwardingEntry", "Subnet", "TopologySettings", "Site", "SiteLink",
    "QosProbe", "CbqosObject", "HardwareComponent", "LifecycleRecord",
    "VirtConnection", "Cluster", "HypervisorHost", "VirtualMachine",
    "Dashboard", "DashboardWidget", "KpiDefinition",
    "DeliveryTarget", "ReportSchedule", "ReportDelivery",
    "PollerNode", "PollerAssignment", "CollectBatch", "OtStreamGap",
]


# ── audit capture ──────────────────────────────────────────────────────────
#
# Installed here, as an import-time side effect, rather than in each entry
# point. That is a deliberate trade of purity for a property the feature
# cannot do without: a process that opens sessions and writes audited rows
# without these listeners registered commits changes with no trail, and
# nothing about that failure is visible -- not in logs, not in tests, not in
# the UI. There are four entry points today (app.main, poller_worker,
# discovery_worker, syslog_receiver) and the fifth will be written by
# someone who has never read this file.
#
# Importing any model reaches here, because Python imports a package before
# its submodules, so `from app.models.device import Device` is enough. The
# import below is at the bottom and deferred for that reason: app.audit
# imports app.models.audit_event, which is already in sys.modules by the
# time this line runs. install() is idempotent, so the explicit call in
# app.main's lifespan stays as documentation.
from app.audit.recorder import install as _install_audit  # noqa: E402

_install_audit()
