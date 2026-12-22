# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Detalhes menores de UX (Inc 150, avaliação de 11/12/2026, itens 11 a 16).

11. Ícones repetidos no menu: Painel e Análise Gerencial (grade), Recebimentos e Estoque (caixa),
    Planejamento e Indicadores (linha de tendência). Cada item passa a ter o seu.
12. O botão "Ativar Sincronização v0.9" mostrava a versão interna.
13. Textos cortados com reticências nas tabelas, sem jeito de ler o resto: a dica (ao passar o
    mouse) mostra o texto inteiro quando ele não cabe.
14. Linha solta acima das tabelas: o canto arredondado da moldura ficava coberto pelo cabeçalho e a
    borda de cima aparecia separada.
15. Estoque zerado em vermelho, como se fosse erro: zero passa a cinza; vermelho só para negativo.
16. Botões desativados sem dizer por quê (Recebimentos e Títulos): a dica explica o motivo.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QPushButton,
    QStyleFactory,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.presentation.styles.theme import get_application_stylesheet  # noqa: E402


@pytest.fixture
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def styled_app(qt_app):
    previous = qt_app.styleSheet()
    qt_app.setStyleSheet(get_application_stylesheet())
    try:
        yield qt_app
    finally:
        qt_app.setStyleSheet(previous)


# --- 11. Um ícone para cada item do menu ---------------------------------------------------------

def test_each_menu_item_has_its_own_icon(qt_app):
    from coopera.presentation.components.brand_logo import sidebar_icon_path
    from coopera.presentation.components.sidebar import Sidebar

    sidebar = Sidebar()
    try:
        keys = list(sidebar.buttons)
        paths = {key: sidebar_icon_path(key) for key in keys}
        assert all(path.is_file() for path in paths.values()), paths
        drawings = {key: path.read_bytes() for key, path in paths.items()}
        repeated = [k for k in keys if list(drawings.values()).count(drawings[k]) > 1]
        assert not repeated, f"ícones repetidos: {repeated}"
        images = {key: sidebar.buttons[key].icon().pixmap(18, 18).toImage() for key in keys}
        for a, b in (("receiving", "inventory"), ("management", "dashboard"), ("planning", "economic")):
            assert images[a] != images[b], f"{a} e {b} desenham o mesmo ícone"
    finally:
        sidebar.close()


# --- 12. Sem versão interna no botão -------------------------------------------------------------

def test_sync_activation_button_does_not_show_the_version():
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation" / "views" / "sync_view.py"
    text = src.read_text(encoding="utf-8")
    assert 'QPushButton(" Ativar Sincronização")' in text
    assert "Ativar Sincronização v0.9" not in text


# --- 13. Texto cortado aparece inteiro na dica ----------------------------------------------------

def _narrow_table(text: str) -> QTableWidget:
    from coopera.presentation.components.table_utils import configure_responsive_table

    table = QTableWidget(1, 2)
    table.setHorizontalHeaderLabels(["Cooperado / Origem", "Valor"])
    table.setItem(0, 0, QTableWidgetItem(text))
    table.setItem(0, 1, QTableWidgetItem("1"))
    configure_responsive_table(table, {0: 90, 1: 80})
    table.resize(200, 120)
    table.show()
    table.setColumnWidth(0, 90)
    QApplication.processEvents()
    return table


def test_cut_text_shows_whole_in_the_tooltip(qt_app):
    from coopera.presentation.components.table_utils import elided_text_tooltip

    long_text = "Produtora Raimunda — Fixação de preço do lote de cacau"
    table = _narrow_table(long_text)
    try:
        assert elided_text_tooltip(table, table.model().index(0, 0)) == long_text
        assert elided_text_tooltip(table, table.model().index(0, 1)) is None  # cabe inteiro
    finally:
        table.close()


def test_responsive_tables_use_the_tooltip_delegate(qt_app):
    from coopera.presentation.components.table_utils import ElidedTextTooltipDelegate

    table = _narrow_table("Texto")
    try:
        assert isinstance(table.itemDelegate(), ElidedTextTooltipDelegate)
    finally:
        table.close()


