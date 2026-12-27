# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Coordenador de restauração transacional e segura de cópias de segurança.

Implementa o fluxo completo: validação em staging no mesmo filesystem, bloqueio
de manutenção com drenagem de escritas, Safety Snapshot prévio, substituição atômica,
limpeza de WAL/SHM, validação completa pós-troca, auditoria, invalidação compulsória
de sessão (SessionContext.clear) e rollback automático em caso de falha.
"""

import hashlib
import hmac
import json
import logging
import os
import shutil
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coopera.application.backup_encryption_service import BackupEncryptionService
from coopera.application.backup_service import expected_quarantine_digests, place_quarantine_copies
from coopera.application.backup_workspace import work_folder
from coopera.application.dtos import RestoreAccountsDTO, RestoreResultDTO, format_backup_datetime
from coopera.application.session_context import SessionContext
from coopera.application.sync.keystore import KeyStoreUnavailableError, get_default_channel_keystore
from coopera.domain.backup_exceptions import (
    ChecksumMismatchError,
    CorruptDatabaseError,
    InvalidBackupArchiveError,
    RestoreFailedError,
)
from coopera.domain.exceptions import CooperaDomainError, InvalidCredentialsError
from coopera.domain.value_objects import AuditAction, Permission, UserRole
from coopera.infrastructure.backup.archive import MAX_UNCOMPRESSED_BYTES, BackupArchive
from coopera.infrastructure.backup.encrypted_file import (
    RecoveryKey,
    decrypt_file,
    is_encrypted_backup,
    read_encrypted_header,
)
from coopera.infrastructure.backup.validator import (
    BACKUP_HMAC_KEY_REF,
    CURRENT_SCHEMA_VERSION,
    RESTORABLE_PREVIOUS_SCHEMAS,
    BackupValidator,
    verify_backup_metadata_hmac,
)
from coopera.infrastructure.database.connection import DatabaseManager, MaintenanceState
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.security.password_hasher import PasswordHasher
from coopera.utils.formatting import distinct_labels
from coopera.utils.gc_policy import collect_garbage
from coopera.utils.storage_failure import StorageFailure, storage_failure

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RestoreConsultModeDTO:
    """Se a base fica em modo de consulta depois de restaurar **esta** cópia.

    ``required`` usa a condição da própria restauração (``_current_generation``); ``None`` quando a
    cópia não deixou conferir. ``stations``: estações que precisarão confirmar a recuperação.
    """

    required: bool | None
    stations: tuple[str, ...] = ()


@dataclass(frozen=True)
class RestoreCandidateDTO:
    """Resultado da inspeção usado pela confirmação da restauração."""

    metadata: dict[str, Any]
    archive_sha256: str
    accounts: RestoreAccountsDTO
    consult_mode: RestoreConsultModeDTO = RestoreConsultModeDTO(required=None)


def _readonly_sqlite_uri(db_path: Path) -> str:
    """URI só de leitura do SQLite com o caminho codificado.

    C-15 (Inc 182): ``f"file:{caminho}?mode=ro"`` quebrava com ``#`` ou ``?`` no caminho (o resto
    virava fragmento ou parâmetro) e a base era dada como ilegível.
    """
    return f"{Path(db_path).absolute().as_uri()}?mode=ro"


def _count_active_accounts(db_path: Path) -> tuple[int | None, int | None]:
    """Conta operadores e administradores ativos numa base SQLite, só em leitura."""
    try:
        conn = sqlite3.connect(_readonly_sqlite_uri(db_path), uri=True)
        try:
            users, admins = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(role = ?), 0) FROM users "
                "WHERE is_active = 1 AND deleted_at IS NULL",
                (UserRole.ADMINISTRADOR.value,),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None, None
    return int(users), int(admins)


def _plain_cause(exc: Exception) -> str:
    """A causa em português. "Danificado" fica de fora: aqui o erro pode ser do arquivo da cópia."""
    cause = None if isinstance(exc, CooperaDomainError) else storage_failure(exc)
    return cause.value if cause is not None and cause is not StorageFailure.DAMAGED else str(exc)


def _current_generation(conn: sqlite3.Connection) -> tuple[str, str | None] | None:
    """Geração atual da base: quando existe, restaurar a cópia bloqueia novos lançamentos."""
    return conn.execute(
        "SELECT g.generation_id,g.recovery_metadata_json FROM sync_dataset_metadata d "
        "JOIN sync_generations g ON g.generation_id=d.current_generation_id WHERE d.id=1"
    ).fetchone()


def _consult_mode_after_restore(db_path: Path) -> RestoreConsultModeDTO:
    """Prevê, só em leitura, o modo de consulta que ``restore_backup`` vai aplicar a esta cópia."""
    try:
        conn = sqlite3.connect(_readonly_sqlite_uri(db_path), uri=True)
        try:
            generation = _current_generation(conn)
            if generation is None:
                return RestoreConsultModeDTO(required=False)
            # Quem confirma é quem já pareou nesta geração e não foi revogado (``recovery_readiness``).
            peers = conn.execute(
                "SELECT DISTINCT p.peer_id, p.device_name FROM sync_peers p "
                "JOIN sync_pairings q ON q.peer_id=p.peer_id "
                "WHERE q.sync_generation_id=? AND p.status<>'REVOKED' AND q.status<>'REVOKED' "
                "AND (q.established_at_utc IS NOT NULL OR q.status='ACTIVE') ORDER BY p.device_name",
                (generation[0],),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return RestoreConsultModeDTO(required=None)
    return RestoreConsultModeDTO(required=True, stations=tuple(distinct_labels(peers).values()))


ADMIN_LOCKOUT_MESSAGE = (
    "Esta cópia de segurança tem operadores cadastrados, mas nenhum Administrador ativo. "
    "Restaurá-la deixaria o Nexotiva sem ninguém que possa entrar e administrá-lo. Nada foi restaurado."
)


def _refuse_copy_without_active_admin(db_path: Path) -> None:
    """Recusa a cópia que travaria o login: operadores sem nenhum Administrador ativo (Inc 166).

    Mesma regra de ``AuthService.check_system_initialization_status``: base sem nenhum operador
    abre a primeira instalação; com operadores, exige ao menos um Administrador ativo e não
    excluído. Base ilegível é recusada, nunca presumida segura.
    """
    try:
        conn = sqlite3.connect(_readonly_sqlite_uri(db_path), uri=True)
        try:
            total, admins = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(role = ? AND is_active = 1 AND deleted_at IS NULL), 0) "
                "FROM users",
                (UserRole.ADMINISTRADOR.value,),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise InvalidBackupArchiveError(
            "Não foi possível conferir os operadores da cópia de segurança. Nada foi restaurado."
        ) from exc
    if total and not admins:
        raise InvalidBackupArchiveError(ADMIN_LOCKOUT_MESSAGE)


UNVERIFIED_PASSWORD_MESSAGE = (
    "Para restaurar uma cópia de outra instalação, confirme a sua senha de acesso. "  # noqa: S105 - mensagem ao usuário, não é senha
    "A senha informada não confere ou não foi informada."
)


class RestoreCoordinator:
    """Orquestrador atômico de restauração com proteção contra condições de corrida e rollback."""

    DEFAULT_MAX_SAFETY_SNAPSHOTS = 5
    MAX_BACKUP_ARCHIVE_BYTES = MAX_UNCOMPRESSED_BYTES  # 2 GiB alinhado ao formato de backup

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        active_db_path: str | Path | None = None,
        max_safety_snapshots: int = DEFAULT_MAX_SAFETY_SNAPSHOTS,
        encryption: BackupEncryptionService | None = None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self._active_db_path = Path(active_db_path) if active_db_path else None
        self._max_safety_snapshots = max(1, int(max_safety_snapshots))
        self.encryption = encryption or BackupEncryptionService(audit_repo=self.audit_repo)

    def _open_private_package(
        self, archive: Path, tmp_dir: Path, recovery_phrase: str | None
    ) -> tuple[Path, RecoveryKey | None]:
        """Decifra a cópia privada, se for cifrada. Devolve o pacote e a chave vinda da frase digitada."""
        if not is_encrypted_backup(archive):
            return archive, None
        key, from_phrase = self.encryption.key_for_restore(read_encrypted_header(archive), recovery_phrase)
        opened = tmp_dir / "aberta.coopera-backup"
        decrypt_file(archive, opened, key, max_bytes=self.MAX_BACKUP_ARCHIVE_BYTES)
        return opened, key if from_phrase else None

    def _adopt_recovery_key(self, key: RecoveryKey | None) -> str | None:
        """Depois de restaurar com a frase, a mesma folha protege as próximas cópias daqui."""
        if key is None:
            return None
        try:
            return key.label if self.encryption.adopt_after_restore(key) else None
        except Exception:
            # A base já foi restaurada: a falha aqui não pode desfazê-la nem parecer que ela falhou.
            logger.exception("Não foi possível guardar a chave de recuperação depois da restauração.")
            return None

    @classmethod
    def _copy_archive_bounded_and_hash(cls, src: Path, dst: Path) -> str:
        """Copia o pacote para arquivo privado com limite de leitura e calcula SHA-256 em streaming."""
        hasher = hashlib.sha256()
        total = 0
        try:
            with open(src, "rb") as fin, open(dst, "wb") as fout:
                while chunk := fin.read(64 * 1024):
                    total += len(chunk)
                    if total > cls.MAX_BACKUP_ARCHIVE_BYTES:
                        raise InvalidBackupArchiveError(
                            f"Pacote de backup excede o limite máximo permitido ({cls.MAX_BACKUP_ARCHIVE_BYTES} bytes)."
                        )
                    hasher.update(chunk)
                    fout.write(chunk)
        except Exception:
            dst.unlink(missing_ok=True)
            raise
        return hasher.hexdigest()

    def inspect_backup_with_digest(
        self, backup_path: str | Path, *, recovery_phrase: str | None = None
    ) -> tuple[dict[str, Any], str]:
        """Inspeciona o pacote via cópia privada única e retorna (metadata, archive_sha256)."""
        candidate = self.inspect_restore_candidate(backup_path, recovery_phrase=recovery_phrase)
        return candidate.metadata, candidate.archive_sha256

    def inspect_restore_candidate(
        self, backup_path: str | Path, *, recovery_phrase: str | None = None
    ) -> RestoreCandidateDTO:
        """Inspeciona o pacote e conta os operadores da cópia e da base atual (S03, Inc 155).

        Cópia cifrada sem chave neste computador levanta ``RecoveryPhraseRequiredError`` até
        receber ``recovery_phrase``.
        """
        SessionContext.require_any_permission(Permission.BACKUP_CREATE, Permission.BACKUP_RESTORE)
        with work_folder("coopera_insp_") as tmp_dir:
            private_archive = Path(tmp_dir) / "package.coopera-backup"
            archive_sha256 = self._copy_archive_bounded_and_hash(Path(backup_path), private_archive)
            package, _phrase_key = self._open_private_package(private_archive, Path(tmp_dir), recovery_phrase)
            metadata, db_file = BackupArchive.extract_package(package, tmp_dir)
            BackupValidator.validate_metadata(metadata, allow_previous_schema=True)
            BackupValidator.validate_checksum(db_file, metadata["database"]["sha256"])
            self._validate_source_database(db_file, metadata)
            _refuse_copy_without_active_admin(db_file)  # avisa já na inspeção, antes da senha
            backup_users, backup_admins = _count_active_accounts(db_file)
            consult_mode = _consult_mode_after_restore(db_file)
        active_db = self._active_db_path or DatabaseManager.get_active_db_path()
        current_users, current_admins = _count_active_accounts(active_db)
        return RestoreCandidateDTO(
            metadata=metadata,
            archive_sha256=archive_sha256,
            accounts=RestoreAccountsDTO(
                backup_active_users=backup_users,
                backup_active_admins=backup_admins,
                current_active_users=current_users,
                current_active_admins=current_admins,
            ),
            consult_mode=consult_mode,
        )

    def _require_operator_password(self, active_db: Path, operator_password: str | None) -> None:
        """Confere a senha do operador conectado na base ativa, só em leitura (S03, Inc 155).

        C-14 (Inc 182; decisões "Contar como no login" e "Encerrar a sessão"): conta bloqueada não
        confere a senha e encerra a sessão; senha errada vai para a trilha e soma no limite do login.
        """
        from coopera.application.auth_service import AuthService

        auth = AuthService()
        auth.ensure_current_operator_not_locked()
        if not operator_password:
            raise InvalidCredentialsError(UNVERIFIED_PASSWORD_MESSAGE)
        user_id = SessionContext.get_current_user_id()
        try:
            conn = sqlite3.connect(_readonly_sqlite_uri(active_db), uri=True)
            try:
                row = conn.execute(
                    "SELECT password_hash FROM users WHERE id = ? AND is_active = 1 AND deleted_at IS NULL",
                    (user_id,),
                ).fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            row = None
        if row is None or not row[0] or not PasswordHasher.verify_password(operator_password, row[0]):
            auth.record_wrong_operator_password(event="unverified_restore")
            raise InvalidCredentialsError(UNVERIFIED_PASSWORD_MESSAGE)

    @staticmethod
    def _validate_source_database(path: Path, metadata: dict[str, Any]) -> None:
        schema_ver = metadata["schema_version"]
        if isinstance(schema_ver, str) and schema_ver in RESTORABLE_PREVIOUS_SCHEMAS:
            BackupValidator.validate_sqlite_database(path, expected_schema=schema_ver)
        else:
            BackupValidator.validate_sqlite_database(path)

    def inspect_backup(self, backup_path: str | Path) -> dict[str, Any]:
        """Inspeciona o pacote em diretório temporário isolado sem alterar o banco ativo."""
        metadata, _ = self.inspect_backup_with_digest(backup_path)
        return metadata

    @staticmethod
    def verify_backup_origin(metadata: dict[str, Any]) -> bool:
        """Verifica se o manifesto do backup possui assinatura HMAC válida pela chave local (DPAPI)."""
        try:
            keystore = get_default_channel_keystore()
            keys = keystore.load_channel_keys(BACKUP_HMAC_KEY_REF)
        except KeyStoreUnavailableError:
            return False
        if keys is None:
            return False
        return verify_backup_metadata_hmac(keys[0], metadata)

    @staticmethod
    def calculate_archive_sha256(backup_path: str | Path) -> str:
        """Calcula o SHA-256 integral do pacote .coopera-backup para vínculo anti-TOCTOU."""
        return BackupValidator.calculate_sha256(backup_path)

    def restore_backup(
        self,
        backup_path: str | Path,
        allow_unverified_origin: bool = False,
        expected_db_sha256: str | None = None,
        expected_archive_sha256: str | None = None,
        operator_password: str | None = None,
        recovery_phrase: str | None = None,
    ) -> RestoreResultDTO:
        """Executa a restauração atômica do backup com garantias completas de consistência.

        Cópia sem assinatura verificável neste computador exige ``allow_unverified_origin`` e a
        senha do operador conectado (S03, Inc 155): ela troca toda a base, inclusive os operadores.
        Abrir a cópia com a frase-senha não dispensa essa confirmação (decisão B4, 22/12/2026).
        """
        SessionContext.require_permission(Permission.BACKUP_RESTORE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        backup_file = Path(backup_path)
        active_db = self._active_db_path or DatabaseManager.get_active_db_path()
        db_dir = active_db.parent
        db_dir.mkdir(parents=True, exist_ok=True)

        recovery_dir = db_dir / "recovery"
        recovery_dir.mkdir(parents=True, exist_ok=True)

        staged_file = db_dir / f"coopera.restore.{uuid.uuid4().hex}.tmp"
        safety_snapshot_file: Path | None = None
        safety_snapshot_validated = False
        live_was_damaged = False
        damaged_file: Path | None = None
        active_db_modified = False
        disconnected = False

        # -------------------------------------------------------------
        # FASE 1: Cópia Privada, Inspeção e Staging no Mesmo Filesystem
        # -------------------------------------------------------------
        with work_folder("coopera_rst_") as tmp_dir:
            # Cópia privada única com limite defensivo e SHA-256 em streaming (elimina TOCTOU e DoS)
            private_archive = Path(tmp_dir) / "package.coopera-backup"
            actual_archive_sha256 = self._copy_archive_bounded_and_hash(backup_file, private_archive)

            if expected_archive_sha256 is not None and not hmac.compare_digest(
                actual_archive_sha256.strip().lower(),
                expected_archive_sha256.strip().lower(),
            ):
                raise ChecksumMismatchError(
                    "O pacote de cópia de segurança (arquivo ou manifesto) foi alterado após a inspeção inicial. "
                    "Selecione e confirme o arquivo novamente."
                )

            package, phrase_key = self._open_private_package(private_archive, Path(tmp_dir), recovery_phrase)
            metadata, extracted_db = BackupArchive.extract_package(package, tmp_dir)
            BackupValidator.validate_metadata(metadata, allow_previous_schema=True)
            manifest_db_sha256 = str(metadata["database"]["sha256"])
            BackupValidator.validate_checksum(extracted_db, manifest_db_sha256)

            # Vínculo anti-TOCTOU: garante que o artefato reaberto é idêntico ao inspecionado pelo operador
            if expected_db_sha256 is not None and not hmac.compare_digest(
                manifest_db_sha256.strip().lower(),
                expected_db_sha256.strip().lower(),
            ):
                raise ChecksumMismatchError(
                    "O arquivo de cópia de segurança foi modificado após a inspeção inicial. "
                    "Selecione e confirme o arquivo novamente."
                )

            origin_verified = self.verify_backup_origin(metadata)
            has_integrity_tag = isinstance(metadata.get("integrity"), dict) and bool(
                metadata["integrity"].get("hmac_sha256")
            )
            if not origin_verified and not allow_unverified_origin:
                if has_integrity_tag:
                    raise ChecksumMismatchError(
                        "Esta cópia de outra instalação possui assinatura gerada em outro computador ou conta. "
                        "Confirme explicitamente a procedência do arquivo e informe sua senha de acesso para restaurar."
                    )
                raise InvalidBackupArchiveError(
                    "Esta cópia de outra instalação não possui assinatura verificável neste computador. "
                    "Confirme explicitamente a procedência do arquivo e informe sua senha de acesso para restaurar."
                )
            if not origin_verified:
                self._require_operator_password(active_db, operator_password)

            self._validate_source_database(extracted_db, metadata)

            # Cópias guardadas da quarentena de recuperação: conferidas contra o manifesto assinado.
            quarantine_extracted = BackupArchive.extract_quarantine(package, Path(tmp_dir) / "quarentena")
            if set(quarantine_extracted) != expected_quarantine_digests(metadata):
                raise InvalidBackupArchiveError(
                    "As cópias de quarentena do backup não conferem com o manifesto. Nada foi restaurado."
                )

            # O pacote já foi verificado. Migre e invalide sessões na cópia privada.
            if metadata["schema_version"] in RESTORABLE_PREVIOUS_SCHEMAS:
                from coopera.infrastructure.database.migration_service import (
                    run_database_migrations,
                )

                run_database_migrations(db_url=f"sqlite:///{extracted_db.as_posix()}")
            conn = sqlite3.connect(extracted_db)
            try:
                with conn:
                    conn.execute("UPDATE users SET session_generation = ?", (str(uuid.uuid4()),))
                    generation = _current_generation(conn)
                    recovery_required = generation is not None
                    if generation is not None:
                        previous = generation[1]
                        try:
                            previous = json.loads(previous) if previous is not None else None
                        except (ValueError, TypeError):
                            pass  # Preserva também metadados legados que não sejam JSON válido.
                        recovery = {
                            "reason": "RESTORE_REQUIRES_RECOVERY",
                            "restored_at_utc": datetime.now(UTC).isoformat(),
                            "archive_sha256": actual_archive_sha256,
                            "previous_recovery_metadata": previous,
                        }
                        conn.execute(
                            "UPDATE sync_generations SET status='RECOVERY_INCOMPLETE',recovery_metadata_json=? WHERE generation_id=?",
                            (json.dumps(recovery, ensure_ascii=False), generation[0]),
                        )
            finally:
                conn.close()
            BackupValidator.validate_sqlite_database(extracted_db)
            # Inc 166: confere de novo na cópia já migrada, antes de qualquer troca da base.
            _refuse_copy_without_active_admin(extracted_db)

            # Copia para staged_file no MESMO diretório do banco ativo
            staged_file.unlink(missing_ok=True)
            shutil.copy2(extracted_db, staged_file)

            # Recoloca as cópias de quarentena antes da troca do banco: só acrescenta (nomes são o
            # SHA-256 do conteúdo), então uma restauração que falhe depois não deixa nada inconsistente.
            quarantine_summary = place_quarantine_copies(quarantine_extracted)

        try:
            with DatabaseManager.exclusive_maintenance_lock(active_db, timeout=10.0):
                try:
                    # ---------------------------------------------------------
                    # FASE 2: RESTORE_PREPARATION & Drenagem de Escritas
                    # ---------------------------------------------------------
                    DatabaseManager.set_maintenance_state(MaintenanceState.RESTORE_PREPARATION)
                    if not DatabaseManager.wait_for_active_writes_to_drain(timeout=10.0):
                        raise RestoreFailedError(
                            "Tempo esgotado aguardando conclusão de transações concorrentes."
                        )

                    # Gera Safety Snapshot consistente a partir do estado definitivo
                    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S_%f")  # noqa: DTZ005 - nome do arquivo na hora local
                    safety_snapshot_file = recovery_dir / f"coopera_pre_restore_{timestamp_str}.db"
                    self._create_safety_snapshot(safety_snapshot_file)
                    try:
                        BackupValidator.validate_sqlite_database(safety_snapshot_file)
                    except CorruptDatabaseError:
                        # A2 (26/12/2026): a base danificada é justamente a que precisa ser trocada, e exigir que
                        # ela esteja boa fechava a única saída. Se o dano for só da cópia de emergência, ou se a
                        # conferência não terminar (DatabaseNotCheckedError), a restauração para aqui, como antes.
                        if not self._live_database_is_damaged(active_db):
                            raise
                        logger.warning("A base em uso está danificada; a restauração segue e guarda o arquivo como está.")
                        live_was_damaged = True
                    safety_snapshot_validated = True

                    # ---------------------------------------------------------
                    # FASE 3: RESTORING & Substituição Física Atômica
                    # ---------------------------------------------------------
                    DatabaseManager.set_maintenance_state(MaintenanceState.RESTORING)
                    DatabaseManager.disconnect()
                    disconnected = True
                    if live_was_damaged:
                        damaged_file = self._keep_damaged_file(active_db, recovery_dir / f"coopera_danificada_{timestamp_str}.db")

                    # Substituição física atômica com tolerância a file locks no Windows
                    self._replace_file_with_retry(staged_file, active_db)
                    active_db_modified = True

                    # Remoção explícita de WAL e SHM anteriores com retry para locks Win32
                    wal_file = active_db.parent / f"{active_db.name}-wal"
                    shm_file = active_db.parent / f"{active_db.name}-shm"
                    self._unlink_with_retry(wal_file)
                    self._unlink_with_retry(shm_file)

                    # ---------------------------------------------------------
                    # FASE 4: VALIDATING & Bateria Completa no Banco Já Ativo
                    # ---------------------------------------------------------
                    DatabaseManager.set_maintenance_state(MaintenanceState.VALIDATING)
                    DatabaseManager.reconnect()
                    disconnected = False

                    # Executa validação direta no novo banco ativo
                    self._validate_active_database()

                    # Registra evento na auditoria do banco restaurado usando sessão fresca pós-reconexão
                    now_local_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")  # noqa: DTZ005 - texto da auditoria na hora local
                    with DatabaseManager.maintenance_internal_scope():
                        audit_session = DatabaseManager.get_session_factory()()
                        audit_session.info["coopera_maintenance_internal"] = True
                        try:
                            self.audit_repo.log(
                                action=AuditAction.BACKUP_RESTORED,
                                entity_name="DatabaseBackup",
                                entity_id=backup_file.name,
                                user=operator_name,
                                user_id=operator_id,
                                details={
                                    "backup_date": format_backup_datetime(metadata.get("created_at_local", "")),
                                    # Reconhece a cópia restaurada como cópia destes dados (BackupService).
                                    "sha256": metadata["database"]["sha256"],
                                    "schema_version": CURRENT_SCHEMA_VERSION,
                                    "safety_snapshot": str(safety_snapshot_file),
                                    "origin_verified": origin_verified,
                                    "opened_with_recovery_sheet": phrase_key.label if phrase_key else None,
                                    "recovery_quarantine": {
                                        **quarantine_summary, "in_backup": len(quarantine_extracted),
                                    },
                                },
                                session=audit_session,
                            )
                            audit_session.commit()
                        except Exception:
                            audit_session.rollback()
                            raise
                        finally:
                            audit_session.close()

                    # Rotação de Safety Snapshots antigos mantendo os mais recentes (RISCO-B-08)
                    self._prune_safety_snapshots(
                        recovery_dir,
                        keep_latest=self._max_safety_snapshots,
                        protected_path=safety_snapshot_file,
                    )

                    # ---------------------------------------------------------
                    # FASE 5: Invalidação de Sessão e Retorno ao Estado Normal
                    # ---------------------------------------------------------
                    DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)

                    # Invalidação compulsória da sessão do operador
                    SessionContext.clear()
                    adopted_sheet = self._adopt_recovery_key(phrase_key)

                    return RestoreResultDTO(
                        success=True,
                        adopted_recovery_sheet=adopted_sheet,
                        message=(
                            "Cópia restaurada em modo de consulta. Novos lançamentos e sincronização estão "
                            "bloqueados até concluir a recuperação. Entre de novo: a faixa amarela no alto da "
                            "janela mostra o próximo passo. "
                            "Preserve a cópia de emergência criada antes da restauração."
                            if recovery_required
                            else "Cópia de segurança restaurada com sucesso e validada integralmente."
                        ) + (
                            "\n\nA base que estava em uso tinha dano. O arquivo dela foi guardado como estava, na pasta "
                            f"“{recovery_dir.name}” dos dados do programa, com o nome {damaged_file.name}. Não apague: "
                            "ajuda técnica pode recuperar algo dele."
                            if damaged_file else ""
                        ) + (
                            f"\n\nAs próximas cópias deste computador também ficam protegidas pela folha "
                            f"de recuperação {adopted_sheet}."
                            if adopted_sheet else ""
                        ),
                        restored_at_local=now_local_str,
                        backup_date=format_backup_datetime(metadata.get("created_at_local", "")),
                        safety_snapshot_path=str(safety_snapshot_file),
                        quarantine_copies_in_backup=len(quarantine_extracted),
                        quarantine_copies_restored=quarantine_summary["placed"] + quarantine_summary["repaired"],
                    )

                except Exception as exc:
                    # ---------------------------------------------------------
                    # FASE 6: Rollback Automático SOMENTE após substituição física
                    # ---------------------------------------------------------
                    staged_file.unlink(missing_ok=True)

                    if (
                        active_db_modified
                        and safety_snapshot_validated
                        and safety_snapshot_file is not None
                        and safety_snapshot_file.exists()
                    ):
                        DatabaseManager.set_maintenance_state(MaintenanceState.ROLLING_BACK)
                        self._execute_rollback(safety_snapshot_file, active_db, check=not live_was_damaged)
                        DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)
                        SessionContext.clear()
                        raise RestoreFailedError(
                            "A restauração falhou e a base original foi recuperada com sucesso "
                            f"pela cópia de emergência. Motivo: {_plain_cause(exc)}"
                        ) from exc

                    # Falha antes da troca do banco ativo: preserva o banco original intacto
                    if (
                        not safety_snapshot_validated
                        and safety_snapshot_file is not None
                        and safety_snapshot_file.exists()
                    ):
                        safety_snapshot_file.unlink(missing_ok=True)
                    if disconnected:
                        DatabaseManager.reconnect()
                    DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)
                    raise RestoreFailedError(
                        "A restauração foi cancelada antes de substituir o banco de dados; "
                        f"a base original permanece intacta. Erro: {_plain_cause(exc)}"
                    ) from exc
        except RestoreFailedError:
            raise
        except Exception as exc:
            staged_file.unlink(missing_ok=True)
            DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)
            raise RestoreFailedError(
                "Não foi possível iniciar a restauração com exclusividade sobre o banco de dados; "
                f"a base original permanece intacta. Erro: {_plain_cause(exc)}"
            ) from exc

    def _create_safety_snapshot(self, target_snapshot_path: Path) -> None:
        """Cria o Safety Snapshot via SQLite Online Backup API."""
        src_conn = DatabaseManager.create_raw_connection(str(self._active_db_path) if self._active_db_path else None)
        dest_conn = sqlite3.connect(str(target_snapshot_path))
        try:
            src_conn.backup(dest_conn, pages=500)
        finally:
            dest_conn.close()
            src_conn.close()

    @staticmethod
    def _keep_damaged_file(active_db: Path, target: Path) -> Path:
        """Guarda o arquivo danificado byte a byte, com o ``-wal``: a cópia de emergência só leva o que o SQLite lê.

        Fica fora da rotação das cópias de emergência. Se não couber no disco, a restauração para antes da troca.
        """
        for suffix in ("", "-wal"):
            source = active_db.with_name(active_db.name + suffix)
            if source.exists():
                shutil.copy2(source, target.with_name(target.name + suffix))
        return target

    @staticmethod
    def _live_database_is_damaged(active_db: Path) -> bool:
        """Só com o dano comprovado. Conferência que não terminou sobe como erro e cancela a restauração."""
        try:
            BackupValidator.validate_sqlite_database(active_db)
        except CorruptDatabaseError:
            return True
        return False

    def _validate_active_database(self) -> None:
        """Executa validação completa de integridade diretamente no banco ativo."""
        conn = DatabaseManager.create_raw_connection(str(self._active_db_path) if self._active_db_path else None)
        cursor = conn.cursor()
        try:
            # 1. PRAGMA integrity_check
            cursor.execute("PRAGMA integrity_check;")
            res = cursor.fetchone()
            if not res or res[0] != "ok":
                raise RestoreFailedError(f"Banco ativo falhou no PRAGMA integrity_check: {res}")

            # 2. PRAGMA foreign_key_check
            cursor.execute("PRAGMA foreign_key_check;")
            fks = cursor.fetchall()
            if fks:
                raise RestoreFailedError(f"Banco ativo possui {len(fks)} violações de chave estrangeira.")

            # 3. Schema Version
            cursor.execute("SELECT version_num FROM alembic_version LIMIT 1;")
            v_row = cursor.fetchone()
            if not v_row or v_row[0] != CURRENT_SCHEMA_VERSION:
                raise RestoreFailedError("Schema do banco ativo divergente da versão suportada.")

            # 4. Consulta de Sanidade
            cursor.execute("SELECT count(*) FROM members WHERE deleted_at IS NULL;")
            _ = cursor.fetchone()
        finally:
            conn.close()

    @staticmethod
    def _is_transient_win32_lock_error(exc: OSError) -> bool:
        if isinstance(exc, PermissionError):
            return True
        return getattr(exc, "winerror", None) in {5, 32, 33}

    @classmethod
    def _replace_file_with_retry(
        cls,
        src: Path,
        dest: Path,
        max_attempts: int = 10,
        delay: float = 0.05,
        max_delay: float = 0.5,
    ) -> None:
        """Substitui o arquivo no disco com coleta de lixo (na thread principal) e backoff exponencial para handles Win32."""
        for attempt in range(max_attempts):
            try:
                os.replace(src, dest)
                return
            except OSError as exc:
                if not cls._is_transient_win32_lock_error(exc) or attempt == max_attempts - 1:
                    raise
                collect_garbage()
                time.sleep(min(max_delay, delay * (2**attempt)))

    @classmethod
    def _unlink_with_retry(
        cls,
        target: Path,
        max_attempts: int = 10,
        delay: float = 0.05,
        max_delay: float = 0.5,
    ) -> None:
        """Remove arquivo auxiliar (-wal/-shm) com coleta de lixo (na thread principal) e backoff exponencial para locks Win32."""
        for attempt in range(max_attempts):
            try:
                target.unlink(missing_ok=True)
                return
            except OSError as exc:
                if not cls._is_transient_win32_lock_error(exc) or attempt == max_attempts - 1:
                    raise
                collect_garbage()
                time.sleep(min(max_delay, delay * (2**attempt)))

    @staticmethod
    def _prune_safety_snapshots(
        recovery_dir: Path,
        *,
        keep_latest: int = DEFAULT_MAX_SAFETY_SNAPSHOTS,
        protected_path: Path | None = None,
    ) -> int:
        """Remove Safety Snapshots mais antigos além da cota de retenção, preservando os mais recentes."""
        snapshots = sorted(
            recovery_dir.glob("coopera_pre_restore_*.db"),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
        removed = 0
        protected_resolved = protected_path.resolve() if protected_path is not None else None
        for snap in snapshots[keep_latest:]:
            if protected_resolved is not None and snap.resolve() == protected_resolved:
                continue
            try:
                snap.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed

    def _execute_rollback(self, safety_snapshot_path: Path, active_db_path: Path, *, check: bool = True) -> None:
        """Reverte o banco ativo de volta para o Safety Snapshot preservando o snapshot original.

        ``check=False``: a base já estava danificada antes da restauração e volta como era.
        """
        rollback_staging = active_db_path.parent / f".rollback_{uuid.uuid4().hex}.tmp"
        try:
            DatabaseManager.disconnect()
            shutil.copy2(safety_snapshot_path, rollback_staging)
            self._replace_file_with_retry(rollback_staging, active_db_path)

            wal_file = active_db_path.parent / f"{active_db_path.name}-wal"
            shm_file = active_db_path.parent / f"{active_db_path.name}-shm"
            self._unlink_with_retry(wal_file)
            self._unlink_with_retry(shm_file)

            DatabaseManager.reconnect()
            if check:
                self._validate_active_database()
        except Exception as rb_exc:
            rollback_staging.unlink(missing_ok=True)
            raise RestoreFailedError(
                f"Erro catastrófico no rollback de emergência: {rb_exc}. "
                f"O arquivo original permanece preservado em: {safety_snapshot_path}. "
                "Reinicie o aplicativo após restaurar a cópia de segurança."
            ) from rb_exc
