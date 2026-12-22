# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integridade do alocador de sequência autoritativo v1 (SEQV1-01 a SEQV1-07)."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from coopera.domain.exceptions import SyncSequenceStateError
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def _seed_operational_generation(session, gen_id):
    """Fixture completa: contador é exercido dentro de uma geração realmente operacional."""
    now = datetime.now(UTC)
    if session.get(SyncGenerationModel, gen_id) is None:
        session.add(
            SyncGenerationModel(
                generation_id=gen_id,
                dataset_id="ds-1",
                generation_number=1,
                status="ACTIVE",
                baseline_state_hash="h0",
                activated_at_utc=now,
            )
        )
        session.flush()
    if session.get(SyncDatasetMetadataModel, 1) is None:
        session.add(
            SyncDatasetMetadataModel(
                id=1,
                dataset_id="ds-1",
                current_generation_id=gen_id,
                created_at_utc=now,
                updated_at_utc=now,
            )
        )
        session.flush()


def test_seqv1_01_activated_generation_increments_seeded_counter(test_engine):
    """SEQV1-01: Geração ativada com contador semeado incrementa sequencialmente em 1."""
    session_factory = sessionmaker(bind=test_engine)
    gen_id = str(uuid.uuid4())
    dev_id = "test-node-seq1"

    with session_factory() as session:
        # Configurar dataset e contador inicial
        now = datetime.now(UTC)
        _seed_operational_generation(session, gen_id)
        session.add(
            SyncSequenceCounterModel(
                sync_generation_id=gen_id,
                origin_device_id=dev_id,
                last_sequence=10,
                updated_at_utc=now,
            )
        )
        session.commit()

    with session_factory() as session:
        repo = SyncEventRepository(session=session)
        s1 = repo.get_next_sequence(dev_id, sync_generation_id=gen_id)
        session.commit()
        assert s1 == 11

    with session_factory() as session:
        repo = SyncEventRepository(session=session)
        s2 = repo.get_next_sequence(dev_id, sync_generation_id=gen_id)
        session.commit()
        assert s2 == 12


def test_seqv1_02_missing_counter_row_fails_closed(test_engine):
    """SEQV1-02: Contador generation-aware ausente falha com SyncSequenceStateError."""
    session_factory = sessionmaker(bind=test_engine)
    gen_id = str(uuid.uuid4())
    dev_id = "node-missing-counter"

    with session_factory() as session:
        _seed_operational_generation(session, gen_id)
        session.commit()

    with session_factory() as session:
        repo = SyncEventRepository(session=session)
        with pytest.raises(SyncSequenceStateError, match="Contador de sequência ausente"):
            repo.get_next_sequence(dev_id, sync_generation_id=gen_id)


def test_seqv1_03_counter_lower_than_max_committed_fails_closed(test_engine):
    """SEQV1-03: Contador com valor inferior ao maior sequence committed falha com SyncSequenceStateError."""
    session_factory = sessionmaker(bind=test_engine)
    gen_id = str(uuid.uuid4())
    dev_id = "node-corrupted-seq"

    with session_factory() as session:
        now = datetime.now(UTC)

        session.add(
            SyncGenerationModel(
                generation_id=gen_id,
                dataset_id="ds-1",
                generation_number=1,
                status="ACTIVE",
                baseline_state_hash="h0",
                activated_at_utc=now,
            )
        )
        session.flush()
        _seed_operational_generation(session, gen_id)
        session.add(
            SyncSequenceCounterModel(
                sync_generation_id=gen_id,
                origin_device_id=dev_id,
                last_sequence=5,
                updated_at_utc=now,
            )
        )
        # Inserir evento com sequence 10
        session.add(
            SyncEventModel(
                event_id=str(uuid.uuid4()),
                origin_device_id=dev_id,
                sequence=10,
                protocol_version=1,
                sync_generation_id=gen_id,
                entity_type="Member",
                entity_id="m-1",
                operation="CREATE",
                base_version=0,
                new_version=1,
                new_state_hash="h1",
                payload_json="{}",
                event_fingerprint="fp1",
                created_at_utc=now,
            )
        )
        session.commit()

    with session_factory() as session:
        repo = SyncEventRepository(session=session)
        with pytest.raises(SyncSequenceStateError, match="inferior ao maior sequence registrado"):
            repo.get_next_sequence(dev_id, sync_generation_id=gen_id)


