# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Achados Q3 a Q9 da análise de QA de 25/12/2026, e a ligação do Q1 com a abertura e a cópia."""

import os
import re
import sys
import threading
import tomllib
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QThread
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QWidget

import coopera
from coopera.application import backup_workspace
from coopera.application.books_check_service import BooksCheckDTO, BooksCheckItemDTO
from coopera.application.bootstrap import build_application_services
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.value_objects import UserRole
from coopera.presentation.components import header as header_module
from coopera.presentation.components.background_task import run_in_background
from coopera.presentation.dialogs.books_check_dialog import BooksCheckDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.audit_view import AuditLogView
from coopera.presentation.views.finance_view import FinanceView
from coopera.utils.formatting import format_count
from tests.integration.test_ux_jornada_09_sincronizacao import _make_user

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def admin():
    with SessionContext.scope_user(_make_user(UserRole.ADMINISTRADOR, "admin.qa")):
        yield


# --- Q1: a limpeza não atinge a cópia em andamento e roda na abertura --------------------------------


def test_another_window_opening_does_not_break_a_running_copy(test_engine, admin, tmp_path, monkeypatch):
    monkeypatch.setattr(backup_workspace, "_STARTING", -1)  # sem a folga: só a trava protege
    removed = []
    services = build_application_services()

    def opened_meanwhile(*_progress):
        removed.append(backup_workspace.remove_interrupted_work(config.database_path))

    result = services.backup_service.create_backup(destination_dir=tmp_path, progress_callback=opened_meanwhile)
    assert removed and set(removed) == {0}
    assert services.restore_coordinator.inspect_backup(result.file_path)["database"]["sha256"] == result.sha256_hash


def test_next_copy_to_the_same_place_removes_the_half_written_one(test_engine, admin, tmp_path, monkeypatch):
    half = tmp_path / f".coopera_bkp_{'0f' * 8}.tmp"
    half.write_bytes(b"x")
    copies = build_application_services().backup_service
    copies.create_backup(destination_dir=tmp_path)
    assert half.exists()  # de agora: outra janela pode estar gravando
    monkeypatch.setattr(backup_workspace, "_ABANDONED", -1)
    copies.create_backup(destination_dir=tmp_path)
    assert not half.exists() and len(list(tmp_path.glob("*.coopera-backup"))) == 2


def test_opening_the_program_cleans_before_the_login(monkeypatch):
    from coopera.presentation import app as desktop

    calls = []
    monkeypatch.setattr(desktop, "is_first_installation", lambda: False)
    monkeypatch.setattr(desktop, "check_schema_compatibility", lambda: None)
    monkeypatch.setattr(desktop, "damaged_data_warning", lambda: None)
    monkeypatch.setattr(desktop, "shutdown_database", lambda: None)
    monkeypatch.setattr(desktop, "build_application_services", lambda: SimpleNamespace())
    monkeypatch.setattr(desktop, "remove_interrupted_work", lambda *paths: calls.append(paths))
    monkeypatch.setattr(
        desktop, "MainWindow",
        lambda services: SimpleNamespace(authenticate_and_initialize=lambda: calls.append("login") and False),
    )
    assert desktop._run_desktop_app(QApplication.instance()) == 0
    assert calls == [(config.database_path, config.data_dir / "backups"), "login"]


# --- Q4: Conferir Números não prende a janela --------------------------------------------------------


def test_books_check_runs_outside_the_screen_thread(test_engine, admin, monkeypatch):
    shown, threads = [], []
    monkeypatch.setattr(BooksCheckDialog, "exec", lambda self: shown.append(self))
    view = AuditLogView(build_application_services().audit_service)
    check = view.books_check_service.run

    def run():
        threads.append(threading.current_thread())
        return check()

    monkeypatch.setattr(view.books_check_service, "run", run)
    view._check_books()
    assert threads and threads[0] is not threading.main_thread()
    assert len(shown) == 1


def test_the_task_still_runs_when_the_system_cannot_start_a_thread(admin, monkeypatch):
    """Sem isto a tela esperava para sempre, atrás de um aviso que não tem botão de fechar."""
    monkeypatch.setattr(QThread, "start", lambda *_a: None)
    parent = QWidget()
    threads = []
    result = run_in_background(parent, "Título", "Aguarde...", lambda: threads.append(threading.current_thread()) or 7)
    assert result == 7 and threads == [threading.main_thread()]

    def broken():
        raise OSError("disco cheio")

    with pytest.raises(OSError, match="disco cheio"):
        run_in_background(parent, "Título", "Aguarde...", broken)
    assert QApplication.overrideCursor() is None


def test_books_check_failure_is_told_and_leaves_the_cursor_normal(test_engine, admin, monkeypatch):
    told = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _p, title, text: told.append((title, text)))
    view = AuditLogView(build_application_services().audit_service)

    def broken():
        raise OSError("disco")

    monkeypatch.setattr(view.books_check_service, "run", broken)
    view._check_books()
    assert told == [("Conferência não realizada", "Não foi possível ler os registros. Tente de novo.")]
    assert QApplication.overrideCursor() is None


