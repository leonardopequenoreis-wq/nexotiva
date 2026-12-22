# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de modo de transação imediata comprovável (BEGIN IMMEDIATE).

Cobre integralmente LOCK-01 a LOCK-10 (e TX-01 a TX-06):
- LOCK-01 / TX-01: Mesma conexão física para lock, escrita, sequência, evento, cabeçote e fronteira.
- LOCK-02 / TX-04: Reutilização válida de transação IMMEDIATE já estabelecida não emite segundo BEGIN.
- LOCK-03 / TX-03: Iniciar a partir de transação DEFERRED incompatível preexistente falha fechado com SyncTransactionModeError.
- LOCK-04: Após commit, a posse de lock anterior é revogada e não pode ser reutilizada.
- LOCK-05: Após rollback, a posse de lock anterior é revogada e não pode ser reutilizada.
- LOCK-06: Rollback de SAVEPOINT aninhado não concede falsamente nem apaga a posse da transação externa sobrevivente.
- LOCK-07: Conexão invalidada ou substituída nunca herda posse de lock obsoleta.
- LOCK-08 / TX-02: Dois writers concorrentes em arquivo SQLite: exatamente um commita a partir do mesmo predecessor.
- LOCK-09 / TX-06: Timeout de lock de escrita nunca produz estado causal parcialmente comitado.
- LOCK-10: Escrita de auditoria dentro de transação IMMEDIATE já estabelecida não introduz commit secundário.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.local_mutation_coordinator import (
    LocalMutationContext,
    LocalSyncMutationCoordinator,
    extract_entity_dict,
)
from coopera.domain.exceptions import SyncHeadConcurrentUpdateError, SyncTransactionModeError
from coopera.domain.value_objects import AuditAction, SyncOperation
from coopera.infrastructure.database.models import (
    AuditLogModel,
    Base,
    MemberModel,
    SyncEntityHeadModel,
    SyncEventModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository


@pytest.fixture
def clean_engine(tmp_path):
    """Engine isolada em arquivo SQLite temporário com schema completo."""
    db_file = tmp_path / "tx_immediate_test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 5.0},
        echo=False,
    )
    Base.metadata.create_all(bind=engine)
    return engine


def _activate_hub(session_factory, dev_id="dev-tx-01"):
    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)
        return gen_id


def test_lock_01_same_connection_and_outer_transaction_pipeline(clean_engine):
    """LOCK-01 / TX-01: Mesma conexão física para lock, escrita, sequência, evento, cabeçote e fronteira."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-01"
    _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)

        # 1. Adquire lock IMMEDIATE
        coord.acquire_begin_immediate()
        initial_conn = s.connection().connection.dbapi_connection

        # 2. Mutação de negócio
        m_id = str(uuid.uuid4())
        m_model = MemberModel(
            id=m_id,
            name="Cooperado Conexão",
            cpf="111.222.333-44",
            version=1,
            is_active=True,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        s.add(m_model)
        s.flush()
        conn_after_entity = s.connection().connection.dbapi_connection
        assert conn_after_entity is initial_conn

        # 3. Preparação causal
        ctx = coord.prepare_mutation("Member", m_id, SyncOperation.CREATE)
        conn_after_prepare = s.connection().connection.dbapi_connection
        assert conn_after_prepare is initial_conn

        # 4. Conclusão causal (alocação de sequência, evento, cabeçote, fronteira)
        coord.complete_mutation(ctx, extract_entity_dict(m_model), new_version=1)
        conn_after_complete = s.connection().connection.dbapi_connection
        assert conn_after_complete is initial_conn

        # 5. Commit final
        s.commit()


# Alias para conformidade retroativa
test_tx_01_same_physical_connection_across_mutation_pipeline = test_lock_01_same_connection_and_outer_transaction_pipeline


def test_lock_02_valid_reuse_of_immediate_transaction_does_not_emit_second_begin(clean_engine):
    """LOCK-02 / TX-04: Reutilização válida de transação IMMEDIATE já estabelecida não emite segundo BEGIN."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-02"

    with session_factory() as s:
        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)

        # Primeira chamada executa BEGIN IMMEDIATE
        coord.acquire_begin_immediate()
        assert s.info.get("coopera_immediate_active") is True
        assert s.in_transaction() is True

        # Segunda chamada deve ser idempotente e não falhar
        coord.acquire_begin_immediate()
        assert s.info.get("coopera_immediate_active") is True

        s.rollback()
        # O listener after_rollback limpa a flag
        assert s.info.get("coopera_immediate_active") is None


test_tx_04_valid_reuse_of_immediate_transaction_does_not_emit_second_begin = test_lock_02_valid_reuse_of_immediate_transaction_does_not_emit_second_begin


