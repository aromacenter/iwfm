"""209. kör (92a220f8): egyenleg-korrekció kassza-típus — a 2026-12-12-i
„Kassza-egyenleg korrekció” tételek (betét/kivétként rögzítve) átsorolása
előjeles korrekcióvá, hogy a bevétel/kivét oszlopok a valódi pénzmozgást
mutassák.

Revision ID: 209a1b2c3d4e
Revises: 208a1b2c3d4e
Create Date: 2026-12-16
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "209a1b2c3d4e"
down_revision = "208a1b2c3d4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text(
        "UPDATE agent_expenses SET amount_gross = CASE WHEN entry_type = 'withdrawal' "
        "THEN -amount_gross ELSE amount_gross END, entry_type = 'adjustment' "
        "WHERE note LIKE 'Kassza-egyenleg korrekci%' AND entry_type IN ('deposit', 'withdrawal')"
    ))


def downgrade() -> None:
    op.execute(sa.text(
        "UPDATE agent_expenses SET entry_type = CASE WHEN amount_gross < 0 THEN 'withdrawal' ELSE 'deposit' END, "
        "amount_gross = ABS(amount_gross) WHERE entry_type = 'adjustment'"
    ))
