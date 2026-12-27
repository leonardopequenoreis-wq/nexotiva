# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Visão de Comercialização, Vendas e Gestão de Compradores (v0.3)."""

from collections.abc import Callable
from datetime import date
from decimal import Decimal

from PySide6.QtCore import QDate, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from coopera.application import code_labels
from coopera.application.automatic_contribution_service import AutomaticContributionService
from coopera.application.buyer_service import BuyerService
from coopera.application.commercial_operation_service import CommercialOperationService
from coopera.application.contract_fulfillment_service import ContractFulfillmentService
from coopera.application.contract_supply_service import ContractSupplyService
from coopera.application.contribution_service import ContributionService
from coopera.application.dtos import SaleAtOnceDTO, SaleDTO
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.sale_delivery_service import SaleDeliveryService
from coopera.application.sale_service import SaleService
from coopera.application.session_context import SessionContext
from coopera.application.stock_reservation_service import StockReservationService
from coopera.domain.exceptions import CooperaDomainError, DeliveredElsewhereError
from coopera.domain.value_objects import PaymentMethod, PaymentStatus, Permission, SaleStatus
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.correction import ask_reason
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.lazy_tabs import LazyTabs
from coopera.presentation.components.money_date import guard_money_date
from coopera.presentation.components.period_combo import ALL_HISTORY, PeriodCombo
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
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.dialogs.buyer_dialog import BuyerDialog
from coopera.presentation.dialogs.buyers_dialog import BuyersDialog
from coopera.presentation.dialogs.sale_deliveries_dialog import SaleDeliveriesDialog
from coopera.presentation.dialogs.sale_dialog import SaleDialog
from coopera.presentation.dialogs.sale_payments_dialog import (
    SalePaymentsDialog,
    can_review_payments,
)
from coopera.presentation.styles.palette import palette
from coopera.presentation.views.commercial_operations_panel import CommercialOperationsPanel
from coopera.presentation.views.contracts_supply_panel import ContractsSupplyPanel
from coopera.utils.formatting import format_count, format_currency, plural
from coopera.utils.validators import parse_decimal


def cancel_confirmation_text(already_paid: Decimal | None) -> str:
    """Texto da confirmação de cancelamento (R5-03; decisão D1 de 21/12/2026).

    Pela decisão D1, o serviço recusa cancelar uma venda com baixa ativa e pede o estorno antes.
    Quando a tela já sabe o valor recebido, ela nem abre a confirmação (ver
    ``cancel_blocked_text``). Sem o valor, a confirmação avisa que o cancelamento pode ser recusado.
    """
    text = (
        "Deseja realmente cancelar esta venda?\n\n"
        "As saídas de estoque serão estornadas automaticamente no histórico de entradas e saídas."
    )
    if already_paid is None:
        return text + (
            "\n\nSe esta venda já tiver recebimento registrado, o cancelamento será recusado até um "
            'Gestor ou Administrador estornar as baixas em "Baixas".'
        )
    return text


def recount_text(warnings: list[str]) -> str:
    """Pedido de nova contagem quando já houve uma depois da saída; vazio se não houve."""
    if not warnings:
        return ""
    return (
        "\n\nATENÇÃO: já houve contagem física depois desta venda.\n"
        + "\n".join(warnings)
        + "\nSe a contagem encontrou esse produto no armazém, ele ficará somado duas vezes. Depois de cancelar, "
        "conte de novo em Estoque → Contagem Física, com a data de hoje."
    )


def cancel_blocked_text(already_paid: Decimal, *, can_reverse: bool) -> str:
    """Aviso de que a venda com valor recebido só é cancelada depois do estorno (decisão D1)."""
    what_to_do = (
        'Para cancelar, estorne antes as baixas em "Baixas".' if can_reverse
        else 'Para cancelar, peça a um Gestor ou Administrador para estornar as baixas em "Baixas".'
    )
    return (
        f"Esta venda já tem {format_currency(already_paid)} recebidos.\n\n"
        f"{what_to_do} Depois do estorno, o cancelamento fica liberado."
    )


