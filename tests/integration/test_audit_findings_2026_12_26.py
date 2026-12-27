# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Achados A1 a A7 da auditoria completa de 26/12/2026."""

import dataclasses
import inspect
import os
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from sqlalchemy.exc import OperationalError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QLocale, QRect
from PySide6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QDialog,
    QLineEdit,
    QMessageBox,
    QToolTip,
    QWidget,
)

from coopera.application import bootstrap, dtos
from coopera.application.bootstrap import build_application_services
from coopera.application.corrections import required_reason
from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    ProductCreateDTO,
    TransactionCreateDTO,
    UserCreateDTO,
)
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.session_context import SessionContext
from coopera.application.sync.refusal_messages import plain_error_text
from coopera.config import config
from coopera.domain.backup_exceptions import CorruptDatabaseError, RestoreFailedError
from coopera.domain.entities import FinancialTransaction, Member
from coopera.domain.exceptions import (
    DatabaseSchemaCompatibilityError,
    DataFileError,
    ValidationError,
)
from coopera.domain.value_objects import TitleOriginType, TitleType, TransactionType, UserRole
from coopera.infrastructure.backup.validator import BackupValidator
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.migration_service import (
    check_database_schema_compatibility,
    data_file_is_damaged,
    run_database_migrations,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.presentation import app as desktop
from coopera.presentation.components import responsive_layout, screen_feedback
from coopera.presentation.components.text_limit import limit_text
from coopera.presentation.dialogs.cost_dialog import CostDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.i18n import install_portuguese_translations
from coopera.presentation.views.production_view import ProductionView
from coopera.utils.storage_failure import StorageFailure, storage_advice, storage_failure
from coopera.utils.text import MAX_DESCRIPTION_LENGTH, TypedText, clean_text

INVISIBLE = "Frete\x0bda safra"
BR = QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil)


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def boxes(monkeypatch):
    shown: list[tuple[str, str]] = []
    for kind in ("critical", "warning", "information"):
        monkeypatch.setattr(QMessageBox, kind, staticmethod(lambda _p, title, text, *a, **k: shown.append((title, text))))
    return shown


def _entry(description: str, **changes) -> TransactionCreateDTO:
    return TransactionCreateDTO(
        **{"transaction_date": date.today(), "description": description, "amount": "10,00",
           "transaction_type": TransactionType.ENTRADA, **changes}
    )


# --- A1: caractere invisível ----------------------------------------------------------------------


def test_only_what_a_spreadsheet_refuses_becomes_a_space():
    refused = [chr(c) for c in (*range(32), 0xD800, 0xDFFF, 0xFFFE, 0xFFFF) if chr(c) not in "\t\n\r"]
    assert clean_text("".join(refused)) == " " * len(refused)
    assert clean_text("ação\tR$ 5\r\n“ok” 🌱 á") == "ação\tR$ 5\r\n“ok” 🌱 á"


def test_text_saved_before_the_fix_no_longer_stops_the_spreadsheet(db_session, tmp_path):
    """Também o que chega de outra estação, que não passa pela limpeza da digitação."""
    services = build_application_services()
    services.finance_service.finance_repo.add_transaction(
        FinancialTransaction(description=INVISIBLE, amount=Decimal("10.00"), transaction_date=date.today())
    )
    assert [t.description for t in services.finance_service.list_transactions()] == [INVISIBLE]
    path = services.report_service.export_financial_xlsx(None, None, tmp_path / "caixa.xlsx")
    texts = {cell.value for row in load_workbook(path).active.iter_rows() for cell in row}
    assert "Frete da safra" in texts


