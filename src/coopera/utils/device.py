# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Identificação persistente e imutável do dispositivo local (COOPERA v0.8).

Garante que o identificador do nó (source_device_id) seja um UUID v4
gerado uma única vez na instalação/primeira execução, persistido no
diretório de dados da aplicação e mantido estável entre reinicializações,
atualizações e reboots do sistema operacional.
"""

import logging
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from coopera.domain.device_identity import (
    DAMAGED,
    MISSING,
    identity_file_problem_message,
    identity_inspection_problem_message,
    identity_schema_problem_message,
)
from coopera.domain.exceptions import SyncCausalError, SyncDeviceIdentityError
from coopera.utils.atomic_io import safe_create_temp_file
from coopera.utils.private_storage import ensure_private_dir

logger = logging.getLogger("coopera.device")


def _get_default_data_dir() -> Path:
    """Calcula o diretório de dados padrão sem depender de importação circular de config."""
    env_dir = os.environ.get("COOPERA_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "COOPERA"
    return Path.home() / ".coopera"


def _get_default_db_path(data_dir: Path) -> Path:
    env_db = os.environ.get("COOPERA_DB_PATH")
    if env_db:
        return Path(env_db)
    return data_dir / "coopera.db"


# Tabelas exclusivas da fundação v0.9 (migration 007); não inclui sync_sequence_counters (já presente na 006)
_V09_EXCLUSIVE_TABLES: frozenset[str] = frozenset(
    {
        "sync_dataset_metadata",
        "sync_generations",
        "sync_origin_state",
        "sync_peers",
        "sync_pairings",
        "sync_peer_stream_checkpoints",
        "sync_inbox_events",
        "sync_entity_heads",
        "sync_conflicts",
    }
)


def _database_has_existing_sync_state(db_path: Path) -> bool:
    """Verifica em modo estritamente read-only se o banco já possui estado de sincronização.

    Classifica revisão Alembic e conjunto completo de tabelas v0.9:
    - Revisão 007*: exige TODAS as tabelas exclusivas v0.9 antes de interpretar contagens vazias.
    - Revisão legada (<=006 ou ausente) sem nenhuma tabela exclusiva v0.9: retorna False.
    - Esquema v0.9 parcial/danificado ou erro de leitura: falha fechado (`SyncCausalError`).
    """
    if not db_path.is_file():
        return False
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        cur = conn.cursor()
        sorted_tables = sorted(_V09_EXCLUSIVE_TABLES)
        placeholders = ", ".join("?" for _ in sorted_tables)
        cur.execute(
            # A expansão contém somente marcadores ? e os valores são vinculados abaixo.
            f"SELECT name FROM sqlite_master WHERE type='table' AND name IN ({placeholders});",  # nosec B608  # noqa: S608
            sorted_tables,
        )
        found_v09_tables = {str(row[0]) for row in cur.fetchall()}

        has_alembic_table = (
            cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version';"
            ).fetchone()
            is not None
        )
        alembic_rev: str | None = None
        if has_alembic_table:
            rev_row = cur.execute("SELECT version_num FROM alembic_version LIMIT 1;").fetchone()
            alembic_rev = str(rev_row[0]) if rev_row and rev_row[0] is not None else None

        is_v09_rev = alembic_rev is not None and alembic_rev.startswith("007")

        # Se há revisão 007* ou qualquer tabela exclusiva v0.9, exige esquema v0.9 íntegro
        if is_v09_rev or found_v09_tables:
            if found_v09_tables != _V09_EXCLUSIVE_TABLES:
                raise SyncDeviceIdentityError(identity_schema_problem_message())
            cur.execute("SELECT COUNT(*) FROM sync_generations;")
            gens = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM sync_pairings;")
            pairs = int(cur.fetchone()[0])
            return (gens + pairs) > 0

        # Banco novo ou em revisão legada (001..006) sem tabelas exclusivas v0.9
        return False
    except SyncCausalError:
        raise
    except Exception as exc:
        raise SyncDeviceIdentityError(identity_inspection_problem_message()) from exc
    finally:
        if conn is not None:
            conn.close()


def get_or_create_device_id(
    data_dir: Path | None = None,
    override_id: str | None = None,
    db_path: Path | None = None,
) -> str:
    """Retorna o identificador persistente do dispositivo (UUID v4).

    Prioridades e regras:
    1. Se `override_id` for fornecido, utiliza diretamente (para testes controlados).
    2. Se a variável de ambiente `COOPERA_DEVICE_ID` estiver definida, utiliza-a.
    3. Caso contrário, localiza o arquivo `device_id` no diretório de dados (`data_dir`).
    4. Se o arquivo existir e contiver UUID v4 válido, retorna o valor existente.
    5. Se o arquivo estiver ausente ou corrompido em uma estação cujo banco já possui
       gerações ou pareamentos registrados, falha fechado (`DEVICE_ID_RECOVERY_REQUIRED`)
       em vez de regenerar silenciosamente uma nova identidade.
    6. Em instalação nova (sem estado de sincronização no banco), gera novo UUID v4,
       persiste atomicamente com `fsync` + `os.replace` e retorna.
    """
    if override_id and override_id.strip():
        return override_id.strip()

    env_id = os.environ.get("COOPERA_DEVICE_ID")
    if env_id and env_id.strip():
        return env_id.strip()

    target_dir = Path(data_dir) if data_dir is not None else _get_default_data_dir()
    effective_db = Path(db_path) if db_path is not None else _get_default_db_path(target_dir)
    device_file = target_dir / "device_id"

    if device_file.exists():
        try:
            content = device_file.read_text(encoding="utf-8").strip()
            # Validação estrita de UUID v4
            parsed = uuid.UUID(content, version=4)
            return str(parsed)
        except Exception as exc:
            if _database_has_existing_sync_state(effective_db):
                raise SyncDeviceIdentityError(identity_file_problem_message(DAMAGED)) from exc
            logger.warning(
                "Arquivo de identificação do dispositivo corrompido (%s): %s. "
                "Criando backup e gerando novo identificador.",
                device_file,
                exc,
            )
            timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
            backup_file = target_dir / f"device_id.corrupted.{timestamp}"
            try:
                device_file.rename(backup_file)
            except Exception as rename_exc:
                logger.error("Falha ao renomear arquivo corrompido: %s", rename_exc)  # noqa: TRY400 - a causa vai na mensagem
    elif _database_has_existing_sync_state(effective_db):
        raise SyncDeviceIdentityError(identity_file_problem_message(MISSING))

    # Instalação sem estado prévio de sync: gera e publica novo UUID v4 atomicamente
    return _publish_new_device_id(target_dir)


def renew_device_id(data_dir: Path | None = None) -> str:
    """Troca a identidade deste computador por uma nova e guarda a anterior em ``device_id.anterior.<data>``.

    Só para o posto que voltou de uma cópia e vai aderir de novo (27/12/2026): com a identidade de antes, ele
    repetiria números que a estação principal já viu. Quem chama confere a situação da base.
    """
    if os.environ.get("COOPERA_DEVICE_ID", "").strip():
        raise SyncDeviceIdentityError(
            "A identidade deste computador está fixada na configuração do Windows (COOPERA_DEVICE_ID) e não pode ser "
            "trocada por aqui. Nada foi alterado."
        )
    target_dir = Path(data_dir) if data_dir is not None else _get_default_data_dir()
    device_file = target_dir / "device_id"
    if device_file.exists():
        kept = target_dir / f"device_id.anterior.{datetime.now(UTC).strftime('%Y%m%d_%H%M%S_%f')}"
        kept.write_bytes(device_file.read_bytes())
    return _publish_new_device_id(target_dir)


def _publish_new_device_id(target_dir: Path) -> str:
    device_file = target_dir / "device_id"
    ensure_private_dir(target_dir)  # S09: pasta nova só para o usuário atual
    new_device_id = str(uuid.uuid4())
    fd, tmp_name = safe_create_temp_file(target_dir, prefix=".device_id_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new_device_id)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, device_file)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    logger.info("Identificador persistente do dispositivo inicializado: %s", new_device_id)
    return new_device_id
