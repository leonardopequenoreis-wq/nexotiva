# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Visão de Controle de Estoque Físico e Livro Razão Kardex (v0.3)."""

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from coopera.application import code_labels
from coopera.application.buyer_service import BuyerService
from coopera.application.custody_authorization_service import CustodyAuthorizationService
from coopera.application.dtos import (
    LOW_STOCK_THRESHOLD,
    InventoryMovementDTO,
    PhysicalCountResultDTO,
    StockBalanceDTO,
)
from coopera.application.inventory_service import InventoryService
from coopera.application.member_service import MemberService
from coopera.application.price_fixation_service import PriceFixationService
from coopera.application.product_service import ProductService
from coopera.application.session_context import SessionContext
from coopera.application.stock_reservation_service import StockReservationService
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.brand_logo import load_tab_icon
from coopera.presentation.components.lazy_tabs import LazyTabs
from coopera.presentation.components.readable_tooltip import as_wrapped_tooltip
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import (
    reads_screen,
    refresh_after_save,
    try_save,
)
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.table_utils import (
    SortableTableItem,
    code_sort_key,
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.dialogs.inventory_dialog import InventoryDialog
from coopera.presentation.dialogs.legacy_unit_dialog import LegacyUnitDialog
from coopera.presentation.dialogs.physical_count_dialog import PhysicalCountDialog
from coopera.presentation.styles.palette import palette
from coopera.presentation.views.custody_authorizations_panel import CustodyAuthorizationsPanel
from coopera.presentation.views.stock_reservations_panel import StockReservationsPanel
from coopera.utils.formatting import format_count, format_date, plural


def count_saved_text(result: PhysicalCountResultDTO) -> str:
    """Diz que a contagem foi gravada e se o estoque mudou."""
    changed = result.movements_created
    outcome = (
        f"Estoque ajustado em {format_count(changed)} {plural(changed, 'produto', 'produtos')}."
        if changed else "Nenhuma diferença: o estoque não mudou."
    )
    return f"Contagem de {format_date(result.count_date)} gravada.\n\n{outcome}"


def balance_color(balance: Decimal) -> str:
    """Cor do saldo: verde com estoque, cinza quando zerado, vermelho só se negativo (Inc 150).

    Zero não é erro (produto do catálogo ainda sem entrada); o cartão "Estoque baixo ou zerado"
    continua contando os zerados.
    """
    if balance < Decimal("0.000"):
        return "#DC2626"
    if balance == Decimal("0.000"):
        return "#64748B"
    return "#059669"


class InventoryView(QWidget):
    """Tela de gestão de estoque: posição atual de saldos e extrato do Kardex."""

    def __init__(
        self,
        inventory_service: InventoryService,
        product_service: ProductService,
        parent=None,
        *,
        custody_authorization_service: CustodyAuthorizationService | None = None,
        stock_reservation_service: StockReservationService | None = None,
        member_service: MemberService | None = None,
        buyer_service: BuyerService | None = None,
        price_fixation_service: PriceFixationService | None = None,
    ):
        super().__init__(parent)
        self.inventory_service = inventory_service
        self.product_service = product_service
        self.custody_authorization_service = custody_authorization_service
        self.stock_reservation_service = stock_reservation_service
        self.member_service = member_service
        self.buyer_service = buyer_service
        self.price_fixation_service = price_fixation_service
        self.custody_panel: CustodyAuthorizationsPanel | None = None
        self.reservations_panel: StockReservationsPanel | None = None
        self._init_ui()
        guard_consult_mode(self.btn_physical_count, self.btn_new_adjustment, self.btn_regularize)

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        # Barra Superior de Ações
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        # Sem título próprio: o cabeçalho da janela já diz "Controle de Estoque Físico" (Inc 149).
        top_bar.addStretch()

        # Botão Contagem Física Guiada (F16)
        self.btn_physical_count = QPushButton("Contagem Física")
        self.btn_physical_count.setObjectName("secondaryBtn")
        self.btn_physical_count.setAccessibleName("Abrir inventário físico guiado de estoque próprio")
        self.btn_physical_count.clicked.connect(self.open_physical_count_dialog)
        top_bar.addWidget(self.btn_physical_count)

        # Botão Apontamento de Perda / Ajuste
        self.btn_new_adjustment = QPushButton("+ Apontar Perda / Ajuste")
        self.btn_new_adjustment.setObjectName("primaryBtn")
        self.btn_new_adjustment.clicked.connect(self._open_adjustment_dialog)
        top_bar.addWidget(self.btn_new_adjustment)

        layout.addLayout(top_bar)

        # Cards de Indicadores
        cards_layout = QGridLayout()
        cards_layout.setSpacing(12)

        self.card_total_items = StatCard(
            title="PRODUTOS NO CATÁLOGO",
            value="0",
            icon="inventory",
            border_color="#0B5FA5",
        )
        self.card_in_stock = StatCard(
            title="COM SALDO DISPONÍVEL",
            value="0",
            icon="production",
            border_color="#15803D",
        )
        self.card_low_stock = StatCard(
            title="ESTOQUE BAIXO OU ZERADO",
            value="0",
            icon="audit",
            border_color="#B91C1C",
        )

        self.card_in_stock.setToolTip(
            as_wrapped_tooltip(
                "Produtos com quantidade própria livre para vender agora. Não conta o que está em "
                "custódia (ainda é do cooperado) nem o que está reservado para um contrato."
            )
        )
        self.card_low_stock.setToolTip(
            as_wrapped_tooltip(
                f"Produtos com até {LOW_STOCK_THRESHOLD:.0f} (kg, lata, saca...) livres "
                "para vender: quase acabando, zerados, só em custódia ou com tudo reservado. "
                "Produto que nunca teve entrada não conta."
            )
        )
        cards_layout.addWidget(self.card_total_items, 0, 0)
        cards_layout.addWidget(self.card_in_stock, 0, 1)
        cards_layout.addWidget(self.card_low_stock, 0, 2)
        for col in range(3):
            cards_layout.setColumnStretch(col, 1)
        layout.addLayout(cards_layout)

        # Abas: Posição Atual x Extrato Kardex
        self.tabs = QTabWidget()

        # Aba 1: Posição de Saldos
        self.tab_balances = QWidget()
        b_layout = QVBoxLayout(self.tab_balances)
        b_layout.setContentsMargins(0, 12, 0, 0)

        legacy_bar = QHBoxLayout()
        self.lbl_legacy_units = QLabel()
        self.lbl_legacy_units.setWordWrap(True)
        self.lbl_legacy_units.setAccessibleName("Pendência de unidade no histórico")
        legacy_bar.addWidget(self.lbl_legacy_units, 1)
        self.btn_legacy_units = QPushButton("Conferir unidade do histórico")
        self.btn_legacy_units.clicked.connect(self._open_legacy_units)
        legacy_bar.addWidget(self.btn_legacy_units)
        b_layout.addLayout(legacy_bar)

        self.table_balances = QTableWidget()
        self.table_balances.setTabKeyNavigation(False)
        self.table_balances.setAccessibleName("Tabela de posição de saldos de estoque")
        self.table_balances.setColumnCount(7)
        self.table_balances.setHorizontalHeaderLabels([
            "Código",
            "Produto",
            "Entradas",
            "Saídas",
            "Saldo Total",
            "Próprio (Livre)",
            "Custódia",
        ])
        configure_responsive_table(
            self.table_balances,
            {0: 54, 1: 118, 2: 80, 3: 76, 4: 82, 5: 130, 6: 78},
            fit_content_cols=(0, 2, 3, 4, 5, 6),
            stretch_col=1,
        )
        self.table_balances.setAlternatingRowColors(True)
        self.table_balances.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_balances.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_balances.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_balances.setSortingEnabled(True)
        self.table_balances.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table_balances.verticalHeader().setVisible(False)
        keep_rows_visible(self.table_balances, 4)
        b_layout.addWidget(self.table_balances)
        self.empty_balances = QLabel("Nenhum produto ativo no catálogo.")
        b_layout.addWidget(self.empty_balances)

        # Aba 2: Extrato de Movimentações
        self.tab_kardex = QWidget()
        k_layout = QVBoxLayout(self.tab_kardex)
        k_layout.setContentsMargins(0, 12, 0, 0)
        k_layout.setSpacing(8)

        k_filter_bar = QHBoxLayout()
        k_filter_bar.setSpacing(8)
        lbl_period = QLabel("Período do histórico:")
        self.kardex_period_combo = QComboBox()
        self.kardex_period_combo.setAccessibleName("Período do histórico")
        self.kardex_period_combo.addItem("Últimos 90 dias", 90)
        self.kardex_period_combo.addItem("Últimos 30 dias", 30)
        self.kardex_period_combo.addItem("Ano Atual", "year")
        self.kardex_period_combo.addItem("Todo o Histórico", None)
        lbl_period.setBuddy(self.kardex_period_combo)
        self.kardex_period_combo.currentIndexChanged.connect(self._refresh_kardex)
        k_filter_bar.addWidget(lbl_period)
        k_filter_bar.addWidget(self.kardex_period_combo)
        k_filter_bar.addStretch()
        self.lbl_kardex_count = QLabel("")
        self.lbl_kardex_count.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        k_filter_bar.addWidget(self.lbl_kardex_count)
        k_layout.addLayout(k_filter_bar)

        self.table_kardex = QTableWidget()
        self.table_kardex.setTabKeyNavigation(False)
        self.table_kardex.setAccessibleName("Tabela do histórico de entradas e saídas")
        self.table_kardex.setColumnCount(6)
        self.table_kardex.setHorizontalHeaderLabels([
            "Data",
            "Produto",
            "Tipo de Operação",
            "Quantidade",
            "Origem / Ref.",
            "Observações / Motivo",
        ])
        configure_responsive_table(
            self.table_kardex,
            {0: 125, 1: 155, 2: 150, 3: 110, 4: 135, 5: 165},
            fit_content_cols=(0, 2, 3, 4),
            stretch_col=5,
        )
        self.table_kardex.setAlternatingRowColors(True)
        self.table_kardex.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_kardex.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_kardex.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_kardex.setSortingEnabled(True)
        self.table_kardex.verticalHeader().setVisible(False)
        keep_rows_visible(self.table_kardex, 4)
        k_layout.addWidget(self.table_kardex)
        self.btn_regularize = QPushButton("Informar a unidade do registro selecionado")
        self.btn_regularize.clicked.connect(self._regularize_selected)
        k_layout.addWidget(self.btn_regularize)
        self.empty_kardex = QLabel("Nenhuma movimentação de estoque registrada.")
        k_layout.addWidget(self.empty_kardex)

        self.tabs.addTab(
            self.tab_balances,
            load_tab_icon("inventory"),
            "Posição de Saldos",
        )
        self.tabs.addTab(
            self.tab_kardex,
            load_tab_icon("reports"),
            "Entradas e saídas",
        )
        if self.custody_authorization_service is not None and self.member_service is not None:
            self.custody_panel = CustodyAuthorizationsPanel(
                self.custody_authorization_service,
                self.member_service,
                self.product_service,
                on_stock_changed=self.refresh,
                parent=self,
                price_fixation_service=self.price_fixation_service,
            )
            self.tabs.addTab(self.custody_panel, "Custódia")
        if self.stock_reservation_service is not None:
            self.reservations_panel = StockReservationsPanel(
                self.stock_reservation_service,
                self.product_service,
                buyer_service=self.buyer_service,
                on_stock_changed=self.refresh,
                parent=self,
            )
            self.tabs.addTab(self.reservations_panel, "Reservas")
        layout.addWidget(self.tabs)
        loaders: dict[QWidget, Callable[[], object]] = {self.tab_kardex: self._refresh_kardex}
        for panel in (self.custody_panel, self.reservations_panel):
            if panel is not None:
                loaders[panel] = panel.refresh
        self._lazy = LazyTabs(self, self.tabs, loaders)

    def _kardex_start_date(self) -> date | None:
        period = self.kardex_period_combo.currentData()
        today = date.today()
        if isinstance(period, int):
            return today - timedelta(days=period)
        if period == "year":
            return date(today.year, 1, 1)
        return None

    @reads_screen
    def _refresh_kardex(self) -> None:
        movements = self.inventory_service.list_movements(start_date=self._kardex_start_date())
        self._populate_kardex(movements)
        self.empty_kardex.setVisible(not movements)
        self.lbl_kardex_count.setText(self.kardex_count_text(len(movements)))

    @staticmethod
    def kardex_count_text(count: int) -> str:
        return f"{format_count(count)} {plural(count, 'movimentação exibida', 'movimentações exibidas')}"

    @staticmethod
    def legacy_units_text(total: int, products: int) -> str:
        """Aviso dos registros antigos sem unidade, concordando com cada contagem."""
        records = plural(total, "registro antigo", "registros antigos")
        product = plural(products, "produto", "produtos")
        which = plural(products, "desse produto", "desses produtos")
        return (
            f"{total} {records} de {products} {product} sem unidade. "
            f"Saídas {which} ficam bloqueadas até a conferência."
        )

    def reset_session(self) -> None:
        """Limpa filtros, abas internas, tabelas e subpainéis de estoque ao encerrar ou trocar sessão."""
        self._lazy.forget()
        self.tabs.setCurrentIndex(0)
        self.kardex_period_combo.blockSignals(True)
        try:
            self.kardex_period_combo.setCurrentIndex(0)
        finally:
            self.kardex_period_combo.blockSignals(False)
        self.table_balances.clearSelection()
        self.table_balances.setRowCount(0)
        self.table_kardex.clearSelection()
        self.table_kardex.setRowCount(0)
        self.empty_balances.setVisible(False)
        self.empty_kardex.setVisible(False)
        self.card_total_items.set_value("0")
        self.card_in_stock.set_value("0")
        self.card_low_stock.set_value("0")
        self.lbl_kardex_count.setText(self.kardex_count_text(0))
        no_profile = "Seu perfil de acesso não permite alterar o estoque."
        set_action_state(self.btn_new_adjustment, False, no_profile)
        set_action_state(self.btn_physical_count, False, no_profile)
        if self.custody_panel is not None:
            self.custody_panel.reset_session()
        if self.reservations_panel is not None:
            self.reservations_panel.reset_session()

    def clear_unread(self) -> None:
        self.empty_balances.setVisible(False)
        self.empty_kardex.setVisible(False)
        self.lbl_kardex_count.setText("")

    @reads_screen
    def refresh(self) -> None:
        """Carrega os saldos (que alimentam os cartões) e a aba à vista; as outras são lidas quando abertas."""
        self._lazy.refresh(self._refresh_balances)

    def _refresh_balances(self) -> None:
        can_write = SessionContext.has_permission(Permission.INVENTORY_WRITE)
        no_profile = "Seu perfil de acesso não permite alterar o estoque."
        set_action_state(self.btn_new_adjustment, can_write, no_profile)
        set_action_state(self.btn_physical_count, can_write, no_profile)
        self._refresh_legacy_notice()
        # 1. Posição de Saldos
        stock_positions = self.inventory_service.get_stock_position()
        self._populate_balances(stock_positions)
        self.empty_balances.setVisible(not stock_positions)

        # 2. Cards
        stock_positions = [s for s in stock_positions if s.is_active]
        total_p = len(stock_positions)
        # U5 (Inc 225): conta o que pode ser vendido agora (próprio menos reservado), o mesmo
        # saldo que a Nova Venda usa. Produto só em custódia ou todo reservado não entra.
        in_stock_p = sum(1 for s in stock_positions if s.available_balance > Decimal("0.000"))
        low_stock_p = sum(1 for s in stock_positions if s.is_low_stock)

        self.card_total_items.set_value(format_count(total_p))
        self.card_in_stock.set_value(format_count(in_stock_p))
        self.card_low_stock.set_value(format_count(low_stock_p))

    def _populate_balances(self, positions: list[StockBalanceDTO]) -> None:
        products_by_id = {
            p.id: p for p in self.product_service.list_products(include_inactive=True)
        }
        self.table_balances.setUpdatesEnabled(False)
        self.table_balances.setSortingEnabled(False)
        try:
            self.table_balances.setRowCount(0)
            self.table_balances.setRowCount(len(positions))

            for row, pos in enumerate(positions):
                prod = products_by_id.get(pos.product_id)
                code = prod.code if prod and prod.code else "-"

                self.table_balances.setItem(row, 0, SortableTableItem(code, code_sort_key(prod.code if prod else None)))
                name = pos.product_name if pos.is_active else f"{pos.product_name} (Inativo)"
                self.table_balances.setItem(row, 1, QTableWidgetItem(name))

                ent_item = SortableTableItem(pos.formatted_total_entries, pos.total_entries)
                ent_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table_balances.setItem(row, 2, ent_item)

                exit_item = SortableTableItem(pos.formatted_total_exits, pos.total_exits)
                exit_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table_balances.setItem(row, 3, exit_item)

                label = pos.formatted_balance
                if pos.pending_unit_review:
                    label = f"Revisar unidade · {label}"
                bal_item = SortableTableItem(label, pos.balance)
                bal_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                bal_item.setForeground(QColor(balance_color(pos.balance)))
                self.table_balances.setItem(row, 4, bal_item)

                own_text = pos.formatted_own_balance
                if pos.reserved_balance > Decimal("0.000"):
                    own_text = f"{pos.formatted_own_balance} ({pos.formatted_available_balance} livre)"
                own_item = SortableTableItem(own_text, pos.own_balance)
                own_item.setToolTip(
                    f"Próprio: {pos.formatted_own_balance} | "
                    f"Reservado: {pos.formatted_reserved_balance} | "
                    f"Disponível livre: {pos.formatted_available_balance}"
                )
                own_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table_balances.setItem(row, 5, own_item)

                cust_item = SortableTableItem(pos.formatted_custody_balance, pos.custody_balance)
                cust_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if pos.custody_balance > Decimal("0.000"):
                    cust_item.setForeground(QColor("#B45309"))
                self.table_balances.setItem(row, 6, cust_item)
        finally:
            self.table_balances.setSortingEnabled(True)
            self.table_balances.setUpdatesEnabled(True)
        finalize_table_display(self.table_balances)

    def _refresh_legacy_notice(self) -> None:
        pending = (
            self.inventory_service.legacy_unit_report()
            if SessionContext.has_permission(Permission.USER_MANAGE)
            else []
        )
        total = sum(item.movement_count for item in pending)
        self.lbl_legacy_units.setText(self.legacy_units_text(total, len(pending)) if pending else "")
        self.lbl_legacy_units.setVisible(bool(pending))
        self.btn_legacy_units.setVisible(bool(pending))
        self.btn_regularize.setVisible(bool(pending))

    def _open_legacy_units(self) -> None:
        if not SessionContext.has_permission(Permission.USER_MANAGE):
            return
        dialog = LegacyUnitDialog(self.inventory_service, self)
        dialog.exec()
        if dialog.regularized:
            self.refresh()
        else:
            self._refresh_legacy_notice()

    def _regularize_selected(self) -> None:
        item = self.table_kardex.item(self.table_kardex.currentRow(), 0)
        if item is None:
            QMessageBox.information(self, "Unidade do estoque", "Selecione um registro no histórico.")
            return
        movement_id, recorded_unit = item.data(Qt.ItemDataRole.UserRole)
        if recorded_unit is not None:
            QMessageBox.information(self, "Unidade do estoque", "O registro selecionado já possui unidade.")
            return
        unit, ok = QInputDialog.getText(self, "Unidade do estoque", "Unidade confirmada no registro")
        if not ok:
            return
        reason, ok = QInputDialog.getText(self, "Unidade do estoque", "Documento ou evidência consultada")
        if ok:
            if try_save(
                self,
                self.inventory_service.regularize_legacy_unit, movement_id, unit, reason,
                refused="Unidade do estoque",
            ):
                refresh_after_save(self, self.refresh)

    def _populate_kardex(self, movements: list[InventoryMovementDTO]) -> None:
        self.table_kardex.setUpdatesEnabled(False)
        self.table_kardex.setSortingEnabled(False)
        try:
            self.table_kardex.setRowCount(0)
            self.table_kardex.setRowCount(len(movements))

            for row, m in enumerate(movements):
                date_item = SortableTableItem(m.formatted_date, m.movement_date)
                date_item.setData(Qt.ItemDataRole.UserRole, (m.id, m.unit))
                self.table_kardex.setItem(row, 0, date_item)
                self.table_kardex.setItem(row, 1, QTableWidgetItem(m.product_name))
                self.table_kardex.setItem(row, 2, QTableWidgetItem(m.movement_type_label))

                qty_item = SortableTableItem(m.signed_quantity_text, -m.quantity if m.is_exit else m.quantity)
                qty_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if m.is_exit:
                    qty_item.setForeground(QColor("#DC2626"))
                else:
                    qty_item.setForeground(QColor("#059669"))
                self.table_kardex.setItem(row, 3, qty_item)

                ref_str = (
                    code_labels.label(code_labels.MOVEMENT_REFERENCE_LABELS, m.reference_type)
                    if m.reference_type else "—"
                )
                self.table_kardex.setItem(row, 4, QTableWidgetItem(ref_str))
                self.table_kardex.setItem(row, 5, QTableWidgetItem(m.notes_text or "-"))
        finally:
            self.table_kardex.setSortingEnabled(True)
            self.table_kardex.setUpdatesEnabled(True)
        finalize_table_display(self.table_kardex)

    def open_physical_count_dialog(self) -> None:
        """Abre o diálogo de contagem física guiada (F16) sobre o saldo próprio."""
        if not SessionContext.has_permission(Permission.INVENTORY_WRITE):
            return
        positions = [p for p in self.inventory_service.get_stock_position() if p.is_active]
        if not positions:
            QMessageBox.information(
                self,
                "Sem Produtos Ativos",
                "Cadastre ao menos um produto ativo antes de iniciar uma contagem física.",
            )
            return
        dlg = PhysicalCountDialog(self.inventory_service, positions, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if dlg.result_dto is not None:  # sem resultado, a janela já explicou o que houve
                QMessageBox.information(self, "Contagem gravada", count_saved_text(dlg.result_dto))
            refresh_after_save(self, self.refresh)

    def _open_adjustment_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.INVENTORY_WRITE):
            return
        products = self.product_service.list_products()
        if not products:
            QMessageBox.warning(
                self,
                "Sem Produtos Ativos",
                "Cadastre ao menos um produto ativo no catálogo antes de registrar uma movimentação de estoque.",
            )
            return
        dialog = InventoryDialog(products=products, parent=self)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            if try_save(
                self,
                lambda: self.inventory_service.register_movement(dialog.get_create_dto()),
                refused="Aviso de Validação",
            ):
                QMessageBox.information(self, "Sucesso", "Movimentação registrada com sucesso!")
                refresh_after_save(self, self.refresh)
                break
