# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cópia de segurança cifrada, etapa 2: criação, cópia automática, lista e restauração.

Decisões B1 a B5 (22/12/2026). Cada "computador" é uma pasta própria de chaves protegidas pela DPAPI:
trocar de pasta equivale a levar o pendrive para outra máquina. O custo do ``scrypt`` cai para o
mínimo aceito, para os testes não ficarem lentos.
"""

from __future__ import annotations

import functools
import json
import os
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from coopera.application import (  # noqa: E402
    backup_encryption_service,
)
from coopera.application import (
    backup_service as backup_module,
)
from coopera.application import (
    restore_coordinator as restore_module,
)
from coopera.application.backup_encryption_service import (  # noqa: E402
    ACTIVE_KEY_REF,
    BackupEncryptionService,
)
from coopera.application.dtos import MemberCreateDTO  # noqa: E402
from coopera.application.member_service import MemberService  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.application.sync.keystore import WindowsDpapiChannelKeyStore  # noqa: E402
from coopera.domain.backup_exceptions import (  # noqa: E402
    BackupDecryptionError,
    BackupKeyUnavailableError,
    ChecksumMismatchError,
    RecoveryPhraseRequiredError,
)
from coopera.domain.exceptions import PermissionDeniedError, ValidationError  # noqa: E402
from coopera.domain.value_objects import UserRole  # noqa: E402
from coopera.infrastructure.backup.encrypted_file import (  # noqa: E402
    create_recovery_key,
    is_encrypted_backup,
    read_encrypted_header,
)
from coopera.infrastructure.database.connection import get_db_session  # noqa: E402
from coopera.infrastructure.database.models import AuditLogModel, MemberModel  # noqa: E402

PHRASE = "castanha rio canoa farinha açaí terreiro"
OTHER_PHRASE = "tucupi vazante remo paneiro ingá maré"
ADMIN_PASSWORD = "senha-admin-cifra-12345"
MEMBER = "Produtora Sintética Cifrada"


class _Computers:
    """Troca a guarda de chaves usada por todos os serviços, como se fosse outra máquina."""

    def __init__(self, monkeypatch, root: Path):
        self._monkeypatch, self._root = monkeypatch, root
        self.use("principal")

    def use(self, name: str) -> WindowsDpapiChannelKeyStore:
        store = WindowsDpapiChannelKeyStore(self._root / name)
        for module in (backup_encryption_service, backup_module, restore_module):
            self._monkeypatch.setattr(module, "get_default_channel_keystore", lambda: store)
        return store


@pytest.fixture
def computers(monkeypatch, tmp_path):
    fast = functools.partial(create_recovery_key, kdf_n=2**15)
    monkeypatch.setattr(backup_encryption_service, "create_recovery_key", fast)
    return _Computers(monkeypatch, tmp_path / "computadores")


@pytest.fixture
def real_admin(auth_service):
    auth_service.bootstrap_first_admin(full_name="Admin Cifra", username="admin.cifra", password=ADMIN_PASSWORD)
    auth_service.login(username="admin.cifra", password=ADMIN_PASSWORD)


@pytest.fixture
def encryption(computers, audit_repo):
    return BackupEncryptionService(audit_repo=audit_repo)


@pytest.fixture
def protected_copy(real_admin, encryption, backup_service, tmp_path):
    """Base com um cooperado e uma cópia cifrada dela, como num pendrive."""
    MemberService().create_member(MemberCreateDTO(name=MEMBER, community="Ramal 1"))
    encryption.enable(PHRASE, PHRASE)
    return backup_service.create_backup(destination_dir=tmp_path / "pendrive")


def _member_names() -> set[str]:
    with get_db_session() as session:
        return set(session.scalars(select(MemberModel.name)))


def _audit_text() -> str:
    with get_db_session() as session:
        rows = session.scalars(select(AuditLogModel)).all()
        return " ".join(f"{row.entity_id} {row.details_json}" for row in rows)


# --- Criação --------------------------------------------------------------------------------------

def test_without_protection_the_copy_is_the_same_as_before(real_admin, computers, backup_service, tmp_path):
    dto = backup_service.create_backup(destination_dir=tmp_path / "bkp")
    assert zipfile.is_zipfile(dto.file_path) and dto.recovery_sheet_code is None


def test_protected_copy_hides_content_and_metadata(protected_copy, encryption):
    path = Path(protected_copy.file_path)
    raw = path.read_bytes()
    assert is_encrypted_backup(path) and not zipfile.is_zipfile(path)
    for secret in (b"SQLite format 3", b"metadata.json", b"cooperative", MEMBER.encode()):
        assert secret not in raw
    assert protected_copy.recovery_sheet_code == encryption.get_status().sheet_code
    assert protected_copy.members_count == 1


def test_automatic_copy_is_protected_without_anyone_typing(real_admin, encryption, backup_service, tmp_path):
    status = encryption.enable(PHRASE, PHRASE)
    folder = tmp_path / "bkp"
    created = backup_service.create_auto_backup_if_stale(destination_dir=folder)
    assert created is not None and created.recovery_sheet_code == status.sheet_code
    assert is_encrypted_backup(created.file_path)
    # A cópia cifrada conta como cópia em dia: não gera outra.
    assert backup_service.create_auto_backup_if_stale(destination_dir=folder) is None


@pytest.mark.parametrize("damage", ["apagada", "ilegivel"])
def test_lost_key_stops_the_copy_instead_of_writing_it_readable(
    real_admin, encryption, computers, backup_service, tmp_path, damage
):
    encryption.enable(PHRASE, PHRASE)
    key_file = next(p for p in (tmp_path / "computadores" / "principal").iterdir() if ACTIVE_KEY_REF not in p.name)
    if damage == "apagada":
        key_file.unlink()
    else:
        key_file.write_bytes(b"lixo")
    with pytest.raises(BackupKeyUnavailableError, match="Nenhuma cópia foi gravada"):
        backup_service.create_backup(destination_dir=tmp_path / "bkp")
    assert not list(tmp_path.glob("bkp/*"))


def test_copy_that_does_not_reopen_is_not_delivered(real_admin, encryption, backup_service, tmp_path, monkeypatch):
    encryption.enable(PHRASE, PHRASE)
    real = backup_encryption_service.decrypt_file

    def corrupt(source, target, key, **kwargs):
        header = real(source, target, key, **kwargs)
        Path(target).write_bytes(b"outra coisa")
        return header

    monkeypatch.setattr(backup_encryption_service, "decrypt_file", corrupt)
    with pytest.raises(BackupKeyUnavailableError, match="não passou na conferência"):
        backup_service.create_backup(destination_dir=tmp_path / "bkp")
    assert not list((tmp_path / "bkp").glob("*"))


# --- Ligar, trocar e desligar ---------------------------------------------------------------------

def test_only_the_administrator_changes_the_protection(encryption):
    manager = SessionContext.get_current_user()
    manager.role = UserRole.GESTOR
    SessionContext.set_current_user(manager)
    for action in (lambda: encryption.enable(PHRASE, PHRASE), encryption.disable):
        with pytest.raises(PermissionDeniedError):
            action()


def test_retyped_phrase_must_match(real_admin, encryption):
    with pytest.raises(ValidationError, match="não é igual"):
        encryption.enable(PHRASE, OTHER_PHRASE)
    assert encryption.get_status().is_enabled is False
    assert encryption.enable(PHRASE, PHRASE.upper().replace("Ç", "C").replace("Í", "I")).is_enabled is True


def test_changing_and_disabling_keep_old_copies_readable_here(
    protected_copy, encryption, backup_service, restore_coordinator, tmp_path
):
    first = protected_copy.recovery_sheet_code
    second = encryption.enable(OTHER_PHRASE, OTHER_PHRASE).sheet_code
    assert second != first
    newer = backup_service.create_backup(destination_dir=tmp_path / "pendrive", custom_filename="b.coopera-backup")
    assert newer.recovery_sheet_code == second
    encryption.disable()
    plain = backup_service.create_backup(destination_dir=tmp_path / "pendrive", custom_filename="c.coopera-backup")
    assert plain.recovery_sheet_code is None

    listed = {b.recovery_sheet_code: b for b in backup_service.list_available_backups(tmp_path / "pendrive")}
    assert set(listed) == {first, second, None}
    assert all(not b.is_locked and b.members_count == 1 for b in listed.values())
    for copy in (protected_copy, newer, plain):  # todas abrem aqui, sem pedir a frase
        assert restore_coordinator.inspect_backup(copy.file_path)["database"]["sha256"] == copy.sha256_hash


def test_audit_records_the_change_and_never_the_secret(protected_copy, encryption, tmp_path):
    first = protected_copy.recovery_sheet_code
    second = encryption.enable(OTHER_PHRASE, OTHER_PHRASE).sheet_code
    encryption.disable()
    text = _audit_text()
    for event in ("backup_protection_enabled", "backup_protection_phrase_changed", "backup_protection_disabled"):
        assert event in text
    assert first in text and second in text
    for word in ("castanha", "tucupi", "paneiro"):
        assert word not in text
    key = encryption._load(read_encrypted_header(protected_copy.file_path).key_id)
    assert key is not None and key.key.hex() not in text


def test_failure_to_store_the_choice_leaves_no_audit_record(real_admin, encryption, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(BackupEncryptionService, "_set_active", full)
    with pytest.raises(OSError, match="No space"):
        encryption.enable(PHRASE, PHRASE)
    assert "backup_protection" not in _audit_text() and encryption.active_key() is None


# --- Outro computador -----------------------------------------------------------------------------

def test_same_computer_restores_without_the_phrase(protected_copy, restore_coordinator):
    result = restore_coordinator.restore_backup(protected_copy.file_path)
    assert result.success is True and result.adopted_recovery_sheet is None
    assert MEMBER in _member_names()


def test_another_computer_needs_the_phrase_and_then_keeps_protecting(
    protected_copy, computers, encryption, backup_service, restore_coordinator, auth_service, tmp_path
):
    path, sheet = protected_copy.file_path, protected_copy.recovery_sheet_code
    MemberService().create_member(MemberCreateDTO(name="Só na base atual", community="Ramal 2"))
    computers.use("novo")
    assert encryption.get_status().is_enabled is False

    with pytest.raises(RecoveryPhraseRequiredError, match=sheet) as asked:
        restore_coordinator.inspect_restore_candidate(path)
    assert asked.value.sheet_code == sheet
    with pytest.raises(BackupDecryptionError, match="frase-senha"):
        restore_coordinator.inspect_restore_candidate(path, recovery_phrase=OTHER_PHRASE)

    candidate = restore_coordinator.inspect_restore_candidate(path, recovery_phrase="  CASTANHA rio canoa farinha acai terreiro ")
    assert encryption.active_key() is None  # só olhar a cópia não muda nada neste computador
    options = {"recovery_phrase": PHRASE, "expected_archive_sha256": candidate.archive_sha256,
               "expected_db_sha256": candidate.metadata["database"]["sha256"]}
    # B4: a frase certa não dispensa a confirmação de origem.
    with pytest.raises(ChecksumMismatchError, match="outra instalação"):
        restore_coordinator.restore_backup(path, **options)
    assert "Só na base atual" in _member_names()

    result = restore_coordinator.restore_backup(
        path, allow_unverified_origin=True, operator_password=ADMIN_PASSWORD, **options
    )
    assert result.success is True and result.adopted_recovery_sheet == sheet and sheet in result.message
    assert _member_names() == {MEMBER}
    auth_service.login(username="admin.cifra", password=ADMIN_PASSWORD)
    assert backup_service.create_backup(destination_dir=tmp_path / "nova").recovery_sheet_code == sheet


def test_restoring_another_copy_does_not_replace_the_active_sheet(
    protected_copy, computers, encryption, restore_coordinator, auth_service
):
    computers.use("novo")
    current = encryption.enable(OTHER_PHRASE, OTHER_PHRASE).sheet_code
    result = restore_coordinator.restore_backup(
        protected_copy.file_path, recovery_phrase=PHRASE, allow_unverified_origin=True, operator_password=ADMIN_PASSWORD
    )
    assert result.success is True and result.adopted_recovery_sheet is None
    auth_service.login(username="admin.cifra", password=ADMIN_PASSWORD)
    assert encryption.get_status().sheet_code == current


def test_failure_to_keep_the_key_does_not_undo_the_restore(
    protected_copy, computers, restore_coordinator, monkeypatch
):
    computers.use("novo")

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(BackupEncryptionService, "adopt_after_restore", full)
    result = restore_coordinator.restore_backup(
        protected_copy.file_path, recovery_phrase=PHRASE, allow_unverified_origin=True, operator_password=ADMIN_PASSWORD
    )
    assert result.success is True and result.adopted_recovery_sheet is None


def test_locked_copy_is_listed_but_does_not_count_as_up_to_date(protected_copy, computers, backup_service, tmp_path):
    computers.use("novo")
    folder = tmp_path / "pendrive"
    [entry] = backup_service.list_available_backups(folder)
    assert entry.is_locked and entry.recovery_sheet_code == protected_copy.recovery_sheet_code
    assert entry.cooperative_name == "" and entry.members_count == 0 and entry.created_at_local
    health = backup_service.inspect_backup_health(backup_dir=folder)
    assert health.has_backup is False and health.invalid_backups_count == 0


def test_screen_shows_the_sheet_of_a_locked_copy(protected_copy, computers, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication

    from coopera.config import config
    from coopera.presentation.main_window import MainWindow

    QApplication.instance() or QApplication([])
    computers.use("novo")
    monkeypatch.setattr(type(config), "backups_dir", property(lambda _self: tmp_path / "pendrive"))
    window = MainWindow()
    view = window.view_backup
    view.refresh()
    assert view.table.rowCount() == 1
    assert view.table.item(0, 3).text() == f"Protegida (folha {protected_copy.recovery_sheet_code})"
    assert view.table.item(0, 4).text() == "—"
    window.close()


# --- Adulteração ----------------------------------------------------------------------------------

def test_tampered_copy_restores_nothing(protected_copy, restore_coordinator, backup_service, tmp_path):
    path = Path(protected_copy.file_path)
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 1
    path.write_bytes(raw)
    MemberService().create_member(MemberCreateDTO(name="Só na base atual", community="Ramal 2"))
    with pytest.raises(BackupDecryptionError, match="incompleta ou foi alterada"):
        restore_coordinator.restore_backup(path)
    assert "Só na base atual" in _member_names()


def test_summary_has_no_quarantine_list(real_admin, encryption, backup_service, tmp_path, monkeypatch):
    """A lista da quarentena pode ter mil itens e não caberia no resumo da cópia."""
    captured = {}
    real = backup_module.seal_package

    def spy(package, target, key, summary, **kwargs):
        captured["summary"] = json.loads(summary)
        return real(package, target, key, summary, **kwargs)

    monkeypatch.setattr(backup_module, "seal_package", spy)
    encryption.enable(PHRASE, PHRASE)
    backup_service.create_backup(destination_dir=tmp_path / "bkp")
    assert "recovery_quarantine" not in captured["summary"] and captured["summary"]["database"]["counts"]
