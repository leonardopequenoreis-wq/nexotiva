# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""add sync_events outbox table for sync protocol foundation

Revision ID: 006_sync_tracking
Revises: 005_users_and_access_control
Create Date: 2026-10-06 23:50:00.000000

Cria a tabela sync_events para rastreamento transacional de mutações e
geração de lotes de sincronização (COOPERA v0.8).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "006_sync_tracking"
down_revision: str | None = "005_users_and_access_control"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Criação da tabela de outbox para eventos de sincronização
    op.create_table(
        "sync_events",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("source_device_id", sa.String(64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(36), nullable=False),
        sa.Column("operation", sa.String(16), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("new_version", sa.Integer(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
    )

    # Criação de índices otimizados
    op.create_index(
        "uq_sync_events_device_seq",
        "sync_events",
        ["source_device_id", "sequence"],
        unique=True,
    )
    op.create_index(
        "ix_sync_events_entity",
        "sync_events",
        ["entity_type", "entity_id"],
        unique=False,
    )
    op.create_index(
        "ix_sync_events_created",
        "sync_events",
        ["created_at_utc"],
        unique=False,
    )

    op.create_table(
        "sync_sequence_counters",
        sa.Column("source_device_id", sa.String(64), primary_key=True),
        sa.Column("last_sequence", sa.Integer(), nullable=False, default=0),
    )


def downgrade() -> None:
    op.drop_table("sync_sequence_counters")
    op.drop_index("ix_sync_events_created", table_name="sync_events")
    op.drop_index("ix_sync_events_entity", table_name="sync_events")
    op.drop_index("uq_sync_events_device_seq", table_name="sync_events")
    op.drop_table("sync_events")
