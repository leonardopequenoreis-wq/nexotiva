# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add price_fixations, quality_inspections, and cooperative_feature_profiles tables (Trilha C: F08 / F13 / CND13).

Revision ID: 018_price_fixation_quality_and_profiles
Revises: 017_contracts_supply_and_collection_points
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "018_price_fixation_quality_and_profiles"
down_revision: str | Sequence[str] | None = "017_contracts_supply_and_collection_points"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_fixations",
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
        sa.Column("custody_authorization_id", sa.String(length=36), nullable=True),
        sa.Column("receiving_id", sa.String(length=36), nullable=True),
        sa.Column("fixation_date", sa.Date(), nullable=False),
        sa.Column("fixed_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("unit_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("gross_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="CONFIRMED"),
        sa.Column("payable_title_id", sa.String(length=36), nullable=True),
        sa.Column("reference_document", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_price_fixations_member", "price_fixations", ["member_id", "fixation_date"], unique=False)
    op.create_index("ix_price_fixations_auth", "price_fixations", ["custody_authorization_id"], unique=False)

    op.create_table(
        "quality_inspections",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("receiving_id", sa.String(length=36), nullable=True),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("member_id", sa.String(length=36), nullable=True),
        sa.Column("inspection_date", sa.Date(), nullable=False),
        sa.Column("lot_code", sa.String(length=80), nullable=True),
        sa.Column("grade_or_class", sa.String(length=80), nullable=True),
        sa.Column("moisture_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("impurity_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("sample_quantity", sa.Numeric(12, 3), nullable=True),
        sa.Column("sample_unit", sa.String(length=30), nullable=True),
        sa.Column("verdict", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("inspector_name", sa.String(length=120), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_quality_inspections_prod_verdict", "quality_inspections", ["product_id", "verdict"], unique=False)
    op.create_index("ix_quality_inspections_receiving", "quality_inspections", ["receiving_id"], unique=False)

    op.create_table(
        "cooperative_feature_profiles",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("profile_key", sa.String(length=40), nullable=False, unique=True),
        sa.Column("cooperative_segment", sa.String(length=60), nullable=False, server_default="GERAL"),
        sa.Column("enable_custody_fixation", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("enable_quality_inspection", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("enable_contracts_supply", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("enable_logistics", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("enable_bank_reconciliation", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("enable_documents", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("notes", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("cooperative_feature_profiles")
    op.drop_index("ix_quality_inspections_receiving", table_name="quality_inspections")
    op.drop_index("ix_quality_inspections_prod_verdict", table_name="quality_inspections")
    op.drop_table("quality_inspections")
    op.drop_index("ix_price_fixations_auth", table_name="price_fixations")
    op.drop_index("ix_price_fixations_member", table_name="price_fixations")
    op.drop_table("price_fixations")
