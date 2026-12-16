"""Advanced telemetry and inventory (Phase 8) and dashboards and scheduled
reports (Phase 9).

Revision ID: c4e6a8b0d2f4
Revises: b3d5f7a9c1e3
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c4e6a8b0d2f4"
down_revision = "b3d5f7a9c1e3"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)
J = postgresql.JSONB
NOW = sa.text("now()")


def _dev():
    return sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"),
                     nullable=False, index=True)


def _user(name):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


REPORT_KINDS = ("activity", "compliance", "combined", "estate", "device")


def _report_kinds(kinds) -> None:
    op.drop_constraint("ck_reports_kind", "reports", type_="check")
    op.create_check_constraint("ck_reports_kind", "reports",
                               "kind IN (" + ", ".join(f"'{k}'" for k in kinds) + ")")


def upgrade() -> None:
    # Task 9.2: the Daily Infrastructure Summary report kind.
    _report_kinds(REPORT_KINDS + ("daily_summary",))
    # ── 8.1 / 8.2 / 8.4 ──
    op.add_column("devices", sa.Column("serial_number", sa.String(100), nullable=True))
    op.create_table(
        "qos_probes",
        sa.Column("id", sa.Integer(), primary_key=True), _dev(),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("probe_key", sa.String(160), nullable=False),
        sa.Column("name", sa.String(160)),
        sa.Column("op_type", sa.String(16), nullable=False, server_default="other"),
        sa.Column("target", sa.String(255)),
        sa.Column("last_ok", sa.Boolean()),
        sa.Column("last_values", J(), nullable=False, server_default="{}"),
        sa.Column("first_seen", TS, nullable=False, server_default=NOW),
        sa.Column("last_seen", TS, nullable=False, server_default=NOW),
        sa.UniqueConstraint("device_id", "source", "probe_key", name="uq_qos_probe"),
    )
    op.create_table(
        "cbqos_objects",
        sa.Column("id", sa.Integer(), primary_key=True), _dev(),
        sa.Column("policy_index", sa.Integer(), nullable=False),
        sa.Column("object_index", sa.Integer(), nullable=False),
        sa.Column("parent_index", sa.Integer()),
        sa.Column("object_type", sa.String(16), nullable=False),
        sa.Column("name", sa.String(160)),
        sa.Column("config_index", sa.Integer()),
        sa.Column("if_index", sa.Integer()),
        sa.Column("interface", sa.String(160)),
        sa.Column("direction", sa.String(8)),
        sa.Column("detail", J(), nullable=False, server_default="{}"),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
        sa.UniqueConstraint("device_id", "policy_index", "object_index", name="uq_cbqos_object"),
    )
    op.create_table(
        "hardware_components",
        sa.Column("id", sa.Integer(), primary_key=True), _dev(),
        sa.Column("ent_index", sa.Integer(), nullable=False),
        sa.Column("parent_index", sa.Integer()),
        sa.Column("position", sa.Integer()),
        sa.Column("ent_class", sa.String(16), nullable=False, server_default="other"),
        sa.Column("name", sa.String(255)),
        sa.Column("description", sa.String(255)),
        sa.Column("model", sa.String(100), index=True),
        sa.Column("serial", sa.String(100)),
        sa.Column("hw_rev", sa.String(64)),
        sa.Column("fw_rev", sa.String(64)),
        sa.Column("sw_rev", sa.String(100)),
        sa.Column("manufacturer", sa.String(100)),
        sa.Column("is_fru", sa.Boolean()),
        sa.Column("first_seen", TS, nullable=False, server_default=NOW),
        sa.Column("last_seen", TS, nullable=False, server_default=NOW),
        sa.UniqueConstraint("device_id", "ent_index", name="uq_hw_component"),
    )
    op.create_table(
        "lifecycle_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("vendor", sa.String(100)),
        sa.Column("product_id", sa.String(100), nullable=False),
        sa.Column("match_type", sa.String(8), nullable=False, server_default="exact"),
        sa.Column("description", sa.String(255)),
        sa.Column("announced", sa.Date()),
        sa.Column("end_of_sale", sa.Date()),
        sa.Column("end_of_sw_maintenance", sa.Date()),
        sa.Column("end_of_security", sa.Date()),
        sa.Column("last_day_of_support", sa.Date()),
        sa.Column("replacement", sa.String(100)),
        sa.Column("url", sa.String(500)),
        sa.Column("source", sa.String(12), nullable=False, server_default="csv"),
        sa.Column("notes", sa.Text()),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
        sa.UniqueConstraint("product_id", "match_type", name="uq_lifecycle_pid"),
        sa.CheckConstraint("match_type in ('exact','prefix')", name="ck_lifecycle_match"),
    )

    # ── 8.3 ──
    op.create_table(
        "virt_connections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("platform", sa.String(12), nullable=False),
        sa.Column("address", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer()),
        sa.Column("credential_id", sa.Integer(), sa.ForeignKey("credentials.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("verify_tls", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("interval_seconds", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("last_poll_at", TS), sa.Column("last_ok", sa.Boolean()),
        sa.Column("last_error", sa.Text()),
        sa.Column("counts", J(), nullable=False, server_default="{}"),
        _user("created_by"),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.CheckConstraint("platform in ('vmware','nutanix','xen','kvm')", name="ck_virt_platform"),
    )

    def conn():
        return sa.Column("connection_id", sa.Integer(),
                         sa.ForeignKey("virt_connections.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    op.create_table(
        "virt_clusters",
        sa.Column("id", sa.Integer(), primary_key=True), conn(),
        sa.Column("external_id", sa.String(160), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("rollup", J(), nullable=False, server_default="{}"),
        sa.Column("last_seen", TS, nullable=False, server_default=NOW),
        sa.UniqueConstraint("connection_id", "external_id", name="uq_virt_cluster"),
    )
    op.create_table(
        "virt_hosts",
        sa.Column("id", sa.Integer(), primary_key=True), conn(),
        sa.Column("cluster_id", sa.Integer(), sa.ForeignKey("virt_clusters.id", ondelete="SET NULL"),
                  index=True),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="SET NULL"), index=True),
        sa.Column("external_id", sa.String(160), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("address", sa.String(64)),
        sa.Column("state", sa.String(24)), sa.Column("power_state", sa.String(16)),
        sa.Column("version", sa.String(160)),
        sa.Column("cpu_cores", sa.Integer()), sa.Column("cpu_mhz", sa.Float()),
        sa.Column("cpu_pct", sa.Float()),
        sa.Column("memory_bytes", sa.BigInteger()), sa.Column("memory_pct", sa.Float()),
        sa.Column("detail", J(), nullable=False, server_default="{}"),
        sa.Column("last_seen", TS, nullable=False, server_default=NOW),
        sa.UniqueConstraint("connection_id", "external_id", name="uq_virt_host"),
    )
    op.create_table(
        "virt_vms",
        sa.Column("id", sa.Integer(), primary_key=True), conn(),
        sa.Column("host_id", sa.Integer(), sa.ForeignKey("virt_hosts.id", ondelete="SET NULL"), index=True),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="SET NULL"), index=True),
        sa.Column("external_id", sa.String(160), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("power_state", sa.String(16)),
        sa.Column("guest_os", sa.String(160)),
        sa.Column("ip_addresses", J(), nullable=False, server_default="[]"),
        sa.Column("vcpus", sa.Integer()),
        sa.Column("memory_bytes", sa.BigInteger()), sa.Column("disk_bytes", sa.BigInteger()),
        sa.Column("cpu_pct", sa.Float()), sa.Column("memory_pct", sa.Float()),
        sa.Column("detail", J(), nullable=False, server_default="{}"),
        sa.Column("last_seen", TS, nullable=False, server_default=NOW),
        sa.UniqueConstraint("connection_id", "external_id", name="uq_virt_vm"),
    )

    # ── 9.1 ──
    op.create_table(
        "dashboards",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), index=True),
        sa.Column("shared", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("filters", J(), nullable=False, server_default="{}"),
        sa.Column("columns", sa.Integer(), nullable=False, server_default="12"),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
    )
    op.create_table(
        "dashboard_widgets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dashboard_id", sa.Integer(), sa.ForeignKey("dashboards.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("type", sa.String(12), nullable=False),
        sa.Column("x", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("y", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("w", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("h", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("config", J(), nullable=False, server_default="{}"),
    )
    op.create_table(
        "kpi_definitions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("description", sa.Text()),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("metric_name", sa.String(100)),
        sa.Column("aggregation", sa.String(8), nullable=False, server_default="avg"),
        sa.Column("scope", J(), nullable=False, server_default="{}"),
        sa.Column("period", sa.String(8), nullable=False, server_default="day"),
        sa.Column("direction", sa.String(8), nullable=False, server_default="higher"),
        sa.Column("unit", sa.String(16)),
        sa.Column("target", sa.Float(), nullable=False),
        sa.Column("amber", sa.Float(), nullable=False),
        sa.Column("red", sa.Float(), nullable=False),
        sa.Column("targets", J(), nullable=False, server_default="[]"),
        _user("owner_id"),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
    )

    # ── 9.2 ──
    op.create_table(
        "delivery_targets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("path", sa.String(500)),
        sa.Column("host", sa.String(255)), sa.Column("port", sa.Integer()),
        sa.Column("credential_id", sa.Integer(), sa.ForeignKey("credentials.id", ondelete="RESTRICT")),
        sa.Column("host_key_sha256", sa.String(100)),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_test_at", TS), sa.Column("last_test_ok", sa.Boolean()),
        sa.Column("last_test_error", sa.Text()),
        _user("created_by"),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.CheckConstraint("kind in ('local','share','sftp','email')", name="ck_delivery_kind"),
    )
    op.create_table(
        "report_schedules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("fmt", sa.String(8), nullable=False, server_default="pdf"),
        sa.Column("sections", postgresql.ARRAY(sa.String(32)), nullable=False, server_default="{}"),
        sa.Column("params", J(), nullable=False, server_default="{}"),
        sa.Column("frequency", sa.String(8), nullable=False),
        sa.Column("time_of_day", sa.String(5), nullable=False, server_default="06:00"),
        sa.Column("weekday", sa.Integer()), sa.Column("day_of_month", sa.Integer()),
        sa.Column("cron", sa.String(64)),
        sa.Column("period", sa.String(16), nullable=False, server_default="previous_day"),
        sa.Column("target_id", sa.Integer(), sa.ForeignKey("delivery_targets.id", ondelete="RESTRICT")),
        sa.Column("filename_template", sa.String(200), nullable=False,
                  server_default="{name}-{date}.{ext}"),
        sa.Column("retention_count", sa.Integer()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("next_run_at", TS, index=True),
        sa.Column("last_run_at", TS), sa.Column("last_status", sa.String(12)),
        sa.Column("last_error", sa.Text()),
        sa.Column("last_report_id", sa.Integer(), sa.ForeignKey("reports.id", ondelete="SET NULL")),
        _user("created_by"),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.CheckConstraint("frequency in ('daily','weekly','monthly','cron')", name="ck_schedule_freq"),
    )
    op.create_table(
        "report_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("schedule_id", sa.Integer(), sa.ForeignKey("report_schedules.id", ondelete="CASCADE"),
                  index=True),
        sa.Column("report_id", sa.Integer(), sa.ForeignKey("reports.id", ondelete="SET NULL")),
        sa.Column("target_id", sa.Integer(), sa.ForeignKey("delivery_targets.id", ondelete="SET NULL")),
        sa.Column("path", sa.String(700)),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("bytes", sa.BigInteger()),
        sa.Column("delivered_at", TS, nullable=False, server_default=NOW),
        sa.Column("removed_at", TS),
    )


def downgrade() -> None:
    for t in ("report_deliveries", "report_schedules", "delivery_targets", "kpi_definitions",
              "dashboard_widgets", "dashboards", "virt_vms", "virt_hosts", "virt_clusters",
              "virt_connections", "lifecycle_records", "hardware_components", "cbqos_objects",
              "qos_probes"):
        op.drop_table(t)
    op.drop_column("devices", "serial_number")
    op.execute("DELETE FROM reports WHERE kind = 'daily_summary'")
    _report_kinds(REPORT_KINDS)
