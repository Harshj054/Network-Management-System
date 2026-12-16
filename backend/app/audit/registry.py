"""Which ORM classes are audited, and how.

Deliberately narrow. The boundary from the design plan is: a human or an
operator-triggered job changed something, or a secret was used. Metric is
absent and must stay absent -- the poller writes thousands of samples per
cycle through a Core `insert(Metric)` that never reaches the ORM flush
listener anyway, and chaining them would serialise the poller behind the
audit advisory lock.
"""
from app.audit.redaction import ModelAudit
from app.models.active_alert import ActiveAlert
from app.models.alarm import AlarmSettings, SuppressionRule
from app.models.alert_rule import AlertRule
from app.models.credential import Credential
from app.models.device import Device
from app.models.maintenance import MaintenanceWindow
from app.models.sla import LinkGroup, LinkGroupMember, SlaDefinition, SlaPerformanceTarget
from app.models.baseline import BaselineProfile
from app.models.event import ClassificationRule, EventSource
from app.models.notification import (
    NotificationChannel, NotificationPolicy, NotificationPreference,
)
from app.models.rule_engine import Rule
from app.models.syslog import SyslogSavedFilter
from app.models.discovery import CustomFieldDefinition, Subnet, TopologySettings
from app.models.geo import Site, SiteLink
from app.models.telemetry import LifecycleRecord
from app.models.virt import VirtConnection
from app.models.dashboards import Dashboard, DashboardWidget, KpiDefinition
from app.models.report_schedule import DeliveryTarget, ReportSchedule
from app.models.poller_node import PollerAssignment, PollerNode
from app.models.topology_map import MapAsset, TopologyMap, TopologyMapShape
from app.models.workflow import (
    AssignmentRule, DeadlinePolicy, StakeholderRule, Team, TeamMember,
)
from app.models.polling import PollingPolicy, PollingProfile, PollingProfileWindow
from app.models.subnet_group import SubnetBranch, SubnetGroup, SubnetGroupEntry
from app.models.threshold import ThresholdBinding, ThresholdLevel, ThresholdProfile
from app.models.user import User

