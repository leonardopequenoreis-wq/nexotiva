# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para a atomicidade e consistência transacional da outbox de sincronização."""

from datetime import date

from sqlalchemy import select

from coopera.application.sync.contracts import SyncOperation
from coopera.domain.entities import Member, Product
from coopera.infrastructure.database.models import SyncEventModel
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def test_member_creation_and_update_records_outbox_events_atomically(db_session):
    member_repo = MemberRepository(session=db_session)
    sync_repo = SyncEventRepository(session=db_session)

    # 1. Criação de novo cooperado
    member = Member(
        name="Raimundo Nonato",
        internal_code="COOP-RN-01",
        cpf="111.222.333-44",
        community="Vila do Acará",
        admission_date=date(2025, 2, 10),
    )
    saved_member = member_repo.add(member)

    # Verifica se o evento de outbox foi gravado na mesma transação
    events = sync_repo.get_events_since(since_sequence=0)
    assert len(events) == 1
    ev_create = events[0]
    assert ev_create.entity_type == "Member"
    assert ev_create.entity_id == saved_member.id
    assert ev_create.operation == SyncOperation.CREATE
    assert ev_create.sequence == 1
    assert ev_create.base_version == 0
    assert ev_create.new_version == 1
    assert ev_create.payload["name"] == "Raimundo Nonato"

    # 2. Atualização do cooperado
    saved_member.phone = "91988887777"
    saved_member.mark_updated()
    updated_member = member_repo.update(saved_member)

    events_after_update = sync_repo.get_events_since(since_sequence=0)
    assert len(events_after_update) == 2
    ev_update = events_after_update[1]
    assert ev_update.entity_type == "Member"
    assert ev_update.entity_id == updated_member.id
    assert ev_update.operation == SyncOperation.UPDATE
    assert ev_update.sequence == 2
    assert ev_update.base_version == 1
    assert ev_update.new_version == 2
    assert ev_update.payload["phone"] == "91988887777"


def test_outbox_transaction_rollback_prevents_orphan_events(db_session):
    product_repo = ProductRepository(session=db_session)

    product = Product(
        name="Castanha do Brasil em Casca",
        code="CAST-01",
        category="Castanha",
        default_unit="kg",
    )

    # Adiciona na sessão mas força rollback em vez de commit
    model = product_repo._to_model(product)
    db_session.add(model)
    product_repo.record_sync_event(
        entity_type="Product",
        entity_id=product.id,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        payload={"name": product.name, "code": product.code},
    )
    db_session.rollback()

    # Nenhum evento órfão deve existir na outbox
    stmt = select(SyncEventModel)
    saved_events = db_session.execute(stmt).scalars().all()
    assert len(saved_events) == 0
