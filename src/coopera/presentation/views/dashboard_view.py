# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Visão principal de Dashboard com indicadores e resumos reais."""

import logging
from decimal import Decimal

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.dashboard_service import DashboardService
from coopera.application.dtos import ActionableAlertDTO, DashboardMetricsDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.empty_state import EmptyState
from coopera.presentation.components.responsive_layout import (
    keep_rows_visible,
    scrollable_page_layout,
)
from coopera.presentation.components.screen_feedback import reads_screen
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency, format_date, format_member_display, plural

logger = logging.getLogger(__name__)


class DashboardView(QWidget):
    """Painel de controle com métricas reais agregadas do banco de dados SQLite."""

    action_new_member = Signal()
    action_new_transaction = Signal()
    action_quick_backup = Signal()
    action_navigate_target = Signal(str, int)

    def __init__(self, dashboard_service: DashboardService, parent=None):
        super().__init__(parent)
        self.dashboard_service = dashboard_service
        self._init_ui()

    def _init_ui(self) -> None:
        main_layout = scrollable_page_layout(self)
        main_layout.setContentsMargins(16, 14, 16, 16)
        main_layout.setSpacing(14)

        # Barra Superior de Ações Rápidas
        top_bar = QHBoxLayout()
        quick_title = QLabel("Indicadores do Mês Atual")
        quick_title.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.primary_dark};")
        top_bar.addWidget(quick_title)
        top_bar.addStretch()

        self.btn_quick_member = QPushButton("+ Novo Cooperado")
        self.btn_quick_member.setObjectName("primaryBtn")
        self.btn_quick_member.setAccessibleName("Atalho para cadastrar novo cooperado")
        self.btn_quick_member.clicked.connect(self.action_new_member.emit)

        self.btn_quick_tx = QPushButton("+ Novo Lançamento")
        self.btn_quick_tx.setObjectName("secondaryBtn")
        self.btn_quick_tx.setAccessibleName("Atalho para registrar novo lançamento financeiro")
        self.btn_quick_tx.clicked.connect(self.action_new_transaction.emit)

        top_bar.addWidget(self.btn_quick_member)
        top_bar.addWidget(self.btn_quick_tx)
        main_layout.addLayout(top_bar)

        # Grade de Cartões de Indicadores
        grid = QGridLayout()
        grid.setSpacing(12)

        self.card_members = StatCard(
            title="Cooperados Ativos",
            value="0",
            subtitle="0 no cadastro geral",
            icon="members",
            variant="default",
        )
        self.card_income = StatCard(
            title="Entradas do Mês",
            value="R$ 0,00",
            subtitle="Receitas registradas",
            icon="economic",
            variant="success",
        )
        self.card_expense = StatCard(
            title="Saídas do Mês",
            value="R$ 0,00",
            subtitle="Despesas operacionais",
            icon="costs",
            variant="danger",
        )
        self.card_balance = StatCard(
            title="Saldo do Mês",
            value="R$ 0,00",
            subtitle="Resultado líquido do mês",
            icon="finance",
            variant="default",
        )

        grid.addWidget(self.card_members, 0, 0)
        grid.addWidget(self.card_income, 0, 1)
        grid.addWidget(self.card_expense, 0, 2)
        grid.addWidget(self.card_balance, 0, 3)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        main_layout.addLayout(grid)

        # Painel discreto de Alertas Operacionais (visível somente quando há estoque baixo ou recebíveis em aberto)
        self.alerts_box = QFrame()
        self.alerts_box.setObjectName("dashboardAlertsBox")
        self.alerts_box.setStyleSheet(
            "QFrame#dashboardAlertsBox { background-color: #FEF3C7; border: 1px solid #F59E0B; "
            "border-left: 4px solid #D97706; border-radius: 6px; padding: 8px 10px; }"
        )
        alerts_outer = QVBoxLayout(self.alerts_box)
        alerts_outer.setContentsMargins(6, 2, 6, 2)
        alerts_outer.setSpacing(6)

        alerts_top = QHBoxLayout()
        alerts_top.setSpacing(10)
        self.alerts_label = QLabel("")
        self.alerts_label.setWordWrap(True)
        self.alerts_label.setStyleSheet(
            "font-size: 12px; color: #92400E; font-weight: 500; background: transparent; border: none;"
        )
        alerts_top.addWidget(self.alerts_label, 1)

        self.btn_quick_backup = QPushButton("Backup Rápido")
        self.btn_quick_backup.setObjectName("secondaryBtn")
        self.btn_quick_backup.setAccessibleName("Criar backup rápido agora")
        self.btn_quick_backup.setVisible(False)
        self.btn_quick_backup.clicked.connect(self.action_quick_backup.emit)
        alerts_top.addWidget(self.btn_quick_backup, 0, Qt.AlignmentFlag.AlignVCenter)
        alerts_outer.addLayout(alerts_top)

        # Botões acionáveis de drill-down (F31/F32)
        self.drilldown_bar = QHBoxLayout()
        self.drilldown_bar.setSpacing(6)
        self._drilldown_buttons: list[QPushButton] = []
        self.drilldown_bar.addStretch(1)
        alerts_outer.addLayout(self.drilldown_bar)

        self.alerts_box.setVisible(False)
        main_layout.addWidget(self.alerts_box)

        # Seção de Tabelas Resumidas
        tables_layout = QHBoxLayout()
        tables_layout.setSpacing(14)

        # Tabela 1: Lançamentos Recentes (exibida apenas com permissão financeira)
        self.tx_section = QWidget()
        tx_box = QVBoxLayout(self.tx_section)
        tx_box.setContentsMargins(0, 0, 0, 0)
        tx_label = QLabel("Últimas Movimentações Financeiras")
        tx_label.setStyleSheet(f"font-size: 14px; font-weight: 600; color: {palette.text_primary};")
        tx_box.addWidget(tx_label)

        self.tx_table = QTableWidget(0, 4)
        self.tx_table.setTabKeyNavigation(False)
        self.tx_table.setAccessibleName("Tabela de movimentações financeiras recentes")
        self.tx_table.setHorizontalHeaderLabels(["Data", "Tipo", "Descrição", "Valor"])
        configure_responsive_table(
            self.tx_table,
            {0: 80, 1: 54, 2: 96, 3: 110},
            fit_content_cols=(0, 1, 3),
            stretch_col=2,
        )
        self.tx_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tx_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tx_table.verticalHeader().setVisible(False)
        keep_rows_visible(self.tx_table, 4)
        tx_box.addWidget(self.tx_table, 1)

        self.tx_empty_state = EmptyState(
            title="Nenhuma movimentação registrada ainda",
            description=(
                "Registre a primeira entrada ou saída financeira para acompanhar o caixa da cooperativa."
            ),
            action_label="+ Novo Lançamento",
            parent=self.tx_section,
        )
        self.tx_empty_state.action_triggered.connect(self.action_new_transaction.emit)
        self.tx_empty_state.setVisible(False)
        tx_box.addWidget(self.tx_empty_state, 1)
        tables_layout.addWidget(self.tx_section, 11)

        # Tabela 2: Cooperados Recentes
        mem_box = QVBoxLayout()
        mem_label = QLabel("Cooperados Recentes")
        mem_label.setStyleSheet(f"font-size: 14px; font-weight: 600; color: {palette.text_primary};")
        mem_box.addWidget(mem_label)

        self.mem_table = QTableWidget(0, 3)
        self.mem_table.setTabKeyNavigation(False)
        self.mem_table.setAccessibleName("Tabela de cooperados recentes")
        self.mem_table.setHorizontalHeaderLabels(["Nome", "Comunidade", "Situação"])
        configure_responsive_table(
            self.mem_table,
            {0: 125, 1: 95, 2: 68},
            fit_content_cols=(2,),
            stretch_col=0,
        )
        self.mem_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.mem_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.mem_table.verticalHeader().setVisible(False)
        keep_rows_visible(self.mem_table, 4)
        mem_box.addWidget(self.mem_table, 1)

        self.mem_empty_state = EmptyState(
            title="Nenhum cooperado cadastrado ainda",
            description=(
                "Cadastre o primeiro cooperado para iniciar o acompanhamento produtivo e financeiro."
            ),
            action_label="+ Novo Cooperado",
            parent=self,
        )
        self.mem_empty_state.action_triggered.connect(self.action_new_member.emit)
        self.mem_empty_state.setVisible(False)
        mem_box.addWidget(self.mem_empty_state, 1)
        tables_layout.addLayout(mem_box, 9)

        main_layout.addLayout(tables_layout)

    def reset_session(self) -> None:
        """Limpa cartões, tabelas e alertas do painel ao encerrar ou trocar sessão."""
        self.card_members.update_value("0", "0 cooperados cadastrados")
        self.card_income.update_value("R$ 0,00")
        self.card_expense.update_value("R$ 0,00")
        self.card_balance.update_value("R$ 0,00")
        self.tx_table.clearSelection()
        self.tx_table.setRowCount(0)
        self.tx_table.setVisible(True)
        self.tx_empty_state.setVisible(False)
        self.mem_table.clearSelection()
        self.mem_table.setRowCount(0)
        self.mem_table.setVisible(True)
        self.mem_empty_state.setVisible(False)
        self.alerts_label.setText("")
        self.alerts_box.setVisible(False)
        self.btn_quick_backup.setVisible(False)
        for btn in self._drilldown_buttons:
            btn.setParent(None)
            btn.deleteLater()
        self._drilldown_buttons.clear()

    def clear_unread(self) -> None:
        """Sem leitura: nenhum alerta antigo, atalho ou "ainda não há registros" fica na tela."""
        self.alerts_label.setText("")
        self.alerts_box.setVisible(False)
        self.btn_quick_backup.setVisible(False)
        self.tx_empty_state.setVisible(False)
        self.mem_empty_state.setVisible(False)
        for btn in self._drilldown_buttons:
            btn.setVisible(False)

    @reads_screen
    def refresh(self) -> None:
        """Recarrega os indicadores reais a partir do banco de dados."""
        metrics: DashboardMetricsDTO = self.dashboard_service.get_metrics()
        can_read_finance = SessionContext.has_permission(Permission.FINANCE_READ)
        set_action_state(
            self.btn_quick_member,
            SessionContext.has_permission(Permission.MEMBER_WRITE),
            "Seu perfil de acesso não permite cadastrar cooperados.",
        )
        set_action_state(
            self.btn_quick_tx,
            SessionContext.has_permission(Permission.FINANCE_WRITE),
            "Seu perfil de acesso não permite registrar lançamentos financeiros.",
        )
        self.btn_quick_tx.setVisible(can_read_finance)

        # Exibe cartões e movimentações financeiras apenas para perfis com FINANCE_READ
        self.card_income.setVisible(can_read_finance)
        self.card_expense.setVisible(can_read_finance)
        self.card_balance.setVisible(can_read_finance)
        self.tx_section.setVisible(can_read_finance)

        # Atualiza cartões
        total_m = metrics.total_members_count
        self.card_members.update_value(
            str(metrics.active_members_count),
            f"{total_m} {plural(total_m, 'cooperado cadastrado', 'cooperados cadastrados')}",
        )
        if can_read_finance:
            self.card_income.update_value(metrics.formatted_month_income)
            self.card_expense.update_value(metrics.formatted_month_expenses)
            self.card_balance.update_value(
                metrics.formatted_month_balance, metrics.current_month_refunds_note or "Resultado líquido do mês"
            )

        # Atualiza painel de alertas operacionais (estoque baixo e contas a receber)
        alert_lines: list[str] = []
        if metrics.low_stock_alerts:
            n_low = len(metrics.low_stock_alerts)
            prod_noun = plural(
                n_low, "produto com pouco ou nada para vender", "produtos com pouco ou nada para vender"
            )
            preview = "; ".join(
                f"{a.product_name}: {a.formatted_balance}" for a in metrics.low_stock_alerts[:3]
            )
            extra = f" e mais {n_low - 3}" if n_low > 3 else ""
            alert_lines.append(f"Estoque baixo: {n_low} {prod_noun} ({preview}{extra}).")

        if metrics.unverified_receivables_count:
            alert_lines.append(
                f"Vendas com saldo a conferir fora do total a receber: {metrics.unverified_receivables_count}."
            )
        if metrics.receivable_alerts:
            n_open = len(metrics.receivable_alerts)
            sale_noun = plural(n_open, "venda em aberto", "vendas em aberto")
            total_str = format_currency(metrics.total_receivable_amount)
            if metrics.overdue_receivables_count > 0:
                n_over = metrics.overdue_receivables_count
                over_str = f" ({n_over} em atraso há mais de 30 dias)"
            else:
                over_str = ""
            alert_lines.append(
                f"Contas a receber: {n_open} {sale_noun} totalizando {total_str}{over_str}."
            )

        has_operational_data = (
            metrics.total_members_count > 0
            or bool(metrics.recent_transactions)
            or metrics.current_month_sales > Decimal("0.00")
            or bool(metrics.receivable_alerts)
        )
        show_backup_alert = (
            metrics.backup_health is not None
            and metrics.backup_health.is_stale
            and has_operational_data
        )
        if show_backup_alert:
            if not metrics.backup_health.has_backup:
                missing = (
                    "nenhuma cópia reconhecida dos dados atuais deste computador"
                    if metrics.backup_health.other_copies_count
                    else "nenhuma cópia de segurança válida encontrada"
                )
                backup_line = (
                    f"Backup: {missing}. "
                    "Acesse Cópias de Segurança para proteger os dados."
                )
            else:
                d = metrics.backup_health.days_since_last_backup or 0
                day_noun = plural(d, "dia", "dias")
                last_str = (
                    format_date(metrics.backup_health.last_backup_date)
                    if metrics.backup_health.last_backup_date
                    else "data desconhecida"
                )
                backup_line = (
                    f"Backup: última cópia há {d} {day_noun} (em {last_str}). "
                    "Acesse Cópias de Segurança para atualizar."
                )
            # J8-09: prioriza o aviso de backup entre as linhas visíveis sempre que o botão 'Backup Rápido' aparecer.
            alert_lines.insert(0, backup_line)

        # Alertas acionáveis com drill-down (F31/F32)
        actionable_fn = getattr(self.dashboard_service, "get_actionable_alerts", None)
        actionable_alerts: list[ActionableAlertDTO] = []
        if callable(actionable_fn):
            try:
                actionable_alerts = actionable_fn()
            except Exception:
                logger.exception("Falha ao verificar os alertas do Painel.")
                alert_lines.insert(0, "Não foi possível verificar os alertas. Pode haver aviso que não aparece aqui.")
        for al in actionable_alerts:
            alert_lines.append(al.message)

        # Recria botões compactos de drill-down (máx. 4, cabendo em 980x620)
        for btn in self._drilldown_buttons:
            self.drilldown_bar.removeWidget(btn)
            btn.deleteLater()
        self._drilldown_buttons.clear()
        for al in actionable_alerts[:4]:
            btn = QPushButton(al.action_label)
            btn.setObjectName("secondaryBtn")
            btn.setAccessibleName(f"{al.action_label}: {al.message}")
            btn.clicked.connect(
                lambda _checked=False, v=al.target_view, t=al.target_tab: self.action_navigate_target.emit(v, t)
            )
            self.drilldown_bar.insertWidget(len(self._drilldown_buttons), btn)
            self._drilldown_buttons.append(btn)

        # Compacta mensagens quando houver > 2 alertas para preservar espaço das tabelas em 980x620
        if len(alert_lines) > 2:
            extra = len(alert_lines) - 2
            extra_noun = plural(extra, "alerta adicional", "alertas adicionais")
            display_lines = alert_lines[:2] + [
                f"+ {extra} {extra_noun} (passe o mouse para ver todos ou use os atalhos abaixo)."
            ]
        else:
            display_lines = alert_lines

        self.alerts_label.setText("\n".join(display_lines))
        self.alerts_label.setToolTip("\n".join(alert_lines))
        self.btn_quick_backup.setVisible(
            show_backup_alert and SessionContext.has_permission(Permission.BACKUP_CREATE)
        )
        self.alerts_box.setVisible(bool(alert_lines))

        # Atualiza tabela de movimentações
        self.tx_table.setRowCount(0)
        for tx in metrics.recent_transactions:
            row = self.tx_table.rowCount()
            self.tx_table.insertRow(row)

            item_date = QTableWidgetItem(tx.formatted_date)
            item_type = QTableWidgetItem(tx.type_label)
            item_desc = QTableWidgetItem(tx.description)
            item_amt = QTableWidgetItem(tx.formatted_amount)

            # Estilização visual para entradas vs saídas
            if tx.transaction_type.value == "ENTRADA":
                item_type.setForeground(QColor(palette.income_green))
                item_amt.setForeground(QColor(palette.income_green))
            else:
                item_type.setForeground(QColor(palette.expense_red))
                item_amt.setForeground(QColor(palette.expense_red))

            item_amt.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tx_table.setItem(row, 0, item_date)
            self.tx_table.setItem(row, 1, item_type)
            self.tx_table.setItem(row, 2, item_desc)
            self.tx_table.setItem(row, 3, item_amt)
        finalize_table_display(self.tx_table)
        has_tx = bool(metrics.recent_transactions)
        can_write_finance = SessionContext.has_permission(Permission.FINANCE_WRITE)
        self.tx_table.setVisible(has_tx)
        self.tx_empty_state.setVisible(can_read_finance and not has_tx)
        if can_write_finance:
            self.tx_empty_state.description_label.setText(
                "Registre a primeira entrada ou saída financeira para acompanhar o caixa da cooperativa."
            )
        else:
            self.tx_empty_state.description_label.setText(
                "Quando houver lançamentos financeiros cadastrados, eles aparecerão aqui."
            )
        if self.tx_empty_state.action_button is not None:
            self.tx_empty_state.action_button.setVisible(can_write_finance)

        # Atualiza tabela de cooperados recentes (diferenciando homônimos — E4-16)
        self.mem_table.setRowCount(0)
        name_counts: dict[str, int] = {}
        for mem in metrics.recent_members:
            key = (mem.name or "").strip().lower()
            name_counts[key] = name_counts.get(key, 0) + 1

        for mem in metrics.recent_members:
            row = self.mem_table.rowCount()
            self.mem_table.insertRow(row)

            display_name = format_member_display(
                mem.name,
                mem.internal_code,
                mem.cpf,
                mem.community,
                is_homonym=name_counts.get((mem.name or "").strip().lower(), 0) > 1,
            )
            item_name = QTableWidgetItem(display_name)
            item_comm = QTableWidgetItem(mem.community or "-")
            item_status = QTableWidgetItem(mem.status_label)

            if mem.is_active:
                item_status.setForeground(QColor(palette.income_green))
            else:
                item_status.setForeground(QColor(palette.text_muted))

            self.mem_table.setItem(row, 0, item_name)
            self.mem_table.setItem(row, 1, item_comm)
            self.mem_table.setItem(row, 2, item_status)
        finalize_table_display(self.mem_table)
        has_mem = bool(metrics.recent_members)
        can_write_member = SessionContext.has_permission(Permission.MEMBER_WRITE)
        self.mem_table.setVisible(has_mem)
        self.mem_empty_state.setVisible(not has_mem)
        if can_write_member:
            self.mem_empty_state.description_label.setText(
                "Cadastre o primeiro cooperado para iniciar o acompanhamento produtivo e financeiro."
            )
        else:
            self.mem_empty_state.description_label.setText(
                "Quando houver cooperados cadastrados, os mais recentes aparecerão aqui."
            )
        if self.mem_empty_state.action_button is not None:
            self.mem_empty_state.action_button.setVisible(can_write_member)

    def focus_initial_control(self) -> bool:
        """Direciona foco inicial para uma ação útil do painel (nunca para Sair — V-06)."""
        for widget in (
            self.btn_quick_member,
            self.btn_quick_tx,
            self.mem_table,
            self.tx_table,
        ):
            if widget.isVisible() and widget.isEnabled():
                widget.setFocus()
                return True
        return False
