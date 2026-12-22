# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração de canonicalização RFC 8785 e cálculo de hash de estado (CANON-INTEGRATION).

Cobre CANON-INTEGRATION-01 a CANON-INTEGRATION-06:
- CANON-INTEGRATION-01: Hash baseline bate com a projeção recalculada do SQLite.
- CANON-INTEGRATION-02: Cabeçote de CREATE bate com estado ORM persistido.
- CANON-INTEGRATION-03: Cabeçote de UPDATE bate com estado ORM após recarga a frio (cold reload).
- CANON-INTEGRATION-04: Cabeçote de DELETE bate com estado de tombstone persistido.
- CANON-INTEGRATION-05: Decimais com escalas textuais diferentes (ex: Decimal("50.0") vs Decimal("50.00")) mas mesma precisão de coluna normalizam identicamente.
- CANON-INTEGRATION-06: Datetime persistido no SQLite e recarregado produz o mesmo hash de estado canônico.
"""

import hashlib
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.local_mutation_coordinator import extract_entity_dict
from coopera.application.sync.projections import project_sync_payload
from coopera.domain.entities import Member
from coopera.domain.value_objects import (
    BuyerType,
    RevisionKind,
)
from coopera.infrastructure.database.models import (
    Base,
    BuyerModel,
    MemberModel,
    ProductModel,
    SaleItemModel,
    SyncEntityHeadModel,
    SyncEventModel,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository


@pytest.fixture
def clean_engine(tmp_path):
    """Engine isolada em arquivo SQLite temporário com schema completo."""
    db_file = tmp_path / "canon_test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"timeout": 5.0},
        echo=False,
    )
    Base.metadata.create_all(bind=engine)
    return engine


def _activate_hub(session_factory, dev_id="dev-canon-01"):
    with session_factory() as session:
        activator = SyncActivationService(session=session)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)
        return gen_id


def test_canon_01_baseline_state_hash_matches_recalculated_sqlite_projection(clean_engine):
    """CANON-INTEGRATION-01: Hash baseline bate com a projeção recalculada do SQLite."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-canon-01"

    # Prepara entidades antes da ativação
    m_id = str(uuid.uuid4())
    p_id = str(uuid.uuid4())
    b_id = str(uuid.uuid4())

    with session_factory() as s:
        s.add(MemberModel(
            id=m_id, name="Maria da Silva", cpf="111.222.333-44", version=1,
            is_active=True, sync_status="SYNCED", created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        s.add(ProductModel(
            id=p_id, name="Castanha do Brasil", code="CAST-01", default_unit="kg",
            version=1, is_active=True, sync_status="SYNCED", created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        s.add(BuyerModel(
            id=b_id, name="Cooperativa Central", buyer_type=BuyerType.AGROINDUSTRIA.value,
            version=1, is_active=True, sync_status="SYNCED", created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        s.commit()

    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        heads = s.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.revision_kind == RevisionKind.BASELINE.value,
            )
        ).scalars().all()

        assert len(heads) == 3

        for head in heads:
            # Carrega fresh do SQLite
            if head.entity_type == "Member":
                model = s.get(MemberModel, head.entity_id)
            elif head.entity_type == "Product":
                model = s.get(ProductModel, head.entity_id)
            elif head.entity_type == "Buyer":
                model = s.get(BuyerModel, head.entity_id)
            else:
                pytest.fail(f"Tipo desconhecido: {head.entity_type}")

            raw = extract_entity_dict(model)
            proj = project_sync_payload(head.entity_type, raw)
            expected_hash = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()

            assert head.state_hash == expected_hash
            assert head.origin_device_id is None
            assert head.event_id is None
            assert head.sequence == 0


def test_canon_02_create_head_matches_persisted_orm_state(clean_engine):
    """CANON-INTEGRATION-02: Cabeçote de CREATE bate com estado ORM persistido."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-canon-02"
    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        new_member = repo.add(Member(
            name="João das Castanhas",
            cpf="222.333.444-55",
            community="Comunidade Tapajós",
            admission_date=date(2026, 1, 15),
        ))
        m_id = new_member.id

    with session_factory() as s:
        # Carrega modelo e cabeçote persistidos
        m_model = s.get(MemberModel, m_id)
        raw = extract_entity_dict(m_model)
        proj = project_sync_payload("Member", raw)
        expected_hash = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()

        head = s.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "Member",
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        assert head.state_hash == expected_hash
        assert head.revision_kind == RevisionKind.EVENT.value
        assert head.origin_device_id == dev_id
        assert head.sequence >= 1
        assert head.entity_version == 1

        event = s.execute(
            select(SyncEventModel).where(
                SyncEventModel.sync_generation_id == gen_id,
                SyncEventModel.entity_type == "Member",
                SyncEventModel.entity_id == m_id,
            )
        ).scalar_one()

        assert event.new_state_hash == expected_hash
        assert event.operation == "CREATE"


def test_canon_03_update_head_matches_orm_state_after_cold_reload(clean_engine):
    """CANON-INTEGRATION-03: Cabeçote de UPDATE bate com estado ORM após recarga a frio (cold reload)."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-canon-03"
    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        created = repo.add(Member(name="Nome Inicial", cpf="333.444.555-66"))
        m_id = created.id

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        m = repo.get_by_id(m_id)
        m.name = "Nome Modificado Após Cold Reload"
        repo.update(m)

    # Força descarte de pools/caches para recarga a frio do SQLite em disco
    clean_engine.dispose()

    with sessionmaker(bind=clean_engine)() as s:
        m_reloaded = s.get(MemberModel, m_id)
        raw = extract_entity_dict(m_reloaded)
        proj = project_sync_payload("Member", raw)
        expected_hash = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()

        head = s.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "Member",
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        assert head.state_hash == expected_hash
        assert head.entity_version == 2

        event = s.execute(
            select(SyncEventModel).where(
                SyncEventModel.sync_generation_id == gen_id,
                SyncEventModel.entity_type == "Member",
                SyncEventModel.entity_id == m_id,
                SyncEventModel.operation == "UPDATE",
            )
        ).scalar_one()

        assert event.new_state_hash == expected_hash


def test_canon_04_delete_head_matches_persisted_tombstone_state(clean_engine):
    """CANON-INTEGRATION-04: Cabeçote de DELETE bate com estado de tombstone persistido."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-canon-04"
    gen_id = _activate_hub(session_factory, dev_id)

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        created = repo.add(Member(name="Cooperado a Deletar", cpf="444.555.666-77"))
        m_id = created.id

    with session_factory() as s:
        repo = MemberRepository(session=s, device_id=dev_id)
        m = repo.get_by_id(m_id)
        # Soft delete: marca deleted_at e inativa
        m.deleted_at = datetime.now(UTC)
        m.is_active = False
        repo.update(m)

    with session_factory() as s:
        # Carrega o modelo com deleted_at preenchido diretamente
        m_tombstone = s.get(MemberModel, m_id)
        assert m_tombstone.deleted_at is not None

        raw = extract_entity_dict(m_tombstone)
        proj = project_sync_payload("Member", raw)
        expected_tombstone_hash = hashlib.sha256(jcs_canonical_bytes(proj)).hexdigest()

        head = s.execute(
            select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "Member",
                SyncEntityHeadModel.entity_id == m_id,
            )
        ).scalar_one()

        assert head.state_hash == expected_tombstone_hash

        event = s.execute(
            select(SyncEventModel).where(
                SyncEventModel.sync_generation_id == gen_id,
                SyncEventModel.entity_type == "Member",
                SyncEventModel.entity_id == m_id,
                SyncEventModel.operation == "DELETE",
            )
        ).scalar_one()

        assert event.new_state_hash == expected_tombstone_hash
        assert event.operation == "DELETE"


def test_canon_05_decimals_with_differing_textual_scales_normalize_identically(clean_engine):
    """CANON-INTEGRATION-05: Decimais com escalas textuais diferentes mas mesma precisão de coluna normalizam identicamente."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-canon-05"
    _activate_hub(session_factory, dev_id)

    # Cria produtos e venda
    p_id = str(uuid.uuid4())
    b_id = str(uuid.uuid4())
    with session_factory() as s:
        s.add(ProductModel(
            id=p_id, name="Cacau Nativo", code="CAC-01", default_unit="kg",
            version=1, is_active=True, sync_status="SYNCED", created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        s.add(BuyerModel(
            id=b_id, name="Comprador Cacau", buyer_type=BuyerType.MERCADO.value,
            version=1, is_active=True, sync_status="SYNCED", created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
        s.commit()

    # Venda 1 com Decimais formatados com 1 casa decimal
    item_1 = SaleItemModel(
        id=str(uuid.uuid4()),
        sale_id=str(uuid.uuid4()),
        product_id=p_id,
        quantity=Decimal("50.5"),        # scale da coluna é 3 -> deve virar 50.500
        unit_price=Decimal("20.0"),      # scale da coluna é 2 -> deve virar 20.00
        subtotal=Decimal("1010.0"),      # scale da coluna é 2 -> deve virar 1010.00
    )

    # Venda 2 com Decimais formatados com as casas completas
    item_2 = SaleItemModel(
        id=item_1.id,
        sale_id=item_1.sale_id,
        product_id=p_id,
        quantity=Decimal("50.500"),
        unit_price=Decimal("20.00"),
        subtotal=Decimal("1010.00"),
    )

    # Extrai dicionários via extract_entity_dict (que quantiza pela escala da coluna)
    dict_1 = extract_entity_dict(item_1)
    dict_2 = extract_entity_dict(item_2)

    # Projeta payloads
    proj_1 = project_sync_payload("SaleItem", dict_1)
    proj_2 = project_sync_payload("SaleItem", dict_2)

    # Verifica canonicalização RFC 8785 byte a byte
    bytes_1 = jcs_canonical_bytes(proj_1)
    bytes_2 = jcs_canonical_bytes(proj_2)

    assert bytes_1 == bytes_2
    assert hashlib.sha256(bytes_1).hexdigest() == hashlib.sha256(bytes_2).hexdigest()


def test_canon_06_persisted_datetime_reloaded_produces_identical_state_hash(clean_engine):
    """CANON-INTEGRATION-06: Datetime persistido no SQLite e recarregado produz o mesmo hash de estado canônico."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-canon-06"
    _activate_hub(session_factory, dev_id)

    dt_exact = datetime(2026, 6, 15, 10, 20, 30, 456789, tzinfo=UTC)
    m_id = str(uuid.uuid4())

    with session_factory() as s:
        m = MemberModel(
            id=m_id,
            name="Membro Datetime Teste",
            cpf="555.666.777-88",
            version=1,
            is_active=True,
            sync_status="SYNCED",
            created_at=dt_exact,
            updated_at=dt_exact,
        )
        # Calcula hash canônico esperado em memória
        raw_pre = extract_entity_dict(m)
        proj_pre = project_sync_payload("Member", raw_pre)
        hash_pre = hashlib.sha256(jcs_canonical_bytes(proj_pre)).hexdigest()

        s.add(m)
        s.commit()

    # Cold reload
    clean_engine.dispose()

    with sessionmaker(bind=clean_engine)() as s:
        m_reloaded = s.get(MemberModel, m_id)
        raw_post = extract_entity_dict(m_reloaded)
        proj_post = project_sync_payload("Member", raw_post)
        hash_post = hashlib.sha256(jcs_canonical_bytes(proj_post)).hexdigest()

        # O hash após reload deve ser estritamente idêntico
        assert hash_post == hash_pre
