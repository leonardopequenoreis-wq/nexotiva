# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 224 — pendências de tela do teste de usabilidade de 20/12/2026 (U2, U8, U11, U13, U14, U15).

Cada teste cita o achado do relatório ``Nexotiva_Teste_Usabilidade_Interface_2026-12-20.md``.
"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QTableWidget, QTableWidgetItem

from coopera.application.dtos import BuyerCreateDTO, MemberCreateDTO, ProductCreateDTO
from coopera.domain.value_objects import BuyerType
from coopera.presentation.components.responsive_layout import DialogScrollArea
from coopera.presentation.dialogs.production_dialog import ProductionDialog
from coopera.presentation.dialogs.sale_dialog import SaleDialog
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.fonts import load_nexotiva_fonts
from coopera.presentation.styles.theme import get_application_stylesheet
from coopera.presentation.styles.tokens import ACTIVE_THEME


@pytest.fixture(autouse=True)
def _modal_boxes_fail_fast(monkeypatch):
    """Uma caixa modal aqui esperaria um clique que nunca vem: ela é anotada e respondida com "Não".

    Lançar um erro não bastaria: dentro de um slot do Qt (clique, fechamento) o PySide só imprime o
    erro e o teste seguiria verde. Por isso a conferência é feita no fim de cada teste. Testes que
    esperam uma pergunta trocam ``QMessageBox.question`` pelo seu próprio substituto.
    """
    unexpected: list[str] = []

    def _record(*args, **_kwargs):
        unexpected.append(" | ".join(str(a) for a in args if isinstance(a, str)))
        return QMessageBox.StandardButton.No

    for name in ("warning", "critical", "information", "question"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(_record))
    yield unexpected
    assert not unexpected, f"Caixa de mensagem inesperada: {unexpected}"


@pytest.fixture
def window(test_engine):
    app = QApplication.instance() or QApplication([])
    load_nexotiva_fonts()
    app.setStyleSheet(get_application_stylesheet())
    widget = MainWindow()
    widget.resize(980, 620)
    widget.show()
    QApplication.processEvents()
    yield widget
    widget.confirm_close = False  # o fechamento do teste não pergunta nada
    widget.close()


def _member_and_product(window):
    member = window.member_service.create_member(
        MemberCreateDTO(name="Raimundo Teste", community="Santa Maria")
    )
    product = window.product_service.create_product(ProductCreateDTO(name="Castanha Teste", default_unit="kg"))
    return member, product


# --- U2: diálogos sem rolagem lateral --------------------------------------------------------------


def _horizontal_overflow(dialog) -> int:
    scroll = dialog.findChild(DialogScrollArea)
    assert scroll is not None
    return scroll.horizontalScrollBar().maximum()


def test_u2_harvest_and_finance_dialogs_open_without_sideways_scroll(window):
    member, product = _member_and_product(window)
    # Nome e comunidade longos de verdade: sem o ajuste, a lista alarga a janela até caber tudo.
    long_member = window.member_service.create_member(
        MemberCreateDTO(
            name="Maria Aparecida dos Santos Nascimento Ferreira",
            community="Comunidade Ribeirinha de São Sebastião do Arapiuns",
        )
    )
    cats = window.finance_service.list_categories()
    for dialog in (
        ProductionDialog([member, long_member], [product], parent=window),
        TransactionDialog(cats, [member, long_member], parent=window),
    ):
        try:
            dialog.show()
            QApplication.processEvents()
            assert _horizontal_overflow(dialog) == 0, f"{type(dialog).__name__} abriu com rolagem lateral"
        finally:
            dialog.close()


def _cut_placeholders(dialog) -> list[str]:
    from PySide6.QtWidgets import QLineEdit

    cut = []
    for field in dialog.findChildren(QLineEdit):
        text = field.placeholderText()
        if not text or not field.isVisible():
            continue
        room = field.contentsRect().width() - 22  # folga do padding de 10 px de cada lado do tema
        if field.fontMetrics().horizontalAdvance(text) > room:
            cut.append(f"{field.accessibleName() or text}: «{text}» em {room}px")
    return cut


