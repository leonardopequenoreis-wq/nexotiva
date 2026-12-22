# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de consistência estrita entre cabeças causais e o estado do negócio (HEADCONS-01 a HEADCONS-06)."""

import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.activation_service import SyncActivationService, extract_entity_dict
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.projections import project_sync_payload
from coopera.domain.entities import Member
from coopera.domain.exceptions import SyncHeadMismatchError
from coopera.domain.value_objects import RevisionKind
from coopera.infrastructure.database.models import (
    Base,
    MemberModel,
    SyncEntityHeadModel,
    SyncEventModel,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository


@pytest.fixture
def clean_engine():
    """Engine SQLite em memória com schema v0.9 completo."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return engine


def test_headcons_01_baseline_heads_match_business_state(clean_engine):
    """HEADCONS-01: Imediatamente após ativação G1, toda entidade viva possui BASELINE head consistente."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-headcons-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado Baseline", cpf="123.123.123-12", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as session:
        m_model = session.get(MemberModel, m_id)
        projected = project_sync_payload("Member", extract_entity_dict(m_model))
        expected_hash = hashlib.sha256(jcs_canonical_bytes(projected)).hexdigest()

        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "Member",
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        assert head.revision_kind == RevisionKind.BASELINE.value
        assert head.entity_version == m_model.version
        assert head.state_hash == expected_hash
        assert head.sequence == 0
        assert head.event_id is None
        assert head.origin_device_id is None


def test_headcons_02_update_produces_matching_event_head(clean_engine):
    """HEADCONS-02: Após UPDATE local, o cabeçote torna-se EVENT com hash e versão correspondentes."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-headcons-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado V1", cpf="123.123.123-12", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Cooperado V2"
        repo.update(m)

    with session_factory() as session:
        m_model = session.get(MemberModel, m_id)
        projected = project_sync_payload("Member", extract_entity_dict(m_model))
        expected_hash = hashlib.sha256(jcs_canonical_bytes(projected)).hexdigest()

        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        assert head.revision_kind == RevisionKind.EVENT.value
        assert head.entity_version == 2
        assert head.state_hash == expected_hash


def test_headcons_03_delete_produces_matching_event_head(clean_engine):
    """HEADCONS-03: Após DELETE local, o cabeçote torna-se EVENT com soft delete projetado."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-headcons-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado V1", cpf="123.123.123-12", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.deleted_at = datetime.now(UTC)
        repo.update(m)

    with session_factory() as session:
        m_model = session.get(MemberModel, m_id)
        projected = project_sync_payload("Member", extract_entity_dict(m_model))
        expected_hash = hashlib.sha256(jcs_canonical_bytes(projected)).hexdigest()

        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        assert head.revision_kind == RevisionKind.EVENT.value
        assert head.entity_version == 2
        assert head.state_hash == expected_hash


def test_headcons_04_direct_head_corruption_detected_before_mutation(clean_engine):
    """HEADCONS-04: Corrupção direta no cabeçote é detectada antes da mutação de negócio."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-headcons-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado V1", cpf="123.123.123-12", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Corrompe head
    with session_factory() as session:
        session.execute(text("UPDATE sync_entity_heads SET state_hash = 'corrompido' WHERE entity_id = :id"), {"id": m_id})
        session.commit()

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Novo Nome"
        with pytest.raises(SyncHeadMismatchError):
            repo.update(m)


def test_headcons_05_direct_business_row_mutation_fails_closed(clean_engine):
    """HEADCONS-05: Mutação direta no registro de negócio fora do repositório causa fail-closed na próxima sincronização."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-headcons-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado V1", cpf="123.123.123-12", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Modifica o banco diretamente via SQL puro (sem atualizar a cabeça causal)
    with session_factory() as session:
        session.execute(text("UPDATE members SET name = 'Modificado Por Fora' WHERE id = :id"), {"id": m_id})
        session.commit()

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Nova Tentativa Oficial"
        # Deve falhar porque o hash do estado no banco diverge da cabeça causal registrada
        with pytest.raises(SyncHeadMismatchError):
            repo.update(m)


def test_headcons_06_distinct_events_same_state_retain_committed_identity(clean_engine):
    """HEADCONS-06: Duas identidades de evento distintas gerando mesmo estado semântico preservam event_id no cabeçote."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-headcons-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.add(Member(id=m_id, name="Estado A", version=1))

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Estado B"
        repo.update(m)

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Estado A"  # Volta para o mesmo nome mas nova versão e novo evento
        repo.update(m)

    with session_factory() as session:
        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        last_ev = session.execute(
            select(SyncEventModel).where(SyncEventModel.entity_id == m_id).order_by(SyncEventModel.sequence.desc())
        ).scalars().first()

        assert head.event_id == last_ev.event_id
        assert head.sequence == last_ev.sequence
        assert head.entity_version == 3

# Identidade configurada = identidade da ativacao do hub, como no produto (ver identity_helpers).
from tests.integration import identity_helpers  # noqa: E402

configured_identity_follows_hub_activation = identity_helpers.configured_identity_follows_hub_activation
