# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 204 — estado de recebimento transportado na revisão da venda.

Não inferir parcelas pela auditoria local, que pode conter só parte das baixas.
Os campos nulos ficam fora da projeção para preservar os hashes anteriores.
"""

import sqlalchemy as sa
from alembic import op

revision = "021_sale_payment_progress"
down_revision = "020_cooperative_state_and_pairing_method"


def upgrade() -> None:
    op.add_column("sales", sa.Column("paid_amount", sa.Numeric(12, 2, asdecimal=True), nullable=True))
    op.add_column("sales", sa.Column("installment_count", sa.Integer(), nullable=True))
    op.add_column("sales", sa.Column("last_payment_id", sa.String(36), nullable=True))


def downgrade() -> None:
    sales = sa.table("sales", sa.column("paid_amount"))
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(sales).where(sales.c.paid_amount.is_not(None))):
        raise RuntimeError("A reversão apagaria baixas de vendas. Restaure uma cópia anterior à atualização.")
    op.drop_column("sales", "last_payment_id")
    op.drop_column("sales", "installment_count")
    op.drop_column("sales", "paid_amount")
