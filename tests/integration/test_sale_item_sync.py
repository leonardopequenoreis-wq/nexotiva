# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integridade de sincronização independente de Sale e SaleItem.

Cobre SALEITEM-01 a SALEITEM-07 conforme P1-C.
"""

import hashlib
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.local_mutation_coordinator import extract_entity_dict
from coopera.application.sync.projections import project_sync_payload
from coopera.domain.entities import Buyer, Product, Sale, SaleItem
from coopera.domain.value_objects import (
    BuyerType,
    PaymentStatus,
    SaleStatus,
)
from coopera.infrastructure.database.models import (
    Base,
    SaleItemModel,
    SaleModel,
    SyncEntityHeadModel,
    SyncEventModel,
)
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository


@pytest.fixture
def clean_engine(tmp_path):
    """Engine isolada em arquivo SQLite temporário com schema completo."""
    db_file = tmp_path / "sale_item_test.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", echo=False)
    Base.metadata.create_all(bind=engine)
    return engine


def _setup_activated_hub_with_products(session_factory, dev_id="dev-sale-01"):
    with session_factory() as s:
        activator = SyncActivationService(session=s)
        gen_id = activator.execute_initial_hub_activation(local_device_id=dev_id)

    # Cadastra comprador e 3 produtos via repositórios
    with session_factory() as s:
        buyer_repo = BuyerRepository(session=s, device_id=dev_id)
        buyer = buyer_repo.add(Buyer(name="Comprador Cooperativo", buyer_type=BuyerType.MERCADO))

        prod_repo = ProductRepository(session=s, device_id=dev_id)
        p1 = prod_repo.add(Product(name="Castanha do Brasil", code="CAST-01", default_unit="kg"))
        p2 = prod_repo.add(Product(name="Açaí Polpa", code="ACAI-01", default_unit="kg"))
        p3 = prod_repo.add(Product(name="Óleo de Andiroba", code="ANDI-01", default_unit="L"))

        return gen_id, buyer.id, p1.id, p2.id, p3.id


def test_saleitem_01_sale_with_three_items_creates_rows_events_heads(clean_engine):
    """SALEITEM-01: Venda com 3 itens cria 1 Sale + 3 SaleItems: 4 linhas de negócio, 4 eventos, 4 cabeçotes."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-sale-01"
    _gen_id, buyer_id, p1_id, p2_id, p3_id = _setup_activated_hub_with_products(session_factory, dev_id)

    with session_factory() as s:
        events_before_ids = set(s.execute(select(SyncEventModel.event_id)).scalars().all())
        heads_before_keys = set(s.execute(select(SyncEntityHeadModel.sync_generation_id, SyncEntityHeadModel.entity_type, SyncEntityHeadModel.entity_id)).all())

    with session_factory() as s:
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale = Sale(
            buyer_id=buyer_id,
            sale_date=date.today(),
            status=SaleStatus.CONFIRMED,
            payment_status=PaymentStatus.PENDING,
            total_amount=Decimal("350.00"),
        )
        items = [
            SaleItem(product_id=p1_id, quantity=Decimal("10.000"), unit_price=Decimal("15.00"), subtotal=Decimal("150.00")),
            SaleItem(product_id=p2_id, quantity=Decimal("20.000"), unit_price=Decimal("5.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p3_id, quantity=Decimal("5.000"), unit_price=Decimal("20.00"), subtotal=Decimal("100.00")),
        ]
        saved_sale = sale_repo.add_with_items(sale, items)

    with session_factory() as s:
        # 1 linha de venda e 3 itens de venda persistidos
        sale_db = s.get(SaleModel, saved_sale.id)
        assert sale_db is not None
        items_db = s.execute(select(SaleItemModel).where(SaleItemModel.sale_id == saved_sale.id)).scalars().all()
        assert len(items_db) == 3

        # 4 novos eventos de sincronização (1 Sale + 3 SaleItem)
        events_after = s.execute(select(SyncEventModel)).scalars().all()
        new_events = [e for e in events_after if e.event_id not in events_before_ids]
        assert len(new_events) == 4

        sale_events = [e for e in new_events if e.entity_type == "Sale"]
        item_events = [e for e in new_events if e.entity_type == "SaleItem"]
        assert len(sale_events) == 1
        assert len(item_events) == 3

        # 4 novos cabeçotes de entidade em sync_entity_heads
        heads_after = s.execute(select(SyncEntityHeadModel)).scalars().all()
        new_heads = [h for h in heads_after if (h.sync_generation_id, h.entity_type, h.entity_id) not in heads_before_keys]
        assert len(new_heads) == 4
        assert len([h for h in new_heads if h.entity_type == "Sale"]) == 1
        assert len([h for h in new_heads if h.entity_type == "SaleItem"]) == 3


def test_saleitem_02_each_sale_item_has_unique_causal_identity(clean_engine):
    """SALEITEM-02: Cada SaleItem possui identidade causal única (entity_id, event_id, state_hash, sequence)."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-sale-02"
    _gen_id, buyer_id, p1_id, p2_id, p3_id = _setup_activated_hub_with_products(session_factory, dev_id)

    with session_factory() as s:
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale = Sale(buyer_id=buyer_id, sale_date=date.today(), total_amount=Decimal("300.00"))
        items = [
            SaleItem(product_id=p1_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p2_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p3_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
        ]
        sale_repo.add_with_items(sale, items)

    with session_factory() as s:
        item_events = s.execute(
            select(SyncEventModel)
            .where(SyncEventModel.entity_type == "SaleItem")
            .order_by(SyncEventModel.sequence.asc())
        ).scalars().all()

        item_event_ids = {e.event_id for e in item_events}
        item_entity_ids = {e.entity_id for e in item_events}
        item_sequences = [e.sequence for e in item_events]

        assert len(item_event_ids) == 3
        assert len(item_entity_ids) == 3
        assert len(set(item_sequences)) == 3


def test_saleitem_03_failure_midway_rolls_back_entire_sale(clean_engine):
    """SALEITEM-03: Falha no meio da criação dos itens reverte toda a transação da venda atomicamente."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-sale-03"
    _gen_id, buyer_id, p1_id, p2_id, p3_id = _setup_activated_hub_with_products(session_factory, dev_id)

    with session_factory() as s:
        events_count_before = s.execute(select(SyncEventModel)).scalars().all()
        heads_count_before = s.execute(select(SyncEntityHeadModel)).scalars().all()

    with session_factory() as s:
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale = Sale(buyer_id=buyer_id, sale_date=date.today(), total_amount=Decimal("300.00"))
        # Terceiro item com ID duplicado ou forçando erro de validação
        bad_item = SaleItem(product_id=p3_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00"))
        # Forçamos falha: product_id nulo para disparar integridade
        bad_item.product_id = None  # NOT NULL constraint em sale_items.product_id

        items = [
            SaleItem(product_id=p1_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p2_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            bad_item,
        ]

        with pytest.raises(IntegrityError):
            sale_repo.add_with_items(sale, items)

    with session_factory() as s:
        # Nenhuma venda ou item foi persistido
        sales_after = s.execute(select(SaleModel)).scalars().all()
        assert len(sales_after) == 0

        items_after = s.execute(select(SaleItemModel)).scalars().all()
        assert len(items_after) == 0

        # Nenhum evento ou cabeçote adicional foi comitado
        events_count_after = s.execute(select(SyncEventModel)).scalars().all()
        assert len(events_count_after) == len(events_count_before)

        heads_count_after = s.execute(select(SyncEntityHeadModel)).scalars().all()
        assert len(heads_count_after) == len(heads_count_before)


def test_saleitem_04_event_sequence_is_contiguous(clean_engine):
    """SALEITEM-04: As sequências dos eventos de venda e itens são estritamente contíguas."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-sale-04"
    _gen_id, buyer_id, p1_id, p2_id, p3_id = _setup_activated_hub_with_products(session_factory, dev_id)

    with session_factory() as s:
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale = Sale(buyer_id=buyer_id, sale_date=date.today(), total_amount=Decimal("300.00"))
        items = [
            SaleItem(product_id=p1_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p2_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p3_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
        ]
        sale_repo.add_with_items(sale, items)

    with session_factory() as s:
        all_events = s.execute(
            select(SyncEventModel).order_by(SyncEventModel.sequence.asc())
        ).scalars().all()
        # Os últimos 4 eventos são a venda e os 3 itens
        last_4 = all_events[-4:]
        seqs = [e.sequence for e in last_4]
        assert seqs == [last_4[0].sequence, last_4[0].sequence + 1, last_4[0].sequence + 2, last_4[0].sequence + 3]


def test_saleitem_05_state_hashes_match_canonical_projections(clean_engine):
    """SALEITEM-05: Os state_hashes de Sale e SaleItem batem exatamente com as projeções canônicas persistidas."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-sale-05"
    gen_id, buyer_id, p1_id, p2_id, _ = _setup_activated_hub_with_products(session_factory, dev_id)

    with session_factory() as s:
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale = Sale(buyer_id=buyer_id, sale_date=date.today(), total_amount=Decimal("200.00"))
        items = [
            SaleItem(product_id=p1_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p2_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
        ]
        saved_sale = sale_repo.add_with_items(sale, items)

    with session_factory() as s:
        # Re-extrai e recalcula do SQLite para a Venda
        sale_model = s.get(SaleModel, saved_sale.id)
        sale_raw = extract_entity_dict(sale_model)
        sale_proj = project_sync_payload("Sale", sale_raw)
        expected_sale_hash = hashlib.sha256(jcs_canonical_bytes(sale_proj)).hexdigest()

        sale_head = s.execute(select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == "Sale",
            SyncEntityHeadModel.entity_id == saved_sale.id,
        )).scalar_one()
        assert sale_head.state_hash == expected_sale_hash

        # Re-extrai e recalcula para cada item
        for item_model in s.execute(select(SaleItemModel).where(SaleItemModel.sale_id == saved_sale.id)).scalars().all():
            item_raw = extract_entity_dict(item_model)
            item_proj = project_sync_payload("SaleItem", item_raw)
            expected_item_hash = hashlib.sha256(jcs_canonical_bytes(item_proj)).hexdigest()

            item_head = s.execute(select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "SaleItem",
                SyncEntityHeadModel.entity_id == item_model.id,
            )).scalar_one()
            assert item_head.state_hash == expected_item_hash


def test_saleitem_06_sale_status_update_does_not_emit_item_events(clean_engine):
    """SALEITEM-06: Atualizações de status da venda não emitem eventos duplicados desnecessários para itens inalterados."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-sale-06"
    _gen_id, buyer_id, p1_id, p2_id, _ = _setup_activated_hub_with_products(session_factory, dev_id)

    with session_factory() as s:
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale = Sale(buyer_id=buyer_id, sale_date=date.today(), total_amount=Decimal("200.00"))
        items = [
            SaleItem(product_id=p1_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
            SaleItem(product_id=p2_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
        ]
        saved_sale = sale_repo.add_with_items(sale, items)

    with session_factory() as s:
        events_before = s.execute(select(SyncEventModel)).scalars().all()
        item_events_before = [e for e in events_before if e.entity_type == "SaleItem"]
        assert len(item_events_before) == 2

        # Atualiza apenas o status da venda
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale_repo.update_status(saved_sale.id, SaleStatus.CANCELLED, PaymentStatus.CANCELLED)

    with session_factory() as s:
        events_after = s.execute(select(SyncEventModel)).scalars().all()
        item_events_after = [e for e in events_after if e.entity_type == "SaleItem"]
        # Nenhum novo evento de item foi emitido
        assert len(item_events_after) == 2

        sale_events = [e for e in events_after if e.entity_type == "Sale"]
        # Apenas 1 evento UPDATE de venda foi emitido
        assert len(sale_events) == 2  # 1 CREATE + 1 UPDATE


def test_saleitem_07_no_mutation_bypasses_v1_coordinator(clean_engine):
    """SALEITEM-07: Nenhuma mutação de SaleItem contorna o coordenador local v1 (cabeçotes e sequências sempre presentes)."""
    session_factory = sessionmaker(bind=clean_engine)
    dev_id = "dev-sale-07"
    gen_id, buyer_id, p1_id, _, _ = _setup_activated_hub_with_products(session_factory, dev_id)

    with session_factory() as s:
        sale_repo = SaleRepository(session=s, device_id=dev_id)
        sale = Sale(buyer_id=buyer_id, sale_date=date.today(), total_amount=Decimal("100.00"))
        items = [
            SaleItem(product_id=p1_id, quantity=Decimal("10.000"), unit_price=Decimal("10.00"), subtotal=Decimal("100.00")),
        ]
        saved_sale = sale_repo.add_with_items(sale, items)

    with session_factory() as s:
        # Garante que todo SaleItem possui cabeçote causal e evento v1 correspondente
        item_models = s.execute(select(SaleItemModel).where(SaleItemModel.sale_id == saved_sale.id)).scalars().all()
        for im in item_models:
            head = s.execute(select(SyncEntityHeadModel).where(
                SyncEntityHeadModel.sync_generation_id == gen_id,
                SyncEntityHeadModel.entity_type == "SaleItem",
                SyncEntityHeadModel.entity_id == im.id,
            )).scalar_one_or_none()
            assert head is not None
            assert head.revision_kind == "EVENT"
            assert head.sequence > 0

            event = s.execute(select(SyncEventModel).where(
                SyncEventModel.sync_generation_id == gen_id,
                SyncEventModel.entity_type == "SaleItem",
                SyncEventModel.entity_id == im.id,
            )).scalar_one_or_none()
            assert event is not None
            assert event.protocol_version == 1
            assert event.sequence == head.sequence
