# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Análise gerencial com totais conciliáveis e consulta independente do gráfico."""

from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from coopera.application.dtos import cash_type_label
from coopera.application.export_service import ExportService
from coopera.application.management_types import ManagementReport, MonthPoint, RankedValue
from coopera.application.private_cash import private_cash_labels
from coopera.application.session_context import SessionContext
from coopera.domain.calculations import summarize_cash
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import Permission
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.repositories.finance_repo import reversal_transaction_ids
from coopera.infrastructure.repositories.management_repo import ManagementRepository
from coopera.utils.formatting import distinct_labels, format_month

ZERO = Decimal("0.00")


def _one_year_earlier(day: date) -> date:
    """Mesmo dia do ano anterior; 29 de fevereiro vira 28."""
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


def same_period_last_year(start: date, end: date) -> tuple[date, date]:
    """Período de comparação: as mesmas datas no ano anterior (decisão do Inc 151).

    Ex.: 01/01–11/12/2026 compara com 01/01–11/12/2025. Num período de 366 dias a comparação
    termina na véspera do início, para os dois períodos não se sobreporem.
    """
    previous_start = _one_year_earlier(start)
    previous_end = min(_one_year_earlier(end), start - timedelta(days=1))
    return previous_start, previous_end


class ManagementService:
    def analyze(self, start: date, end: date) -> ManagementReport:
        SessionContext.require_permission(Permission.FINANCE_READ)
        if (
            type(start) is not date
            or type(end) is not date
            or not 1 <= (end - start).days + 1 <= 366
        ):
            raise ValidationError("Escolha um período de 1 a 366 dias.")
        try:
            previous_start, previous_end = same_period_last_year(start, end)
            end + timedelta(days=1)
        except OverflowError as exc:
            raise ValidationError("O período está fora do intervalo de datas suportado.") from exc
        with get_session_factory()() as session:
            repository = ManagementRepository(session=session)
            repository.begin_snapshot()
            ledger = repository.ledger(previous_start, end)
            labels = private_cash_labels(session, listed=[r.description for r in ledger])  # C-03 (Inc 180)
            refund_ids = reversal_transaction_ids(session)
            ledger = [
                replace(r, description=labels.get(r.id, r.description), is_refund=r.id in refund_ids) for r in ledger
            ]
            totals, products = (
                repository.sales(start, end)
                if SessionContext.has_permission(Permission.SALES_READ)
                else (None, [])
            )
        entries = tuple(row for row in ledger if row.day >= start)
        previous = tuple(row for row in ledger if previous_start <= row.day <= previous_end)
        now, before = (
            summarize_cash((row.kind, row.amount, row.is_refund) for row in rows) for rows in (entries, previous)
        )
        months: dict[str, list[Decimal]] = {}
        day = start.replace(day=1)
        while day <= end:
            months[day.strftime("%Y-%m")] = [ZERO, ZERO, ZERO]
            if day.month == 12:
                if day.year == 9999:
                    break
                day = date(day.year + 1, 1, 1)
            else:
                day = date(day.year, day.month + 1, 1)
        categories: dict[str, Decimal] = defaultdict(lambda: ZERO)
        ranked: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for row in entries:
            month = months[row.day.strftime("%Y-%m")]
            if row.is_refund:
                month[2] += row.amount if row.kind == "ENTRADA" else -row.amount
                continue
            month[0 if row.kind == "ENTRADA" else 1] += row.amount
            if row.kind == "SAIDA":
                categories[row.category] += row.amount
        # Nome do produto sozinho; o pedaço do id só aparece entre produtos de mesmo nome (Inc 149).
        product_labels = distinct_labels(
            (product_id, name or "Produto indisponível") for name, product_id, _ in products
        )
        for _name, product_id, amount in products:
            ranked[product_labels[product_id]] += amount
        return ManagementReport(
            start,
            end,
            previous_start,
            previous_end,
            now.income,
            now.expenses,
            before.income,
            before.expenses,
            sum(totals, ZERO) if totals is not None else None,
            tuple(MonthPoint(month, *values) for month, values in months.items()),
            tuple(
                RankedValue(name, amount)
                for name, amount in sorted(categories.items(), key=lambda pair: (-pair[1], pair[0]))
            ),
            tuple(
                RankedValue(name, amount)
                for name, amount in sorted(ranked.items(), key=lambda pair: (-pair[1], pair[0]))
            ),
            entries,
            now.refunds_in - now.refunds_out,
            before.refunds_in - before.refunds_out,
        )

    def export(self, start: date, end: date, path: str | Path) -> Path:
        SessionContext.require_permission(Permission.REPORT_EXPORT)
        report = self.analyze(start, end)
        metadata = [
            ["Período", start, end],
            ["Entradas", report.income],
            ["Saídas", report.expenses],
            ["Estornos (entraram menos saíram)", report.refunds],
            ["Fluxo líquido", report.net_cash],
            ["Vendas confirmadas", report.sales],
            ["Entradas do período anterior", report.previous_income],
            ["Saídas do período anterior", report.previous_expenses],
            ["Estornos do período anterior", report.previous_refunds],
            ["Fluxo líquido anterior", report.previous_net_cash],
            ["Variação absoluta do fluxo", report.net_cash - report.previous_net_cash],
            ["Início anterior", report.previous_start],
            ["Fim anterior", report.previous_end],
            ["Diferença comercial a conciliar", report.sales_reconciliation_gap],
        ]
        return ExportService.export_multisheet_xlsx(
            {
                "Resumo": (["Indicador", "Valor", "Fim"], metadata),
                "Evolução mensal": (
                    ["Mês", "Entradas", "Saídas", "Estornos", "Fluxo líquido"],
                    [[format_month(p.month), p.income, p.expenses, p.refunds, p.net] for p in report.months],
                ),
                "Despesas por categoria": (
                    ["Categoria", "Valor"],
                    [[p.name, p.amount] for p in report.expense_categories],
                ),
                "Vendas por produto": (
                    ["Produto", "Faturamento"],
                    [[p.name, p.amount] for p in report.sold_products],
                ),
                "Lançamentos": (
                    ["ID", "Data", "Descrição", "Categoria", "Tipo", "Valor"],
                    [
                        [
                            r.id,
                            r.day,
                            r.description,
                            r.category,
                            cash_type_label(r.kind, r.is_refund),
                            r.amount,
                        ]
                        for r in report.entries
                    ],
                ),
            },
            path,
            title="Análise gerencial Nexotiva",
            institutional_header=f"Período {start:%d/%m/%Y} a {end:%d/%m/%Y}",
        )
