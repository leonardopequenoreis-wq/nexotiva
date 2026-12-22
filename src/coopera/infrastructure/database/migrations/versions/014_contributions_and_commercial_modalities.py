# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add contribution_policies, contribution_assessments, and commercial_operations tables (I2.2 / I2.3)."""

import sqlalchemy as sa
from alembic import op

revision = "014_contributions_and_commercial_modalities"
down_revision = "013_financial_titles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contribution_policies",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("applicable_modality", sa.String(24), nullable=False),
        sa.Column("rate_percent", sa.Numeric(5, 2, asdecimal=True), nullable=False),
        sa.Column("effective_from", sa.Date, nullable=False),
        sa.Column("effective_to", sa.Date, nullable=True),
        sa.Column("reference_document", sa.String(255), nullable=True),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.Text, nullable=True),
    )
    op.create_index(
        "ix_contrib_policies_modality_dates",
        "contribution_policies",
        ["applicable_modality", "effective_from", "effective_to"],
    )

    op.create_table(
        "contribution_assessments",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("command_id", sa.String(36), unique=True, nullable=False),
        sa.Column("policy_id", sa.String(36), nullable=True),
        sa.Column("policy_name", sa.String(150), nullable=True),
        sa.Column("policy_state", sa.String(24), nullable=False),
        sa.Column("applied_rate_percent", sa.Numeric(5, 2, asdecimal=True), nullable=True),
        sa.Column("modality", sa.String(24), nullable=False),
        sa.Column("operation_type", sa.String(32), nullable=False),
        sa.Column("operation_id", sa.String(36), nullable=False),
        sa.Column("member_id", sa.String(36), nullable=True),
        sa.Column("operation_date", sa.Date, nullable=False),
        sa.Column("base_amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("computed_amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("title_id", sa.String(36), nullable=True),
        sa.Column("reference_document", sa.String(255), nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
    )
    op.create_index("ix_contrib_assessments_member_id", "contribution_assessments", ["member_id"])
    op.create_index("ix_contrib_assessments_operation_id", "contribution_assessments", ["operation_id"])

    op.create_table(
        "commercial_operations",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("command_id", sa.String(36), unique=True, nullable=False),
        sa.Column("modality", sa.String(24), nullable=False),
        sa.Column("operation_date", sa.Date, nullable=False),
        sa.Column("member_id", sa.String(36), nullable=False),
        sa.Column("buyer_id", sa.String(36), nullable=True),
        sa.Column("buyer_name", sa.String(200), nullable=False),
        sa.Column("product_id", sa.String(36), nullable=True),
        sa.Column("product_name", sa.String(200), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3, asdecimal=True), nullable=False),
        sa.Column("unit", sa.String(30), nullable=False),
        sa.Column("gross_amount", sa.Numeric(12, 2, asdecimal=True), nullable=False),
        sa.Column("document_reference", sa.String(255), nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("recorded_by", sa.String(100), nullable=True),
    )
    op.create_index("ix_commercial_ops_member_modality", "commercial_operations", ["member_id", "modality"])
    op.create_index("ix_commercial_ops_date", "commercial_operations", ["operation_date"])


def downgrade() -> None:
    op.drop_index("ix_commercial_ops_date", table_name="commercial_operations")
    op.drop_index("ix_commercial_ops_member_modality", table_name="commercial_operations")
    op.drop_table("commercial_operations")
    op.drop_index("ix_contrib_assessments_operation_id", table_name="contribution_assessments")
    op.drop_index("ix_contrib_assessments_member_id", table_name="contribution_assessments")
    op.drop_table("contribution_assessments")
    op.drop_index("ix_contrib_policies_modality_dates", table_name="contribution_policies")
    op.drop_table("contribution_policies")
