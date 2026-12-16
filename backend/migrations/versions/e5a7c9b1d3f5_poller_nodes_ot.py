"""Remote/regional pollers (Task 10.1) and OT edges through a data diode (Task 10.2)

Revision ID: e5a7c9b1d3f5
Revises: c4e6a8b0d2f4
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e5a7c9b1d3f5"
down_revision = "c4e6a8b0d2f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "poller_nodes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("role", sa.String(12), nullable=False, server_default="remote"),
        sa.Column("parent_id", sa.Integer, sa.ForeignKey("poller_nodes.id", ondelete="SET NULL")),
        sa.Column("description", sa.Text),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("auth_mode", sa.String(8), nullable=False, server_default="token"),
        sa.Column("token_hash", sa.String(64), unique=True),
        sa.Column("token_prefix", sa.String(16)),
        sa.Column("cert_cn", sa.String(255)),
        sa.Column("failover_mode", sa.String(8), nullable=False, server_default="parent"),
        sa.Column("failover_node_id", sa.Integer,
                  sa.ForeignKey("poller_nodes.id", ondelete="SET NULL")),
        sa.Column("failover_after_seconds", sa.Integer, nullable=False, server_default="120"),
        sa.Column("instance_id", sa.String(64)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("last_batch_at", sa.DateTime(timezone=True)),
        sa.Column("last_address", sa.String(64)),
        sa.Column("version", sa.String(32)),
        sa.Column("stats", JSONB, nullable=False, server_default="{}"),
        sa.Column("config_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("ot_transport", sa.String(8)),
        sa.Column("ot_key_enc", sa.Text),
        sa.Column("ot_bundle_serial", sa.Integer, nullable=False, server_default="0"),
        sa.Column("ot_state", JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("role IN ('regional', 'remote', 'ot_edge')", name="ck_poller_nodes_role"),
        sa.CheckConstraint("auth_mode IN ('token', 'mtls', 'both')", name="ck_poller_nodes_auth"),
        sa.CheckConstraint("failover_mode IN ('parent', 'node', 'none')",
                           name="ck_poller_nodes_failover"),
    )
    op.create_table(
        "poller_assignments",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("node_id", sa.Integer, sa.ForeignKey("poller_nodes.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("scope_type", sa.String(8), nullable=False),
        sa.Column("scope_value", sa.String(64), nullable=False),
        sa.Column("priority", sa.Integer, nullable=False, server_default="100"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("scope_type", "scope_value", name="uq_poller_assignment_scope"),
        sa.CheckConstraint("scope_type IN ('device', 'subnet', 'group')",
                           name="ck_poller_assignments_scope"),
    )
    op.create_table(
        "collect_batches",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("node_id", sa.Integer, sa.ForeignKey("poller_nodes.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("batch_id", sa.String(64), nullable=False),
        sa.Column("via", sa.String(255)),
        sa.Column("source", sa.String(8), nullable=False, server_default="https"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("item_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("payload", JSONB),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.Column("rejected", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error", sa.Text),
        sa.UniqueConstraint("node_id", "batch_id", name="uq_collect_batch"),
    )
    op.create_index("ix_collect_batches_pending", "collect_batches", ["id"],
                    postgresql_where=sa.text("processed_at IS NULL"))
    op.create_index("ix_collect_batches_node_received", "collect_batches",
                    ["node_id", "received_at"])
    op.create_table(
        "ot_stream_gaps",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("node_id", sa.Integer, sa.ForeignKey("poller_nodes.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("epoch", sa.String(64), nullable=False),
        sa.Column("from_seq", sa.BigInteger, nullable=False),
        sa.Column("to_seq", sa.BigInteger, nullable=False),
        sa.Column("from_at", sa.DateTime(timezone=True)),
        sa.Column("to_at", sa.DateTime(timezone=True)),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("recovered", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("packets", sa.Integer, nullable=False, server_default="0"),
    )
    op.add_column("poller_runs", sa.Column(
        "node_id", sa.Integer, sa.ForeignKey("poller_nodes.id", ondelete="CASCADE"), nullable=True))
    op.add_column("poller_runs", sa.Column("run_key", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_poller_runs_node_key", "poller_runs", ["node_id", "run_key"])
    op.add_column("devices", sa.Column("zone", sa.String(8), nullable=True))
    op.create_index("ix_devices_zone", "devices", ["zone"], postgresql_where=sa.text("zone IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_devices_zone", table_name="devices")
    op.drop_column("devices", "zone")
    op.drop_constraint("uq_poller_runs_node_key", "poller_runs", type_="unique")
    # Remote windows mean nothing once the nodes are gone.
    op.execute("DELETE FROM poller_runs WHERE node_id IS NOT NULL")
    op.drop_column("poller_runs", "run_key")
    op.drop_column("poller_runs", "node_id")
    op.drop_table("ot_stream_gaps")
    op.drop_index("ix_collect_batches_node_received", table_name="collect_batches")
    op.drop_index("ix_collect_batches_pending", table_name="collect_batches")
    op.drop_table("collect_batches")
    op.drop_table("poller_assignments")
    op.drop_table("poller_nodes")
