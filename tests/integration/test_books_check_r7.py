# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conferir Números também refaz pesagem, aceite, origem e contribuição (R7, 23/12/2026).

Cada estrago é feito direto no banco, um por vez, numa base que antes passava em tudo.
"""

import random
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    CommercialOperationCreateDTO,
    CommercialOperationDeliveryCreateDTO,
    ContributionPolicyCreateDTO,
    FinancialTitleSettlementCreateDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.domain.value_objects import CommercialModality, RejectionDestination
from tests.integration.test_sale_origin_never_exceeds_release import (
    DELIVERY,
    RETURN,
    TODAY,
    _OriginShop,
    _run,
)

D = Decimal


@pytest.fixture
def shop(db_session):
    """Entrega pesada e aceita em parte, venda com origem, recusa e devolução, e uma operação intermediada."""
    shop = _OriginShop()
    svcs = shop.svcs
    svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(
            "Regra 3%", "MEDIATED_DIRECT", D(3), TODAY - timedelta(days=5), reference_document="Ata"
        )
    )
    row = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=shop.member, origin_id=shop.origin,
            product_id=shop.cacau, unit="kg", measurement_mode="WEIGHED", occurred_on=TODAY,
            gross_quantity=D(33), tare_quantity=D(3),
        )
    )
    receipt = svcs.receiving_service.confirm(ReceivingDecisionDTO(row.id, str(uuid4()), row.version, D(25), "umidade"))
    release = shop.release(shop.cacau, "20")
    shop.fix("5", receipt=receipt)
    sale = shop.later_sale("20")
    shop.inform(sale, "15", release=release)
    delivery = shop.event(sale, DELIVERY, "20", accepted="18")
    svcs.sale_delivery_service.register_rejection_destination(
        command_id=str(uuid4()), delivery_id=delivery.id, destination=RejectionDestination.RETURNED_TO_STOCK,
        quantity=D(1), destination_date=TODAY,
    )
    shop.event(sale, RETURN, "3")
    contribution = next(r for r in svcs.contribution_service.list_assessments() if r.status.value == "CALCULATED")
    title = svcs.contribution_service.recognize_assessment(
        contribution.id, create_receivable_title=True, due_date=TODAY
    )
    svcs.title_service.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title.title_id, command_id=str(uuid4()), settlement_date=TODAY, amount=D(1)
        )
    )
    operation = svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()), modality=CommercialModality.MEDIATED_DIRECT, operation_date=TODAY,
            member_id=shop.member, buyer_name="Comprador", product_name="Cacau", quantity=D(10), unit="kg",
            gross_amount=D(80),
        )
    )
    svcs.automatic_contribution_service.register_operation_delivery(
        CommercialOperationDeliveryCreateDTO(
            command_id=str(uuid4()), operation_id=operation.id, delivery_date=TODAY, delivered_quantity=D(5),
            accepted_quantity=D(4), unit_price=D(8),
        )
    )
    return shop


SALE_CONTRIBUTION = "operation_type = 'SaleDelivery' AND status <> 'CANCELLED'"


def test_a_correct_base_passes(shop):
    result = BooksCheckService().run()
    assert result.problems == 0, result.as_text()
    checked = {item.name: item.checked for item in result.items}
    assert checked["Origem do produto vendido"] == 1
    assert checked["Contribuições dos cooperados"] == 2
    assert checked["Aceites, recusas e devoluções das vendas"] == 3


@pytest.mark.parametrize(
    ("damage", "said"),
    [
        ("UPDATE receivings SET gross_quantity = 99", "peso bruto menos tara dá 96,0 kg"),
        ("UPDATE receivings SET tare_quantity = 2", "peso bruto menos tara dá 31,0 kg"),
        ("UPDATE receivings SET net_quantity = 26", "o líquido gravado é 26,0 kg"),
        ("UPDATE receivings SET status = 'ACCEPTED'", "aceitos 25,0 kg de 30,0 kg, e a situação"),
        ("UPDATE price_fixations SET fixed_quantity = 40, gross_amount = 200", "40,0 kg de Cacau com preço fixado"),
        ("UPDATE sale_deliveries SET accepted_quantity = 19 WHERE accepted_quantity = 18", "não somam os 20,0 kg"),
        ("UPDATE sale_deliveries SET rejected_quantity = 7 WHERE accepted_quantity = 18", "não somam os 20,0 kg"),
        ("UPDATE delivery_rejection_destinations SET quantity = 9", "9,0 kg com destino de recusa"),
        ("UPDATE sale_deliveries SET quantity = 19 WHERE delivery_type = 'RETURN'", "devolveu 1,0 kg a mais"),
        ("UPDATE commercial_operation_deliveries SET rejected_quantity = 3", "Entrega intermediada"),
        ("UPDATE commercial_operation_deliveries SET delivery_date = '2020-01-01'", "a data é anterior à operação"),
        ("UPDATE commercial_operation_deliveries SET accepted_quantity = 3, rejected_quantity = 2", "a entrega aceita vale R$ 24,00"),
        ("UPDATE sale_item_member_origins SET quantity = 99", "origem de 99,0 kg em vendas, mas a liberação"),
        ("UPDATE custody_authorizations SET status = 'REVOKED'", "é de 0,0 kg"),
        ("UPDATE sale_item_member_origins SET quantity = 10", "ficou com o comprador vale R$ 66,67"),
        (f"UPDATE contribution_assessments SET computed_amount = 99 WHERE {SALE_CONTRIBUTION}", "base × percentual dá R$ 5,00"),
        (f"UPDATE contribution_assessments SET computed_amount = 99 WHERE {SALE_CONTRIBUTION}", "e o título de R$ 5,00"),
        (f"UPDATE contribution_assessments SET base_amount = 100.01 WHERE {SALE_CONTRIBUTION}", "vale R$ 100,00"),
        (f"UPDATE contribution_assessments SET status = 'CANCELLED' WHERE {SALE_CONTRIBUTION}", "calculada sobre R$ 0,00"),
        ("UPDATE financial_transactions SET member_id = NULL", "no caixa sem cooperado"),
        ("UPDATE financial_transactions SET member_id = (SELECT id FROM members WHERE name LIKE 'Bento%')", "no caixa em nome de outro cooperado"),
        (f"UPDATE contribution_assessments SET status = 'CANCELLED' WHERE {SALE_CONTRIBUTION}", "continua em aberto"),
        ("UPDATE financial_titles SET member_id = NULL WHERE origin_type = 'CONTRIBUTION'", "está em nome de outra pessoa"),
        (f"UPDATE contribution_assessments SET status = 'PAID' WHERE {SALE_CONTRIBUTION}", "consta como paga"),
        (f"UPDATE contribution_assessments SET member_id = 'outra-pessoa' WHERE {SALE_CONTRIBUTION}", "vale R$ 0,00"),
        ("UPDATE sale_deliveries SET accepted_quantity = NULL WHERE accepted_quantity = 18", "contribuição não conferida"),
    ],
)
def test_each_kind_of_damage_is_pointed_out(shop, damage, said):
    _run(damage)
    result = BooksCheckService().run()
    assert said in result.as_text(), result.as_text()


def test_a_title_without_member_may_have_its_cash_linked_by_hand(shop):
    """Frete pago por título sem cooperado, com o lançamento ligado à mão a quem usou o frete."""
    _run("UPDATE financial_titles SET member_id = NULL, origin_type = 'MANUAL'")
    _run("UPDATE contribution_assessments SET title_id = NULL")
    tx = shop.svcs.finance_service.list_transactions()[0]
    shop.svcs.finance_service.update_transaction_member(tx.id, None)
    linked = shop.svcs.finance_service.update_transaction_member(tx.id, shop.member)
    assert linked.member_id == shop.member
    assert BooksCheckService().run().problems == 0


def test_repeating_the_acceptances_repairs_an_old_base(db_session):
    """Regra antiga: depois da devolução, a reentrega foi cobrada do segundo cooperado."""
    shop = _OriginShop()
    mine, theirs = shop.released("10"), shop.released_by_other("10")
    sale = shop.later_sale("20")
    shop.inform(sale, "10", release=mine)
    shop.inform(sale, "10", release=theirs, member=shop.other[0])
    shop.event(sale, DELIVERY, "10", accepted="10")
    shop.event(sale, RETURN, "10")
    again = shop.event(sale, DELIVERY, "10", accepted="10")
    _run("UPDATE contribution_assessments SET member_id = :m WHERE status = 'CALCULATED'", m=shop.other[0])
    said = BooksCheckService().run()
    assert said.problems == 2
    assert "desfaça e registre de novo os aceites" in said.as_text()
    shop.svcs.sale_delivery_service.undo_acceptance(again.id, reason="refazer a contribuição")
    shop.svcs.sale_delivery_service.register_acceptance(again.id, "10")
    assert BooksCheckService().run().problems == 0
    assert shop.due() == D("4.00")


def test_a_return_recorded_before_the_correction_is_pointed_out(shop):
    """Base antiga: a devolução não reduzia a contribuição."""
    _run(f"UPDATE contribution_assessments SET base_amount = 120, computed_amount = 6 WHERE {SALE_CONTRIBUTION}")
    _run("UPDATE financial_titles SET original_amount = 6 WHERE origin_type = 'CONTRIBUTION'")
    assert "calculada sobre R$ 120,00, e o produto dele que ficou com o comprador vale R$ 100,00" in (
        BooksCheckService().run().as_text()
    )


@pytest.mark.parametrize("seed", range(12))
def test_random_deliveries_and_returns_always_match_the_second_count(db_session, seed):
    """Duas contas escritas separadamente precisam dar o mesmo valor, com entregas e devoluções ao acaso."""
    chance = random.Random(seed)  # noqa: S311 - sorteio de ensaio, sem uso em segurança
    shop = _OriginShop()
    mine, theirs = shop.released("7.5"), shop.released_by_other("9.125")
    shop.released_by_other("50")
    sale = shop.later_sale("25")
    shop.inform(sale, "7.5", release=mine)
    shop.inform(sale, "9.125", release=theirs, member=shop.other[0])
    kept, waiting = D(0), []
    for _ in range(14):
        action = chance.choice(("deliver", "deliver", "accept", "return"))
        room = D(25) - kept - sum((d.quantity for d in waiting), D(0))
        if action == "deliver" and room > 0:
            quantity = (room * chance.randint(1, 1000) / 1000).quantize(D("0.001"))
            if quantity > 0:
                waiting.append(shop.event(sale, DELIVERY, quantity))
        elif action == "accept" and waiting:
            delivery = waiting.pop(chance.randrange(len(waiting)))
            shop.svcs.sale_delivery_service.register_acceptance(delivery.id, delivery.quantity)
            kept += delivery.quantity
        elif action == "return" and kept > 0 and not waiting:
            quantity = (kept * chance.randint(1, 1000) / 1000).quantize(D("0.001"))
            if quantity > 0:
                shop.event(sale, RETURN, quantity)
                kept -= quantity
    result = BooksCheckService().run()
    assert result.problems == 0, result.as_text()
    status = shop.svcs.automatic_contribution_service.get_sale_item_origin_status(sale.items[0].id)
    assert abs(status.accepted_quantity - kept) <= D("0.001")