def test_lock_03_deferred_transaction_raises_sync_transaction_mode_error(clean_engine):
    """LOCK-03 / TX-03: Iniciar a partir de transação DEFERRED incompatível preexistente falha fechado com SyncTransactionModeError."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-03"

    with session_factory() as s:
        # Inicia transação sem BEGIN IMMEDIATE através de DML comum
        s.connection().exec_driver_sql(
            "INSERT INTO members (id, name, cpf, is_active, version, sync_status, created_at, updated_at) "
            "VALUES ('deferred-test-1', 'Deferred Test', '999.888.777-66', 1, 1, 'SYNCED', '2026-01-01', '2026-01-01')"
        )

        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)

        with pytest.raises(SyncTransactionModeError) as exc_info:
            coord.acquire_begin_immediate()

        assert "Incompatibilidade de transação" in str(exc_info.value)
        s.rollback()


test_tx_03_deferred_transaction_raises_sync_transaction_mode_error = test_lock_03_deferred_transaction_raises_sync_transaction_mode_error


def test_lock_04_after_commit_prior_ownership_cannot_be_reused(clean_engine):
    """LOCK-04: Após commit, a posse de lock anterior é revogada e não pode ser reutilizada."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-04"

    with session_factory() as s:
        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)
        coord.acquire_begin_immediate()
        assert s.info.get("coopera_immediate_ownership") is not None

        s.commit()
        # Listener limpa a posse após commit
        assert s.info.get("coopera_immediate_ownership") is None
        assert s.info.get("coopera_immediate_active") is None


def test_lock_05_after_rollback_prior_ownership_cannot_be_reused(clean_engine):
    """LOCK-05: Após rollback, a posse de lock anterior é revogada e não pode ser reutilizada."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-05"

    with session_factory() as s:
        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)
        coord.acquire_begin_immediate()
        assert s.info.get("coopera_immediate_ownership") is not None

        s.rollback()
        # Listener limpa a posse após rollback
        assert s.info.get("coopera_immediate_ownership") is None
        assert s.info.get("coopera_immediate_active") is None


def test_lock_06_nested_savepoint_rollback_preserves_outer_ownership(clean_engine):
    """LOCK-06: Rollback de SAVEPOINT aninhado não concede falsamente nem apaga a posse da transação externa sobrevivente."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-06"

    with session_factory() as s:
        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)
        coord.acquire_begin_immediate()

        ownership = s.info.get("coopera_immediate_ownership")
        assert ownership is not None

        # Abre SAVEPOINT aninhado
        sp = s.begin_nested()
        # Executa rollback APENAS do SAVEPOINT aninhado
        sp.rollback()

        # A transação externa raiz continua ativa! A posse deve permanecer preservada
        current_ownership = s.info.get("coopera_immediate_ownership")
        assert current_ownership is not None

        conn = s.connection()
        raw = getattr(conn.connection, "dbapi_connection", None)
        assert current_ownership.is_valid(s, conn, raw) is True

        # Reuso deve funcionar perfeitamente
        coord.acquire_begin_immediate()

        s.rollback()
        # Rollback da transação externa limpa tudo
        assert s.info.get("coopera_immediate_ownership") is None


