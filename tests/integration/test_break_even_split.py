# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ponto de equilíbrio: o que conta como custo fixo e o que conta como variável (B3, 6/12/2026).

Decisão do responsável pelo produto, "Manter e explicar": a regra continua (só "Custo Indireto" é
fixo; Insumos, Embalagens, Transporte, Mão de Obra e Outros Diretos são variáveis) e passa a ser
explicada na tela de Indicadores com os mesmos nomes do cadastro de custos. A regra mora num lugar só
(``FIXED_COST_CATEGORIES``); o cálculo e o texto da tela leem dali.
"""

from __future__ import annotations

import os

import pytest

from coopera.application.economic_indicators_service import describe_break_even_split
from coopera.domain import calculations
from coopera.domain.calculations import FIXED_COST_CATEGORIES, is_fixed_cost
from coopera.domain.value_objects import CostCategory

EXPECTED = (
    "No Ponto de Equilíbrio, conta como custo fixo: Custo Indireto. Contam como custo variável: "
    "Insumos, Embalagens, Transporte, Mão de Obra e Outros Diretos."
    " Custo lançado com alocação Proporcional (Rateio) conta sempre como fixo, "
    "qualquer que seja a categoria."
)


def test_only_indirect_is_fixed():
    assert frozenset({CostCategory.INDIRECT}) == FIXED_COST_CATEGORIES
    assert is_fixed_cost(CostCategory.INDIRECT) and is_fixed_cost("INDIRECT")
    for category in CostCategory:
        if category is not CostCategory.INDIRECT:
            assert not is_fixed_cost(category) and not is_fixed_cost(category.value), category


def test_explanation_names_every_category_on_its_side():
    assert describe_break_even_split() == EXPECTED


def test_explanation_follows_the_rule(monkeypatch):
    monkeypatch.setattr(
        calculations, "FIXED_COST_CATEGORIES", frozenset({CostCategory.INDIRECT, CostCategory.LABOR})
    )
    assert describe_break_even_split() == (
        "No Ponto de Equilíbrio, contam como custo fixo: Mão de Obra e Custo Indireto. Contam como "
        "custo variável: Insumos, Embalagens, Transporte e Outros Diretos."
        " Custo lançado com alocação Proporcional (Rateio) conta sempre como fixo, "
        "qualquer que seja a categoria."
    )


def test_indicators_screen_shows_the_explanation():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication, QLabel

    from coopera.presentation.views.economic_view import EconomicView

    _app = QApplication.instance() or QApplication([])
    view = EconomicView(indicators_service=None)
    texts = [label.text() for label in view.findChildren(QLabel)]
    assert f"• {EXPECTED}" in texts
    assert not any("tratados como fixos" in text for text in texts)  # a frase genérica antiga saiu
    view.deleteLater()


@pytest.mark.parametrize("category", list(CostCategory))
def test_every_category_has_a_screen_name(category):
    # Uma categoria nova sem nome em pt-BR apareceria como código na explicação.
    from coopera.application.code_labels import COST_CATEGORY_LABELS

    assert category.value in COST_CATEGORY_LABELS


def test_indirect_cost_linked_to_a_product_is_fixed_and_not_also_variable(db_session):
    """Um "Custo Indireto" lançado direto num produto conta só como fixo (antes contava nas duas contas).

    Venda: 10 kg a R$ 20,00. Produção: 10 kg. Custos do produto: Insumos R$ 50,00 e Custo Indireto
    R$ 30,00 (alocação direta). Fixo = 30; CUP variável = 50 ÷ 10 = 5,00; PE = 30 ÷ (20 − 5) = 2,000 kg.
    O custo total (80) e o CUP total (8,00) continuam somando tudo.
    """
    from datetime import date
    from decimal import Decimal

    from coopera.application.economic_indicators_service import EconomicIndicatorsService
    from coopera.domain.entities import Member, Product, ProductionCost, ProductionRecord
    from coopera.domain.value_objects import AllocationMethod
    from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
    from coopera.infrastructure.repositories.member_repo import MemberRepository
    from coopera.infrastructure.repositories.product_repo import ProductRepository
    from coopera.infrastructure.repositories.production_repo import ProductionRepository
    from coopera.infrastructure.repositories.sale_repo import SaleRepository
    from tests.integration.test_economic_indicators_service import _create_buyer, _create_sale

    products = ProductRepository(session=db_session)
    costs = ProductionCostRepository(session=db_session)
    sales = SaleRepository(session=db_session)
    production = ProductionRepository(session=db_session)
    members = MemberRepository(session=db_session)
    day = date(2025, 5, 10)
    product = products.add(Product(name="Polpa de Cupuaçu", default_unit="kg", is_active=True))
    member = members.add(Member(name="Cooperada do Cupuaçu", is_active=True))
    production.add(ProductionRecord(member_id=member.id, product_id=product.id, quantity=Decimal("10.000"),
                                    unit="kg", production_date=day))
    _create_sale(sales, _create_buyer(db_session), day, [(product.id, Decimal("10.000"), Decimal("20.00"))])
    for category, amount in ((CostCategory.INPUTS, "50.00"), (CostCategory.INDIRECT, "30.00")):
        costs.add(ProductionCost(cost_date=day, category=category, amount=Decimal(amount),
                                 allocation_method=AllocationMethod.DIRECT, product_id=product.id,
                                 description=f"{category.value} do cupuaçu"))
    db_session.commit()

    service = EconomicIndicatorsService(cost_repo=costs, product_repo=products, production_repo=production,
                                        sale_repo=sales, member_repo=members)
    ind = service.get_indicators_by_product(product.id, start_date=date(2025, 5, 1), end_date=date(2025, 5, 31))
    assert ind.total_cost == Decimal("80.00")
    assert ind.unit_production_cost == Decimal("8.00")
    assert ind.break_even == Decimal("2.000")
