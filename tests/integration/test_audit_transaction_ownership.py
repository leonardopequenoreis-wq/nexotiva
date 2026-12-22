# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de posse e ciclo de vida transacional do AuditRepository (AUDIT-TX-01 a AUDIT-TX-07).

Valida de forma executável em SQLite que:
- Sessões fornecidas externamente NUNCA sofrem commit prematuro por AuditRepository.log().
- Mutação de negócio + auditoria transacional comitam e revertem atomicamente.
- Sessões de propriedade interna do AuditRepository comitam normalmente.
- Eventos de segurança (LOGIN_FAILED, LOGOUT) comitam de forma independente.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from coopera.application.auth_service import AuthService
from coopera.domain.entities import Member
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    Base,
    MemberModel,
    UserModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.user_repo import UserRepository
from coopera.infrastructure.security.password_hasher import PasswordHasher


@pytest.fixture
def clean_engine(tmp_path):
    """Engine isolada em arquivo SQLite temporário com schema completo."""
    db_file = tmp_path / "audit_tx_test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 5.0},
        echo=False,
    )
    Base.metadata.create_all(bind=engine)
    return engine


def test_audit_tx_01_shared_transaction_rollback_reverts_business_and_audit(clean_engine):
    """AUDIT-TX-01: Duas escritas de negócio e um log de auditoria compartilham transação externa.

    Injeta falha antes do commit externo. Todas as três escritas devem sofrer rollback.
    """
    session_factory = sessionmaker(bind=clean_engine)

    with session_factory() as s:
        audit_repo = AuditRepository(session=s)
        member_repo = MemberRepository(session=s)

        m1 = Member(name="Cooperado Um", is_active=True)
        m2 = Member(name="Cooperado Dois", is_active=True)

        member_repo.add(m1, commit=False)
        member_repo.add(m2, commit=False)

        audit_repo.log(
            action=AuditAction.CREATE,
            entity_name="Member",
            entity_id=m1.id,
            user="operador",
            session=s,
            commit=True,  # Histórico default: NÃO deve comitar sessão externa
        )

        # Injeta falha / rollback antes do commit externo
        s.rollback()

    # Confirma que nada foi persistido no banco
    with session_factory() as verify_s:
        members = verify_s.execute(select(MemberModel)).scalars().all()
        assert len(members) == 0

        logs = verify_s.execute(select(AuditLogModel)).scalars().all()
        assert len(logs) == 0


def test_audit_tx_02_shared_transaction_commit_persists_business_and_audit_together(clean_engine):
    """AUDIT-TX-02: Transação compartilhada bem-sucedida persiste registros de negócio e auditoria juntos."""
    session_factory = sessionmaker(bind=clean_engine)

    m1_id = None
    with session_factory() as s:
        audit_repo = AuditRepository(session=s)
        member_repo = MemberRepository(session=s)

        m1 = Member(name="Cooperado Válido", is_active=True)
        saved = member_repo.add(m1, commit=False)
        m1_id = saved.id

        audit_repo.log(
            action=AuditAction.CREATE,
            entity_name="Member",
            entity_id=saved.id,
            user="admin",
            details={"name": saved.name},
            session=s,
        )

        s.commit()

    # Confirma que ambos foram persistidos atomicamente
    with session_factory() as verify_s:
        saved_member = verify_s.get(MemberModel, m1_id)
        assert saved_member is not None
        assert saved_member.name == "Cooperado Válido"

        logs = verify_s.execute(
            select(AuditLogModel).where(AuditLogModel.entity_id == m1_id)
        ).scalars().all()
        assert len(logs) == 1
        assert logs[0].action == "CREATE"


def test_audit_tx_03_audit_repo_does_not_commit_externally_supplied_session_even_with_commit_true(clean_engine):
    """AUDIT-TX-03: AuditRepository nunca comita sessão externa, mesmo que commit=True seja passado explicitamente."""
    session_factory = sessionmaker(bind=clean_engine)

    with session_factory() as outer_s:
        # Repositório criado com sua própria sessão (não passada ao init), mas chamado com session=outer_s
        audit_repo = AuditRepository()
        member_repo = MemberRepository(session=outer_s)

        m = Member(name="Cooperado Não Comitado Ainda", is_active=True)
        member_repo.add(m, commit=False)

        # Chamada com session=outer_s e commit=True
        audit_repo.log(
            action=AuditAction.CREATE,
            entity_name="Member",
            entity_id=m.id,
            session=outer_s,
            commit=True,
        )

        # A transação outer_s ainda NÃO foi comitada
        # Inspeciona em uma conexão separada para provar isolamento transacional
        with session_factory() as separate_s:
            members_isolated = separate_s.execute(select(MemberModel)).scalars().all()
            assert len(members_isolated) == 0

            logs_isolated = separate_s.execute(select(AuditLogModel)).scalars().all()
            assert len(logs_isolated) == 0

        # Agora realiza o commit oficial do dono da transação
        outer_s.commit()

    # Agora a sessão separada deve enxergar
    with session_factory() as separate_s:
        members_persisted = separate_s.execute(select(MemberModel)).scalars().all()
        assert len(members_persisted) == 1
        logs_persisted = separate_s.execute(select(AuditLogModel)).scalars().all()
        assert len(logs_persisted) == 1


