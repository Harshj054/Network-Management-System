"""Maps and device views (Phase 7, Tasks 7.1 and 7.2).

Free shapes and uploaded images on designed maps, map descriptions and
backgrounds for the map switcher, sites, device coordinates and site links.
Task 7.3 (device panel) needs no schema.

Revision ID: b3d5f7a9c1e3
Revises: a2c4e6f8b0d2
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b3d5f7a9c1e3"
down_revision = "a2c4e6f8b0d2"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("topology_maps", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("topology_maps", sa.Column("background", postgresql.JSONB(), nullable=False,
                                             server_default="{}"))
    op.add_column("topology_maps", sa.Column("created_by", sa.Integer(),
                                             sa.ForeignKey("users.id", ondelete="SET NULL"),
                                             nullable=True))
    op.create_table(
        "map_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("filename", sa.String(80), nullable=False, unique=True),
        sa.Column("content_type", sa.String(32), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("uploaded_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("created_at", TS, server_default=sa.func.now()),
    )
    op.create_table(
        "topology_map_shapes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("map_id", sa.Integer(), sa.ForeignKey("topology_maps.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("x", sa.Float(), nullable=False),
        sa.Column("y", sa.Float(), nullable=False),
        sa.Column("w", sa.Float(), nullable=False),
        sa.Column("h", sa.Float(), nullable=False),
        sa.Column("rotation", sa.Float(), nullable=False, server_default="0"),
        sa.Column("z", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("text", sa.String(2000), nullable=True),
        sa.Column("style", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("points", postgresql.JSONB(), nullable=True),
        sa.Column("asset_id", sa.Integer(), sa.ForeignKey("map_assets.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("stencil", sa.String(48), nullable=True),
        sa.Column("created_at", TS, server_default=sa.func.now()),
        sa.Column("updated_at", TS, server_default=sa.func.now()),
        sa.CheckConstraint(
            "kind IN ('rect','ellipse','cloud','zone','text','line','arrow','image','stencil')",
            name="ck_map_shape_kind"),
    )
    op.create_index("ix_topology_map_shapes_map_id", "topology_map_shapes", ["map_id"])

    op.create_table(
        "sites",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("code", sa.String(32), nullable=True),
        sa.Column("address", sa.String(255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("latitude IS NULL OR (latitude BETWEEN -90 AND 90)", name="ck_site_lat"),
        sa.CheckConstraint("longitude IS NULL OR (longitude BETWEEN -180 AND 180)", name="ck_site_lon"),
    )
    op.create_table(
        "site_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_a_id", sa.Integer(), sa.ForeignKey("sites.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("site_b_id", sa.Integer(), sa.ForeignKey("sites.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("label", sa.String(120), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="wan"),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("site_a_id", "site_b_id", name="uq_site_link_pair"),
        sa.CheckConstraint("site_a_id < site_b_id", name="ck_site_link_order"),
    )
    op.add_column("devices", sa.Column("site_id", sa.Integer(),
                                       sa.ForeignKey("sites.id", ondelete="SET NULL"),
                                       nullable=True))
    op.create_index("ix_devices_site_id", "devices", ["site_id"])
    op.add_column("devices", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("devices", sa.Column("longitude", sa.Float(), nullable=True))
    op.create_check_constraint("ck_device_lat", "devices",
                               "latitude IS NULL OR (latitude BETWEEN -90 AND 90)")
    op.create_check_constraint("ck_device_lon", "devices",
                               "longitude IS NULL OR (longitude BETWEEN -180 AND 180)")


def downgrade() -> None:
    op.drop_constraint("ck_device_lon", "devices", type_="check")
    op.drop_constraint("ck_device_lat", "devices", type_="check")
    op.drop_column("devices", "longitude")
    op.drop_column("devices", "latitude")
    op.drop_index("ix_devices_site_id", "devices")
    op.drop_column("devices", "site_id")
    op.drop_table("site_links")
    op.drop_table("sites")
    op.drop_table("topology_map_shapes")
    op.drop_table("map_assets")
    op.drop_column("topology_maps", "created_by")
    op.drop_column("topology_maps", "background")
    op.drop_column("topology_maps", "description")
