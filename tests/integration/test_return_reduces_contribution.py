# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Devolução depois do aceite reduz a contribuição na proporção devolvida (R21, decisão D1 de 23/12/2026).

Preço R$ 8,00 por kg e contribuição de 5%: cada quilo com origem identificada vale R$ 0,40.
"""

from decimal import Decimal

import pytest

from coopera.application.books_check_service import BooksCheckService
from coopera.domain.exceptions import ValidationError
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
    return _OriginShop()


def _debts(shop):
    """Contribuição que vale hoje, da dona do produto e do outro cooperado."""
    result = []
    for member in (shop.owner[0], shop.other[0]):
        rows = shop.svcs.contribution_service.list_assessments(member_id=member)
        result.append(sum((r.computed_amount for r in rows if r.status.value != "CANCELLED"), D("0.00")))
    return result


def _two_owners(shop):
    """Item com 10 kg de cada cooperado, nesta ordem."""
    mine, theirs = shop.released("10"), shop.released_by_other("10")
    sale = shop.later_sale("20")
    shop.inform(sale, "10", release=mine)
    shop.inform(sale, "10", release=theirs, member=shop.other[0])
    return sale


def _one_owner(shop, quantity="10"):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale(quantity)
    shop.inform(sale, "10", release=release)
    return sale


@pytest.mark.parametrize(("returned", "due"), [("10", "0.00"), ("4", "2.40"), ("0.001", "4.00"), ("9.999", "0.00")])
def test_a_return_reduces_the_contribution_in_proportion(shop, returned, due):
    sale = _one_owner(shop)
    shop.event(sale, DELIVERY, "10", accepted="10")
    assert shop.due() == D("4.00")
    shop.event(sale, RETURN, returned)
    assert shop.due() == D(due)
    assert BooksCheckService().run().problems == 0


def test_several_small_returns_never_lose_a_cent(shop):
    sale = _one_owner(shop)
    shop.event(sale, DELIVERY, "3.333", accepted="3.333")
    shop.event(sale, DELIVERY, "6.667", accepted="6.667")
    for _ in range(7):
        shop.event(sale, RETURN, "1")
    # Restam 3 kg: 1,0 kg da primeira entrega (R$ 8,00) e 2,0 kg da segunda (R$ 16,00).
    assert shop.due() == D("1.20")
    shop.event(sale, RETURN, "3")
    assert shop.due() == D("0.00")


def test_a_return_takes_from_every_origin_alike(shop):
    sale = _two_owners(shop)
    shop.event(sale, DELIVERY, "20", accepted="20")
    shop.event(sale, RETURN, "10")
    assert _debts(shop) == [D("2.00"), D("2.00")]
    shop.event(sale, DELIVERY, "10", accepted="10")
    assert _debts(shop) == [D("4.00"), D("4.00")]
    assert BooksCheckService().run().problems == 0


def test_delivering_again_does_not_charge_the_next_member(shop):
    sale = _two_owners(shop)
    shop.event(sale, DELIVERY, "10", accepted="10")
    shop.event(sale, RETURN, "10")
    assert _debts(shop) == [D("0.00"), D("0.00")]
    shop.event(sale, DELIVERY, "10", accepted="10")
    assert _debts(shop) == [D("4.00"), D("0.00")]
    shop.event(sale, DELIVERY, "10", accepted="10")
    assert _debts(shop) == [D("4.00"), D("4.00")]


def test_the_part_without_origin_shares_the_return(shop):
    sale = _one_owner(shop, "20")
    shop.event(sale, DELIVERY, "20", accepted="20")
    shop.event(sale, RETURN, "10")
    assert shop.due() == D("2.00")
    status = shop.svcs.automatic_contribution_service.get_sale_item_origin_status(sale.items[0].id)
    assert (status.accepted_quantity, status.identified_quantity, status.unidentified_quantity) == (D(10), D(5), D(5))


def test_the_rate_of_the_delivery_day_is_kept(shop):
    sale = _one_owner(shop)
    shop.event(sale, DELIVERY, "10", accepted="10")
    _run("UPDATE contribution_policies SET rate_percent = 50")
    shop.event(sale, RETURN, "5")
    assert shop.due() == D("2.00")
    rows = shop.svcs.contribution_service.list_assessments(member_id=shop.member)
    assert sorted((r.status.value, r.base_amount) for r in rows) == [("CALCULATED", D("40.00")), ("CANCELLED", D("80.00"))]


def test_a_charged_contribution_must_be_released_before_the_return(shop):
    sale = _one_owner(shop)
    shop.event(sale, DELIVERY, "10", accepted="10")
    row = shop.svcs.contribution_service.list_assessments(member_id=shop.member)[0]
    charged = shop.svcs.contribution_service.recognize_assessment(row.id, create_receivable_title=True, due_date=TODAY)
    stock = shop.svcs.inventory_service.get_product_balance(shop.cacau)
    with pytest.raises(ValidationError, match=r"R\$ 4,00 da entrega de .* já foi cobrada.*antes de registrar a devolução"):
        shop.event(sale, RETURN, "5")
    assert shop.svcs.inventory_service.get_product_balance(shop.cacau) == stock
    shop.svcs.title_service.cancel_title(charged.title_id, reason="o comprador devolveu")
    shop.event(sale, RETURN, "5")
    assert shop.due() == D("2.00")


def test_undoing_and_repeating_the_acceptance_keeps_the_return(shop):
    sale = _two_owners(shop)
    first = shop.event(sale, DELIVERY, "10", accepted="10")
    second = shop.event(sale, DELIVERY, "10", accepted="10")
    shop.event(sale, RETURN, "5")
    assert _debts(shop) == [D("3.00"), D("3.00")]
    delivery = shop.svcs.sale_delivery_service
    delivery.undo_acceptance(second.id, reason="conferir")
    assert _debts(shop) == [D("3.00"), D("0.00")]
    delivery.register_acceptance(second.id, "10")
    assert _debts(shop) == [D("3.00"), D("3.00")]
    delivery.undo_acceptance(second.id, reason="conferir")
    delivery.undo_acceptance(first.id, reason="conferir")
    assert _debts(shop) == [D("0.00"), D("0.00")]
    delivery.register_acceptance(second.id, "10")
    delivery.register_acceptance(first.id, "10")
    assert _debts(shop) == [D("3.00"), D("3.00")]


def test_a_sale_returned_in_full_can_be_cancelled(shop):
    sale = _one_owner(shop)
    shop.event(sale, DELIVERY, "10", accepted="10")
    shop.event(sale, RETURN, "10")
    shop.svcs.sale_service.cancel_sale(sale.id)
    assert shop.due() == D("0.00")
    assert BooksCheckService().run().problems == 0


def test_withdrawing_an_origin_after_a_return_changes_no_past_amount(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    origin = shop.inform(sale, "10", release=release)
    shop.event(sale, DELIVERY, "6", accepted="6")
    shop.event(sale, RETURN, "3")
    assert shop.due() == D("1.20")
    shop.withdraw(origin)
    assert shop.informed(sale) == [D(6)]
    shop.event(sale, RETURN, "1")
    assert shop.due() == D("0.80")


def test_return_without_origin_or_rule_changes_nothing(shop):
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    shop.event(sale, DELIVERY, "10", accepted="10")
    shop.event(sale, RETURN, "4")
    assert _debts(shop) == [D("0.00"), D("0.00")]
