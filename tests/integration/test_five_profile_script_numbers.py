# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Os números do roteiro com cinco perfis, calculados à mão antes do teste nas telas (25/12/2026).

Recebido:  João 100 (libera 60), o outro João 30 (estornado), Maria 48 + 20 (libera tudo).
Fixado:    João 60 × 12,50 = 750 (pago) · Maria 48 × 12 = 576 (pagos 200) e 20 × 12 = 240 (em aberto).
Vendido:   80 kg × 20,00 = 1.600, com 1.000 recebidos. No caixa já havia 500.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application import dtos as d
from coopera.application.bootstrap import build_application_services
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import BuyerType, TitleType, TransactionType, UserRole

DAY = date(2026, 12, 25)


class Script:
    def __init__(self) -> None:
        self.s = build_application_services()
        self.cacao = self.s.product_service.create_product(d.ProductCreateDTO(name="Cacau", default_unit="kg"))
        self.joao, self.other_joao, self.maria = (
            self.s.member_service.create_member(d.MemberCreateDTO(name, community=place)) for name, place in (
                ("João da Silva", "Vila Nova"), ("João da Silva", "Rio Acima"), ("Maria Souza", "Vila Nova")))

    def deliver(self, member, quantity: int):
        svc = self.s.receiving_service
        origin = svc.create_origin(member.id, f"Sítio {uuid4().hex[:6]}")
        receipt = svc.submit_proposal(ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=member.id, origin_id=origin.id,
            product_id=self.cacao.id, unit="kg", measurement_mode="DIRECT", occurred_on=DAY,
            measured_quantity=Decimal(quantity)))
        return svc.confirm(ReceivingDecisionDTO(
            command_id=str(uuid4()), receipt_id=receipt.id, expected_version=receipt.version,
            accepted_quantity=Decimal(quantity)))

    def release(self, member, quantity: int):
        return self.s.custody_authorization_service.authorize_release(d.CustodyAuthorizationCreateDTO(
            str(uuid4()), member.id, self.cacao.id, Decimal(quantity), DAY, "Termo"))

    def fix(self, release, member, quantity: int, price: str):
        return self.s.price_fixation_service.create_fixation(d.PriceFixationCreateDTO(
            str(uuid4()), member.id, self.cacao.id, DAY, Decimal(quantity), Decimal(price), "kg",
            custody_authorization_id=release.id))

    def pay(self, fixation, amount: str) -> None:
        self.s.title_service.settle_title(d.FinancialTitleSettlementCreateDTO(
            fixation.payable_title_id, str(uuid4()), DAY, Decimal(amount)))

    def numbers(self) -> dict[str, Decimal]:
        """Os totais como as telas os leem."""
        to_pay = [t for t in self.s.title_service.list_titles() if t.title_type == TitleType.PAYABLE]
        stock = self.s.inventory_service.get_product_balance(self.cacao.id)
        return {
            "caixa": self.s.finance_service.get_period_summary(DAY, DAY).net_balance,
            "a pagar": sum((t.remaining_amount for t in to_pay), Decimal(0)),
            "a receber": sum((r.remaining_amount for r in self.s.title_service.list_sale_receivables()), Decimal(0)),
            "próprio": stock.own_balance, "custódia": stock.custody_balance, "total": stock.balance,
        }


@pytest.fixture
def script(test_engine):
    SessionContext.set_current_user(d.UserDTO(
        id=str(uuid4()), username="ana.admin", full_name="Ana", role=UserRole.ADMINISTRADOR))
    return Script()


def test_the_totals_match_the_script_and_a_refusal_changes_nothing(script):
    s = script.s
    s.finance_service.record_transaction(d.TransactionCreateDTO(DAY, "Saldo inicial", "500.00", TransactionType.ENTRADA))
    script.deliver(script.joao, 100)
    returned = script.deliver(script.other_joao, 30)
    script.deliver(script.maria, 48)
    joao = script.release(script.joao, 60)
    maria = script.release(script.maria, 48)
    s.receiving_service.reverse(returned.id, str(uuid4()), returned.version, "Produto devolvido ao cooperado")

    script.pay(script.fix(joao, script.joao, 60, "12.50"), "750.00")
    script.pay(script.fix(maria, script.maria, 48, "12.00"), "200.00")
    buyer = s.buyer_service.create_buyer(d.BuyerCreateDTO("Feira do Porto", BuyerType.FEIRANTE))
    sale = s.sale_service.create_sale(d.SaleCreateDTO(
        buyer.id, DAY, [d.SaleItemCreateDTO(script.cacao.id, Decimal(80), "kg", Decimal("20.00"))]))
    s.sale_service.register_sale_payment(sale.id, payment_date=DAY, received_amount=Decimal("1000.00"))

    script.deliver(script.maria, 20)
    later = script.release(script.maria, 20)
    last = script.fix(later, script.maria, 20, "12.00")

    expected = {
        "caixa": Decimal(550), "a pagar": Decimal(616), "a receber": Decimal(600),
        "próprio": Decimal(48), "custódia": Decimal(40), "total": Decimal(88),
    }
    assert script.numbers() == expected

    refused = (
        lambda: script.fix(joao, script.joao, 1, "12.50"),  # já fixada por inteiro
        lambda: script.release(script.joao, 41),  # só há 40 kg em custódia
        lambda: script.pay(last, "240.01"),  # um centavo acima do que falta
        lambda: s.sale_service.register_sale_payment(sale.id, payment_date=DAY, received_amount=Decimal("600.01")),
        lambda: s.sale_service.create_sale(d.SaleCreateDTO(
            buyer.id, DAY, [d.SaleItemCreateDTO(script.cacao.id, Decimal(49), "kg", Decimal("20.00"))])),
    )
    for attempt in refused:
        with pytest.raises(CooperaDomainError):
            attempt()
        assert script.numbers() == expected
