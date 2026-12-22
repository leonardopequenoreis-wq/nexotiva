# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cooperative state without invented default and the real pairing verification method (C1-a, C3-a).

Revision ID: 020_cooperative_state_and_pairing_method
Revises: 019_contract_links_acceptance_and_origins
Create Date: 2026-12-11

Decisões do responsável pelo produto (11/12/2026):

- C1-a: ``cooperatives.state`` deixa de ser ``NOT NULL DEFAULT 'PA'`` (migração 001) e passa a
  anulável e sem padrão, como já está no modelo. O "sem UF" gravado como '' vira NULL. Quem já tem
  "PA" continua com "PA": não há como saber se foi escolha ou o padrão antigo.
- C3-a: o pareamento ativo aceita a verificação ``JOIN_CODE`` (o código de adesão, método realmente
  usado) além de ``QR_PLUS_SAS``, e qualquer método gravado precisa ser um desses. Pareamentos cujo
  próprio histórico (``transcript_json``) diz ``"method": "JOIN_CODE"`` e que estavam gravados como
  ``QR_PLUS_SAS`` são corrigidos; a correção fica numa linha da auditoria.

No SQLite, mudar ``NOT NULL``/padrão e restrições CHECK exige refazer a tabela. As duas tabelas são
refeitas por SQL escrito por extenso (e não pelo modo ``batch``), para que nenhuma restrição se
perca. Nenhuma outra tabela aponta para elas. Ambas ficam só na estação: ``Cooperative`` não
sincroniza e os pareamentos são locais. A descida desfaz as duas mudanças ('' volta no lugar de
NULL; ``JOIN_CODE`` volta a ``QR_PLUS_SAS``).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "020_cooperative_state_and_pairing_method"
down_revision: str | Sequence[str] | None = "019_contract_links_acceptance_and_origins"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# --- C1: cooperatives ---

_COOP_COLUMNS = (
    "id, created_at, updated_at, deleted_at, version, device_id, sync_status, trade_name, legal_name, "
    "cnpj, address, city, state, phone, email, is_active, notes"
)


def _cooperatives_ddl(table: str, state_definition: str) -> str:
    return f"""CREATE TABLE {table} (
    id VARCHAR(36) NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    deleted_at DATETIME,
    version INTEGER DEFAULT '1' NOT NULL,
    device_id VARCHAR(64),
    sync_status VARCHAR(32) DEFAULT 'LOCAL_ONLY' NOT NULL,
    trade_name VARCHAR(200) NOT NULL,
    legal_name VARCHAR(200) NOT NULL,
    cnpj VARCHAR(20),
    address VARCHAR(255),
    city VARCHAR(100),
    state {state_definition},
    phone VARCHAR(30),
    email VARCHAR(100),
    is_active BOOLEAN DEFAULT '1' NOT NULL,
    notes TEXT,
    PRIMARY KEY (id),
    UNIQUE (cnpj)
)"""


def _rebuild_cooperatives(state_definition: str, state_expression: str) -> None:
    op.execute(_cooperatives_ddl("cooperatives_rebuild", state_definition))
    select_columns = _COOP_COLUMNS.replace("state,", f"{state_expression},")
    # SQL montado só com constantes deste arquivo (lista de colunas e expressão fixa da UF),
    # sem nenhum valor vindo do usuário ou do banco: o aviso B608 do Bandit não se aplica.
    op.execute(f"INSERT INTO cooperatives_rebuild ({_COOP_COLUMNS}) SELECT {select_columns} FROM cooperatives")  # nosec B608
    op.execute("DROP TABLE cooperatives")
    op.execute("ALTER TABLE cooperatives_rebuild RENAME TO cooperatives")


# --- C3: sync_pairings ---

_PAIRING_COLUMNS = (
    "pairing_id, peer_id, sync_generation_id, channel_epoch, status, peer_ephemeral_key, transcript_json, "
    "transcript_hash, local_transcript_signature, peer_transcript_signature, kdf_salt, kdf_version, "
    "oob_verification_method, oob_verified_at_utc, established_at_utc, closed_at_utc, channel_key_ref, "
    "created_at_utc"
)
NEW_METHOD_RULE = "oob_verification_method IN ('QR_PLUS_SAS', 'JOIN_CODE')"
OLD_METHOD_RULE = "oob_verification_method = 'QR_PLUS_SAS'"


