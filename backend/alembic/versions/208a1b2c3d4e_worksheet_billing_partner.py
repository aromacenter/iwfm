"""208. kör (2d2aea9c): megrendelő / számlázási partner a munkalapon — ha az
ügyfél utólag cég nevére kér számlát a javításról.

Revision ID: 208a1b2c3d4e
Revises: 203a1b2c3d4e
Create Date: 2026-12-13
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "208a1b2c3d4e"
down_revision = "203a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("worksheets") as batch:
        batch.add_column(sa.Column("billing_partner_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_worksheets_billing_partner", "partners", ["billing_partner_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    with op.batch_alter_table("worksheets") as batch:
        batch.drop_constraint("fk_worksheets_billing_partner", type_="foreignkey")
        batch.drop_column("billing_partner_id")
