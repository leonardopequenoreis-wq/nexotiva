# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Itens de venda antigos sem unidade ficam como estão (B12, 7/12/2026).

Decisão do responsável pelo produto, "Deixar como está": nada gravado muda. A venda antiga continua
com o valor certo na receita; só a quantidade dela não entra no ponto de equilíbrio, que aparece como
"Revisar unidade" na tela de Indicadores (``docs/atualizacao.md``, "Itens de venda antigos sem
unidade").
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import update

from coopera.application.economic_indicators_service import EconomicIndicatorsService
from coopera.domain.entities import Member, Product, ProductionRecord
from coopera.infrastructure.database.models import SaleItemModel
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository
from tests.integration.test_economic_indicators_service import _create_buyer, _create_sale

DAY = date(2025, 5, 10)


def _indicators(db_session, *, legacy: bool):
    products = ProductRepository(session=db_session)
    sales = SaleRepository(session=db_session)
    production = ProductionRepository(session=db_session)
    members = MemberRepository(session=db_session)
    product = products.add(Product(name="Polpa de Açaí", default_unit="kg", is_active=True))
    member = members.add(Member(name="Cooperada do Açaí", is_active=True))
    production.add(ProductionRecord(member_id=member.id, product_id=product.id, quantity=Decimal("10.000"),
                                    unit="kg", production_date=DAY))
    _create_sale(sales, _create_buyer(db_session), DAY, [(product.id, Decimal("10.000"), Decimal("20.00"))])
    if legacy:  # item gravado antes da atualização: sem unidade
        db_session.execute(update(SaleItemModel).where(SaleItemModel.product_id == product.id).values(unit=None))
    db_session.commit()
    service = EconomicIndicatorsService(cost_repo=ProductionCostRepository(session=db_session), product_repo=products,
                                        production_repo=production, sale_repo=sales, member_repo=members)
    ind = service.get_indicators_by_product(product.id, start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))
    units = db_session.scalars(
        SaleItemModel.__table__.select().with_only_columns(SaleItemModel.unit)
        .where(SaleItemModel.product_id == product.id)).all()
    return ind, units


def test_legacy_item_keeps_revenue_and_asks_to_review_the_unit(db_session):
    ind, units = _indicators(db_session, legacy=True)
    assert units == [None]  # nada foi preenchido sozinho
    assert ind.revenue == Decimal("200.00")
    assert ind.break_even_unit_pending is True
    assert ind.formatted_break_even == "Revisar unidade"


def test_item_with_unit_is_counted_normally(db_session):
    ind, units = _indicators(db_session, legacy=False)
    assert units == ["kg"]
    assert ind.revenue == Decimal("200.00")
    assert ind.break_even_unit_pending is False
    assert ind.formatted_break_even != "Revisar unidade"
