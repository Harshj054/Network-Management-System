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
from app.models.alert_rule import AlertRule
from app.models.credential import Credential
from app.models.device import Device
from app.models.subnet_group import SubnetBranch, SubnetGroup, SubnetGroupEntry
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
            "location", "os_info", "device_type",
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
        fields=("name", "type", "username"),
        secret_fields=("password", "community_string"),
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
                "triggered_at", "resolved_at"),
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
}


def spec_for(obj) -> ModelAudit | None:
    return AUDITED.get(type(obj))
