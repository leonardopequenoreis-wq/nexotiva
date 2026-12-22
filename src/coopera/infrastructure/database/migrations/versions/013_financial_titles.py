# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add financial_titles and financial_title_settlements tables (I2.1)."""

import sqlalchemy as sa
from alembic import op

revision = "013_financial_titles"
down_revision = "012_receiving_inventory_bridge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "financial_titles",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("title_type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("issue_date", sa.Date, nullable=False),
        sa.Column("due_date", sa.Date, nullable=False),
        sa.Column("original_amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("settled_amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("installment_number", sa.Integer, nullable=False),
        sa.Column("total_installments", sa.Integer, nullable=False),
        sa.Column("origin_type", sa.String(32), nullable=False),
        sa.Column("origin_id", sa.String(36), nullable=True),
        sa.Column("member_id", sa.String(36), nullable=True),
        sa.Column("buyer_id", sa.String(36), nullable=True),
        sa.Column("description", sa.String(255), nullable=False),
        sa.Column("notes", sa.Text, nullable=True),
    )
    op.create_index("ix_fin_titles_type_status_due", "financial_titles", ["title_type", "status", "due_date"])
    op.create_index("ix_fin_titles_member_id", "financial_titles", ["member_id"])
    op.create_index("ix_fin_titles_origin_id", "financial_titles", ["origin_id"])

    op.create_table(
        "financial_title_settlements",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("title_id", sa.String(36), nullable=False),
        sa.Column("settlement_date", sa.Date, nullable=False),
        sa.Column("amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("payment_method", sa.String(24), nullable=False),
        sa.Column("financial_transaction_id", sa.String(36), nullable=True),
        sa.Column("command_id", sa.String(36), unique=True, nullable=False),
        sa.Column("is_reversal", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("reversed_settlement_id", sa.String(36), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("responsible_user", sa.String(100), nullable=True),
    )
    op.create_index("ix_title_settlements_title_id", "financial_title_settlements", ["title_id"])
    op.create_index(
        "uq_title_settlements_reversed_id",
        "financial_title_settlements",
        ["reversed_settlement_id"],
        unique=True,
        sqlite_where=sa.text("reversed_settlement_id IS NOT NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_title_settlements_reversed_id", table_name="financial_title_settlements")
    op.drop_index("ix_title_settlements_title_id", table_name="financial_title_settlements")
    op.drop_table("financial_title_settlements")
    op.drop_index("ix_fin_titles_origin_id", table_name="financial_titles")
    op.drop_index("ix_fin_titles_member_id", table_name="financial_titles")
    op.drop_index("ix_fin_titles_type_status_due", table_name="financial_titles")
    op.drop_table("financial_titles")
