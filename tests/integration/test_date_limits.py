# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A8: ano absurdo (0026, 2062) é recusado com "Confira o ano" em toda operação com data."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text

from coopera.application import dtos as d
from coopera.application.bootstrap import build_application_services
from coopera.domain.exceptions import ValidationError
from coopera.domain.money_dates import EARLIEST_DATE, check_money_date, check_sensible_year
from coopera.domain.value_objects import (
    AllocationMethod,
    CommercialModality,
    CostCategory,
    MovementType,
    QualityVerdict,
    TitleOriginType,
    TitleType,
)
from tests.integration import test_refused_commands_leave_no_trace as scenario

w = scenario.w
OLD, FAR = date(26, 12, 22), date(2062, 12, 22)


def _title(w, issue, due):
    return w.s.title_service.create_title(d.FinancialTitleCreateDTO(
        title_type=TitleType.PAYABLE, issue_date=issue, first_due_date=due, total_amount=Decimal(10),
        origin_type=TitleOriginType.MANUAL, description="Frete"))


def _inspection(w, when):
    return w.s.quality_inspection_service.record_inspection(d.QualityInspectionCreateDTO(
        product_id=w.cocoa.id, inspection_date=when, verdict=QualityVerdict.APPROVED.value))


def _operation(w, when):
    return w.s.commercial_operation_service.record_operation(d.CommercialOperationCreateDTO(
        command_id=f"op-{when}", modality=CommercialModality.MEDIATED_DIRECT, operation_date=when,
        member_id=w.s.member_service.list_members()[0].id, buyer_name="Feira", product_name="Cacau",
        quantity=Decimal(1), unit="kg", gross_amount=Decimal(10)))


def _cost(w, when):
    return w.s.cost_service.create_cost(d.ProductionCostCreateDTO(
        category=CostCategory.INDIRECT, allocation_method=AllocationMethod.PROPORTIONAL, description="Luz",
        amount=Decimal(10), cost_date=when))


ACTIONS = {
    "emissão do título": lambda w, when: _title(w, when, date.today()),
    "laudo": _inspection, "operação mediada": _operation, "custo": _cost,
}


@pytest.mark.parametrize("name", ACTIONS)
@pytest.mark.parametrize("when", [OLD, FAR])
def test_absurd_year_is_refused_and_nothing_is_saved(w, name, when):
    before = scenario._counts()
    with pytest.raises(ValidationError, match="Confira o ano"):
        ACTIONS[name](w, when)
    assert scenario._counts() == before
    ACTIONS[name](w, date.today())


def test_title_can_be_due_in_the_future_but_not_in_year_26(w):
    with pytest.raises(ValidationError, match="Confira o ano"):
        _title(w, date.today(), OLD)
    due = date.today() + timedelta(days=400)
    assert _title(w, date.today(), due)[0].due_date == due


def test_earliest_accepted_day():
    assert check_money_date(EARLIEST_DATE, date.today(), what="do custo") == date(2000, 1, 1)
    with pytest.raises(ValidationError, match=r"A data do custo .31/12/1999. é antiga demais. Confira o ano."):
        check_money_date(date(1999, 12, 31), date.today(), what="do custo")
    assert check_sensible_year(FAR, what="do vencimento") == FAR


@pytest.mark.parametrize("when", [date(26, 1, 1), date(1999, 12, 31), date.today() + timedelta(days=400)])
def test_stock_adjustment_follows_the_same_date_limits(db_session, when):
    services = build_application_services()
    product = services.product_service.create_product(d.ProductCreateDTO(name="Cacau"))
    with pytest.raises(ValidationError, match="Confira o ano"):
        services.inventory_service.register_movement(
            d.InventoryMovementCreateDTO(
                product_id=product.id, movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT, quantity=Decimal(1), unit="kg",
                movement_date=when,
            )
        )


def test_old_title_issued_in_the_future_can_still_be_paid_today(db_session):
    """Versões antigas aceitavam emissão futura; esse título não pode ficar sem saída (juiz, B1)."""
    services = build_application_services()
    [title] = services.title_service.create_title(
        d.FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE, issue_date=date.today(), first_due_date=date.today(), total_amount=Decimal(10),
            origin_type=TitleOriginType.MANUAL, description="Frete",
        )
    )
    db_session.execute(text("UPDATE financial_titles SET issue_date = :d"), {"d": date.today() + timedelta(days=60)})
    db_session.commit()
    services.title_service.settle_title(
        d.FinancialTitleSettlementCreateDTO(
            title_id=title.id, command_id=str(uuid4()), settlement_date=date.today(), amount=Decimal(10)
        )
    )
    assert services.title_service.list_titles()[0].remaining_amount == 0
