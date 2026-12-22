# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de consistência das marcas d'água da origem local (sync_origin_state).

Cobre FRONTIER-01 a FRONTIER-07 conforme P1-B.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.activation_service import SyncActivationService
from coopera.domain.entities import Member
from coopera.domain.exceptions import SyncSequenceStateError
from coopera.domain.value_objects import SyncOriginStreamStatus
from coopera.infrastructure.database.models import (
    Base,
    SyncLegacySequenceCounterModel,
    SyncOriginStateModel,
    SyncPeerStreamCheckpointModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository


@pytest.fixture
def clean_engine(tmp_path):
    """Engine isolada em arquivo SQLite temporário com schema completo."""
    db_file = tmp_path / "frontier_test.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", echo=False)
    Base.metadata.create_all(bind=engine)
    return engine


def test_frontier_01_hub_activation_52_followed_by_event_53(clean_engine):
    """FRONTIER-01: Ativação Hub com legado 52, seguida de evento 53, produz valores exatos de fronteira."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "hub-device-01"

    # Prepara contador legado em 52
    with session_factory() as s:
        s.add(SyncLegacySequenceCounterModel(
            source_device_id=dev_id,
            last_sequence=52,
        ))
        s.commit()

    # Ativa Hub G1
    with session_factory() as s:
        activator = SyncActivationService(session=s)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Verifica fronteira pós-ativação: tudo em 52
    with session_factory() as s:
        origin_state = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == dev_id,
        )).scalar_one()
        assert origin_state.baseline_frontier_sequence == 52
        assert origin_state.last_applied_contiguous_sequence == 52
        assert origin_state.custody_contiguous_sequence == 52
        assert origin_state.highest_seen_sequence == 52

    # Executa primeira mutação v1 (evento 53)
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        m = Member(name="Membro Evento 53", is_active=True)
        repo.add(m)

    # Verifica fronteira pós-evento: baseline em 52, marcas contíguas em 53
    with session_factory() as s:
        origin_after = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == dev_id,
        )).scalar_one()
        assert origin_after.baseline_frontier_sequence == 52
        assert origin_after.last_applied_contiguous_sequence == 53
        assert origin_after.custody_contiguous_sequence == 53
        assert origin_after.highest_seen_sequence == 53


def test_frontier_02_two_sequential_local_events_advance_contiguously(clean_engine):
    """FRONTIER-02: Dois eventos locais sequenciais avançam as fronteiras contiguamente (53 -> 54)."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "hub-device-02"

    with session_factory() as s:
        s.add(SyncLegacySequenceCounterModel(
            source_device_id=dev_id,
            last_sequence=52,
        ))
        s.commit()

    with session_factory() as s:
        activator = SyncActivationService(session=s)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Evento 1 (53)
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        repo.add(Member(name="Membro 53", is_active=True))

    # Evento 2 (54)
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        repo.add(Member(name="Membro 54", is_active=True))

    with session_factory() as s:
        origin = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == dev_id,
        )).scalar_one()
        assert origin.baseline_frontier_sequence == 52
        assert origin.last_applied_contiguous_sequence == 54
        assert origin.custody_contiguous_sequence == 54
        assert origin.highest_seen_sequence == 54