class SalesView(QWidget):
    """Tela de comercialização: histórico de vendas, faturamento e cadastro de compradores."""

    def __init__(
        self,
        sale_service: SaleService,
        buyer_service: BuyerService,
        product_service: ProductService,
        parent=None,
        *,
        commercial_operation_service: CommercialOperationService | None = None,
        member_service: MemberService | None = None,
        contribution_service: ContributionService | None = None,
        sale_delivery_service: SaleDeliveryService | None = None,
        stock_reservation_service: StockReservationService | None = None,
        contract_supply_service: ContractSupplyService | None = None,
        contract_fulfillment_service: ContractFulfillmentService | None = None,
        automatic_contribution_service: AutomaticContributionService | None = None,
    ):
        super().__init__(parent)
        self.sale_service = sale_service
        self.buyer_service = buyer_service
        self.product_service = product_service
        self.commercial_operation_service = commercial_operation_service
        self.member_service = member_service
        self.contribution_service = contribution_service
        self.sale_delivery_service = sale_delivery_service
        self.stock_reservation_service = stock_reservation_service
        self.contract_supply_service = contract_supply_service
        self.contract_fulfillment_service = contract_fulfillment_service
        self.automatic_contribution_service = automatic_contribution_service
        self.commercial_panel: CommercialOperationsPanel | None = None
        self.contracts_panel: ContractsSupplyPanel | None = None
        self.tabs: QTabWidget | None = None
        self._lazy: LazyTabs | None = None
        self.current_sales: list[SaleDTO] = []
        self._can_write: bool = False
        self._init_ui()
        guard_consult_mode(self.btn_new_sale, self.btn_register_payment, self.btn_cancel_sale)

    def _init_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(16, 14, 16, 16)
        outer_layout.setSpacing(10)

        use_tabs = (
            self.commercial_operation_service is not None
            and self.member_service is not None
        )
        if use_tabs:
            self.tabs = QTabWidget()
            self.tabs.setAccessibleName("Abas do módulo de comercialização")
            sales_tab = QWidget()
            layout = scrollable_page_layout(sales_tab)
            layout.setContentsMargins(10, 10, 10, 10)
            layout.setSpacing(10)
        else:
            sales_tab = None
            layout = outer_layout

        # Linha 1: Filtro de Comprador
        filter_bar = WrappingBar()
        filter_bar.setSpacing(8)
        buyer_lbl = QLabel("Comprador:")
        buyer_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        filter_bar.addWidget(buyer_lbl)
        self.buyer_filter_combo = QComboBox()
        self.buyer_filter_combo.setAccessibleName("Filtrar vendas por comprador")
        self.buyer_filter_combo.setMinimumWidth(180)
        self.buyer_filter_combo.addItem("Todos os Compradores", None)
        self.buyer_filter_combo.currentIndexChanged.connect(self._load_data)
        buyer_lbl.setBuddy(self.buyer_filter_combo)
        filter_bar.addWidget(self.buyer_filter_combo, 1)

        period_lbl = QLabel("Período:")
        period_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(period_lbl)
        self.period_combo = PeriodCombo("Período das vendas")
        self.period_combo.currentIndexChanged.connect(self._load_data)
        period_lbl.setBuddy(self.period_combo)
        filter_bar.addWidget(self.period_combo)

        payment_lbl = QLabel("Pagamento:")
        payment_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(payment_lbl)
        self.payment_filter_combo = QComboBox()
        self.payment_filter_combo.setAccessibleName("Filtrar vendas por situação de pagamento")
        self.payment_filter_combo.addItem("Todos", None)
        self.payment_filter_combo.addItem("A Receber", "receivable")
        self.payment_filter_combo.addItem("Pago", PaymentStatus.PAID)
        self.payment_filter_combo.currentIndexChanged.connect(self._load_data)
        payment_lbl.setBuddy(self.payment_filter_combo)
        filter_bar.addWidget(self.payment_filter_combo)

        # Inc 209: livro de baixas da venda, com estorno e conferência de duplicidade. Fica junto do
        # filtro de pagamento porque a barra de ações não comporta mais um botão em 980x620.
        self.btn_payments_ledger = QPushButton("Baixas")
        self.btn_payments_ledger.setObjectName("secondaryBtn")
        self.btn_payments_ledger.setAccessibleName("Ver e conferir as baixas da venda selecionada")
        self.btn_payments_ledger.setToolTip("Ver as baixas da venda, estornar ou conferir possível duplicidade")
        self.btn_payments_ledger.setEnabled(False)
        self.btn_payments_ledger.clicked.connect(self.open_payments_ledger_dialog)
        filter_bar.addWidget(self.btn_payments_ledger)

        filter_bar.addStretch(1)
        layout.addLayout(filter_bar)

        # O período esconde vendas antigas: a tela diz quantas, para ninguém achar que sumiram.
        self.older_sales_note = QLabel()
        self.older_sales_note.setWordWrap(True)
        self.older_sales_note.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        self.older_sales_note.setVisible(False)
        layout.addWidget(self.older_sales_note)

        # Linha 2: Ações (evita esmagamento em 980x620)
        action_bar = WrappingBar()
        action_bar.setSpacing(6)

        self.btn_new_sale = QPushButton("+ Nova Venda")
        self.btn_new_sale.setObjectName("primaryBtn")
        self.btn_new_sale.clicked.connect(self._open_new_sale_dialog)
        action_bar.addWidget(self.btn_new_sale)

        self.btn_buyers = QPushButton(" Compradores")
        self.btn_buyers.setObjectName("secondaryBtn")
        self.btn_buyers.setIcon(load_sidebar_icon("members", color=palette.primary, size=15))
        self.btn_buyers.setIconSize(QSize(15, 15))
        self.btn_buyers.setAccessibleName("Cadastrar, corrigir ou inativar compradores")
        self.btn_buyers.clicked.connect(self._open_buyers_management)
        action_bar.addWidget(self.btn_buyers)

        self.btn_register_payment = QPushButton("Pagamento")
        self.btn_register_payment.setObjectName("secondaryBtn")
        self.btn_register_payment.setAccessibleName("Registrar pagamento da venda selecionada")
        self.btn_register_payment.setToolTip("Dar baixa de pagamento na venda selecionada e lançar entrada no Financeiro")
        self.btn_register_payment.setEnabled(False)
        self.btn_register_payment.clicked.connect(self._open_register_payment_dialog)
        action_bar.addWidget(self.btn_register_payment)

        self.btn_deliveries = QPushButton("Entregas", self)
        self.btn_deliveries.setObjectName("secondaryBtn")
        self.btn_deliveries.setAccessibleName("Abrir entregas parciais e devoluções da venda selecionada")
        self.btn_deliveries.setToolTip("Registrar entregas parciais e devoluções da venda selecionada")
        self.btn_deliveries.setEnabled(False)
        self.btn_deliveries.setVisible(self.sale_delivery_service is not None)
        self.btn_deliveries.clicked.connect(self.open_deliveries_dialog)
        action_bar.addWidget(self.btn_deliveries)

        action_bar.addStretch(1)

        self.btn_cancel_sale = QPushButton(" Cancelar Venda")
        self.btn_cancel_sale.setObjectName("dangerBtn")
        self.btn_cancel_sale.setIcon(load_sidebar_icon("close", color=palette.expense_red, size=15))
        self.btn_cancel_sale.setIconSize(QSize(15, 15))
        self.btn_cancel_sale.setAccessibleName("Cancelar venda selecionada")
        self.btn_cancel_sale.setToolTip("Cancelar a venda selecionada na tabela")
        self.btn_cancel_sale.setEnabled(False)
        self.btn_cancel_sale.clicked.connect(self._cancel_selected_sale)
        action_bar.addWidget(self.btn_cancel_sale)

        layout.addLayout(action_bar)

        # Cards de Resumo Executivo
        cards_layout = QGridLayout()
        cards_layout.setSpacing(12)

        self.card_sales_count = StatCard(
            title="VENDAS REALIZADAS",
            value="0",
            subtitle="No ano atual",
            icon="sales",
            border_color="#059669",
        )
        self.card_total_revenue = StatCard(
            title="FATURAMENTO TOTAL",
            value="R$ 0,00",
            subtitle="No ano atual",
            icon="finance",
            border_color="#0B5FA5",
        )
        self.card_active_buyers = StatCard(
            title="CLIENTES ATIVOS NO CADASTRO",
            value="0",
            icon="members",
            border_color="#D97706",
        )

        cards_layout.addWidget(self.card_sales_count, 0, 0)
        cards_layout.addWidget(self.card_total_revenue, 0, 1)
        cards_layout.addWidget(self.card_active_buyers, 0, 2)
        for col in range(3):
            cards_layout.setColumnStretch(col, 1)
        layout.addLayout(cards_layout)

        # Tabela de Vendas
        self.table = QTableWidget()
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de vendas")
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Data",
            "Comprador",
            "Itens",
            "Total (R$)",
            "Situação",
            "Pagamento",
        ])
        configure_responsive_table(
            self.table,
            {0: 78, 1: 115, 2: 120, 3: 92, 4: 82, 5: 80},
            fit_content_cols=(0, 3, 4, 5),
            stretch_col=2,
        )
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_action_buttons)

        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table)
        self.empty_sales = QLabel()
        layout.addWidget(self.empty_sales)

        if (
            self.tabs is not None
            and sales_tab is not None
            and self.commercial_operation_service is not None
            and self.member_service is not None
        ):
            self.tabs.addTab(sales_tab, "Vendas da Cooperativa")
            self.commercial_panel = CommercialOperationsPanel(
                self.commercial_operation_service,
                self.member_service,
                self.product_service,
                self.buyer_service,
                contribution_service=self.contribution_service,
                parent=self,
                automatic_contribution_service=self.automatic_contribution_service,
            )
            self.tabs.addTab(self.commercial_panel, "Mediação e Particulares")
            if self.contract_supply_service is not None:
                self.contracts_panel = ContractsSupplyPanel(
                    self.contract_supply_service,
                    self.buyer_service,
                    self.product_service,
                    self.member_service,
                    parent=self,
                    contract_fulfillment_service=self.contract_fulfillment_service,
                    sale_service=self.sale_service,
                )
                self.tabs.addTab(self.contracts_panel, "Contratos && Oferta")
            outer_layout.addWidget(self.tabs)
            loaders: dict[QWidget, Callable[[], object]] = {
                sales_tab: self._refresh_sales, self.commercial_panel: self.commercial_panel.refresh,
            }
            if self.contracts_panel is not None:
                loaders[self.contracts_panel] = self.contracts_panel.refresh
            self._lazy = LazyTabs(self, self.tabs, loaders)

    def reset_session(self) -> None:
        """Limpa filtros, abas internas, tabela e subpainéis ao encerrar ou trocar sessão."""
        if self._lazy is not None:
            self._lazy.forget()
        if self.tabs is not None and self.tabs.count() > 0:
            self.tabs.setCurrentIndex(0)
        self.period_combo.choose_silently(all_history=False)
        self.older_sales_note.setVisible(False)
        self.buyer_filter_combo.blockSignals(True)
        self.payment_filter_combo.blockSignals(True)
        try:
            self.buyer_filter_combo.clear()
            self.buyer_filter_combo.addItem("Todos os Compradores", None)
            self.payment_filter_combo.setCurrentIndex(0)
        finally:
            self.buyer_filter_combo.blockSignals(False)
            self.payment_filter_combo.blockSignals(False)
        self._can_write = False
        self.current_sales = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.empty_sales.setVisible(False)
        self.card_sales_count.set_value("0")
        self.card_total_revenue.set_value("R$ 0,00")
        self.card_active_buyers.set_value("0")
        self._update_action_buttons()
        if self.commercial_panel is not None:
            self.commercial_panel.reset_session()
        if self.contracts_panel is not None:
            self.contracts_panel._contracts = []
            self.contracts_panel.status_combo.blockSignals(True)
            try:
                self.contracts_panel.status_combo.setCurrentIndex(0)
            finally:
                self.contracts_panel.status_combo.blockSignals(False)
            self.contracts_panel.table_contracts.clearSelection()
            self.contracts_panel.table_contracts.setRowCount(0)
            self.contracts_panel.table_items.setRowCount(0)
            self.contracts_panel.table_balance.setRowCount(0)
            self.contracts_panel._update_buttons()

    def clear_unread(self) -> None:
        self.current_sales = []
        self.older_sales_note.setVisible(False)
        self.empty_sales.setVisible(False)
        self._update_action_buttons()

    @reads_screen
    def refresh(self) -> None:
        """Atualiza a aba à vista; as outras são lidas quando abertas."""
        self._can_write = SessionContext.has_permission(Permission.SALES_WRITE)
        no_profile = "Seu perfil de acesso não permite esta ação."
        set_action_state(self.btn_buyers, self._can_write, no_profile)
        set_action_state(self.btn_new_sale, self._can_write, no_profile)
        if self._lazy is None:
            self._refresh_sales()
        else:
            self._lazy.refresh()

    def _refresh_sales(self) -> bool:
        # Atualizar combo de compradores
        current_data = self.buyer_filter_combo.currentData()
        self.buyer_filter_combo.blockSignals(True)
        self.buyer_filter_combo.clear()
        self.buyer_filter_combo.addItem("Todos os Compradores", None)

        buyers = self.buyer_service.list_buyers(include_inactive=False)
        for b in buyers:
            self.buyer_filter_combo.addItem(b.name, b.id)

        idx = self.buyer_filter_combo.findData(current_data)
        if idx >= 0:
            self.buyer_filter_combo.setCurrentIndex(idx)
        self.buyer_filter_combo.blockSignals(False)

        return self._load_data()

    @reads_screen
    def _load_data(self) -> None:
        buyer_id = self.buyer_filter_combo.currentData()
        since = self.period_combo.start()

        if buyer_id:
            sales = self.sale_service.list_sales_by_buyer(buyer_id, since=since)
        else:
            sales = self.sale_service.list_sales(include_cancelled=True, since=since)
        payment_filter = self.payment_filter_combo.currentData()
        sales = self._with_payment(sales, payment_filter)
        older = self._show_older_sales(since, buyer_id, payment_filter)

        self.empty_sales.setText(
            "Nenhuma venda encontrada para os filtros selecionados."
            if (buyer_id or payment_filter is not None or older)
            else "Nenhuma venda registrada."
        )
        self.empty_sales.setVisible(not sales)
        self.current_sales = sales
        self._populate_table(sales)

        # Atualizar Cards
        valid_sales = [s for s in sales if s.status != SaleStatus.CANCELLED]
        total_rev = sum((s.total_amount for s in valid_sales), Decimal("0.00"))
        buyers_count = len(self.buyer_service.list_buyers(include_inactive=False))

        period = "Em todo o histórico" if since is None else f"No ano de {since.year}"
        self.card_sales_count.set_value(format_count(len(valid_sales)), period)
        self.card_total_revenue.set_value(format_currency(total_rev), period)
        self.card_active_buyers.set_value(format_count(buyers_count))

    @staticmethod
    def _with_payment(sales: list[SaleDTO], payment_filter: str | None) -> list[SaleDTO]:
        """Aplica o filtro Pagamento; vale igual para a lista e para o aviso das vendas antigas."""
        if payment_filter == "receivable":
            return [s for s in sales if s.is_receivable]
        if payment_filter in PaymentStatus._value2member_map_:
            return [s for s in sales if s.payment_status == PaymentStatus(payment_filter)]
        return sales

    def _show_older_sales(self, since: date | None, buyer_id: str | None, payment_filter: str | None) -> int:
        """Avisa das vendas que o período deixou de fora, e de quantas ainda pedem alguma providência."""
        self.older_sales_note.setVisible(False)
        if since is None:
            return 0
        older = self._with_payment(self.sale_service.list_sales_before(since, buyer_id), payment_filter)
        if older:
            total = len(older)
            receivable = sum(s.is_receivable for s in older)
            to_check = sum(s.payment_alert is not None for s in older)  # recebida a mais, cancelada com baixa...
            pending = [f"{format_count(receivable)} ainda a receber"] if receivable else []
            if to_check:
                pending.append(f"{format_count(to_check)} com pagamento a conferir")
            details = f": {' e '.join(pending)}" if pending else ""
            self.older_sales_note.setText(
                f"{format_count(total)} {plural(total, 'venda anterior', 'vendas anteriores')} a {since:%d/%m/%Y} fora desta "
                f'lista{details}. Para ver, escolha "{ALL_HISTORY}" em Período.'
            )
            color = palette.expense_red if to_check else palette.text_secondary
            self.older_sales_note.setStyleSheet(f"color: {color}; font-size: 12px;")
            self.older_sales_note.setVisible(True)
        return len(older)

    def _populate_table(self, sales: list[SaleDTO]) -> None:
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(sales))

            for row, s in enumerate(sales):
                date_item = SortableTableItem(s.formatted_date, s.sale_date)
                date_item.setData(Qt.ItemDataRole.UserRole, s)
                self.table.setItem(row, 0, date_item)
                self.table.setItem(row, 1, QTableWidgetItem(s.buyer_name))

                # Resumo dos itens
                items_str = ", ".join(f"{it.product_name} ({it.formatted_quantity})" for it in s.items)
                self.table.setItem(row, 2, QTableWidgetItem(items_str or "Sem itens"))

                # Total
                tot_item = SortableTableItem(s.formatted_total, s.total_amount)
                tot_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, 3, tot_item)

                # Status Venda
                status_item = QTableWidgetItem(s.status_label)
                if s.status == SaleStatus.CANCELLED:
                    status_item.setForeground(QColor("#DC2626"))
                else:
                    status_item.setForeground(QColor("#059669"))
                self.table.setItem(row, 4, status_item)

                # Status Pagamento (rótulo compacto para caber em 980x620 sem rolagem horizontal)
                compact_pay_labels = {
                    PaymentStatus.PENDING: "Pendente",
                    PaymentStatus.PARTIALLY_PAID: "Parcial",
                    PaymentStatus.PAID: "Pago",
                    PaymentStatus.OVERDUE: "Atrasado",
                    PaymentStatus.CANCELLED: "Cancelado",
                }
                pay_item = QTableWidgetItem(compact_pay_labels.get(s.payment_status, s.payment_status_label))
                pay_item.setToolTip(s.payment_status_label)
                alert = s.payment_alert
                if alert:
                    # Inc 209 (D3): recebido a mais ou possível duplicidade ficam à vista para conferência.
                    pay_item.setText("Conferir")
                    pay_item.setToolTip(f"{s.payment_status_label}. {alert}")
                    pay_item.setForeground(QColor("#DC2626"))
                elif s.payment_status == PaymentStatus.PAID:
                    pay_item.setForeground(QColor("#059669"))
                elif s.payment_status in (PaymentStatus.PENDING, PaymentStatus.PARTIALLY_PAID):
                    pay_item.setForeground(QColor("#B45309"))
                elif s.payment_status in (PaymentStatus.OVERDUE, PaymentStatus.CANCELLED):
                    pay_item.setForeground(QColor("#DC2626"))
                self.table.setItem(row, 5, pay_item)
        finally:
            self.table.setSortingEnabled(True)
            self.table.setUpdatesEnabled(True)
            finalize_table_display(self.table)
            self._update_action_buttons()

    def _selected_sale(self) -> SaleDTO | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, SaleDTO) else None

    def _update_action_buttons(self) -> None:
        sale = self._selected_sale()
        no_profile = "Seu perfil de acesso não permite esta ação."
        no_row = "Selecione uma venda na tabela."
        is_cancelled = sale is not None and sale.status == SaleStatus.CANCELLED

        if not self._can_write:
            cancel_reason = no_profile
            pay_reason = no_profile
        elif sale is None:
            cancel_reason = no_row
            pay_reason = no_row
        elif is_cancelled:
            cancel_reason = "Esta venda já está cancelada."
            pay_reason = "Não é possível registrar pagamento de uma venda cancelada."
        else:
            cancel_reason = ""
            if "OVERPAID" in sale.review_flags:
                pay_reason = "Recebido a mais nesta venda. Estorne a baixa excedente em \"Baixas\"."
            elif "LEGACY_UNVERIFIED" in sale.review_flags or "DUPLICATE_ATTESTATION" in sale.review_flags:
                pay_reason = "Parcelas antigas sem saldo confirmado. Confira em \"Baixas\"."
            elif sale.payment_status == PaymentStatus.PAID:
                pay_reason = "Esta venda já está totalmente paga."
            else:
                pay_reason = ""

        if self.sale_delivery_service is None:
            del_reason = "Serviço de entregas indisponível nesta tela."
        elif sale is None:
            del_reason = no_row
        elif is_cancelled:
            del_reason = "Vendas canceladas não permitem entregas ou devoluções."
        else:
            del_reason = ""

        del_help = (
            "Registrar ou consultar entregas parciais e devoluções da venda selecionada"
            if self._can_write
            else "Consultar entregas parciais e devoluções da venda selecionada"
        )
        self.btn_deliveries.setProperty("actionHelpText", del_help)
        set_action_state(self.btn_cancel_sale, not cancel_reason, cancel_reason)
        set_action_state(self.btn_register_payment, not pay_reason, pay_reason)
        set_action_state(self.btn_deliveries, not del_reason, del_reason)
        ledger_reason = no_row if sale is None else ""
        set_action_state(self.btn_payments_ledger, not ledger_reason, ledger_reason)

    def open_payments_ledger_dialog(self) -> None:
        """Abre o livro de baixas da venda selecionada (Inc 209)."""
        sale = self._selected_sale()
        if sale is None:
            return
        dlg = SalePaymentsDialog(self.sale_service, sale, parent=self)
        dlg.exec()
        if dlg.changed:
            self.refresh()

    def open_deliveries_dialog(self) -> None:
        """Abre diálogo de entregas parciais e devoluções da venda selecionada."""
        if self.sale_delivery_service is None:
            return
        sale = self._selected_sale()
        if sale is None or sale.status == SaleStatus.CANCELLED:
            return
        dlg = SaleDeliveriesDialog(
            self.sale_delivery_service,
            sale,
            reservation_service=self.stock_reservation_service,
            parent=self,
            automatic_contribution_service=self.automatic_contribution_service,
            member_service=self.member_service,
        )
        dlg.exec()
        self.refresh()  # a entrega muda o saldo do contrato

    def _open_register_payment_dialog(self) -> None:
        """Abre modal para dar baixa de pagamento (integral ou parcial) e lançar entrada no Financeiro."""
        if not self._can_write:
            return
        sale = self._selected_sale()
        if sale is None or sale.status == SaleStatus.CANCELLED or sale.payment_status == PaymentStatus.PAID:
            return

        try:
            already_paid, remaining, _ = self.sale_service.get_sale_payment_progress(sale.id)
        except CooperaDomainError as exc:
            QMessageBox.warning(self, "Confira o saldo da venda", str(exc))
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Registrar Pagamento de Venda")
        dialog.setMinimumWidth(440)
        dialog.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        dlg_layout = QVBoxLayout(dialog)
        dlg_layout.setSpacing(12)
        dlg_layout.setContentsMargins(20, 18, 20, 18)

        info_lbl = QLabel(
            f"Venda de {sale.formatted_date} — {sale.buyer_name} ({sale.formatted_total})"
        )
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {palette.text_primary};")
        dlg_layout.addWidget(info_lbl)

        balance_text = (
            f"Já recebido: {format_currency(already_paid)} • Saldo restante: {format_currency(remaining)}"
            if already_paid > Decimal("0.00")
            else f"Saldo restante a receber: {format_currency(remaining)}"
        )
        balance_lbl = QLabel(balance_text)
        balance_lbl.setWordWrap(True)
        balance_lbl.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary};")
        dlg_layout.addWidget(balance_lbl)

        form = QFormLayout()
        form.setSpacing(10)

        date_edit = DateField()
        date_edit.setAccessibleName("Data do recebimento da venda")
        date_edit.setDate(QDate.currentDate())
        lbl_date = QLabel("Data do Recebimento:")
        lbl_date.setBuddy(date_edit)
        form.addRow(lbl_date, date_edit)
        # R5-06: nem no futuro nem antes da venda; aviso se cair num mês anterior.
        date_warning = guard_money_date(date_edit, not_before=sale.sale_date)
        form.addRow(date_warning)

        amount_input = QLineEdit(f"{remaining:.2f}".replace(".", ","))
        amount_input.setAccessibleName("Valor recebido em reais")
        lbl_amt = QLabel("Valor Recebido (R$):")
        lbl_amt.setBuddy(amount_input)
        form.addRow(lbl_amt, amount_input)

        method_combo = QComboBox()
        method_combo.setAccessibleName("Forma de pagamento recebida")
        for pm in PaymentMethod:
            method_combo.addItem(code_labels.PAYMENT_METHOD_LABELS.get(pm.value, pm.value), pm)
        idx_tr = method_combo.findData(PaymentMethod.TRANSFERENCIA)
        if idx_tr >= 0:
            method_combo.setCurrentIndex(idx_tr)
        lbl_method = QLabel("Forma de Pagamento:")
        lbl_method.setBuddy(method_combo)
        form.addRow(lbl_method, method_combo)

        auto_hint = QLabel(
            "Ao quitar o saldo restante, a venda será marcada como Paga automaticamente; "
            "valores menores registram parcela."
        )
        auto_hint.setWordWrap(True)
        auto_hint.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary};")
        form.addRow("", auto_hint)

        can_finance = SessionContext.has_permission(Permission.FINANCE_WRITE)
        chk_finance = QCheckBox("Lançar entrada automaticamente no Financeiro")
        chk_finance.setAccessibleName("Lançar entrada automaticamente no Financeiro")
        chk_finance.setChecked(can_finance)
        chk_finance.setEnabled(can_finance)
        form.addRow("", chk_finance)

        notes_input = QLineEdit()
        notes_input.setAccessibleName("Observações do recebimento")
        notes_input.setPlaceholderText("Ex: Ordem bancária PNAE, 1ª parcela (opcional)")
        lbl_notes = QLabel("Observações:")
        lbl_notes.setBuddy(notes_input)
        form.addRow(lbl_notes, notes_input)

        dlg_layout.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.setAutoDefault(False)
        btn_cancel.setDefault(False)
        btn_cancel.clicked.connect(dialog.reject)
        btn_confirm = QPushButton("Confirmar Pagamento")
        btn_confirm.setObjectName("primaryBtn")
        btn_confirm.setAutoDefault(False)
        btn_confirm.setDefault(False)
        btn_confirm.clicked.connect(dialog.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_confirm)
        dlg_layout.addLayout(btn_row)

        while dialog.exec() == QDialog.DialogCode.Accepted:
            if not dates_are_valid(self, date_edit):
                continue
            qd = date_edit.date()
            pay_date = date(qd.year(), qd.month(), qd.day())
            raw_amount = amount_input.text().strip()
            if not raw_amount:
                QMessageBox.warning(
                    self,
                    "Valor Obrigatório",
                    "Informe o valor recebido (ex.: 150,00).",
                )
                amount_input.setFocus()
                continue
            try:
                parsed_amount = parse_decimal(raw_amount)
                if parsed_amount <= Decimal("0.00"):
                    raise ValueError("O valor recebido deve ser maior que zero.")
            except ValueError as exc:
                QMessageBox.warning(
                    self,
                    "Valor inválido",
                    f"{exc}\n\nInforme um valor recebido válido maior que zero (ex.: 150,00).",
                )
                amount_input.setFocus()
                continue

            raw_method = method_combo.currentData()
            try:
                payment_method = (
                    PaymentMethod(raw_method)
                    if raw_method is not None
                    else PaymentMethod.TRANSFERENCIA
                )
            except ValueError:
                QMessageBox.warning(
                    self,
                    "Forma de Pagamento Inválida",
                    "Selecione uma forma de pagamento válida.",
                )
                method_combo.setFocus()
                continue

            if not self._confirm_repeated_payment(sale.id, parsed_amount, pay_date):
                continue

            if try_save(
                self,
                self.sale_service.register_sale_payment, sale.id,
                        payment_date=pay_date,
                        payment_method=payment_method,
                        record_in_finance=chk_finance.isChecked(),
                        received_amount=parsed_amount,
                        notes=notes_input.text().strip() or None,
                refused="Erro ao Registrar Pagamento",
            ):
                QMessageBox.information(
                    self,
                    "Pagamento Registrado",
                    "Baixa de pagamento registrada com sucesso!",
                )
                refresh_after_save(self, self.refresh)
                break

    def _confirm_repeated_payment(self, sale_id: str, amount: Decimal, day: date) -> bool:
        """Recebimento igual (mesmo valor e data) pode ser engano: pergunta antes de gravar (D16)."""
        try:
            entries = self.sale_service.get_payment_ledger(sale_id).entries
        except CooperaDomainError:
            return True  # a própria gravação explica o que impede
        if not any(e.amount == amount and e.payment_date == day and not e.reversed for e in entries):
            return True
        reply = QMessageBox.question(
            self,
            "Recebimento repetido?",
            f"Esta venda já tem um recebimento de {format_currency(amount)} em {day:%d/%m/%Y}.\n\n"
            "Registrar outro igual?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _cancel_selected_sale(self) -> None:
        if not self._can_write:
            return
        sale = self._selected_sale()
        if sale is not None and sale.status != SaleStatus.CANCELLED:
            self._cancel_sale(sale.id)

    def _open_new_sale_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        buyers = self.buyer_service.list_buyers(include_inactive=False)
        if not buyers:
            QMessageBox.information(
                self,
                "Nenhum Comprador",
                "Cadastre pelo menos um comprador antes de registrar vendas.",
            )
            self._open_new_buyer()
            return

        products = self.product_service.list_products(include_inactive=False)
        if not products:
            QMessageBox.warning(
                self,
                "Produto Necessário",
                "Cadastre pelo menos um produto ativo no catálogo antes de registrar vendas.",
            )
            return
        dialog = SaleDialog(buyers=buyers, products=products, parent=self)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            if not self._accepts_promise(dialog) or not self._accepts_no_contribution(dialog):
                continue
            if try_save(
                self,
                lambda: self.sale_service.create_sale(
                    dialog.get_create_dto(), defer_stock_exit=dialog.in_parts_check.isChecked()
                ),
                refused="Não foi possível registrar a venda",
            ):
                QMessageBox.information(
                    self,
                    "Sucesso",
                    "Venda confirmada. Agora registre cada entrega em \"Entregas\"."
                    if dialog.in_parts_check.isChecked()
                    else "Venda confirmada e estoque baixado com sucesso!",
                )
                since = self.period_combo.start()
                if since is not None and dialog.get_create_dto().sale_date < since:
                    # Venda com data antiga: sem isto ela não apareceria e poderia ser lançada de novo.
                    self.period_combo.choose_silently(all_history=True)
                refresh_after_save(self, self.refresh)
                break

    def _accepts_no_contribution(self, dialog) -> bool:
        """X-10: a venda com baixa na hora não gera contribuição. Quem vende decide, porque o produto pode ser próprio."""
        if self.automatic_contribution_service is None or dialog.in_parts_check.isChecked():
            return True
        found: list[SaleAtOnceDTO | None] = []
        if not try_save(
            self,
            lambda: found.append(
                self.automatic_contribution_service.contribution_skipped_at_once(dialog.get_create_dto())
            ),
            refused="Não foi possível registrar a venda",
        ):
            return False
        skipped = found[0]
        if skipped is None:
            return True
        rate = f"{skipped.rate_percent:.2f}".replace(".", ",")
        return QMessageBox.question(
            self,
            "Venda sem contribuição",
            f"Há produto de cooperado liberado para venda em {', '.join(skipped.products)}, e uma contribuição de {rate}% "
            "em vigor.\n\nNesta venda, o estoque baixa na hora: ela não gera contribuição de nenhum cooperado, e a origem "
            "não pode ser informada depois.\n\nSe o produto é de cooperado, volte e marque \"Entregar depois, em partes\". "
            "Se é da própria cooperativa, pode continuar.\n\nRegistrar assim mesmo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _accepts_promise(self, dialog) -> bool:
        """Avisa quando a cooperativa promete mais do que tem. Quem vende decide: a colheita pode estar chegando."""
        warnings: list[str] = []
        if not try_save(
            self,
            lambda: warnings.extend(self.sale_service.promise_warnings(dialog.get_create_dto())),
            refused="Não foi possível registrar a venda",
        ):
            return False
        if not warnings or not (dialog.in_parts_check.isChecked() or any("não entregues" in w for w in warnings)):
            return True  # venda comum sem produto: a gravação já recusa e explica
        reply = QMessageBox.question(
            self,
            "Falta produto para entregar",
            "\n".join(warnings) + "\n\nRegistrar a venda assim mesmo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _cancel_sale(self, sale_id: str) -> None:
        if not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        try:
            already_paid, _, _ = self.sale_service.get_sale_payment_progress(sale_id)
        except CooperaDomainError:
            already_paid = None  # sem o valor, a confirmação avisa de forma genérica
        if already_paid is not None and already_paid > Decimal("0.00"):
            QMessageBox.information(self, "Cancelamento bloqueado",
                                    cancel_blocked_text(already_paid, can_reverse=can_review_payments()))
            return
        try:
            recount = self.sale_service.recount_warnings(sale_id)
        except CooperaDomainError:
            recount = []  # o que impede a conta impede também o cancelamento, que explica o motivo
        resp = QMessageBox.question(
            self,
            "Confirmar Cancelamento",
            cancel_confirmation_text(already_paid) + recount_text(recount),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp == QMessageBox.StandardButton.Yes:
            def cancel() -> None:
                try:
                    self.sale_service.cancel_sale(sale_id)
                except DeliveredElsewhereError as exc:
                    if not SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT):
                        raise
                    why = ask_reason(
                        self,
                        "Cancelar sem a Devolução",
                        f"{exc}\n\nSe cancelar assim, essa parte não volta ao estoque.",
                        action="Cancelar Venda",
                    )
                    if why is None:
                        raise
                    self.sale_service.cancel_sale(sale_id, not_returned_reason=why)

            if try_save(self, cancel, refused="Aviso"):
                done = "A venda foi cancelada e os estoques estornados."
                if recount:
                    done += "\n\nAgora conte de novo em Estoque → Contagem Física, com a data de hoje:\n" + "\n".join(recount)
                QMessageBox.information(self, "Venda Cancelada", done)
                refresh_after_save(self, self.refresh)

    def _open_buyers_management(self) -> None:
        if not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        BuyersDialog(self.buyer_service, parent=self).exec()
        refresh_after_save(self, self.refresh)

    def _open_new_buyer(self) -> None:
        if not SessionContext.has_permission(Permission.SALES_WRITE):
            return
        dialog = BuyerDialog(parent=self)
        while dialog.exec() == QDialog.DialogCode.Accepted:
            if try_save(self, lambda: self.buyer_service.create_buyer(dialog.get_create_dto()), refused="Aviso"):
                QMessageBox.information(self, "Sucesso", "Comprador cadastrado com sucesso!")
                refresh_after_save(self, self.refresh)
                break
