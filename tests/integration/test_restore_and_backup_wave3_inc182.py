# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 182 — restauração e metadados de backup (rodada 4 de auditoria, onda 3): C-14 e C-15.

C-14. DECISÕES (13/12/2026, responsável pelo produto):
- "Contar como no login": senha do operador errada na restauração de cópia não verificada vai para
  a trilha e soma no mesmo limite de tentativas do login; a tentativa que atinge o limite bloqueia a
  conta e encerra a sessão; conta já bloqueada recusa a restauração sem conferir a senha.
- "Encerrar a sessão": na troca da própria senha, conta que já estava bloqueada também encerra a
  sessão (antes só a tentativa que atingia o limite encerrava).
A restauração roda numa thread; a tela avisa a janela principal, que limpa a sessão e volta ao login.

C-15: ``sha256`` ou ``created_at_local`` que não são texto no manifesto quebravam a conferência e as
telas; caminho com ``#`` ou ``?`` quebrava o URI só de leitura do SQLite (a base virava "ilegível").
"""

# ruff: noqa: F811 (fixtures do Inc 155 usadas como parâmetro)
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application import restore_coordinator as rc
from coopera.application.auth_service import AuthService
from coopera.application.bootstrap import build_application_services
from coopera.application.session_context import SessionContext
from coopera.domain.backup_exceptions import IncompatibleSchemaError
from coopera.domain.exceptions import AccountLockedError, InvalidCredentialsError
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.backup.archive import BackupArchive
from coopera.infrastructure.backup.validator import (
    CURRENT_BACKUP_FORMAT_VERSION,
    CURRENT_SCHEMA_VERSION,
    BackupValidator,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.user_repo import UserRepository
from coopera.presentation.views.backup_view import BackupView, RestoreWorker
from tests.integration.test_restore_unverified_guard_inc155 import (  # noqa: F401 (fixtures)
    ADMIN_PASSWORD,
    _backup,
    real_admin,
    unverified,
)

MAX = AuthService.MAX_FAILED_ATTEMPTS


def _failures(username: str) -> int:
    key = sha256(username.strip().lower().encode("utf-8")).hexdigest()
    return len(UserRepository().recent_login_failures(key, datetime.now(UTC) - timedelta(hours=1)))


def _restore(restore_coordinator, path, password):
    return restore_coordinator.restore_backup(
        path, allow_unverified_origin=True, operator_password=password
    )


# --- C-14: senha errada na restauração ---------------------------------------------------------------


def test_wrong_password_on_unverified_restore_is_audited_and_counted(
    real_admin,
    unverified,
    backup_service,
    restore_coordinator,
    db_session,
    tmp_path,
):
    path = _backup(backup_service, tmp_path)
    admin_id = SessionContext.get_current_user_id()
    with pytest.raises(InvalidCredentialsError):
        _restore(restore_coordinator, path, "senha-errada-12345")
    assert _failures("admin.s03") == 1
    db_session.expire_all()
    logs = AuditRepository(db_session).list_for_entity("Auth", admin_id)
    failed = [log for log in logs if log.action == AuditAction.LOGIN_FAILED]
    assert failed and "unverified_restore" in failed[-1].details_json
    assert SessionContext.is_authenticated()  # abaixo do limite, a sessão continua


def test_reaching_the_limit_on_restore_locks_the_account_and_ends_the_session(
    real_admin,
    unverified,
    backup_service,
    restore_coordinator,
    auth_service,
    tmp_path,
):
    path = _backup(backup_service, tmp_path)
    for _ in range(MAX - 1):
        with pytest.raises(InvalidCredentialsError):
            _restore(restore_coordinator, path, "senha-errada-12345")
    with pytest.raises(AccountLockedError):
        _restore(restore_coordinator, path, "senha-errada-12345")
    assert not SessionContext.is_authenticated()
    with pytest.raises(AccountLockedError):
        auth_service.login(username="admin.s03", password=ADMIN_PASSWORD)


def test_locked_account_refuses_restore_without_checking_the_password(
    real_admin,
    unverified,
    backup_service,
    restore_coordinator,
    auth_service,
    tmp_path,
):
    path = _backup(backup_service, tmp_path)
    operator = SessionContext.get_current_user()
    for _ in range(MAX):  # outra estação errou a senha no login
        with pytest.raises((InvalidCredentialsError, AccountLockedError)):
            auth_service.login(username="admin.s03", password="senha-errada-12345")
    SessionContext.set_current_user(operator)  # a sessão desta estação seguia aberta
    with pytest.raises(AccountLockedError):
        _restore(restore_coordinator, path, ADMIN_PASSWORD)
    assert not SessionContext.is_authenticated()


def test_locked_account_ends_the_session_on_password_change(real_admin, auth_service):
    operator = SessionContext.get_current_user()
    for _ in range(MAX):
        with pytest.raises((InvalidCredentialsError, AccountLockedError)):
            auth_service.login(username="admin.s03", password="senha-errada-12345")
    SessionContext.set_current_user(operator)
    with pytest.raises(AccountLockedError):
        auth_service.change_own_password(ADMIN_PASSWORD, "nova-senha-forte-12345")
    assert not SessionContext.is_authenticated()


# --- C-14: a tela leva o bloqueio até a janela principal ---------------------------------------------


def test_restore_worker_reports_the_lock_separately(real_admin):
    QApplication.instance() or QApplication([])

    class _LockingCoordinator:
        def restore_backup(self, *args, **kwargs):
            raise AccountLockedError("Conta bloqueada temporariamente por excesso de tentativas.")

    worker = RestoreWorker(
        _LockingCoordinator(), Path("x.coopera-backup"), user=SessionContext.get_current_user()
    )
    locked, errors = [], []
    worker.account_locked.connect(locked.append)
    worker.finished_error.connect(errors.append)
    worker.run()
    assert locked and "bloqueada" in locked[0] and not errors


def test_main_window_returns_to_login_when_the_restore_locks_the_account(real_admin, monkeypatch):
    QApplication.instance() or QApplication([])
    from coopera.presentation.main_window import MainWindow

    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: QMessageBox.StandardButton.Ok)
    window = MainWindow(services=build_application_services())
    window.set_authenticated_operator(SessionContext.get_current_user())
    calls: list[str] = []
    monkeypatch.setattr(
        window, "authenticate_and_initialize", lambda: calls.append("login") or False
    )
    monkeypatch.setattr(window, "close", lambda: calls.append("close") or True)
    assert isinstance(window.view_backup, BackupView)
    window.view_backup._on_restore_locked(
        "Conta bloqueada temporariamente por excesso de tentativas."
    )
    assert calls == ["login", "close"]
    assert not SessionContext.is_authenticated()


# --- C-15: manifesto com tipos errados -------------------------------------------------------------


def _metadata(**changes):
    metadata = {
        "backup_format_version": CURRENT_BACKUP_FORMAT_VERSION,
        "schema_version": CURRENT_SCHEMA_VERSION,
        "created_at_utc": "2026-12-13T12:00:00+00:00",
        "created_at_local": "2026-12-13 09:00:00",
        "app_version": "0.9.4",
        "database": {"sha256": "a" * 64, "counts": {}},
        "cooperative": {"trade_name": "Cooperativa Sintética"},
    }
    for key, value in changes.items():
        target = metadata
        *parents, leaf = key.split("__")
        for parent in parents:
            target = target[parent]
        target[leaf] = value
    return metadata


def test_well_formed_manifest_is_accepted():
    BackupValidator.validate_metadata(_metadata())
    BackupValidator.validate_metadata(_metadata(database__sha256="A" * 64))


@pytest.mark.parametrize(
    "changes",
    [
        {"database__sha256": 123},
        {"database__sha256": ["a" * 64]},
        {"database__sha256": "não é um resumo"},
        {"created_at_local": 20261213},
        {"created_at_utc": None},
        {"app_version": 0.94},
        {"cooperative__trade_name": ["Cooperativa"]},
    ],
    ids=[
        "sha_numero",
        "sha_lista",
        "sha_texto",
        "data_numero",
        "utc_nulo",
        "versao_numero",
        "nome_lista",
    ],
)
def test_manifest_with_wrong_types_is_refused(changes):
    with pytest.raises(IncompatibleSchemaError):
        BackupValidator.validate_metadata(_metadata(**changes))


def test_backup_list_skips_a_manifest_the_screen_cannot_show(
    real_admin,
    backup_service,
    tmp_path,
    monkeypatch,
):
    path = _backup(backup_service, tmp_path)
    assert [b.file_name for b in backup_service.list_available_backups(path.parent)] == [path.name]
    real_read = BackupArchive.read_metadata

    def read_with_number_date(file):
        metadata = real_read(file)
        metadata["created_at_local"] = 20261213
        return metadata

    monkeypatch.setattr(BackupArchive, "read_metadata", staticmethod(read_with_number_date))
    assert backup_service.list_available_backups(path.parent) == []


# --- C-15: caminho com # no URI do SQLite ----------------------------------------------------------


def test_database_in_a_folder_with_hash_is_read(tmp_path):
    folder = tmp_path / "dados #1"
    folder.mkdir()
    db = folder / "coopera.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE users (id TEXT, role TEXT, is_active INTEGER, deleted_at TEXT)")
        conn.execute("INSERT INTO users VALUES ('u1', 'ADMINISTRADOR', 1, NULL)")
        conn.execute("INSERT INTO users VALUES ('u2', 'TECNICO', 1, NULL)")
        conn.commit()
    assert rc._count_active_accounts(db) == (2, 1)
    rc._refuse_copy_without_active_admin(db)  # não recusa: há administrador ativo
    assert "%23" in rc._readonly_sqlite_uri(db) and rc._readonly_sqlite_uri(db).endswith("?mode=ro")
