# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Bridge physical receiving custody records to inventory movements."""

import sqlalchemy as sa
from alembic import op

revision = "012_receiving_inventory_bridge"
down_revision = "011_receiving"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "inventory_movements",
        sa.Column("custody_regime", sa.String(16), nullable=False, server_default="OWN"),
    )
    op.add_column(
        "inventory_movements",
        sa.Column("receiving_id", sa.String(36), nullable=True),
    )
    op.create_index(
        "uq_inventory_movements_receiving_type",
        "inventory_movements",
        ["receiving_id", "movement_type"],
        unique=True,
        sqlite_where=sa.text("receiving_id IS NOT NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_inventory_movements_receiving_type", table_name="inventory_movements")
    op.drop_column("inventory_movements", "receiving_id")
    op.drop_column("inventory_movements", "custody_regime")
