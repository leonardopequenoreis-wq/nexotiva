# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Correções da análise Qt e UX de 22/12/2026 (itens P1 e P2).

Enter não descarta formulário, a lista de Títulos aparece em tela comum, a janela mínima não corta nem
sobrepõe controles, nada pisca na abertura e o relatório demorado não congela a tela.
"""

from __future__ import annotations

import ast
import itertools
import os
import re
import threading
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import coopera.presentation as presentation  # noqa: E402
import coopera.presentation.app as app_module  # noqa: E402
from coopera.application.dtos import FinancialTitleCreateDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.value_objects import TitleOriginType, TitleType  # noqa: E402
from coopera.presentation.components.background_task import NonClosableProgressDialog  # noqa: E402
from coopera.presentation.components.responsive_layout import (  # noqa: E402
    CompactTableWidget,
    keep_rows_visible,
)
from coopera.presentation.components.stat_card import StatCard  # noqa: E402
from coopera.presentation.components.wrapping_bar import WrappingBar  # noqa: E402
from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog  # noqa: E402
from coopera.presentation.main_window import MainWindow  # noqa: E402
from coopera.presentation.styles.fonts import load_nexotiva_fonts  # noqa: E402
from coopera.presentation.styles.theme import get_application_stylesheet  # noqa: E402
from coopera.presentation.styles.tokens import ACTIVE_THEME  # noqa: E402
from coopera.presentation.views import commercial_operations_panel as operations  # noqa: E402
from coopera.presentation.views.custody_authorizations_panel import (
    CustodyAuthorizationDialog,  # noqa: E402
)
from coopera.presentation.views.reports_view import ReportsView  # noqa: E402
from coopera.presentation.views.titles_panel import (  # noqa: E402
    RetainContributionDialog,
    ReverseRetentionDialog,
)
from tests.integration import test_forms_explain_what_is_wrong as forms  # noqa: E402

w = forms.w
warnings = forms.warnings
D = Decimal


@pytest.fixture
def app():
    instance = QApplication.instance() or QApplication([])
    before = instance.styleSheet()
    load_nexotiva_fonts()
    instance.setStyleSheet(get_application_stylesheet())
    yield instance
    instance.setStyleSheet(before)


# --- P1: Enter -------------------------------------------------------------------------------------
class _Record(SimpleNamespace):
    """Registro com qualquer campo: texto para nomes e notas, 5 para o resto."""

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        return "" if name.endswith(("name", "notes", "reference")) else D("5")


def _operation() -> _Record:
    return _Record(member_name="Ana", buyer_name="Feira", product_name="Cacau", unit="kg", id="x", operation_date=forms.DAY)


OTHER_FORMS = {
    "contagem física": lambda w: PhysicalCountDialog(w.s.inventory_service, w.s.inventory_service.get_stock_position()),
    "autorizar custódia": lambda w: CustodyAuthorizationDialog(
        w.s.custody_authorization_service, w.s.member_service.list_members(), w.s.product_service.list_products()),
    "entrega mediada": lambda w: operations.OperationDeliveryFormDialog(w.s.automatic_contribution_service, _operation()),
    "confirmar preço": lambda w: operations.ConfirmDeliveryPriceDialog(MagicMock(), _Record(unit="kg", delivery_date=forms.DAY)),
    "estornar retenção": lambda w: ReverseRetentionDialog(MagicMock(), _Record(description="Acerto", member_name="Ana", id="t")),
    "reter contribuição": lambda w: RetainContributionDialog(MagicMock(), _Record(description="Acerto", member_name="Ana", id="t")),
}
ALL_FORMS = {**{name: build for name, (build, _button, _steps) in forms.FORMS.items()}, **OTHER_FORMS}


def _fields(form: QWidget) -> list[QWidget]:
    """Campos de texto; no formulário só com listas, as próprias listas."""
    texts = [
        field for field in form.findChildren(QLineEdit)
        if field.isVisible() and field.isEnabled() and not field.isReadOnly()
        and not isinstance(field.parent(), QComboBox | QAbstractSpinBox)
    ]
    return texts or [combo for combo in form.findChildren(QComboBox) if combo.isVisible() and combo.isEnabled()]


@pytest.mark.parametrize("name", sorted(ALL_FORMS))
def test_enter_never_discards_what_was_typed(w, warnings, app, name):
    form = ALL_FORMS[name](w)
    form.show()
    QApplication.processEvents()
    clicked: list[str] = []
    for button in form.findChildren(QPushButton):
        button.clicked.connect(lambda _checked=False, b=button: clicked.append(b.text()))
    fields = _fields(form)
    assert fields, f"{name}: nenhum campo para testar"
    for field in fields:
        QTest.keyClicks(field, "5")
        QTest.keyClick(field, Qt.Key.Key_Return)
        assert not {"Cancelar", "Fechar"} & set(clicked), f"{name}: Enter em '{field.accessibleName()}' clicou {clicked}"
        if not form.isVisible():
            break  # Enter salvou o formulário já completo
    form.done(0)


def test_every_form_with_a_cancel_button_says_what_enter_does():
    """Sem botão padrão, o Qt entrega o Enter ao primeiro botão criado, que costuma ser "Cancelar"."""
    missing = []
    for path in Path(presentation.__file__).parent.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.ClassDef) or not any("Dialog" in ast.unparse(base) for base in node.bases):
                continue
            body = ast.get_source_segment(source, node)
            if 'QPushButton("Cancelar' not in body or "setDefault(True)" in body:
                continue
            if body.count("setAutoDefault(False)") < body.count("QPushButton("):
                missing.append(f"{path.name}:{node.lineno} {node.name}")
    assert not missing, f"Enter pode cancelar estes formulários: {missing}"


def test_enter_in_the_physical_count_goes_to_the_next_product(app):
    positions = [
        SimpleNamespace(product_id=str(i), product_name=f"Produto {i}", unit="kg", own_balance=D("10"),
                        reserved_quantity=D(0), balance=D("10"), available_balance=D("10"), custody_balance=D(0))
        for i in range(3)
    ]
    service = MagicMock(last_count_day=date.today)
    dialog = PhysicalCountDialog(service, [_Record(**vars(p)) for p in positions])
    dialog.show()
    dialog.activateWindow()
    QApplication.processEvents()
    order = [*dialog._count_inputs, dialog.reason_input]
    order[0].setFocus()
    for current, following in itertools.pairwise(order):
        QTest.keyClick(current, Qt.Key.Key_Return)
        assert dialog.focusWidget() is following
    assert dialog.isVisible()
    dialog.done(0)


# --- P1 e P2: tamanho das telas --------------------------------------------------------------------
@pytest.fixture
def window(test_engine, app):
    widget = MainWindow()
    widget.show()
    yield widget
    widget.close()


def _visible_rows(table: QTableWidget) -> float:
    return table.viewport().height() / table.verticalHeader().defaultSectionSize()


@pytest.mark.parametrize("size", [(1366, 700), (860, 480)])
def test_titles_list_shows_at_least_five_rows(window, size):
    for number in range(6):  # sem títulos a lista fica escondida
        window.title_service.create_title(FinancialTitleCreateDTO(
            TitleType.PAYABLE, forms.DAY, forms.DAY, D("100"), TitleOriginType.MANUAL, f"Frete {number}"))
    window.resize(*size)
    window._on_navigate("finance")
    tabs = window.view_finance.findChild(QTabWidget)
    tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i) == "Títulos"))
    QApplication.processEvents()
    table = next(t for t in tabs.currentWidget().findChildren(QTableWidget) if "títulos" in t.accessibleName().lower())
    assert table.isVisible() and table.rowCount() == 6
    assert _visible_rows(table) >= 5, _visible_rows(table)


PAGES = ("dashboard", "members", "production", "receiving", "finance", "sales", "inventory", "costs", "economic", "backup")


def _problems(page: QWidget) -> list[str]:
    found = []
    buttons = [b for b in page.findChildren(QPushButton) if b.isVisible()]
    for button in buttons:
        need = button.minimumSizeHint()
        if button.width() < need.width() or button.height() < need.height():
            found.append(f"botão cortado: {button.text()} {button.size().toTuple()} < {need.toTuple()}")
    for i, one in enumerate(buttons):
        for other in buttons[i + 1:]:
            if one.parent() is other.parent() and one.geometry().intersects(other.geometry()):
                found.append(f"botões sobrepostos: {one.text()} e {other.text()}")
    for card in page.findChildren(StatCard):
        for label in card.findChildren(QLabel):
            if label.isVisible() and label.wordWrap() and label.height() < label.heightForWidth(label.width()):
                found.append(f"texto cortado: {label.text()}")
    return found


@pytest.mark.parametrize("size", [(860, 480), (1366, 700)])
@pytest.mark.parametrize("page", PAGES)
def test_nothing_is_cut_or_overlapped(window, page, size):
    window.resize(*size)
    window._on_navigate(page)
    QApplication.processEvents()
    view = window.stack.currentWidget()
    tabs = view.findChild(QTabWidget)
    problems = []
    for index in range(tabs.count() if tabs else 1):
        if tabs:
            tabs.setCurrentIndex(index)
        QApplication.processEvents()
        problems += _problems(view)
    assert not problems, problems


def test_wrapping_bar_keeps_one_line_when_it_fits_and_wraps_when_it_does_not(app):
    host = QWidget()
    bar = WrappingBar()
    bar.setSpacing(10)
    items = [QWidget() for _ in range(3)]
    for item in items:
        item.setFixedSize(100, 30)
    bar.addWidget(items[0])
    bar.addWidget(items[1])
    bar.addStretch(1)
    bar.addWidget(items[2])
    outer = QVBoxLayout(host)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.addLayout(bar)
    host.resize(500, 200)
    host.show()
    QApplication.processEvents()
    assert len({item.y() for item in items}) == 1
    assert items[2].geometry().right() == 499  # o que vem depois do espaço encosta à direita
    assert (bar.heightForWidth(500), bar.heightForWidth(210), bar.heightForWidth(100)) == (30, 70, 110)
    assert bar.minimumSize().width() == 100 and bar.sizeHint().width() == 320
    items[1].hide()
    assert bar.heightForWidth(210) == 30  # item escondido não ocupa lugar

    assert bar.takeAt(9) is None and bar.itemAt(9) is None
    assert bar.takeAt(0).widget() is items[0] and bar.count() == 2
    assert WrappingBar().sizeHint().isEmpty()
    host.close()


def test_wrapping_bar_gives_the_spare_width_to_the_stretched_item(app):
    host = QWidget()
    bar = WrappingBar()
    wide, fixed = QPushButton("Criar"), QPushButton("Rápido")
    bar.addWidget(wide, 1)
    bar.addWidget(fixed)
    host.setLayout(bar)
    bar.setContentsMargins(0, 0, 0, 0)
    host.resize(600, 40)
    host.show()
    QApplication.processEvents()
    assert fixed.width() == fixed.sizeHint().width()
    assert wide.width() > wide.sizeHint().width() and fixed.geometry().right() == 599
    host.close()


def test_compact_table_asks_only_for_its_minimum(app):
    table = CompactTableWidget(0, 2)
    keep_rows_visible(table, 2)
    assert table.sizeHint().height() == table.minimumHeight() >= 2 * table.verticalHeader().defaultSectionSize()


# --- P2: rolagem -----------------------------------------------------------------------------------
def _luminance(color: str) -> float:
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def test_scrollbars_are_visible_in_both_directions():
    css = get_application_stylesheet()
    colors = ACTIVE_THEME.colors
    for direction in ("vertical", "horizontal"):
        handle = re.search(rf"QScrollBar::handle:{direction} \{{(.*?)\}}", css, re.DOTALL).group(1)
        assert colors.border_control in handle
        light, dark = sorted((_luminance(colors.bg_main), _luminance(colors.border_control)), reverse=True)
        assert (light + 0.05) / (dark + 0.05) >= 3
    assert "QScrollBar::add-page" in css and "QScrollBar::add-line" in css


def test_list_boxes_keep_their_arrow():
    """A regra que tira a moldura do botão também apaga a seta do Qt: ela precisa vir de um arquivo."""
    css = get_application_stylesheet()
    arrow = re.search(r'QComboBox::down-arrow, QDateEdit::down-arrow \{\s*image: url\("(.+?)"\)', css)
    assert arrow and Path(arrow.group(1)).is_file()


# --- P2: abertura ----------------------------------------------------------------------------------
class _StrayWindows(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[str] = []

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow() and not isinstance(obj, QMainWindow):
            self.seen.append(f"{type(obj).__name__} {getattr(obj, 'text', str)()}")
        return False


def test_no_loose_window_flashes_while_the_screens_are_built(test_engine, app):
    watcher = _StrayWindows()
    app.installEventFilter(watcher)
    try:
        window = MainWindow()
    finally:
        app.removeEventFilter(watcher)
    assert watcher.seen == []
    window.close()


def test_theme_is_suspended_while_building_and_always_comes_back(app):
    theme = app.styleSheet()
    assert theme
    with app_module._theme_applied_at_the_end(app):
        assert app.styleSheet() == ""
    assert app.styleSheet() == theme
    with pytest.raises(RuntimeError), app_module._theme_applied_at_the_end(app):
        raise RuntimeError("falha simulada")
    assert app.styleSheet() == theme


@pytest.mark.parametrize("fails", [False, True])
def test_opening_notice_is_shown_while_building_and_gone_before_the_login(monkeypatch, app, fails):
    seen: dict[str, bool] = {}
    notices = []
    show_notice = app_module._show_opening_notice
    monkeypatch.setattr(app_module, "_show_opening_notice", lambda a: notices.append(show_notice(a)) or notices[0])

    class _Window:
        def __init__(self, services) -> None:
            seen["montando"] = notices[0].isVisible()
            if fails:
                raise RuntimeError("falha simulada")

        def authenticate_and_initialize(self) -> bool:
            seen["login"] = notices[0].isVisible()
            return False

    monkeypatch.setattr(app_module, "MainWindow", _Window)
    monkeypatch.setattr(app_module, "is_first_installation", lambda: False)
    monkeypatch.setattr(app_module, "check_schema_compatibility", lambda: None)
    monkeypatch.setattr(app_module, "build_application_services", object)
    monkeypatch.setattr(app_module, "shutdown_database", lambda: True)
    if fails:
        with pytest.raises(RuntimeError):
            app_module._run_desktop_app(app)
        assert seen == {"montando": True}
    else:
        assert app_module._run_desktop_app(app) == 0
        assert seen == {"montando": True, "login": False}
    assert not notices[0].isVisible()
    assert notices[0].message().startswith("Abrindo ")


# --- P2: relatório em segundo plano ----------------------------------------------------------------
@pytest.fixture
def reports(w, app):
    view = ReportsView(w.s.report_service, w.s.member_service)
    view.show()
    yield view
    view.close()


def test_long_report_leaves_the_window_responding(reports):
    release = threading.Event()
    seen: dict[str, object] = {"ticks": 0}
    timer = QTimer()

    def tick() -> None:
        seen["ticks"] += 1
        if seen["ticks"] == 3:  # a tela atendeu três eventos com o relatório ainda em andamento
            dialog = reports.findChild(NonClosableProgressDialog)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            dialog.close()
            seen["aviso continua"] = dialog.isVisible()
            release.set()

    def action() -> None:
        seen["terminou"] = release.wait(10)
        seen["thread"] = threading.current_thread() is threading.main_thread()
        seen["operador"] = SessionContext.get_current_user()

    timer.timeout.connect(tick)
    timer.start(5)
    reports._run_with_busy_feedback("Gerando...", action)
    timer.stop()
    assert seen["terminou"] and seen["aviso continua"] and seen["thread"] is False
    assert seen["operador"] == SessionContext.get_current_user() is not None
    assert QApplication.overrideCursor() is None


def test_report_error_reaches_the_screen_that_asked_for_it(reports):
    def action() -> None:
        raise PermissionError("arquivo aberto em outro programa")

    with pytest.raises(PermissionError, match="aberto em outro programa"):
        reports._run_with_busy_feedback("Gerando...", action)
    assert QApplication.overrideCursor() is None
    assert not any(dialog.isVisible() for dialog in reports.findChildren(NonClosableProgressDialog))
