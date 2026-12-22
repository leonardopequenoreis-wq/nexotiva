# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Foundation for COOPERA v0.9 offline-first sync protocol

Revision ID: 007_sync_v09_foundation
Revises: 006_sync_tracking
Create Date: 2026-10-07 18:45:00.000000

Implementa a fundação relacional aprovada para o protocolo de sincronização v0.9:
- Preserva contadores legados em sync_legacy_sequence_counters (zero perda de dados)
- Reconstrói sync_events com escopo de geração, hashes de estado e unicidade v1
- Cria o novo alocador de sequências generation-aware (sync_sequence_counters)
- Cria tabelas estruturais de geração, metadados, estado de origem e checkpoints
- Cria tabelas de caixa de entrada (inbox), cabeças causais (entity heads), conflitos e emparelhamento
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "007_sync_v09_foundation"
down_revision: str | None = "006_sync_tracking"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Preservar contadores de sequência legados (Zero-Loss Migration)
    op.rename_table("sync_sequence_counters", "sync_legacy_sequence_counters")

    # 2. Reconstruir sync_events com campos causais v0.9 e índices parciais
    op.execute("DROP INDEX IF EXISTS uq_sync_events_device_seq;")
    op.execute("DROP INDEX IF EXISTS ix_sync_events_entity;")
    op.execute("DROP INDEX IF EXISTS ix_sync_events_created;")

    with op.batch_alter_table("sync_events", recreate="always") as batch_op:
        batch_op.alter_column("source_device_id", new_column_name="origin_device_id", existing_type=sa.String(64))
        batch_op.add_column(sa.Column("protocol_version", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("sync_generation_id", sa.String(36), nullable=True))
        batch_op.alter_column("operation", type_=sa.String(32), existing_type=sa.String(16))
        batch_op.add_column(sa.Column("base_state_hash", sa.String(64), nullable=True))
        batch_op.add_column(sa.Column("new_state_hash", sa.String(64), nullable=True))
        batch_op.add_column(sa.Column("event_fingerprint", sa.String(64), nullable=True))
        batch_op.add_column(sa.Column("resolution_metadata_json", sa.Text(), nullable=True))

    # 3. Remover server_default de protocol_version e adicionar CheckConstraint causal v1
    with op.batch_alter_table("sync_events", recreate="always") as batch_op:
        batch_op.alter_column("protocol_version", server_default=None)
        batch_op.create_check_constraint(
            "ck_sync_events_v1_causal_fields",
            """
            (
                protocol_version = 0
                AND sync_generation_id IS NULL
                AND base_state_hash IS NULL
                AND new_state_hash IS NULL
                AND event_fingerprint IS NULL
                AND resolution_metadata_json IS NULL
            )
            OR
            (
                protocol_version = 1
                AND sync_generation_id IS NOT NULL
                AND new_state_hash IS NOT NULL
                AND event_fingerprint IS NOT NULL
                AND (
                    (operation = 'CREATE')
                    OR (operation IN ('UPDATE', 'DELETE', 'RESOLUTION_UPDATE') AND base_state_hash IS NOT NULL)
                )
                AND (
                    (operation = 'RESOLUTION_UPDATE' AND resolution_metadata_json IS NOT NULL)
                    OR (operation != 'RESOLUTION_UPDATE')
                )
            )
            """,
        )

    op.create_index(
        "uq_sync_events_gen_origin_seq",
        "sync_events",
        ["sync_generation_id", "origin_device_id", "sequence"],
        unique=True,
        sqlite_where=sa.text("protocol_version = 1"),
    )
    op.create_index(
        "uq_sync_events_legacy_dev_seq",
        "sync_events",
        ["origin_device_id", "sequence"],
        unique=True,
        sqlite_where=sa.text("protocol_version = 0"),
    )
    op.create_index("ix_sync_events_entity", "sync_events", ["entity_type", "entity_id"], unique=False)
    op.create_index("ix_sync_events_created", "sync_events", ["created_at_utc"], unique=False)

    # 4. Criar o novo contador generation-aware
    op.create_table(
        "sync_sequence_counters",
        sa.Column("sync_generation_id", sa.String(36), nullable=False),
        sa.Column("origin_device_id", sa.String(64), nullable=False),
        sa.Column("last_sequence", sa.Integer(), nullable=False, default=0),
        sa.Column("updated_at_utc", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("sync_generation_id", "origin_device_id", name="pk_sync_sequence_counters"),
    )

    # 5. Criar sync_dataset_metadata (singleton, zero linhas na migração)
    op.create_table(
        "sync_dataset_metadata",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dataset_id", sa.String(36), nullable=False),
        sa.Column("current_generation_id", sa.String(36), nullable=True),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_sync_dataset_metadata_singleton"),
    )

    # 6. Criar sync_generations
    op.create_table(
        "sync_generations",
        sa.Column("generation_id", sa.String(36), primary_key=True),
        sa.Column("dataset_id", sa.String(36), nullable=False),
        sa.Column("parent_generation_id", sa.String(36), sa.ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=True),
        sa.Column("generation_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("baseline_state_hash", sa.String(64), nullable=False),
        sa.Column("activated_at_utc", sa.DateTime(), nullable=False),
        sa.Column("closed_at_utc", sa.DateTime(), nullable=True),
        sa.Column("closure_reason", sa.String(64), nullable=True),
        sa.Column("recovery_metadata_json", sa.Text(), nullable=True),
        sa.CheckConstraint("generation_number >= 1", name="ck_sync_generations_number_pos"),
        sa.CheckConstraint("status IN ('ACTIVE', 'CLOSED', 'RECOVERY_INCOMPLETE')", name="ck_sync_generations_status"),
    )
    op.create_index(
        "uq_sync_generations_active",
        "sync_generations",
        ["dataset_id"],
        unique=True,
        sqlite_where=sa.text("status = 'ACTIVE'"),
    )

    # 7. Criar sync_origin_state
    op.create_table(
        "sync_origin_state",
        sa.Column("sync_generation_id", sa.String(36), sa.ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("origin_device_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("baseline_frontier_sequence", sa.Integer(), nullable=False),
        sa.Column("last_applied_contiguous_sequence", sa.Integer(), nullable=False),
        sa.Column("custody_contiguous_sequence", sa.Integer(), nullable=False),
        sa.Column("highest_seen_sequence", sa.Integer(), nullable=False),
        sa.Column("suspended_at_utc", sa.DateTime(), nullable=True),
        sa.Column("suspension_reason", sa.String(64), nullable=True),
        sa.Column("updated_at_utc", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("sync_generation_id", "origin_device_id", name="pk_sync_origin_state"),
        sa.CheckConstraint("status IN ('ACTIVE', 'SUSPENDED', 'RETIRED')", name="ck_sync_origin_state_status"),
        sa.CheckConstraint(
            "0 <= baseline_frontier_sequence AND baseline_frontier_sequence <= last_applied_contiguous_sequence "
            "AND last_applied_contiguous_sequence <= custody_contiguous_sequence "
            "AND custody_contiguous_sequence <= highest_seen_sequence",
            name="ck_sync_origin_state_watermarks",
        ),
    )

    # 8. Criar sync_peers
    op.create_table(
        "sync_peers",
        sa.Column("peer_id", sa.String(64), primary_key=True),
        sa.Column("device_name", sa.String(128), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("public_identity_key", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("paired_at_utc", sa.DateTime(), nullable=True),
        sa.Column("revoked_at_utc", sa.DateTime(), nullable=True),
        sa.Column("revocation_reason", sa.String(64), nullable=True),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(), nullable=False),
        sa.CheckConstraint("role IN ('HUB', 'SPOKE')", name="ck_sync_peers_role"),
        sa.CheckConstraint("status IN ('REGISTERED', 'PAIRED', 'REVOKED')", name="ck_sync_peers_status"),
    )

    # 9. Criar sync_pairings
    op.create_table(
        "sync_pairings",
        sa.Column("pairing_id", sa.String(36), primary_key=True),
        sa.Column("peer_id", sa.String(64), sa.ForeignKey("sync_peers.peer_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("sync_generation_id", sa.String(36), sa.ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("channel_epoch", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("peer_ephemeral_key", sa.String(128), nullable=True),
        sa.Column("transcript_json", sa.Text(), nullable=True),
        sa.Column("transcript_hash", sa.String(64), nullable=True),
        sa.Column("local_transcript_signature", sa.String(128), nullable=True),
        sa.Column("peer_transcript_signature", sa.String(128), nullable=True),
        sa.Column("kdf_salt", sa.String(64), nullable=True),
        sa.Column("kdf_version", sa.Integer(), nullable=False, default=1),
        sa.Column("oob_verification_method", sa.String(32), nullable=True),
        sa.Column("oob_verified_at_utc", sa.DateTime(), nullable=True),
        sa.Column("established_at_utc", sa.DateTime(), nullable=True),
        sa.Column("closed_at_utc", sa.DateTime(), nullable=True),
        sa.Column("channel_key_ref", sa.String(128), nullable=True),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('PENDING', 'ACTIVE', 'SUPERSEDED', 'REVOKED', 'RECOVERY_REQUIRED')", name="ck_sync_pairings_status"),
        sa.CheckConstraint("channel_epoch >= 1", name="ck_sync_pairings_epoch"),
        sa.CheckConstraint(
            "status != 'ACTIVE' OR ("
            "peer_ephemeral_key IS NOT NULL AND "
            "transcript_json IS NOT NULL AND "
            "transcript_hash IS NOT NULL AND "
            "local_transcript_signature IS NOT NULL AND "
            "peer_transcript_signature IS NOT NULL AND "
            "kdf_salt IS NOT NULL AND "
            "oob_verification_method = 'QR_PLUS_SAS' AND "
            "oob_verified_at_utc IS NOT NULL AND "
            "established_at_utc IS NOT NULL AND "
            "channel_key_ref IS NOT NULL)",
            name="ck_sync_pairings_active_evidence",
        ),
    )
    op.create_index(
        "uq_sync_pairings_active",
        "sync_pairings",
        ["peer_id", "sync_generation_id"],
        unique=True,
        sqlite_where=sa.text("status = 'ACTIVE'"),
    )

    # 10. Criar sync_peer_stream_checkpoints
    op.create_table(
        "sync_peer_stream_checkpoints",
        sa.Column("peer_id", sa.String(64), sa.ForeignKey("sync_peers.peer_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("sync_generation_id", sa.String(36), sa.ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("origin_device_id", sa.String(64), nullable=False),
        sa.Column("last_acknowledged_custody_sequence", sa.Integer(), nullable=False, default=0),
        sa.Column("last_sent_sequence", sa.Integer(), nullable=False, default=0),
        sa.Column("updated_at_utc", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("peer_id", "sync_generation_id", "origin_device_id", name="pk_sync_peer_checkpoints"),
        sa.CheckConstraint("last_acknowledged_custody_sequence <= last_sent_sequence", name="ck_sync_checkpoints_mono"),
    )

    # 11. Criar sync_inbox_events
    op.create_table(
        "sync_inbox_events",
        sa.Column("inbox_event_id", sa.String(36), primary_key=True),
        sa.Column("event_id", sa.String(36), nullable=False),
        sa.Column("protocol_version", sa.Integer(), nullable=False),
        sa.Column("sync_generation_id", sa.String(36), sa.ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("origin_device_id", sa.String(64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(36), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("new_version", sa.Integer(), nullable=False),
        sa.Column("base_state_hash", sa.String(64), nullable=True),
        sa.Column("new_state_hash", sa.String(64), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("event_fingerprint", sa.String(64), nullable=False),
        sa.Column("resolution_metadata_json", sa.Text(), nullable=True),
        sa.Column("event_created_at_utc", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("received_at_utc", sa.DateTime(), nullable=False),
        sa.Column("applied_at_utc", sa.DateTime(), nullable=True),
        sa.Column("conflict_id", sa.String(36), nullable=True),
        sa.Column("resolution_event_id", sa.String(36), nullable=True),
        sa.Column("rejection_code", sa.String(64), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('RECEIVED', 'PENDING_DEPENDENCY', 'CONFLICT', 'APPLIED', 'SUPERSEDED', 'REJECTED')", name="ck_sync_inbox_status"),
        sa.CheckConstraint("new_version > base_version", name="ck_sync_inbox_version_mono"),
        sa.CheckConstraint("operation != 'CREATE' OR (base_version = 0 AND base_state_hash IS NULL)", name="ck_sync_inbox_create_base"),
        sa.CheckConstraint("operation NOT IN ('UPDATE', 'DELETE') OR (base_version >= 1 AND base_state_hash IS NOT NULL)", name="ck_sync_inbox_update_base"),
        sa.CheckConstraint("operation != 'RESOLUTION_UPDATE' OR (base_version >= 1 AND base_state_hash IS NOT NULL AND resolution_metadata_json IS NOT NULL)", name="ck_sync_inbox_res_meta"),
        sa.CheckConstraint("operation = 'RESOLUTION_UPDATE' OR resolution_metadata_json IS NULL", name="ck_sync_inbox_res_meta_exclusive"),
        sa.CheckConstraint("status != 'CONFLICT' OR conflict_id IS NOT NULL", name="ck_sync_inbox_conflict_id"),
        sa.CheckConstraint("status != 'SUPERSEDED' OR resolution_event_id IS NOT NULL", name="ck_sync_inbox_superseded_res"),
        sa.CheckConstraint("status != 'APPLIED' OR applied_at_utc IS NOT NULL", name="ck_sync_inbox_applied_time"),
        sa.CheckConstraint("status != 'REJECTED' OR rejection_code IS NOT NULL", name="ck_sync_inbox_rejected_code"),
    )
    op.create_index(
        "uq_sync_inbox_causal",
        "sync_inbox_events",
        ["sync_generation_id", "origin_device_id", "sequence"],
        unique=True,
    )
    op.create_index(
        "uq_sync_inbox_event_id",
        "sync_inbox_events",
        ["event_id"],
        unique=True,
    )
    op.create_index(
        "ix_sync_inbox_status_seq",
        "sync_inbox_events",
        ["status", "sync_generation_id", "origin_device_id", "sequence"],
        unique=False,
    )

    # 12. Criar sync_entity_heads
    op.create_table(
        "sync_entity_heads",
        sa.Column("sync_generation_id", sa.String(36), sa.ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(36), nullable=False),
        sa.Column("revision_kind", sa.String(16), nullable=False),
        sa.Column("origin_device_id", sa.String(64), nullable=True),
        sa.Column("event_id", sa.String(36), nullable=True),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("entity_version", sa.Integer(), nullable=False),
        sa.Column("state_hash", sa.String(64), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("sync_generation_id", "entity_type", "entity_id", name="pk_sync_entity_heads"),
        sa.CheckConstraint("revision_kind IN ('BASELINE', 'EVENT')", name="ck_sync_entity_heads_kind"),
        sa.CheckConstraint("revision_kind != 'BASELINE' OR (origin_device_id IS NULL AND event_id IS NULL AND sequence = 0)", name="ck_sync_entity_heads_baseline"),
        sa.CheckConstraint("revision_kind != 'EVENT' OR (origin_device_id IS NOT NULL AND event_id IS NOT NULL AND sequence >= 1)", name="ck_sync_entity_heads_event"),
    )

    # 13. Criar sync_conflicts
    op.create_table(
        "sync_conflicts",
        sa.Column("conflict_id", sa.String(36), primary_key=True),
        sa.Column("sync_generation_id", sa.String(36), sa.ForeignKey("sync_generations.generation_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(36), nullable=False),
        sa.Column("predecessor_l_kind", sa.String(16), nullable=False),
        sa.Column("predecessor_l_origin_device_id", sa.String(64), nullable=True),
        sa.Column("predecessor_l_event_id", sa.String(36), nullable=True),
        sa.Column("predecessor_l_sequence", sa.Integer(), nullable=False),
        sa.Column("predecessor_l_entity_version", sa.Integer(), nullable=False),
        sa.Column("predecessor_l_state_hash", sa.String(64), nullable=False),
        sa.Column("predecessor_l_payload_json", sa.Text(), nullable=False),
        sa.Column("predecessor_r_kind", sa.String(16), nullable=False),
        sa.Column("predecessor_r_origin_device_id", sa.String(64), nullable=True),
        sa.Column("predecessor_r_event_id", sa.String(36), nullable=True),
        sa.Column("predecessor_r_sequence", sa.Integer(), nullable=False),
        sa.Column("predecessor_r_entity_version", sa.Integer(), nullable=False),
        sa.Column("predecessor_r_state_hash", sa.String(64), nullable=False),
        sa.Column("predecessor_r_payload_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detected_at_utc", sa.DateTime(), nullable=False),
        sa.Column("resolved_by_event_id", sa.String(36), nullable=True),
        sa.Column("resolved_at_utc", sa.DateTime(), nullable=True),
        sa.Column("resolution_strategy", sa.String(32), nullable=True),
        sa.CheckConstraint("status IN ('OPEN', 'RESOLVED')", name="ck_sync_conflicts_status"),
        sa.CheckConstraint("predecessor_l_kind IN ('BASELINE', 'EVENT')", name="ck_sync_conflicts_pred_l_kind"),
        sa.CheckConstraint("predecessor_r_kind IN ('BASELINE', 'EVENT')", name="ck_sync_conflicts_pred_r_kind"),
        sa.CheckConstraint("predecessor_l_kind != 'BASELINE' OR (predecessor_l_origin_device_id IS NULL AND predecessor_l_event_id IS NULL AND predecessor_l_sequence = 0)", name="ck_sync_conflicts_pred_l_base"),
        sa.CheckConstraint("predecessor_l_kind != 'EVENT' OR (predecessor_l_origin_device_id IS NOT NULL AND predecessor_l_event_id IS NOT NULL AND predecessor_l_sequence >= 1)", name="ck_sync_conflicts_pred_l_ev"),
        sa.CheckConstraint("predecessor_r_kind != 'BASELINE' OR (predecessor_r_origin_device_id IS NULL AND predecessor_r_event_id IS NULL AND predecessor_r_sequence = 0)", name="ck_sync_conflicts_pred_r_base"),
        sa.CheckConstraint("predecessor_r_kind != 'EVENT' OR (predecessor_r_origin_device_id IS NOT NULL AND predecessor_r_event_id IS NOT NULL AND predecessor_r_sequence >= 1)", name="ck_sync_conflicts_pred_r_ev"),
        sa.CheckConstraint("status != 'RESOLVED' OR (resolved_by_event_id IS NOT NULL AND resolved_at_utc IS NOT NULL AND resolution_strategy IS NOT NULL)", name="ck_sync_conflicts_resolved"),
        sa.CheckConstraint("status != 'OPEN' OR (resolved_by_event_id IS NULL AND resolved_at_utc IS NULL AND resolution_strategy IS NULL)", name="ck_sync_conflicts_open"),
    )
    op.create_index(
        "ix_sync_conflicts_open_entity",
        "sync_conflicts",
        ["sync_generation_id", "entity_type", "entity_id"],
        unique=False,
        sqlite_where=sa.text("status = 'OPEN'"),
    )


def downgrade() -> None:
    # Validação defensiva fail-closed: não permitir downgrade se dados v0.9 já existirem
    bind = op.get_bind()

    # 1. Verificar se existe registro em sync_dataset_metadata
    has_dataset = bind.execute(sa.text("SELECT count(*) FROM sync_dataset_metadata")).scalar()
    if has_dataset and has_dataset > 0:
        raise RuntimeError(
            "Downgrade abortado: sync_dataset_metadata possui dados. "
            "Reverter para v0.8 destruiria o identificador e estado do dataset. Restaure a partir de backup."
        )

    # 2. Verificar se existem eventos protocol_version = 1 em sync_events
    has_v1_events = bind.execute(sa.text("SELECT count(*) FROM sync_events WHERE protocol_version = 1")).scalar()
    if has_v1_events and has_v1_events > 0:
        raise RuntimeError(
            "Downgrade abortado: sync_events possui eventos causais protocol_version = 1. "
            "Reverter para v0.8 causaria perda irreversível de histórico causal. Restaure a partir de backup."
        )

    # 3. Verificar se sync_inbox_events possui linhas
    has_inbox = bind.execute(sa.text("SELECT count(*) FROM sync_inbox_events")).scalar()
    if has_inbox and has_inbox > 0:
        raise RuntimeError(
            "Downgrade abortado: sync_inbox_events possui eventos registrados. "
            "Reverter causaria perda de histórico de sincronização. Restaure a partir de backup."
        )

    # 4. Verificar se sync_pairings possui linhas
    has_pairings = bind.execute(sa.text("SELECT count(*) FROM sync_pairings")).scalar()
    if has_pairings and has_pairings > 0:
        raise RuntimeError(
            "Downgrade abortado: sync_pairings possui histórico de emparelhamento registrado. "
            "Reverter causaria perda de autorização de canais. Restaure a partir de backup."
        )

    # Executar remoção reversível se estado for estritamente limpo/pré-ativação
    op.drop_index("ix_sync_conflicts_open_entity", table_name="sync_conflicts")
    op.drop_table("sync_conflicts")

    op.drop_table("sync_entity_heads")

    op.drop_index("ix_sync_inbox_status_seq", table_name="sync_inbox_events")
    op.drop_index("uq_sync_inbox_event_id", table_name="sync_inbox_events")
    op.drop_index("uq_sync_inbox_causal", table_name="sync_inbox_events")
    op.drop_table("sync_inbox_events")

    op.drop_table("sync_peer_stream_checkpoints")

    op.drop_index("uq_sync_pairings_active", table_name="sync_pairings")
    op.drop_table("sync_pairings")

    op.drop_table("sync_peers")
    op.drop_table("sync_origin_state")

    op.drop_index("uq_sync_generations_active", table_name="sync_generations")
    op.drop_table("sync_generations")

    op.drop_table("sync_dataset_metadata")
    op.drop_table("sync_sequence_counters")

    # Restaurar tabela de contadores legada para o nome original
    op.rename_table("sync_legacy_sequence_counters", "sync_sequence_counters")

    # Reconstruir sync_events para a estrutura 006
    op.execute("DROP INDEX IF EXISTS uq_sync_events_gen_origin_seq;")
    op.execute("DROP INDEX IF EXISTS uq_sync_events_legacy_dev_seq;")
    op.execute("DROP INDEX IF EXISTS ix_sync_events_entity;")
    op.execute("DROP INDEX IF EXISTS ix_sync_events_created;")

    with op.batch_alter_table("sync_events", recreate="always") as batch_op:
        batch_op.drop_constraint("ck_sync_events_v1_causal_fields", type_="check")
        batch_op.alter_column("origin_device_id", new_column_name="source_device_id", existing_type=sa.String(64))
        batch_op.drop_column("protocol_version")
        batch_op.drop_column("sync_generation_id")
        batch_op.alter_column("operation", type_=sa.String(16), existing_type=sa.String(32))
        batch_op.drop_column("base_state_hash")
        batch_op.drop_column("new_state_hash")
        batch_op.drop_column("event_fingerprint")
        batch_op.drop_column("resolution_metadata_json")

    op.create_index("uq_sync_events_device_seq", "sync_events", ["source_device_id", "sequence"], unique=True)
    op.create_index("ix_sync_events_entity", "sync_events", ["entity_type", "entity_id"], unique=False)
    op.create_index("ix_sync_events_created", "sync_events", ["created_at_utc"], unique=False)