def test_explicit_tooltip_is_kept(qt_app):
    from coopera.presentation.components.table_utils import elided_text_tooltip

    table = _narrow_table("Produtora Raimunda — Fixação de preço do lote de cacau")
    try:
        table.item(0, 0).setToolTip("Dica própria")
        assert elided_text_tooltip(table, table.model().index(0, 0)) is None
    finally:
        table.close()


# --- 14. Moldura da tabela sem linha solta --------------------------------------------------------

@pytest.mark.parametrize("style_name", [s for s in ("windows11", "Fusion") if s in QStyleFactory.keys()])
def test_table_frame_is_continuous_at_the_top_left(styled_app, style_name):
    host = QWidget()
    host.resize(420, 160)
    layout = QVBoxLayout(host)
    table = QTableWidget(2, 3)
    style = QStyleFactory.create(style_name)
    host._keep_style = style
    table.setStyle(style)
    table.verticalHeader().setVisible(False)
    table.setHorizontalHeaderLabels(["Entrega", "Cooperado", "Situação"])
    layout.addWidget(table)
    host.show()
    QApplication.processEvents()
    try:
        image = host.grab().toImage()
        g = table.geometry()
        # a borda esquerda tem de aparecer logo abaixo da borda de cima (antes: só 6 px abaixo)
        left = [image.pixelColor(g.x(), y).lightness() < 150 for y in range(g.y() + 1, g.y() + 6)]
        top = [image.pixelColor(x, g.y()).lightness() < 150 for x in range(g.x() + 4, g.x() + 40)]
        assert all(top), f"{style_name}: sem borda de cima"
        assert sum(left) >= 4, f"{style_name}: borda esquerda separada da de cima"
    finally:
        host.close()


# --- 15. Estoque zerado sem vermelho --------------------------------------------------------------

def test_stock_color_zero_is_neutral_and_only_negative_is_red():
    from coopera.presentation.views.inventory_view import balance_color

    assert balance_color(Decimal("0.000")).upper() == "#64748B"
    assert balance_color(Decimal("-1.000")).upper() == "#DC2626"
    assert balance_color(Decimal("12.500")).upper() == "#059669"


# --- 16. Botão desativado diz por quê ------------------------------------------------------------

def test_action_state_explains_why_a_button_is_off(qt_app):
    from coopera.presentation.components.action_state import set_action_state

    button = QPushButton("Reter Contribuição")
    button.setToolTip("Abate a contribuição do acerto.")
    set_action_state(button, False, "Selecione um título na tabela.")
    assert not button.isEnabled()
    assert button.toolTip().startswith("Selecione um título na tabela.")
    assert "Abate a contribuição do acerto." in button.toolTip()
    set_action_state(button, True, "Selecione um título na tabela.")
    assert button.isEnabled()
    assert button.toolTip() == "Abate a contribuição do acerto."


def _receipt(status, *, conflict=False):
    from coopera.application.receiving_contracts import ReceivingDTO

    return ReceivingDTO(
        id="r1", status=status, version=1, occurred_on=date(2026, 12, 9), member_id="m1",
        member_name="Ana", origin_description="Lote", product_name="Castanha", unit="kg",
        net_quantity=Decimal("1.000"), accepted_quantity=None, decision_by=None, decision_at=None,
        decision_reason=None, reversed_by=None, reversed_at=None, reversal_reason=None, has_conflict=conflict,
    )


class _Stub:
    def __init__(self, rows):
        self.rows = rows

    def list_receipts(self, *, pending=False):
        return self.rows

    def custody_position(self, *args, **kwargs):
        return []

    @staticmethod
    def summarize_custody(positions):
        return []


def test_receiving_buttons_say_why_they_are_off(qt_app):
    from coopera.domain.receiving import ReceivingStatus
    from coopera.presentation.views.receiving_view import ReceivingView

    view = ReceivingView(_Stub([_receipt(ReceivingStatus.ACCEPTED)]), members=None, products=None)
    try:
        view.refresh()
        view.table.clearSelection()
        view._update_actions()
        for button in (view.correct, view.confirm, view.reject, view.receipt, view.reverse):
            assert not button.isEnabled()
            assert "Selecione uma entrega" in button.toolTip(), button.text()
        view.table.selectRow(0)
        view._update_actions()
        assert view.reverse.isEnabled()
        assert not view.confirm.isEnabled()
        assert "A conferir" in view.confirm.toolTip()
        assert not view.correct.isEnabled()
        assert "recusadas ou estornadas" in view.correct.toolTip()
    finally:
        view.close()


