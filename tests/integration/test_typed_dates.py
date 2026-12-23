# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A data digitada é a data gravada, ou o programa recusa e explica (22/12/2026).

Com o ``QDateEdit`` puro, ``05/11/2026`` digitado com as barras gravava ``05/12/2026`` sem aviso.
As teclas aqui são enviadas uma a uma, como no teclado, nas telas de verdade.
"""

from __future__ import annotations

import ast
import os
from datetime import date, timedelta
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from coopera.application import dtos as d  # noqa: E402
from coopera.domain.value_objects import AllocationMethod  # noqa: E402
from coopera.presentation.components.date_field import DateField, dates_are_valid  # noqa: E402
from coopera.presentation.dialogs.cost_dialog import CostDialog  # noqa: E402
from coopera.presentation.dialogs.member_dialog import MemberDialog  # noqa: E402
from coopera.presentation.dialogs.production_dialog import ProductionDialog  # noqa: E402
from coopera.presentation.dialogs.sale_dialog import SaleDialog  # noqa: E402
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog  # noqa: E402
from coopera.presentation.views.titles_panel import TitleDialog  # noqa: E402
from tests.integration import test_refused_commands_leave_no_trace as scenario  # noqa: E402

w = scenario.w
PRESENTATION = Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation"
LAST_YEAR = date.today().year - 1


@pytest.fixture
def warnings(monkeypatch):
    seen: list[str] = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, _title, text="", *_a: seen.append(text))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    QApplication.instance() or QApplication([])
    return seen


def _enter(field: DateField) -> None:
    window = field.window()
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    field.clearFocus()
    field.setFocus(Qt.FocusReason.TabFocusReason)


def _type(field: DateField, text: str, *, leave: bool = True) -> None:
    """Entra no campo, digita tecla a tecla e sai com Tab."""
    _enter(field)
    QTest.keyClicks(field, text)
    if leave:
        QTest.keyClick(field, Qt.Key.Key_Tab)


def _cost(w):
    form = CostDialog(w.s.product_service.list_products())
    form.allocation_combo.setCurrentIndex(form.allocation_combo.findData(AllocationMethod.PROPORTIONAL))
    form.description_input.setText("Luz")
    form.amount_input.setText("10,00")

    def save():
        form._on_confirm()
        return form.result_create and w.s.cost_service.create_cost(form.result_create).cost_date

    return form.date_input, save


def _transaction(w):
    form = TransactionDialog(w.s.finance_service.list_categories(), w.s.member_service.list_members())
    form.desc_input.setText("Frete")
    form.category_combo.setCurrentIndex(0)
    form.amount_input.setText("10,00")

    def save():
        form.save_btn.click()
        if form.result() != QDialog.DialogCode.Accepted:
            return None
        return w.s.finance_service.record_transaction(form.get_dto()).transaction_date

    return form.date_input, save


def _harvest(w):
    form = ProductionDialog(w.s.member_service.list_members(), w.s.product_service.list_products())
    form.member_combo.setCurrentIndex(1)
    form.product_combo.setCurrentIndex(0)
    form.quantity_input.setText("10")
    form.unit_input.setText("kg")

    def save():
        form.save_btn.click()
        if form.result() != QDialog.DialogCode.Accepted:
            return None
        return w.s.production_service.record_production(form.get_dto()).production_date

    return form.date_input, save


def _sale(w):
    form = SaleDialog(w.s.buyer_service.list_buyers(), w.s.product_service.list_products())
    form.buyer_combo.setCurrentIndex(0)
    form.qty_input.setText("5")
    form.price_input.setText("2,00")
    form.add_item_btn.click()

    def save():
        form.save_btn.click()
        return form.get_create_dto().sale_date if form.result() == QDialog.DialogCode.Accepted else None

    return form.date_input, save


def _title(w):
    form = TitleDialog(w.s.title_service, w.s.member_service.list_members())
    form.desc_input.setText("Frete")
    form.amount_input.setText("10,00")

    def save():
        form.btn_save.click()
        return form.created_titles[0].issue_date if form.result() == QDialog.DialogCode.Accepted else None

    return form.issue_date, save


SCREENS = {"custo": _cost, "caixa": _transaction, "colheita": _harvest, "venda": _sale, "título": _title}


@pytest.mark.parametrize("screen", SCREENS)
@pytest.mark.parametrize("typed", [f"05/11/{LAST_YEAR}", f"0511{LAST_YEAR % 100}"])
def test_typed_date_is_the_saved_date(w, warnings, screen, typed):
    field, save = SCREENS[screen](w)
    _type(field, typed)
    assert field.text() == f"05/11/{LAST_YEAR}"
    assert save() == date(LAST_YEAR, 11, 5), warnings


@pytest.mark.parametrize(("screen", "typed", "reason"), [
    ("custo", f"31/02/{LAST_YEAR}", "não existe no calendário"), ("caixa", "05/11", "não é uma data completa"),
    ("colheita", "22/12/0026", "Confira o ano"), ("venda", "", "Informe a data"),
    ("título", "29022023", "não existe no calendário"),
])
def test_wrong_date_is_refused_with_a_reason_and_stays_visible(w, warnings, screen, typed, reason):
    field, save = SCREENS[screen](w)
    before = scenario._counts()
    if typed:
        _type(field, typed)
    else:
        _enter(field)
        QTest.keyClick(field, Qt.Key.Key_Delete)
        QTest.keyClick(field, Qt.Key.Key_Tab)
    assert field.text() == typed
    assert save() is None
    assert len(warnings) == 1 and reason in warnings[0]
    assert scenario._counts() == before
    _type(field, f"05/11/{LAST_YEAR}")  # corrige sem reabrir
    assert save() == date(LAST_YEAR, 11, 5), warnings


def test_enter_right_after_typing_saves_the_typed_date(w, warnings):
    field, save = _transaction(w)
    _type(field, f"05/11/{LAST_YEAR}", leave=False)
    assert save() == date(LAST_YEAR, 11, 5)


@pytest.fixture
def host(warnings):
    window = QWidget()
    layout = QVBoxLayout(window)
    first, field = QLineEdit(), DateField(QDate(2026, 12, 22))
    field.setAccessibleName("Data de teste")
    layout.addWidget(first)
    layout.addWidget(field)
    window.first, window.field = first, field
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    yield window
    window.close()


@pytest.mark.parametrize("typed", [
    "05/11/2025", "5/11/2025", "05112025", "05/11/25", "051125", "05-11-2025", "05.11.2025", " 5/11/2025 ",
])
def test_every_accepted_way_of_writing(host, typed):
    _type(host.field, typed)
    assert host.field.text() == "05/11/2025" and host.field.date() == QDate(2025, 11, 5)


def test_pasted_dates(host):
    field, clipboard = host.field, QApplication.clipboard()
    for pasted, expected in (("05/11/2025", "05/11/2025"), ("05/11/26", "05/11/2026"), ("2025-11-05", "05/11/2025")):
        clipboard.setText(pasted)
        host.first.setFocus()
        field.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(field, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        assert field.date().toString("dd/MM/yyyy") == expected


def test_changes_are_announced_once_and_only_with_complete_dates(host):
    seen = []
    host.field.dateChanged.connect(lambda value: seen.append(value.toPython()))
    _type(host.field, "05/11/2025")
    _type(host.field, "31/02/2025")
    assert seen == [date(2025, 11, 5)]


def test_calendar_opens_on_the_typed_date_and_its_choice_is_kept(host):
    field = host.field
    _type(field, "05/11/2025", leave=False)
    arrow = field.rect().center()
    arrow.setX(field.rect().right() - 8)
    QTest.mouseClick(field, Qt.MouseButton.LeftButton, pos=arrow)
    calendar = field.calendarWidget()
    assert calendar.isVisible() and calendar.selectedDate() == QDate(2025, 11, 5)
    calendar.activated.emit(QDate(2025, 11, 20))
    calendar.window().close()
    assert field.date() == QDate(2025, 11, 20) and field.text() == "20/11/2025"


def test_limits_are_explained_instead_of_changing_the_date(host, warnings):
    field = host.field
    field.setMaximumDate(QDate(2026, 12, 22))
    _type(field, "22/12/2062")
    assert field.text() == "22/12/2062" and not dates_are_valid(host, field)
    assert "não pode ser depois de 22/12/2026" in warnings[-1] and "Data de teste" in warnings[-1]
    field.setEnabled(False)
    assert dates_are_valid(host, field)  # campo desligado não conta


def test_short_year_far_ahead_asks_for_four_digits(host):
    _type(host.field, "31/12/99")
    assert "quatro dígitos" in host.field.problem()


def test_arrow_keys_move_by_day_and_tab_leaves_at_once(host):
    field = host.field
    field.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(field, Qt.Key.Key_Down)
    assert field.date() == QDate(2026, 12, 21)
    QTest.keyClick(field, Qt.Key.Key_PageDown)
    assert field.date() == QDate(2026, 11, 21)
    QTest.keyClick(field, Qt.Key.Key_Tab)
    assert not field.hasFocus()


def test_member_without_admission_date_stays_without_it(w, warnings):
    """M2: abrir e salvar um cooperado sem data de ingresso gravava a data de hoje."""
    member = w.s.member_service.create_member(d.MemberCreateDTO(name="Raimundo Fictício", admission_date=None))
    form = MemberDialog(member)
    form.save_btn.click()
    assert form.result() == QDialog.DialogCode.Accepted
    assert w.s.member_service.update_member(form.get_update_dto()).admission_date is None
    _type(form.date_input, "05/11/1998")
    assert form.get_update_dto().admission_date == date(1998, 11, 5)


def _classes_with_dates(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            names = {n.func.id for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
            if "DateField" in names:
                yield node.name, names


def test_every_screen_uses_the_common_date_field_and_checks_it():
    """Falha se alguém voltar ao ``QDateEdit`` puro ou esquecer de conferir a data antes de gravar."""
    pure, unchecked = [], []
    for path in PRESENTATION.rglob("*.py"):
        if path.name == "date_field.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = getattr(node, "id", None) or getattr(node, "attr", None)
            if isinstance(node, ast.ImportFrom):
                name = next((a.name for a in node.names if a.name in ("QDateEdit", "QDateTimeEdit")), None)
            if name in ("QDateEdit", "QDateTimeEdit"):
                pure.append(f"{path.name}:{node.lineno}")
        unchecked += [f"{path.name}:{cls}" for cls, names in _classes_with_dates(tree) if "dates_are_valid" not in names]
    assert pure == [] and unchecked == []


def test_future_tolerance_of_one_day_is_not_lost(host):
    host.field.setMaximumDate(QDate.currentDate().addDays(1))
    tomorrow = date.today() + timedelta(days=1)
    _type(host.field, tomorrow.strftime("%d/%m/%Y"))
    assert host.field.date().toPython() == tomorrow
