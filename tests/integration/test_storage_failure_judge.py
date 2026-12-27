# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Arquivo preso, disco cheio e dano: pontos do juiz sobre as correções de 26/12/2026 (D1 a D8)."""

import errno
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QToolTip

from coopera.application import backup_service as backup_module
from coopera.application.bootstrap import build_application_services
from coopera.application.cooperative_service import CooperativeUpdateDTO
from coopera.application.session_context import AuthenticatedUserDTO, SessionContext
from coopera.application.sync.refusal_messages import plain_error_text
from coopera.domain.backup_exceptions import (
    CorruptDatabaseError,
    DatabaseNotCheckedError,
    RestoreFailedError,
)
from coopera.domain.entities import FinancialTransaction, Member
from coopera.domain.exceptions import UnauthenticatedError, ValidationError
from coopera.infrastructure.backup import validator
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.presentation import app as desktop
from coopera.presentation.components.screen_feedback import file_reason
from coopera.presentation.components.text_limit import limit_text, show_saved_text
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.views.backup_view import BackupWorker
from coopera.presentation.views.sync_view import SyncView
from coopera.utils.storage_failure import StorageFailure, entry_advice


def _sqlite(code: int, text: str) -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError(text)
    exc.sqlite_errorcode = code
    return exc


FULL = _sqlite(sqlite3.SQLITE_FULL, "database or disk is full")
IO = _sqlite(sqlite3.SQLITE_IOERR, "disk I/O error")
READ_ONLY = _sqlite(sqlite3.SQLITE_READONLY, "attempt to write a readonly database")
BUSY = _sqlite(sqlite3.SQLITE_BUSY, "database is locked")
DAMAGED = _sqlite(sqlite3.SQLITE_CORRUPT, "database disk image is malformed")
NO_SPACE = OSError(errno.ENOSPC, "No space left on device")
ENGLISH = ("locked", "disk I/O", "readonly", "malformed", "is full", "No space", "Errno", "denied")


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


# --- D1: arquivo preso não é dano -------------------------------------------------------------------
def test_a_held_copy_of_a_good_base_is_not_called_damaged(backup_service, member_repo, tmp_path, monkeypatch):
    member_repo.add(Member(name="Base Boa", community="Breves"))
    real_connect, real_collect, held = sqlite3.connect, backup_module.collect_quarantine_copies, []

    def hold(folder):
        other = real_connect(Path(folder).parent / "snapshot.sqlite", isolation_level=None)
        other.execute("PRAGMA locking_mode=EXCLUSIVE")
        other.execute("BEGIN EXCLUSIVE")
        held.append(other)
        return real_collect(folder)

    quick = SimpleNamespace(**{n: getattr(sqlite3, n) for n in ("DatabaseError", "Error")},
                            connect=lambda path, timeout: real_connect(path, timeout=0.1))
    monkeypatch.setattr(validator, "sqlite3", quick)  # sem os 15 s de espera
    monkeypatch.setattr(backup_module, "collect_quarantine_copies", hold)
    try:
        with pytest.raises(DatabaseNotCheckedError) as refused:
            backup_service.create_backup(destination_dir=tmp_path)
    finally:
        held[0].close()
    assert StorageFailure.BUSY.value in str(refused.value)
    assert "danificad" not in str(refused.value) and "restaure" not in str(refused.value)


@pytest.mark.parametrize("error", [FULL, IO, READ_ONLY, BUSY])
def test_a_check_that_did_not_finish_never_says_damage(tmp_path, monkeypatch, error):
    target = tmp_path / "base.db"
    sqlite3.connect(target).close()
    broken = MagicMock()
    broken.cursor.return_value.execute.side_effect = error
    monkeypatch.setattr(validator, "sqlite3", SimpleNamespace(
        DatabaseError=sqlite3.DatabaseError, connect=lambda *_a, **_k: broken))
    for just_taken in (True, False):
        with pytest.raises(DatabaseNotCheckedError) as refused:
            validator.BackupValidator.validate_sqlite_database(target, just_taken=just_taken)
        assert not any(word in str(refused.value) for word in ENGLISH)
    broken.cursor.return_value.execute.side_effect = DAMAGED
    with pytest.raises(CorruptDatabaseError):
        validator.BackupValidator.validate_sqlite_database(target, just_taken=True)


