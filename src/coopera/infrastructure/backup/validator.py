# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Validação de integridade, schemas e consistência relacional para cópias de segurança."""

import hashlib
import hmac
import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any

from coopera.config import config
from coopera.domain.backup_exceptions import (
    ChecksumMismatchError,
    CorruptDatabaseError,
    DatabaseNotCheckedError,
    IncompatibleSchemaError,
)
from coopera.utils.storage_failure import StorageFailure, storage_failure

logger = logging.getLogger(__name__)

# Versão do formato de backup esperado nesta versão
CURRENT_BACKUP_FORMAT_VERSION = 1

# Versão atual do schema Alembic do banco de dados
CURRENT_SCHEMA_VERSION = config.schema_version
PREVIOUS_RESTORABLE_SCHEMA = "007_sync_v09_foundation"
RESTORABLE_PREVIOUS_SCHEMAS = frozenset(
    {
        "007_sync_v09_foundation",
        "008_auth_session_protection",
        "009_performance_indexes_and_cpf_uniqueness",
        "010_inventory_history",
        # A03 (Inc 117): cópias das versões 0.9.1 a 0.9.3 voltam pela migração da cópia privada.
        "011_receiving",
        "012_receiving_inventory_bridge",
        "013_financial_titles",
        "014_contributions_and_commercial_modalities",
        "015_custody_auth_reservations_deliveries",
        "016_documents_and_bank_reconciliation",
        "017_contracts_supply_and_collection_points",
        # A05 (Inc 126): cópias da v0.9.4 (esquema 018) sobem para 019 na cópia privada.
        "018_price_fixation_quality_and_profiles",
        # C1/C3 (Inc 146): cópias feitas no esquema 019 sobem para 020 na cópia privada.
        "019_contract_links_acceptance_and_origins",
        "020_cooperative_state_and_pairing_method",
        # Inc 208: cópias do esquema 021 sobem para 022 (livro de baixas) na cópia privada.
        "021_sale_payment_progress",
        # Inc 209: cópias do esquema 022 sobem para 023 (estornos e conferências de baixas).
        "022_sale_payment_ledger",
        # Inc 211: cópias do esquema 023 sobem para 024 (metadados obrigatórios no livro de baixas).
        "023_sale_payment_reversals",
    }
)

BACKUP_HMAC_DOMAIN_PREFIX = b"COOPERA-BACKUP-HMAC-V1\x00"
BACKUP_HMAC_KEY_REF = "coopera_backup_integrity_v1"


