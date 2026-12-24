# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A origem do produto vendido nunca passa do que o cooperado liberou (R1 a R5 e R33, 23/12/2026).

Preço R$ 8,00 por kg e contribuição de 5%: 10 kg liberados geram no máximo R$ 4,00.
"""

import json
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text

from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    ContributionPolicyCreateDTO,
    MemberCreateDTO,
    PriceFixationCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, PermissionDeniedError, ValidationError
from coopera.domain.value_objects import SaleDeliveryType, TitleStatus, UserRole
from coopera.infrastructure.database.connection import get_db_session
from tests.integration.test_real_use_by_every_role import _Shop

D = Decimal
TODAY = date.today()
DELIVERY, RETURN = SaleDeliveryType.DELIVERY, SaleDeliveryType.RETURN


class _OriginShop(_Shop):
    def __init__(self):
        super().__init__()
        self.svcs.contribution_service.create_policy(
            ContributionPolicyCreateDTO("Regra 5%", "COOP_LED", D(5), TODAY - timedelta(days=5), reference_document="Ata")
        )
        self.cacau = self.product("Cacau")
        self.owner = (self.member, self.origin)
        other = self.svcs.member_service.create_member(MemberCreateDTO(name="Bento Fictício")).id
        self.other = (other, self.svcs.receiving_service.create_origin(other, "Vila").id)

    def released(self, quantity="10"):
        self.deliver(self.cacau, quantity)
        return self.release(self.cacau, quantity)

    def released_by_other(self, quantity="50"):
        """Produto de outra pessoa no armazém: era o que escondia a falta na conta por produto."""
        self.member, self.origin = self.other
        try:
            return self.released(quantity)
        finally:
            self.member, self.origin = self.owner

    def later_sale(self, quantity="10", product=None):
        return self.sale(product or self.cacau, quantity, in_parts=True)

    def inform(self, sale, quantity, *, release=None, fixation=None, member=None):
        return self.svcs.automatic_contribution_service.register_sale_item_origin(
            command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=member or self.member,
            quantity=D(quantity), custody_authorization_id=release.id if release else None,
            price_fixation_id=fixation.id if fixation else None,
        )

    def withdraw(self, origin, reason="escolhi o cooperado errado"):
        return self.svcs.automatic_contribution_service.withdraw_sale_item_origin(origin.id, reason=reason)

    def informed(self, sale):
        return [
            row.quantity
            for row in self.svcs.automatic_contribution_service.list_sale_item_origins(sale.items[0].id)
        ]

    def revoke(self, release):
        return self.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Lançada por engano")

    def fix(self, quantity, *, release=None, receipt=None, title=False):
        return self.svcs.price_fixation_service.create_fixation(
            PriceFixationCreateDTO(
                command_id=str(uuid4()), member_id=self.member, product_id=self.cacau, fixation_date=TODAY,
                fixed_quantity=D(quantity), unit_price=D(5), unit="kg", create_payable_title=title,
                custody_authorization_id=release.id if release else None, receiving_id=receipt.id if receipt else None,
            )
        )

    def reverse(self, receipt):
        row = next(r for r in self.svcs.receiving_service.list_receipts() if r.id == receipt.id)
        return self.svcs.receiving_service.reverse(row.id, str(uuid4()), row.version, "Entrega errada")

    def due(self):
        rows = self.svcs.contribution_service.list_assessments(member_id=self.member)
        return sum((r.computed_amount for r in rows if r.status.value != "CANCELLED"), D(0))

    def payables(self):
        return [t.original_amount for t in self.svcs.title_service.list_titles() if t.status == TitleStatus.OPEN]


@pytest.fixture
def shop(db_session):
    return _OriginShop()


def _become(role):
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"origem.{role.value.lower()}", full_name="Operador", role=role)
    )


def _run(sql, **values):
    with get_db_session() as session:
        session.execute(text(sql), values)
        session.commit()


# ------------------------------------------------------------------ R1: mais quilos que o liberado
def test_origin_is_limited_to_what_the_member_released(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("50")
    with pytest.raises(ValidationError, match=r"sobram 10,0 kg de 10,0 kg\.$"):
        shop.inform(sale, "50", release=release)
    with pytest.raises(ValidationError, match=r"sobram 10,0 kg de 10,0 kg"):
        shop.inform(sale, "10.001", release=release)
    assert shop.informed(sale) == []
    shop.inform(sale, "10", release=release)
    shop.event(sale, DELIVERY, "50", accepted="50")
    assert shop.due() == D("4.00")


# ------------------------------------------------------------------ R2: a mesma liberação em várias vendas
def test_one_release_serves_several_sales_only_up_to_its_quantity(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    first, second, third = (shop.later_sale("10") for _ in range(3))
    shop.inform(first, "6", release=release)
    with pytest.raises(ValidationError, match=r"sobram 4,0 kg de 10,0 kg\. O restante já foi informado"):
        shop.inform(second, "5", release=release)
    shop.inform(second, "4", release=release)
    with pytest.raises(ValidationError, match=r"sobram 0,0 kg de 10,0 kg"):
        shop.inform(third, "0.001", release=release)
    for sale in (first, second, third):
        shop.event(sale, DELIVERY, "10", accepted="10")
    assert shop.due() == D("4.00")
    assert BooksCheckService().run().problems == 0


def test_the_same_proof_does_not_count_twice_in_one_item(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("20")
    shop.inform(sale, "10", release=release)
    with pytest.raises(ValidationError, match="sobram 0,0 kg"):
        shop.inform(sale, "10", release=release)


def test_a_cancelled_sale_gives_the_quantity_back(shop):
    release = shop.released("10")
    sale = shop.later_sale("10")
    shop.inform(sale, "10", release=release)
    shop.svcs.sale_service.cancel_sale(sale.id)
    again = shop.later_sale("10")
    shop.inform(again, "10", release=release)
    shop.event(again, DELIVERY, "10", accepted="10")
    assert shop.due() == D("4.00")


# ------------------------------------------------------------------ R3 e R4: revogar a liberação usada
@pytest.mark.parametrize("delivered", [False, True])
def test_a_release_used_as_origin_cannot_be_revoked(shop, delivered):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    shop.inform(sale, "10", release=release)
    if delivered:
        shop.event(sale, DELIVERY, "10", accepted="10")
    with pytest.raises(ValidationError, match=r"10,0 kg.*Feira.*Retirar Origem"):
        shop.revoke(release)
    balance = shop.svcs.inventory_service.get_product_balance(shop.cacau)
    assert (balance.custody_balance, balance.own_balance) == (D(0), D(50) if delivered else D(60))
    assert shop.due() == (D("4.00") if delivered else D(0))


def test_the_way_out_before_the_delivery_is_to_withdraw_the_origin(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    shop.withdraw(shop.inform(sale, "10", release=release))
    shop.revoke(release)
    shop.event(sale, DELIVERY, "10", accepted="10")
    assert (shop.informed(sale), shop.due()) == ([], D(0))
    assert BooksCheckService().run().problems == 0


def test_the_way_out_after_the_acceptance(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    origin = shop.inform(sale, "10", release=release)
    delivery = shop.event(sale, DELIVERY, "10", accepted="10")
    with pytest.raises(ValidationError, match="Desfazer Aceite"):
        shop.withdraw(origin)
    shop.svcs.sale_delivery_service.undo_acceptance(delivery.id, reason="origem errada")
    shop.withdraw(origin)
    shop.revoke(release)
    shop.svcs.sale_delivery_service.register_acceptance(delivery.id, D(10))
    assert shop.due() == D(0)


def test_an_unused_release_can_still_be_revoked(shop):
    used, free = shop.released("10"), shop.released("5")
    sale = shop.later_sale("10")
    shop.inform(sale, "10", release=used)
    shop.revoke(free)
    with pytest.raises(ValidationError, match="Retirar Origem"):
        shop.revoke(used)


def test_an_old_database_with_a_revoked_origin_charges_nothing(shop):
    """Base antiga: a revogação passava. O que não está liberado não gera contribuição."""
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    shop.inform(sale, "10", release=release)
    _run("UPDATE custody_authorizations SET status='REVOKED' WHERE id=:id", id=release.id)
    shop.event(sale, DELIVERY, "10", accepted="10")
    assert shop.due() == D(0)
    status = shop.svcs.automatic_contribution_service.get_sale_item_origin_status(sale.items[0].id)
    assert (status.identified_quantity, status.unidentified_quantity) == (D(0), D(10))


@pytest.mark.parametrize("by_fixation", [False, True])
def test_an_old_database_with_too_many_kilos_charges_only_what_was_released(shop, by_fixation):
    """Base antiga: 10 kg liberados eram origem de 60 kg. A primeira origem registrada tem preferência."""
    receipt = shop.deliver(shop.cacau, "10")
    release = shop.release(shop.cacau, "10")
    proof = {"fixation": shop.fix("10", receipt=receipt)} if by_fixation else {"release": release}
    shop.released_by_other("100")
    first, second = shop.later_sale("10"), shop.later_sale("50")
    shop.inform(first, "6", **proof)
    origin = shop.inform(second, "4", **proof)
    _run("UPDATE sale_item_member_origins SET quantity=50 WHERE id=:id", id=origin.id)
    shop.event(second, DELIVERY, "3", accepted="3")
    shop.event(second, DELIVERY, "47", accepted="47")
    shop.event(first, DELIVERY, "10", accepted="10")
    assert shop.due() == D("4.00")
    status = shop.svcs.automatic_contribution_service.get_sale_item_origin_status(second.items[0].id)
    assert (status.identified_quantity, status.unidentified_quantity) == (D(4), D(46))


# ------------------------------------------------------------------ Retirar Origem
def test_withdrawing_keeps_the_part_the_buyer_accepted(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    origin = shop.inform(sale, "10", release=release)
    shop.event(sale, DELIVERY, "6", accepted="6")
    assert shop.withdraw(origin).quantity == D(6)
    other_sale = shop.later_sale("10")
    with pytest.raises(ValidationError, match="sobram 4,0 kg"):
        shop.inform(other_sale, "5", release=release)
    shop.inform(other_sale, "4", release=release)
    shop.event(sale, DELIVERY, "4", accepted="4")
    shop.event(other_sale, DELIVERY, "10", accepted="10")
    assert shop.due() == D("4.00")  # 6 kg na primeira venda e 4 kg na segunda


def test_withdrawing_one_origin_does_not_charge_the_next_one_twice(shop):
    release = shop.released("10")
    other_release = shop.released_by_other("10")
    sale = shop.later_sale("20")
    first = shop.inform(sale, "10", release=release)
    shop.inform(sale, "10", release=other_release, member=shop.other[0])
    shop.event(sale, DELIVERY, "4", accepted="4")
    shop.withdraw(first)
    shop.event(sale, DELIVERY, "16", accepted="16")
    rows = shop.svcs.contribution_service.list_assessments(member_id=shop.other[0])
    assert shop.due() == D("1.60")
    assert sum(r.computed_amount for r in rows) == D("4.00")


def test_withdrawing_needs_a_reason_and_is_audited(shop, db_session):
    release = shop.released("10")
    sale = shop.later_sale("10")
    origin = shop.inform(sale, "10", release=release)
    with pytest.raises(ValidationError, match="motivo"):
        shop.withdraw(origin, reason="  ")
    shop.withdraw(origin)
    details = db_session.execute(
        text(
            "SELECT details_json FROM audit_logs WHERE entity_name='SaleItemMemberOrigin' AND entity_id=:id "
            "AND action='DELETE'"
        ),
        {"id": origin.id},
    ).scalar_one()
    assert json.loads(details)["reason"] == "escolhi o cooperado errado"
    with pytest.raises(EntityNotFoundError):
        shop.withdraw(origin)
    # O registro continua no banco: nada é apagado de verdade.
    kept = db_session.execute(
        text("SELECT quantity, deleted_at FROM sale_item_member_origins WHERE id=:id"), {"id": origin.id}
    ).one()
    assert (D(str(kept.quantity)), kept.deleted_at is not None) == (D(10), True)


def test_who_may_withdraw_an_origin(shop):
    release = shop.released("10")
    sale = shop.later_sale("10")
    origin = shop.inform(sale, "10", release=release)
    _become(UserRole.CONSULTA)
    with pytest.raises(PermissionDeniedError):
        shop.withdraw(origin)
    _become(UserRole.ADMINISTRADOR)
    shop.event(sale, DELIVERY, "10")
    # Depois da entrega, deixar de cobrar é decisão de Gestor ou Administrador, como desfazer o aceite.
    _become(UserRole.FINANCEIRO)
    with pytest.raises(PermissionDeniedError):
        shop.withdraw(origin)
    _become(UserRole.GESTOR)
    shop.withdraw(origin)
    assert shop.informed(sale) == []


# ------------------------------------------------------------------ R5: preço fixado como prova
def test_a_fixed_price_follows_the_same_limit_as_its_release(shop):
    release = shop.released("10")
    shop.released_by_other("50")
    fixation = shop.fix("6", release=release)
    first, second, third = (shop.later_sale("10") for _ in range(3))
    with pytest.raises(ValidationError, match=r"sobram 6,0 kg de 6,0 kg"):
        shop.inform(first, "7", fixation=fixation)
    shop.inform(first, "6", fixation=fixation)
    # O preço fixado e a liberação são o mesmo produto: sobram 4 kg, não 10.
    with pytest.raises(ValidationError, match=r"sobram 4,0 kg de 10,0 kg"):
        shop.inform(second, "5", release=release)
    shop.inform(second, "4", release=release)
    with pytest.raises(ValidationError, match="sobram 0,0 kg"):
        shop.inform(third, "1", fixation=fixation)
    with pytest.raises(ValidationError, match="Retirar Origem"):
        shop.revoke(release)


def test_the_release_used_first_leaves_nothing_for_the_fixed_price(shop):
    release = shop.released("10")
    fixation = shop.fix("10", release=release)
    shop.released_by_other("50")
    first, second = shop.later_sale("10"), shop.later_sale("10")
    shop.inform(first, "10", release=release)
    with pytest.raises(ValidationError, match="sobram 0,0 kg"):
        shop.inform(second, "10", fixation=fixation)


def test_a_price_fixed_on_the_delivery_needs_released_goods(shop):
    """O que ainda está guardado em nome do cooperado não pode ter sido vendido."""
    receipt = shop.deliver(shop.cacau, "10")
    fixation = shop.fix("10", receipt=receipt)
    shop.released_by_other("50")
    sale = shop.later_sale("10")
    with pytest.raises(ValidationError, match="sobram 0,0 kg liberados"):
        shop.inform(sale, "10", fixation=fixation)
    release = shop.release(shop.cacau, "10")
    shop.inform(sale, "10", fixation=fixation)
    with pytest.raises(ValidationError, match="sobram 0,0 kg"):
        shop.inform(shop.later_sale("10"), "10", release=release)
    with pytest.raises(ValidationError, match="Retirar Origem"):
        shop.revoke(release)


def test_correcting_the_price_does_not_change_who_owned_the_goods(shop):
    """S-11 (24/12/2026): o preço usado numa venda só cai depois de retirar a origem, e ela é informada de novo."""
    release = shop.released("10")
    fixation = shop.fix("10", release=release, title=True)
    sale = shop.later_sale("10")
    origin = shop.inform(sale, "10", fixation=fixation)
    with pytest.raises(ValidationError, match="Retirar Origem"):
        shop.svcs.title_service.cancel_title(fixation.payable_title_id, reason="preço errado")
    shop.svcs.automatic_contribution_service.withdraw_sale_item_origin(origin.id, reason="preço errado")
    shop.svcs.title_service.cancel_title(fixation.payable_title_id, reason="preço errado")
    shop.inform(sale, "10", fixation=shop.fix("10", release=release))
    with pytest.raises(ValidationError, match="Retirar Origem"):
        shop.revoke(release)
    shop.event(sale, DELIVERY, "10", accepted="10")
    assert shop.due() == D("4.00")


# ------------------------------------------------------------------ R33: preço fixado sem produto
def test_a_reversed_delivery_cannot_have_its_price_fixed(shop):
    receipt = shop.deliver(shop.cacau, "10")
    shop.reverse(receipt)
    with pytest.raises(ValidationError, match="não está aceita"):
        shop.fix("10", receipt=receipt, title=True)
    assert shop.payables() == []


def test_a_delivery_with_a_debt_cannot_be_reversed(shop):
    receipt = shop.deliver(shop.cacau, "10")
    fixation = shop.fix("10", receipt=receipt, title=True)
    with pytest.raises(ValidationError, match=r"R\$ 50,00 a pagar.*Cancele antes o título"):
        shop.reverse(receipt)
    shop.svcs.title_service.cancel_title(fixation.payable_title_id, reason="entrega errada")
    shop.reverse(receipt)
    assert shop.payables() == []


def test_a_price_without_debt_falls_with_the_reversed_delivery(shop):
    receipt = shop.deliver(shop.cacau, "10")
    fixation = shop.fix("10", receipt=receipt)
    shop.reverse(receipt)
    row = next(f for f in shop.svcs.price_fixation_service.list_fixations() if f.id == fixation.id)
    assert (row.status, row.notes) == ("CANCELLED", "Entrega estornada: Entrega errada")


@pytest.mark.parametrize("delivery_first", [True, False])
def test_the_same_goods_never_become_two_debts(shop, delivery_first):
    receipt = shop.deliver(shop.cacau, "10")
    release = shop.release(shop.cacau, "10")  # não cita a entrega
    proofs = [{"receipt": receipt}, {"release": release}]
    first, second = proofs if delivery_first else reversed(proofs)
    shop.fix("10", title=True, **first)
    with pytest.raises(ValidationError, match=r"só faltam 0,0 kg"):
        shop.fix("10", title=True, **second)
    assert shop.payables() == [D("50.00")]


def test_a_second_delivery_can_have_its_own_price(shop):
    receipt = shop.deliver(shop.cacau, "10")
    shop.fix("10", receipt=receipt, title=True)
    shop.deliver(shop.cacau, "4")
    release = shop.release(shop.cacau, "14")
    with pytest.raises(ValidationError, match=r"só faltam 4,0 kg"):
        shop.fix("5", release=release, title=True)
    shop.fix("4", release=release, title=True)
    assert sum(shop.payables()) == D("70.00")


@pytest.mark.parametrize("release_first", [True, False])
def test_reversing_another_delivery_never_leaves_two_debts(shop, release_first):
    """Duas entregas de 10 kg, 20 kg com preço: estornar uma deixaria R$ 100,00 a pagar por 10 kg."""
    receipts = [shop.deliver(shop.cacau, "10"), shop.deliver(shop.cacau, "10")]
    release = shop.release(shop.cacau, "10")
    proofs = [{"release": release}, {"receipt": receipts[0]}]
    fixed = [shop.fix("10", title=True, **proof) for proof in (proofs if release_first else reversed(proofs))]
    with pytest.raises(ValidationError, match=r"20,0 kg deste produto com preço fixado.*só 10,0 kg"):
        shop.reverse(receipts[1])
    assert shop.payables() == [D("50.00"), D("50.00")]
    on_release = next(f for f in fixed if f.custody_authorization_id)
    shop.svcs.title_service.cancel_title(on_release.payable_title_id, reason="entrega errada")
    shop.reverse(receipts[1])
    assert shop.payables() == [D("50.00")]


def test_a_delivery_without_price_can_be_reversed(shop):
    priced, plain = shop.deliver(shop.cacau, "10"), shop.deliver(shop.cacau, "10")
    shop.fix("10", receipt=priced, title=True)
    shop.reverse(plain)
    assert shop.payables() == [D("50.00")]


def test_a_price_needs_a_delivery_or_a_release(shop):
    with pytest.raises(ValidationError, match="liberação de custódia ou a entrega"):
        shop.fix("500", title=True)
    assert shop.payables() == []


# ------------------------------------------------------------------ provas oferecidas na tela
def test_only_proofs_with_something_left_are_offered(shop):
    release = shop.released("10")
    spent = shop.released("3")
    fixation = shop.fix("6", release=release)
    service = shop.svcs.automatic_contribution_service

    def offered():
        rows = service.list_origin_proofs(member_id=shop.member, product_id=shop.cacau)
        return {(r.kind, r.id): (r.available_quantity, r.total_quantity) for r in rows}

    shop.inform(shop.later_sale("3"), "3", release=spent)
    assert offered() == {("custody", release.id): (D(10), D(10)), ("fixation", fixation.id): (D(6), D(6))}
    shop.inform(shop.later_sale("8"), "8", release=release)
    assert offered() == {("custody", release.id): (D(2), D(10)), ("fixation", fixation.id): (D(2), D(6))}
    assert service.list_origin_proofs(member_id=shop.other[0], product_id=shop.cacau) == []


def test_the_same_command_after_a_withdrawal_is_refused(shop):
    release = shop.released("10")
    sale = shop.later_sale("10")
    command = {
        "command_id": str(uuid4()), "sale_item_id": sale.items[0].id, "member_id": shop.member, "quantity": D(10),
        "custody_authorization_id": release.id,
    }
    service = shop.svcs.automatic_contribution_service
    shop.withdraw(service.register_sale_item_origin(**command))
    with pytest.raises(ValidationError, match="já foi usado"):
        service.register_sale_item_origin(**command)
