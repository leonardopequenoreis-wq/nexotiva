# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add commercial_contracts, commercial_contract_items, member_supply_commitments, collection_points, and collection_schedules tables (Trilha B: CND08 / CND09).

Revision ID: 017_contracts_supply_and_collection_points
Revises: 016_documents_and_bank_reconciliation
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "017_contracts_supply_and_collection_points"
down_revision: str | Sequence[str] | None = "016_documents_and_bank_reconciliation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "commercial_contracts",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("buyer_id", sa.String(length=36), nullable=False),
        sa.Column("contract_code", sa.String(length=80), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("modality", sa.String(length=24), nullable=False, server_default="COOP_LED"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ACTIVE"),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_contracts_buyer_status", "commercial_contracts", ["buyer_id", "status"], unique=False)
    op.create_index("ix_contracts_dates", "commercial_contracts", ["start_date", "end_date"], unique=False)

    op.create_table(
        "commercial_contract_items",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("contract_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("committed_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("delivered_quantity", sa.Numeric(12, 3), nullable=False, server_default="0.000"),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("agreed_unit_price", sa.Numeric(12, 2), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_contract_items_contract_id", "commercial_contract_items", ["contract_id"], unique=False)
    op.create_index("ix_contract_items_product_id", "commercial_contract_items", ["product_id"], unique=False)

    op.create_table(
        "member_supply_commitments",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("contract_id", sa.String(length=36), nullable=True),
        sa.Column("member_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("expected_date", sa.Date(), nullable=False),
        sa.Column("expected_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PLANNED"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_supply_commitments_member", "member_supply_commitments", ["member_id", "expected_date"], unique=False)
    op.create_index("ix_supply_commitments_product", "member_supply_commitments", ["product_id", "status"], unique=False)

    op.create_table(
        "collection_points",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("name", sa.String(length=140), nullable=False),
        sa.Column("community", sa.String(length=120), nullable=False),
        sa.Column("responsible_member_id", sa.String(length=36), nullable=True),
        sa.Column("responsible_name", sa.String(length=140), nullable=True),
        sa.Column("contact_info", sa.String(length=120), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_collection_points_community", "collection_points", ["community"], unique=False)

    op.create_table(
        "collection_schedules",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("collection_point_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=True),
        sa.Column("contract_id", sa.String(length=36), nullable=True),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False, server_default="COLLECTION"),
        sa.Column("planned_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("actual_quantity", sa.Numeric(12, 3), nullable=True),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="SCHEDULED"),
        sa.Column("vehicle_or_transport", sa.String(length=140), nullable=True),
        sa.Column("destination", sa.String(length=160), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_collection_schedules_date_status", "collection_schedules", ["scheduled_date", "status"], unique=False)
    op.create_index("ix_collection_schedules_point", "collection_schedules", ["collection_point_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_collection_schedules_point", table_name="collection_schedules")
    op.drop_index("ix_collection_schedules_date_status", table_name="collection_schedules")
    op.drop_table("collection_schedules")
    op.drop_index("ix_collection_points_community", table_name="collection_points")
    op.drop_table("collection_points")
    op.drop_index("ix_supply_commitments_product", table_name="member_supply_commitments")
    op.drop_index("ix_supply_commitments_member", table_name="member_supply_commitments")
    op.drop_table("member_supply_commitments")
    op.drop_index("ix_contract_items_product_id", table_name="commercial_contract_items")
    op.drop_index("ix_contract_items_contract_id", table_name="commercial_contract_items")
    op.drop_table("commercial_contract_items")
    op.drop_index("ix_contracts_dates", table_name="commercial_contracts")
    op.drop_index("ix_contracts_buyer_status", table_name="commercial_contracts")
    op.drop_table("commercial_contracts")