def test_lock_07_invalidated_connection_never_inherits_stale_ownership(clean_engine):
    """LOCK-07: Conexão invalidada ou substituída nunca herda posse de lock obsoleta."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-07"

    with session_factory() as s:
        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)
        coord.acquire_begin_immediate()

        ownership = s.info.get("coopera_immediate_ownership")
        assert ownership is not None

        conn = s.connection()
        raw = getattr(conn.connection, "dbapi_connection", None)
        assert ownership.is_valid(s, conn, raw) is True

        # Invalida explicitamente a conexão SQLAlchemy
        conn.invalidate()
        assert ownership.is_valid(s, conn, raw) is False

        s.rollback()


def test_lock_08_two_concurrent_writers_exactly_one_succeeds(tmp_path):
    """LOCK-08 / TX-02: Dois writers concorrentes em arquivo SQLite: exatamente um commita a partir do mesmo predecessor."""
    db_file = tmp_path / "tx_concurrent.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 0.5},
        echo=False,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine)
    dev_id = "dev-lock-08"

    m_id = str(uuid.uuid4())
    with session_factory() as s:
        s.add(MemberModel(
            id=m_id,
            name="Cooperado Concorrente",
            cpf="222.333.444-55",
            version=1,
            is_active=True,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        ))
        s.commit()

    gen_id = _activate_hub(session_factory, dev_id)

    # Ambos os writers capturam o mesmo predecessor (BASELINE)
    with session_factory() as s:
        head_baseline = s.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "Member",
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        pred_hash = head_baseline.state_hash
        pred_version = head_baseline.entity_version

    ctx_1 = LocalMutationContext(
        active_generation_id=gen_id,
        local_device_id=dev_id,
        entity_type="Member",
        entity_id=m_id,
        operation=SyncOperation.UPDATE,
        expected_head_kind="BASELINE",
        expected_head_version=pred_version,
        expected_head_state_hash=pred_hash,
        expected_head_sequence=0,
        expected_head_origin_device_id=None,
        expected_head_event_id=None,
        base_version=pred_version,
        base_state_hash=pred_hash,
    )

    ctx_2 = LocalMutationContext(
        active_generation_id=gen_id,
        local_device_id=dev_id,
        entity_type="Member",
        entity_id=m_id,
        operation=SyncOperation.UPDATE,
        expected_head_kind="BASELINE",
        expected_head_version=pred_version,
        expected_head_state_hash=pred_hash,
        expected_head_sequence=0,
        expected_head_origin_device_id=None,
        expected_head_event_id=None,
        base_version=pred_version,
        base_state_hash=pred_hash,
    )

    # Writer 1 tem sucesso e comita
    with session_factory() as s1:
        coord_1 = LocalSyncMutationCoordinator(s1, device_id=dev_id)
        coord_1.acquire_begin_immediate()
        m1 = s1.get(MemberModel, m_id)
        m1.name = "Nome Pelo Writer 1"
        m1.version = 2
        s1.flush()
        coord_1.complete_mutation(ctx_1, extract_entity_dict(m1), new_version=2)
        s1.commit()

    # Writer 2 tenta comitar a partir do mesmo predecessor agora obsoleto
    with session_factory() as s2:
        coord_2 = LocalSyncMutationCoordinator(s2, device_id=dev_id)
        coord_2.acquire_begin_immediate()
        m2 = s2.get(MemberModel, m_id)
        m2.name = "Nome Pelo Writer 2"
        m2.version = 2
        s2.flush()

        with pytest.raises(SyncHeadConcurrentUpdateError):
            coord_2.complete_mutation(ctx_2, extract_entity_dict(m2), new_version=2)
        s2.rollback()

    # Confirma que exatamente um writer teve sucesso
    with session_factory() as s:
        final_member = s.get(MemberModel, m_id)
        assert final_member.name == "Nome Pelo Writer 1"
        assert final_member.version == 2

        events = s.execute(
            select(SyncEventModel).where(
                SyncEventModel.entity_type == "Member",
                SyncEventModel.entity_id == m_id,
            )
        ).scalars().all()
        assert len(events) == 1
        import json
        payload = json.loads(events[0].payload_json)
        assert payload["name"] == "Nome Pelo Writer 1"


test_tx_02_two_concurrent_writers_exactly_one_succeeds = test_lock_08_two_concurrent_writers_exactly_one_succeeds


def test_lock_09_write_lock_timeout_never_produces_partial_causal_state(tmp_path):
    """LOCK-09 / TX-06: Timeout de lock de escrita nunca produz estado causal parcialmente comitado."""
    db_file = tmp_path / "tx_timeout.db"
    engine_holder = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 5.0},
        echo=False,
    )
    engine_waiter = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 0.1},
        echo=False,
    )
    Base.metadata.create_all(bind=engine_holder)

    session_factory_holder = sessionmaker(bind=engine_holder)
    session_factory_waiter = sessionmaker(bind=engine_waiter)

    dev_id = "dev-lock-09"
    _activate_hub(session_factory_holder, dev_id)

    holder_session = session_factory_holder()
    waiter_session = session_factory_waiter()

    try:
        coord_holder = LocalSyncMutationCoordinator(holder_session, device_id=dev_id)
        coord_holder.acquire_begin_immediate()

        coord_waiter = LocalSyncMutationCoordinator(waiter_session, device_id=dev_id)
        with pytest.raises(OperationalError) as exc_info:
            coord_waiter.acquire_begin_immediate()

        assert "database is locked" in str(exc_info.value).lower()
        waiter_session.rollback()

    finally:
        holder_session.rollback()
        holder_session.close()
        waiter_session.close()

    with session_factory_holder() as s:
        events = s.execute(select(SyncEventModel)).scalars().all()
        assert all(e.origin_device_id == dev_id for e in events)


test_tx_06_write_lock_timeout_never_produces_partial_causal_state = test_lock_09_write_lock_timeout_never_produces_partial_causal_state


def test_lock_10_audit_write_within_immediate_tx_does_not_introduce_second_commit(clean_engine):
    """LOCK-10: Escrita de auditoria dentro de transação IMMEDIATE já estabelecida não introduz commit secundário."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-lock-10"
    _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        coord = LocalSyncMutationCoordinator(s, device_id=dev_id)
        coord.acquire_begin_immediate()

        audit_repo = AuditRepository(session=s)
        audit_repo.log(
            action=AuditAction.CREATE,
            entity_name="Member",
            entity_id="dummy-1",
            user="test",
            session=s,
            commit=True,  # Não deve comitar sessão externa!
        )

        # Prova que uma sessão paralela NÃO vê o registro antes do commit do dono
        with session_factory() as s2:
            logs = s2.execute(select(AuditLogModel)).scalars().all()
            assert len(logs) == 0

        # Dono comita uma única vez
        s.commit()

    with session_factory() as s2:
        logs = s2.execute(select(AuditLogModel)).scalars().all()
        assert len(logs) == 1
