# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Visão completa do módulo Financeiro (Entradas, Saídas e Saldos)."""

import calendar
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from coopera.application.bank_reconciliation_service import BankReconciliationService
from coopera.application.contribution_service import ContributionService
from coopera.application.dtos import (
    MemberDTO,
    NegativeCashDTO,
    TransactionCreateDTO,
    TransactionDTO,
)
from coopera.application.finance_service import FinanceService
from coopera.application.member_service import MemberService
from coopera.application.save_watch import SaveWatch
from coopera.application.session_context import SessionContext
from coopera.application.title_service import TitleService
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError, StaleRecordError
from coopera.domain.value_objects import Permission, TransactionType
from coopera.presentation.components.action_state import guard_consult_mode, set_action_state
from coopera.presentation.components.correction import ask_annul_reason
from coopera.presentation.components.lazy_tabs import LazyTabs
from coopera.presentation.components.negative_cash import accepts_negative_cash
from coopera.presentation.components.period_combo import include_years_since
from coopera.presentation.components.responsive_layout import (
    install_responsive_dialog_fit,
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import (
    finish_correction,
    reads_screen,
    refresh_after_save,
    report_failure,
    try_save,
)
from coopera.presentation.components.searchable_combo import (
    configure_searchable_combo,
    resolve_combo_data,
)
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.styles.palette import palette
from coopera.presentation.views.bank_reconciliation_panel import BankReconciliationPanel
from coopera.presentation.views.contribution_panel import ContributionPolicyPanel
from coopera.presentation.views.titles_panel import TitlesPanel
from coopera.utils.formatting import NO_CATEGORY_LABEL, format_count, plural
from coopera.utils.validators import parse_decimal


class LinkTransactionMemberDialog(QDialog):
    """Modal para vincular ou desvincular cooperado de um lançamento financeiro (Inc 194)."""

    def __init__(
        self,
        finance_service: FinanceService,
        tx: TransactionDTO,
        members: list[MemberDTO],
        parent=None,
    ):
        super().__init__(parent)
        self.finance_service = finance_service
        self.tx = tx
        self.updated = False
        self.outdated = False  # o lançamento mudou enquanto a janela estava aberta

        self.setWindowTitle("Vincular Cooperado ao Lançamento")
        self.setMinimumWidth(440)
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        dlg_layout = QVBoxLayout(self)
        dlg_layout.setSpacing(12)
        dlg_layout.setContentsMargins(20, 18, 20, 18)

        self.info_label = QLabel(
            f"Lançamento: {tx.formatted_date} — {tx.description} ({tx.formatted_amount})"
        )
        self.info_label.setTextFormat(Qt.TextFormat.PlainText)  # C-13 (Inc 184): nunca lido como HTML
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet(
            f"font-size: 13px; font-weight: 600; color: {palette.text_primary};"
        )
        dlg_layout.addWidget(self.info_label)

        form = QFormLayout()
        self.member_combo = QComboBox()
        self.member_combo.addItem("Nenhum / Movimento Próprio da Cooperativa", None)

        for m in members:
            self.member_combo.addItem(m.label, m.id)

        configure_searchable_combo(
            self.member_combo,
            placeholder="Digite para buscar cooperado...",
            accessible_name="Selecionar cooperado para vincular ao lançamento",
        )
        if tx.member_id:
            cur_idx = self.member_combo.findData(tx.member_id)
            if cur_idx < 0:
                self.member_combo.addItem("Cooperado atual (cadastro não encontrado)", tx.member_id)
                cur_idx = self.member_combo.count() - 1
            self.member_combo.setCurrentIndex(cur_idx)
        else:
            self.member_combo.setCurrentIndex(0)

        lbl_coop = QLabel("Cooperado:")
        lbl_coop.setBuddy(self.member_combo)
        form.addRow(lbl_coop, self.member_combo)
        dlg_layout.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("Salvar Vínculo")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_save)
        dlg_layout.addLayout(btn_row)
        install_responsive_dialog_fit(self, preferred_width=460, min_width=380, min_height=200)

    def _on_save(self) -> None:
        chosen_member_id, matched = resolve_combo_data(self.member_combo)
        if not matched:
            QMessageBox.warning(
                self,
                "Cooperado inválido",
                "Selecione um cooperado válido da lista ou escolha 'Nenhum / Movimento Próprio da Cooperativa'.",
            )
            self.member_combo.setFocus()
            return
        watch = SaveWatch()
        try:
            self.finance_service.update_transaction_member(
                self.tx.id, chosen_member_id, expected_version=self.tx.version
            )
            self.updated = True
            self.accept()
        except StaleRecordError as exc:
            QMessageBox.warning(self, "Erro ao Atualizar Vínculo", str(exc))
            self.outdated = True
            self.reject()
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc, "Erro ao Atualizar Vínculo"), str(exc))
        except Exception:
            if report_failure(self, watch):
                self.accept()