def test_typed_text_is_cleaned_before_saving(db_session, tmp_path):
    services = build_application_services()
    services.finance_service.record_transaction(_entry(INVISIBLE, notes="a\x00b"))
    saved = services.finance_service.list_transactions()[0]
    assert (saved.description, saved.notes) == ("Frete da safra", "a b")
    assert services.product_service.create_product(ProductCreateDTO(name="Açaí\x0bbranco")).name == "Açaí branco"
    services.report_service.export_economic_indicators_xlsx(
        output_path=tmp_path / "indicadores.xlsx",
        **{name: None for name in inspect.signature(services.report_service.export_economic_indicators_xlsx).parameters
           if name != "output_path"},
    )
    assert required_reason("digitei\x0berrado", what="da correção") == "digitei errado"


def test_formula_hidden_behind_an_invisible_character_stays_text(db_session, tmp_path):
    services = build_application_services()
    services.finance_service.finance_repo.add_transaction(
        FinancialTransaction(description="\x00=1+1", amount=Decimal("10.00"), transaction_date=date.today())
    )
    path = services.report_service.export_financial_xlsx(None, None, tmp_path / "caixa.xlsx")
    assert "' =1+1" in {cell.value for row in load_workbook(path).active.iter_rows() for cell in row}


def test_every_typed_form_is_cleaned_and_passwords_are_not():
    typed = [c for name, c in vars(dtos).items() if name.endswith(("CreateDTO", "UpdateDTO")) and dataclasses.is_dataclass(c)]
    assert len(typed) > 25
    assert [c.__name__ for c in typed if not issubclass(c, TypedText)] == []
    for made in typed:
        if "__post_init__" in vars(made):
            assert "super().__post_init__()" in inspect.getsource(made.__post_init__), made.__name__
    user = UserCreateDTO(username="ana", full_name="Ana\x0bLima", password="se\x0bnha", role=UserRole.CONSULTA)
    assert user.role is UserRole.CONSULTA  # a opção continua opção
    assert (user.full_name, user.password, user.initial_password) == ("Ana Lima", "se\x0bnha", "se\x0bnha")


# --- A7: tamanho da descrição ---------------------------------------------------------------------


def test_description_has_a_limit_and_the_message_says_what_to_do(db_session):
    finance = build_application_services().finance_service
    finance.record_transaction(_entry("x" * MAX_DESCRIPTION_LENGTH))
    with pytest.raises(ValidationError, match=r"até 255 letras, e esta tem 256.*Observações"):
        finance.record_transaction(_entry("x" * 256))
    assert len(finance.list_transactions()) == 1


def test_old_long_description_can_still_have_other_fields_fixed(db_session):
    finance = build_application_services().finance_service
    old = finance.finance_repo.add_transaction(
        FinancialTransaction(description="x" * 400, amount=Decimal("10.00"), transaction_date=date.today())
    )
    fixed = finance.correct_transaction(old.id, _entry("x" * 400, amount="12,00"), reason="valor errado")
    assert (fixed.amount, len(fixed.description)) == (Decimal("12.00"), 400)
    with pytest.raises(ValidationError, match="até 255 letras"):
        finance.correct_transaction(old.id, _entry("y" * 400, amount="12,00"), reason="texto errado")


def test_title_with_the_longest_description_can_be_settled(db_session):
    services = build_application_services()

    def title(size: int) -> FinancialTitleCreateDTO:
        return FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=date.today(), first_due_date=date.today(), total_amount="10,00",
            origin_type=TitleOriginType.MANUAL, description="x" * size,
        )

    with pytest.raises(ValidationError, match="até 255 letras"):
        services.title_service.create_title(title(256))
    made = services.title_service.create_title(title(255))[0]
    services.title_service.settle_title(
        FinancialTitleSettlementCreateDTO(title_id=made.id, amount="10,00", settlement_date=date.today(), command_id=str(uuid4()))
    )
    assert services.finance_service.list_transactions()[0].description == "Baixa de título: " + "x" * 255


