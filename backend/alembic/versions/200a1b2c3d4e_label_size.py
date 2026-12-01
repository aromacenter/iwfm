"""Gépcímke mérete (200. kör): worksheet_settings.label_size (70x40 | 51x25)

Revision ID: 200a1b2c3d4e
Revises: 198a1b2c3d4e
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "200a1b2c3d4e"
down_revision = "198a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("worksheet_settings")}
    if "label_size" not in have:
        with op.batch_alter_table("worksheet_settings") as batch:
            batch.add_column(sa.Column("label_size", sa.String(8), nullable=False, server_default="70x40"))


def downgrade() -> None:
    with op.batch_alter_table("worksheet_settings") as batch:
        batch.drop_column("label_size")