def _period_result_text(result: Decimal) -> str:
    """Entradas menos saídas do período, que não é o dinheiro em caixa (achado 18, 25/12/2026)."""
    if result == 0:
        return "Entradas menos saídas de todo o período"
    return ("Entrou mais do que saiu" if result > 0 else "Saiu mais do que entrou") + " em todo o período"


class FinanceView(QWidget):
    """Tela para visualização, lançamento e consolidação do fluxo financeiro."""

    def __init__(
        self,
        finance_service: FinanceService,
        member_service: MemberService,
        parent=None,
        *,
        title_service: TitleService | None = None,
        contribution_service: ContributionService | None = None,
        bank_reconciliation_service: BankReconciliationService | None = None,
    ):
        super().__init__(parent)
        self.finance_service = finance_service
        self.member_service = member_service
        self.title_service = title_service
        self.contribution_service = contribution_service
        self.bank_reconciliation_service = bank_reconciliation_service
        self.titles_panel: TitlesPanel | None = None
        self.contribution_panel: ContributionPolicyPanel | None = None
        self.bank_reconciliation_panel: BankReconciliationPanel | None = None
        self.tabs: QTabWidget | None = None
        self.cash_tab: QWidget | None = None
        self._lazy: LazyTabs | None = None
        self.current_transactions: list[TransactionDTO] = []
        self._init_ui()
        guard_consult_mode(self.btn_new_tx, self.btn_link_member, self.btn_correct, self.btn_annul)

    def _init_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(16, 14, 16, 16)
        outer_layout.setSpacing(10)

        use_tabs = (
            self.title_service is not None
            or self.contribution_service is not None
            or self.bank_reconciliation_service is not None
        )
        if use_tabs:
            self.tabs = QTabWidget()
            self.tabs.setAccessibleName("Abas do módulo financeiro")
            cash_tab = QWidget()
            layout = scrollable_page_layout(cash_tab)
            layout.setContentsMargins(10, 10, 10, 10)
            layout.setSpacing(10)
        else:
            cash_tab = None
            layout = outer_layout

        # Linha 1: Filtros de Período e Tipo (todos nomeados para acessibilidade)
        filter_bar = WrappingBar()
        filter_bar.setSpacing(8)

        period_lbl = QLabel("Período:")
        period_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary};")
        filter_bar.addWidget(period_lbl)

        today = date.today()

        self.month_combo = QComboBox()
        self.month_combo.setAccessibleName("Filtrar financeiro por mês")
        meses = [
            "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
            "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"
        ]
        for idx, m in enumerate(meses, start=1):
            self.month_combo.addItem(m, idx)
        self.month_combo.setCurrentIndex(today.month - 1)
        self.month_combo.currentIndexChanged.connect(self._on_filter_changed)
        period_lbl.setBuddy(self.month_combo)
        filter_bar.addWidget(self.month_combo)

        self.year_combo = QComboBox()
        self.year_combo.setAccessibleName("Filtrar financeiro por ano")
        for y in range(today.year - 5, today.year + 2):
            self.year_combo.addItem(str(y), y)
        self.year_combo.setCurrentText(str(today.year))
        self.year_combo.currentIndexChanged.connect(self._on_filter_changed)
        filter_bar.addWidget(self.year_combo)

        type_lbl = QLabel("Tipo:")
        type_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(type_lbl)

        self.type_combo = QComboBox()
        self.type_combo.setAccessibleName("Filtrar financeiro por tipo de lançamento")
        self.type_combo.addItem("Todos os Tipos", None)
        self.type_combo.addItem("Apenas Entradas (Receitas)", TransactionType.ENTRADA)
        self.type_combo.addItem("Apenas Saídas (Despesas)", TransactionType.SAIDA)
        self.type_combo.currentIndexChanged.connect(self._on_filter_changed)
        type_lbl.setBuddy(self.type_combo)
        filter_bar.addWidget(self.type_combo)

        link_lbl = QLabel("Vínculo:")
        link_lbl.setStyleSheet(f"font-weight: 600; color: {palette.text_primary}; margin-left: 8px;")
        filter_bar.addWidget(link_lbl)

        self.link_combo = QComboBox()
        self.link_combo.setAccessibleName("Filtrar financeiro por vínculo com cooperado")
        self.link_combo.addItem("Todos", "all")
        self.link_combo.addItem("Sem cooperado", "unlinked")
        self.link_combo.addItem("Com cooperado", "linked")
        self.link_combo.currentIndexChanged.connect(self._on_filter_changed)
        link_lbl.setBuddy(self.link_combo)
        filter_bar.addWidget(self.link_combo)
        filter_bar.addStretch(1)
        layout.addLayout(filter_bar)

        # Linha 2: Ações (evita esmagamento em 980x620)
        action_bar = WrappingBar()
        action_bar.setSpacing(10)

        self.btn_new_tx = QPushButton("+ Novo Lançamento")
        self.btn_new_tx.setObjectName("primaryBtn")
        self.btn_new_tx.clicked.connect(self.open_new_transaction_dialog)
        action_bar.addWidget(self.btn_new_tx)

        self.btn_link_member = QPushButton("Vincular Cooperado")
        self.btn_link_member.setObjectName("secondaryBtn")
        self.btn_link_member.setAccessibleName("Vincular cooperado ao lançamento financeiro selecionado")
        self.btn_link_member.setEnabled(False)
        self.btn_link_member.clicked.connect(self.open_link_member_dialog)
        action_bar.addWidget(self.btn_link_member)

        self.btn_correct = QPushButton("Corrigir")
        self.btn_correct.setObjectName("secondaryBtn")
        self.btn_correct.setAccessibleName("Corrigir o lançamento selecionado")
        self.btn_correct.setEnabled(False)
        self.btn_correct.clicked.connect(self.correct_selected)
        action_bar.addWidget(self.btn_correct)

        self.btn_annul = QPushButton("Anular")
        self.btn_annul.setObjectName("secondaryBtn")
        self.btn_annul.setAccessibleName("Anular o lançamento selecionado")
        self.btn_annul.setEnabled(False)
        self.btn_annul.clicked.connect(self.annul_selected)
        action_bar.addWidget(self.btn_annul)

        action_bar.addStretch(1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        action_bar.addWidget(self.btn_refresh)
        layout.addLayout(action_bar)

        # Indicadores do Período Selecionado
        summary_grid = QGridLayout()
        summary_grid.setSpacing(12)

        self.card_income = StatCard(
            title="Entradas do Período",
            value="R$ 0,00",
            subtitle="De todo o período, sem os filtros Tipo e Vínculo",
            icon="economic",
            variant="success",
        )
        self.card_expenses = StatCard(
            title="Saídas do Período",
            value="R$ 0,00",
            subtitle="De todo o período, sem os filtros Tipo e Vínculo",
            icon="costs",
            variant="danger",
        )
        self.card_balance = StatCard(
            title="Resultado do Período",
            value="R$ 0,00",
            subtitle="Entradas menos saídas de todo o período",
            icon="finance",
            variant="default",
        )

        summary_grid.addWidget(self.card_income, 0, 0)
        summary_grid.addWidget(self.card_expenses, 0, 1)
        summary_grid.addWidget(self.card_balance, 0, 2)
        for col in range(3):
            summary_grid.setColumnStretch(col, 1)
        layout.addLayout(summary_grid)

        # Tabela de Lançamentos (Valor R$ ajustado ao conteúdo, nunca "R$ ...")
        self.table = QTableWidget(0, 6)
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de lançamentos financeiros")
        self.table.setHorizontalHeaderLabels([
            "Data",
            "Tipo",
            "Descrição",
            "Categoria",
            "Cooperado Vinculado",
            "Valor (R$)",
        ])
        configure_responsive_table(
            self.table,
            {0: 80, 1: 58, 2: 140, 3: 210, 4: 150, 5: 120},
            fit_content_cols=(0, 1, 5),
            stretch_col=2,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._update_link_button_state)

        keep_rows_visible(self.table, 4)
        layout.addWidget(self.table)

        # Rodapé com totalizador
        self.status_bar = QLabel("Carregando lançamentos...")
        self.status_bar.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(self.status_bar)

        if self.tabs is not None and cash_tab is not None:
            self.tabs.addTab(cash_tab, "Fluxo de Caixa")
            if self.title_service is not None:
                self.titles_panel = TitlesPanel(
                    self.title_service,
                    self.member_service,
                    on_cash_changed=self._on_titles_changed,
                    parent=self,
                    contribution_service=self.contribution_service,
                )
                self.tabs.addTab(self.titles_panel, "Títulos")
            if self.contribution_service is not None:
                self.contribution_panel = ContributionPolicyPanel(
                    self.contribution_service,
                    self.member_service,
                    on_title_created=self._refresh_titles_only,
                    parent=self,
                )
                self.tabs.addTab(self.contribution_panel, "Contribuição")
            if self.bank_reconciliation_service is not None:
                self.bank_reconciliation_panel = BankReconciliationPanel(
                    self.bank_reconciliation_service,
                    parent=self,
                )
                self.tabs.addTab(self.bank_reconciliation_panel, "Conciliação")
            outer_layout.addWidget(self.tabs)
            self.cash_tab = cash_tab
            loaders: dict[QWidget, Callable[[], object]] = {cash_tab: self._on_filter_changed}
            for panel in (self.titles_panel, self.contribution_panel, self.bank_reconciliation_panel):
                if panel is not None:
                    loaders[panel] = panel.refresh
            self._lazy = LazyTabs(self, self.tabs, loaders)

    def _refresh_titles_only(self) -> None:
        if self._lazy is not None:
            self._lazy.outdate(self.titles_panel)

    def _on_titles_changed(self) -> None:
        """Depois de uma ação em Títulos: recalcula o caixa e a aba Contribuição.

        A retenção e o estorno da retenção mudam a situação da contribuição ("Retida"/"Calculada"),
        que precisa aparecer sem o usuário clicar em "Atualizar".
        """
        if self._lazy is not None:
            self._lazy.outdate(self.cash_tab, self.contribution_panel)

    def _get_current_period(self) -> tuple[date, date]:
        month = self.month_combo.currentData() or 1
        year = self.year_combo.currentData() or 2026
        _, last_day = calendar.monthrange(year, month)
        start_date = date(year, month, 1)
        end_date = date(year, month, last_day)
        return start_date, end_date

    def clear_unread(self) -> None:
        self.current_transactions = []
        self.status_bar.setText("Lançamentos não carregados.")

    @reads_screen
    def _on_filter_changed(self) -> None:
        include_years_since(self.year_combo, self.finance_service.oldest_transaction_date())
        start_date, end_date = self._get_current_period()
        raw_tx_type = self.type_combo.currentData()
        tx_type = TransactionType(raw_tx_type) if raw_tx_type is not None else None

        # Obtém resumo consolidado
        summary = self.finance_service.get_period_summary(start_date, end_date)
        self.card_income.update_value(summary.formatted_income)
        self.card_expenses.update_value(summary.formatted_expenses)
        self.card_balance.update_value(
            summary.formatted_balance,
            summary.refunds_note or _period_result_text(summary.net_balance),
        )

        # Obtém lista de transações
        all_txs = self.finance_service.list_transactions(
            start_date=start_date,
            end_date=end_date,
            tx_type=tx_type,
        )
        link_mode = self.link_combo.currentData()
        if link_mode == "unlinked":
            self.current_transactions = [tx for tx in all_txs if not tx.member_id]
        elif link_mode == "linked":
            self.current_transactions = [tx for tx in all_txs if bool(tx.member_id)]
        else:
            self.current_transactions = all_txs
        self._populate_table()
        self._update_link_button_state()

    def _update_link_button_state(self) -> None:
        can_write = SessionContext.has_permission(Permission.FINANCE_WRITE)
        set_action_state(
            self.btn_new_tx,
            can_write,
            "" if can_write else "Seu perfil não tem permissão para registrar lançamentos financeiros.",
        )
        row = self.table.currentRow()
        has_valid_row = 0 <= row < len(self.current_transactions)
        if not can_write:
            link_reason = "Seu perfil não tem permissão para vincular cooperados a lançamentos."
        elif not has_valid_row:
            link_reason = "Selecione um lançamento financeiro na tabela para vincular um cooperado."
        else:
            link_reason = ""
        set_action_state(self.btn_link_member, can_write and has_valid_row, link_reason)
        change_reason = (
            "Seu perfil não tem permissão para alterar lançamentos." if not can_write
            else "" if has_valid_row else "Selecione um lançamento na tabela."
        )
        for button in (self.btn_correct, self.btn_annul):
            set_action_state(button, not change_reason, change_reason)

    def reset_session(self) -> None:
        """Limpa filtros, abas internas, tabela e subpainéis ao encerrar ou trocar sessão."""
        if self._lazy is not None:
            self._lazy.forget()
        if self.tabs is not None and self.tabs.count() > 0:
            self.tabs.setCurrentIndex(0)
        today = date.today()
        for combo in (self.month_combo, self.year_combo, self.type_combo, self.link_combo):
            combo.blockSignals(True)
        try:
            self.month_combo.setCurrentIndex(today.month - 1)
            self.year_combo.setCurrentText(str(today.year))
            self.type_combo.setCurrentIndex(0)
            self.link_combo.setCurrentIndex(0)
        finally:
            for combo in (self.month_combo, self.year_combo, self.type_combo, self.link_combo):
                combo.blockSignals(False)
        self.current_transactions = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.card_income.update_value("R$ 0,00")
        self.card_expenses.update_value("R$ 0,00")
        self.card_balance.update_value("R$ 0,00", "Sem dados carregados")
        self.status_bar.setText("Nenhum lançamento carregado.")
        self._update_link_button_state()
        if self.titles_panel is not None:
            self.titles_panel.reset_session()
        if self.contribution_panel is not None:
            self.contribution_panel.reset_session()
        if self.bank_reconciliation_panel is not None:
            self.bank_reconciliation_panel._entries = []
            self.bank_reconciliation_panel.status_combo.blockSignals(True)
            try:
                self.bank_reconciliation_panel.status_combo.setCurrentIndex(0)
            finally:
                self.bank_reconciliation_panel.status_combo.blockSignals(False)
            self.bank_reconciliation_panel.table.clearSelection()
            self.bank_reconciliation_panel.table.setRowCount(0)
            self.bank_reconciliation_panel._update_buttons()

    @reads_screen
    def refresh(self) -> None:
        """Recarrega a aba à vista; as outras são lidas quando abertas."""
        if self._lazy is None:
            self._on_filter_changed()
        else:
            self._lazy.refresh()

    def _populate_table(self) -> None:
        self.table.setRowCount(0)
        labels = self.member_service.member_labels() if any(tx.member_id for tx in self.current_transactions) else {}
        for row, tx in enumerate(self.current_transactions):
            self.table.insertRow(row)

            mem_display = labels.get(tx.member_id or "") or tx.member_name or "Cooperativa"

            item_date = QTableWidgetItem(tx.formatted_date)
            item_type = QTableWidgetItem(tx.type_label)
            item_desc = QTableWidgetItem(tx.description)
            item_cat = QTableWidgetItem(tx.category_name or NO_CATEGORY_LABEL)
            item_mem = QTableWidgetItem(mem_display)
            item_amt = QTableWidgetItem(tx.formatted_amount)
            item_amt.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            if tx.transaction_type == TransactionType.ENTRADA:
                item_type.setForeground(QColor(palette.income_green))
                item_amt.setForeground(QColor(palette.income_green))
            else:
                item_type.setForeground(QColor(palette.expense_red))
                item_amt.setForeground(QColor(palette.expense_red))

            item_date.setData(Qt.ItemDataRole.UserRole, tx.id)
            self.table.setItem(row, 0, item_date)
            self.table.setItem(row, 1, item_type)
            self.table.setItem(row, 2, item_desc)
            self.table.setItem(row, 3, item_cat)
            self.table.setItem(row, 4, item_mem)
            self.table.setItem(row, 5, item_amt)

        finalize_table_display(self.table)
        n = len(self.current_transactions)
        self.status_bar.setText(
            f"{format_count(n)} {plural(n, 'lançamento encontrado', 'lançamentos encontrados')} no período."
        )

    def open_new_transaction_dialog(self) -> None:
        """Abre modal para registrar receita ou despesa."""
        if not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        try:
            self.finance_service.ensure_default_categories()
        except CooperaDomainError as e:
            QMessageBox.warning(self, domain_error_title(e, "Não foi possível preparar as categorias"), str(e))
            return
        cats = self.finance_service.list_categories()
        members = self.member_service.list_members(include_inactive=False)

        dialog = TransactionDialog(categories=cats, members=members, parent=self)
        while dialog.exec():
            dto = dialog.get_dto()
            if not self._accepts_outflow(dto):
                continue  # reabre com o que foi digitado
            if try_save(self, self.finance_service.record_transaction, dto, refused="Erro ao Registrar"):
                QMessageBox.information(self, "Sucesso", "Lançamento financeiro registrado com sucesso!")
                refresh_after_save(self, self.refresh)
                break

    def _accepts_outflow(self, dto: TransactionCreateDTO) -> bool:
        """Avisa quando a saída deixa o caixa negativo. Quem lança decide (achado 18)."""
        if dto.transaction_type != TransactionType.SAIDA:
            return True
        found: list[NegativeCashDTO | None] = []
        if not try_save(
            self,
            lambda: found.append(
                self.finance_service.negative_cash_after(parse_decimal(dto.amount), dto.transaction_date)
            ),
            refused="Erro ao Registrar",
        ):
            return False
        return accepts_negative_cash(self, found[0], go_on="Registrar Assim Mesmo")

    def _selected_transaction(self) -> TransactionDTO | None:
        row = self.table.currentRow()
        if not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return None
        return self.current_transactions[row] if 0 <= row < len(self.current_transactions) else None

    def correct_selected(self) -> None:
        """Abre o lançamento selecionado para corrigir, com motivo (C7)."""
        tx = self._selected_transaction()
        if tx is None:
            return
        try:
            self.finance_service.ensure_can_correct(tx.id, tx.version)
        except StaleRecordError as e:
            QMessageBox.warning(self, "Erro ao Corrigir", str(e))
            self.refresh()
            return
        except CooperaDomainError as e:
            QMessageBox.information(self, "Corrija na origem", str(e))
            return
        members = [m for m in self.member_service.list_members(include_inactive=True)
                   if m.is_active or m.id == tx.member_id]
        dialog = TransactionDialog(
            categories=self.finance_service.list_categories(), members=members, parent=self, transaction=tx
        )
        while dialog.exec():
            saved = try_save(
                self,
                lambda: self.finance_service.correct_transaction(
                    tx.id, dialog.get_dto(), reason=dialog.reason_input.text(), expected_version=tx.version
                ),
                refused="Erro ao Corrigir",
            )
            if finish_correction(self, saved, self.refresh):
                break

    def annul_selected(self) -> None:
        """Tira do caixa o lançamento selecionado, com motivo (C7)."""
        tx = self._selected_transaction()
        if tx is None:
            return
        try:
            self.finance_service.ensure_can_correct(tx.id, tx.version)
            reason = ask_annul_reason(
                self,
                "Anular Lançamento",
                f"{tx.type_label} de {tx.formatted_amount} em {tx.formatted_date}: {tx.description}.",
            )
            if reason is None:
                return
        except StaleRecordError as e:
            QMessageBox.warning(self, "Erro ao Anular", str(e))
            self.refresh()
            return
        except CooperaDomainError as e:
            QMessageBox.warning(self, domain_error_title(e, "Erro ao Anular"), str(e))
            return
        saved = try_save(
            self, self.finance_service.annul_transaction, tx.id, reason=reason, expected_version=tx.version,
            refused="Erro ao Anular",
        )
        finish_correction(self, saved, self.refresh)

    def open_link_member_dialog(self) -> None:
        """Abre modal para vincular ou desvincular um cooperado do lançamento selecionado."""
        if not SessionContext.has_permission(Permission.FINANCE_WRITE):
            return
        row = self.table.currentRow()
        if not (0 <= row < len(self.current_transactions)):
            QMessageBox.warning(
                self,
                "Nenhum lançamento selecionado",
                "Selecione um lançamento financeiro na tabela para vincular um cooperado.",
            )
            return

        tx = self.current_transactions[row]
        # R18: o cooperado já vinculado entra na lista mesmo inativo; sem ele, salvar apagava o vínculo.
        members = [m for m in self.member_service.list_members(include_inactive=True)
                   if m.is_active or m.id == tx.member_id]

        dialog = LinkTransactionMemberDialog(
            self.finance_service,
            tx,
            members,
            parent=self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            QMessageBox.information(self, "Sucesso", "Vínculo de cooperado atualizado com sucesso!")
            self.refresh()
        elif dialog.outdated:
            self.refresh()
