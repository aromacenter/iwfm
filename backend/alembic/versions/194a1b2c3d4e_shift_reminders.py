"""Telegram műszak-emlékeztető (194. kör): work_rules_settings.shift_reminder*

Revision ID: 194a1b2c3d4e
Revises: 191a1b2c3d4e
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "194a1b2c3d4e"
down_revision = "191a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("work_rules_settings")}
    with op.batch_alter_table("work_rules_settings") as batch:
        if "shift_reminders" not in have:
            batch.add_column(sa.Column("shift_reminders", sa.Boolean(), nullable=False, server_default=sa.false()))
        if "shift_reminder_minutes" not in have:
            batch.add_column(sa.Column("shift_reminder_minutes", sa.Integer(), nullable=False, server_default="5"))
        if "shift_reminder_start_text" not in have:
            batch.add_column(sa.Column("shift_reminder_start_text", sa.Text(), nullable=True))
        if "shift_reminder_end_text" not in have:
            batch.add_column(sa.Column("shift_reminder_end_text", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("work_rules_settings") as batch:
        batch.drop_column("shift_reminder_end_text")
        batch.drop_column("shift_reminder_start_text")
        batch.drop_column("shift_reminder_minutes")
        batch.drop_column("shift_reminders")