def _pairings_ddl(table: str, active_method_rule: str, *, with_method_check: bool) -> str:
    method_check = (
        "    CONSTRAINT ck_sync_pairings_oob_method CHECK "
        f"(oob_verification_method IS NULL OR {NEW_METHOD_RULE}),\n"
        if with_method_check
        else ""
    )
    return f"""CREATE TABLE {table} (
    pairing_id VARCHAR(36) NOT NULL,
    peer_id VARCHAR(64) NOT NULL,
    sync_generation_id VARCHAR(36) NOT NULL,
    channel_epoch INTEGER NOT NULL,
    status VARCHAR(20) NOT NULL,
    peer_ephemeral_key VARCHAR(128),
    transcript_json TEXT,
    transcript_hash VARCHAR(64),
    local_transcript_signature VARCHAR(128),
    peer_transcript_signature VARCHAR(128),
    kdf_salt VARCHAR(64),
    kdf_version INTEGER NOT NULL,
    oob_verification_method VARCHAR(32),
    oob_verified_at_utc DATETIME,
    established_at_utc DATETIME,
    closed_at_utc DATETIME,
    channel_key_ref VARCHAR(128),
    created_at_utc DATETIME NOT NULL,
    PRIMARY KEY (pairing_id),
    CONSTRAINT ck_sync_pairings_status CHECK (status IN ('PENDING', 'ACTIVE', 'SUPERSEDED', 'REVOKED', 'RECOVERY_REQUIRED')),
    CONSTRAINT ck_sync_pairings_epoch CHECK (channel_epoch >= 1),
    CONSTRAINT ck_sync_pairings_active_evidence CHECK (status != 'ACTIVE' OR (peer_ephemeral_key IS NOT NULL AND transcript_json IS NOT NULL AND transcript_hash IS NOT NULL AND local_transcript_signature IS NOT NULL AND peer_transcript_signature IS NOT NULL AND kdf_salt IS NOT NULL AND {active_method_rule} AND oob_verified_at_utc IS NOT NULL AND established_at_utc IS NOT NULL AND channel_key_ref IS NOT NULL)),
{method_check}    FOREIGN KEY(peer_id) REFERENCES sync_peers (peer_id) ON DELETE RESTRICT,
    FOREIGN KEY(sync_generation_id) REFERENCES sync_generations (generation_id) ON DELETE RESTRICT
)"""


def _rebuild_pairings(active_method_rule: str, *, with_method_check: bool, method_expression: str) -> None:
    op.execute("DROP INDEX IF EXISTS uq_sync_pairings_active")
    op.execute(_pairings_ddl("sync_pairings_rebuild", active_method_rule, with_method_check=with_method_check))
    select_columns = _PAIRING_COLUMNS.replace("oob_verification_method,", f"{method_expression},")
    # Mesma situação: colunas e expressão do método vêm só de constantes deste arquivo.
    op.execute(f"INSERT INTO sync_pairings_rebuild ({_PAIRING_COLUMNS}) SELECT {select_columns} FROM sync_pairings")  # nosec B608
    op.execute("DROP TABLE sync_pairings")
    op.execute("ALTER TABLE sync_pairings_rebuild RENAME TO sync_pairings")
    op.execute(
        "CREATE UNIQUE INDEX uq_sync_pairings_active ON sync_pairings (peer_id, sync_generation_id) "
        "WHERE status = 'ACTIVE'"
    )


_CORRECTABLE = (
    "oob_verification_method = 'QR_PLUS_SAS' AND json_valid(transcript_json) "
    "AND json_extract(transcript_json, '$.method') = 'JOIN_CODE'"
)


def upgrade() -> None:
    # C1-a
    _rebuild_cooperatives("VARCHAR(2)", "NULLIF(state, '')")

    # C3-a: a regra nova primeiro, depois a correção pelo próprio histórico, auditada.
    _rebuild_pairings(NEW_METHOD_RULE, with_method_check=True, method_expression="oob_verification_method")
    bind = op.get_bind()
    corrected = [
        row[0]
        for row in bind.execute(
            # Semgrep: _CORRECTABLE é condição fixa definida neste arquivo; nada vem do usuário.
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
            sa.text(f"SELECT pairing_id FROM sync_pairings WHERE {_CORRECTABLE} ORDER BY pairing_id")
        )
    ]
    if corrected:
        # Semgrep: _CORRECTABLE é condição fixa definida neste arquivo; nada vem do usuário.
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
        bind.execute(sa.text(f"UPDATE sync_pairings SET oob_verification_method = 'JOIN_CODE' WHERE {_CORRECTABLE}"))
        bind.execute(
            sa.text(
                "INSERT INTO audit_logs (id, timestamp, user, action, entity_name, entity_id, details_json) "
                "VALUES (:id, :ts, 'sistema', 'UPDATE', 'SyncPairing', :entity_id, :details)"
            ),
            {
                "id": str(uuid.uuid4()),
                "ts": datetime.now(UTC).replace(tzinfo=None),
                "entity_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"nexotiva:migration:{revision}")),
                "details": json.dumps(
                    {
                        "migration": revision,
                        "field": "oob_verification_method",
                        "from": "QR_PLUS_SAS",
                        "to": "JOIN_CODE",
                        "reason": "o histórico do próprio pareamento registra a adesão por código",
                        "corrected_pairings": len(corrected),
                        "pairing_ids": corrected,
                    },
                    ensure_ascii=False,
                ),
            },
        )


def downgrade() -> None:
    _rebuild_pairings(
        OLD_METHOD_RULE,
        with_method_check=False,
        method_expression=(
            "CASE WHEN oob_verification_method = 'JOIN_CODE' THEN 'QR_PLUS_SAS' ELSE oob_verification_method END"
        ),
    )
    _rebuild_cooperatives("VARCHAR(2) DEFAULT 'PA' NOT NULL", "COALESCE(state, '')")
