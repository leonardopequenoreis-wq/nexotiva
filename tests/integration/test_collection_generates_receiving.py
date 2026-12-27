# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 etapa 4 (Inc 128): coleta concluída gera o recebimento preenchido.

A coleta concluída vira uma **proposta** de recebimento (situação pendente) com cooperado, produto,
quantidade efetiva e data da coleta; a conferência continua separada. Uma coleta gera no máximo um
recebimento, e repetir o pedido não cria outro.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    CollectionPointCreateDTO,
    CollectionScheduleCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import CollectionScheduleModel, ReceivingModel

Q = Decimal


def _login(role: UserRole = UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    )


def _setup(*, days_ago: int = 2, direction: str = "COLLECTION", with_product: bool = True):
    _login()
    svcs = build_application_services()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtor Bento", community="Ramal 3"))
    other = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Célia", community="Ramal 3"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Castanha", default_unit="kg", category="Extrativismo")
    )
    point = svcs.logistics_service.create_collection_point(
        CollectionPointCreateDTO(name="Barracão do Ramal 3", community="Ramal 3")
    )
    sched = svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=point.id,
            scheduled_date=date.today() - timedelta(days=days_ago),
            planned_quantity=Q("200.000"),
            unit="kg",
            direction=direction,
            product_id=product.id if with_product else None,
        )
    )
    return svcs, member, other, product, sched


def _receivings(db_session) -> list[ReceivingModel]:
    db_session.expire_all()
    return list(db_session.execute(select(ReceivingModel)).scalars())


def test_completed_collection_becomes_one_prefilled_pending_receiving(db_session):
    svcs, member, _other, product, sched = _setup()
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))

    out = svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    assert out.receiving_id is not None
    rows = _receivings(db_session)
    assert len(rows) == 1
    r = rows[0]
    assert r.id == out.receiving_id
    assert r.status == ReceivingStatus.PENDING.value
    assert (r.member_id, r.product_id, r.unit) == (member.id, product.id, "kg")
    assert Decimal(str(r.net_quantity)) == Q("150.000")
    assert r.occurred_on == sched.scheduled_date
    assert r.origin_description == "Ponto de coleta: Barracão do Ramal 3"

    # Repetir o pedido devolve o mesmo recebimento, sem criar outro.
    again = svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    assert again.receiving_id == out.receiving_id
    assert len(_receivings(db_session)) == 1
    listed = svcs.logistics_service.list_schedules()
    assert [s.receiving_id for s in listed if s.id == sched.id] == [out.receiving_id]

    # A conferência continua separada e funciona normalmente.
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=r.id, command_id=str(uuid4()), expected_version=r.version,
            accepted_quantity=Q("150.000"),
        )
    )
    assert _receivings(db_session)[0].status == ReceivingStatus.ACCEPTED.value


@pytest.mark.parametrize("ahead", [1, 2])
def test_a_collection_done_before_the_planned_day_enters_today(db_session, ahead):
    """X-07 (27/12/2026): com a data de amanhã, o produto que já chegou não poderia sair hoje."""
    svcs, member, _other, _product, sched = _setup(days_ago=-ahead)
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    (row,) = _receivings(db_session)
    assert (row.occurred_on, row.accepted_quantity) == (date.today(), None)


def test_the_receipt_keeps_the_day_the_collection_was_completed(db_session):
    """Achado do juiz: gerar o recebimento dias depois da conclusão não muda o dia em que o produto chegou."""
    svcs, member, _other, _product, sched = _setup(days_ago=0)
    done = svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    assert done.collected_on == date.today()
    row = db_session.get(CollectionScheduleModel, sched.id)
    row.updated_at -= timedelta(days=3)
    db_session.commit()
    svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id, notes="Barco atrasou")
    (receipt,) = _receivings(db_session)
    assert receipt.occurred_on == date.today() - timedelta(days=3)


def test_other_member_cannot_take_the_same_collection(db_session):
    svcs, member, other, _product, sched = _setup()
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    with pytest.raises(ValidationError, match="já gerou"):
        svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=other.id)
    assert len(_receivings(db_session)) == 1


def test_interrupted_link_is_completed_on_retry(db_session):
    svcs, member, _other, _product, sched = _setup()
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    out = svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    # Simula queda entre gravar o recebimento e ligá-lo à coleta.
    row = db_session.get(CollectionScheduleModel, sched.id)
    row.receiving_id = None
    db_session.commit()

    _login()  # outro operador retoma
    again = svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    assert again.receiving_id == out.receiving_id
    assert len(_receivings(db_session)) == 1


@pytest.mark.parametrize(
    ("kwargs", "complete", "match"),
    [
        ({}, None, "precisa estar concluída"),
        ({}, "cancel", "precisa estar concluída"),
        ({"direction": "DISPATCH"}, Q("150.000"), "coleta"),
        ({"with_product": False}, Q("150.000"), "produto"),
        ({}, Q("0.000"), "quantidade efetiva"),
    ],
)
def test_only_completed_collections_with_product_and_quantity(db_session, kwargs, complete, match):
    svcs, member, _other, _product, sched = _setup(**kwargs)
    if complete == "cancel":
        svcs.logistics_service.cancel_schedule(sched.id, "Estrada interditada")
    elif complete is not None:
        svcs.logistics_service.complete_schedule(sched.id, complete)
    with pytest.raises(ValidationError, match=match):
        svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    assert _receivings(db_session) == []


def test_late_collection_still_requires_the_delay_reason(db_session):
    svcs, member, _other, _product, sched = _setup(days_ago=40)
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    with pytest.raises(ValidationError, match="motivo do atraso"):
        svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    out = svcs.logistics_service.create_receiving_from_collection(
        sched.id, member_id=member.id, notes="Ramal alagado; coleta só registrada agora."
    )
    assert out.receiving_id is not None


@pytest.mark.parametrize("role", [UserRole.CONSULTA, UserRole.FINANCEIRO])
def test_roles_without_receiving_permission_cannot_generate(db_session, role):
    svcs, member, _other, _product, sched = _setup()
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    _login(role)
    with pytest.raises(PermissionDeniedError):
        svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    assert _receivings(db_session) == []


def test_field_technician_can_generate(db_session):
    svcs, member, _other, _product, sched = _setup()
    svcs.logistics_service.complete_schedule(sched.id, Q("150.000"))
    _login(UserRole.TECNICO)
    out = svcs.logistics_service.create_receiving_from_collection(sched.id, member_id=member.id)
    assert out.receiving_id is not None
