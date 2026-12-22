# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de concorrência para geração de sequence atômica e monotonicidade na outbox de sincronização."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.database.models import SyncEventModel, SyncLegacySequenceCounterModel
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def test_concurrent_sequence_generation_guarantees_monotonicity_and_no_collisions(test_engine):
    """Verifica que múltiplos writers concorrentes no mesmo source_device_id

    não sofrem colisões de UNIQUE constraint e geram sequências contínuas e monotônicas.
    """
    session_factory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False)
    source_device = "device-concurrency-test-01"
    num_threads = 10
    records_per_thread = 5
    total_records = num_threads * records_per_thread

    recorded_sequences: list[int] = []
    lock = threading.Lock()
    exceptions: list[Exception] = []

    def worker_writer(thread_idx: int):
        try:
            for item_idx in range(records_per_thread):
                with session_factory() as session:
                    sync_repo = SyncEventRepository(session=session)
                    ev = sync_repo.record_event(
                        entity_type="Member",
                        entity_id=str(uuid.uuid4()),
                        operation=SyncOperation.CREATE,
                        base_version=0,
                        new_version=1,
                        raw_payload={"name": f"Member-T{thread_idx}-I{item_idx}"},
                        source_device_id=source_device,
                        session=session,
                    )
                    session.commit()
                    with lock:
                        recorded_sequences.append(ev.sequence)
        except Exception as exc:
            with lock:
                exceptions.append(exc)

    with ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(worker_writer, i) for i in range(num_threads)]
        for f in futures:
            f.result()

    # 1. Nenhuma exceção de concorrência (IntegrityError / locked)
    assert len(exceptions) == 0, f"Erros durante execução concorrente: {exceptions}"
    assert len(recorded_sequences) == total_records

    # 2. Sequências geradas devem ser exatamente de 1 a total_records, sem duplicação nem gaps
    assert sorted(recorded_sequences) == list(range(1, total_records + 1))
    assert len(set(recorded_sequences)) == total_records

    # 3. Verificação no banco de dados
    with session_factory() as session:
        # Total de eventos na tabela
        stmt = select(SyncEventModel).where(SyncEventModel.source_device_id == source_device)
        db_events = session.execute(stmt).scalars().all()
        assert len(db_events) == total_records

        # Sequências salvas no banco
        db_sequences = sorted([e.sequence for e in db_events])
        assert db_sequences == list(range(1, total_records + 1))

        # Tabela de contadores
        counter_stmt = select(SyncLegacySequenceCounterModel).where(
            SyncLegacySequenceCounterModel.source_device_id == source_device
        )
        counter = session.execute(counter_stmt).scalar_one()
        assert counter.last_sequence == total_records


def test_independent_device_counters_do_not_interfere(test_engine):
    """Verifica que dispositivos distintos mantêm contadores isolados e independentes."""
    session_factory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False)
    dev_a = "device-alpha"
    dev_b = "device-beta"

    with session_factory() as session:
        sync_repo = SyncEventRepository(session=session)
        # 2 eventos para dev_a
        ev_a1 = sync_repo.record_event(
            entity_type="Product",
            entity_id=str(uuid.uuid4()),
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            raw_payload={"name": "Produto A1"},
            source_device_id=dev_a,
            session=session,
        )
        ev_a2 = sync_repo.record_event(
            entity_type="Product",
            entity_id=str(uuid.uuid4()),
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            raw_payload={"name": "Produto A2"},
            source_device_id=dev_a,
            session=session,
        )
        # 1 evento para dev_b
        ev_b1 = sync_repo.record_event(
            entity_type="Product",
            entity_id=str(uuid.uuid4()),
            operation=SyncOperation.CREATE,
            base_version=0,
            new_version=1,
            raw_payload={"name": "Produto B1"},
            source_device_id=dev_b,
            session=session,
        )
        session.commit()

        assert ev_a1.sequence == 1
        assert ev_a2.sequence == 2
        assert ev_b1.sequence == 1

        assert sync_repo.get_last_sequence(dev_a) == 2
        assert sync_repo.get_last_sequence(dev_b) == 1
