# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add operational_documents and bank_statement_entries tables (Trilha A: CND10 / F02).

Revision ID: 016_documents_and_bank_reconciliation
Revises: 015_custody_auth_reservations_deliveries
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "016_documents_and_bank_reconciliation"
down_revision: str | Sequence[str] | None = "015_custody_auth_reservations_deliveries"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "operational_documents",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.String(length=36), nullable=True),
        sa.Column("doc_type", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("reference_code", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("issue_date", sa.Date(), nullable=True),
        sa.Column("expires_on", sa.Date(), nullable=True),
        sa.Column("file_reference", sa.String(length=500), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index(
        "ix_operational_docs_entity",
        "operational_documents",
        ["entity_type", "entity_id"],
        unique=False,
    )
    op.create_index(
        "ix_operational_docs_status_exp",
        "operational_documents",
        ["status", "expires_on"],
        unique=False,
    )

    op.create_table(
        "bank_statement_entries",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("import_batch_id", sa.String(length=36), nullable=False),
        sa.Column("entry_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("source_format", sa.String(length=16), nullable=False),
        sa.Column("source_filename", sa.String(length=255), nullable=True),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("external_fitid", sa.String(length=120), nullable=True),
        sa.Column("reconciliation_status", sa.String(length=24), nullable=False, server_default="UNMATCHED"),
        sa.Column("matched_transaction_id", sa.String(length=36), nullable=True),
        sa.Column("matched_title_settlement_id", sa.String(length=36), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(), nullable=True),
        sa.Column("reconciled_by", sa.String(length=100), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_bank_stmt_status_date",
        "bank_statement_entries",
        ["reconciliation_status", "occurred_on"],
        unique=False,
    )
    op.create_index(
        "ix_bank_stmt_batch_id",
        "bank_statement_entries",
        ["import_batch_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_bank_stmt_batch_id", table_name="bank_statement_entries")
    op.drop_index("ix_bank_stmt_status_date", table_name="bank_statement_entries")
    op.drop_table("bank_statement_entries")
    op.drop_index("ix_operational_docs_status_exp", table_name="operational_documents")
    op.drop_index("ix_operational_docs_entity", table_name="operational_documents")
    op.drop_table("operational_documents")
