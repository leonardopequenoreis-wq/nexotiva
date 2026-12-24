# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Visão de controle da Produção: colheitas apontadas pelos cooperados."""

import calendar
from datetime import date

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.dtos import ProductionRecordDTO
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.production_service import ProductionService
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.correction import ask_annul_reason
from coopera.presentation.components.period_combo import include_years_since
from coopera.presentation.components.readable_tooltip import as_wrapped_tooltip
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
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.dialogs.production_dialog import ProductionDialog
from coopera.presentation.styles.palette import palette
from coopera.presentation.views.products_view import ProductsView
from coopera.utils.formatting import format_member_display, plural

# U1 (Inc 222/223): o apontamento de colheita não movimenta estoque. Decidido em 20/12/2026 pelo responsável
# pelo produto: "Manter só apontamento" — a única entrada física é Recebimentos (pesagem e conferência), o que
# evita contar a mesma castanha duas vezes e preserva a custódia. Para não deixar o usuário perdido, a tela
# oferece o atalho "Registrar entrega" (mesmo nome do botão de Recebimentos; cabe em 980x620), que abre
# Recebimentos já preenchido com a colheita selecionada.
PRODUCTION_NOT_STOCK_HINT = (
    "Este apontamento registra a colheita do cooperado e não entra no estoque. "
    "Quando o produto chegar ao armazém, selecione a colheita e clique em \"Registrar entrega\" "
    "para levá-la a Recebimentos; depois de conferida, libere em Estoque → Custódia → Autorizar Liberação."
)
DELIVERY_SHORTCUT_LABEL = "Registrar entrega"
DELIVERY_SHORTCUT_HELP = (
    "Abre Recebimentos com o cooperado, o produto, a data e a origem desta colheita já preenchidos. "
    "Falta só pesar."
)


