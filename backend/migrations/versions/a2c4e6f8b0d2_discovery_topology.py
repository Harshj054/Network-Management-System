"""Discovery inputs and continuous topology (Phase 6, Tasks 6.1 and 6.2).

Custom field definitions (values live in devices.attributes["custom"]),
detected services, SNMPv3 credential fields, learned subnets, MAC
forwarding entries, link confidence and age-out, and the topology schedule.

Revision ID: a2c4e6f8b0d2
Revises: f9a1b3c5d7e9
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a2c4e6f8b0d2"
down_revision = "f9a1b3c5d7e9"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "custom_field_definitions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(48), nullable=False, unique=True),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("field_type", sa.String(12), nullable=False, server_default="text"),
        sa.Column("choices", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("csv_aliases", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("show_in_inventory", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("field_type IN ('text','number','boolean','date','choice')",
                           name="ck_custom_field_type"),
    )
    op.create_table(
        "device_services",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("service", sa.String(24), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("transport", sa.String(4), nullable=False, server_default="tcp"),
        sa.Column("banner", sa.String(255), nullable=True),
        sa.Column("detail", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("first_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("device_id", "service", "port", name="uq_device_service_port"),
    )
    op.create_index("ix_device_services_device_id", "device_services", ["device_id"])
    op.create_index("ix_device_services_service", "device_services", ["service"])

    for name, typ in (("security_level", sa.String(12)), ("auth_protocol", sa.String(8)),
                      ("priv_protocol", sa.String(8)), ("priv_password", sa.String(255)),
                      ("context_name", sa.String(64))):
        op.add_column("credentials", sa.Column(name, typ, nullable=True))

    op.create_table(
        "subnets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cidr", sa.String(43), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=True),
        sa.Column("source", sa.String(12), nullable=False, server_default="connected"),
        sa.Column("gateway_ip", sa.String(45), nullable=True),
        sa.Column("vlan", sa.Integer(), nullable=True),
        sa.Column("learned_from_device_id", sa.Integer(),
                  sa.ForeignKey("devices.id", ondelete="SET NULL"), nullable=True),
        sa.Column("first_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("source IN ('connected','route','manual')", name="ck_subnet_source"),
    )
    op.create_table(
        "mac_forwarding_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("mac", sa.String(17), nullable=False),
        sa.Column("vlan", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("port", sa.String(100), nullable=True),
        sa.Column("if_index", sa.Integer(), nullable=True),
        sa.Column("ip_address", sa.String(45), nullable=True),
        sa.Column("matched_device_id", sa.Integer(),
                  sa.ForeignKey("devices.id", ondelete="SET NULL"), nullable=True),
        sa.Column("port_mac_count", sa.Integer(), nullable=True),
        sa.Column("last_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("device_id", "mac", "vlan", name="uq_fdb_device_mac_vlan"),
    )
    op.create_index("ix_mac_forwarding_entries_device_id", "mac_forwarding_entries", ["device_id"])
    op.create_index("ix_mac_forwarding_entries_mac", "mac_forwarding_entries", ["mac"])
    op.create_index("ix_mac_forwarding_entries_ip_address", "mac_forwarding_entries", ["ip_address"])

    op.add_column("topology_links", sa.Column("protocol", sa.String(12), nullable=True))
    op.add_column("topology_links", sa.Column("confidence", sa.SmallInteger(), nullable=True))
    op.add_column("topology_links", sa.Column("evidence", postgresql.JSONB(), nullable=False,
                                              server_default="{}"))
    op.add_column("topology_links", sa.Column("first_seen_at", TS, nullable=True))
    op.add_column("topology_links", sa.Column("last_seen_at", TS, nullable=True))
    # Existing discovered links came from the ARP/LLDP/gateway pass without
    # recording which; they start their age-out clock now.
    op.execute("UPDATE topology_links SET first_seen_at = now(), last_seen_at = now() "
               "WHERE link_type = 'discovered'")

    op.create_table(
        "topology_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("interval_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("age_out_hours", sa.Integer(), nullable=False, server_default="72"),
        sa.Column("min_confidence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("geo_tile_mode", sa.String(8), nullable=False, server_default="none"),
        sa.Column("geo_tile_url", sa.String(500), nullable=True),
        sa.Column("geo_attribution", sa.String(200), nullable=True),
        sa.Column("last_run_at", TS, nullable=True),
        sa.Column("last_result", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"),
                  nullable=True),
        sa.CheckConstraint("id = 1", name="ck_topology_settings_singleton"),
        sa.CheckConstraint("geo_tile_mode IN ('none','local','url')", name="ck_topology_tile_mode"),
    )
    op.execute("INSERT INTO topology_settings (id) VALUES (1)")


def downgrade() -> None:
    op.drop_table("topology_settings")
    for col in ("last_seen_at", "first_seen_at", "evidence", "confidence", "protocol"):
        op.drop_column("topology_links", col)
    op.drop_table("mac_forwarding_entries")
    op.drop_table("subnets")
    for col in ("context_name", "priv_password", "priv_protocol", "auth_protocol", "security_level"):
        op.drop_column("credentials", col)
    op.drop_table("device_services")
    op.drop_table("custom_field_definitions")
