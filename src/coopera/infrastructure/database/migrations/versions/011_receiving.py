# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add production origins and the receiving custody ledger."""

import sqlalchemy as sa
from alembic import op

revision = "011_receiving"
down_revision = "010_inventory_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "production_origins",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("member_id", sa.String(36), sa.ForeignKey("members.id"), nullable=False),
        sa.Column("description", sa.String(150), nullable=False),
    )
    op.create_index("ix_production_origins_member_id", "production_origins", ["member_id"])
    op.create_table(
        "receivings",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("deleted_at", sa.DateTime, nullable=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("member_id", sa.String(36), sa.ForeignKey("members.id"), nullable=False),
        sa.Column(
            "origin_id", sa.String(36), sa.ForeignKey("production_origins.id"), nullable=False
        ),
        sa.Column("product_id", sa.String(36), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("member_name", sa.String(200), nullable=False),
        sa.Column("origin_description", sa.String(150), nullable=False),
        sa.Column("product_name", sa.String(200), nullable=False),
        sa.Column("unit", sa.String(30), nullable=False),
        sa.Column("occurred_on", sa.Date, nullable=False),
        sa.Column("measurement_mode", sa.String(8), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("gross_quantity", sa.Numeric(12, 3, asdecimal=True), nullable=True),
        sa.Column("tare_quantity", sa.Numeric(12, 3, asdecimal=True), nullable=True),
        sa.Column("net_quantity", sa.Numeric(12, 3, asdecimal=True), nullable=False),
        sa.Column("accepted_quantity", sa.Numeric(12, 3, asdecimal=True), nullable=True),
        sa.Column("notes", sa.String(500), nullable=False),
        sa.Column("proposal_command_id", sa.String(36), unique=True, nullable=False),
        sa.Column("proposal_digest", sa.String(64), nullable=False),
        sa.Column("collected_by_id", sa.String(64), nullable=False),
        sa.Column("decision_command_id", sa.String(36), unique=True, nullable=True),
        sa.Column("decision_base_version", sa.Integer, nullable=True),
        sa.Column("decision_by", sa.String(100), nullable=True),
        sa.Column("decision_at", sa.DateTime, nullable=True),
        sa.Column("decision_reason", sa.String(500), nullable=True),
        sa.Column("reverse_command_id", sa.String(36), unique=True, nullable=True),
        sa.Column("reversal_base_version", sa.Integer, nullable=True),
        sa.Column("previous_receipt_id", sa.String(36), sa.ForeignKey("receivings.id"), nullable=True),
        sa.Column("reversed_by", sa.String(100), nullable=True),
        sa.Column("reversed_at", sa.DateTime, nullable=True),
        sa.Column("reversal_reason", sa.String(500), nullable=True),
    )
    op.create_index("ix_receivings_status", "receivings", ["status"])


def downgrade() -> None:
    op.drop_table("receivings")
    op.drop_table("production_origins")
