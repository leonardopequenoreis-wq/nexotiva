# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para consolidação de dados reais no Dashboard."""

from datetime import date
from decimal import Decimal

from coopera.application.dashboard_service import DashboardService
from coopera.application.dtos import MemberCreateDTO, TransactionCreateDTO
from coopera.application.finance_service import FinanceService
from coopera.application.member_service import MemberService
from coopera.domain.value_objects import TransactionType


def test_dashboard_metrics_real_data(
    dashboard_service: DashboardService,
    member_service: MemberService,
    finance_service: FinanceService,
):
    """Garante que o dashboard exibe números estritamente reais calculados do SQLite."""
    # 1. Dashboard vazio inicialmente
    initial_metrics = dashboard_service.get_metrics()
    assert initial_metrics.active_members_count == 0
    assert initial_metrics.total_members_count == 0
    assert initial_metrics.current_month_income == Decimal("0.00")
    assert initial_metrics.current_month_expenses == Decimal("0.00")
    assert initial_metrics.current_month_balance == Decimal("0.00")

    # 2. Adiciona 3 cooperados: 2 ativos e 1 inativo
    member_service.create_member(MemberCreateDTO(name="Cooperado 1"))
    member_service.create_member(MemberCreateDTO(name="Cooperado 2"))
    m3 = member_service.create_member(MemberCreateDTO(name="Cooperado 3"))
    member_service.deactivate_member(m3.id)

    # 3. Adiciona movimentações no mês atual
    today = date.today()
    finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=today,
            description="Entrada Safra",
            amount=Decimal("3500.00"),
            transaction_type=TransactionType.ENTRADA,
        )
    )
    finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=today,
            description="Despesa Frete",
            amount=Decimal("1200.00"),
            transaction_type=TransactionType.SAIDA,
        )
    )

    # 4. Consulta métricas consolidadas do dashboard
    metrics = dashboard_service.get_metrics(reference_date=today)

    assert metrics.total_members_count == 3
    assert metrics.active_members_count == 2
    assert metrics.current_month_income == Decimal("3500.00")
    assert metrics.current_month_expenses == Decimal("1200.00")
    assert metrics.current_month_balance == Decimal("2300.00")
    assert metrics.formatted_month_income == "R$ 3.500,00"
    assert metrics.formatted_month_expenses == "R$ 1.200,00"
    assert metrics.formatted_month_balance == "R$ 2.300,00"
    assert len(metrics.recent_transactions) == 2
    assert len(metrics.recent_members) == 3
