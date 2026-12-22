# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o fluxo de registro e consolidação de Produção."""

from datetime import date
from decimal import Decimal

import pytest

from coopera.application.dtos import (
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
)
from coopera.application.member_service import MemberService
from coopera.application.product_service import ProductService
from coopera.application.production_service import ProductionService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.repositories.audit_repo import AuditRepository


def test_record_production_success(
    production_service: ProductionService,
    member_service: MemberService,
    product_service: ProductService,
):
    """Testa o registro bem-sucedido de uma colheita/entrega de cooperado."""
    member = member_service.create_member(MemberCreateDTO(name="Dona Raimunda", community="Rio Moju"))
    product = product_service.create_product(ProductCreateDTO(name="Açaí Médio", default_unit="lata"))

    dto = ProductionRecordCreateDTO(
        production_date=date(2026, 9, 20),
        member_id=member.id,
        product_id=product.id,
        quantity="85.5",
        unit="lata",
        lot_or_location="Sítio Boa Esperança",
        unit_price="40.00",
        notes="Açaí colhido pela manhã em lote orgânico.",
    )

    record = production_service.record_production(dto, user="fiscal_entreposto")

    assert record.id is not None
    assert record.member_name == "Dona Raimunda"
    assert record.product_name == "Açaí Médio"
    assert record.quantity == Decimal("85.500")
    assert record.unit == "lata"
    assert record.unit_price == Decimal("40.00")
    # Valor calculado automaticamente: 85.5 * 40.00 = 3420.00
    assert record.total_value == Decimal("3420.00")
    assert record.formatted_total_value == "R$ 3.420,00"


def test_record_production_invalid_quantity(
    production_service: ProductionService,
    member_service: MemberService,
    product_service: ProductService,
):
    """Testa rejeição de quantidade zero ou negativa."""
    member = member_service.create_member(MemberCreateDTO(name="Manoel Teste"))
    product = product_service.create_product(ProductCreateDTO(name="Castanha", default_unit="kg"))

    with pytest.raises(ValidationError):
        production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=date.today(),
                member_id=member.id,
                product_id=product.id,
                quantity="0",
                unit="kg",
            )
        )

    with pytest.raises(ValidationError):
        production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=date.today(),
                member_id=member.id,
                product_id=product.id,
                quantity="-10.5",
                unit="kg",
            )
        )


def test_record_production_nonexistent_foreign_keys(
    production_service: ProductionService,
    member_service: MemberService,
    product_service: ProductService,
):
    """Testa rejeição de ID inexistente para membro ou produto."""
    member = member_service.create_member(MemberCreateDTO(name="Teste"))
    product = product_service.create_product(ProductCreateDTO(name="Produto", default_unit="kg"))

    with pytest.raises(EntityNotFoundError):
        production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=date.today(),
                member_id="id-inexistente",
                product_id=product.id,
                quantity=10,
                unit="kg",
            )
        )

    with pytest.raises(EntityNotFoundError):
        production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=date.today(),
                member_id=member.id,
                product_id="id-inexistente",
                quantity=10,
                unit="kg",
            )
        )


def test_production_period_summary_and_filters(
    production_service: ProductionService,
    member_service: MemberService,
    product_service: ProductService,
):
    """Testa totalização e filtros por produto/cooperado."""
    m1 = member_service.create_member(MemberCreateDTO(name="Produtor 1"))
    m2 = member_service.create_member(MemberCreateDTO(name="Produtor 2"))
    p_acai = product_service.create_product(ProductCreateDTO(name="Açaí Safra", default_unit="lata"))
    p_cacau = product_service.create_product(ProductCreateDTO(name="Cacau Safra", default_unit="kg"))

    d = date(2026, 9, 15)

    # 1. Entrega de 100 latas de açaí a R$ 50/lata = R$ 5.000,00
    production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=d,
            member_id=m1.id,
            product_id=p_acai.id,
            quantity=100,
            unit="lata",
            unit_price="50.00",
        )
    )

    # 2. Entrega de 50 latas de açaí a R$ 50/lata = R$ 2.500,00
    production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=d,
            member_id=m2.id,
            product_id=p_acai.id,
            quantity=50,
            unit="lata",
            unit_price="50.00",
        )
    )

    # 3. Entrega de 200 kg de cacau a R$ 25/kg = R$ 5.000,00
    production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=d,
            member_id=m1.id,
            product_id=p_cacau.id,
            quantity=200,
            unit="kg",
            unit_price="25.00",
        )
    )

    # Resumo do mês
    summary = production_service.get_monthly_summary(2026, 9)
    assert summary.total_records == 3
    assert summary.volume_by_unit["lata"] == Decimal("150.000")
    assert summary.volume_by_unit["kg"] == Decimal("200.000")
    assert summary.total_economic_value == Decimal("12500.00")

    # Filtro por cooperado m1
    m1_records = production_service.list_records(member_id=m1.id)
    assert len(m1_records) == 2

    # Filtro por produto p_cacau
    cacau_records = production_service.list_records(product_id=p_cacau.id)
    assert len(cacau_records) == 1
    assert cacau_records[0].quantity == Decimal("200.000")


def test_audit_log_recorded_on_production(
    production_service: ProductionService,
    member_service: MemberService,
    product_service: ProductService,
    audit_repo: AuditRepository,
):
    """Garante registro na trilha de auditoria para cada entrega."""
    m = member_service.create_member(MemberCreateDTO(name="Cooperado Auditoria"))
    p = product_service.create_product(ProductCreateDTO(name="Manga Regional", default_unit="kg"))

    rec = production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date.today(),
            member_id=m.id,
            product_id=p.id,
            quantity=50,
            unit="kg",
        ),
        user="auditor_responsavel",
    )

    logs = audit_repo.list_recent(limit=10)
    matching = [log for log in logs if log.entity_id == rec.id]
    assert len(matching) >= 1
    assert matching[0].action == AuditAction.CREATE
    # N08 (Inc 169), como S13 no Inc 156: com sessão autenticada, vale o operador da sessão.
    assert matching[0].user == SessionContext.get_current_username()
    assert matching[0].user != "auditor_responsavel"
