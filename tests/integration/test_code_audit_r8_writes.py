# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varredura de código, rodada 8, etapa 2: gravação (E8B-04, 05, 09 e a data da fixação de preço)."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select, text

from coopera.application.bootstrap import build_application_services
from coopera.application.cost_service import CostService
from coopera.application.dtos import (
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    PhysicalCountItemDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    ProductionCostCreateDTO,
    ProductionCostUpdateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    StockReservationCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.stock_reservation_service import StockReservationService
from coopera.domain.exceptions import CooperaDomainError, ValidationError
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    MovementType,
    TransactionType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import ProductionCostModel
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.utils.validators import parse_decimal, parse_percent, parse_quantity
from tests.integration.goods import delivered, released

TODAY = date.today()


def _cost(amount, payment=None, name="Custo"):
    return ProductionCostCreateDTO(
        CostCategory.INDIRECT, AllocationMethod.PROPORTIONAL, name, amount, TODAY, financial_transaction_id=payment
    )


# ---------- E8B-04: o mesmo pagamento em duas janelas ----------
@pytest.mark.parametrize("path", ["criar", "corrigir", "vincular"])
def test_two_windows_never_use_the_same_payment_twice(db_session, finance_service, path):
    """A outra janela tenta gravar entre a conferência e a gravação desta."""
    payment = finance_service.record_transaction(
        TransactionCreateDTO(TODAY, "Diesel", "100,00", TransactionType.SAIDA)
    ).id
    target = None
    if path == "corrigir":
        target = CostService().create_cost(_cost("10,00", payment, "A"))
    elif path == "vincular":
        target = CostService().create_cost(_cost("60,00", None, "A"))
    other_window = []

    class Interleaved(ProductionCostRepository):
        def payment_use(self, tx_id, *, exclude_cost_id):
            seen = super().payment_use(tx_id, exclude_cost_id=exclude_cost_id)
            with get_session_factory()() as other:
                other.execute(text("PRAGMA busy_timeout=200"))
                try:
                    CostService(cost_repo=ProductionCostRepository(session=other)).create_cost(_cost("60,00", payment, "B"))
                    other_window.append("gravou")
                except Exception as exc:
                    other_window.append(type(exc).__name__)
            return seen

    with get_session_factory()() as session:
        service = CostService(cost_repo=Interleaved(session=session))
        if path == "criar":
            service.create_cost(_cost("60,00", payment, "A"))
        elif path == "corrigir":
            service.update_cost(
                ProductionCostUpdateDTO(target.id, CostCategory.INDIRECT, AllocationMethod.PROPORTIONAL, "A", "60,00", TODAY),
                reason="Nota conferida",
            )
        else:
            service.link_to_transaction(target.id, payment)
    assert other_window and "gravou" not in other_window
    with get_session_factory()() as session:
        used = session.scalars(select(ProductionCostModel.amount).where(ProductionCostModel.financial_transaction_id == payment))
        assert sum(used, D(0)) == D("60.00")


def test_correction_starts_from_what_another_window_saved(db_session, finance_service):
    """A sessão da tela guarda objetos lidos antes: corrigir precisa partir do que está no banco."""
    service = CostService()
    cost = service.create_cost(_cost("10,00", None, "A"))
    with get_session_factory()() as other:
        CostService(cost_repo=ProductionCostRepository(session=other)).update_cost(
            ProductionCostUpdateDTO(cost.id, CostCategory.INDIRECT, AllocationMethod.PROPORTIONAL, "A", "30,00", TODAY),
            reason="Nota conferida",
        )
    service.update_cost(
        ProductionCostUpdateDTO(cost.id, CostCategory.INDIRECT, AllocationMethod.PROPORTIONAL, "A", "40,00", TODAY),
        reason="Segunda conferência",
    )
    log = service.audit_repo.session.execute(
        text("SELECT details_json FROM audit_logs WHERE entity_id=:c ORDER BY timestamp DESC LIMIT 1"), {"c": cost.id}
    ).scalar_one()
    assert "30.00" in log and "10.00" not in log


# ---------- E8B-09: casa a mais ----------
@pytest.mark.parametrize(
    ("reader", "value"),
    [(parse_quantity, D("1.0004")), (parse_decimal, D("12.005")), (parse_decimal, 12.005), (parse_percent, D("2.505"))],
)
def test_extra_places_are_refused_in_what_a_person_informed(reader, value):
    with pytest.raises(ValueError, match="casas depois da vírgula"):
        reader(value, exact=True)
    assert reader(value) != value  # conta interna continua arredondando
    assert reader(D("12.500"), exact=True) == D("12.5")


@pytest.mark.parametrize(("quantity", "price"), [(D("1.0004"), D("12.00")), (D(1), D("12.005"))])
def test_sale_refuses_extra_places(sale_service, buyer_service, product, quantity, price):
    buyer = buyer_service.create_buyer(BuyerCreateDTO("Mercado", BuyerType.MERCADO))
    with pytest.raises(ValueError, match="casas depois da vírgula"):
        sale_service.create_sale(
            SaleCreateDTO(buyer.id, TODAY, [SaleItemCreateDTO(product.id, quantity, product.default_unit, price)])
        )


# ---------- E8B-05: o mesmo pedido de novo ----------
@pytest.fixture
def product(inventory_service, product_repo):
    found = product_repo.list_all()[0]
    inventory_service.register_movement(
        InventoryMovementCreateDTO(found.id, MovementType.ENTRY_INVENTORY_ADJUSTMENT, "10", found.default_unit)
    )
    return found


@pytest.mark.parametrize("counted", ["9", "10", "12,5"])
def test_repeating_a_count_returns_the_same_answer(inventory_service, product, counted):
    request = {"command_id": "x", "items": [PhysicalCountItemDTO(product.id, counted)], "reason": "Mensal"}
    first = inventory_service.apply_physical_count(**request)
    assert inventory_service.apply_physical_count(**request) == first
    assert inventory_service.get_product_balance(product.id).own_balance == parse_quantity(counted)


@pytest.mark.parametrize(
    "change",
    [{"items": "8"}, {"reason": "Outra"}, {"count_date": TODAY - timedelta(days=1)}],
)
def test_same_count_code_with_other_content_is_refused(inventory_service, product, change):
    request = {"command_id": "x", "items": [PhysicalCountItemDTO(product.id, "9")], "reason": "Mensal", "count_date": TODAY}
    inventory_service.apply_physical_count(**request)
    if "items" in change:
        change = {"items": [PhysicalCountItemDTO(product.id, change["items"])]}
    with pytest.raises(ValidationError, match="outros dados"):
        inventory_service.apply_physical_count(**{**request, **change})


@pytest.mark.parametrize(
    ("field", "value"),
    [("expires_on", TODAY + timedelta(days=9)), ("notes", "outra"), ("buyer_id", "outro"), ("reference_id", "pedido 2")],
)
def test_same_reservation_code_with_other_content_is_refused(db_session, product, field, value):
    service, request = StockReservationService(), {"expires_on": TODAY, "notes": " "}
    first = service.create_reservation(StockReservationCreateDTO("r", product.id, "2", **request))
    assert service.create_reservation(StockReservationCreateDTO("r", product.id, "2,000", **request)) == first
    with pytest.raises(ValidationError, match="outros dados"):
        service.create_reservation(StockReservationCreateDTO("r", product.id, "2", **{**request, field: value}))


# ---------- data da fixação ----------
def test_price_is_never_fixed_before_the_goods_arrived(db_session):
    services = build_application_services()
    product = services.product_service.create_product(ProductCreateDTO(name="Cacau"))
    member = services.member_service.create_member(MemberCreateDTO(name="Pessoa Fictícia", cpf="529.982.247-25"))
    arrived = TODAY - timedelta(days=3)
    receiving = delivered(services, member.id, product.id, "30", arrived)

    def fix(code, day, **source):
        return services.price_fixation_service.create_fixation(
            PriceFixationCreateDTO(code, member.id, product.id, day, D(10), D(12), "kg", **source)
        )

    with pytest.raises(CooperaDomainError, match="anterior à data da entrega"):
        fix("f1", arrived - timedelta(days=1), receiving_id=receiving)
    assert fix("f2", arrived, receiving_id=receiving).fixation_date == arrived
    authorization = released(services, member.id, product.id, "5", arrived)
    with pytest.raises(CooperaDomainError, match="anterior à data da liberação"):
        fix("f3", arrived - timedelta(days=1), custody_authorization_id=authorization.id)
