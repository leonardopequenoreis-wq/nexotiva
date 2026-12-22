# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Aplicação de cenários e exportação das premissas econômicas."""

from dataclasses import asdict
from pathlib import Path

from coopera.application.export_service import ExportService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.planning import PlanningInput, PlanningResult, simulate
from coopera.domain.value_objects import Permission


class PlanningService:
    def calculate(self, values: PlanningInput) -> PlanningResult:
        SessionContext.require_permission(Permission.COSTS_READ)
        return simulate(values)

    def export(self, values: PlanningInput, path: str | Path, *, unit: str) -> Path:
        SessionContext.require_permission(Permission.REPORT_EXPORT)
        if not isinstance(unit, str) or not unit.strip() or len(unit) > 30:
            raise ValidationError("Informe a unidade do cenário com até 30 caracteres.")
        result = self.calculate(values)
        labels = {
            "quantity": "Quantidade planejada",
            "unit_price": "Preço de venda por unidade (R$)",
            "variable_unit_cost": "Custo variável por unidade (R$)",
            "fixed_cost": "Custos fixos da operação (R$)",
            "selling_percent": "Encargos sobre receita (%)",
            "target_margin_percent": "Margem desejada sobre receita (%)",
            "initial_cash": "Caixa inicial (R$)",
            "receipt_delay_days": "Prazo de recebimento (dias)",
            "payment_delay_days": "Prazo de pagamento (dias)",
        }
        return ExportService.export_multisheet_xlsx(
            {
                "Premissas": (
                    ["Premissa", "Valor"],
                    [["Unidade", unit.strip()]]
                    + [[labels[key], value] for key, value in asdict(values).items()],
                ),
                "Resultado": (
                    ["Indicador", "Valor"],
                    [
                        ["Receita projetada", result.revenue],
                        ["Custos e encargos", result.total_cost],
                        ["Resultado projetado", result.result],
                        ["Margem sobre receita (%)", result.margin_percent],
                        ["Preço para margem-meta", result.minimum_target_price],
                        ["Quantidade de equilíbrio", result.break_even_quantity],
                        ["Capital adicional", result.required_working_capital],
                    ],
                ),
                "Agenda de caixa": (
                    ["Dia relativo", "Entradas", "Saídas", "Saldo"],
                    [[p.day, p.receipts, p.payments, p.balance] for p in result.cash],
                ),
            },
            path,
            title="Cenário econômico Nexotiva",
            institutional_header="Simulação de uma operação, com datas relativas e premissas informadas",
        )
