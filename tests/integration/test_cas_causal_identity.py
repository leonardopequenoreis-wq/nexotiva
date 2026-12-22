# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integridade causal e validação exata de predecessores no CAS de sync_entity_heads.

Cobre CAS-01 a CAS-08 conforme P1-A.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.local_mutation_coordinator import (
    LocalMutationContext,
    LocalSyncMutationCoordinator,
)
from coopera.domain.exceptions import (
    SyncCausalError,
    SyncHeadConcurrentUpdateError,
)
from coopera.domain.value_objects import RevisionKind, SyncOperation
from coopera.infrastructure.database.models import (
    Base,
    MemberModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository


@pytest.fixture
def clean_engine(tmp_path):
    """Engine isolada em arquivo SQLite temporário com schema completo."""
    db_file = tmp_path / "cas_test.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", echo=False)
    Base.metadata.create_all(bind=engine)
    return engine


def _activate_hub(session_factory, dev_id="dev-cas-01"):
    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)
        return gen_id


def test_cas_01_baseline_to_event_transition_succeeds(clean_engine):
    """CAS-01: Transição BASELINE → EVENT tem sucesso validando a identidade completa."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    with session_factory() as s:
        s.add(MemberModel(
            id=m_id, name="Membro Baseline", cpf="111.111.111-11", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        s.commit()

    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        # Verifica que o cabeçote inicial é BASELINE com sequence=0 e nulls
        head = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()
        assert head.revision_kind == RevisionKind.BASELINE.value
        assert head.origin_device_id is None
        assert head.event_id is None
        assert head.sequence == 0

        # Atualiza o membro via MemberRepository
        repo = MemberRepository(session=s, device_id=dev_id)
        member = repo.get_by_id(m_id)
        assert member is not None
        member.name = "Membro Atualizado v2"
        repo.update(member)

        # Verifica avanço para EVENT com predecessor BASELINE verificado
        head_after = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()
        assert head_after.revision_kind == RevisionKind.EVENT.value
        assert head_after.origin_device_id == dev_id
        assert head_after.event_id is not None
        assert head_after.sequence > 0
        assert head_after.entity_version == 2


def test_cas_02_event_to_event_transition_succeeds_exact_predecessor(clean_engine):
    """CAS-02: Transição EVENT → EVENT sucede com casamento estrito do predecessor."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    gen_id = _activate_hub(session_factory, dev_id)

    # 1. Cria entidade (gera primeiro EVENT)
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        from coopera.domain.entities import Member
        m = Member(id=m_id, name="Membro E1", cpf="222.222.222-22", is_active=True)
        repo.add(m)

    with session_factory() as s:
        head_e1 = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()
        assert head_e1.revision_kind == RevisionKind.EVENT.value
        e1_seq = head_e1.sequence
        e1_event_id = head_e1.event_id

        # 2. Atualiza entidade (gera segundo EVENT com predecessor E1)
        repo = MemberRepository(session=s, device_id=dev_id)
        loaded = repo.get_by_id(m_id)
        assert loaded is not None
        loaded.name = "Membro E2"
        repo.update(loaded)

        head_e2 = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()
        assert head_e2.revision_kind == RevisionKind.EVENT.value
        assert head_e2.sequence == e1_seq + 1
        assert head_e2.event_id != e1_event_id
        assert head_e2.entity_version == 2


