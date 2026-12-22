# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 208 — livro de baixas de venda (decisões D1 a D3 de 16/12/2026).

Cada recebimento passa a ser um registro próprio e imutável em ``sale_payments``. A linha da venda
não é mais alterada no recebimento: o recebido é a base congelada da venda (acumulado da revisão 021
ou a regra antiga) mais a soma das baixas. Nada é convertido aqui, então os registros e os hashes de
sincronização existentes ficam idênticos. A descida é recusada se apagaria baixas.
"""

import sqlalchemy as sa
from alembic import op

revision = "022_sale_payment_ledger"
down_revision = "021_sale_payment_progress"


def upgrade() -> None:
    op.create_table(
        "sale_payments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("sale_id", sa.String(36), sa.ForeignKey("sales.id"), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("payment_method", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("financial_transaction_id", sa.String(36), nullable=True),
        sa.Column("recorded_by", sa.String(100), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=True),
        sa.CheckConstraint("amount > 0", name="ck_sale_payments_amount_positive"),
    )
    op.create_index("ix_sale_payments_sale_id", "sale_payments", ["sale_id"])


def downgrade() -> None:
    payments = sa.table("sale_payments", sa.column("id"))
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(payments)):
        raise RuntimeError("A reversão apagaria baixas de vendas. Restaure uma cópia anterior à atualização.")
    op.drop_index("ix_sale_payments_sale_id", table_name="sale_payments")
    op.drop_table("sale_payments")