# --- D2: a restauração só troca a base sem conferência quando o dano é certo ------------------------
def test_a_passing_disk_failure_cancels_the_restore_and_keeps_the_good_base(
    backup_service, restore_coordinator, member_repo, tmp_path, monkeypatch,
):
    copy = backup_service.create_backup(destination_dir=tmp_path)
    late = member_repo.add(Member(name="Depois da cópia", community="Breves"))
    member_repo.session.close()
    live = DatabaseManager.get_active_db_path()
    real_connect = sqlite3.connect

    def connect(path, *args, **kwargs):
        if "pre_restore" in str(path) or Path(str(path)) == live:
            broken = MagicMock()
            broken.cursor.return_value.execute.side_effect = IO
            return broken
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(validator, "sqlite3", SimpleNamespace(
        DatabaseError=sqlite3.DatabaseError, connect=connect))
    with pytest.raises(RestoreFailedError) as refused:
        restore_coordinator.restore_backup(copy.file_path)
    assert "permanece intacta" in str(refused.value) and "disk I/O" not in str(refused.value)
    assert MemberRepository().get_by_id(late.id) is not None


# --- D6: o arquivo danificado é guardado inteiro ----------------------------------------------------
def _damage_header(live: Path) -> bytes:
    """Contagem de páginas menor que a real: o SQLite deixa de enxergar o fim do arquivo."""
    DatabaseManager.disconnect()
    with closing(sqlite3.connect(live)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
    raw = bytearray(live.read_bytes())
    raw[28:32] = (pages - 40).to_bytes(4, "big")
    live.write_bytes(raw)
    DatabaseManager.reconnect()
    return bytes(raw)


def _many_members(member_repo) -> None:
    for i in range(400):
        member_repo.add(Member(name=f"Pessoa de nome comprido {i} " + "x" * 80, community="Breves"))
    member_repo.session.close()


def test_the_damaged_file_is_kept_byte_by_byte(backup_service, restore_coordinator, member_repo, tmp_path):
    copy = backup_service.create_backup(destination_dir=tmp_path)
    _many_members(member_repo)
    live = DatabaseManager.get_active_db_path()
    raw = _damage_header(live)
    result = restore_coordinator.restore_backup(copy.file_path)
    folder = Path(result.safety_snapshot_path).parent  # a pasta é a mesma para a sessão inteira de testes
    [kept] = [path for path in folder.glob("coopera_danificada_*.db") if path.name in result.message]
    # O WAL pode mudar a marca de modo e os contadores do cabeçalho; o conteúdo tem de estar todo lá.
    assert kept.stat().st_size == len(raw) and kept.read_bytes()[100:] == raw[100:]
    assert "Não apague" in result.message
    with closing(sqlite3.connect(live)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_without_room_to_keep_the_damaged_file_nothing_is_replaced(
    backup_service, restore_coordinator, member_repo, tmp_path, monkeypatch,
):
    copy = backup_service.create_backup(destination_dir=tmp_path)
    _many_members(member_repo)
    live = DatabaseManager.get_active_db_path()
    raw = _damage_header(live)
    real = shutil.copy2

    def copy2(source, target, **kwargs):
        if "danificada" in str(target):
            raise NO_SPACE
        return real(source, target, **kwargs)

    monkeypatch.setattr(shutil, "copy2", copy2)
    with pytest.raises(RestoreFailedError) as refused:
        restore_coordinator.restore_backup(copy.file_path)
    assert "Falta espaço" in str(refused.value) and "permanece intacta" in str(refused.value)
    assert live.read_bytes()[100:] == raw[100:]


# --- D3: dano na tabela de usuários -----------------------------------------------------------------
@pytest.mark.parametrize(("error", "expected"), [(DAMAGED, "mova este arquivo"), (BUSY, "outro programa")])
def test_the_program_says_what_to_do_when_the_login_cannot_open(app, monkeypatch, error, expected):
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda _p, title, text: shown.append((title, text))))
    window = MagicMock()
    window.authenticate_and_initialize.side_effect = error
    for name in ("check_schema_compatibility", "shutdown_database", "remove_interrupted_work", "build_application_services"):
        monkeypatch.setattr(desktop, name, MagicMock())
    monkeypatch.setattr(desktop, "is_first_installation", lambda: False)
    monkeypatch.setattr(desktop, "damaged_data_warning", lambda: None)
    monkeypatch.setattr(desktop, "MainWindow", lambda services: window)
    assert desktop._run_desktop_app(app) == 1
    [(title, text)] = shown
    assert title == "Não Foi Possível Abrir os Dados" and expected in text
    window.show.assert_not_called()

    window.authenticate_and_initialize.side_effect = RuntimeError("erro do programa")
    with pytest.raises(RuntimeError):  # falha do programa não vira conselho sobre o arquivo
        desktop._run_desktop_app(app)


