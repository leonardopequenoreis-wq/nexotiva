# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Preserve the original measurement and movement history."""

import sqlalchemy as sa
from alembic import op

revision = "010_inventory_history"
down_revision = "009_performance_indexes_and_cpf_uniqueness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sale_items", sa.Column("unit", sa.String(30)))
    op.add_column("inventory_movements", sa.Column("unit", sa.String(30)))
    op.add_column("inventory_movements", sa.Column("movement_date", sa.Date()))
    op.add_column("inventory_movements", sa.Column("batch_or_lot", sa.String(100)))
    op.add_column("inventory_movements", sa.Column("responsible_user", sa.String(100)))


def downgrade() -> None:
    for name in ("responsible_user", "batch_or_lot", "movement_date", "unit"):
        op.drop_column("inventory_movements", name)
    op.drop_column("sale_items", "unit")