def test_cas_03_different_predecessor_event_id_rejected(clean_engine):
    """CAS-03: Mesma versão/hash mas event_id predecessor divergente é rejeitado."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        from coopera.domain.entities import Member
        repo.add(Member(id=m_id, name="Membro Original", cpf="333.333.333-33", is_active=True))

    with session_factory() as s:
        head = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()

        coordinator = LocalSyncMutationCoordinator(session=s, device_id=dev_id)
        model = s.get(MemberModel, m_id)

        # Contexto forjado com event_id predecessor incorreto
        bogus_ctx = LocalMutationContext(
            active_generation_id=gen_id,
            local_device_id=dev_id,
            entity_type="Member",
            entity_id=m_id,
            operation=SyncOperation.UPDATE,
            expected_head_kind=head.revision_kind,
            expected_head_version=head.entity_version,
            expected_head_state_hash=head.state_hash,
            expected_head_sequence=head.sequence,
            expected_head_origin_device_id=head.origin_device_id,
            expected_head_event_id=str(uuid.uuid4()),  # Divergente!
            base_version=head.entity_version,
            base_state_hash=head.state_hash,
        )

        with pytest.raises(SyncHeadConcurrentUpdateError):
            coordinator.complete_mutation(bogus_ctx, new_data=model, new_version=2)


def test_cas_04_different_predecessor_origin_rejected(clean_engine):
    """CAS-04: Mesma versão/hash mas origin_device_id predecessor divergente é rejeitado."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        from coopera.domain.entities import Member
        repo.add(Member(id=m_id, name="Membro Original", cpf="444.444.444-44", is_active=True))

    with session_factory() as s:
        head = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()

        coordinator = LocalSyncMutationCoordinator(session=s, device_id=dev_id)
        model = s.get(MemberModel, m_id)

        bogus_ctx = LocalMutationContext(
            active_generation_id=gen_id,
            local_device_id=dev_id,
            entity_type="Member",
            entity_id=m_id,
            operation=SyncOperation.UPDATE,
            expected_head_kind=head.revision_kind,
            expected_head_version=head.entity_version,
            expected_head_state_hash=head.state_hash,
            expected_head_sequence=head.sequence,
            expected_head_origin_device_id="unrelated-foreign-device",  # Divergente!
            expected_head_event_id=head.event_id,
            base_version=head.entity_version,
            base_state_hash=head.state_hash,
        )

        with pytest.raises(SyncHeadConcurrentUpdateError):
            coordinator.complete_mutation(bogus_ctx, new_data=model, new_version=2)


