"""Gépcímke-sablonok (202. kör): machine_label_templates

Revision ID: 202a1b2c3d4e
Revises: 200a1b2c3d4e
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "202a1b2c3d4e"
down_revision = "200a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "machine_label_templates" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "machine_label_templates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("builtin_key", sa.String(16), nullable=True),
        sa.Column("layout", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("machine_label_templates")