def compute_backup_metadata_hmac(key: bytes, metadata: dict[str, Any]) -> str:
    """Calcula HMAC-SHA256 canônico sobre metadata.json (excluindo o campo 'integrity')."""
    core = {k: v for k, v in metadata.items() if k != "integrity"}
    canonical = json.dumps(core, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(key, BACKUP_HMAC_DOMAIN_PREFIX + canonical, hashlib.sha256).hexdigest()


def verify_backup_metadata_hmac(key: bytes, metadata: dict[str, Any]) -> bool:
    """Verifica a assinatura HMAC-SHA256 do backup em tempo constante."""
    integrity = metadata.get("integrity")
    if not isinstance(integrity, dict):
        return False
    received = integrity.get("hmac_sha256")
    if not isinstance(received, str) or not received:
        return False
    expected = compute_backup_metadata_hmac(key, metadata)
    return hmac.compare_digest(received, expected)


_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# C-15 (Inc 182): campos do manifesto que as telas mostram como texto.
_DISPLAY_TEXT_FIELDS = ("created_at_utc", "created_at_local", "app_version")


class BackupValidator:
    """Validador técnico de arquivos de banco de dados e metadados de backup."""

    @staticmethod
    def validate_display_fields(metadata: dict[str, Any]) -> None:
        """Recusa manifesto cujos campos mostrados na tela não são texto (C-15, Inc 182)."""
        cooperative = metadata.get("cooperative", {})
        trade_name = cooperative.get("trade_name", "") if isinstance(cooperative, dict) else ""
        if not isinstance(trade_name, str) or any(
            not isinstance(metadata.get(field, ""), str) for field in _DISPLAY_TEXT_FIELDS
        ):
            raise IncompatibleSchemaError(
                "Manifesto metadata.json com data, versão ou nome da cooperativa em formato inválido."
            )

    @staticmethod
    def calculate_sha256(file_path: str | Path) -> str:
        """Calcula o hash SHA-256 de um arquivo em blocos para verificação de integridade."""
        path = Path(file_path)
        hasher = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(1024 * 1024):
                hasher.update(chunk)
        return hasher.hexdigest()

    @staticmethod
    def validate_checksum(file_path: str | Path, expected_hash: str) -> None:
        """Compara o hash calculado do arquivo com o hash registrado no manifesto."""
        actual_hash = BackupValidator.calculate_sha256(file_path)
        if actual_hash.lower() != expected_hash.strip().lower():
            logger.warning(
                "Falha na verificação de integridade SHA-256 (%s): esperado='%s', obtido='%s'.",
                Path(file_path).name,
                expected_hash,
                actual_hash,
            )
            raise ChecksumMismatchError(
                "Falha na verificação de integridade: o arquivo da cópia de segurança foi alterado ou "
                "está corrompido. Escolha outra cópia de segurança íntegra."
            )

    @staticmethod
    def validate_metadata(metadata: dict[str, Any], *, allow_previous_schema: bool = False) -> None:
        """Valida a estrutura do manifesto e a compatibilidade estrita das versões."""
        format_ver = metadata.get("backup_format_version")
        if format_ver != CURRENT_BACKUP_FORMAT_VERSION:
            raise IncompatibleSchemaError(
                f"Versão de formato de backup incompatível: {format_ver}. "
                f"Versão suportada: {CURRENT_BACKUP_FORMAT_VERSION}."
            )

        schema_ver = metadata.get("schema_version")
        if schema_ver != CURRENT_SCHEMA_VERSION and not (
            allow_previous_schema and schema_ver in RESTORABLE_PREVIOUS_SCHEMAS
        ):
            logger.warning(
                "Schema incompatível no manifesto de backup: recebido='%s', esperado='%s'.",
                schema_ver,
                CURRENT_SCHEMA_VERSION,
            )
            raise IncompatibleSchemaError(
                "Esta cópia de segurança utiliza uma versão da estrutura do banco de dados "
                "diferente da versão atualmente suportada pelo Nexotiva. "
                "Atualize o programa ou escolha uma cópia compatível."
            )

        db_meta = metadata.get("database")
        if not isinstance(db_meta, dict) or "sha256" not in db_meta:
            raise IncompatibleSchemaError("Manifesto metadata.json não contém informações válidas do banco de dados.")
        # C-15 (Inc 182): resumo que não é texto quebrava a conferência e a tela.
        digest = db_meta["sha256"]
        if not isinstance(digest, str) or not _SHA256_HEX.fullmatch(digest.strip().lower()):
            raise IncompatibleSchemaError(
                "Manifesto metadata.json com resumo SHA-256 do banco em formato inválido."
            )
        BackupValidator.validate_display_fields(metadata)

        # Inc 166: partes opcionais que a tela de confirmação lê precisam ser objetos, se existirem.
        if not isinstance(db_meta.get("counts", {}), dict) or not isinstance(metadata.get("cooperative", {}), dict):
            raise IncompatibleSchemaError(
                "Manifesto metadata.json com dados da cooperativa ou contagens em formato inválido."
            )

    @staticmethod
    def validate_sqlite_database(
        sqlite_path: str | Path, *, expected_schema: str = CURRENT_SCHEMA_VERSION, just_taken: bool = False
    ) -> None:
        """Executa bateria de testes estruturais e relacionais no arquivo SQLite.

        ``just_taken``: a cópia acabou de sair da base em uso. Se ela tem dano, o dano está na base, e a mensagem
        não pode culpar a cópia (A2, 26/12/2026).
        """
        path = Path(sqlite_path)
        if not path.exists():
            raise FileNotFoundError(f"Arquivo de banco não encontrado: {path}")

        conn = sqlite3.connect(str(path), timeout=15.0)
        try:
            cursor = conn.cursor()

            # 0. S14 (Inc 158): nunca executar código guardado no esquema do arquivo recebido.
            cursor.execute("PRAGMA trusted_schema = OFF;")

            # 1. Rejeição de triggers ou views não autorizados em sqlite_master (anti-persistência
            # maliciosa) ANTES de ler qualquer tabela: uma view chamada ``alembic_version`` seria
            # executada pelo SELECT de versão abaixo.
            cursor.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('trigger', 'view');"
            )
            rogue_objects = cursor.fetchall()
            if rogue_objects:
                logger.warning("Objetos SQLite não autorizados na cópia de segurança: %s", rogue_objects)
                raise CorruptDatabaseError(
                    "A cópia de segurança contém elementos de banco não autorizados (triggers/views) "
                    "e foi recusada por segurança."
                )

            # 2. PRAGMA integrity_check
            cursor.execute("PRAGMA integrity_check;")
            rows = cursor.fetchall()
            if not rows or rows[0][0] != "ok":
                logger.warning("Falha no PRAGMA integrity_check da cópia de segurança: %s", rows)
                raise CorruptDatabaseError(
                    StorageFailure.DAMAGED.value if just_taken else
                    "A cópia de segurança falhou na verificação de integridade do banco de dados "
                    "e não pode ser restaurada."
                )

            # 3. PRAGMA foreign_key_check
            cursor.execute("PRAGMA foreign_key_check;")
            fk_violations = cursor.fetchall()
            if fk_violations:
                raise CorruptDatabaseError(
                    f"O banco de dados contém {len(fk_violations)} violações de integridade referencial."
                )

            # 4. Validação do schema interno via alembic_version
            cursor.execute(
                "SELECT version_num FROM alembic_version LIMIT 1;"
            )
            ver_row = cursor.fetchone()
            if not ver_row or ver_row[0] != expected_schema:
                actual_schema = ver_row[0] if ver_row else "nenhum"
                logger.warning(
                    "Versão interna do banco incompatível na cópia de segurança: obtida='%s', esperada='%s'.",
                    actual_schema,
                    expected_schema,
                )
                raise IncompatibleSchemaError(
                    "Esta cópia de segurança foi criada por uma versão incompatível do Nexotiva "
                    "e não pode ser restaurada automaticamente nesta versão."
                )

            # 5. Consulta simples de sanidade
            cursor.execute("SELECT count(*) FROM members WHERE deleted_at IS NULL;")
            _ = cursor.fetchone()

        except sqlite3.DatabaseError as exc:
            cause = storage_failure(exc)
            if cause is not None and cause is not StorageFailure.DAMAGED:
                # Arquivo preso ou disco cheio não é dano. Dizer que é mandaria trocar uma base boa por uma antiga.
                logger.warning("A conferência da cópia de segurança não terminou: %s", exc)
                raise DatabaseNotCheckedError(f"A conferência da cópia não terminou. {cause.value}") from exc
            logger.warning("Arquivo de banco SQLite corrompido na cópia de segurança: %s", exc)
            raise CorruptDatabaseError(
                StorageFailure.DAMAGED.value if just_taken else
                "O arquivo da cópia de segurança está corrompido ou não contém uma base de dados válida."
            ) from exc
        finally:
            conn.close()