def test_a_session_that_cannot_be_checked_gives_the_way_out():
    user = SessionContext.get_current_user()

    def broken(_user):
        raise DAMAGED

    values = {name: getattr(user, name) for name in type(user).__dataclass_fields__}
    checked = AuthenticatedUserDTO(**(values | {"validate_session": broken}))
    with SessionContext.scope_user(checked), pytest.raises(UnauthenticatedError) as refused:
        SessionContext.get_current_user()
    assert str(refused.value) == entry_advice(DAMAGED) and "mova este arquivo" in str(refused.value)


# --- D4 e D5: a causa também na sincronização, nas cópias e nas planilhas ---------------------------
@pytest.mark.parametrize("error", [NO_SPACE, FULL, IO, READ_ONLY, BUSY, DAMAGED])
def test_no_storage_failure_reaches_the_screen_in_english(app, error):
    view = SimpleNamespace(_explain_refusal=lambda _e: None, _device_names=dict, _show_operation_error=MagicMock())
    SyncView._show_import_error(view, "Erro", error)
    service = MagicMock()
    service.create_backup.side_effect = error
    worker, got = BackupWorker(service, None, SessionContext.get_current_user()), []
    worker.finished_error.connect(got.append)
    worker.run()
    cause = StorageFailure.FULL.value if error is NO_SPACE else entry_advice(error)
    texts = [plain_error_text(error, action="gravar o pacote"), view._show_operation_error.call_args.args[2],
             file_reason(error), *got]
    assert len(texts) == 4 and worker.last_error_is_domain
    for text in texts:
        assert not any(word in text for word in ENGLISH), text
        assert error is DAMAGED or cause in text


def test_our_own_refusals_keep_their_words():
    ours = ValidationError("Esta cópia é de outra cooperativa.")
    ours.__cause__ = FULL
    assert plain_error_text(ours, action="importar") == file_reason(ours) == str(ours)
    assert file_reason(PermissionError("Sem permissão de escrita na pasta.")) == "Sem permissão de escrita na pasta."
    assert "outra pasta" in file_reason(PermissionError(errno.EACCES, "Access is denied"))


# --- D7 e D8: texto -------------------------------------------------------------------------------
def test_an_old_long_text_with_an_invisible_character_can_still_be_corrected(app, db_session):
    finance = build_application_services().finance_service
    old = finance.finance_repo.add_transaction(FinancialTransaction(
        description="Frete\x0b" + "x" * 300, amount=Decimal("10.00"), transaction_date=date.today()))
    form = TransactionDialog(categories=finance.list_categories(), members=[], transaction=finance.list_transactions()[0])
    form.amount_input.setText("12,00")
    done = finance.correct_transaction(old.id, form.get_dto(), reason="valor errado")
    assert done.amount == Decimal("12.00") and done.description == "Frete " + "x" * 300


def test_pasted_emojis_that_do_not_fit_are_announced(app, monkeypatch):
    shown = []
    monkeypatch.setattr(QToolTip, "showText", staticmethod(lambda _p, text, *_a: shown.append(text)))
    for limit in (10, 11):  # com 11, o sexto emoji não cabe na última posição
        field = QLineEdit()
        limit_text(field, limit)
        field.insert("🌱" * 5)
        assert field.text() == "🌱" * 5 and not shown
        field.clear()
        field.insert("🌱" * 9)
        assert len(shown) == 1
        shown.clear()
    field = QLineEdit()
    limit_text(field, 10)
    show_saved_text(field, "🌱" * 9)
    assert field.text() == "🌱" * 9 and field.maxLength() == 18  # cabe o que já estava, e nada além


def test_the_cooperative_data_are_cleaned_too():
    assert CooperativeUpdateDTO(trade_name="Coop\x0bBreves").trade_name == "Coop Breves"
