"""Autók: sebesség-napló, túllépés-riasztás, mérőcsatornák (198. kör)

Revision ID: 198a1b2c3d4e
Revises: 197a1b2c3d4e
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "198a1b2c3d4e"
down_revision = "197a1b2c3d4e"
branch_labels = None
depends_on = None


def _cols(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    have = _cols("fleet_settings")
    with op.batch_alter_table("fleet_settings") as batch:
        if "speed_alert" not in have:
            batch.add_column(sa.Column("speed_alert", sa.Boolean(), nullable=False, server_default=sa.false()))
        if "speed_limit" not in have:
            batch.add_column(sa.Column("speed_limit", sa.Integer(), nullable=True))
    have = _cols("fleet_vehicles")
    if "channels" not in have:
        with op.batch_alter_table("fleet_vehicles") as batch:
            batch.add_column(sa.Column("channels", sa.JSON(), nullable=True))
    if "fleet_samples" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "fleet_samples",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("vehicle_id", sa.Uuid(), sa.ForeignKey("fleet_vehicles.id", ondelete="CASCADE"), nullable=False),
            sa.Column("at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("lat", sa.Float(), nullable=True),
            sa.Column("lng", sa.Float(), nullable=True),
            sa.Column("speed", sa.Integer(), nullable=False),
            sa.Column("engine_on", sa.Boolean(), nullable=True),
        )
        op.create_index("uq_fleet_samples_vehicle_at", "fleet_samples", ["vehicle_id", "at"], unique=True)


def downgrade() -> None:
    op.drop_table("fleet_samples")
    with op.batch_alter_table("fleet_vehicles") as batch:
        batch.drop_column("channels")
    with op.batch_alter_table("fleet_settings") as batch:
        batch.drop_column("speed_limit")
        batch.drop_column("speed_alert")
