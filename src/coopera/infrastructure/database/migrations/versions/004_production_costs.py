# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""add production costs table

Revision ID: 004_production_costs
Revises: adced5540e44
Create Date: 2026-10-02 08:00:00.000000

Cria a tabela `production_costs` para o módulo de Custos de Produção e
Indicadores Econômicos Avançados (COOPERA v0.4).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "004_production_costs"
down_revision: str | None = "adced5540e44"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "production_costs",
        # Colunas SyncMixin (offline-first)
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(64), nullable=True, server_default="desktop-main"),
        sa.Column("sync_status", sa.String(32), nullable=False, server_default="LOCAL_ONLY"),
        # Colunas de domínio
        sa.Column("product_id", sa.String(36), sa.ForeignKey("products.id"), nullable=True),
        sa.Column("cost_date", sa.Date, nullable=False),
        sa.Column("category", sa.String(30), nullable=False),
        sa.Column("description", sa.String(255), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("allocation_method", sa.String(20), nullable=False, server_default="DIRECT"),
        sa.Column(
            "financial_transaction_id",
            sa.String(36),
            sa.ForeignKey("financial_transactions.id"),
            nullable=True,
        ),
        sa.Column("notes", sa.Text, nullable=True),
    )
    op.create_index("ix_production_costs_product_id", "production_costs", ["product_id"])
    op.create_index("ix_production_costs_cost_date", "production_costs", ["cost_date"])
    op.create_index("ix_production_costs_category", "production_costs", ["category"])
    op.create_index(
        "ix_costs_product_date", "production_costs", ["product_id", "cost_date"]
    )
    op.create_index(
        "ix_costs_category_date", "production_costs", ["category", "cost_date"]
    )
    op.create_index(
        "ix_costs_fin_tx", "production_costs", ["financial_transaction_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_costs_fin_tx", table_name="production_costs")
    op.drop_index("ix_costs_category_date", table_name="production_costs")
    op.drop_index("ix_costs_product_date", table_name="production_costs")
    op.drop_index("ix_production_costs_category", table_name="production_costs")
    op.drop_index("ix_production_costs_cost_date", table_name="production_costs")
    op.drop_index("ix_production_costs_product_id", table_name="production_costs")
    op.drop_table("production_costs")
