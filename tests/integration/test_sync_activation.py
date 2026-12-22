# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para a ativação inicial do Hub e corte causal G1 (ACT-01 a ACT-07)."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from coopera.application.sync.activation_service import (
    ActivationStateError,
    SyncActivationService,
)
from coopera.domain.entities import Member
from coopera.domain.value_objects import RevisionKind, SyncGenerationStatus, SyncOperation
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncLegacySequenceCounterModel,
    SyncOriginStateModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def test_act_01_initial_hub_activation_success(db_session):
    """ACT-01: Ativação inicial do Hub cria G1, metadados singleton e estado inicial."""
    dev_id = "hub-device-01"
    svc = SyncActivationService(session=db_session)

    g1_id = svc.execute_initial_hub_activation(dev_id)
    assert g1_id is not None

    # Singleton sync_dataset_metadata
    meta = db_session.execute(select(SyncDatasetMetadataModel).where(SyncDatasetMetadataModel.id == 1)).scalar_one()
    assert meta.id == 1
    assert meta.current_generation_id == g1_id

    # G1 criada como ACTIVE
    gen = db_session.execute(select(SyncGenerationModel).where(SyncGenerationModel.generation_id == g1_id)).scalar_one()
    assert gen.generation_number == 1
    assert gen.status == SyncGenerationStatus.ACTIVE.value
    assert gen.parent_generation_id is None
    assert gen.baseline_state_hash is not None


def test_act_02_activation_seeds_baseline_entity_heads(db_session):
    """ACT-02: Ativação projeta entidades de negócio preexistentes e semeia heads BASELINE."""
    dev_id = "hub-device-01"
    member_repo = MemberRepository(session=db_session)
    member = member_repo.add(Member(name="Maria Silva", internal_code="MS-01", cpf="123.456.789-00", admission_date=date(2025, 1, 1)))

    svc = SyncActivationService(session=db_session)
    g1_id = svc.execute_initial_hub_activation(dev_id)

    # Verifica head semeada para o cooperado
    head = db_session.execute(
        select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == g1_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == member.id,
        )
    ).scalar_one()

    assert head.revision_kind == RevisionKind.BASELINE.value
    assert head.origin_device_id is None
    assert head.event_id is None
    assert head.sequence == 0
    assert head.state_hash is not None


def test_act_03_activation_preserves_legacy_counter_frontier(db_session):
    """ACT-03: Contador legado 52 é adotado como last_sequence e marcas d'água iniciais."""
    dev_id = "hub-device-01"

    # Simula contador legado em 52
    db_session.add(SyncLegacySequenceCounterModel(source_device_id=dev_id, last_sequence=52))
    db_session.commit()

    svc = SyncActivationService(session=db_session)
    g1_id = svc.execute_initial_hub_activation(dev_id)

    # Contador v0.9 generation-aware inicializado em 52
    counter = db_session.execute(
        select(SyncSequenceCounterModel).where(
            SyncSequenceCounterModel.sync_generation_id == g1_id,
            SyncSequenceCounterModel.origin_device_id == dev_id,
        )
    ).scalar_one()
    assert counter.last_sequence == 52

    # Origin state com watermarks inicializadas em 52
    origin_state = db_session.execute(
        select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == g1_id,
            SyncOriginStateModel.origin_device_id == dev_id,
        )
    ).scalar_one()
    assert origin_state.baseline_frontier_sequence == 52
    assert origin_state.last_applied_contiguous_sequence == 52
    assert origin_state.custody_contiguous_sequence == 52
    assert origin_state.highest_seen_sequence == 52


def test_act_04_activation_fails_closed_if_singleton_already_exists(db_session):
    """ACT-04: Ativação falha fechada se sync_dataset_metadata já contiver um dataset registrado."""
    dev_id = "hub-device-01"
    now = datetime.now(UTC)

    # Dataset pré-existente
    db_session.add(SyncDatasetMetadataModel(id=1, dataset_id="ds-preexist", current_generation_id="gen-pre", created_at_utc=now, updated_at_utc=now))
    db_session.commit()

    svc = SyncActivationService(session=db_session)
    with pytest.raises(ActivationStateError, match="já contém registro de dataset"):
        svc.execute_initial_hub_activation(dev_id)


def test_act_05_activation_fails_closed_on_corrupt_legacy_counter(db_session):
    """ACT-05: Inconsistência entre contador legado e max sequence do journal falha fechada."""
    dev_id = "hub-device-01"
    now = datetime.now(UTC)

    # Journal contém sequence 10, mas contador legado marca apenas 5
    db_session.add(SyncLegacySequenceCounterModel(source_device_id=dev_id, last_sequence=5))
    db_session.add(
        SyncEventModel(
            event_id="ev-leg-10",
            origin_device_id=dev_id,
            sequence=10,
            protocol_version=0,
            sync_generation_id=None,
            entity_type="Member",
            entity_id="m-1",
            operation="CREATE",
            base_version=0,
            new_version=1,
            payload_json="{}",
            created_at_utc=now,
        )
    )
    db_session.commit()

    svc = SyncActivationService(session=db_session)
    with pytest.raises(ActivationStateError, match="Inconsistência causal detectada"):
        svc.execute_initial_hub_activation(dev_id)


def test_act_06_activation_failure_rolls_back_atomically(db_session):
    """ACT-06: Falha durante a ativação executa rollback total, sem deixar registros órfãos."""
    dev_id = "hub-device-01"
    now = datetime.now(UTC)

    # Força erro de inconsistência
    db_session.add(SyncLegacySequenceCounterModel(source_device_id=dev_id, last_sequence=1))
    db_session.add(
        SyncEventModel(
            event_id="ev-leg-2",
            origin_device_id=dev_id,
            sequence=5,
            protocol_version=0,
            sync_generation_id=None,
            entity_type="Member",
            entity_id="m-1",
            operation="CREATE",
            base_version=0,
            new_version=1,
            payload_json="{}",
            created_at_utc=now,
        )
    )
    db_session.commit()

    svc = SyncActivationService(session=db_session)
    with pytest.raises(ActivationStateError):
        svc.execute_initial_hub_activation(dev_id)

    # Verifica ausência de singleton e gerações
    meta_rows = db_session.execute(select(SyncDatasetMetadataModel)).scalars().all()
    gen_rows = db_session.execute(select(SyncGenerationModel)).scalars().all()
    assert len(meta_rows) == 0
    assert len(gen_rows) == 0


def test_act_07_first_event_after_activation_receives_legacy_plus_one(db_session):
    """ACT-07: Primeiro evento gravado após ativação recebe sequence = legacy_counter + 1."""
    dev_id = "hub-device-01"
    db_session.add(SyncLegacySequenceCounterModel(source_device_id=dev_id, last_sequence=52))
    db_session.commit()

    svc = SyncActivationService(session=db_session)
    g1_id = svc.execute_initial_hub_activation(dev_id)

    # Grava evento após ativação
    sync_repo = SyncEventRepository(session=db_session)
    ev = sync_repo.record_event(
        entity_type="Member",
        entity_id="mem-post-act",
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        raw_payload={"name": "Novo Pós Ativação"},
        source_device_id=dev_id,
        session=db_session,
    )
    db_session.commit()

    assert ev.sequence == 53
    # Verifica que o evento foi gravado na geração G1 com protocol_version = 1
    ev_row = db_session.execute(select(SyncEventModel).where(SyncEventModel.event_id == ev.event_id)).scalar_one()
    assert ev_row.protocol_version == 1
    assert ev_row.sync_generation_id == g1_id
    assert ev_row.sequence == 53
