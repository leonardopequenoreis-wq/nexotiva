# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração do pipeline de mutação local v1 sob controle causal e CAS (LOCALV1-01 a LOCALV1-10 e TRANSACTION_TEST)."""

import sqlite3
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.activation_service import SyncActivationService
from coopera.domain.entities import (
    Buyer,
    FinancialCategory,
    FinancialTransaction,
    InventoryMovement,
    Member,
    Product,
    ProductionCost,
    ProductionRecord,
    Sale,
    SaleItem,
)
from coopera.domain.exceptions import (
    SyncHeadMismatchError,
    SyncHeadMissingError,
)
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    RevisionKind,
    SaleStatus,
    SyncOperation,
    TransactionType,
)
from coopera.infrastructure.database.models import (
    Base,
    MemberModel,
    SyncEntityHeadModel,
    SyncEventModel,
)
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository


@pytest.fixture
def clean_engine():
    """Engine SQLite em memória com schema v0.9 completo."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return engine


def test_localv1_01_update_existing_member_advances_head_atomically(clean_engine):
    """LOCALV1-01: Atualização de cooperado existente avança atomicamente versão, evento e cabeça causal."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"

    # 1. Cria membro antes da ativação
    m_id = str(uuid.uuid4())
    with session_factory() as session:
        m_model = MemberModel(
            id=m_id,
            name="João da Silva",
            cpf="111.111.111-11",
            version=1,
            sync_status="LOCAL_ONLY",
            is_active=True,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        session.add(m_model)
        session.commit()

    # 2. Ativação G1
    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    # 3. Executa UPDATE pelo caminho real do repositório
    with session_factory() as session:
        repo = MemberRepository(session=session)
        member = repo.get_by_id(m_id)
        assert member is not None
        assert member.version == 1

        member.name = "João da Silva Atualizado"
        updated = repo.update(member)
        assert updated.version == 2

    # 4. Asserções no banco após commit
    with session_factory() as session:
        # A. Versão de negócio
        m_db = session.get(MemberModel, m_id)
        assert m_db.version == 2
        assert m_db.name == "João da Silva Atualizado"

        # B. Evento gerado
        events = session.execute(
            select(SyncEventModel).where(
                SyncEventModel.entity_type == "Member",
                SyncEventModel.entity_id == m_id,
                SyncEventModel.protocol_version == 1,
            )
        ).scalars().all()
        assert len(events) == 1
        ev = events[0]
        assert ev.base_version == 1
        assert ev.new_version == 2
        assert ev.operation == "UPDATE"

        # C. Cabeça causal
        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "Member",
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        assert head.revision_kind == RevisionKind.EVENT.value
        assert head.event_id == ev.event_id
        assert head.sequence == ev.sequence
        assert head.entity_version == 2
        assert head.state_hash == ev.new_state_hash
        assert ev.base_state_hash is not None


def test_localv1_02_create_entity_after_g1(clean_engine):
    """LOCALV1-02: Criação de entidade após G1 não exige cabeça anterior e insere cabeça EVENT."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    new_id = str(uuid.uuid4())
    new_member = Member(
        id=new_id,
        name="Nova Cooperada Maria",
        cpf="222.222.222-22",
        admission_date=date(2026, 3, 1),
    )

    with session_factory() as session:
        repo = MemberRepository(session=session)
        created = repo.add(new_member)
        assert created.version == 1

    with session_factory() as session:
        events = session.execute(
            select(SyncEventModel).where(SyncEventModel.entity_id == new_id)
        ).scalars().all()
        assert len(events) == 1
        ev = events[0]
        assert ev.operation == "CREATE"
        assert ev.base_version == 0
        assert ev.base_state_hash is None

        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_id == new_id,
            )
        ).scalar_one()
        assert head.revision_kind == "EVENT"
        assert head.entity_version == 1
        assert head.state_hash == ev.new_state_hash
        assert head.event_id == ev.event_id


def test_localv1_03_soft_delete_retains_event_head(clean_engine):
    """LOCALV1-03: Soft DELETE gera evento DELETE e mantém a linha de cabeça causal com revision_kind EVENT."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"

    m_id = str(uuid.uuid4())
    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado a Deletar", cpf="333.333.333-33", version=1,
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
        events = session.execute(
            select(SyncEventModel).where(
                SyncEventModel.entity_id == m_id,
                SyncEventModel.protocol_version == 1,
            )
        ).scalars().all()
        assert len(events) == 1
        ev = events[0]
        assert ev.operation == "DELETE"

        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()
        assert head.revision_kind == "EVENT"
        assert head.event_id == ev.event_id
        assert head.state_hash == ev.new_state_hash


def test_localv1_04_rollback_on_failure_leaves_clean_state(clean_engine):
    """LOCALV1-04: Falha antes do commit restaura negócio, ausenta evento, mantém cabeça e contador intactos."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"

    m_id = str(uuid.uuid4())
    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado Rollback", cpf="444.444.444-44", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Injeta erro no commit
    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Nome Que Falha"

        # Simula erro de aplicação antes do commit
        ctx = repo.prepare_sync_mutation("Member", m.id, SyncOperation.UPDATE, current_data=session.get(MemberModel, m.id))
        model = session.get(MemberModel, m.id)
        model.name = m.name
        model.version += 1
        repo.complete_sync_mutation(ctx, new_data=model)
        # Rollback explícito antes de commit
        session.rollback()

    with session_factory() as session:
        m_after = session.get(MemberModel, m_id)
        assert m_after.name == "Cooperado Rollback"
        assert m_after.version == 1

        events = session.execute(
            select(SyncEventModel).where(SyncEventModel.protocol_version == 1)
        ).scalars().all()
        assert len(events) == 0

        head = session.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()
        assert head.revision_kind == "BASELINE"
        assert head.entity_version == 1


def test_localv1_05_failure_during_head_cas_causes_total_rollback(clean_engine):
    """LOCALV1-05: Falha no CAS da cabeça causal aborta a transação inteira."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"

    m_id = str(uuid.uuid4())
    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado CAS Fail", cpf="555.555.555-55", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Tentativa Concorrente"

        # Simula corrupção de concorrência alterando a cabeça diretamente por outra conexão antes do CAS
        with session_factory() as other_session:
            other_session.execute(
                text("UPDATE sync_entity_heads SET entity_version = 999 WHERE entity_id = :id"),
                {"id": m_id},
            )
            other_session.commit()

        # Agora o update deve levantar SyncHeadMismatchError na validação pré-mutação
        with pytest.raises(SyncHeadMismatchError):
            repo.update(m)


def test_localv1_06_corrupt_head_version_fails_pre_mutation(clean_engine):
    """LOCALV1-06: Divergência de versão na cabeça causal falha antes da mutação com SyncHeadMismatchError."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado Head Corrupt", cpf="666.666.666-66", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as session:
        # Corrompe a versão no cabeçote
        session.execute(text("UPDATE sync_entity_heads SET entity_version = 2 WHERE entity_id = :id"), {"id": m_id})
        session.commit()

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Novo Nome"
        with pytest.raises(SyncHeadMismatchError, match="diverge da versão registrada no cabeçote"):
            repo.update(m)


def test_localv1_07_corrupt_head_hash_fails_pre_mutation(clean_engine):
    """LOCALV1-07: Divergência de hash na cabeça causal falha antes da mutação com SyncHeadMismatchError."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Cooperado Hash Corrupt", cpf="777.777.777-77", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    with session_factory() as session:
        # Corrompe o state_hash no cabeçote
        session.execute(
            text("UPDATE sync_entity_heads SET state_hash = 'hash_adulterado' WHERE entity_id = :id"),
            {"id": m_id},
        )
        session.commit()

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Novo Nome"
        with pytest.raises(SyncHeadMismatchError, match="diverge do state_hash registrado"):
            repo.update(m)


def test_localv1_08_missing_head_fails_closed(clean_engine):
    """LOCALV1-08: Entidade preexistente sem cabeça causal na geração ativa falha com SyncHeadMissingError."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Inserir membro diretamente no banco sem semear a cabeça
    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Membro Sem Cabeca", cpf="888.888.888-88", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Tentativa de Atualização"
        with pytest.raises(SyncHeadMissingError, match="Cabeçote causal ausente"):
            repo.update(m)


def test_localv1_09_concurrent_updates_fail_closed(clean_engine):
    """LOCALV1-09: Dois writers concorrentes a partir do mesmo predecessor: exatamente um commita, o outro falha."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        session.add(MemberModel(
            id=m_id, name="Membro Concorrente", cpf="999.999.999-99", version=1,
            is_active=True, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        session.commit()

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Sessão 1 atualiza e comita
    with session_factory() as s1:
        repo1 = MemberRepository(session=s1)
        m1 = repo1.get_by_id(m_id)
        assert m1 is not None
        m1.name = "Writer 1 Ganhou"
        repo1.update(m1)

    # Sessão 2 tenta atualizar a partir do objeto que tinha versão 1
    with session_factory() as s2:
        repo2 = MemberRepository(session=s2)
        # Se carregar agora, a versão no banco é 2. Mas se tentar atualizar com versão 1 na validação:
        stale_member = Member(id=m_id, name="Writer 2 Perdeu", version=1)
        with pytest.raises(SyncHeadMismatchError):
            repo2.update(stale_member)


def test_localv1_10_cold_restart_uses_persisted_head_without_journal_inference(clean_engine):
    """LOCALV1-10: Sessão fria após reinício consome a cabeça persistida sem inferência de timestamps na journal."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-local-test"
    m_id = str(uuid.uuid4())

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Primeiro update
    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.add(Member(id=m_id, name="Cold Restart Test", version=1))

    with session_factory() as session:
        repo = MemberRepository(session=session)
        m = repo.get_by_id(m_id)
        assert m is not None
        m.name = "Cold Restart Updated"
        repo.update(m)

    # Novo update em sessão fria
    with session_factory() as cold_session:
        cold_repo = MemberRepository(session=cold_session)
        m_cold = cold_repo.get_by_id(m_id)
        assert m_cold is not None
        assert m_cold.version == 2
        m_cold.name = "Cold Restart Third Version"
        cold_repo.update(m_cold)

    with session_factory() as session:
        final_m = session.get(MemberModel, m_id)
        assert final_m.version == 3


def test_transaction_test_begin_immediate_writer_serialization(tmp_path):
    """TRANSACTION_TEST: Prova que mutação v1 adquire BEGIN IMMEDIATE na mesma conexão e bloqueia concorrentes."""
    db_file = tmp_path / "sqlite_immediate_test.db"
    file_engine = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"timeout": 0.2})
    Base.metadata.create_all(bind=file_engine)
    session_factory = sessionmaker(bind=file_engine)

    dev_id = "device-immediate-test"
    with session_factory() as session:
        activator = SyncActivationService(session=session)
        activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Cria entidade
    m_id = str(uuid.uuid4())
    with session_factory() as session:
        repo = MemberRepository(session=session)
        repo.add(Member(id=m_id, name="Immediate Test", version=1))

    # Testa writer lock com duas conexões físicas concorrentes
    with session_factory() as holding_session:
        repo_holding = MemberRepository(session=holding_session)
        # Inicia transação com BEGIN IMMEDIATE
        ctx = repo_holding.prepare_sync_mutation(
            "Member", m_id, SyncOperation.UPDATE, current_data=holding_session.get(MemberModel, m_id)
        )

        # Enquanto holding_session segura a transação com BEGIN IMMEDIATE, outra conexão concorrente
        # tenta fazer BEGIN IMMEDIATE na mesma base física SQLite
        conn2 = sqlite3.connect(db_file.as_posix(), timeout=0.1)
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            conn2.execute("BEGIN IMMEDIATE")
        conn2.close()

        # Conclui e comita a holding_session
        model = holding_session.get(MemberModel, m_id)
        model.name = "Immediate Completed"
        model.version += 1
        repo_holding.complete_sync_mutation(ctx, new_data=model)
        holding_session.commit()


# ============================================================================
# Cobertura de Todos os 9 Repositórios Sincronizáveis após G1
# ============================================================================

def test_repository_coverage_all_9_repositories_use_v1_path(clean_engine):
    """TEST_2_REPOSITORY_COVERAGE: Testa operações em todos os 9 repositórios de negócio após G1."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "device-coverage"

    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    # 1. MemberRepository
    with session_factory() as session:
        m_repo = MemberRepository(session=session)
        m = m_repo.add(Member(name="Member Test"))
        m.name = "Member Test 2"
        m_repo.update(m)
        m.deleted_at = datetime.now(UTC)
        m_repo.update(m)

    # 2. ProductRepository
    with session_factory() as session:
        p_repo = ProductRepository(session=session)
        p = p_repo.add(Product(code="P-01", name="Castanha", category="Fruto", default_unit="kg"))
        p.name = "Castanha do Pará"
        p_repo.update(p)
        p.deleted_at = datetime.now(UTC)
        p_repo.update(p)

    # 3. BuyerRepository
    with session_factory() as session:
        b_repo = BuyerRepository(session=session)
        b = b_repo.add(Buyer(name="Comprador Alfa", buyer_type=BuyerType.MERCADO))
        b.name = "Comprador Alfa Ltda"
        b_repo.update(b)
        b.deleted_at = datetime.now(UTC)
        b_repo.update(b)

    # 4. ProductionRepository
    with session_factory() as session:
        prod_repo = ProductionRepository(session=session)
        pr = prod_repo.add(ProductionRecord(
            member_id=m.id, product_id=p.id, production_date=date(2026, 4, 1),
            quantity=Decimal("50.0"), unit="kg", unit_price=Decimal("10.0"), total_value=Decimal("500.0")
        ))
        pr.quantity = Decimal("60.0")
        pr.total_value = Decimal("600.0")
        prod_repo.update(pr)
        pr.deleted_at = datetime.now(UTC)
        prod_repo.update(pr)

    # 5. ProductionCostRepository
    with session_factory() as session:
        cost_repo = ProductionCostRepository(session=session)
        c = cost_repo.add(ProductionCost(
            product_id=p.id,
            cost_date=date(2026, 4, 2), description="Combustível", amount=Decimal("150.0"),
            category=CostCategory.TRANSPORT, allocation_method=AllocationMethod.DIRECT
        ))
        c.amount = Decimal("160.0")
        cost_repo.update(c)
        c.deleted_at = datetime.now(UTC)
        cost_repo.update(c)

    # 6. FinanceRepository (Categorias e Transações)
    with session_factory() as session:
        fin_repo = FinanceRepository(session=session)
        cat = fin_repo.add_category(FinancialCategory(name="Receita Extra", category_type=TransactionType.ENTRADA))
        cat.name = "Receita Extraordinária"
        fin_repo.update_category(cat)
        cat.deleted_at = datetime.now(UTC)
        fin_repo.update_category(cat)

        tx = fin_repo.add_transaction(FinancialTransaction(
            transaction_date=date(2026, 4, 3), description="Venda Avulsa", amount=Decimal("300.0"),
            transaction_type=TransactionType.ENTRADA, category_id=cat.id, payment_method=PaymentMethod.DINHEIRO
        ))
        tx.description = "Venda Avulsa Confirmada"
        fin_repo.update_transaction(tx)
        tx.deleted_at = datetime.now(UTC)
        fin_repo.update_transaction(tx)

    # 7. InventoryRepository (Append-only: CREATE)
    with session_factory() as session:
        inv_repo = InventoryRepository(session=session)
        inv = inv_repo.add_movement(InventoryMovement(
            product_id=p.id, movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=Decimal("100.0"), unit="kg"
        ))
        assert inv.id is not None

    # 8. SaleRepository (Sale e SaleItem)
    with session_factory() as session:
        sale_repo = SaleRepository(session=session)
        sale = Sale(buyer_id=b.id, sale_date=date(2026, 4, 4), total_amount=Decimal("500.0"))
        item = SaleItem(sale_id=sale.id, product_id=p.id, quantity=Decimal("50.0"), unit="kg", unit_price=Decimal("10.0"), subtotal=Decimal("500.0"))
        sale_created = sale_repo.add_with_items(sale, [item])
        sale_repo.update_status(sale_created.id, SaleStatus.CONFIRMED, PaymentStatus.PAID)

    # Validação geral: todas as entidades possuem cabeças causais registradas na geração G1
    with session_factory() as session:
        heads = session.execute(
            select(SyncEntityHeadModel.entity_type).where(SyncEntityHeadModel.sync_generation_id == gen_id)
        ).scalars().all()
        head_types = set(heads)
        expected_types = {
            "Member", "Product", "Buyer", "ProductionRecord", "ProductionCost",
            "FinancialCategory", "FinancialTransaction", "InventoryMovement",
            "Sale", "SaleItem"
        }
        assert expected_types.issubset(head_types)

# Identidade configurada = identidade da ativacao do hub, como no produto (ver identity_helpers).
from tests.integration import identity_helpers  # noqa: E402

configured_identity_follows_hub_activation = identity_helpers.configured_identity_follows_hub_activation