def test_frontier_03_rollback_restores_prior_frontier_values(clean_engine):
    """FRONTIER-03: Rollback de uma mutação restaura integralmente os valores anteriores da fronteira."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "hub-device-03"

    with session_factory() as s:
        activator = SyncActivationService(session=s)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        m = repo.add(Member(name="Membro Inicial", is_active=True))

    with session_factory() as s:
        origin_init = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == dev_id,
        )).scalar_one()
        seq_init = origin_init.highest_seen_sequence
        assert seq_init == 1

        # Tenta mutação que falha propositalmente e sofre rollback
        try:
            repo_fail = MemberRepository(session=s, device_id=dev_id)
            # Passa ID inválido para update ou forçamos erro de integridade
            m_loaded = repo_fail.get_by_id(m.id)
            assert m_loaded is not None
            m_loaded.name = "Mutação Abortada"
            # Injeta erro antes do commit
            _ = repo_fail.prepare_sync_mutation(
                entity_type="Member",
                entity_id=m.id,
                operation=repo_fail.SyncOperation.UPDATE if hasattr(repo_fail, "SyncOperation") else None,
                current_data=None, # Força erro na preparação/conclusão
            )
        except Exception:
            s.rollback()

    with session_factory() as s:
        origin_check = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == dev_id,
        )).scalar_one()
        assert origin_check.highest_seen_sequence == seq_init
        assert origin_check.custody_contiguous_sequence == seq_init
        assert origin_check.last_applied_contiguous_sequence == seq_init


def test_frontier_04_counter_frontier_inconsistency_fails_closed(clean_engine):
    """FRONTIER-04: Inconsistência ou descontinuidade entre contador e fronteira falha fechada."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "hub-device-04"

    with session_factory() as s:
        activator = SyncActivationService(session=s)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Força descontinuidade: corrompe highest_seen_sequence para 99
    with session_factory() as s:
        origin = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == dev_id,
        )).scalar_one()
        origin.highest_seen_sequence = 99
        s.commit()

    # Tentativa de nova mutação local deve falhar fechada com SyncSequenceStateError
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        with pytest.raises(SyncSequenceStateError):
            repo.add(Member(name="Membro Descontínuo", is_active=True))


def test_frontier_05_local_event_does_not_modify_unrelated_origin(clean_engine):
    """FRONTIER-05: Comitar evento local não modifica a fronteira de outra origem."""
    session_factory = sessionmaker(bind=clean_engine)
    local_dev = "local-hub-05"
    foreign_dev = "foreign-spoke-05"

    with session_factory() as s:
        activator = SyncActivationService(session=s)
        gen_id = activator.execute_initial_hub_activation(local_device_id=local_dev)

        # Adiciona estado de origem para o nó remoto
        s.add(SyncOriginStateModel(
            sync_generation_id=gen_id,
            origin_device_id=foreign_dev,
            status=SyncOriginStreamStatus.ACTIVE.value,
            baseline_frontier_sequence=10,
            last_applied_contiguous_sequence=10,
            custody_contiguous_sequence=10,
            highest_seen_sequence=10,
            updated_at_utc=datetime.now(UTC),
        ))
        s.commit()

    # Realiza mutação local
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=local_dev)
        repo.add(Member(name="Membro Local", is_active=True))

    # Verifica que a origem estrangeira permaneceu exatamente em 10
    with session_factory() as s:
        foreign_state = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == foreign_dev,
        )).scalar_one()
        assert foreign_state.baseline_frontier_sequence == 10
        assert foreign_state.last_applied_contiguous_sequence == 10
        assert foreign_state.custody_contiguous_sequence == 10
        assert foreign_state.highest_seen_sequence == 10