def test_seqv1_04_allocator_does_not_silently_repair_from_max(test_engine):
    """SEQV1-04: O alocador v1 NUNCA repara silenciosamente o contador a partir do MAX(sequence)."""
    session_factory = sessionmaker(bind=test_engine)
    gen_id = str(uuid.uuid4())
    dev_id = "node-no-repair"

    # Evento existente na base sem contador correspondente
    with session_factory() as session:
        now = datetime.now(UTC)

        session.add(
            SyncGenerationModel(
                generation_id=gen_id,
                dataset_id="ds-1",
                generation_number=1,
                status="ACTIVE",
                baseline_state_hash="h0",
                activated_at_utc=now,
            )
        )
        session.flush()
        _seed_operational_generation(session, gen_id)
        session.add(
            SyncEventModel(
                event_id=str(uuid.uuid4()),
                origin_device_id=dev_id,
                sequence=50,
                protocol_version=1,
                sync_generation_id=gen_id,
                entity_type="Member",
                entity_id="m-1",
                operation="CREATE",
                base_version=0,
                new_version=1,
                new_state_hash="h1",
                payload_json="{}",
                event_fingerprint="fp1",
                created_at_utc=now,
            )
        )
        session.commit()

    with session_factory() as session:
        repo = SyncEventRepository(session=session)
        # Deve falhar por falta do contador, sem criar um a partir de 50
        with pytest.raises(SyncSequenceStateError):
            repo.get_next_sequence(dev_id, sync_generation_id=gen_id)


def test_seqv1_05_rollback_restores_counter(test_engine):
    """SEQV1-05: Rollback da transação restaura o valor original do contador de sequência."""
    session_factory = sessionmaker(bind=test_engine)
    gen_id = str(uuid.uuid4())
    dev_id = "node-rollback"

    with session_factory() as session:
        _seed_operational_generation(session, gen_id)
        session.add(
            SyncSequenceCounterModel(
                sync_generation_id=gen_id,
                origin_device_id=dev_id,
                last_sequence=100,
                updated_at_utc=datetime.now(UTC),
            )
        )
        session.commit()

    with session_factory() as session:
        repo = SyncEventRepository(session=session)
        allocated = repo.get_next_sequence(dev_id, sync_generation_id=gen_id)
        assert allocated == 101
        session.rollback()

    with session_factory() as session:
        counter = session.execute(
            select(SyncSequenceCounterModel).where(
                SyncSequenceCounterModel.sync_generation_id == gen_id,
                SyncSequenceCounterModel.origin_device_id == dev_id,
            )
        ).scalar_one()
        assert counter.last_sequence == 100


def test_seqv1_06_concurrent_allocations_unique_monotonic(test_engine):
    """SEQV1-06: Alocações concorrentes sob mesma geração/origem são estritamente únicas e monotônicas."""
    session_factory = sessionmaker(bind=test_engine)
    gen_id = str(uuid.uuid4())
    dev_id = "node-conc-v1"
    num_threads = 5
    per_thread = 4
    total = num_threads * per_thread

    with session_factory() as session:
        _seed_operational_generation(session, gen_id)
        session.add(
            SyncSequenceCounterModel(
                sync_generation_id=gen_id,
                origin_device_id=dev_id,
                last_sequence=0,
                updated_at_utc=datetime.now(UTC),
            )
        )
        session.commit()

    sequences: list[int] = []
    lock = threading.Lock()

    def worker():
        for _ in range(per_thread):
            with session_factory() as session:
                repo = SyncEventRepository(session=session)
                seq = repo.get_next_sequence(dev_id, sync_generation_id=gen_id)
                session.commit()
                with lock:
                    sequences.append(seq)

    with ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(worker) for _ in range(num_threads)]
        for f in futures:
            f.result()

    assert len(sequences) == total
    assert sorted(sequences) == list(range(1, total + 1))
    assert len(set(sequences)) == total


def test_seqv1_07_same_origin_independent_in_new_generation(test_engine):
    """SEQV1-07: O mesmo origin_device_id pode iniciar independentemente a partir do sequence 1 numa nova geração."""
    session_factory = sessionmaker(bind=test_engine)
    gen1 = str(uuid.uuid4())
    gen2 = str(uuid.uuid4())
    dev_id = "device-multi-gen"

    with session_factory() as session:
        _seed_operational_generation(session, gen1)
        session.add(
            SyncSequenceCounterModel(
                sync_generation_id=gen1,
                origin_device_id=dev_id,
                last_sequence=50,
                updated_at_utc=datetime.now(UTC),
            )
        )
        session.commit()

    with session_factory() as session:
        repo = SyncEventRepository(session=session)
        s_gen1 = repo.get_next_sequence(dev_id, sync_generation_id=gen1)
        # Nova geração só passa a operar depois do encerramento da anterior.
        session.get(SyncGenerationModel, gen1).status = "CLOSED"
        session.flush()
        now = datetime.now(UTC)
        session.add(
            SyncGenerationModel(
                generation_id=gen2,
                dataset_id="ds-1",
                parent_generation_id=gen1,
                generation_number=2,
                status="ACTIVE",
                baseline_state_hash="h1",
                activated_at_utc=now,
            )
        )
        session.flush()
        session.add(
            SyncSequenceCounterModel(
                sync_generation_id=gen2,
                origin_device_id=dev_id,
                last_sequence=0,
                updated_at_utc=now,
            )
        )
        session.get(SyncDatasetMetadataModel, 1).current_generation_id = gen2
        session.flush()
        s_gen2 = repo.get_next_sequence(dev_id, sync_generation_id=gen2)
        session.commit()

        assert s_gen1 == 51
        assert s_gen2 == 1
