# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 209 — estorno de baixa e conferência de duplicidade (decisões D3 e D4 de 16/12/2026).

Duas tabelas novas, sem alterar ``sale_payments`` nem ``sales``:

* ``sale_payment_reversals``: estorno de uma baixa, registro imutável ligado à baixa original, com
  motivo obrigatório e referência opcional do comprovante. A baixa estornada deixa de contar no
  recebido. Nada é apagado.
* ``sale_payment_reviews``: decisão "Conferido: são pagamentos diferentes" sobre um par de baixas
  marcado como possível duplicidade, com motivo obrigatório.

A descida é recusada se apagaria estornos ou conferências.
"""

import sqlalchemy as sa
from alembic import op

revision = "023_sale_payment_reversals"
down_revision = "022_sale_payment_ledger"


def _sync_columns() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "sale_payment_reversals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("sale_id", sa.String(36), sa.ForeignKey("sales.id"), nullable=False),
        sa.Column("payment_id", sa.String(36), sa.ForeignKey("sale_payments.id"), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("reversal_date", sa.Date(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("receipt_reference", sa.String(100), nullable=True),
        sa.Column("financial_transaction_id", sa.String(36), nullable=True),
        sa.Column("recorded_by", sa.String(100), nullable=False),
        *_sync_columns(),
        sa.CheckConstraint("amount > 0", name="ck_sale_payment_reversals_amount_positive"),
    )
    op.create_index("ix_sale_payment_reversals_sale_id", "sale_payment_reversals", ["sale_id"])
    op.create_index("ix_sale_payment_reversals_payment_id", "sale_payment_reversals", ["payment_id"])
    op.create_table(
        "sale_payment_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("sale_id", sa.String(36), sa.ForeignKey("sales.id"), nullable=False),
        sa.Column("first_payment_id", sa.String(36), sa.ForeignKey("sale_payments.id"), nullable=False),
        sa.Column("second_payment_id", sa.String(36), sa.ForeignKey("sale_payments.id"), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("reviewed_by", sa.String(100), nullable=False),
        *_sync_columns(),
    )
    op.create_index("ix_sale_payment_reviews_sale_id", "sale_payment_reviews", ["sale_id"])


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("sale_payment_reversals", "sale_payment_reviews"):
        table = sa.table(name, sa.column("id"))
        if bind.scalar(sa.select(sa.func.count()).select_from(table)):
            raise RuntimeError(
                "A reversão apagaria estornos ou conferências de baixas. "
                "Restaure uma cópia anterior à atualização."
            )
    op.drop_index("ix_sale_payment_reviews_sale_id", table_name="sale_payment_reviews")
    op.drop_table("sale_payment_reviews")
    op.drop_index("ix_sale_payment_reversals_payment_id", table_name="sale_payment_reversals")
    op.drop_index("ix_sale_payment_reversals_sale_id", table_name="sale_payment_reversals")
    op.drop_table("sale_payment_reversals")
