# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Local links for contracts, accepted deliveries, member origins and collection receipts (A05, Inc 126).

Revision ID: 019_contract_links_acceptance_and_origins
Revises: 018_price_fixation_quality_and_profiles
Create Date: 2026-12-09

Tudo aqui fica só na estação (A02): ``sale_deliveries`` e ``collection_schedules`` já são locais, e as
tabelas novas também. Entregas antigas ficam com aceite NULO ("aceite não registrado"); nada é
presumido. A descida apaga as tabelas novas e as colunas novas (destrutiva; ver docs/development.md).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "019_contract_links_acceptance_and_origins"
down_revision: str | Sequence[str] | None = "018_price_fixation_quality_and_profiles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _sync_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("device_id", sa.String(length=64), nullable=False, server_default="desktop-local"),
        sa.Column("sync_status", sa.String(length=20), nullable=False, server_default="LOCAL_ONLY"),
        sa.Column("command_id", sa.String(length=36), nullable=False, unique=True),
    ]


def upgrade() -> None:
    with op.batch_alter_table("sale_deliveries") as batch:
        batch.add_column(sa.Column("accepted_quantity", sa.Numeric(12, 3), nullable=True))
        batch.add_column(sa.Column("rejected_quantity", sa.Numeric(12, 3), nullable=True))
        batch.add_column(sa.Column("rejection_destination", sa.String(length=24), nullable=True))

    with op.batch_alter_table("collection_schedules") as batch:
        batch.add_column(sa.Column("receiving_id", sa.String(length=36), nullable=True))

    op.create_table(
        "contract_item_sale_links",
        *_sync_columns(),
        sa.Column("contract_item_id", sa.String(length=36), nullable=False),
        sa.Column("sale_id", sa.String(length=36), nullable=False),
        sa.Column("sale_item_id", sa.String(length=36), nullable=False, unique=True),
        sa.Column("committed_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ACTIVE"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_contract_item_sale_links_item", "contract_item_sale_links", ["contract_item_id"], unique=False)

    op.create_table(
        "sale_item_member_origins",
        *_sync_columns(),
        sa.Column("sale_item_id", sa.String(length=36), nullable=False),
        sa.Column("member_id", sa.String(length=36), nullable=False),
        sa.Column("custody_authorization_id", sa.String(length=36), nullable=True),
        sa.Column("price_fixation_id", sa.String(length=36), nullable=True),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_sale_item_member_origins_item", "sale_item_member_origins", ["sale_item_id"], unique=False)
    op.create_index("ix_sale_item_member_origins_member", "sale_item_member_origins", ["member_id"], unique=False)

    op.create_table(
        "commercial_operation_deliveries",
        *_sync_columns(),
        sa.Column("operation_id", sa.String(length=36), nullable=False),
        sa.Column("delivery_date", sa.Date(), nullable=False),
        sa.Column("delivered_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("accepted_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("rejected_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("unit_price", sa.Numeric(12, 2), nullable=True),
        sa.Column("rejection_destination", sa.String(length=24), nullable=True),
        sa.Column("document_reference", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_commercial_operation_deliveries_op", "commercial_operation_deliveries", ["operation_id"], unique=False)

    op.create_table(
        "delivery_rejection_destinations",
        *_sync_columns(),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("destination", sa.String(length=24), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=False),
        sa.Column("destination_date", sa.Date(), nullable=False),
        sa.Column("inventory_movement_id", sa.String(length=36), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.String(length=100), nullable=True),
    )
    op.create_index(
        "ix_delivery_rejection_destinations_source", "delivery_rejection_destinations",
        ["source_type", "source_id"], unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_delivery_rejection_destinations_source", table_name="delivery_rejection_destinations")
    op.drop_table("delivery_rejection_destinations")
    op.drop_index("ix_commercial_operation_deliveries_op", table_name="commercial_operation_deliveries")
    op.drop_table("commercial_operation_deliveries")
    op.drop_index("ix_sale_item_member_origins_member", table_name="sale_item_member_origins")
    op.drop_index("ix_sale_item_member_origins_item", table_name="sale_item_member_origins")
    op.drop_table("sale_item_member_origins")
    op.drop_index("ix_contract_item_sale_links_item", table_name="contract_item_sale_links")
    op.drop_table("contract_item_sale_links")
    with op.batch_alter_table("collection_schedules") as batch:
        batch.drop_column("receiving_id")
    with op.batch_alter_table("sale_deliveries") as batch:
        batch.drop_column("rejection_destination")
        batch.drop_column("rejected_quantity")
        batch.drop_column("accepted_quantity")