def test_pasted_text_that_does_not_fit_is_announced(qapp, monkeypatch):
    shown: list[str] = []
    monkeypatch.setattr(QToolTip, "showText", staticmethod(lambda _pos, text, *a: shown.append(text)))
    field = QLineEdit()
    limit_text(field, 10)
    field.insert("x" * 10)
    assert shown == []
    field.insert("y")
    assert field.text() == "x" * 10
    assert len(shown) == 1 and "até 10 letras" in shown[0] and "não entrou" in shown[0]


def test_forms_have_the_limit_and_do_not_cut_a_saved_description(qapp, db_session):
    services = build_application_services()
    old = services.finance_service.finance_repo.add_transaction(
        FinancialTransaction(description="x" * 400, amount=Decimal("10.00"), transaction_date=date.today())
    )
    saved = services.finance_service.list_transactions()[0]
    assert saved.id == old.id
    parameters = {"categories": services.finance_service.list_categories(), "members": []}
    form = TransactionDialog(**parameters)
    assert form.desc_input.maxLength() == MAX_DESCRIPTION_LENGTH
    editing = TransactionDialog(**parameters, transaction=saved)
    assert editing.desc_input.text() == "x" * 400
    assert CostDialog(products=[]).description_input.maxLength() == MAX_DESCRIPTION_LENGTH


# --- A2: arquivo de dados danificado --------------------------------------------------------------


@pytest.fixture
def good_file(tmp_path) -> Path:
    path = tmp_path / "dados.db"
    run_database_migrations(db_url=f"sqlite:///{path.as_posix()}")
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
    return path


def _damage_the_middle(path: Path) -> None:
    raw = path.read_bytes()
    middle = len(raw) // 2 // 4096 * 4096
    path.write_bytes(raw[:middle] + b"\0" * 40960 + raw[middle + 40960:])