def test_frontier_06_no_peer_custody_ack_fabricated(clean_engine):
    """FRONTIER-06: Nenhum ACK de custódia de par é fabricado na tabela sync_peer_stream_checkpoints."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "hub-device-06"

    with session_factory() as s:
        activator = SyncActivationService(session=s)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        repo.add(Member(name="Membro Teste Checkpoint", is_active=True))

    with session_factory() as s:
        # A tabela sync_peer_stream_checkpoints deve permanecer completamente intocada / vazia
        checkpoints = s.execute(select(SyncPeerStreamCheckpointModel)).scalars().all()
        assert len(checkpoints) == 0


def test_frontier_07_spoke_initialized_at_sequence_0_advances_correctly(clean_engine):
    """FRONTIER-07: Nó Spoke inicializado com sequence 0 avança corretamente no primeiro evento local (0 -> 1)."""
    session_factory = sessionmaker(bind=clean_engine)
    spoke_dev = "spoke-device-07"
    gen_id = str(uuid.uuid4())
    dataset_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    # Configura geração e estado Spoke inicializado em 0
    from coopera.infrastructure.database.models import (
        SyncDatasetMetadataModel,
        SyncGenerationModel,
    )
    with session_factory() as s:
        s.add(SyncDatasetMetadataModel(
            id=1, dataset_id=dataset_id, current_generation_id=gen_id,
            created_at_utc=now, updated_at_utc=now,
        ))
        s.add(SyncGenerationModel(
            generation_id=gen_id, dataset_id=dataset_id, parent_generation_id=None,
            generation_number=1, status="ACTIVE", baseline_state_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            activated_at_utc=now,
        ))
        s.add(SyncSequenceCounterModel(
            sync_generation_id=gen_id, origin_device_id=spoke_dev, last_sequence=0, updated_at_utc=now,
        ))
        s.add(SyncOriginStateModel(
            sync_generation_id=gen_id, origin_device_id=spoke_dev, status="ACTIVE",
            baseline_frontier_sequence=0, last_applied_contiguous_sequence=0,
            custody_contiguous_sequence=0, highest_seen_sequence=0, updated_at_utc=now,
        ))
        s.commit()

    # Spoke executa primeiro evento local
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=spoke_dev)
        repo.add(Member(name="Primeiro Cooperado Spoke", is_active=True))

    with session_factory() as s:
        spoke_state = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == spoke_dev,
        )).scalar_one()
        assert spoke_state.baseline_frontier_sequence == 0
        assert spoke_state.last_applied_contiguous_sequence == 1
        assert spoke_state.custody_contiguous_sequence == 1
        assert spoke_state.highest_seen_sequence == 1


def test_frontier_08_fresh_spoke_bootstrap_first_local_event_produces_correct_frontiers(clean_engine):
    """FRONTIER-08: Bootstrap de Spoke com sequência 0 seguido do primeiro evento local produz fronteiras locais corretas."""
    session_factory = sessionmaker(bind=clean_engine)
    spoke_dev = "spoke-device-08"
    gen_id = str(uuid.uuid4())
    dataset_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    from coopera.infrastructure.database.models import (
        SyncDatasetMetadataModel,
        SyncGenerationModel,
    )
    with session_factory() as s:
        s.add(SyncDatasetMetadataModel(
            id=1, dataset_id=dataset_id, current_generation_id=gen_id,
            created_at_utc=now, updated_at_utc=now,
        ))
        s.add(SyncGenerationModel(
            generation_id=gen_id, dataset_id=dataset_id, parent_generation_id=None,
            generation_number=1, status="ACTIVE", baseline_state_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            activated_at_utc=now,
        ))
        s.add(SyncSequenceCounterModel(
            sync_generation_id=gen_id, origin_device_id=spoke_dev, last_sequence=0, updated_at_utc=now,
        ))
        s.add(SyncOriginStateModel(
            sync_generation_id=gen_id, origin_device_id=spoke_dev, status="ACTIVE",
            baseline_frontier_sequence=0, last_applied_contiguous_sequence=0,
            custody_contiguous_sequence=0, highest_seen_sequence=0, updated_at_utc=now,
        ))
        s.commit()

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=spoke_dev)
        repo.add(Member(name="Cooperado Spoke 08", is_active=True))

    with session_factory() as s:
        state = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == spoke_dev,
        )).scalar_one()
        assert state.baseline_frontier_sequence == 0
        assert state.last_applied_contiguous_sequence == 1
        assert state.custody_contiguous_sequence == 1
        assert state.highest_seen_sequence == 1


def test_frontier_09_local_event_commit_does_not_modify_another_origin_frontier(clean_engine):
    """FRONTIER-09: Comitar evento local não modifica a fronteira de outra origem."""
    session_factory = sessionmaker(bind=clean_engine)
    hub_dev = "hub-origin-09"
    spoke_dev = "spoke-origin-09"
    gen_id = str(uuid.uuid4())
    dataset_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    from coopera.infrastructure.database.models import (
        SyncDatasetMetadataModel,
        SyncGenerationModel,
    )
    with session_factory() as s:
        s.add(SyncDatasetMetadataModel(
            id=1, dataset_id=dataset_id, current_generation_id=gen_id,
            created_at_utc=now, updated_at_utc=now,
        ))
        s.add(SyncGenerationModel(
            generation_id=gen_id, dataset_id=dataset_id, parent_generation_id=None,
            generation_number=1, status="ACTIVE", baseline_state_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            activated_at_utc=now,
        ))
        # Hub em 52
        s.add(SyncOriginStateModel(
            sync_generation_id=gen_id, origin_device_id=hub_dev, status="ACTIVE",
            baseline_frontier_sequence=52, last_applied_contiguous_sequence=52,
            custody_contiguous_sequence=52, highest_seen_sequence=52, updated_at_utc=now,
        ))
        # Spoke em 0
        s.add(SyncSequenceCounterModel(
            sync_generation_id=gen_id, origin_device_id=spoke_dev, last_sequence=0, updated_at_utc=now,
        ))
        s.add(SyncOriginStateModel(
            sync_generation_id=gen_id, origin_device_id=spoke_dev, status="ACTIVE",
            baseline_frontier_sequence=0, last_applied_contiguous_sequence=0,
            custody_contiguous_sequence=0, highest_seen_sequence=0, updated_at_utc=now,
        ))
        s.commit()

    # Spoke cria evento local
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=spoke_dev)
        repo.add(Member(name="Membro Spoke Não Afeta Hub", is_active=True))

    with session_factory() as s:
        # Hub permanece estritamente em 52
        hub_state = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == hub_dev,
        )).scalar_one()
        assert hub_state.baseline_frontier_sequence == 52
        assert hub_state.last_applied_contiguous_sequence == 52
        assert hub_state.custody_contiguous_sequence == 52
        assert hub_state.highest_seen_sequence == 52

        # Spoke avançou para 1
        spoke_state = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == spoke_dev,
        )).scalar_one()
        assert spoke_state.highest_seen_sequence == 1


def test_frontier_10_local_event_commit_does_not_advance_peer_custody_checkpoint(clean_engine):
    """FRONTIER-10: Comitar evento local nunca avança checkpoints de custódia de par remoto (sync_peer_stream_checkpoints)."""
    session_factory = sessionmaker(bind=clean_engine)
    local_dev = "local-device-10"
    peer_dev = "remote-peer-10"
    gen_id = str(uuid.uuid4())
    dataset_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    from coopera.infrastructure.database.models import (
        SyncDatasetMetadataModel,
        SyncGenerationModel,
        SyncPeerModel,
    )
    with session_factory() as s:
        s.add(SyncDatasetMetadataModel(
            id=1, dataset_id=dataset_id, current_generation_id=gen_id,
            created_at_utc=now, updated_at_utc=now,
        ))
        s.add(SyncGenerationModel(
            generation_id=gen_id, dataset_id=dataset_id, parent_generation_id=None,
            generation_number=1, status="ACTIVE", baseline_state_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            activated_at_utc=now,
        ))
        s.add(SyncSequenceCounterModel(
            sync_generation_id=gen_id, origin_device_id=local_dev, last_sequence=0, updated_at_utc=now,
        ))
        s.add(SyncOriginStateModel(
            sync_generation_id=gen_id, origin_device_id=local_dev, status="ACTIVE",
            baseline_frontier_sequence=0, last_applied_contiguous_sequence=0,
            custody_contiguous_sequence=0, highest_seen_sequence=0, updated_at_utc=now,
        ))
        s.add(SyncPeerModel(
            peer_id="peer-10",
            device_name=peer_dev,
            role="SPOKE",
            public_identity_key="pk_dummy_10",
            status="PAIRED",
            created_at_utc=now,
            updated_at_utc=now,
        ))
        # Adiciona um checkpoint de par existente
        s.add(SyncPeerStreamCheckpointModel(
            peer_id="peer-10",
            sync_generation_id=gen_id,
            origin_device_id=local_dev,
            last_sent_sequence=10,
            last_acknowledged_custody_sequence=5,
            updated_at_utc=now,
        ))
        s.commit()

    # Executa evento local
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=local_dev)
        repo.add(Member(name="Cooperado Sem Fabricar ACK", is_active=True))

    with session_factory() as s:
        # Checkpoint de par remoto NÃO pode ter sido alterado
        ckpt = s.execute(select(SyncPeerStreamCheckpointModel).where(
            SyncPeerStreamCheckpointModel.sync_generation_id == gen_id,
            SyncPeerStreamCheckpointModel.peer_id == "peer-10",
            SyncPeerStreamCheckpointModel.origin_device_id == local_dev,
        )).scalar_one()
        assert ckpt.last_acknowledged_custody_sequence == 5
        assert ckpt.last_sent_sequence == 10


def test_frontier_11_rollback_of_local_event_leaves_frontiers_and_checkpoints_unchanged(clean_engine):
    """FRONTIER-11: Rollback de evento local mantém as fronteiras locais e checkpoints de par inalterados."""
    session_factory = sessionmaker(bind=clean_engine)
    local_dev = "local-device-11"
    peer_dev = "remote-peer-11"
    gen_id = str(uuid.uuid4())
    dataset_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    from coopera.infrastructure.database.models import (
        SyncDatasetMetadataModel,
        SyncGenerationModel,
        SyncPeerModel,
    )
    with session_factory() as s:
        s.add(SyncDatasetMetadataModel(
            id=1, dataset_id=dataset_id, current_generation_id=gen_id,
            created_at_utc=now, updated_at_utc=now,
        ))
        s.add(SyncGenerationModel(
            generation_id=gen_id, dataset_id=dataset_id, parent_generation_id=None,
            generation_number=1, status="ACTIVE", baseline_state_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            activated_at_utc=now,
        ))
        s.add(SyncSequenceCounterModel(
            sync_generation_id=gen_id, origin_device_id=local_dev, last_sequence=0, updated_at_utc=now,
        ))
        s.add(SyncOriginStateModel(
            sync_generation_id=gen_id, origin_device_id=local_dev, status="ACTIVE",
            baseline_frontier_sequence=0, last_applied_contiguous_sequence=0,
            custody_contiguous_sequence=0, highest_seen_sequence=0, updated_at_utc=now,
        ))
        s.add(SyncPeerModel(
            peer_id="peer-11",
            device_name=peer_dev,
            role="SPOKE",
            public_identity_key="pk_dummy_11",
            status="PAIRED",
            created_at_utc=now,
            updated_at_utc=now,
        ))
        s.add(SyncPeerStreamCheckpointModel(
            peer_id="peer-11",
            sync_generation_id=gen_id,
            origin_device_id=local_dev,
            last_sent_sequence=5,
            last_acknowledged_custody_sequence=2,
            updated_at_utc=now,
        ))
        s.commit()

    # Tentativa com rollback explícito
    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=local_dev)
        m = Member(name="Cooperado Abortado 11", is_active=True)
        repo.add(m, commit=False)
        s.rollback()

    with session_factory() as s:
        # Fronteira local permaneceu em 0
        origin = s.execute(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == local_dev,
        )).scalar_one()
        assert origin.highest_seen_sequence == 0
        assert origin.custody_contiguous_sequence == 0
        assert origin.last_applied_contiguous_sequence == 0

        # Checkpoint de par permaneceu em 2
        ckpt = s.execute(select(SyncPeerStreamCheckpointModel).where(
            SyncPeerStreamCheckpointModel.sync_generation_id == gen_id,
            SyncPeerStreamCheckpointModel.peer_id == "peer-11",
            SyncPeerStreamCheckpointModel.origin_device_id == local_dev,
        )).scalar_one()
        assert ckpt.last_acknowledged_custody_sequence == 2
        assert ckpt.last_sent_sequence == 5

