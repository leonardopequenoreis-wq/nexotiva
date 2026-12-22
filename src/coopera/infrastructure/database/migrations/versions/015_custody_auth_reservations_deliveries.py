# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add custody_authorizations, stock_reservations, and sale_deliveries tables (I3).

Revision ID: 015_custody_auth_reservations_deliveries
Revises: 014_contributions_and_commercial_modalities
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "015_custody_auth_reservations_deliveries"
down_revision: str | Sequence[str] | None = "014_contributions_and_commercial_modalities"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "custody_authorizations",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("command_id", sa.String(length=36), nullable=False, unique=True),
        sa.Column("member_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("receiving_id", sa.String(length=36), nullable=True),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("authorization_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ACTIVE"),
        sa.Column("document_reference", sa.String(length=255), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("authorized_by", sa.String(length=100), nullable=True),
        sa.Column("revoked_reason", sa.String(length=500), nullable=True),
        sa.Column("exit_movement_id", sa.String(length=36), nullable=True),
        sa.Column("entry_movement_id", sa.String(length=36), nullable=True),
    )
    op.create_index(
        "ix_custody_auth_product_status",
        "custody_authorizations",
        ["product_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_custody_auth_member_id",
        "custody_authorizations",
        ["member_id"],
        unique=False,
    )

    op.create_table(
        "stock_reservations",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("command_id", sa.String(length=36), nullable=False, unique=True),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ACTIVE"),
        sa.Column("reference_type", sa.String(length=32), nullable=False),
        sa.Column("reference_id", sa.String(length=36), nullable=True),
        sa.Column("buyer_id", sa.String(length=36), nullable=True),
        sa.Column("expires_on", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("responsible_user", sa.String(length=100), nullable=True),
    )
    op.create_index(
        "ix_stock_reservations_product_status",
        "stock_reservations",
        ["product_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_stock_reservations_ref",
        "stock_reservations",
        ["reference_type", "reference_id"],
        unique=False,
    )

    op.create_table(
        "sale_deliveries",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("command_id", sa.String(length=36), nullable=False, unique=True),
        sa.Column("sale_id", sa.String(length=36), nullable=False),
        sa.Column("sale_item_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("delivery_type", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("delivery_date", sa.Date(), nullable=False),
        sa.Column("document_reference", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("inventory_movement_id", sa.String(length=36), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_sale_deliveries_sale_id", "sale_deliveries", ["sale_id"], unique=False)
    op.create_index("ix_sale_deliveries_item_id", "sale_deliveries", ["sale_item_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_sale_deliveries_item_id", table_name="sale_deliveries")
    op.drop_index("ix_sale_deliveries_sale_id", table_name="sale_deliveries")
    op.drop_table("sale_deliveries")

    op.drop_index("ix_stock_reservations_ref", table_name="stock_reservations")
    op.drop_index("ix_stock_reservations_product_status", table_name="stock_reservations")
    op.drop_table("stock_reservations")

    op.drop_index("ix_custody_auth_member_id", table_name="custody_authorizations")
    op.drop_index("ix_custody_auth_product_status", table_name="custody_authorizations")
    op.drop_table("custody_authorizations")
