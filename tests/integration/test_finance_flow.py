# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o fluxo financeiro de entradas, saídas e saldos."""

from datetime import date
from decimal import Decimal

import pytest

from coopera.application.dtos import MemberCreateDTO, TransactionCreateDTO
from coopera.application.finance_service import FinanceService
from coopera.application.member_service import MemberService
from coopera.domain.exceptions import InvalidAmountError
from coopera.domain.value_objects import PaymentMethod, TransactionType


def test_record_income_and_expense(
    finance_service: FinanceService, member_service: MemberService
):
    """Testa o registro de uma receita e uma despesa com cálculos corretos."""
    member = member_service.create_member(MemberCreateDTO(name="Produtor Teste"))
    categories = finance_service.list_categories()
    cat_entrada = next(c for c in categories if c.category_type == TransactionType.ENTRADA)
    cat_saida = next(c for c in categories if c.category_type == TransactionType.SAIDA)

    # 1. Entrada de R$ 5.000,00
    tx1 = finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 9, 10),
            description="Venda de cacau orgânico",
            amount=Decimal("5000.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=cat_entrada.id,
            member_id=member.id,
            payment_method=PaymentMethod.PIX,
        )
    )
    assert tx1.id is not None
    assert tx1.amount == Decimal("5000.00")
    assert tx1.formatted_amount == "R$ 5.000,00"
    assert tx1.member_name == "Produtor Teste"

    # 2. Saída de R$ 1.250,50
    tx2 = finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 9, 15),
            description="Combustível para barco coletor",
            amount="1250,50",  # String em formato brasileiro
            transaction_type=TransactionType.SAIDA,
            category_id=cat_saida.id,
            payment_method=PaymentMethod.DINHEIRO,
        )
    )
    assert tx2.id is not None
    assert tx2.amount == Decimal("1250.50")

    # 3. Resumo financeiro do período
    summary = finance_service.get_period_summary(
        start_date=date(2026, 9, 1), end_date=date(2026, 9, 30)
    )

    assert summary.total_income == Decimal("5000.00")
    assert summary.total_expenses == Decimal("1250.50")
    assert summary.net_balance == Decimal("3749.50")
    assert summary.is_positive is True


def test_invalid_amount_rejected(finance_service: FinanceService):
    """Testa rejeição de valores negativos ou zerados."""
    with pytest.raises(InvalidAmountError):
        finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=date.today(),
                description="Inválido",
                amount=Decimal("0.00"),
                transaction_type=TransactionType.ENTRADA,
            )
        )

    with pytest.raises(InvalidAmountError):
        finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=date.today(),
                description="Negativo",
                amount=Decimal("-50.00"),
                transaction_type=TransactionType.SAIDA,
            )
        )


def test_filter_transactions_by_type(finance_service: FinanceService):
    """Testa filtragem de lançamentos por tipo (Entrada / Saída)."""
    d = date.today()
    finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=d,
            description="Entrada 1",
            amount=100,
            transaction_type=TransactionType.ENTRADA,
        )
    )
    finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=d,
            description="Entrada 2",
            amount=200,
            transaction_type=TransactionType.ENTRADA,
        )
    )
    finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=d,
            description="Saída 1",
            amount=50,
            transaction_type=TransactionType.SAIDA,
        )
    )

    all_txs = finance_service.list_transactions(start_date=d, end_date=d)
    assert len(all_txs) == 3

    incomes = finance_service.list_transactions(start_date=d, end_date=d, tx_type=TransactionType.ENTRADA)
    assert len(incomes) == 2

    expenses = finance_service.list_transactions(start_date=d, end_date=d, tx_type=TransactionType.SAIDA)
    assert len(expenses) == 1