def test_audit_tx_04_internally_owned_session_commits_normally(clean_engine):
    """AUDIT-TX-04: Sessão de propriedade interna do próprio AuditRepository comita normalmente."""
    # Garante que o repositório use a engine isolada criando sua sessão internamente
    SessionLocal = sessionmaker(bind=clean_engine)
    session_instance = SessionLocal()

    # Passa session_instance como sessão de AuditRepository onde ele se declara dono
    repo = AuditRepository(session=session_instance)
    repo._owns_session = True  # Simula posse interna

    log_entity = repo.log(
        action=AuditAction.LOGIN,
        entity_name="System",
        entity_id="sys-1",
        user="root",
        commit=True,
    )

    # Confirma que foi comitado e persiste na base isolada
    with SessionLocal() as verify_s:
        logs = verify_s.execute(
            select(AuditLogModel).where(AuditLogModel.id == log_entity.id)
        ).scalars().all()
        assert len(logs) == 1
        assert logs[0].action == "LOGIN"


def test_audit_tx_05_failure_during_audit_write_rolls_back_preceding_business_state(clean_engine):
    """AUDIT-TX-05: Falha durante escrita de auditoria não deixa estado de negócio parcial comitado."""
    session_factory = sessionmaker(bind=clean_engine)

    with session_factory() as s:
        audit_repo = AuditRepository(session=s)
        member_repo = MemberRepository(session=s)

        m = Member(name="Cooperado Que Deve Sofrer Rollback", is_active=True)
        member_repo.add(m, commit=False)

        # Simula escrita de auditoria que falha antes do commit
        try:
            audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="Member",
                entity_id=m.id,
                session=s,
            )
            raise RuntimeError("Falha simulada durante auditoria")
        except RuntimeError:
            s.rollback()

    # O cooperado NÃO deve existir
    with session_factory() as verify_s:
        members = verify_s.execute(select(MemberModel)).scalars().all()
        assert len(members) == 0


def test_audit_tx_06_security_audit_events_use_independent_transaction(clean_engine):
    """AUDIT-TX-06: Eventos de segurança (ex: LOGIN_FAILED) persistem em transação independente."""
    session_factory = sessionmaker(bind=clean_engine)

    # Cria usuário ativo no banco
    user_id = str(uuid.uuid4())
    pw_hash = PasswordHasher.hash_password("SenhaCorreta@123")
    with session_factory() as s:
        s.add(UserModel(
            id=user_id,
            username="operador_seguranca",
            full_name="Operador Teste",
            role=UserRole.TECNICO.value,
            password_hash=pw_hash,
            is_active=True,
            must_change_password=False,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        ))
        s.commit()

    with session_factory() as s:
        user_repo = UserRepository(session=s)
        # AuthService usando audit_repo independente vinculado à mesma engine
        audit_session = session_factory()
        audit_repo = AuditRepository(session=audit_session)
        audit_repo._owns_session = True  # Comita independentemente

        auth_svc = AuthService(user_repo=user_repo, audit_repo=audit_repo)

        # Tentativa de login com senha incorreta
        from coopera.domain.exceptions import InvalidCredentialsError
        with pytest.raises(InvalidCredentialsError):
            auth_svc.login("operador_seguranca", "SenhaErrada")

    # Confirma que o evento LOGIN_FAILED foi gravado e comitado apesar do erro
    with session_factory() as verify_s:
        logs = verify_s.execute(
            select(AuditLogModel).where(AuditLogModel.action == "LOGIN_FAILED")
        ).scalars().all()
        assert len(logs) == 1
        assert logs[0].user == "operador_seguranca"


def test_audit_tx_07_existing_transactional_audit_lifecycle(clean_engine):
    """AUDIT-TX-07: Ciclo de vida transacional completo de auditoria preservado."""
    session_factory = sessionmaker(bind=clean_engine)

    with session_factory() as s:
        audit_repo = AuditRepository(session=s)
        audit_repo.log(
            action=AuditAction.LOGIN,
            entity_name="System",
            entity_id="init",
            session=s,
        )
        s.commit()

    with session_factory() as s:
        logs = audit_repo.list_recent(limit=10)
        assert len(logs) >= 1
        assert logs[0].action == AuditAction.LOGIN
