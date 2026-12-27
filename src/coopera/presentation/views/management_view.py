# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Espaço gerencial com período, gráfico, comparação e registros de origem."""

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.dtos import cash_type_label
from coopera.application.management_service import ManagementService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import Permission
from coopera.presentation.components.cash_chart import CashChart
from coopera.presentation.components.date_field import DateField, dates_are_valid
from coopera.presentation.components.export_paths import default_export_path
from coopera.presentation.components.screen_feedback import file_reason, reads_screen
from coopera.presentation.components.table_utils import configure_responsive_table
from coopera.presentation.components.wrapping_bar import WrappingBar
from coopera.utils.formatting import format_count, format_currency, format_month, plural
from coopera.utils.validators import fold_search_text


def fill_table(table: QTableWidget, rows: list[list[str]]) -> None:
    table.setSortingEnabled(False)
    table.setRowCount(len(rows))
    for index, row in enumerate(rows):
        for column, text in enumerate(row):
            cell = QTableWidgetItem(text)
            cell.setToolTip(text)
            table.setItem(index, column, cell)


def make_table(name: str, headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.verticalHeader().setVisible(False)
    table.setAccessibleName(name)
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setMinimumHeight(170)
    configure_responsive_table(table, dict.fromkeys(range(len(headers)), 120), stretch_col=0)
    return table

_DETAIL_TITLE = "Lançamentos de origem"


class ManagementView(QWidget):
    def __init__(self, service: ManagementService, parent=None):
        super().__init__(parent)
        self.service = service
        self.report = None
        self.selected_month = ""
        self.page = 0
        self.filtered = []
        layout = QVBoxLayout(self)
        controls = WrappingBar()
        controls.setSpacing(8)
        today = QDate.currentDate()
        self.start = DateField(QDate(today.year(), 1, 1))
        self.end = DateField(today)
        self.start.dateChanged.connect(self._period_changed)
        self.end.dateChanged.connect(self._period_changed)
        for label, field in (("Início do período", self.start), ("Fim do período", self.end)):
            field.setAccessibleName(label)
            field.setDateRange(QDate(1900, 1, 1), QDate(9998, 12, 31))
            controls.addWidget(QLabel(label))
            controls.addWidget(field)
        self.apply = QPushButton("Atualizar análise")
        self.apply.clicked.connect(self.refresh)
        self.export_button = QPushButton("Exportar análise")
        self.export_button.clicked.connect(self._export)
        controls.addWidget(self.apply)
        controls.addWidget(self.export_button)
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAccessibleName("Estado e período da análise")
        layout.addWidget(self.status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        content = QVBoxLayout(body)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setAccessibleName("Indicadores gerenciais do período")
        content.addWidget(self.summary)
        self.chart = CashChart()
        self.chart.month_selected.connect(self._select_month)
        content.addWidget(self.chart)
        self.months = make_table(
            "Dados do gráfico e comparação mensal", ["Mês", "Entradas", "Saídas", "Estornos", "Fluxo líquido"]
        )
        self.months.cellClicked.connect(
            lambda row, column: (
                self._select_month(self.report.months[row].month) if self.report else None
            )
        )
        content.addWidget(self.months)
        self.ranking = make_table(
            "Composição das despesas e vendas", ["Análise", "Categoria ou produto", "Valor"]
        )
        content.addWidget(self.ranking)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setAccessibleName("Pesquisar lançamentos da análise")
        self.search.setPlaceholderText("Pesquisar descrição, categoria ou ID")
        self.kind = QComboBox()
        self.kind.setAccessibleName("Tipo de lançamento")
        self.kind.addItem("Entradas e saídas", "")
        self.kind.addItem("Entradas", "ENTRADA")
        self.kind.addItem("Saídas", "SAIDA")
        self.clear_month = QPushButton("Mostrar todo o período")
        self.clear_month.clicked.connect(lambda: self._select_month(""))
        self.search.textChanged.connect(self._filter)
        self.kind.currentIndexChanged.connect(self._filter)
        filters.addWidget(self.search)
        filters.addWidget(self.kind)
        filters.addWidget(self.clear_month)
        content.addLayout(filters)
        self.detail_label = QLabel(_DETAIL_TITLE)
        content.addWidget(self.detail_label)
        self.details = make_table(
            "Lançamentos que compõem os indicadores",
            ["Data", "Descrição", "Categoria", "Tipo", "Valor", "ID"],
        )
        content.addWidget(self.details)
        pagination = QHBoxLayout()
        self.previous_page = QPushButton("Página anterior")
        self.next_page = QPushButton("Próxima página")
        self.previous_page.clicked.connect(lambda: self._move_page(-1))
        self.next_page.clicked.connect(lambda: self._move_page(1))
        pagination.addWidget(self.previous_page)
        pagination.addWidget(self.next_page)
        content.addLayout(pagination)
        scroll.setWidget(body)
        layout.addWidget(scroll)

    @reads_screen
    def refresh(self) -> None:
        if not dates_are_valid(self, self.start, self.end):
            return
        self.export_button.setEnabled(SessionContext.has_permission(Permission.REPORT_EXPORT))
        try:
            report = self.service.analyze(self.start.date().toPython(), self.end.date().toPython())
        except (CooperaDomainError, ValueError) as exc:
            self.report = None
            self.summary.clear()
            self.chart.set_points(())
            for table in (self.months, self.ranking, self.details):
                table.setRowCount(0)
            self.status.setText(str(exc))
            self.export_button.setEnabled(False)
            return
        self.report = report
        self.selected_month = ""
        self.status.setText(
            f"Análise de {report.start:%d/%m/%Y} a {report.end:%d/%m/%Y}. "
            f"Comparação com o mesmo período de {report.previous_start:%Y} "
            f"({report.previous_start:%d/%m/%Y} a {report.previous_end:%d/%m/%Y})."
        )
        commercial = (
            f" | Vendas confirmadas {format_currency(report.sales)}"
            if report.sales is not None
            else ""
        )
        self.summary.setText(
            f"Entradas {format_currency(report.income)} | Saídas {format_currency(report.expenses)} | "
            + (f"Estornos {format_currency(report.refunds)} | " if report.refunds else "")
            +             f"Fluxo líquido {format_currency(report.net_cash)}{commercial}\n"
            f"Fluxo líquido anterior {format_currency(report.previous_net_cash)} | "
            f"Variação absoluta {format_currency(report.net_cash - report.previous_net_cash)}\n"
            "O fluxo usa lançamentos financeiros. Vendas confirmadas seguem a data comercial."
        )
        if report.sales_reconciliation_gap:
            self.summary.setText(
                self.summary.text()
                + f"\nDiferença comercial a conciliar {format_currency(report.sales_reconciliation_gap)}. "
                "Confira os itens e a sincronização das vendas antes de usar o ranking."
            )
        self.chart.set_points(report.months)
        fill_table(
            self.months,
            [
                [
                    format_month(p.month),
                    format_currency(p.income),
                    format_currency(p.expenses),
                    format_currency(p.refunds),
                    format_currency(p.net),
                ]
                for p in report.months
            ],
        )
        fill_table(
            self.ranking,
            [["Despesa", p.name, format_currency(p.amount)] for p in report.expense_categories]
            + [["Venda", p.name, format_currency(p.amount)] for p in report.sold_products],
        )
        self._filter()

    def _select_month(self, month: str) -> None:
        self.selected_month = month
        self.chart.selected = next(
            (i for i, p in enumerate(self.chart.points) if p.month == month), -1
        )
        self.chart.update()
        self._filter()

    def _period_changed(self) -> None:
        if hasattr(self, "export_button"):
            self.export_button.setEnabled(False)
            self.status.setText("Período alterado. Atualize a análise antes de exportar.")

    def reset_session(self) -> None:
        self.search.clear()
        self.kind.setCurrentIndex(0)
        today = QDate.currentDate()
        self.start.setDate(QDate(today.year(), 1, 1))
        self.end.setDate(today)
        self.clear_unread()

    def clear_unread(self) -> None:
        """Tira da tela a análise anterior (troca de usuário ou falha de leitura)."""
        self.report = None
        self.selected_month = ""
        self.filtered = []
        self.status.clear()
        self.summary.clear()
        self.detail_label.setText(_DETAIL_TITLE)
        self.chart.set_points(())
        for table in (self.months, self.ranking, self.details):
            table.setRowCount(0)
        self.export_button.setEnabled(False)

    def _filter(self) -> None:
        self.page = 0
        if self.report is None:
            self.filtered = []
        else:
            query = fold_search_text(self.search.text())
            kind = self.kind.currentData()
            self.filtered = [
                row
                for row in self.report.entries
                if (not self.selected_month or row.day.strftime("%Y-%m") == self.selected_month)
                and (not kind or row.kind == kind)
                and (not query or query in fold_search_text(f"{row.description} {row.category} {row.id}"))
            ]
        self._render_details()

    def _move_page(self, direction: int) -> None:
        self.page = max(0, self.page + direction)
        self._render_details()

    def _render_details(self) -> None:
        if self.report is None:
            self.previous_page.setEnabled(False)
            self.next_page.setEnabled(False)
            return
        if not SessionContext.has_permission(Permission.FINANCE_READ):
            self.refresh()
            return
        rows = self.filtered
        self.page = min(self.page, max(0, (len(rows) - 1) // 250))
        shown = rows[self.page * 250 : (self.page + 1) * 250]
        fill_table(
            self.details,
            [
                [
                    r.day.strftime("%d/%m/%Y"),
                    r.description,
                    r.category,
                    cash_type_label(r.kind, r.is_refund),
                    format_currency(r.amount),
                    r.id,
                ]
                for r in shown
            ],
        )
        self.previous_page.setEnabled(self.page > 0)
        self.next_page.setEnabled((self.page + 1) * 250 < len(rows))
        self.detail_label.setText(self.detail_text(self.selected_month, len(rows), self.page))

    @staticmethod
    def detail_text(month: str | None, count: int, page: int) -> str:
        """Cabeçalho do detalhe; ``page`` começa em 0 e aparece a partir de 1."""
        return (
            f"Lançamentos de origem — {format_month(month) if month else 'período completo'} — "
            f"{format_count(count)} {plural(count, 'registro', 'registros')}, página {page + 1}"
        )

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar análise", default_export_path("analise-gerencial.xlsx"), "Excel (*.xlsx)"
        )
        if path:
            try:
                if self.report is None:
                    return
                self.service.export(self.report.start, self.report.end, path)
                self.status.setText(
                    "Análise completa do período exportada com seus lançamentos de origem."
                )
            except (CooperaDomainError, ValueError, OSError) as exc:
                QMessageBox.warning(self, "Exportar análise", file_reason(exc))
