# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tela de gestão de custos de produção (COOPERA v0.4)."""


from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from coopera.application.cost_service import CostService
from coopera.application.dtos import ProductionCostDTO
from coopera.application.product_service import ProductService
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import AllocationMethod, CostCategory, Permission
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.correction import ask_annul_reason
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import (
    finish_correction,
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
from coopera.presentation.dialogs.cost_dialog import CostDialog
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency, format_date


class CostsView(QWidget):
    """Tela principal de lançamentos de custos de produção.

    Exibe resumo por tipo, tabela filtrada e ações de CRUD.
    """

    def __init__(
        self,
        cost_service: CostService,
        product_service: ProductService,
        parent=None,
    ):
        super().__init__(parent)
        self.cost_service = cost_service
        self.product_service = product_service
        self._costs: list[ProductionCostDTO] = []
        self._can_write: bool = False
        self._init_ui()
        guard_consult_mode(self.btn_new, self.btn_edit, self.btn_annul)

    # ------------------------------------------------------------------
    # Montagem da UI
    # ------------------------------------------------------------------

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        # Linha 1: Filtros
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)

        lbl_cat = QLabel("Categoria:")
        lbl_cat.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        filter_bar.addWidget(lbl_cat)
        self.category_filter = QComboBox()
        self.category_filter.setAccessibleName("Filtrar custos por categoria")
        lbl_cat.setBuddy(self.category_filter)
        self.category_filter.addItem("Todas as Categorias", None)
        _labels = {
            CostCategory.INPUTS: "Insumos",
            CostCategory.PACKAGING: "Embalagens",
            CostCategory.TRANSPORT: "Transporte",
            CostCategory.LABOR: "Mão de Obra",
            CostCategory.OTHER_DIRECT: "Outros Diretos",
            CostCategory.INDIRECT: "Custo Indireto",
        }
        for cat, lbl in _labels.items():
            self.category_filter.addItem(lbl, cat)
        self.category_filter.currentIndexChanged.connect(self._load_data)
        filter_bar.addWidget(self.category_filter)

        lbl_alloc = QLabel("Alocação:")
        lbl_alloc.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(lbl_alloc)
        self.allocation_filter = QComboBox()
        self.allocation_filter.setAccessibleName("Filtrar custos por alocação")
        lbl_alloc.setBuddy(self.allocation_filter)
        self.allocation_filter.addItem("Todas", None)
        self.allocation_filter.addItem("Direta", AllocationMethod.DIRECT)
        self.allocation_filter.addItem("Proporcional", AllocationMethod.PROPORTIONAL)
        self.allocation_filter.currentIndexChanged.connect(self._load_data)
        filter_bar.addWidget(self.allocation_filter)
        filter_bar.addStretch()
        layout.addLayout(filter_bar)

        # Linha 2: Ações
        action_bar = QHBoxLayout()
        action_bar.setSpacing(10)

        self.btn_new = QPushButton("+ Lançar Custo")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.clicked.connect(self._open_new_cost_dialog)
        action_bar.addWidget(self.btn_new)

        self.btn_edit = QPushButton("Corrigir")
        self.btn_edit.setObjectName("secondaryBtn")
        self.btn_edit.setAccessibleName("Corrigir o custo selecionado")
        self.btn_edit.setEnabled(False)
        self.btn_edit.clicked.connect(self._edit_selected_cost)
        action_bar.addWidget(self.btn_edit)

        self.btn_annul = QPushButton("Anular")
        self.btn_annul.setObjectName("secondaryBtn")
        self.btn_annul.setAccessibleName("Anular o custo selecionado")
        self.btn_annul.setEnabled(False)
        self.btn_annul.clicked.connect(self._annul_selected_cost)
        action_bar.addWidget(self.btn_annul)
        action_bar.addStretch()
        layout.addLayout(action_bar)

        # Cards de Resumo
        cards_layout = QGridLayout()
        cards_layout.setSpacing(12)

        self.card_total = StatCard(
            title="CUSTO TOTAL",
            value="R$ 0,00",
            subtitle="Todo o histórico (sem filtros)",
            icon="costs",
            border_color="#075E3B",
        )
        self.card_total.setToolTip(
            "Soma de todos os custos já lançados,\nindependente dos filtros de categoria e alocação."
        )
        self.card_direct = StatCard(
            title="LIGADOS A UM PRODUTO",
            value="R$ 0,00",
            subtitle="Diretos, em todo o histórico",
            icon="production",
            border_color="#15803D",
        )
        self.card_direct.setToolTip(
            "Custos ligados a um produto, em todo o histórico,\nindependente dos filtros de categoria e alocação."
        )
        self.card_indirect = StatCard(
            title="RATEADOS ENTRE PRODUTOS",
            value="R$ 0,00",
            subtitle="Indiretos, em todo o histórico",
            icon="economic",
            border_color="#92400E",
        )
        self.card_indirect.setToolTip(
            "Custos rateados pela receita, em todo o histórico,\nindependente dos filtros de categoria e alocação."
        )
        self.card_count = StatCard(
            title="LANÇAMENTOS",
            value="0",
            subtitle="Na lista filtrada",
            icon="reports",
            border_color="#0B5FA5",
        )
        self.card_count.setToolTip(
            "Quantidade de lançamentos exibidos\nconforme os filtros de categoria e alocação ativos."
        )

        cards_layout.addWidget(self.card_total, 0, 0)
        cards_layout.addWidget(self.card_direct, 0, 1)
        cards_layout.addWidget(self.card_indirect, 0, 2)
        cards_layout.addWidget(self.card_count, 0, 3)
        for col in range(4):
            cards_layout.setColumnStretch(col, 1)
        layout.addLayout(cards_layout)

        # Tabela de Lançamentos
        self.table = QTableWidget()
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de custos de produção")
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Data", "Categoria", "Produto", "Alocação", "Descrição", "Valor"
        ])
        configure_responsive_table(
            self.table,
            {0: 88, 1: 120, 2: 145, 3: 112, 4: 180, 5: 125},
            fit_content_cols=(0, 3, 5),
            stretch_col=4,
        )
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_action_buttons)
        self.table.cellDoubleClicked.connect(lambda _row, _col: self._edit_selected_cost())
        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table)

    # ------------------------------------------------------------------
    # Carga de dados
    # ------------------------------------------------------------------

    def reset_session(self) -> None:
        """Limpa filtros, tabela e cards de custos ao encerrar ou trocar sessão."""
        self.category_filter.blockSignals(True)
        self.allocation_filter.blockSignals(True)
        try:
            self.category_filter.setCurrentIndex(0)
            self.allocation_filter.setCurrentIndex(0)
        finally:
            self.category_filter.blockSignals(False)
            self.allocation_filter.blockSignals(False)
        self._can_write = False
        self._costs = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.card_total.update_value("R$ 0,00")
        self.card_direct.update_value("R$ 0,00")
        self.card_indirect.update_value("R$ 0,00")
        self.card_count.update_value("0")
        self._update_action_buttons()

    def clear_unread(self) -> None:
        self._costs = []
        self._update_action_buttons()

    @reads_screen
    def refresh(self) -> None:
        """Recarrega dados do banco e atualiza a tela."""
        self._can_write = SessionContext.has_permission(Permission.COSTS_WRITE)
        set_action_state(
            self.btn_new,
            self._can_write,
            "" if self._can_write else "Seu perfil não tem permissão para lançar custos de produção.",
        )
        self._load_data()

    @reads_screen
    def _load_data(self) -> None:
        raw_cat = self.category_filter.currentData()
        raw_alloc = self.allocation_filter.currentData()
        category: CostCategory | None = CostCategory(raw_cat) if raw_cat is not None else None
        allocation: AllocationMethod | None = (
            AllocationMethod(raw_alloc) if raw_alloc is not None else None
        )
        self._costs = self.cost_service.list_costs(
            category=category,
            allocation_method=allocation,
        )
        self._update_cards()
        self._populate_table()

    def _update_cards(self) -> None:
        totals = self.cost_service.get_period_totals()
        total_txt = format_currency(totals["total"])
        direct_txt = format_currency(totals["direct"])
        indirect_txt = format_currency(totals["indirect"])
        count_txt = str(len(self._costs))

        self.card_total.update_value(total_txt)
        self.card_total.setToolTip(
            f"CUSTO TOTAL: {total_txt}\n"
            "Soma de todos os custos já lançados,\nindependente dos filtros de categoria e alocação."
        )
        self.card_direct.update_value(direct_txt)
        self.card_direct.setToolTip(
            f"LIGADOS A UM PRODUTO: {direct_txt}\n"
            "Custos ligados a um produto, em todo o histórico,\nindependente dos filtros de categoria e alocação."
        )
        self.card_indirect.update_value(indirect_txt)
        self.card_indirect.setToolTip(
            f"RATEADOS ENTRE PRODUTOS: {indirect_txt}\n"
            "Custos rateados pela receita, em todo o histórico,\nindependente dos filtros de categoria e alocação."
        )
        self.card_count.update_value(count_txt)
        self.card_count.setToolTip(
            f"LANÇAMENTOS: {count_txt}\n"
            "Quantidade de lançamentos exibidos\nconforme os filtros de categoria e alocação ativos."
        )

    def _populate_table(self) -> None:
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(self._costs))
            for row_idx, cost in enumerate(self._costs):
                items = [
                    cost.formatted_date,
                    cost.category_label,
                    cost.product_label,
                    cost.allocation_label,
                    cost.description,
                    cost.formatted_amount,
                ]
                sort_keys = {0: cost.cost_date, 5: cost.amount}
                for col, text in enumerate(items):
                    if col in sort_keys:
                        item = SortableTableItem(text, sort_keys[col])
                    else:
                        item = QTableWidgetItem(text)
                    if col == 0:
                        item.setData(Qt.ItemDataRole.UserRole, cost)
                    if col == 5:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
                    else:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                    self.table.setItem(row_idx, col, item)
        finally:
            self.table.setSortingEnabled(True)
            self.table.setUpdatesEnabled(True)
            finalize_table_display(self.table)
            self._update_action_buttons()

    def _selected_cost(self) -> ProductionCostDTO | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, ProductionCostDTO) else None

    def _update_action_buttons(self) -> None:
        has_sel = self._selected_cost() is not None
        if not self._can_write:
            edit_reason = "Seu perfil não tem permissão para corrigir ou anular custos de produção."
        elif not has_sel:
            edit_reason = "Selecione um lançamento de custo na tabela para corrigir ou anular."
        else:
            edit_reason = ""
        for button in (self.btn_edit, self.btn_annul):
            set_action_state(button, not edit_reason, edit_reason)

    def _annul_selected_cost(self) -> None:
        """Tira das contas o custo selecionado, com motivo."""
        cost = self._selected_cost()
        if cost is None or not self._can_write:
            return
        reason = ask_annul_reason(
            self,
            "Anular Custo",
            f"Custo de {format_currency(cost.amount)} em {format_date(cost.cost_date)}: {cost.description}.",
        )
        if reason is None:
            return
        saved = try_save(
            self, self.cost_service.delete_cost, cost.id, reason=reason, expected_version=cost.version,
            refused="Erro ao Anular",
        )
        finish_correction(self, saved, self._load_data)

    def _edit_selected_cost(self) -> None:
        if not self._can_write:
            return
        cost = self._selected_cost()
        if cost is not None:
            self._open_edit_dialog(cost)

    # ------------------------------------------------------------------
    # Diálogos e ações
    # ------------------------------------------------------------------

    def _open_new_cost_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.COSTS_WRITE):
            return
        products = self.product_service.list_products()
        dialog = CostDialog(products=products, parent=self)
        while dialog.exec() and dialog.result_create:
            if try_save(
                self,
                self.cost_service.create_cost, dialog.result_create,
                refused="Erro ao Lançar Custo",
            ):
                QMessageBox.information(self, "Sucesso", "Lançamento de custo registrado com sucesso!")
                refresh_after_save(self, self._load_data)
                break

    def _open_edit_dialog(self, cost: ProductionCostDTO) -> None:
        if not SessionContext.has_permission(Permission.COSTS_WRITE):
            return
        products = self.product_service.list_products()
        dialog = CostDialog(products=products, cost_dto=cost, parent=self)
        while dialog.exec() and dialog.result_update:
            saved = try_save(
                self,
                lambda: self.cost_service.update_cost(
                    dialog.result_update, reason=dialog.reason_input.text(), expected_version=cost.version
                ),
                refused="Erro ao Corrigir Custo",
            )
            if saved:
                QMessageBox.information(self, "Sucesso", "Custo corrigido. O valor anterior ficou na Auditoria.")
            if finish_correction(self, saved, self._load_data):
                break