def test_cas_05_different_predecessor_sequence_rejected(clean_engine):
    """CAS-05: Mesma versão/hash mas sequence predecessor divergente é rejeitado."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        from coopera.domain.entities import Member
        repo.add(Member(id=m_id, name="Membro Original", cpf="555.555.555-55", is_active=True))

    with session_factory() as s:
        head = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()

        coordinator = LocalSyncMutationCoordinator(session=s, device_id=dev_id)
        model = s.get(MemberModel, m_id)

        bogus_ctx = LocalMutationContext(
            active_generation_id=gen_id,
            local_device_id=dev_id,
            entity_type="Member",
            entity_id=m_id,
            operation=SyncOperation.UPDATE,
            expected_head_kind=head.revision_kind,
            expected_head_version=head.entity_version,
            expected_head_state_hash=head.state_hash,
            expected_head_sequence=head.sequence + 999,  # Divergente!
            expected_head_origin_device_id=head.origin_device_id,
            expected_head_event_id=head.event_id,
            base_version=head.entity_version,
            base_state_hash=head.state_hash,
        )

        with pytest.raises(SyncHeadConcurrentUpdateError):
            coordinator.complete_mutation(bogus_ctx, new_data=model, new_version=2)


def test_cas_06_mismatched_revision_kind_rejected(clean_engine):
    """CAS-06: revision_kind predecessor divergente (ex: EVENT quando era BASELINE) é rejeitado."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    with session_factory() as s:
        s.add(MemberModel(
            id=m_id, name="Membro Baseline", cpf="666.666.666-66", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        s.commit()

    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        head = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()
        assert head.revision_kind == "BASELINE"

        coordinator = LocalSyncMutationCoordinator(session=s, device_id=dev_id)
        model = s.get(MemberModel, m_id)

        # Contexto forjado alegando que predecessor era EVENT
        bogus_ctx = LocalMutationContext(
            active_generation_id=gen_id,
            local_device_id=dev_id,
            entity_type="Member",
            entity_id=m_id,
            operation=SyncOperation.UPDATE,
            expected_head_kind="EVENT",  # Incorreto: na base é BASELINE
            expected_head_version=head.entity_version,
            expected_head_state_hash=head.state_hash,
            expected_head_sequence=1,
            expected_head_origin_device_id=dev_id,
            expected_head_event_id=str(uuid.uuid4()),
            base_version=head.entity_version,
            base_state_hash=head.state_hash,
        )

        with pytest.raises(SyncHeadConcurrentUpdateError):
            coordinator.complete_mutation(bogus_ctx, new_data=model, new_version=2)


def test_cas_07_cas_failure_rolls_back_entire_mutation(clean_engine):
    """CAS-07: Falha de CAS reverte mudança de negócio, alocador de sequência, evento e cabeçote."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        from coopera.domain.entities import Member
        repo.add(Member(id=m_id, name="Nome Original", cpf="777.777.777-77", is_active=True))

    with session_factory() as s:
        counter_before = s.execute(select(SyncSequenceCounterModel.last_sequence).where(
            SyncSequenceCounterModel.sync_generation_id == gen_id,
            SyncSequenceCounterModel.origin_device_id == dev_id,
        )).scalar_one()

        head_before = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()
        expected_state_hash = str(head_before.state_hash)

        events_before_count = s.execute(select(SyncEventModel)).scalars().all()

        coordinator = LocalSyncMutationCoordinator(session=s, device_id=dev_id)
        model = s.get(MemberModel, m_id)
        model.name = "Nome Que Deve Sofrer Rollback"

        bogus_ctx = LocalMutationContext(
            active_generation_id=gen_id,
            local_device_id=dev_id,
            entity_type="Member",
            entity_id=m_id,
            operation=SyncOperation.UPDATE,
            expected_head_kind=head_before.revision_kind,
            expected_head_version=head_before.entity_version,
            expected_head_state_hash="bogus_state_hash_different",
            expected_head_sequence=head_before.sequence,
            expected_head_origin_device_id=head_before.origin_device_id,
            expected_head_event_id=head_before.event_id,
            base_version=head_before.entity_version,
            base_state_hash=head_before.state_hash,
        )

        with pytest.raises(SyncHeadConcurrentUpdateError):
            coordinator.complete_mutation(bogus_ctx, new_data=model, new_version=2)

    # Verifica integridade após rollback na nova sessão
    with session_factory() as s:
        model_check = s.get(MemberModel, m_id)
        assert model_check.name == "Nome Original"
        assert model_check.version == 1

        counter_after = s.execute(select(SyncSequenceCounterModel.last_sequence).where(
            SyncSequenceCounterModel.sync_generation_id == gen_id,
            SyncSequenceCounterModel.origin_device_id == dev_id,
        )).scalar_one()
        assert counter_after == counter_before

        events_after = s.execute(select(SyncEventModel)).scalars().all()
        assert len(events_after) == len(events_before_count)

        head_after = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()
        assert head_after.entity_version == 1
        assert head_after.state_hash == expected_state_hash


def test_cas_08_cross_generation_head_cannot_be_used(clean_engine):
    """CAS-08: Cabeçote de geração diferente não pode ser utilizado como predecessor."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-cas-01"
    m_id = str(uuid.uuid4())

    gen_id_g1 = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        from coopera.domain.entities import Member
        repo.add(Member(id=m_id, name="Membro G1", cpf="888.888.888-88", is_active=True))

    with session_factory() as s:
        head_g1 = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id_g1,
            SyncEntityHeadModel.entity_type == "Member",
            SyncEntityHeadModel.entity_id == m_id,
        )).scalar_one()

        coordinator = LocalSyncMutationCoordinator(session=s, device_id=dev_id)
        model = s.get(MemberModel, m_id)

        # Tenta usar o cabeçote com uma geração G2 diferente na transação
        cross_gen_id = str(uuid.uuid4())
        cross_ctx = LocalMutationContext(
            active_generation_id=cross_gen_id,  # G2 inexistente ou divergente
            local_device_id=dev_id,
            entity_type="Member",
            entity_id=m_id,
            operation=SyncOperation.UPDATE,
            expected_head_kind=head_g1.revision_kind,
            expected_head_version=head_g1.entity_version,
            expected_head_state_hash=head_g1.state_hash,
            expected_head_sequence=head_g1.sequence,
            expected_head_origin_device_id=head_g1.origin_device_id,
            expected_head_event_id=head_g1.event_id,
            base_version=head_g1.entity_version,
            base_state_hash=head_g1.state_hash,
        )

        with pytest.raises(SyncCausalError):
            coordinator.complete_mutation(cross_ctx, new_data=model, new_version=2)