def test_u2_example_texts_fit_inside_their_fields(window):
    member, product = _member_and_product(window)
    cats = window.finance_service.list_categories()
    for dialog in (
        ProductionDialog([member], [product], parent=window),
        TransactionDialog(cats, [member], parent=window),
    ):
        try:
            dialog.show()
            QApplication.processEvents()
            assert not _cut_placeholders(dialog), "\n".join(_cut_placeholders(dialog))
        finally:
            dialog.close()


# --- U8: botão Sair com alvo de clique adequado ---------------------------------------------------


def test_u8_logout_button_is_at_least_24px_tall(window):
    assert window.sidebar.btn_logout.height() >= 24, window.sidebar.btn_logout.height()


# --- U11: Cancelar a venda com itens pergunta antes ----------------------------------------------


def _sale_with_one_item(window):
    buyer = window.buyer_service.create_buyer(BuyerCreateDTO("Feira Teste", BuyerType.FEIRANTE))
    product = window.product_service.create_product(ProductCreateDTO("Farinha Teste", default_unit="kg"))
    dialog = SaleDialog([buyer], [product], parent=window)
    dialog.show()
    QApplication.processEvents()
    dialog.buyer_combo.setCurrentIndex(0)
    dialog.qty_input.setText("2")
    dialog.price_input.setText("10,00")
    dialog.add_item_btn.click()
    assert len(dialog.items_data) == 1
    return dialog


def test_u11_cancelling_a_sale_with_items_asks_and_no_keeps_the_items(window, monkeypatch):
    asked: list[str] = []

    def _answer_no(_parent, title, text, *_args):
        asked.append(f"{title}: {text}")
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", staticmethod(_answer_no))
    dialog = _sale_with_one_item(window)
    try:
        dialog.cancel_btn.click()
        QApplication.processEvents()
        assert len(asked) == 1 and "1 item incluído" in asked[0]
        assert dialog.isVisible() and dialog.result() == 0
        assert len(dialog.items_data) == 1
    finally:
        dialog.items_data.clear()
        dialog.close()


def test_u11_confirming_the_discard_closes_the_sale(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    dialog = _sale_with_one_item(window)
    dialog.cancel_btn.click()
    QApplication.processEvents()
    assert dialog.result() == QDialog.DialogCode.Rejected and not dialog.isVisible()


def test_u11_escape_also_asks_before_discarding(window, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    asked: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: asked.append(a[1]) or QMessageBox.StandardButton.No)
    )
    dialog = _sale_with_one_item(window)
    try:
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        QApplication.processEvents()
        assert asked == ["Descartar a venda?"] and dialog.isVisible()
    finally:
        dialog.items_data.clear()
        dialog.close()


def test_u11_closing_from_code_does_not_ask(window):
    dialog = _sale_with_one_item(window)
    dialog.close()  # fechamento pedido pelo programa: a fixture faria o teste falhar se perguntasse
    QApplication.processEvents()
    assert not dialog.isVisible()


def test_u11_an_empty_sale_closes_without_asking(window):
    buyer = window.buyer_service.create_buyer(BuyerCreateDTO("Feira Vazia", BuyerType.FEIRANTE))
    product = window.product_service.create_product(ProductCreateDTO("Mel Teste", default_unit="kg"))
    dialog = SaleDialog([buyer], [product], parent=window)
    dialog.show()
    QApplication.processEvents()
    dialog.cancel_btn.click()  # a fixture faria o teste falhar se aparecesse uma pergunta
    assert dialog.result() == QDialog.DialogCode.Rejected


# --- U13: fechar pelo X pergunta antes -----------------------------------------------------------


