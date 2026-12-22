# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 205 — valores de produção no limite de autorização do serviço."""

from datetime import date
from decimal import Decimal

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import UserRole

DAY = date(2026, 11, 1)


def _operator(role):
    return UserDTO(id=role.value, username=role.value.lower(), full_name="Teste", role=role)


@pytest.fixture
def harvest(test_engine):
    services = build_application_services()
    member = services.member_service.create_member(MemberCreateDTO(name="Cooperado de teste"))
    product = services.product_service.create_product(ProductCreateDTO(name="Polpa de cupuaçu", default_unit="kg"))
    dto = ProductionRecordCreateDTO(
        production_date=DAY, member_id=member.id, product_id=product.id,
        quantity="100", unit="kg", unit_price="12,00",
    )
    return services, dto


@pytest.mark.parametrize("role", list(UserRole))
def test_list_and_summaries_follow_current_operator(harvest, role):
    services, dto = harvest
    service = services.production_service
    service.record_production(dto)
    with SessionContext.scope_user(_operator(role)):
        rows = service.list_records(member_id=dto.member_id, product_id=dto.product_id)
        assert len(rows) == 1
        row = rows[0]
        assert row.quantity == Decimal(100) and row.unit == "kg"
        if role == UserRole.TECNICO:
            assert row.unit_price is None and row.total_value is None
            assert row.formatted_unit_price == row.formatted_total_value == "-"
        else:
            assert (row.unit_price, row.total_value) == (Decimal("12.00"), Decimal("1200.00"))
        for summary in (service.get_period_summary(DAY, DAY), service.get_monthly_summary(2026, 11)):
            assert summary.total_records == 1
            assert summary.volume_by_unit == {"kg": Decimal(100)}
            if role == UserRole.TECNICO:
                assert summary.total_economic_value is None
                assert summary.formatted_total_value == "-"
            else:
                assert summary.total_economic_value == Decimal("1200.00")
                assert summary.formatted_total_value == "R$ 1.200,00"


def test_technician_can_record_but_response_hides_estimates(harvest):
    services, dto = harvest
    service = services.production_service
    with SessionContext.scope_user(_operator(UserRole.TECNICO)):
        saved = service.record_production(dto)
        assert saved.quantity == Decimal(100)
        assert saved.unit_price is None and saved.total_value is None
    with SessionContext.scope_user(_operator(UserRole.GESTOR)):
        (row,) = service.list_records()
        assert row.id == saved.id
        assert (row.unit_price, row.total_value) == (Decimal("12.00"), Decimal("1200.00"))
    with SessionContext.scope_user(_operator(UserRole.TECNICO)):
        assert service.list_records()[0].total_value is None


def test_technician_cannot_read_totals_even_without_records(harvest):
    services, _ = harvest
    service = services.production_service
    with SessionContext.scope_user(_operator(UserRole.TECNICO)):
        for summary in (service.get_period_summary(DAY, DAY), service.get_monthly_summary(2026, 11)):
            assert summary.total_records == 0
            assert summary.total_economic_value is None
            assert summary.formatted_total_value == "-"


def test_technician_cannot_export_or_read_indicators(harvest, tmp_path):
    services, dto = harvest
    services.production_service.record_production(dto)
    with SessionContext.scope_user(_operator(UserRole.TECNICO)):
        for export, extension in (
            (services.report_service.export_production_xlsx, "xlsx"),
            (services.report_service.generate_production_report_pdf, "pdf"),
        ):
            path = tmp_path / f"producao.{extension}"
            with pytest.raises(PermissionDeniedError):
                export(DAY, DAY, path)
            assert not path.exists()
        with pytest.raises(PermissionDeniedError):
            services.economic_service.get_all_products_indicators(DAY, DAY)