# --- Q5: a virada do dia com o programa aberto -------------------------------------------------------


class _Clock(date):
    now = date(2026, 12, 31)

    @classmethod
    def today(cls):
        return cls.now


def test_midnight_updates_the_header_and_the_open_periods(test_engine, admin, monkeypatch):
    monkeypatch.setattr(header_module, "date", _Clock)
    monkeypatch.setattr(_Clock, "now", date(2026, 12, 31))
    window = MainWindow(services=build_application_services())
    try:
        audit, management = window.view_audit, window.view_management
        audit.date_to.setDate(QDate(2026, 12, 31))
        management.start.setDate(QDate(2026, 1, 1))
        management.end.setDate(QDate(2026, 12, 31))
        assert window.header.date_label.text() == "Data: 31/12/2026 • Local"
        assert window.header._day_timer.isActive() and window.header._day_timer.interval() <= 60_000

        monkeypatch.setattr(_Clock, "now", date(2027, 1, 1))
        window.header._day_timer.timeout.emit()
        assert window.header.date_label.text() == "Data: 01/01/2027 • Local"
        assert audit.date_to.date() == management.end.date() == QDate(2027, 1, 1)
        assert management.start.date() == QDate(2027, 1, 1)  # "este ano" virou o ano novo

        monkeypatch.setattr(_Clock, "now", date(2027, 1, 2))
        window.header._day_timer.timeout.emit()
        assert (management.start.date(), management.end.date()) == (QDate(2027, 1, 1), QDate(2027, 1, 2))
        management.refresh()  # 01/01/2026 a 02/01/2027 passaria do limite, e a tela ficaria sem números
        assert "1 a 366 dias" not in management.status.text() and management.report is not None

        management.start.setDate(QDate(2026, 12, 15))  # começo escolhido pela pessoa não muda
        management.end.setDate(QDate(2026, 11, 30))  # período antigo escolhido de propósito não muda
        monkeypatch.setattr(_Clock, "now", date(2027, 1, 3))
        window.header.set_title("Painel de Gestão")
        assert window.header.date_label.text() == "Data: 03/01/2027 • Local"
        assert (management.start.date(), management.end.date()) == (QDate(2026, 12, 15), QDate(2026, 11, 30))
        assert audit.date_to.date() == QDate(2027, 1, 3)
    finally:
        window.close()


# --- Q6: toda pergunta diz qual é a resposta inicial, e ela é "Não" quando o "Sim" encerra ou grava ----

# "Sim" de propósito: nada é apagado nem encerrado, e é o que quase sempre se quer.
STARTS_IN_YES = (
    ("app.py", "Primeira Instalação da "),
    ("commercial_operations_panel.py", "Contribuição não apurada"),  # tentar de novo o que falhou
    ("members_view.py", "Confirmar Reativação"),
    ("production_view.py", "Nenhum produto cadastrado"),  # só abre o catálogo
    ("sync_view.py", "title"),  # preparar a adesão, depois de ler o que fica na estação
)


def test_every_question_declares_a_safe_starting_answer():
    import ast

    folder = ROOT / "src" / "coopera" / "presentation"
    wrong = []
    for file in sorted(folder.rglob("*.py")):
        for call in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if not (isinstance(call, ast.Call) and ast.unparse(call.func) == "QMessageBox.question"):
                continue
            default = next((k.value for k in call.keywords if k.arg == "defaultButton"), None)
            default = default or (call.args[4] if len(call.args) > 4 else None)
            if default is None or not ast.unparse(default).endswith(".No"):
                title = ast.unparse(call.args[1])
                chosen = default is not None and ast.unparse(default).endswith(".Yes")
                if not (chosen and any(file.name == name and text in title for name, text in STARTS_IN_YES)):
                    wrong.append(f"{file.name}:{call.lineno} {title}")
    assert wrong == []


# --- Q7: uma versão só, e ela aparece nas propriedades do .exe ----------------------------------------


def test_program_and_package_declare_the_same_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == config.version == coopera.__version__
    notes = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## \[(\d[\d.]*)\]", notes, re.MULTILINE).group(1) == config.version