def test_u13_closing_the_window_asks_with_no_as_default(window, monkeypatch):
    asked: list[tuple] = []

    def _answer(_parent, title, text, buttons, default):
        asked.append((title, text, default))
        return QMessageBox.StandardButton.No if len(asked) == 1 else QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(_answer))
    window.confirm_close = True
    window.close()
    QApplication.processEvents()
    assert window.isVisible(), "respondeu Não e a janela fechou"
    assert asked[0][2] == QMessageBox.StandardButton.No
    assert "já está gravado" in asked[0][1]
    window.close()
    QApplication.processEvents()
    assert not window.isVisible() and len(asked) == 2


def test_u13_no_question_when_hidden_after_logout_or_when_turned_off(window):
    window.confirm_close = False
    window.close()  # a fixture faria o teste falhar se aparecesse uma pergunta
    assert not window.isVisible()
    window.show()
    window.confirm_close = True
    window.hide()  # como depois de "Sair": a janela some antes de o programa fechá-la
    window.close()
    assert not window.isVisible()


# --- U14: linha selecionada bem visível ----------------------------------------------------------


def test_u14_selected_table_row_is_painted_with_the_strong_accent(window):
    """Vale para cada estilo nativo disponível, não só para o do processo de teste.

    Outro módulo de teste liga a plataforma "offscreen", que usa o estilo Fusion; no Windows de
    verdade o estilo é o "windows11", que ignorava a cor de seleção do tema.
    """
    from PySide6.QtWidgets import QStyleFactory

    accent = QColor(ACTIVE_THEME.colors.selected_accent)
    available = {key.lower(): key for key in QStyleFactory.keys()}
    styles = [available[k] for k in ("windows11", "windowsvista", "fusion") if k in available]
    assert styles, QStyleFactory.keys()
    for key in styles:
        native = QStyleFactory.create(key)
        table = QTableWidget(2, 2, window)
        table.setStyle(native)
        for row in range(2):
            for col in range(2):
                table.setItem(row, col, QTableWidgetItem(f"{row}-{col}"))
        table.resize(300, 120)
        table.show()
        table.setFocus()
        table.selectRow(0)
        QApplication.processEvents()
        image = table.viewport().grab().toImage()
        y = table.rowViewportPosition(0) + table.rowHeight(0) // 2
        hits = sum(1 for x in range(0, image.width(), 3) if QColor(image.pixel(x, y)) == accent)
        table.hide()
        table.deleteLater()
        assert hits > 10, f"estilo {key}: a linha selecionada não usa o verde forte"


def test_u14_theme_has_an_explicit_selected_item_rule_for_tables():
    """Sem plataforma nativa (o "offscreen" dos testes) o pixel não mostra a falha; a regra, sim.

    No Windows 11 o estilo nativo só respeita a cor do tema quando há uma regra ``::item`` explícita.
    """
    import re

    c = ACTIVE_THEME.colors
    css = get_application_stylesheet()
    rule = re.search(r"QTableWidget::item:selected[^{]*\{([^}]*)\}", css)
    assert rule, "falta a regra QTableWidget::item:selected no tema"
    body = rule.group(1).lower()
    assert f"background-color: {c.selected_accent}".lower() in body
    assert f"color: {c.selected_text}".lower() in body


# --- U15: origem da colheita começa vazia --------------------------------------------------------


def test_u15_choosing_the_member_does_not_fill_the_origin_with_the_community(window):
    member, product = _member_and_product(window)
    other = window.member_service.create_member(MemberCreateDTO(name="Joana Teste", community="Boa Vista"))
    dialog = ProductionDialog([member, other], [product], parent=window)
    try:
        for index in range(dialog.member_combo.count()):
            dialog.member_combo.setCurrentIndex(index)
            QApplication.processEvents()
            assert dialog.location_input.text() == ""
        dialog.location_input.setText("lote 14")
        dialog.member_combo.setCurrentIndex(0)
        assert dialog.location_input.text() == "lote 14"  # trocar o cooperado não apaga o que foi digitado
    finally:
        dialog.close()
