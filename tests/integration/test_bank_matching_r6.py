# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conciliação só junta o que é o mesmo dinheiro (D07, 22/12/2026)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    TransactionCreateDTO,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import PaymentMethod, TitleOriginType, TitleType, TransactionType
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()


class _Bank(_Coop):
    def __init__(self):
        super().__init__()
        self.bank = self.svcs.bank_reconciliation_service

    def statement(self, *amounts):
        """Importa um item de extrato para cada valor e devolve os ids na mesma ordem."""
        names = [f"ITEM {uuid4().hex[:8]}" for _ in amounts]
        rows = "\n".join(f"{TODAY:%d/%m/%Y};{n};{a}" for n, a in zip(names, amounts, strict=True))
        self.bank.import_statement(f"data;descricao;valor\n{rows}\n", source_format="CSV")
        found = {e.description: e.id for e in self.bank.list_entries()}
        return [found[n] for n in names]

    def receive(self, amount="77"):
        titles = self.svcs.title_service
        title = titles.create_title(
            FinancialTitleCreateDTO(
                title_type=TitleType.RECEIVABLE, issue_date=TODAY, first_due_date=TODAY, total_amount=D(amount),
                origin_type=TitleOriginType.MANUAL, description="Aluguel",
            )
        )[0]
        return titles.settle_title(
            FinancialTitleSettlementCreateDTO(
                title_id=title.id, command_id=str(uuid4()), settlement_date=TODAY, amount=D(amount)
            )
        )

    def cash(self, amount, kind=TransactionType.ENTRADA):
        return self.svcs.finance_service.record_transaction(TransactionCreateDTO(TODAY, "Avulso", D(amount), kind)).id

    def suggested(self, entry):
        return {s.target_id for s in self.bank.suggest_matches(entry)}


@pytest.fixture
def coop(db_session):
    return _Bank()


def test_different_amount_or_direction_is_refused(coop):
    fee, deposit = coop.statement("-1.500,00", "77,00")
    settlement = coop.receive("77")
    cases = (
        (fee, {"transaction_id": coop.cash("5")}, "saída.*entrada"),
        (fee, {"transaction_id": coop.cash("5", TransactionType.SAIDA)}, r"R\$ 1.500,00.*R\$ 5,00"),
        (fee, {"settlement_id": settlement.id}, "saída.*entrada"),
        (deposit, {"settlement_id": coop.receive("5").id}, r"R\$ 77,00.*R\$ 5,00"),
        (deposit, {"transaction_id": coop.cash("77"), "settlement_id": settlement.id}, "não são o mesmo"),
    )
    for entry, target, message in cases:
        with pytest.raises(ValidationError, match=message):
            coop.bank.reconcile_entry(entry, **target)
    assert {e.reconciliation_status for e in coop.bank.list_entries()} == {"UNMATCHED"}


@pytest.mark.parametrize("cash_first", [True, False])
def test_settlement_and_its_cash_entry_are_the_same_money(coop, cash_first):
    first, second = coop.statement("77,00", "77,00")
    settlement = coop.receive("77")
    by_cash = {"transaction_id": settlement.financial_transaction_id}
    by_settlement = {"settlement_id": settlement.id}
    used, other = (by_cash, by_settlement) if cash_first else (by_settlement, by_cash)
    coop.bank.reconcile_entry(first, **used)
    assert coop.suggested(second) == set()
    for target in (used, other):
        with pytest.raises(ValidationError, match="já está conciliad"):
            coop.bank.reconcile_entry(second, **target)

    coop.bank.unmatch_entry(first, "Era o outro depósito")
    assert coop.bank.reconcile_entry(second, **other).reconciliation_status == "MATCHED"


def test_reversed_settlement_and_annulled_entry_are_not_suggested(coop):
    (entry,) = coop.statement("77,00")
    settlement, annulled = coop.receive("77"), coop.cash("77")
    coop.svcs.title_service.reverse_settlement(settlement.id, command_id=str(uuid4()), reason="Lançado errado")
    coop.svcs.finance_service.annul_transaction(annulled, reason="Lançado errado")
    product = coop.product("Cacau")
    coop.deliver(product, "77")
    coop.release(product, "77")
    sale = coop.sell(product, "77", "1").id
    sales = coop.svcs.sale_service
    sales.register_sale_payment(sale, payment_date=TODAY, payment_method=PaymentMethod.PIX, record_in_finance=True)
    assert len(coop.suggested(entry)) == 1  # só o recebimento da venda, ainda válido
    [payment] = sales.get_payment_ledger(sale).entries
    sales.reverse_sale_payment(payment.id, reason="Lançado errado")

    assert coop.suggested(entry) == set()
    for target in ({"settlement_id": settlement.id}, {"transaction_id": settlement.financial_transaction_id}):
        with pytest.raises(ValidationError, match="estornad"):
            coop.bank.reconcile_entry(entry, **target)


def test_the_cash_entry_of_a_reversal_is_refused_like_its_settlement(coop):
    """A saída criada pelo estorno era aceita pelo caixa e recusada pela baixa (juiz, B4)."""
    (entry,) = coop.statement("-77,00")
    settlement = coop.receive("77")
    back = coop.svcs.title_service.reverse_settlement(settlement.id, command_id=str(uuid4()), reason="Lançado errado")
    assert coop.suggested(entry) == set()
    with pytest.raises(ValidationError, match="estornad"):
        coop.bank.reconcile_entry(entry, transaction_id=back.financial_transaction_id)


def test_books_check_points_to_a_match_that_was_reversed_later(coop):
    """Estornar depois de conciliar não mexe no extrato; a conferência mostra o que desvincular (juiz, B3)."""
    (entry,) = coop.statement("77,00")
    settlement = coop.receive("77")
    coop.bank.reconcile_entry(entry, settlement_id=settlement.id)
    assert "Desvincular" not in BooksCheckService().run().as_text()
    coop.svcs.title_service.reverse_settlement(settlement.id, command_id=str(uuid4()), reason="Lançado errado")
    assert "Extrato de" in BooksCheckService().run().as_text()
