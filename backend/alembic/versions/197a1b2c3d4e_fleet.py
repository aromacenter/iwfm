"""Telemetria → Autók (197. kör): fleet_settings, fleet_vehicles, fleet_routes, fleet_days

Revision ID: 197a1b2c3d4e
Revises: 194a1b2c3d4e
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "197a1b2c3d4e"
down_revision = "194a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "fleet_settings" not in tables:
        op.create_table(
            "fleet_settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("username", sa.String(128), nullable=True),
            sa.Column("password_encrypted", sa.LargeBinary(), nullable=True),
            sa.Column("poll_minutes", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("offhours_alert", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("work_start", sa.Time(), nullable=True),
            sa.Column("work_end", sa.Time(), nullable=True),
            sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_daily_sync", sa.Date(), nullable=True),
            sa.Column("last_error", sa.String(256), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    if "fleet_vehicles" not in tables:
        op.create_table(
            "fleet_vehicles",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("itrack_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("description", sa.String(256), nullable=True),
            sa.Column("plate", sa.String(32), nullable=True),
            sa.Column("employee_id", sa.Uuid(), sa.ForeignKey("employees.id", ondelete="SET NULL"), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("note", sa.String(256), nullable=True),
            sa.Column("last_time", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_lat", sa.Float(), nullable=True),
            sa.Column("last_lng", sa.Float(), nullable=True),
            sa.Column("last_speed", sa.Integer(), nullable=True),
            sa.Column("last_engine_on", sa.Boolean(), nullable=True),
            sa.Column("last_valid", sa.Boolean(), nullable=True),
            sa.Column("last_moved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("uq_fleet_vehicles_itrack", "fleet_vehicles", ["itrack_id"], unique=True)
    if "fleet_routes" not in tables:
        op.create_table(
            "fleet_routes",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("vehicle_id", sa.Uuid(), sa.ForeignKey("fleet_vehicles.id", ondelete="CASCADE"), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("end_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("start_place", sa.String(256), nullable=True),
            sa.Column("stop_place", sa.String(256), nullable=True),
            sa.Column("start_lat", sa.Float(), nullable=True),
            sa.Column("start_lng", sa.Float(), nullable=True),
            sa.Column("stop_lat", sa.Float(), nullable=True),
            sa.Column("stop_lng", sa.Float(), nullable=True),
            sa.Column("distance_km", sa.Float(), nullable=False),
            sa.Column("duration_s", sa.Integer(), nullable=False),
            sa.Column("private", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("driver_name", sa.String(128), nullable=True),
        )
        op.create_index("uq_fleet_routes_vehicle_start", "fleet_routes", ["vehicle_id", "start_at"], unique=True)
        op.create_index("ix_fleet_routes_vehicle_day", "fleet_routes", ["vehicle_id", "day"])
    if "fleet_days" not in tables:
        op.create_table(
            "fleet_days",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("vehicle_id", sa.Uuid(), sa.ForeignKey("fleet_vehicles.id", ondelete="CASCADE"), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("from_km", sa.Float(), nullable=True),
            sa.Column("to_km", sa.Float(), nullable=True),
            sa.Column("private_km", sa.Float(), nullable=True),
            sa.Column("corporate_km", sa.Float(), nullable=True),
            sa.Column("toll_gross", sa.Float(), nullable=True),
            sa.Column("toll_net", sa.Float(), nullable=True),
            sa.Column("trips", sa.Integer(), nullable=False),
            sa.Column("route_km", sa.Float(), nullable=False),
            sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("uq_fleet_days_vehicle_day", "fleet_days", ["vehicle_id", "day"], unique=True)


def downgrade() -> None:
    op.drop_table("fleet_days")
    op.drop_table("fleet_routes")
    op.drop_table("fleet_vehicles")
    op.drop_table("fleet_settings")