AUDITED: dict[type, ModelAudit] = {
    Device: ModelAudit(
        object_type="device",
        # `status` and `snmp_status` are absent on purpose. They are
        # poller-owned telemetry, rewritten for all ~1000 devices on every
        # 30-second cycle (poller_worker.py:556-560), and nobody changes them
        # by hand. Auditing them would add thousands of rows a day that no
        # human caused and bury the handful that someone did -- the failure
        # mode that makes audit logs go unread. Availability history lives in
        # metrics and active_alerts, which is where the compliance checks
        # read it from.
        fields=(
            "ip_address", "hostname", "display_name", "vendor", "model",
            "location", "os_info", "device_type", "is_critical", "is_hidden",
            "parent_device_id", "site_id", "latitude", "longitude", "serial_number", "zone",
        ),
        label_fields=("display_name", "hostname", "ip_address"),
        # PUT /devices/{id} replaces the whole credential list, so an SNMP
        # profile can be detached as a side effect of attaching an SSH one.
        # That is exactly the change an operator later swears they did not
        # make, so the membership delta is recorded.
        collection_fields=("credentials",),
    ),
    Credential: ModelAudit(
        object_type="credential",
        fields=("name", "type", "username", "security_level", "auth_protocol",
                "priv_protocol", "context_name"),
        secret_fields=("password", "community_string", "priv_password"),
        label_fields=("name",),
    ),
    AlertRule: ModelAudit(
        object_type="alert_rule",
        fields=("metric_name", "operator", "threshold", "severity"),
        label_fields=("metric_name",),
    ),
    ActiveAlert: ModelAudit(
        object_type="alert",
        fields=("device_id", "alert_rule_id", "severity", "message",
                "triggered_at", "resolved_at", "state", "suppressed_by", "cleared_reason",
                "acknowledged_at", "acknowledged_by",
                # Workflow (Task 4.4): who owns it, how urgent, by when.
                "impact", "assignee_team_id", "assignee_user_id", "due_at"),
        label_fields=("message",),
        # No "create": the poller raising an alert is telemetry, not an
        # attributable action -- it is already stored in active_alerts.
        operations=frozenset({"update", "delete"}),
        # Human actors only. Acknowledging an alert is an act; the poller
        # stamping resolved_at because the condition cleared is not, and it
        # happens on its own schedule across the whole estate. Observed in
        # production as "alert.update by system:poller", which reads exactly
        # like somebody changed the alert -- worse than noise, because it is
        # misleading noise. An operator's acknowledgement still lands here,
        # because that request carries a user actor.
        actor_types=frozenset({"user"}),
    ),
    User: ModelAudit(
        object_type="user",
        fields=("username", "role", "is_active", "must_change_password", "device_scope"),
        secret_fields=("hashed_password",),
        label_fields=("username",),
    ),
    SubnetGroup: ModelAudit(
        object_type="subnet_group",
        fields=("name", "description"),
        secret_fields=("default_password_hash",),
        label_fields=("name",),
    ),
    SubnetGroupEntry: ModelAudit(
        object_type="subnet_group_entry",
        fields=("group_id", "kind", "value", "device_id", "exclude"),
        label_fields=("value", "kind"),
    ),
    SubnetBranch: ModelAudit(
        object_type="subnet_branch",
        fields=("name", "group_id", "parent_id"),
        label_fields=("name",),
    ),
    # Polling settings (RFP #18, #19). Who made the uplink poll every 30 s,
    # or switched a port off, is exactly the question asked after a gap in
    # the graphs. The poller only reads these tables, so every event here
    # is a person's change.
    PollingProfile: ModelAudit(
        object_type="polling_profile",
        fields=("name", "description", "timezone", "default_interval_seconds"),
        label_fields=("name",),
    ),
    PollingProfileWindow: ModelAudit(
        object_type="polling_profile_window",
        fields=("profile_id", "name", "days", "start_local", "end_local",
                "interval_seconds", "position"),
        label_fields=("name",),
    ),
    PollingPolicy: ModelAudit(
        object_type="polling_policy",
        fields=("scope_type", "scope_id", "component", "target",
                "interval_seconds", "profile_id", "enabled"),
        label_fields=("target", "component"),
    ),
    # Thresholds (Task 2.2). Who lowered the CPU limit on the core switch,
    # or silenced a port, is the question asked after a missed outage. The
    # engine only reads these; alarms it raises are telemetry, not here.
    ThresholdProfile: ModelAudit(
        object_type="threshold_profile",
        fields=("name", "metric_name", "polarity", "set_message", "reset_message", "enabled"),
        label_fields=("name",),
    ),
    ThresholdLevel: ModelAudit(
        object_type="threshold_level",
        fields=("profile_id", "severity", "set_value", "reset_value"),
        label_fields=("severity",),
    ),
    ThresholdBinding: ModelAudit(
        object_type="threshold_binding",
        fields=("profile_id", "scope_type", "scope_id", "target", "metric_name", "mode"),
        label_fields=("metric_name", "target"),
    ),
    # Alarm pipeline (Task 2.1). Hiding alarms is the most consequential
    # setting an administrator can change: every rule and setting is on the
    # record. The pipeline's own suppress, flood and correlation decisions
    # are not -- they are on each alarm row (`suppressed_by`).
    SuppressionRule: ModelAudit(
        object_type="suppression_rule",
        fields=("name", "enabled", "scope_type", "scope_id", "severities", "sources",
                "metric_names", "message_regex", "starts_at", "ends_at", "action", "comment"),
        label_fields=("name",),
    ),
    AlarmSettings: ModelAudit(
        object_type="alarm_settings",
        fields=("hold_raise_seconds_default", "hold_clear_seconds_default", "hold_overrides",
                "flood_device_limit", "flood_device_window_s", "flood_global_limit",
                "flood_global_window_s", "flood_quiet_s", "correlation_enabled",
                "correlation_grace_s"),
        label_fields=(),
    ),    # Maintenance windows (Task 3.1): hiding alarms and stopping the SLA
    # clock on purpose is exactly what an auditor asks about. The
    # occurrences are derived from these rows and are not audited.
    MaintenanceWindow: ModelAudit(
        object_type="maintenance_window",
        fields=("name", "description", "reason", "enabled", "scope_type", "scope_ids",
                "components", "suppress_polling", "suppress_alarms", "pause_sla",
                "starts_at", "duration_minutes", "recurrence", "interval", "weekdays",
                "month_day", "until_date", "occurrence_count", "timezone"),
        label_fields=("name",),
    ),
    # SLA targets (Task 3.2). SlaStatus is evaluator output and is not audited.
    SlaDefinition: ModelAudit(
        object_type="sla_definition",
        fields=("name", "description", "enabled", "scope_type", "scope_id", "period",
                "calendar", "business_days", "business_start", "business_end",
                "availability_target_pct", "warning_budget_pct", "alarms_enabled",
                "breach_severity"),
        label_fields=("name",),
    ),
    SlaPerformanceTarget: ModelAudit(
        object_type="sla_target",
        fields=("sla_id", "metric_name", "comparator", "target_value", "required_pct"),
        label_fields=("metric_name",),
    ),
    # Link groups (Task 3.3). Interface state history is telemetry, not audited.
    LinkGroup: ModelAudit(
        object_type="link_group",
        fields=("name", "site", "description", "enabled", "period", "combined_target_pct",
                "alarm_all_down", "down_severity"),
        label_fields=("name",),
    ),
    LinkGroupMember: ModelAudit(
        object_type="link_member",
        fields=("link_group_id", "device_id", "interface", "role", "position", "isp_name",
                "circuit_id", "target_pct"),
        label_fields=("interface",),
    ),
    # Rule engine (Task 4.1). RuleState is evaluator memory, not audited.
    Rule: ModelAudit(
        object_type="rule",
        fields=("name", "description", "enabled", "scope_type", "scope_id", "device_filter",
                "condition", "repeat_n", "repeat_m", "severity", "raise_message",
                "clear_message", "evaluate_every_s"),
        label_fields=("name",),
    ),
    # Sigma thresholds (Task 4.2). The cached metric_baselines are derived.
    BaselineProfile: ModelAudit(
        object_type="baseline_profile",
        fields=("name", "description", "enabled", "metric_name", "scope_type", "scope_id",
                "target_pattern", "method", "resolution", "lookback_days", "evaluate_every_s",
                "polarity", "sigma_set", "sigma_reset", "min_samples", "min_stddev",
                "severity"),
        label_fields=("name",),
    ),
    # Event sources and classification (Task 4.3). The poll bookkeeping
    # (last_polled_at, last_status, ...) is telemetry; the events themselves
    # are their own append-only record.
    EventSource: ModelAudit(
        object_type="event_source",
        fields=("name", "description", "enabled", "kind", "api_key_prefix", "url",
                "auth_type", "auth_username", "auth_header", "poll_interval_s", "items_path",
                "mapping", "default_category", "verify_tls"),
        secret_fields=("secret_encrypted", "api_key_hash"),
        label_fields=("name",),
    ),
    ClassificationRule: ModelAudit(
        object_type="classification_rule",
        fields=("name", "enabled", "priority", "source_id", "match_severities",
                "message_regex", "host_regex", "match_fields", "action", "set_severity",
                "set_category", "comment"),
        label_fields=("name",),
    ),
    # Alarm workflow (Task 4.4). AlarmActivity is the alarm's own timeline;
    # the human acts in it are audited through ActiveAlert and alarm.note.
    Team: ModelAudit(
        object_type="team",
        fields=("name", "description", "enabled"),
        label_fields=("name",),
    ),
    TeamMember: ModelAudit(
        object_type="team_member",
        fields=("team_id", "user_id", "role"),
        label_fields=("user_id",),
    ),
    AssignmentRule: ModelAudit(
        object_type="assignment_rule",
        fields=("name", "enabled", "priority", "scope_type", "scope_id", "severities",
                "sources", "categories", "team_id", "user_id", "set_impact"),
        label_fields=("name",),
    ),
    DeadlinePolicy: ModelAudit(
        object_type="deadline_policy",
        fields=("severity", "impact", "response_minutes", "resolution_minutes"),
        label_fields=("severity",),
    ),
    StakeholderRule: ModelAudit(
        object_type="stakeholder_rule",
        fields=("name", "enabled", "scope_type", "scope_id", "severities", "sources",
                "on_events", "team_id", "user_id"),
        label_fields=("name",),
    ),
    # Notification dispatch (Task 5.1). The delivery log and inboxes are
    # system output, not settings; pop-up acknowledgement and channel tests
    # are recorded explicitly (notification.popup.ack, notification.channel.test).
    NotificationChannel: ModelAudit(
        object_type="notification_channel",
        fields=("name", "description", "kind", "enabled", "config"),
        secret_fields=("secret_encrypted",),
        label_fields=("name",),
    ),
    NotificationPolicy: ModelAudit(
        object_type="notification_policy",
        fields=("name", "description", "enabled", "priority", "stop_on_match", "scope_type",
                "scope_id", "severities", "sources", "categories", "on_events", "schedule",
                "user_ids", "team_ids", "notify_assignee", "steps", "throttle_minutes",
                "max_per_hour"),
        label_fields=("name",),
    ),
    NotificationPreference: ModelAudit(
        object_type="notification_preference",
        fields=("muted", "audio"),
    ),
    # Syslog triage (Task 5.2).
    SyslogSavedFilter: ModelAudit(
        object_type="syslog_filter",
        fields=("name", "shared", "filters"),
        label_fields=("name",),
    ),
    # Phase 6: discovery inputs and topology schedule.
    CustomFieldDefinition: ModelAudit(
        object_type="custom_field",
        fields=("key", "label", "field_type", "choices", "csv_aliases", "show_in_inventory",
                "sort_order"),
        label_fields=("label", "key"),
    ),
    # Discovery learns subnets on every pass; only people's edits are acts.
    Subnet: ModelAudit(
        object_type="subnet",
        fields=("cidr", "name", "source", "vlan", "gateway_ip"),
        label_fields=("name", "cidr"),
        actor_types=frozenset({"user"}),
    ),
    # The worker stamps last_run_at/last_result on every pass; that is
    # telemetry, not a settings change.
    TopologySettings: ModelAudit(
        object_type="topology_settings",
        fields=("enabled", "interval_minutes", "age_out_hours", "min_confidence",
                "geo_tile_mode", "geo_tile_url", "geo_attribution"),
        label_fields=(),
        actor_types=frozenset({"user"}),
    ),
    # Phase 7: diagram builder and geographic view.
    TopologyMap: ModelAudit(
        object_type="topology_map",
        fields=("name", "description", "background"),
        label_fields=("name",),
    ),
    TopologyMapShape: ModelAudit(
        object_type="map_shape",
        fields=("map_id", "kind", "x", "y", "w", "h", "rotation", "z", "text", "style",
                "points", "asset_id", "stencil"),
        label_fields=("text", "kind"),
    ),
    MapAsset: ModelAudit(
        object_type="map_asset",
        fields=("name", "content_type", "size", "sha256", "width", "height"),
        label_fields=("name",),
    ),
    Site: ModelAudit(
        object_type="site",
        fields=("name", "code", "address", "description", "latitude", "longitude"),
        label_fields=("name",),
    ),
    SiteLink: ModelAudit(
        object_type="site_link",
        fields=("site_a_id", "site_b_id", "label", "kind"),
        label_fields=("label",),
    ),
    # Phase 8. Probes, QoS trees, hardware and VM rows are collected
    # telemetry and stay out of the trail; the things people configure are in.
    LifecycleRecord: ModelAudit(
        object_type="lifecycle_record",
        fields=("vendor", "product_id", "match_type", "description", "announced", "end_of_sale",
                "end_of_sw_maintenance", "end_of_security", "last_day_of_support",
                "replacement", "url", "source"),
        label_fields=("product_id",),
        # A CSV import or EoX sync writes hundreds of rows; it is recorded
        # once, as lifecycle.import / lifecycle.eox_sync, with its counts.
        actor_types=frozenset({"user"}),
        operations=frozenset({"update", "delete"}),
    ),
    VirtConnection: ModelAudit(
        object_type="virt_connection",
        fields=("name", "platform", "address", "port", "credential_id", "verify_tls",
                "enabled", "interval_seconds", "options"),
        label_fields=("name",),
        actor_types=frozenset({"user"}),
    ),
    # Phase 9.
    Dashboard: ModelAudit(
        object_type="dashboard",
        fields=("name", "description", "owner_id", "shared", "filters", "columns"),
        label_fields=("name",),
    ),
    DashboardWidget: ModelAudit(
        object_type="dashboard_widget",
        fields=("dashboard_id", "title", "type", "config"),
        label_fields=("title",),
    ),
    KpiDefinition: ModelAudit(
        object_type="kpi",
        fields=("name", "description", "source", "metric_name", "aggregation", "scope", "period",
                "direction", "unit", "target", "amber", "red", "targets"),
        label_fields=("name",),
    ),
    DeliveryTarget: ModelAudit(
        object_type="delivery_target",
        fields=("name", "kind", "path", "host", "port", "credential_id", "host_key_sha256",
                "enabled"),
        label_fields=("name",),
        actor_types=frozenset({"user"}),
    ),
    ReportSchedule: ModelAudit(
        object_type="report_schedule",
        fields=("name", "kind", "fmt", "sections", "params", "frequency", "time_of_day",
                "weekday", "day_of_month", "cron", "period", "target_id",
                "filename_template", "retention_count", "enabled"),
        label_fields=("name",),
        # The worker rewrites next_run_at/last_* every run; those are not
        # in `fields`, and only people's edits are configuration changes.
        actor_types=frozenset({"user"}),
    ),
    # Phase 10. Heartbeat, lease, stats and OT stream state are rewritten by
    # the nodes themselves and are not configuration; the token hash and the
    # OT key are secrets, recorded only as "changed".
    PollerNode: ModelAudit(
        object_type="poller_node",
        fields=("name", "role", "parent_id", "description", "enabled", "auth_mode", "cert_cn",
                "failover_mode", "failover_node_id", "failover_after_seconds", "ot_transport",
                "ot_bundle_serial"),
        secret_fields=("token_hash", "ot_key_enc"),
        label_fields=("name",),
        actor_types=frozenset({"user"}),
    ),
    PollerAssignment: ModelAudit(
        object_type="poller_assignment",
        fields=("node_id", "scope_type", "scope_value", "priority"),
        label_fields=("scope_type", "scope_value"),
        actor_types=frozenset({"user"}),
    ),
}


def spec_for(obj) -> ModelAudit | None:
    return AUDITED.get(type(obj))
