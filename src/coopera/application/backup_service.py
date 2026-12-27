# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para criação consistente de cópias de segurança (.coopera-backup).

Utiliza a SQLite Online Backup API (sqlite3.Connection.backup) para gerar snapshots
atômicos e íntegros sem bloqueio de leituras e sem riscos de corrupção em modo WAL.
"""

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from coopera.application.backup_encryption_service import BackupEncryptionService, seal_package
from coopera.application.backup_workspace import remove_unfinished_copies, work_folder
from coopera.application.dtos import BackupHealthDTO, BackupMetadataDTO, format_backup_datetime
from coopera.application.session_context import SessionContext
from coopera.application.sync.keystore import KeyStoreUnavailableError, get_default_channel_keystore
from coopera.application.sync.spoke_join import SPOKE_JOIN_AUDIT_ENTITY
from coopera.config import config
from coopera.domain.backup_exceptions import InvalidBackupArchiveError
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.backup.archive import MAX_UNCOMPRESSED_BYTES, BackupArchive
from coopera.infrastructure.backup.encrypted_file import (
    is_encrypted_backup,
    read_encrypted_header,
    read_summary,
    verify_file,
)
from coopera.infrastructure.backup.validator import (
    BACKUP_HMAC_KEY_REF,
    CURRENT_BACKUP_FORMAT_VERSION,
    CURRENT_SCHEMA_VERSION,
    BackupValidator,
    compute_backup_metadata_hmac,
)
from coopera.infrastructure.database.connection import DatabaseManager, get_session_factory
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.utils.atomic_io import safe_create_temp_file

logger = logging.getLogger(__name__)

_QUARANTINE_FILE_RE = re.compile(r"^([0-9a-f]{64})\.coopera-data$")


def current_quarantine_dir() -> Path:
    """Pasta da quarentena de recuperação (lida na hora, para respeitar a configuração ativa)."""
    from coopera.application.sync import management_service

    return management_service.recovery_quarantine_dir()


def collect_quarantine_copies(work_dir: Path) -> tuple[list[tuple[str, Path]], dict]:
    """Copia para ``work_dir`` as cópias guardadas cujo conteúdo confere com o nome (SHA-256).

    Decisão do responsável pelo produto (4/12/2026, "Quarentena no backup"): o backup leva as
    devoluções guardadas, para que uma restauração em outro computador (ou depois de perder a
    pasta) não deixe a recuperação sem elas. Cópias danificadas não entram e são contadas no
    manifesto (``skipped_damaged``); arquivos com outro nome são ignorados.
    """
    source = current_quarantine_dir()
    files: list[tuple[str, Path]] = []
    listed: list[dict] = []
    damaged = 0
    if source.is_dir():
        work_dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(source.iterdir()):
            match = _QUARANTINE_FILE_RE.fullmatch(path.name)
            if not match or not path.is_file():
                continue
            copy = work_dir / path.name
            shutil.copyfile(path, copy)
            if hashlib.sha256(copy.read_bytes()).hexdigest() != match.group(1):
                damaged += 1
                copy.unlink(missing_ok=True)
                continue
            files.append((match.group(1), copy))
            listed.append({"sha256": match.group(1), "size_bytes": copy.stat().st_size})
    return files, {"files": listed, "skipped_damaged": damaged}


def expected_quarantine_digests(metadata: dict) -> set[str]:
    """SHA-256 das cópias de quarentena declaradas no manifesto (ausente: backup sem quarentena)."""
    section = metadata.get("recovery_quarantine")
    if section is None:
        return set()
    files = section.get("files") if isinstance(section, dict) else None
    if not isinstance(files, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("sha256"), str)
            or not _QUARANTINE_FILE_RE.fullmatch(f"{item['sha256']}.coopera-data") for item in files):
        raise InvalidBackupArchiveError("Lista de cópias de quarentena inválida no manifesto do backup.")
    digests = {item["sha256"] for item in files}
    if len(digests) != len(files):
        raise InvalidBackupArchiveError("Lista de cópias de quarentena repetida no manifesto do backup.")
    return digests


def place_quarantine_copies(extracted: dict[str, Path]) -> dict[str, int]:
    """Recoloca na pasta da quarentena as cópias extraídas (já conferidas pelo SHA-256).

    Só acrescenta: cópia igual já presente fica como está; arquivo com o mesmo nome e conteúdo
    diferente (danificado) é renomeado para ``.danificada-<id>`` e a cópia boa toma o lugar.
    Nada é apagado. Cada arquivo é gravado por temporário + troca atômica.
    """
    import uuid

    directory = current_quarantine_dir()
    summary = {"placed": 0, "already_present": 0, "repaired": 0}
    if not extracted:
        return summary
    directory.mkdir(parents=True, exist_ok=True)
    for digest, source in sorted(extracted.items()):
        target = directory / f"{digest}.coopera-data"
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                summary["already_present"] += 1
                continue
            os.replace(target, directory / f"{digest}.coopera-data.danificada-{uuid.uuid4().hex[:8]}")
            summary["repaired"] += 1
        else:
            summary["placed"] += 1
        fd, tmp_name = safe_create_temp_file(directory, prefix=".coopera_qrt_", suffix=".tmp")
        os.close(fd)
        try:
            shutil.copyfile(source, tmp_name)
            os.replace(tmp_name, target)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise
    return summary


def _summary_bytes(metadata: dict) -> bytes:
    """Resumo da cópia cifrada: o manifesto sem a lista da quarentena, que pode ser longa."""
    summary = {k: v for k, v in metadata.items() if k not in {"recovery_quarantine", "integrity"}}
    return json.dumps(summary, ensure_ascii=False).encode("utf-8")


def verify_copy(path: Path, encryption: BackupEncryptionService) -> tuple[dict | None, str | None]:
    """Como ``read_copy_summary``, mas lê a cópia inteira e recusa a que estiver danificada."""
    return read_copy_summary(path, encryption, whole=True)


def read_copy_summary(
    path: Path, encryption: BackupEncryptionService, *, whole: bool = False
) -> tuple[dict | None, str | None]:
    """Metadados para a lista de cópias e o código da folha, se a cópia for cifrada.

    Metadados ``None``: cópia cifrada cuja chave não está neste computador. ``whole`` lê o arquivo todo.
    """
    if not is_encrypted_backup(path):
        return (BackupArchive.verify_content if whole else BackupArchive.read_metadata)(path), None
    header = read_encrypted_header(path)
    key = encryption.stored_key_for(header)
    if key is None:
        return None, header.key_label
    summary = json.loads((verify_file if whole else read_summary)(path, key).decode("utf-8"))
    if not isinstance(summary, dict):
        raise InvalidBackupArchiveError("O resumo da cópia de segurança cifrada é inválido.")
    return summary, header.key_label


def copy_moment(path: Path, metadata: dict | None) -> datetime:
    """Quando a cópia foi feita, no horário deste computador: a data gravada dentro dela.

    A data do arquivo muda quando ele é baixado ou trazido de outro lugar, e uma cópia antiga passaria por
    nova. Ela só vale quando falta a de dentro ou quando é mais antiga (cópia feita com o relógio adiantado):
    na dúvida, é melhor fazer uma cópia a mais.
    """
    modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).astimezone()
    try:
        created = datetime.fromisoformat(str((metadata or {}).get("created_at_utc", "")).strip())
        return min((created if created.tzinfo else created.replace(tzinfo=UTC)).astimezone(), modified)
    except (ValueError, OverflowError, OSError):  # sem data, ou uma que o Windows não converte (ano 1 ou 9999)
        return modified


def _newest_first(moment: datetime) -> tuple[bool, datetime]:
    """Ordem das cópias: a datada no futuro foi feita com o relógio errado e fica atrás de todas."""
    return moment <= datetime.now(UTC) + timedelta(days=1), moment


def _fingerprint(metadata: dict) -> str:
    """Impressão digital do banco copiado; vazia se o resumo não a traz."""
    return str((metadata.get("database") or {}).get("sha256") or "").lower()


def _copies_of_this_database() -> set[str]:
    """Impressões digitais das cópias feitas destes dados, ou restauradas neles, segundo a auditoria.

    A auditoria mora no próprio banco. Uma cópia de outro computador não está nela, nem as feitas depois da
    cópia que foi restaurada: nenhuma dessas guarda os dados atuais. As de antes da última adesão à Sede
    também não, porque a adesão troca os dados e mantém a auditoria. O nome do arquivo não conta: pode ser
    trocado. Sem conseguir ler a auditoria, nenhuma cópia é dada como em dia, e a tela de cópias abre.
    """
    try:
        with get_session_factory()() as session:  # fechada aqui: aberta, atrasaria a troca do banco na restauração
            records = AuditRepository(session=session).details_of(("DatabaseBackup", SPOKE_JOIN_AUDIT_ENTITY))
    except SQLAlchemyError:
        logger.exception("Não foi possível ler o registro das cópias de segurança.")
        return set()
    joined = max(
        (log.timestamp for log, details in records if details.get("event") == "JOIN_PACKAGE_ACCEPTED"), default=None
    )
    return {
        str(details["sha256"]).lower() for log, details in records
        if log.action in (AuditAction.BACKUP_CREATED, AuditAction.BACKUP_RESTORED)
        and details.get("sha256") and (joined is None or log.timestamp > joined)
    }


def _place_without_overwriting(tmp_name: str, target: Path) -> Path:
    """Põe a cópia pronta no destino; se o nome já existe, usa ``nome_2``, ``nome_3``... (R35).

    Duas cópias no mesmo segundo tinham o mesmo nome, e a segunda apagava a primeira sem aviso.
    """
    for number in range(1, 1000):
        candidate = target if number == 1 else target.with_name(f"{target.stem}_{number}{target.suffix}")
        if candidate.exists():
            continue
        try:
            os.rename(tmp_name, candidate)  # no Windows, recusa se outro programa criou o nome agora
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError(f"Já existem cópias demais com o nome {target.name} nesta pasta. Escolha outra pasta.")


class BackupService:
    """Orquestra a criação segura de arquivos .coopera-backup."""

    MAX_BACKUP_ARCHIVE_BYTES = MAX_UNCOMPRESSED_BYTES  # 2 GiB alinhado ao limite de restauração
    BACKUP_STALE_DAYS = 7
    AUTO_BACKUP_PREFIX = "auto_backup_"

    @classmethod
    def inspect_backup_health(
        cls,
        *,
        backup_dir: str | Path | None = None,
        reference_date: date | None = None,
        stale_days: int = BACKUP_STALE_DAYS,
    ) -> BackupHealthDTO:
        """Inspeciona a pasta de backups locais e informa se a cópia mais recente está desatualizada.

        Só conta a cópia destes dados. A de outro computador, mesmo recente, não protege os daqui e só
        aparece em ``other_copies_count``.
        """
        # A-N09 (Inc 186): guarda própria, a mesma da lista de backups.
        SessionContext.require_any_permission(Permission.BACKUP_CREATE, Permission.BACKUP_RESTORE)
        target_dir = Path(backup_dir) if backup_dir else config.backups_dir
        ref = reference_date or date.today()
        invalid_count = other_count = 0
        encryption = BackupEncryptionService()
        entries = [
            entry for entry in (target_dir.iterdir() if target_dir.is_dir() else ())
            if entry.name.endswith(".coopera-backup") and not entry.is_symlink() and entry.is_file()
        ]
        ours = _copies_of_this_database() if entries else set()
        copies: list[tuple[tuple[bool, datetime], Path]] = []
        for entry in entries:
            try:
                meta, _sheet = read_copy_summary(entry, encryption)
                if meta is None:
                    other_count += 1  # cifrada por outra instalação
                    continue
                BackupValidator.validate_metadata(meta, allow_previous_schema=True)
                if _fingerprint(meta) not in ours:
                    other_count += 1
                    continue
                copies.append((_newest_first(copy_moment(entry, meta)), entry))
            except Exception:
                invalid_count += 1
        # L-01 (24/12/2026): a data "em dia" vem da cópia mais nova que abre inteira. Só ela é lida até o
        # fim; das mais antigas basta o resumo, para a tela não esperar a leitura de todas.
        copies.sort(reverse=True)
        while copies:
            try:
                read_copy_summary(copies[0][1], encryption, whole=True)
                break
            except Exception:
                invalid_count += 1
                copies.pop(0)

        if not copies:
            return BackupHealthDTO(
                has_backup=False,
                last_backup_date=None,
                days_since_last_backup=None,
                is_stale=True,
                stale_threshold_days=stale_days,
                backups_count=0,
                invalid_backups_count=invalid_count,
                other_copies_count=other_count,
            )

        trusted_date, last_moment = copies[0][0]
        last_date = last_moment.date()
        days_since = max(0, (ref - last_date).days)
        return BackupHealthDTO(
            has_backup=True,
            last_backup_date=last_date,
            days_since_last_backup=days_since,
            is_stale=not trusted_date or days_since >= stale_days,
            stale_threshold_days=stale_days,
            backups_count=len(copies),
            invalid_backups_count=invalid_count,
            other_copies_count=other_count,
        )

    def get_backup_health(
        self,
        *,
        backup_dir: str | Path | None = None,
        reference_date: date | None = None,
        stale_days: int = BACKUP_STALE_DAYS,
    ) -> BackupHealthDTO:
        """Retorna o estado de atualização dos backups locais exigindo BACKUP_CREATE."""
        SessionContext.require_permission(Permission.BACKUP_CREATE)
        return self.inspect_backup_health(
            backup_dir=backup_dir,
            reference_date=reference_date,
            stale_days=stale_days,
        )

    def create_auto_backup_if_stale(
        self,
        *,
        destination_dir: str | Path | None = None,
        reference_date: date | None = None,
        stale_days: int = BACKUP_STALE_DAYS,
        max_auto_backups: int = 5,
    ) -> BackupMetadataDTO | None:
        """Cria um backup automático quando não há cópia recente e aplica retenção apenas nos automáticos."""
        SessionContext.require_permission(Permission.BACKUP_CREATE)
        dest_dir = Path(destination_dir) if destination_dir else config.backups_dir
        health = self.inspect_backup_health(
            backup_dir=dest_dir,
            reference_date=reference_date,
            stale_days=stale_days,
        )
        if not health.is_stale:
            return None

        # Escolhidas antes de criar a nova: ela nunca entra na lista, e nada sai se a criação falhar.
        surplus = self._own_automatic_copies(dest_dir)[max_auto_backups - 1:] if max_auto_backups >= 1 else []
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        filename = f"{self.AUTO_BACKUP_PREFIX}{stamp}_{secrets.token_hex(2)}.coopera-backup"
        created = self.create_backup(
            destination_dir=dest_dir,
            custom_filename=filename,
        )

        for old_file in surplus:
            old_file.unlink(missing_ok=True)

        return created

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        coop_repo: CooperativeRepository | None = None,
        db_path: str | Path | None = None,
        encryption: BackupEncryptionService | None = None,
    ):
        self.coop_repo = coop_repo or CooperativeRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.coop_repo.session)
        self._db_path = Path(db_path) if db_path else None
        self.encryption = encryption or BackupEncryptionService(audit_repo=self.audit_repo)

    def _own_automatic_copies(self, folder: Path) -> list[Path]:
        """Cópias automáticas que a limpeza pode apagar, da mais nova para a mais antiga.

        Só entram as que a auditoria registra como feitas aqui. A trazida de outro computador fica e não
        ocupa vaga: pode ser a única que restou dele.
        """
        def order(path: Path) -> tuple[bool, datetime]:
            try:
                metadata = read_copy_summary(path, self.encryption)[0]
            except Exception:
                metadata = None  # danificada: vale a data do arquivo
            return _newest_first(copy_moment(path, metadata))

        own = [
            path for path in (folder.iterdir() if folder.is_dir() else ())
            if path.name.startswith(self.AUTO_BACKUP_PREFIX) and path.name.endswith(".coopera-backup")
            and not path.is_symlink() and path.is_file()
            and self.audit_repo.list_for_entity("DatabaseBackup", path.name, AuditAction.BACKUP_CREATED)
        ]
        return sorted(own, key=order, reverse=True)

    def cooperative_display_name(self) -> str:
        """Nome da cooperativa como aparece na cópia e na folha de recuperação."""
        coop = self.coop_repo.get_current()
        return (coop.trade_name or coop.legal_name) if coop else config.default_cooperative_name

    def create_backup(
        self,
        destination_dir: str | Path | None = None,
        custom_filename: str | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> BackupMetadataDTO:
        """Cria um arquivo .coopera-backup consistente e validado."""
        SessionContext.require_permission(Permission.BACKUP_CREATE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        # Antes de qualquer trabalho: com a proteção ligada, sem a chave não há cópia.
        recovery_key = self.encryption.active_key()

        dest_dir = Path(destination_dir) if destination_dir else config.backups_dir
        dest_dir.mkdir(parents=True, exist_ok=True)

        # 1. Testa permissão de escrita e espaço no destino
        self._check_destination_writable_and_space(dest_dir)

        now_utc = datetime.now(UTC)
        now_local = datetime.now()  # noqa: DTZ005 - nome do arquivo na hora local do usuário
        timestamp_str = now_local.strftime("%Y%m%d_%H%M%S")
        filename = self._validate_safe_filename(
            custom_filename or f"coopera_backup_{timestamp_str}.coopera-backup"
        )
        resolved_dest = dest_dir.resolve()
        final_package_path = (resolved_dest / filename).resolve()
        if not final_package_path.is_relative_to(resolved_dest):
            raise ValidationError(f"Caminho de backup fora do diretório autorizado: '{filename}'.")

        # 2. Cria diretório de trabalho temporário local
        with work_folder("coopera_bkp_") as temp_dir:
            temp_db = temp_dir / "snapshot.sqlite"
            local_package = temp_dir / filename

            # 3. Snapshot via SQLite Online Backup API a partir do banco ativo
            self._create_online_backup_snapshot(temp_db, progress_callback)

            # 3b. Cópias guardadas da quarentena de recuperação (copiadas e conferidas no temporário)
            quarantine_files, quarantine_meta = collect_quarantine_copies(temp_dir / "quarentena")

            # 4. Valida integridade e obtém contagens a partir do snapshot
            BackupValidator.validate_sqlite_database(temp_db, just_taken=True)
            counts = self._extract_snapshot_counts(temp_db)
            db_sha256 = BackupValidator.calculate_sha256(temp_db)
            db_size = temp_db.stat().st_size

            # 5. Obtém dados da cooperativa
            coop = self.coop_repo.get_current()
            coop_name = self.cooperative_display_name()

            metadata_dict = {
                "backup_format_version": CURRENT_BACKUP_FORMAT_VERSION,
                "app_version": config.version,
                "schema_version": CURRENT_SCHEMA_VERSION,
                "created_at_utc": now_utc.isoformat(),
                "created_at_local": now_local.strftime("%Y-%m-%d %H:%M:%S"),
                "cooperative": {
                    "trade_name": coop_name,
                    "legal_name": coop.legal_name if coop else "",
                    "cnpj": coop.cnpj if coop else "",
                },
                "database": {
                    "sha256": db_sha256,
                    "size_bytes": db_size,
                    "counts": counts,
                },
                "recovery_quarantine": quarantine_meta,
            }

            # Autenticação HMAC-SHA256 com chave protegida fora do pacote (Windows DPAPI KeyStore)
            try:
                keystore = get_default_channel_keystore()
                keys = keystore.load_channel_keys(BACKUP_HMAC_KEY_REF)
                if keys is None:
                    hmac_key = secrets.token_bytes(32)
                    keystore.store_channel_keys(BACKUP_HMAC_KEY_REF, hmac_key, hmac_key)
                else:
                    hmac_key = keys[0]
                metadata_dict["integrity"] = {
                    "algorithm": "HMAC-SHA256",
                    "key_ref": BACKUP_HMAC_KEY_REF,
                    "hmac_sha256": compute_backup_metadata_hmac(hmac_key, metadata_dict),
                }
            except KeyStoreUnavailableError:
                if sys.platform == "win32":
                    raise

            # 6. Empacota e valida localmente (garantindo o mesmo teto aceito na restauração)
            BackupArchive.create_package(temp_db, metadata_dict, local_package, quarantine_files)
            BackupArchive.validate_structure(local_package)
            if recovery_key is not None:
                sealed_package = Path(temp_dir) / "cifrada.tmp"
                seal_package(
                    local_package, sealed_package, recovery_key, _summary_bytes(metadata_dict),
                    work_dir=Path(temp_dir),
                )
                local_package = sealed_package
            package_size = local_package.stat().st_size
            if package_size > self.MAX_BACKUP_ARCHIVE_BYTES:
                raise InvalidBackupArchiveError(
                    f"O pacote de backup gerado ({package_size} bytes) excede o limite máximo suportado "
                    f"para restauração ({self.MAX_BACKUP_ARCHIVE_BYTES} bytes)."
                )

            # 7. Gravação atômica do pacote validado no destino final (temp no mesmo diretório, sem trocar cópia existente)
            remove_unfinished_copies(final_package_path.parent)
            fd, tmp_dest_name = safe_create_temp_file(
                final_package_path.parent,
                prefix=".coopera_bkp_",
                suffix=".tmp",
            )
            os.close(fd)
            try:
                shutil.copy2(local_package, tmp_dest_name)
                final_package_path = _place_without_overwriting(tmp_dest_name, final_package_path)
                filename = final_package_path.name
            except Exception:
                try:
                    os.unlink(tmp_dest_name)
                except OSError:
                    pass
                raise

        dto = BackupMetadataDTO(
            file_path=str(final_package_path),
            file_name=filename,
            file_size_bytes=final_package_path.stat().st_size,
            created_at_utc=now_utc.isoformat(),
            created_at_local=now_local.strftime("%d/%m/%Y %H:%M:%S"),
            app_version=config.version,
            schema_version=CURRENT_SCHEMA_VERSION,
            backup_format_version=CURRENT_BACKUP_FORMAT_VERSION,
            cooperative_name=coop_name,
            sha256_hash=db_sha256,
            members_count=counts.get("members", 0),
            productions_count=counts.get("production_records", 0),
            sales_count=counts.get("sales", 0),
            transactions_count=counts.get("financial_transactions", 0),
            costs_count=counts.get("production_costs", 0),
            recovery_sheet_code=recovery_key.label if recovery_key else None,
        )

        # 8. Registra evento na trilha de auditoria
        self.audit_repo.log(
            action=AuditAction.BACKUP_CREATED,
            entity_name="DatabaseBackup",
            entity_id=filename,
            user=operator_name,
            user_id=operator_id,
            details={
                "file_path": str(final_package_path),
                "file_size": dto.formatted_size,
                "sha256": db_sha256,
                "members": dto.members_count,
                "recovery_sheet": dto.recovery_sheet_code,
            },
            session=self.coop_repo.session,
        )
        self.coop_repo.session.commit()

        return dto

    def list_available_backups(self, backup_dir: str | Path | None = None) -> list[BackupMetadataDTO]:
        """Lista cópias de segurança existentes no diretório especificado ou padrão."""
        SessionContext.require_any_permission(Permission.BACKUP_CREATE, Permission.BACKUP_RESTORE)
        target_dir = Path(backup_dir) if backup_dir else config.backups_dir
        if not target_dir.exists():
            return []

        ranked_backups: list[tuple[float, int, str, BackupMetadataDTO]] = []
        for file in target_dir.glob("*.coopera-backup"):
            if file.is_symlink() or not file.is_file():
                continue
            try:
                # S06 (Inc 158): só os metadados; o banco é descompactado apenas na restauração.
                meta, sheet_code = read_copy_summary(file, self.encryption)
                if meta is None:
                    ranked_backups.append(self._locked_entry(file, sheet_code))
                    continue
                BackupValidator.validate_metadata(meta, allow_previous_schema=True)
                db_info = meta.get("database", {})
                counts = db_info.get("counts", {})
                coop_info = meta.get("cooperative", {})
                stat_info = file.stat()
                created_utc_raw = meta.get("created_at_utc", "")
                created_ts = stat_info.st_mtime
                if isinstance(created_utc_raw, str) and created_utc_raw.strip():
                    try:
                        parsed_utc = datetime.fromisoformat(created_utc_raw.strip())
                        created_ts = parsed_utc.timestamp()
                    except ValueError:
                        created_ts = stat_info.st_mtime

                dto = BackupMetadataDTO(
                    file_path=str(file),
                    file_name=file.name,
                    file_size_bytes=stat_info.st_size,
                    created_at_utc=created_utc_raw,
                    created_at_local=format_backup_datetime(meta.get("created_at_local", "")),
                    app_version=meta.get("app_version", ""),
                    schema_version=meta.get("schema_version", ""),
                    backup_format_version=meta.get("backup_format_version", 1),
                    cooperative_name=coop_info.get("trade_name", "Cooperativa"),
                    sha256_hash=db_info.get("sha256", ""),
                    members_count=counts.get("members", 0),
                    productions_count=counts.get("production_records", 0),
                    sales_count=counts.get("sales", 0),
                    transactions_count=counts.get("financial_transactions", 0),
                    costs_count=counts.get("production_costs", 0),
                    recovery_sheet_code=sheet_code,
                )
                ranked_backups.append((created_ts, stat_info.st_mtime_ns, file.name, dto))
            except Exception:  # noqa: S112 - arquivo ilegível fica fora da listagem
                # Arquivos corrompidos ou não conformes são ignorados na listagem
                continue

        # J8-07: ordenação cronológica (cópia mais recente primeiro, independente do prefixo)
        ranked_backups.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        return [item[3] for item in ranked_backups]

    @staticmethod
    def _locked_entry(file: Path, sheet_code: str | None) -> tuple[float, int, str, BackupMetadataDTO]:
        """Cópia cifrada sem chave neste computador: aparece na lista só com o que é público."""
        stat_info = file.stat()
        modified = datetime.fromtimestamp(stat_info.st_mtime, tz=UTC)
        dto = BackupMetadataDTO(
            file_path=str(file), file_name=file.name, file_size_bytes=stat_info.st_size,
            created_at_utc=modified.isoformat(),
            created_at_local=modified.astimezone().strftime("%d/%m/%Y %H:%M:%S"),
            app_version="", schema_version="", backup_format_version=CURRENT_BACKUP_FORMAT_VERSION,
            cooperative_name="", sha256_hash="",
            members_count=0, productions_count=0, sales_count=0, transactions_count=0, costs_count=0,
            recovery_sheet_code=sheet_code, is_locked=True,
        )
        return stat_info.st_mtime, stat_info.st_mtime_ns, file.name, dto

    def _create_online_backup_snapshot(
        self,
        target_path: Path,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> None:
        """Executa a cópia ponto-a-ponto via SQLite Online Backup API."""
        src_conn = DatabaseManager.create_raw_connection(self._db_path)
        dest_conn = sqlite3.connect(str(target_path))

        try:
            # No Python 3.14 / sqlite3, o callback de progresso recebe (status, remaining, total)
            def step_callback(status: int, remaining: int, total: int) -> None:
                if progress_callback:
                    progress_callback(remaining, total)

            # Executa backup atômico
            src_conn.backup(dest_conn, pages=250, progress=step_callback)
        finally:
            dest_conn.close()
            src_conn.close()

    def _extract_snapshot_counts(self, snapshot_path: Path) -> dict[str, int]:
        """Extrai contagens de registros a partir do snapshot isolado."""
        counts = {}
        conn = sqlite3.connect(str(snapshot_path))
        cursor = conn.cursor()
        tables = [
            ("members", "members"),
            ("production_records", "production_records"),
            ("sales", "sales"),
            ("financial_transactions", "financial_transactions"),
            ("production_costs", "production_costs"),
        ]
        for key, table in tables:
            try:
                # O identificador vem da lista constante de tabelas acima.
                cursor.execute(f"SELECT count(*) FROM {table} WHERE deleted_at IS NULL;")  # nosec B608  # noqa: S608
                counts[key] = cursor.fetchone()[0]
            except sqlite3.OperationalError:
                counts[key] = 0
        conn.close()
        return counts

    @staticmethod
    def _validate_safe_filename(filename: str) -> str:
        """Bloqueia Path Traversal, separadores de diretório e caracteres inválidos no nome do backup."""
        if not isinstance(filename, str) or not filename.strip():
            raise ValidationError("Nome do arquivo de backup inválido ou vazio.")
        if "\x00" in filename or "/" in filename or "\\" in filename or ":" in filename:
            raise ValidationError(f"Nome de arquivo de backup contém caracteres proibidos: '{filename}'.")
        if filename in {".", ".."} or ".." in Path(filename).parts or Path(filename).name != filename:
            raise ValidationError("O nome do arquivo da cópia de segurança não pode ter \"..\".")
        return filename

    def _check_destination_writable_and_space(self, dest_dir: Path, min_free_mb: int = 50) -> None:
        """Verifica se o destino suporta escrita e possui espaço livre suficiente."""
        # 1. Teste de permissão de escrita
        probe_file = dest_dir / f".coopera_write_test_{secrets.token_hex(4)}"  # nome único: duas cópias ao mesmo tempo
        try:
            probe_file.write_text("ok", encoding="utf-8")
            probe_file.unlink(missing_ok=True)
        except Exception as exc:
            raise PermissionError(f"Sem permissão de escrita na unidade/pasta de destino: {dest_dir}") from exc

        # 2. Teste de espaço em disco
        usage = shutil.disk_usage(dest_dir)
        free_mb = usage.free / (1024 * 1024)
        if free_mb < min_free_mb:
            free_text = f"{free_mb:.1f}".replace(".", ",")
            raise OSError(
                f"Espaço insuficiente na unidade de destino ({free_text} MB livres). "
                f"Mínimo necessário: {min_free_mb} MB."
            )