def test_receiving_conflict_is_the_reason_shown(qt_app):
    from coopera.domain.receiving import ReceivingStatus
    from coopera.presentation.views.receiving_view import ReceivingView

    view = ReceivingView(_Stub([_receipt(ReceivingStatus.PENDING, conflict=True)]), members=None, products=None)
    try:
        view.refresh()
        view.table.selectRow(0)
        view._update_actions()
        assert not view.confirm.isEnabled()
        assert "conciliação" in view.confirm.toolTip()
    finally:
        view.close()


def test_titles_buttons_say_why_they_are_off():
    from coopera.presentation.views.titles_panel import title_action_reasons

    no_selection = title_action_reasons(None, can_write=True)
    assert all("Selecione um título" in reason for reason in no_selection.values())
    no_permission = title_action_reasons(None, can_write=False)
    assert all("perfil" in reason for reason in no_permission.values())


# --- Achado da conferência: ícone da aba selecionada sumia no fundo #0F7566 (efeito do Inc 147) --

def test_selected_tab_icon_turns_white(styled_app):
    from PySide6.QtCore import QPoint, QSize
    from PySide6.QtWidgets import QTabWidget

    from coopera.presentation.components.brand_logo import load_tab_icon

    tabs = QTabWidget()
    tabs.setIconSize(QSize(15, 15))
    tabs.addTab(QWidget(), load_tab_icon("inventory"), "Posição de Saldos")
    tabs.addTab(QWidget(), load_tab_icon("reports"), "Kardex")
    tabs.resize(500, 120)
    tabs.show()
    QApplication.processEvents()
    try:
        bar = tabs.tabBar()
        image = bar.grab().toImage()

        def count(index: int, hex_color: str, tol: int = 40) -> int:
            from PySide6.QtGui import QColor

            ref = QColor(hex_color)
            rect = bar.tabRect(index)
            total = 0
            for x in range(rect.x(), rect.x() + 40):
                for y in range(rect.y(), rect.bottom()):
                    c = image.pixelColor(QPoint(x, y))
                    if all(abs(a - b) <= tol for a, b in ((c.red(), ref.red()), (c.green(), ref.green()), (c.blue(), ref.blue()))):
                        total += 1
            return total

        assert count(0, "#FFFFFF", tol=30) >= 15, "ícone da aba selecionada não aparece em branco"
        assert count(1, "#075E3B", tol=30) >= 15, "ícone da aba comum deixou de ser verde"
    finally:
        tabs.close()


def test_inventory_screen_uses_neutral_zero_and_two_state_tab_icons(qt_app, db_session):
    """Na própria tela de Estoque: saldo zerado em cinza e ícone da aba com versão para selecionada."""
    from PySide6.QtGui import QIcon

    from coopera.application.inventory_service import InventoryService
    from coopera.application.product_service import ProductService
    from coopera.infrastructure.repositories.audit_repo import AuditRepository
    from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
    from coopera.infrastructure.repositories.product_repo import ProductRepository
    from coopera.presentation.views.inventory_view import InventoryView
    from tests.synthetic_products import seed_synthetic_products

    products, audit = ProductRepository(session=db_session), AuditRepository(session=db_session)
    seed_synthetic_products(products)
    view = InventoryView(
        inventory_service=InventoryService(
            inventory_repo=InventoryRepository(session=db_session), product_repo=products, audit_repo=audit
        ),
        product_service=ProductService(product_repo=products, audit_repo=audit),
    )
    try:
        view.refresh()
        table = view.table_balances
        colors = {table.item(r, 4).foreground().color().name().upper() for r in range(table.rowCount())}
        assert table.rowCount() > 0
        assert colors == {"#64748B"}, colors  # catálogo sem nenhuma entrada: tudo zerado, nada vermelho
        icon = view.tabs.tabIcon(0)
        off = icon.pixmap(15, 15, QIcon.Mode.Normal, QIcon.State.Off).toImage()
        on = icon.pixmap(15, 15, QIcon.Mode.Normal, QIcon.State.On).toImage()
        assert off != on, "a aba selecionada usa o mesmo ícone verde"
    finally:
        view.close()
