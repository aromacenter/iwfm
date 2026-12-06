"""Partner csoportos adószám (203. kör): partners.group_tax_number

Revision ID: 203a1b2c3d4e
Revises: 202a1b2c3d4e
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "203a1b2c3d4e"
down_revision = "202a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("partners")}
    if "group_tax_number" not in have:
        with op.batch_alter_table("partners") as batch:
            batch.add_column(sa.Column("group_tax_number", sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("partners") as batch:
        batch.drop_column("group_tax_number")