def test_executable_carries_the_version_in_the_windows_properties(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    sys.modules.pop("build_exe", None)
    import build_exe

    class Node:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs

    names = ("VSVersionInfo", "FixedFileInfo", "StringFileInfo", "StringTable", "StringStruct", "VarFileInfo", "VarStruct")
    info = eval(build_exe.version_resource("0.10.0"), dict.fromkeys(names, Node))  # noqa: S307 - texto do próprio script
    assert info.kwargs["ffi"].kwargs == {"filevers": (0, 10, 0, 0), "prodvers": (0, 10, 0, 0)}
    table = info.kwargs["kids"][0].args[0][0]
    fields = dict(entry.args for entry in table.args[1])
    assert fields["FileVersion"] == fields["ProductVersion"] == "0.10.0"
    assert fields["ProductName"] == "Nexotiva" and fields["FileDescription"].endswith("Gestão Cooperativa Inteligente")
    written = build_exe.write_version_file(ROOT).read_text(encoding="utf-8")
    assert written == build_exe.version_resource(config.version)
    assert "version=str(_build_exe.write_version_file(" in (ROOT / "COOPERA.spec").read_text(encoding="utf-8")


# --- Q9: contagens e coluna Categoria ----------------------------------------------------------------


@pytest.mark.parametrize(("count", "text"), [(0, "0"), (7, "7"), (999, "999"), (1000, "1.000"), (1234567, "1.234.567")])
def test_counts_use_a_dot_in_the_thousands(count, text):
    assert format_count(count) == text


def test_screens_and_the_books_check_show_large_counts_with_a_dot(test_engine, admin, monkeypatch):
    view = AuditLogView(build_application_services().audit_service)
    monkeypatch.setattr(view.audit_service, "count_logs", lambda *_a, **_k: 45210)
    view.refresh()
    assert "de 45.210 encontrados" in view.lbl_count.text()
    result = BooksCheckDTO((BooksCheckItemDTO("Vendas", 45210), BooksCheckItemDTO("Caixa", 1, ("não bate",) * 1200)))
    assert result.as_text().startswith("Vendas: confere (45.210 conferidos)\nCaixa: 1.200 para verificar (1 conferido)")


def test_category_gets_room_and_gives_it_back_in_a_narrow_window(test_engine, admin):
    services = build_application_services()
    view = FinanceView(services.finance_service, services.member_service)
    try:
        table = view.table
        view.resize(1180, 760)
        view.show()
        QApplication.processEvents()
        assert table.columnWidth(3) >= 224  # "Repasse / Pagamento a Cooperados" cabe
        view.resize(720, 760)
        QApplication.processEvents()
        assert 96 <= table.columnWidth(3) < 210  # cede a folga em vez de esconder o valor
    finally:
        view.close()


# --- Q2: o roteiro manda conferir e explica a recusa da versão antiga ---------------------------------


def test_upgrade_guide_covers_the_books_check_and_the_old_refusal():
    guide = (ROOT / "docs" / "atualizacao.md").read_text(encoding="utf-8")
    assert "Auditoria → Conferir Números" in guide
    assert "Estrutura de pacote inválida: esperado ['batch.json', 'manifest.json']" in guide
    # O que o roteiro cita entre aspas é o que o programa escreve; mudou lá, muda aqui.
    source = (ROOT / "src/coopera/application/books_check_service.py").read_text(encoding="utf-8")
    for words in (
        "com preço fixado, mas só", "entregues", "os cooperados somam", "voltaram ao estoque", "o comprador devolveu",
        "a mais do que recebeu",
    ):
        assert words in guide and words in source, words
    # Botões que o roteiro manda usar: dois tinham mudado de nome no programa e ficado velhos no texto.
    screens = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "src/coopera/presentation").rglob("*.py"))
    for button in (
        "Ativar Sincronização", "Mostrar ações avançadas", "Preparar adesão de estação", "Aderir com código",
        "Informar a unidade do registro selecionado", "Conferir unidade do histórico", "Regularizar produto",
        "Criar na Pasta Padrão", "Atestar saldo antigo", "Compensar estorno duplicado", "Tentar aplicar de novo",
    ):
        assert f"**{button}" in guide and button in screens, button


def test_no_count_goes_to_the_screen_without_the_thousands_dot():
    """Olhar tela por tela deixou passar "12001 vendas em aberto" no painel; esta varredura não deixa."""
    number_and_noun = re.compile(r"""\{(?!(?:formatting\.)?format_|plural\()[^{}"]+\}[ "\n]+(?:f")?\{plural\(""")
    # "e mais 2 campos": um registro tem poucas dezenas de campos.
    few = {("reconciliation_service.py", "rest")}
    found = {
        (path.name, match.group().split("}")[0].strip("{"))
        for path in (ROOT / "src/coopera").rglob("*.py")
        for match in number_and_noun.finditer(path.read_text(encoding="utf-8"))
    }
    assert found - few == set()


def test_dashboard_warnings_show_large_counts_with_a_dot(test_engine, admin):
    window = MainWindow(services=build_application_services())
    try:
        view = window.view_dashboard
        metrics = view.dashboard_service.get_metrics()
        late = SimpleNamespace(sale_id="v1", buyer_name="Comprador", amount=Decimal("1.00"), days=40)
        metrics.receivable_alerts = [late] * 12001
        metrics.overdue_receivables_count = 11762
        metrics.total_receivable_amount = Decimal("12001.00")
        view.dashboard_service = SimpleNamespace(get_metrics=lambda: metrics)
        view.refresh()
        shown = " ".join(label.text() + label.toolTip() for label in view.findChildren(QLabel))
        assert "12.001 vendas em aberto" in shown and "(11.762 em atraso" in shown
    finally:
        window.close()
