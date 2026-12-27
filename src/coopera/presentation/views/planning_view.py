# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ferramentas de preço e capital de giro com comparação entre cenários."""

from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from coopera.application.planning_service import PlanningService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.planning import PlanningInput
from coopera.domain.value_objects import Permission
from coopera.presentation.components.export_paths import default_export_path
from coopera.presentation.components.screen_feedback import file_reason
from coopera.presentation.views.management_view import fill_table, make_table
from coopera.utils.formatting import format_currency, format_quantity
from coopera.utils.validators import parse_decimal, parse_percent, parse_quantity


class PlanningView(QWidget):
    def __init__(self, service: PlanningService, parent=None):
        super().__init__(parent)
        self.service = service
        self.saved = None
        self.current = None
        self.fields = {}
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        content = QVBoxLayout(body)
        explanation = QLabel(
            "Simule uma operação na unidade escolhida. Os encargos são percentuais informados "
            "sobre a receita. Custos e encargos são pagos juntos no prazo indicado. "
            "O capital adicional cobre o maior déficit dessa agenda."
        )
        explanation.setWordWrap(True)
        content.addWidget(explanation)
        working_capital_hint = QLabel(
            "Dica: capital de giro é a reserva em caixa necessária para pagar despesas "
            "e adiantamentos enquanto a cooperativa aguarda o recebimento das vendas."
        )
        working_capital_hint.setWordWrap(True)
        working_capital_hint.setStyleSheet("color: #475569; font-size: 12px;")
        content.addWidget(working_capital_hint)
        form = QFormLayout()
        self.unit = QLineEdit("kg")
        self.unit.setMaxLength(30)
        self.unit.setAccessibleName("Unidade do cenário")
        form.addRow("Unidade", self.unit)
        self.unit.textChanged.connect(self._invalidate)
        for key, label, default in (
            ("quantity", "Quantidade planejada", "100,000"),
            ("unit_price", "Preço de venda por unidade (R$)", "10,00"),
            ("variable_unit_cost", "Custo variável por unidade (R$)", "4,00"),
            ("fixed_cost", "Custos fixos atribuídos à operação (R$)", "200,00"),
            ("selling_percent", "Encargos de comercialização (%)", "10,00"),
            ("target_margin_percent", "Margem desejada sobre receita (%)", "20,00"),
            ("initial_cash", "Caixa inicial disponível (R$)", "0,00"),
        ):
            field = QLineEdit(default)
            field.setProperty("initialValue", default)
            field.setAccessibleName(label)
            field.setMaxLength(24)
            field.textChanged.connect(self._invalidate)
            self.fields[key] = field
            form.addRow(label, field)
        for key, label, default in (
            ("receipt_delay_days", "Recebimento após a operação (dias)", 60),
            ("payment_delay_days", "Pagamento dos custos após a operação (dias)", 0),
        ):
            field = QSpinBox()
            field.setRange(0, 3650)
            field.setValue(default)
            field.setProperty("initialValue", default)
            field.setAccessibleName(label)
            field.valueChanged.connect(self._invalidate)
            self.fields[key] = field
            form.addRow(label, field)
        content.addLayout(form)
        buttons = QHBoxLayout()
        self.calculate = QPushButton("Calcular cenário")
        self.calculate.clicked.connect(self._calculate)
        self.pin = QPushButton("Guardar cenário para comparar")
        self.pin.clicked.connect(self._pin)
        self.export_button = QPushButton("Exportar cenário")
        self.export_button.clicked.connect(self._export)
        for button in (self.calculate, self.pin, self.export_button):
            buttons.addWidget(button)
        content.addLayout(buttons)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAccessibleName("Estado do cálculo de planejamento")
        content.addWidget(self.status)
        self.results = make_table(
            "Comparação de cenários de gestão", ["Indicador", "Atual", "Cenário guardado"]
        )
        content.addWidget(self.results)
        self.cash = make_table(
            "Caixa projetado da operação", ["Dia relativo", "Entradas", "Saídas", "Saldo"]
        )
        content.addWidget(self.cash)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        self.refresh()
        self.reset_session()

    def _invalidate(self):
        self.current = None
        if hasattr(self, "status"):
            self.status.setText("Premissas alteradas. Calcule para atualizar o resultado.")
            self.export_button.setEnabled(False)
            self.pin.setEnabled(False)
            self.results.setRowCount(0)
            self.cash.setRowCount(0)

    def refresh(self):
        self.calculate.setEnabled(SessionContext.has_permission(Permission.COSTS_READ))

    def reset_session(self):
        self.unit.setText("kg")
        for field in self.fields.values():
            if isinstance(field, QSpinBox):
                field.setValue(field.property("initialValue"))
            else:
                field.setText(field.property("initialValue"))
        self.saved = None
        self._invalidate()

    def _calculate(self):
        try:
            unit = self.unit.text().strip()
            if not unit:
                raise ValueError("Informe a unidade do cenário.")
            values = {}
            for key, field in self.fields.items():
                if isinstance(field, QSpinBox):
                    values[key] = field.value()
                else:
                    text = field.text().strip()
                    if not text:
                        raise ValueError(f"Informe {field.accessibleName().lower()}.")
                    parse = (
                        parse_quantity if key == "quantity"
                        else parse_percent if key.endswith("_percent")
                        else parse_decimal
                    )
                    try:
                        values[key] = parse(text)
                    except ValueError as exc:
                        raise ValueError(f"{field.accessibleName()}: {exc}") from exc
            inputs = PlanningInput(**values)
            self.current = (unit, inputs, self.service.calculate(inputs))
            self._show()
        except (CooperaDomainError, ValueError) as exc:
            self._invalidate()
            self.status.setText(str(exc))

    @staticmethod
    def _values(scenario):
        if scenario is None:
            return ["—"] * 7
        unit, _, result = scenario
        return [
            format_currency(result.revenue),
            format_currency(result.total_cost),
            format_currency(result.result),
            f"{result.margin_percent:.2f}%".replace(".", ",")
            if result.margin_percent is not None
            else "Receita zero",
            f"{format_currency(result.minimum_target_price)}/{unit}",
            format_quantity(result.break_even_quantity, unit)
            if result.break_even_quantity is not None
            else "Contribuição insuficiente",
            format_currency(result.required_working_capital),
        ]

    def _show(self):
        current = self._values(self.current)
        saved = self._values(self.saved)
        labels = [
            "Receita projetada",
            "Custos e encargos",
            "Resultado projetado",
            "Margem sobre receita",
            "Preço para margem desejada",
            "Quantidade de equilíbrio",
            "Capital adicional",
        ]
        fill_table(
            self.results,
            [
                [label, value, baseline]
                for label, value, baseline in zip(labels, current, saved, strict=True)
            ],
        )
        fill_table(
            self.cash,
            [
                [
                    str(p.day),
                    format_currency(p.receipts),
                    format_currency(p.payments),
                    format_currency(p.balance),
                ]
                for p in self.current[2].cash
            ],
        )
        self.pin.setEnabled(True)
        self.export_button.setEnabled(SessionContext.has_permission(Permission.REPORT_EXPORT))
        self.status.setText(
            "Cenário calculado com as premissas acima. Valores projetados para uma operação."
        )

    def _pin(self):
        if self.current:
            self.saved = self.current
            self._show()

    def _export(self):
        if not self.current:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar cenário", default_export_path("cenario.xlsx"), "Excel (*.xlsx)"
        )
        if path:
            try:
                self.service.export(self.current[1], path, unit=self.current[0])
                self.status.setText(f"Cenário exportado. Unidade informada {self.current[0]}.")
            except (CooperaDomainError, ValueError, OSError) as exc:
                QMessageBox.warning(self, "Exportar cenário", file_reason(exc))