class ProductionView(QWidget):
    """Tela principal para acompanhamento e registro de produção da cooperativa."""

    # Inc 223: pede à janela principal que abra Recebimentos preenchido com esta colheita.
    delivery_requested = Signal(object)

    def __init__(
        self,
        production_service: ProductionService,
        member_service: MemberService,
        product_service: ProductService,
        parent=None,
    ):
        super().__init__(parent)
        self.production_service = production_service
        self.member_service = member_service
        self.product_service = product_service
        self.current_records: list[ProductionRecordDTO] = []
        self._init_ui()

    def _init_ui(self) -> None:
        layout = scrollable_page_layout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        # Linha 1: Filtros de Período e Produto (todos nomeados para acessibilidade)
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)

        lbl_periodo = QLabel("Período:")
        lbl_periodo.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        filter_bar.addWidget(lbl_periodo)

        today = date.today()
        self.month_combo = QComboBox()
        self.month_combo.setAccessibleName("Filtrar produção por mês")
        meses = [
            "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
            "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"
        ]
        for idx, m in enumerate(meses, start=1):
            self.month_combo.addItem(m, idx)
        self.month_combo.setCurrentIndex(today.month - 1)
        self.month_combo.currentIndexChanged.connect(self._on_filter_changed)
        lbl_periodo.setBuddy(self.month_combo)
        filter_bar.addWidget(self.month_combo)

        self.year_combo = QComboBox()
        self.year_combo.setAccessibleName("Filtrar produção por ano")
        for y in range(today.year - 6, today.year + 2):
            self.year_combo.addItem(str(y), y)
        self.year_combo.setCurrentText(str(today.year))
        self.year_combo.currentIndexChanged.connect(self._on_filter_changed)
        filter_bar.addWidget(self.year_combo)

        lbl_prod = QLabel("Produto:")
        lbl_prod.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(lbl_prod)

        self.filter_product_combo = QComboBox()
        self.filter_product_combo.setAccessibleName("Filtrar produção por produto")
        self.filter_product_combo.currentIndexChanged.connect(self._on_filter_changed)
        lbl_prod.setBuddy(self.filter_product_combo)
        filter_bar.addWidget(self.filter_product_combo, 1)
        filter_bar.addStretch(1)
        layout.addLayout(filter_bar)

        # Linha 2: Botões de Ação (evita esmagamento em 980x620)
        action_bar = WrappingBar()
        action_bar.setSpacing(10)

        self.btn_new = QPushButton("+ Registrar Colheita")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.setToolTip(PRODUCTION_NOT_STOCK_HINT)
        self.btn_new.clicked.connect(self.open_new_production_dialog)
        action_bar.addWidget(self.btn_new)

        self.btn_catalog = QPushButton(" Catálogo de Produtos")
        self.btn_catalog.setObjectName("secondaryBtn")
        self.btn_catalog.setIcon(load_sidebar_icon("inventory", color=palette.primary, size=15))
        self.btn_catalog.setIconSize(QSize(15, 15))
        self.btn_catalog.setToolTip("Cadastrar, editar ou inativar produtos e unidades de medida da cooperativa")
        self.btn_catalog.setAccessibleName("Abrir Catálogo de Produtos")
        self.btn_catalog.clicked.connect(self.open_products_catalog_modal)
        action_bar.addWidget(self.btn_catalog)

        self.btn_delivery = QPushButton(DELIVERY_SHORTCUT_LABEL)
        self.btn_delivery.setObjectName("secondaryBtn")
        self.btn_delivery.setAccessibleName("Registrar em Recebimentos a entrega da colheita selecionada")
        # Formatado para o Qt quebrar a linha: em texto simples o balão passa da janela mínima (980 px).
        self.btn_delivery.setToolTip(as_wrapped_tooltip(DELIVERY_SHORTCUT_HELP))
        self.btn_delivery.clicked.connect(self.request_delivery_for_selected)
        action_bar.addWidget(self.btn_delivery)

        self.btn_correct = QPushButton("Corrigir")
        self.btn_correct.setObjectName("secondaryBtn")
        self.btn_correct.setAccessibleName("Corrigir a colheita selecionada")
        self.btn_correct.clicked.connect(self.correct_selected)
        action_bar.addWidget(self.btn_correct)

        self.btn_annul = QPushButton("Anular")
        self.btn_annul.setObjectName("secondaryBtn")
        self.btn_annul.setAccessibleName("Anular a colheita selecionada")
        self.btn_annul.clicked.connect(self.annul_selected)
        action_bar.addWidget(self.btn_annul)

        action_bar.addStretch(1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar.addWidget(self.btn_refresh)

        layout.addLayout(action_bar)

        # Cartões de Indicadores de Produção
        grid = QGridLayout()
        grid.setSpacing(12)

        self.card_count = StatCard(
            title="Colheitas do Período",
            value="0",
            subtitle="Apontamentos realizados",
            icon="inventory",
            variant="default",
        )
        self.card_volume = StatCard(
            title="Volume Consolidado",
            value="-",
            subtitle="Agrupado por unidade",
            icon="production",
            variant="success",
        )
        self.card_value = StatCard(
            title="Valor Econômico Total",
            value="R$ 0,00",
            subtitle="Estimativa calculada",
            icon="finance",
            variant="default",
        )

        grid.addWidget(self.card_count, 0, 0)
        volume_label = self.card_volume.value_label
        volume_label.setWordWrap(True)
        volume_label.setMinimumHeight(2 * volume_label.fontMetrics().lineSpacing())
        for card in (self.card_count, self.card_volume, self.card_value):
            card.setMinimumHeight(114)
            # Mesma altura na linha (E1): com altura fixa pelo conteúdo, o "Volume" em duas linhas
            # deixava os vizinhos 2 px menores; "Preferred" faz os três ocuparem a altura da linha.
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        grid.addWidget(self.card_volume, 0, 1)
        grid.addWidget(self.card_value, 0, 2)
        for col in range(3):
            grid.setColumnStretch(col, 1)
        layout.addLayout(grid)

        # Tabela de Produção
        self.table = QTableWidget(0, 7)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de registros de produção")
        self.table.setHorizontalHeaderLabels([
            "Data",
            "Cooperado Produtor",
            "Produto",
            "Quantidade",
            "Local da colheita",
            "Preço unitário",
            "Valor estimado",
        ])
        configure_responsive_table(
            self.table,
            {0: 84, 1: 185, 2: 125, 3: 95, 4: 150, 5: 108, 6: 125},
            fit_content_cols=(0, 3, 5, 6),
            stretch_col=1,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._update_delivery_action)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)

        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table)

        self.status_bar = QLabel("Carregando produção...")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

    def _load_products_filter(self) -> None:
        selected = self.filter_product_combo.currentData()
        self.filter_product_combo.blockSignals(True)
        self.filter_product_combo.clear()
        self.filter_product_combo.addItem("Todos os Produtos", None)
        # A7: o inativo continua no filtro, porque as colheitas passadas dele continuam na tabela.
        for p in self.product_service.list_products(include_inactive=True):
            self.filter_product_combo.addItem(p.name if p.is_active else f"{p.name} (Inativo)", p.id)
        self.filter_product_combo.setCurrentIndex(max(0, self.filter_product_combo.findData(selected)))
        self.filter_product_combo.blockSignals(False)

    def _get_current_period(self) -> tuple[date, date]:
        month = self.month_combo.currentData() or 1
        year = self.year_combo.currentData() or 2026
        _, last_day = calendar.monthrange(year, month)
        start_date = date(year, month, 1)
        end_date = date(year, month, last_day)
        return start_date, end_date

    def _apply_financial_visibility(self) -> bool:
        """DP-02: oculta card e colunas monetárias estimadas para perfis sem FINANCE_READ."""
        can_see_financial = SessionContext.has_permission(Permission.FINANCE_READ)
        self.card_value.setVisible(can_see_financial)
        self.table.setColumnHidden(5, not can_see_financial)
        self.table.setColumnHidden(6, not can_see_financial)
        if not can_see_financial:
            self.card_value.update_value("R$ 0,00")
        return can_see_financial

    def reset_session(self) -> None:
        """Limpa filtros, cards e tabela de produção ao encerrar ou trocar sessão."""
        today = date.today()
        for combo in (self.month_combo, self.year_combo, self.filter_product_combo):
            combo.blockSignals(True)
        try:
            self.month_combo.setCurrentIndex(today.month - 1)
            self.year_combo.setCurrentText(str(today.year))
            self.filter_product_combo.clear()
            self.filter_product_combo.addItem("Todos os Produtos", None)
        finally:
            for combo in (self.month_combo, self.year_combo, self.filter_product_combo):
                combo.blockSignals(False)
        self.current_records = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.card_count.update_value("0")
        self.card_volume.update_value("-")
        self.card_value.update_value("R$ 0,00")
        self.status_bar.setText("Nenhum registro de produção carregado.")
        self._apply_financial_visibility()

    def clear_unread(self) -> None:
        self.current_records = []
        self.status_bar.setText("Colheitas não carregadas.")

    @reads_screen
    def _on_filter_changed(self) -> None:
        include_years_since(self.year_combo, self.production_service.oldest_record_date())
        start_date, end_date = self._get_current_period()
        product_id = self.filter_product_combo.currentData()
        can_see_financial = self._apply_financial_visibility()

        # Resumo do período
        summary = self.production_service.get_period_summary(start_date, end_date, product_id)
        self.card_count.update_value(str(summary.total_records))
        self.card_volume.update_value(summary.volume_summary_str)
        self.card_volume.value_label.setToolTip(summary.volume_summary_str)
        if can_see_financial:
            self.card_value.update_value(summary.formatted_total_value, summary.total_value_note)

        # Lançamentos filtrados
        self.current_records = self.production_service.list_records(
            start_date=start_date,
            end_date=end_date,
            product_id=product_id,
        )
        self._populate_table()

    @reads_screen
    def refresh(self) -> None:
        self._load_products_filter()
        set_action_state(
            self.btn_new,
            SessionContext.has_permission(Permission.PRODUCTION_WRITE),
            "Seu perfil de acesso não permite registrar produção.",
        )
        self._on_filter_changed()

    def _populate_table(self) -> None:
        can_see_financial = self._apply_financial_visibility()
        self.table.setRowCount(0)
        member_ids_by_name: dict[str, set[str]] = {}
        for rec in self.current_records:
            key = (rec.member_name or "").strip().lower()
            member_ids_by_name.setdefault(key, set()).add(rec.member_id)

        for row, rec in enumerate(self.current_records):
            self.table.insertRow(row)

            key = (rec.member_name or "").strip().lower()
            member_display = format_member_display(
                rec.member_name,
                rec.member_internal_code,
                rec.member_cpf,
                rec.member_community,
                is_homonym=len(member_ids_by_name.get(key, set())) > 1,
            )

            item_date = QTableWidgetItem(rec.formatted_date)
            item_date.setData(Qt.ItemDataRole.UserRole, rec.id)
            item_member = QTableWidgetItem(member_display)
            item_prod = QTableWidgetItem(rec.product_name)
            item_qty = QTableWidgetItem(rec.formatted_quantity)
            item_loc = QTableWidgetItem(rec.lot_or_location or "-")
            item_price = QTableWidgetItem(rec.formatted_unit_price if can_see_financial else "")
            item_total = QTableWidgetItem(rec.formatted_total_value if can_see_financial else "")

            item_qty.setForeground(QColor(palette.income_green))
            item_qty.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            item_price.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            item_total.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if can_see_financial and rec.total_value:
                item_total.setForeground(QColor(palette.primary_dark))

            self.table.setItem(row, 0, item_date)
            self.table.setItem(row, 1, item_member)
            self.table.setItem(row, 2, item_prod)
            self.table.setItem(row, 3, item_qty)
            self.table.setItem(row, 4, item_loc)
            self.table.setItem(row, 5, item_price)
            self.table.setItem(row, 6, item_total)

        finalize_table_display(self.table)
        count = len(self.current_records)
        self.status_bar.setText(
            f"{count} {plural(count, 'colheita registrada', 'colheitas registradas')} no período selecionado."
        )
        self._update_delivery_action()

    def selected_record(self) -> ProductionRecordDTO | None:
        """Colheita da linha selecionada (pelo id guardado na célula, não pela posição da linha)."""
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        record_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return next((rec for rec in self.current_records if rec.id == record_id), None)

    def correct_selected(self) -> None:
        """Abre a colheita selecionada para corrigir, com motivo (C7)."""
        record = self.selected_record()
        if record is None or not SessionContext.has_permission(Permission.PRODUCTION_WRITE):
            return
        members = [m for m in self.member_service.list_members(include_inactive=True)
                   if m.is_active or m.id == record.member_id]
        products = [p for p in self.product_service.list_products(include_inactive=True)
                    if p.is_active or p.id == record.product_id]
        dialog = ProductionDialog(members=members, products=products, parent=self, record=record)
        while dialog.exec():
            saved = try_save(
                self,
                lambda: self.production_service.correct_production(
                    record.id, dialog.get_dto(), reason=dialog.reason_input.text(), expected_version=record.version
                ),
                refused="Erro ao Corrigir",
            )
            if finish_correction(self, saved, self.refresh):
                break

    def annul_selected(self) -> None:
        """Tira das contas a colheita selecionada, com motivo (C7)."""
        record = self.selected_record()
        if record is None or not SessionContext.has_permission(Permission.PRODUCTION_WRITE):
            return
        reason = ask_annul_reason(
            self,
            "Anular Colheita",
            f"Colheita de {record.formatted_date}: {record.formatted_quantity} de {record.product_name}, "
            f"de {record.member_name}.",
        )
        if reason is None:
            return
        saved = try_save(
            self,
            self.production_service.annul_production, record.id, reason=reason, expected_version=record.version,
            refused="Erro ao Anular",
        )
        finish_correction(self, saved, self.refresh)

    def _update_correction_actions(self) -> None:
        can_write = SessionContext.has_permission(Permission.PRODUCTION_WRITE)
        reason = (
            "Seu perfil de acesso não permite alterar colheitas." if not can_write
            else "Selecione uma colheita na tabela." if self.selected_record() is None
            else ""
        )
        for button in (self.btn_correct, self.btn_annul):
            set_action_state(button, not reason, reason)

    def _update_delivery_action(self) -> None:
        self._update_correction_actions()
        allowed = SessionContext.has_permission(Permission.RECEIVING_SUBMIT)
        selected = self.selected_record() is not None
        if not allowed:
            reason = "Seu perfil de acesso não permite registrar entregas em Recebimentos."
        else:
            reason = "Selecione uma colheita na tabela para registrar a entrega dela em Recebimentos."
        set_action_state(self.btn_delivery, allowed and selected, as_wrapped_tooltip(reason))

    def request_delivery_for_selected(self) -> None:
        record = self.selected_record()
        if record is None or not SessionContext.has_permission(Permission.RECEIVING_SUBMIT):
            return
        self.delivery_requested.emit(record)

    def open_new_production_dialog(self) -> None:
        if not SessionContext.has_permission(Permission.PRODUCTION_WRITE):
            return
        members = self.member_service.list_members(include_inactive=False)
        products = self.product_service.list_products(include_inactive=False)

        if not members:
            QMessageBox.warning(self, "Aviso", "Cadastre pelo menos um cooperado antes de registrar produção.")
            return
        if not products:
            # U7 (Inc 222): o aviso oferece abrir o catálogo, em vez de só mandar procurar o botão.
            reply = QMessageBox.question(
                self,
                "Nenhum produto cadastrado",
                "Cadastre pelo menos um produto no catálogo antes de registrar produção.\n\n"
                "Deseja abrir o Catálogo de Produtos agora?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.open_products_catalog_modal()
            return

        dialog = ProductionDialog(members=members, products=products, parent=self)
        while dialog.exec():
            dto = dialog.get_dto()
            if try_save(self, self.production_service.record_production, dto, refused="Erro ao Registrar"):
                QMessageBox.information(
                    self, "Sucesso", f"Colheita registrada.\n\n{PRODUCTION_NOT_STOCK_HINT}"
                )
                refresh_after_save(self, self.refresh)
                break

    def open_products_catalog_modal(self) -> None:
        modal = QDialog(self)
        modal.setWindowTitle("Catálogo de Produtos da Sociobiodiversidade")
        modal.resize(800, 500)
        m_layout = QVBoxLayout(modal)
        m_layout.setContentsMargins(0, 0, 0, 0)

        view = ProductsView(self.product_service, modal)
        m_layout.addWidget(view)
        view.refresh()
        modal.exec()
        self.refresh()