@pytest.mark.parametrize("kind", ["texto", "vazio", "cortado"])
def test_unreadable_file_is_not_called_an_old_version(good_file, kind):
    raw = good_file.read_bytes()
    good_file.write_bytes({"texto": b"salvo por engano" * 500, "vazio": b"", "cortado": raw[: len(raw) // 2]}[kind])
    with pytest.raises(DataFileError) as refused:
        check_database_schema_compatibility(db_url=f"sqlite:///{good_file.as_posix()}")
    text = str(refused.value)
    assert refused.value.damaged
    assert "--migrate" not in text and str(good_file) in text
    assert "Não apague nada" in text and "restaure a última cópia boa" in text


def test_old_base_without_the_version_table_still_goes_to_migration(tmp_path):
    old = tmp_path / "antiga.db"
    with closing(sqlite3.connect(old)) as conn:
        conn.execute("CREATE TABLE members (id TEXT)")
    with pytest.raises(DatabaseSchemaCompatibilityError, match="--migrate"):
        check_database_schema_compatibility(db_url=f"sqlite:///{old.as_posix()}")


def test_locked_file_is_busy_and_not_damaged(good_file, monkeypatch):
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0}))
    with closing(connect(good_file, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(DataFileError, match="sendo usado por outro programa") as refused:
            check_database_schema_compatibility(db_url=f"sqlite:///{good_file.as_posix()}")
        assert not refused.value.damaged
        assert not data_file_is_damaged(good_file)
        other.execute("ROLLBACK")


def test_damage_in_the_middle_is_seen_when_opening(good_file):
    assert not data_file_is_damaged(good_file)
    _damage_the_middle(good_file)
    assert data_file_is_damaged(good_file)


def _open_program(monkeypatch, **patches):
    """Abre o programa sem telas de verdade; devolve o código de saída e se chegou ao login."""
    reached: list[str] = []
    defaults = {
        "is_first_installation": lambda: False,
        "check_schema_compatibility": lambda: None,
        "damaged_data_warning": lambda: None,
        "build_application_services": lambda: SimpleNamespace(),
        "remove_interrupted_work": lambda *paths: None,
        "shutdown_database": lambda: True,
        "MainWindow": lambda services: SimpleNamespace(authenticate_and_initialize=lambda: reached.append("login") and False),
    }
    for name, value in {**defaults, **patches}.items():
        monkeypatch.setattr(desktop, name, value)
    return desktop._run_desktop_app(QApplication.instance()), reached


def test_opening_warns_about_damage_and_still_lets_the_administrator_in(qapp, boxes, monkeypatch):
    monkeypatch.setattr(bootstrap, "data_file_is_damaged", lambda: True)
    code, reached = _open_program(monkeypatch, damaged_data_warning=bootstrap.damaged_data_warning)
    assert (code, reached) == (0, ["login"])
    assert boxes[0][0] == "Arquivo de Dados Danificado"
    assert "Não lance nada novo" in boxes[0][1] and "Cópias de Segurança" in boxes[0][1]
    monkeypatch.setattr(bootstrap, "data_file_is_damaged", lambda: False)
    assert bootstrap.damaged_data_warning() is None


@pytest.mark.parametrize(("damaged", "title"), [(True, "Arquivo de Dados Danificado"), (False, "Não Foi Possível Abrir os Dados")])
def test_opening_stops_when_the_file_cannot_be_read(qapp, boxes, monkeypatch, damaged, title):
    def refuse():
        raise DataFileError("o motivo", damaged=damaged)

    assert _open_program(monkeypatch, check_schema_compatibility=refuse) == (1, [])
    assert boxes == [(title, "o motivo")]


def test_failed_backup_blames_the_data_and_not_the_copy(good_file):
    _damage_the_middle(good_file)
    with pytest.raises(CorruptDatabaseError, match="O arquivo de dados deste computador está danificado"):
        BackupValidator.validate_sqlite_database(good_file, just_taken=True)
    with pytest.raises(CorruptDatabaseError, match=r"[Cc]ópia de segurança"):
        BackupValidator.validate_sqlite_database(good_file)


@pytest.fixture
def damaged_live(backup_service, member_repo, tmp_path):
    """Uma cópia boa com um cooperado, e a base em uso danificada depois dela."""
    member = member_repo.add(Member(name="Cooperada da Cópia", community="Ilha das Onças"))
    copy = backup_service.create_backup(destination_dir=tmp_path)
    member_repo.session.close()
    live = DatabaseManager.get_active_db_path()
    DatabaseManager.disconnect()
    with closing(sqlite3.connect(live)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
        page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name='buyers'").fetchone()[0]
        size = conn.execute("PRAGMA page_size").fetchone()[0]
    raw = live.read_bytes()
    live.write_bytes(raw[: (page - 1) * size] + b"\xff" * size + raw[page * size:])
    DatabaseManager.reconnect()
    assert data_file_is_damaged(live)
    return SimpleNamespace(member=member, copy=copy.file_path, live=live, raw=live.read_bytes())


def test_new_backup_of_a_damaged_base_says_the_base_is_damaged(damaged_live, backup_service, tmp_path):
    (tmp_path / "outra").mkdir()
    with pytest.raises(CorruptDatabaseError, match="O arquivo de dados deste computador está danificado"):
        backup_service.create_backup(destination_dir=tmp_path / "outra")
    assert list((tmp_path / "outra").iterdir()) == []


def test_good_copy_replaces_a_damaged_base_and_keeps_it_aside(damaged_live, restore_coordinator):
    """Antes, a restauração exigia que a base danificada estivesse boa, e culpava a cópia."""
    result = restore_coordinator.restore_backup(damaged_live.copy)
    assert result.success and "tinha dano" in result.message
    assert not data_file_is_damaged(damaged_live.live)
    assert MemberRepository().get_by_id(damaged_live.member.id) is not None
    assert data_file_is_damaged(Path(result.safety_snapshot_path))


def test_failure_after_replacing_a_damaged_base_puts_it_back(damaged_live, restore_coordinator, monkeypatch):
    def fail(self):
        raise sqlite3.DatabaseError("falha simulada depois da troca")

    monkeypatch.setattr(RestoreCoordinator, "_validate_active_database", fail)
    with pytest.raises(RestoreFailedError, match="base original foi recuperada"):
        restore_coordinator.restore_backup(damaged_live.copy)
    assert data_file_is_damaged(damaged_live.live)
    assert damaged_live.live.stat().st_size == len(damaged_live.raw)


def test_restore_still_stops_when_only_the_emergency_copy_is_bad(backup_service, restore_coordinator, member_repo, tmp_path, monkeypatch):
    member = member_repo.add(Member(name="Base Boa", community="Breves"))
    copy = backup_service.create_backup(destination_dir=tmp_path)
    member_repo.session.close()
    monkeypatch.setattr(RestoreCoordinator, "_create_safety_snapshot", lambda self, target: target.write_bytes(b"\xff" * 9000))
    with pytest.raises(RestoreFailedError, match="cancelada antes de substituir"):
        restore_coordinator.restore_backup(copy.file_path)
    assert MemberRepository().get_by_id(member.id) is not None


# --- A3: a causa na mensagem ----------------------------------------------------------------------


def _failure(action) -> sqlite3.Error:
    with pytest.raises(sqlite3.Error) as caught:
        action()
    return caught.value


def test_sqlite_causes_are_recognized(good_file, tmp_path):
    text = tmp_path / "texto.db"
    text.write_bytes(b"isto nao e uma base" * 100)
    with closing(sqlite3.connect(good_file, isolation_level=None, timeout=0)) as conn:
        conn.execute("CREATE TABLE cheia (x)")
        conn.execute(f"PRAGMA max_page_count={conn.execute('PRAGMA page_count').fetchone()[0]}")
        full = _failure(lambda: conn.execute("INSERT INTO cheia VALUES (zeroblob(900000))"))
        conn.execute("BEGIN EXCLUSIVE")
        with closing(sqlite3.connect(good_file, timeout=0)) as other:
            busy = _failure(lambda: other.execute("SELECT * FROM cheia"))
        conn.execute("ROLLBACK")
    with closing(sqlite3.connect(f"{good_file.as_uri()}?mode=ro", uri=True)) as conn:
        read_only = _failure(lambda: conn.execute("DELETE FROM cheia"))
    with closing(sqlite3.connect(text)) as conn:
        damaged = _failure(lambda: conn.execute("SELECT * FROM cheia"))
    not_opened = _failure(lambda: sqlite3.connect(tmp_path / "nao" / "existe.db"))
    causes = [storage_failure(e) for e in (full, busy, read_only, damaged, not_opened)]
    assert causes == [
        StorageFailure.FULL, StorageFailure.BUSY, StorageFailure.READ_ONLY, StorageFailure.DAMAGED, StorageFailure.NOT_OPENED,
    ]
    assert storage_failure(OperationalError("INSERT", {}, full)) is StorageFailure.FULL
    wrapped = RuntimeError("por fora")
    wrapped.__cause__ = OperationalError("INSERT", {}, busy)
    assert storage_failure(wrapped) is StorageFailure.BUSY


def test_file_errors_only_explain_lack_of_space():
    """"Sem permissão" fora do SQLite costuma ser a pasta da exportação, e não o arquivo de dados."""
    assert storage_failure(OSError(28, "No space left on device")) is StorageFailure.FULL
    assert storage_advice(PermissionError(13, "Permission denied")) is None
    assert storage_advice(sqlite3.OperationalError("no such table: x")) is None
    assert storage_advice(None) is None


def _full_disk() -> OperationalError:
    original = sqlite3.OperationalError("database or disk is full")
    original.sqlite_errorcode = sqlite3.SQLITE_FULL
    return OperationalError("INSERT", {}, original)


def test_login_says_the_disk_is_full(qapp, boxes):
    SessionContext.clear()

    def login(*_args, **_kwargs):
        raise _full_disk()

    dialog = LoginDialog(SimpleNamespace(login=login, authenticate=login))
    dialog.input_username.setText("ana")
    dialog.input_password.setText("qualquer")
    dialog._handle_login()
    assert len(boxes) == 1
    assert boxes[0][1].startswith("Não foi possível concluir o login. Falta espaço no disco")


def test_saving_and_reading_say_the_disk_is_full(qapp, boxes):
    def fail():
        raise _full_disk()

    parent = QWidget()
    assert screen_feedback.try_save(parent, fail) is False
    assert boxes[-1] == ("Não foi gravado", f"Nada foi gravado.\n\n{StorageFailure.FULL.value}")
    assert screen_feedback.plain_reason(_full_disk(), "reserva") == StorageFailure.FULL.value
    assert screen_feedback.plain_reason(RuntimeError("técnico"), "reserva") == "reserva"
    assert screen_feedback.not_saved_text(RuntimeError("técnico")) == screen_feedback.NOT_SAVED
    assert "Falta espaço" in screen_feedback.not_read_text(_full_disk())
    assert screen_feedback.not_read_text(RuntimeError("técnico")) == screen_feedback.NOT_READ
    assert "Falta espaço" in plain_error_text(_full_disk(), action="importar o pacote")


# --- A4: primeira abertura ------------------------------------------------------------------------


@pytest.mark.parametrize("fails", [False, True])
def test_first_opening_shows_what_is_being_done(qapp, boxes, monkeypatch, fails):
    order: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: order.append("erro")))

    def notice(_app, message="abrindo"):
        order.append(message)
        return SimpleNamespace(close=lambda: order.append("fechou"))

    def create():
        order.append("criou")
        if fails:
            raise RuntimeError("falha simulada")

    code, reached = _open_program(
        monkeypatch, is_first_installation=lambda: True, initialize_database_schema=create, _show_opening_notice=notice
    )
    assert order[0].startswith("Preparando a base de dados")
    if fails:
        assert (code, reached, order[1:]) == (1, [], ["criou", "fechou", "erro", "fechou"])
    else:
        assert (code, reached, order[1:]) == (0, ["login"], ["criou", "fechou", "abrindo", "fechou"])


def test_opening_notice_says_the_message_to_screen_readers(qapp):
    splash = desktop._show_opening_notice(qapp, "Preparando a base de dados…")
    assert splash.accessibleName() == "Preparando a base de dados…" and splash.isVisible()
    splash.close()
    splash = desktop._show_opening_notice(qapp)
    assert splash.accessibleName() == f"Abrindo {config.app_name}…"
    splash.close()


# --- A5 e A6: catálogo e calendário ---------------------------------------------------------------


def test_product_catalogue_fits_a_small_screen(qapp, db_session, monkeypatch):
    services = build_application_services()
    view = ProductionView(services.production_service, services.member_service, services.product_service)
    small = QRect(0, 0, 910, 464)  # 1366×768 com zoom de 150%, sem a barra de tarefas
    monkeypatch.setattr(responsive_layout, "get_available_screen_rect", lambda _w: small)
    sizes: list[tuple[int, int, int]] = []

    def look(self):
        self.show()
        QApplication.processEvents()
        sizes.append((self.width(), self.height(), self.geometry().bottom()))
        self.close()
        return 0

    monkeypatch.setattr(QDialog, "exec", look)
    view.open_products_catalog_modal()
    small = QRect(0, 0, 1920, 1040)
    view.open_products_catalog_modal()
    assert sizes[0][0] <= 910 and sizes[0][1] <= 464 and sizes[0][2] <= 464
    assert sizes[1][:2] == (800, 500)


def test_calendar_is_in_portuguese_on_an_english_windows(qapp):
    before = QLocale()
    try:
        QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        assert QCalendarWidget().locale().monthName(1) == "January"
        install_portuguese_translations(qapp)
        assert QCalendarWidget().locale().monthName(1) == "janeiro"
        assert QLocale() == BR
    finally:
        QLocale.setDefault(before)
