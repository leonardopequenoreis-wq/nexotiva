# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conferência permanente do estoque contra um modelo independente (etapa 6, 22/12/2026).

O modelo é de propósito simples: cada quilo está em um só lugar (custódia de alguém, estoque próprio,
com o comprador, recusado sem destino). Ele não usa nenhuma função de cálculo do programa. A cada
operação sorteada, o que o programa mostra tem de ser igual ao modelo; e o que o modelo diz ser
impossível tem de ser recusado sem mudar nada.
"""

import random
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    CustodyAuthorizationCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    PhysicalCountItemDTO,
    SaleDeliveryCreateDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import MovementType, RejectionDestination, SaleDeliveryType
from tests.integration.test_numbers_on_paper_r6 import _Coop

TODAY = date.today()
ZERO = Decimal("0.000")
GRAM = Decimal("0.001")


@dataclass
class _Lot:
    id: str
    version: int
    member: str
    kilos: Decimal
    valid: bool = True


@dataclass
class _Release:
    id: str
    member: str
    kilos: Decimal
    active: bool = True


@dataclass
class _Delivery:
    id: str
    kilos: Decimal
    accepted: Decimal | None = None
    undestined: Decimal = ZERO
    settled: Decimal = ZERO  # recusado que já voltou ou se perdeu; não se desfaz com o aceite
    returned_after: bool = False


@dataclass
class _Sale:
    id: str
    item: str
    kilos: Decimal
    with_buyer: Decimal
    active: bool = True
    has_return: bool = False
    deliveries: list[_Delivery] = field(default_factory=list)

    @property
    def undestined(self):
        return sum((d.undestined for d in self.deliveries), ZERO)

    @property
    def waiting(self):
        return [d for d in self.deliveries if d.accepted is None]


class _Model:
    """Sorteia, aplica no programa e no modelo, e compara."""

    def __init__(self, seed):
        self.rng = random.Random(seed)  # noqa: S311 - sorteio de teste, repetível pela semente
        self.coop = _Coop()
        self.svcs = self.coop.svcs
        self.product = self.coop.product("Castanha")
        self.members = {self.coop.member: self.coop.origin}
        for name in ("Beto", "Célia"):
            member = self.svcs.member_service.create_member(MemberCreateDTO(name=name, community="Vila")).id
            self.members[member] = self.svcs.receiving_service.create_origin(member, "Ramal").id
        self.own = ZERO
        self.custody = dict.fromkeys(self.members, ZERO)
        self.lots, self.releases, self.sales = [], [], []
        self.history, self.refused = [], 0

    # --- sorteio ---
    def kilos(self, limit):
        """Quantidade até ``limit``; uma em cada seis vezes, um grama a mais do que cabe."""
        if limit <= 0 or self.rng.random() < 1 / 6:
            return max(limit, ZERO) + GRAM
        if self.rng.random() < 0.3:
            return limit
        return max(GRAM, (limit * Decimal(self.rng.randint(1, 999)) / 1000).quantize(GRAM))

    def pick(self, items):
        items = list(items)
        return self.rng.choice(items) if items else None

    def attempt(self, possible, call):
        """Executa e exige sucesso ou recusa, conforme o modelo. Devolve o resultado, ou None."""
        refusal = result = None
        try:
            result = call()
        except ValidationError as exc:
            refusal = exc
        assert (refusal is None) == possible, f"possível={possible}, recusa={refusal}\n{self.trail()}"
        self.refused += refusal is not None
        return result

    def trail(self):
        return "\n".join(self.history[-12:])

    # --- operações ---
    def deliver(self):
        member = self.pick(self.members)
        kilos = Decimal(self.rng.randint(1, 200_000)) / 1000
        accepted = kilos if self.rng.random() < 0.7 else (kilos / 2).quantize(GRAM)
        self.history.append(f"entrega de {kilos}, aceito {accepted}")
        service = self.svcs.receiving_service
        row = service.submit_proposal(
            ReceivingProposalDTO(
                command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=member, origin_id=self.members[member],
                product_id=self.product, unit="kg", measurement_mode="DIRECT", occurred_on=TODAY,
                measured_quantity=kilos,
            )
        )
        row = service.confirm(ReceivingDecisionDTO(row.id, str(uuid4()), row.version, accepted, "Umidade"))
        self.lots.append(_Lot(row.id, row.version, member, accepted))
        self.custody[member] += accepted

    def reverse(self):
        lot = self.pick(x for x in self.lots if x.valid)
        if lot is None:
            return
        self.history.append(f"estorno da entrega de {lot.kilos}; em custódia {self.custody[lot.member]}")
        done = self.attempt(
            self.custody[lot.member] >= lot.kilos,
            lambda: self.svcs.receiving_service.reverse(lot.id, str(uuid4()), lot.version, "Peso errado"),
        )
        if done is not None:
            lot.valid = False
            self.custody[lot.member] -= lot.kilos

    def release(self):
        member = self.pick(self.members)
        kilos = self.kilos(self.custody[member])
        self.history.append(f"liberação de {kilos}; em custódia {self.custody[member]}")
        done = self.attempt(
            kilos <= self.custody[member],
            lambda: self.svcs.custody_authorization_service.authorize_release(
                CustodyAuthorizationCreateDTO(
                    member_id=member, product_id=self.product, quantity=kilos, unit="kg", authorization_date=TODAY,
                    document_reference="Termo", command_id=str(uuid4()),
                )
            ),
        )
        if done is not None:
            self.releases.append(_Release(done.id, member, kilos))
            self.custody[member] -= kilos
            self.own += kilos

    def revoke(self):
        release = self.pick(x for x in self.releases if x.active)
        if release is None:
            return
        self.history.append(f"revogação de {release.kilos}; próprio {self.own}")
        done = self.attempt(
            self.own >= release.kilos,
            lambda: self.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Desistiu"),
        )
        if done is not None:
            release.active = False
            self.own -= release.kilos
            self.custody[release.member] += release.kilos

    def sell(self):
        kilos = self.kilos(self.own)
        self.history.append(f"venda de {kilos}; próprio {self.own}")
        done = self.attempt(kilos <= self.own, lambda: self.coop.sell(self.product, kilos, "5"))
        if done is not None:
            self.sales.append(_Sale(done.id, done.items[0].id, kilos, kilos))
            self.own -= kilos

    def _event(self, sale, kind, kilos, accepted=None):
        return self.svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                command_id=str(uuid4()), sale_id=sale.id, sale_item_id=sale.item, delivery_type=kind,
                quantity=kilos, delivery_date=TODAY, accepted_quantity=accepted,
            )
        )

    def give_back(self):
        sale = self.pick(x for x in self.sales if x.active)
        if sale is None:
            return
        kilos = self.kilos(sale.with_buyer)
        self.history.append(f"devolução de {kilos}; com o comprador {sale.with_buyer}, sem aceite {len(sale.waiting)}")
        done = self.attempt(
            kilos <= sale.with_buyer and not sale.waiting,
            lambda: self._event(sale, SaleDeliveryType.RETURN, kilos),
        )
        if done is not None:
            sale.with_buyer -= kilos
            self.own += kilos
            sale.has_return = True
            for delivery in sale.deliveries:
                delivery.returned_after = True

    def deliver_again(self):
        # A parte recusada pode ser reposta mesmo antes de ter destino.
        sale = self.pick(x for x in self.sales if x.active and x.with_buyer < x.kilos)
        if sale is None:
            return
        limit = min(self.own, sale.kilos - sale.with_buyer)
        kilos = self.kilos(limit)
        accepted = self.rng.choice([None, kilos, (kilos / 3).quantize(GRAM)])
        self.history.append(f"nova entrega de {kilos}, aceito {accepted}; limite {limit}")
        done = self.attempt(
            kilos <= limit, lambda: self._event(sale, SaleDeliveryType.DELIVERY, kilos, accepted)
        )
        if done is not None:
            sale.deliveries.append(_Delivery(done.id, kilos))
            self.own -= kilos
            sale.with_buyer += kilos
            if accepted is not None:
                self._accepted(sale, sale.deliveries[-1], accepted)

    @staticmethod
    def _accepted(sale, delivery, accepted):
        delivery.accepted = accepted
        delivery.undestined = delivery.kilos - delivery.settled - accepted
        sale.with_buyer -= delivery.undestined

    def accept(self):
        sale = self.pick(x for x in self.sales if x.active and x.waiting)
        if sale is None:
            return
        delivery = sale.waiting[0]
        limit = delivery.kilos - delivery.settled
        accepted = self.rng.choice([limit, self.kilos(delivery.kilos)])
        self.history.append(f"aceite de {accepted} em {delivery.kilos}, {delivery.settled} já com destino")
        done = self.attempt(
            accepted == limit or (accepted < limit and not delivery.returned_after),
            lambda: self.svcs.sale_delivery_service.register_acceptance(delivery.id, accepted),
        )
        if done is not None:
            self._accepted(sale, delivery, accepted)

    def undo(self):
        sale = self.pick(x for x in self.sales if x.active and len(x.waiting) < len(x.deliveries))
        if sale is None:
            return
        delivery = self.pick(d for d in sale.deliveries if d.accepted is not None)
        self.history.append(f"desfazer aceite de {delivery.accepted} em {delivery.kilos}; sem destino {delivery.undestined}")
        done = self.attempt(
            not (delivery.undestined and sale.has_return),
            lambda: self.svcs.sale_delivery_service.undo_acceptance(delivery.id, reason="Ensaio"),
        )
        if done is not None:
            sale.with_buyer += delivery.undestined
            delivery.accepted, delivery.undestined = None, ZERO

    def destine(self):
        sale = self.pick(x for x in self.sales if x.active and x.undestined > 0)
        if sale is None:
            return
        delivery = self.pick(d for d in sale.deliveries if d.undestined > 0)
        kilos = self.kilos(delivery.undestined)
        where = self.rng.choice([RejectionDestination.RETURNED_TO_STOCK, RejectionDestination.LOSS_OR_DISCARD])
        self.history.append(f"destino {where.value} de {kilos}; recusado {delivery.undestined}")
        done = self.attempt(
            kilos <= delivery.undestined,
            lambda: self.svcs.sale_delivery_service.register_rejection_destination(
                command_id=str(uuid4()), delivery_id=delivery.id, destination=where, quantity=kilos,
                destination_date=TODAY,
            ),
        )
        if done is not None:
            delivery.undestined -= kilos
            delivery.settled += kilos
            if where is RejectionDestination.RETURNED_TO_STOCK:
                self.own += kilos

    def cancel(self):
        sale = self.pick(x for x in self.sales if x.active)
        if sale is None:
            return
        self.history.append(f"cancelar venda; com o comprador {sale.with_buyer}, sem destino {sale.undestined}")
        done = self.attempt(sale.undestined == 0, lambda: self.svcs.sale_service.cancel_sale(sale.id) or True)
        if done is not None:
            sale.active = False
            self.own += sale.with_buyer

    def lose(self):
        kilos = self.kilos(self.own)
        self.history.append(f"perda de {kilos}; próprio {self.own}")
        done = self.attempt(
            kilos <= self.own,
            lambda: self.svcs.inventory_service.register_movement(
                InventoryMovementCreateDTO(self.product, MovementType.EXIT_LOSS, kilos, "kg", notes="Chuva")
            ),
        )
        if done is not None:
            self.own -= kilos

    def count(self):
        counted = Decimal(self.rng.randint(0, 150_000)) / 1000
        self.history.append(f"contagem {counted}; próprio {self.own}")
        self.svcs.inventory_service.apply_physical_count(
            command_id=str(uuid4()), items=[PhysicalCountItemDTO(self.product, counted)], count_date=TODAY,
            reason="Conferência",
        )
        self.own = counted

    # --- conferência ---
    def compare(self):
        custody = sum(self.custody.values(), ZERO)
        balance = self.svcs.inventory_service.get_product_balance(self.product)
        (row,) = self.svcs.inventory_service.get_stock_position()
        shown = dict.fromkeys(self.members, ZERO)
        for position in self.svcs.receiving_service.custody_position():
            shown[position.member_id] += position.quantity
        assert (balance.own_balance, balance.custody_balance, balance.balance) == (
            self.own, custody, self.own + custody,
        ), self.trail()
        assert row == balance, self.trail()
        assert balance.total_entries - balance.total_exits == balance.balance, self.trail()
        assert shown == self.custody, self.trail()
        assert self.svcs.receiving_service.custody_differences() == [], self.trail()
        for sale in self.sales:
            if sale.active:
                (item,) = self.svcs.sale_delivery_service.get_delivery_summary(sale.id)
                assert item.net_delivered_quantity == sale.with_buyer, self.trail()


OPERATIONS = {
    "deliver": 5, "release": 6, "sell": 5, "give_back": 4, "deliver_again": 5, "accept": 5, "destine": 4, "undo": 3,
    "cancel": 2, "reverse": 2, "revoke": 2, "lose": 1, "count": 1,
}


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_every_kilo_is_in_exactly_one_place(db_session, seed):
    model = _Model(seed)
    model.deliver()
    for step in range(90):
        name = model.rng.choices(list(OPERATIONS), weights=OPERATIONS.values())[0]
        model.history.append(f"[semente {seed}, passo {step}] {name}")
        getattr(model, name)()
        model.compare()
    check = BooksCheckService().run()
    assert check.problems == 0, check.as_text()
    assert model.refused >= 5  # o sorteio também tentou o que não pode
