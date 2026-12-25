# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Proteção das cópias de segurança com frase-senha de recuperação (decisões B1 a B5, 22/12/2026).

Este serviço guarda a chave de recuperação no computador, protegida pela DPAPI do Windows, para a
cópia automática não depender de alguém digitar a frase. A frase nunca é gravada.

* **Uma chave ativa:** cifra as cópias novas. As anteriores ficam guardadas só para abrir as cópias
  antigas feitas com elas.
* **Sem queda silenciosa:** com a proteção ligada, uma chave que não abre impede a cópia. Gravar o
  arquivo legível sem ninguém perceber seria pior do que avisar que a cópia não saiu.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from coopera.application.backup_workspace import work_folder
from coopera.application.dtos import BackupEncryptionStatusDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.keystore import (
    KeyStoreUnavailableError,
    SecureChannelKeyStoreProtocol,
    get_default_channel_keystore,
)
from coopera.domain.backup_encryption_header import EncryptedBackupHeader, format_key_label
from coopera.domain.backup_exceptions import BackupKeyUnavailableError, RecoveryPhraseRequiredError
from coopera.domain.exceptions import ValidationError
from coopera.domain.recovery_phrase import describe_typing_problem, generate_recovery_phrase
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.backup.encrypted_file import (
    RecoveryKey,
    create_recovery_key,
    decrypt_file,
    encrypt_file,
    normalize_phrase,
    read_encrypted_header,
    recovery_key_from_phrase,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository

ACTIVE_KEY_REF = "coopera_backup_recovery_v1_active"
_KEY_REF_PREFIX = "coopera_backup_recovery_v1_key_"
_SALT_BYTES = 16

KEY_UNAVAILABLE_MESSAGE = (
    "A proteção das cópias de segurança está ligada, mas a chave guardada neste computador não abriu. "
    "Nenhuma cópia foi gravada. Peça a um Administrador para definir uma frase-senha nova."
)
VAULT_FAILED_MESSAGE = (
    "O Windows não conseguiu guardar ou ler a chave da proteção neste computador. A proteção não foi alterada. "
    "Reinicie o computador e tente de novo."
)


@contextmanager
def _changing_the_vault() -> Iterator[None]:
    """Falha da guarda de chaves do Windows vira um aviso que a tela sabe mostrar (J-E01)."""
    try:
        yield
    except KeyStoreUnavailableError as exc:
        raise BackupKeyUnavailableError(VAULT_FAILED_MESSAGE) from exc


@dataclass(frozen=True)
class PendingProtection:
    """Frase-senha nova que ainda não protege nada: falta a pessoa provar que tem a folha."""

    phrase: str = field(repr=False)
    key: RecoveryKey

    @property
    def sheet_code(self) -> str:
        """Código que sai impresso na folha."""
        return self.key.label


class BackupEncryptionService:
    """Liga, troca e desliga a proteção, e entrega a chave certa para cada cópia."""

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        keystore: SecureChannelKeyStoreProtocol | None = None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self._keystore = keystore

    @property
    def keystore(self) -> SecureChannelKeyStoreProtocol:
        """Guarda de chaves lida na hora, para respeitar a pasta de dados ativa."""
        return self._keystore or get_default_channel_keystore()

    # ------------------------------------------------------------------
    # Operações do Administrador (só ele tem as duas permissões de cópia)
    # ------------------------------------------------------------------
    @staticmethod
    def _require_administrator() -> None:
        SessionContext.require_permission(Permission.BACKUP_CREATE)
        SessionContext.require_permission(Permission.BACKUP_RESTORE)

    @staticmethod
    def _require_backup_operator() -> None:
        """S-14 (24/12/2026): a chave que abre as cópias só sai para quem faz ou restaura cópias."""
        SessionContext.require_any_permission(Permission.BACKUP_CREATE, Permission.BACKUP_RESTORE)

    def get_status(self) -> BackupEncryptionStatusDTO:
        """Diz se as cópias novas saem protegidas e por qual folha de recuperação."""
        self._require_backup_operator()
        key = self.active_key()
        return BackupEncryptionStatusDTO(is_enabled=key is not None, sheet_code=key.label if key else None)

    def prepare(self, phrase: str | None = None) -> PendingProtection:
        """Sorteia a frase-senha e a chave da folha, sem gravar nem mudar nada."""
        self._require_administrator()
        phrase = phrase or generate_recovery_phrase()
        return PendingProtection(phrase, create_recovery_key(phrase))

    @staticmethod
    def typing_problem(phrase: str) -> str | None:
        """O que parece errado numa frase digitada da folha, para a tela ajudar antes de tentar abrir."""
        return describe_typing_problem(normalize_phrase(phrase))

    def enable(self, phrase: str, typed_again: str) -> BackupEncryptionStatusDTO:
        """Atalho de ``prepare`` seguido de ``confirm``."""
        return self.confirm(self.prepare(phrase), typed_again)

    def confirm(self, pending: PendingProtection, typed_again: str) -> BackupEncryptionStatusDTO:
        """Liga a proteção ou troca a frase-senha; as cópias antigas seguem na frase antiga.

        ``typed_again`` é a frase redigitada a partir da folha. A chave refeita só com ela precisa
        abrir uma amostra cifrada antes de qualquer coisa ser guardada.
        """
        self._require_administrator()
        if not hmac.compare_digest(
            normalize_phrase(pending.phrase).encode("utf-8"), normalize_phrase(typed_again).encode("utf-8")
        ):
            raise ValidationError("A frase-senha redigitada não é igual à da folha. A proteção não foi alterada.")
        key = pending.key
        self._prove_phrase_opens(key, typed_again)

        # Escolha guardada ilegível é justamente um caso em que se define uma frase nova.
        try:
            previous = self._active_key_id()
            replacing = previous is not None
        except (KeyStoreUnavailableError, OSError, ValueError):
            previous, replacing = None, True
        with _changing_the_vault():
            self._store(key)
        self._record(
            AuditAction.UPDATE if replacing else AuditAction.ACTIVATE,
            key.label,
            {
                "event": "backup_protection_phrase_changed" if replacing else "backup_protection_enabled",
                "previous_sheet": self._label(previous),
            },
            apply=lambda: self._set_active(key),
        )
        return BackupEncryptionStatusDTO(is_enabled=True, sheet_code=key.label)

    def disable(self) -> BackupEncryptionStatusDTO:
        """Desliga a proteção das cópias novas. As chaves ficam guardadas para as cópias já feitas."""
        self._require_administrator()
        with _changing_the_vault():
            current = self._active_key_id()
        if current is not None:
            self._record(
                AuditAction.DEACTIVATE,
                self._label(current) or "",
                {"event": "backup_protection_disabled"},
                apply=lambda: self.keystore.delete_channel_keys(ACTIVE_KEY_REF),
            )
        return BackupEncryptionStatusDTO(is_enabled=False, sheet_code=None)

    # ------------------------------------------------------------------
    # Uso interno da criação e da restauração
    # ------------------------------------------------------------------
    def active_key(self) -> RecoveryKey | None:
        """Chave das cópias novas, ou ``None`` com a proteção desligada. Nunca esconde uma falha."""
        self._require_backup_operator()
        try:
            key_id = self._active_key_id()
            if key_id is None:
                return None
            key = self._load(key_id)
        except (KeyStoreUnavailableError, OSError, ValueError) as exc:
            if sys.platform != "win32" and isinstance(exc, KeyStoreUnavailableError):
                return None  # fora do Windows não há guarda de chaves: a proteção não pode ser ligada
            raise BackupKeyUnavailableError(KEY_UNAVAILABLE_MESSAGE) from exc
        if key is None:
            raise BackupKeyUnavailableError(KEY_UNAVAILABLE_MESSAGE)
        return key

    def stored_key_for(self, header: EncryptedBackupHeader) -> RecoveryKey | None:
        """Chave guardada neste computador para a cópia, atual ou antiga; ``None`` se não houver."""
        self._require_backup_operator()
        try:
            key = self._load(header.key_id)
        except (KeyStoreUnavailableError, OSError, ValueError):
            return None  # a frase-senha da folha continua abrindo a cópia
        if key is None or key.salt != header.salt or key.kdf_n != header.kdf_n:
            return None
        return key

    def key_for_restore(self, header: EncryptedBackupHeader, phrase: str | None) -> tuple[RecoveryKey, bool]:
        """Chave para abrir a cópia e se ela veio da frase digitada (e não deste computador)."""
        stored = self.stored_key_for(header)
        if stored is not None:
            return stored, False
        if not phrase or not phrase.strip():
            raise RecoveryPhraseRequiredError(header.key_label)
        return recovery_key_from_phrase(phrase, header), True

    def adopt_after_restore(self, key: RecoveryKey) -> bool:
        """Guarda a chave de uma cópia aberta com a frase e a ativa se não houver outra ativa.

        É o caso do computador novo: sem isto, as próximas cópias sairiam legíveis sem aviso. Quem restaura já
        teve a permissão conferida, e a sessão termina antes desta chamada; nada é devolvido além do resultado.
        """
        self._store(key)
        if self._active_key_id() is not None:
            return False
        self._set_active(key)
        return True

    # ------------------------------------------------------------------
    # Guarda de chaves
    # ------------------------------------------------------------------
    @staticmethod
    def _label(key_id: bytes | None) -> str | None:
        return format_key_label(key_id) if key_id else None

    def _active_key_id(self) -> bytes | None:
        entry = self.keystore.load_channel_keys(ACTIVE_KEY_REF)
        return entry[0] if entry else None

    def _set_active(self, key: RecoveryKey) -> None:
        self.keystore.store_channel_keys(ACTIVE_KEY_REF, key.key_id, b"\x01")

    def _store(self, key: RecoveryKey) -> None:
        public = key.salt + key.kdf_n.to_bytes(4, "big")
        self.keystore.store_channel_keys(_KEY_REF_PREFIX + key.key_id.hex(), key.key, public)

    def _load(self, key_id: bytes) -> RecoveryKey | None:
        entry = self.keystore.load_channel_keys(_KEY_REF_PREFIX + key_id.hex())
        if entry is None:
            return None
        key, public = entry
        if len(key) != 32 or len(public) != _SALT_BYTES + 4:
            raise ValueError("Chave de recuperação guardada em formato inválido.")
        return RecoveryKey(key_id, public[:_SALT_BYTES], key, int.from_bytes(public[_SALT_BYTES:], "big"))

    @staticmethod
    def _prove_phrase_opens(key: RecoveryKey, typed_again: str) -> None:
        with work_folder("coopera_enc_") as folder:
            sample, sealed, opened = (folder / name for name in ("amostra", "cifrada", "aberta"))
            sample.write_bytes(secrets.token_bytes(64))
            encrypt_file(sample, sealed, key)
            decrypt_file(sealed, opened, recovery_key_from_phrase(typed_again, read_encrypted_header(sealed)))
            if opened.read_bytes() != sample.read_bytes():
                raise BackupKeyUnavailableError(KEY_UNAVAILABLE_MESSAGE)

    def _record(self, action: AuditAction, sheet_code: str, details: dict, *, apply) -> None:
        """Registra na auditoria e só confirma se a mudança na guarda de chaves der certo."""
        session = self.audit_repo.session
        try:
            self.audit_repo.log(
                action=action,
                entity_name="DatabaseBackup",
                entity_id=sheet_code,
                user=SessionContext.get_current_username(),
                user_id=SessionContext.get_current_user_id(),
                details={**details, "recovery_sheet": sheet_code},
                session=session,
            )
            session.flush()
            with _changing_the_vault():
                apply()
            session.commit()
        except Exception:
            session.rollback()
            raise


def seal_package(
    package: Path, target: Path, key: RecoveryKey, summary: bytes, *, work_dir: Path
) -> EncryptedBackupHeader:
    """Cifra o pacote e confere, decifrando de novo, que a cópia abre e tem o mesmo conteúdo."""
    header = encrypt_file(package, target, key, summary=summary)
    check = work_dir / "conferencia.tmp"
    decrypt_file(target, check, key)
    try:
        if not hmac.compare_digest(_file_digest(check), _file_digest(package)):
            raise BackupKeyUnavailableError(
                "A cópia cifrada não passou na conferência. Nenhuma cópia foi gravada. Tente de novo."
            )
    finally:
        check.unlink(missing_ok=True)
    return header


def _file_digest(path: Path) -> bytes:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").digest()
