# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo da Conta Operacional Individual do Cooperado (I2.3 — F07 / CND05)."""

from __future__ import annotations

from datetime import date
from html import escape

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
)

from coopera.application import code_labels
from coopera.application.dtos import MemberAccountStatementDTO, MemberDTO
from coopera.application.member_account_service import MemberAccountService
from coopera.application.session_context import SessionContext
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import ContributionPolicyState, Permission, TitleStatus, TitleType
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.components.screen_feedback import reads_screen
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import (
    format_currency,
    format_date,
    format_member_display,
    format_quantity,
)

_TIP = (
    "Dica: o Extrato Individual em PDF (menu Relatórios) traz colheitas, lançamentos do caixa, entregas, "
    "títulos, contribuições e fixações de preço."
)


class MemberAccountDialog(QDialog):
    """Exibe a posição operacional individual conciliada do cooperado."""

    def __init__(
        self,
        member_account_service: MemberAccountService,
        member: MemberDTO,
        parent=None,
    ):
        super().__init__(parent)
        self.member_account_service = member_account_service
        self.member = member
        self.statement: MemberAccountStatementDTO | None = None
        self.setWindowTitle(
            f"Conta Operacional Individual — {format_member_display(member.name, member.internal_code)}"
        )
        self._init_ui()
        self.refresh()

    def _init_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setSpacing(10)

        # Linha 1: Identificação do cooperado (sempre íntegra, sem truncar CPF)
        title = QLabel(
            f"<b>{escape(format_member_display(self.member.name, self.member.internal_code))}</b>"
            f" — CPF: {escape(self.member.formatted_cpf or '-')}"
        )
        title.setStyleSheet(f"font-size: 14px; color: {palette.text_primary};")
        layout.addWidget(title)

        custody_hint = QLabel(
            "Entregas Aceitas mostra tudo o que o cooperado entregou, mesmo o que já foi liberado para venda; "
            "o que segue guardado está em Recebimentos, na Posição em custódia. Os cartões abaixo mostram o saldo financeiro a pagar ou a receber."
        )
        custody_hint.setWordWrap(True)
        custody_hint.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        layout.addWidget(custody_hint)

        # Linha 2: Filtro opcional de período e privacidade
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)

        self.use_period_check = QCheckBox("Filtrar período:")
        self.use_period_check.setAccessibleName("Ativar filtro de período na conta individual")
        self.use_period_check.toggled.connect(self._on_period_toggle)
        top_bar.addWidget(self.use_period_check)

        today = QDate.currentDate()
        self.start_date = DateField(QDate(today.year(), 1, 1))
        self.start_date.setEnabled(False)
        self.start_date.setAccessibleName("Data inicial da conta individual")
        top_bar.addWidget(self.start_date)

        self.end_date = DateField(today)
        self.end_date.setEnabled(False)
        self.end_date.setAccessibleName("Data final da conta individual")
        top_bar.addWidget(self.end_date)

        self.include_private_check = QCheckBox("Incluir particulares")
        self.include_private_check.setChecked(False)
        self.include_private_check.setAccessibleName("Incluir vendas particulares na conta individual")
        self.include_private_check.stateChanged.connect(self.refresh)
        top_bar.addWidget(self.include_private_check)
        self.include_private_check.setVisible(SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ))

        top_bar.addStretch(1)

        self.btn_apply = QPushButton("Atualizar")
        self.btn_apply.setObjectName("secondaryBtn")
        self.btn_apply.clicked.connect(self.refresh)
        top_bar.addWidget(self.btn_apply)
        layout.addLayout(top_bar)

        # 4 Cards executivos reconciliados ao centavo
        cards = QGridLayout()
        cards.setSpacing(10)

        self.card_pay_open = StatCard(
            title="A Pagar Aberto",
            value="R$ 0,00",
            subtitle="Ao cooperado",
            icon="finance",
            variant="success",
        )
        self.card_rec_open = StatCard(
            title="A Receber Aberto",
            value="R$ 0,00",
            subtitle="Do cooperado",
            icon="costs",
            variant="danger",
        )
        self.card_contrib = StatCard(
            title="Contribuições",
            value="R$ 0,00",
            subtitle="Já apuradas",
            icon="economic",
            variant="default",
        )
        self.card_net = StatCard(
            title="Saldo Líquido",
            value="R$ 0,00",
            subtitle="A Pagar - A Receber",
            icon="finance",
            variant="default",
        )

        cards.addWidget(self.card_pay_open, 0, 0)
        cards.addWidget(self.card_rec_open, 0, 1)
        cards.addWidget(self.card_contrib, 0, 2)
        cards.addWidget(self.card_net, 0, 3)
        for col in range(4):
            cards.setColumnStretch(col, 1)
        layout.addLayout(cards)

        # Abas de detalhamento
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Abas da conta operacional individual")

        # Aba 1: Títulos
        self.titles_table = self._make_table(
            ["Vencimento", "Tipo", "Descrição", "Original (R$)", "Baixado (R$)", "Em Aberto (R$)", "Situação"],
            {0: 92, 1: 86, 2: 200, 3: 102, 4: 102, 5: 102, 6: 115},
            fit_cols=(0, 1, 3, 4, 5, 6),
            stretch_col=2,
            accessible_name="Tabela de títulos do cooperado",
        )
        self.tabs.addTab(self.titles_table, "Títulos e Obrigações")

        # Aba 2: Contribuições
        self.contrib_table = self._make_table(
            ["Data", "Modalidade", "Base (R$)", "Regra Aplicada", "Valor (R$)", "Situação"],
            {0: 92, 1: 185, 2: 105, 3: 155, 4: 105, 5: 110},
            fit_cols=(0, 2, 4, 5),
            stretch_col=1,
            accessible_name="Tabela de contribuições do cooperado",
        )
        self.tabs.addTab(self.contrib_table, "Contribuições")

        # Aba 3: Operações Comerciais
        self.ops_table = self._make_table(
            ["Data", "Modalidade", "Comprador", "Produto", "Quantidade", "Valor Bruto (R$)"],
            {0: 92, 1: 185, 2: 155, 3: 135, 4: 105, 5: 115},
            fit_cols=(0, 4, 5),
            stretch_col=2,
            accessible_name="Tabela de operações comerciais do cooperado",
        )
        self.tabs.addTab(self.ops_table, "Operações Comerciais")

        # Aba 4: Entregas em Custódia
        self.custody_table = self._make_table(
            ["Data", "Produto", "Origem / Comunidade", "Quantidade Aceita"],
            {0: 96, 1: 185, 2: 260, 3: 130},
            fit_cols=(0, 3),
            stretch_col=2,
            accessible_name="Tabela de entregas em custódia do cooperado",
        )
        self.tabs.addTab(self.custody_table, "Entregas Aceitas")

        # Aba 5: Fixações de Preço (A05 etapa 1, Inc 125)
        self.fixations_table = self._make_table(
            ["Data", "Produto", "Quantidade", "Preço Unitário (R$)", "Valor (R$)", "Situação"],
            {0: 92, 1: 185, 2: 110, 3: 120, 4: 110, 5: 105},
            fit_cols=(0, 2, 3, 4, 5),
            stretch_col=1,
            accessible_name="Tabela de fixações de preço do cooperado",
        )
        self.tabs.addTab(self.fixations_table, "Fixações de Preço")

        layout.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        self.lbl_note = QLabel(_TIP)
        self.lbl_note.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_note.setWordWrap(True)
        self.lbl_note.setStyleSheet(f"color: {palette.text_secondary}; font-size: 12px;")
        footer.addWidget(self.lbl_note, 1)

        self.btn_close = QPushButton("Fechar")
        self.btn_close.setObjectName("primaryBtn")
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)

        make_dialog_scrollable(
            self,
            layout,
            footer,
            preferred_width=900,
            preferred_height=600,
            min_width=560,
            min_height=360,
            body_margins=(16, 14, 16, 10),
            footer_margins=(16, 10, 16, 14),
        )

    @staticmethod
    def _make_table(
        headers: list[str],
        widths: dict[int, int],
        *,
        fit_cols: tuple[int, ...],
        stretch_col: int,
        accessible_name: str,
    ) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setTabKeyNavigation(False)
        tbl.setAccessibleName(accessible_name)
        tbl.setHorizontalHeaderLabels(headers)
        configure_responsive_table(tbl, widths, fit_content_cols=fit_cols, stretch_col=stretch_col)
        tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        tbl.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.verticalHeader().setVisible(False)
        return tbl

    def _on_period_toggle(self, checked: bool) -> None:
        self.start_date.setEnabled(checked)
        self.end_date.setEnabled(checked)
        self.refresh()

    @reads_screen
    def refresh(self) -> None:
        s_date: date | None = None
        e_date: date | None = None
        if self.use_period_check.isChecked():
            if not dates_are_valid(self, self.start_date, self.end_date):
                return
            sq = self.start_date.date()
            eq = self.end_date.date()
            s_date = date(sq.year(), sq.month(), sq.day())
            e_date = date(eq.year(), eq.month(), eq.day())
        try:
            st = self.member_account_service.get_member_account_statement(
                self.member.id,
                start_date=s_date,
                end_date=e_date,
                include_private=self.include_private_check.isChecked()
                and SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ),
            )
            self.statement = st
        except CooperaDomainError as exc:
            QMessageBox.warning(self, domain_error_title(exc), str(exc))
            return

        self.card_pay_open.update_value(format_currency(st.total_payable_open))
        self.card_rec_open.update_value(format_currency(st.total_receivable_open))
        self.card_contrib.update_value(format_currency(st.total_contributions_assessed))
        self.card_net.update_value(format_currency(st.net_payable_balance))
        self.lbl_note.setText(
            f"Cancelado depois de {format_date(e_date)}, e por isso fora da soma: {'; '.join(st.later_cancellations)}."
            if st.later_cancellations else _TIP
        )

        # 1. Títulos
        all_titles = sorted(
            [*st.payable_titles, *st.receivable_titles],
            key=lambda t: (t.due_date, t.installment_number),
        )
        self.titles_table.setRowCount(len(all_titles))
        for row, t in enumerate(all_titles):
            self.titles_table.setItem(row, 0, QTableWidgetItem(t.due_date.strftime("%d/%m/%Y")))
            type_item = QTableWidgetItem(code_labels.label(code_labels.TITLE_TYPE_LABELS, t.title_type))
            type_item.setForeground(
                QColor(palette.income_green if t.title_type == TitleType.PAYABLE else palette.expense_red)
            )
            self.titles_table.setItem(row, 1, type_item)
            self.titles_table.setItem(row, 2, QTableWidgetItem(t.description))
            for col, val in ((3, t.original_amount), (4, t.settled_amount), (5, t.remaining_amount)):
                it = QTableWidgetItem(format_currency(val))
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.titles_table.setItem(row, col, it)
            st_item = QTableWidgetItem(code_labels.label(code_labels.TITLE_STATUS_LABELS, t.status))
            if t.status == TitleStatus.SETTLED:
                st_item.setForeground(QColor(palette.income_green))
            self.titles_table.setItem(row, 6, st_item)
        finalize_table_display(self.titles_table)

        # 2. Contribuições
        self.contrib_table.setRowCount(len(st.contributions))
        for row, a in enumerate(st.contributions):
            self.contrib_table.setItem(row, 0, QTableWidgetItem(a.operation_date.strftime("%d/%m/%Y")))
            self.contrib_table.setItem(
                row, 1, QTableWidgetItem(code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, a.modality))
            )
            base_it = QTableWidgetItem(format_currency(a.base_amount))
            base_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.contrib_table.setItem(row, 2, base_it)
            if a.policy_state == ContributionPolicyState.UNCONFIGURED:
                rule_s = "Não configurada"
            elif a.policy_state == ContributionPolicyState.EXEMPT_ZERO:
                rule_s = "Isenta (0,00%)"
            else:
                rate_s = f"{a.applied_rate_percent:.2f}%".replace(".", ",") if a.applied_rate_percent is not None else "-"
                rule_s = f"{rate_s} ({a.policy_name or 'Política'})"
            self.contrib_table.setItem(row, 3, QTableWidgetItem(rule_s))
            val_it = QTableWidgetItem(format_currency(a.computed_amount))
            val_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.contrib_table.setItem(row, 4, val_it)
            self.contrib_table.setItem(
                row, 5, QTableWidgetItem(code_labels.label(code_labels.CONTRIBUTION_STATUS_LABELS, a.status))
            )
        finalize_table_display(self.contrib_table)

        # 3. Operações Comerciais
        self.ops_table.setRowCount(len(st.commercial_operations))
        for row, op in enumerate(st.commercial_operations):
            self.ops_table.setItem(row, 0, QTableWidgetItem(op.operation_date.strftime("%d/%m/%Y")))
            self.ops_table.setItem(
                row, 1, QTableWidgetItem(code_labels.label(code_labels.COMMERCIAL_MODALITY_LABELS, op.modality))
            )
            self.ops_table.setItem(row, 2, QTableWidgetItem(op.buyer_name))
            self.ops_table.setItem(row, 3, QTableWidgetItem(op.product_name))
            qty_it = QTableWidgetItem(format_quantity(op.quantity, op.unit))
            qty_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.ops_table.setItem(row, 4, qty_it)
            val_it = QTableWidgetItem(format_currency(op.gross_amount))
            val_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.ops_table.setItem(row, 5, val_it)
        finalize_table_display(self.ops_table)

        # 4. Entregas em Custódia
        self.custody_table.setRowCount(len(st.custody_deliveries))
        for row, c in enumerate(st.custody_deliveries):
            self.custody_table.setItem(row, 0, QTableWidgetItem(c.occurred_on.strftime("%d/%m/%Y")))
            self.custody_table.setItem(row, 1, QTableWidgetItem(c.product_name))
            self.custody_table.setItem(row, 2, QTableWidgetItem(c.origin_description or "-"))
            qty_it = QTableWidgetItem(format_quantity(c.accepted_quantity, c.unit))
            qty_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.custody_table.setItem(row, 3, qty_it)
        finalize_table_display(self.custody_table)

        # 5. Fixações de Preço
        self.fixations_table.setRowCount(len(st.price_fixations))
        for row, f in enumerate(st.price_fixations):
            self.fixations_table.setItem(row, 0, QTableWidgetItem(f.fixation_date.strftime("%d/%m/%Y")))
            self.fixations_table.setItem(row, 1, QTableWidgetItem(f.product_name))
            for col, text in (
                (2, format_quantity(f.fixed_quantity, f.unit)),
                (3, format_currency(f.unit_price)),
                (4, format_currency(f.gross_amount)),
            ):
                it = QTableWidgetItem(text)
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.fixations_table.setItem(row, col, it)
            self.fixations_table.setItem(
                row, 5, QTableWidgetItem(code_labels.label(code_labels.PRICE_FIXATION_STATUS_LABELS, f.status))
            )
        finalize_table_display(self.fixations_table)
