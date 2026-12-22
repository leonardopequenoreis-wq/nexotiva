# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para montagem e exportação canônica de lotes de sincronização (SyncBatch)."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from coopera.application.sync.outbox_service import SyncOutboxService
from coopera.config import config
from coopera.domain.entities import Member, Product, ProductionRecord
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


def test_generate_and_export_sync_batch(db_session, tmp_path: Path):
    member_repo = MemberRepository(session=db_session)
    product_repo = ProductRepository(session=db_session)
    prod_repo = ProductionRepository(session=db_session)
    sync_repo = SyncEventRepository(session=db_session)

    # 1. Cria entidades
    m = member_repo.add(Member(name="João de Barro", internal_code="JB-01", cpf="000.111.222-33", admission_date=date(2025, 3, 1)))
    p = product_repo.add(Product(name="Farinha de Mandioca", code="FAR-01", category="Agroflorestal", default_unit="kg"))
    _ = prod_repo.add(ProductionRecord(
        member_id=m.id,
        product_id=p.id,
        production_date=date(2025, 3, 5),
        quantity=Decimal("50.000"),
        unit="kg",
        unit_price=Decimal("8.00"),
        total_value=Decimal("400.00"),
    ))

    # 2. Gera lote completo a partir de sequence 0
    service = SyncOutboxService(sync_repo=sync_repo)
    batch = service.generate_export_batch(since_sequence=0, limit=100)

    assert batch.protocol_version == config.sync.protocol_version
    assert batch.schema_version == config.sync.schema_version
    assert batch.app_version == config.version
    assert batch.first_sequence == 1
    assert batch.last_sequence == 3
    assert batch.events_count == 3
    assert len(batch.events) == 3

    # 3. Exporta para arquivo JSON
    out_file = tmp_path / "sync_batch_test.json"
    json_str = service.export_batch_to_json(batch, target_path=out_file)

    assert out_file.exists()
    file_content = out_file.read_text(encoding="utf-8")
    assert file_content == json_str

    parsed = json.loads(json_str)
    assert parsed["first_sequence"] == 1
    assert parsed["last_sequence"] == 3
    assert len(parsed["events"]) == 3
    assert parsed["events"][0]["entity_type"] == "Member"
    assert parsed["events"][1]["entity_type"] == "Product"
    assert parsed["events"][2]["entity_type"] == "ProductionRecord"

    # 4. Lote incremental (apenas a partir da sequência 2)
    incremental_batch = service.generate_export_batch(since_sequence=2, limit=100)
    assert incremental_batch.events_count == 1
    assert incremental_batch.first_sequence == 3
    assert incremental_batch.last_sequence == 3
    assert incremental_batch.events[0].entity_type == "ProductionRecord"
