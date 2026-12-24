# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Números nos indicadores, no extrato, nos PDFs e no estoque (rodada 6 de qualidade, 22/12/2026).

C5: produto com prejuízo não mostra ponto de equilíbrio zero. C6: o extrato separa colheita de entrega e
mostra liberado e saldo. C9: os PDFs gerenciais têm linha para assinar. C10: venda cancelada e entrega
estornada não contam como produto que chegou ou saiu.
"""

import re
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionCostCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import AllocationMethod, BuyerType, CostCategory, UserRole

D = Decimal
TODAY = date.today()


class _Renderer:
    html = ""

    def render_html_to_pdf(self, html, output_path):
        self.html = html
        return output_path

    @property
    def text(self):
        return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", self.html)))


class _Coop:
    def __init__(self):
        SessionContext.set_current_user(
            UserDTO(id=str(uuid4()), username="sessao.numeros", full_name="Sessão", role=UserRole.ADMINISTRADOR)
        )
        self.svcs = build_application_services()
        member = self.svcs.member_service.create_member(MemberCreateDTO(name="Ana Fictícia", community="Vila"))
        self.member = member.id
        self.origin = self.svcs.receiving_service.create_origin(member.id, "Ramal").id
        self.buyer = self.svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Feira", buyer_type=BuyerType.FEIRANTE)).id

    def product(self, name, unit="kg"):
        return self.svcs.product_service.create_product(ProductCreateDTO(name=name, default_unit=unit)).id

    def deliver(self, product, quantity, day=TODAY):
        service = self.svcs.receiving_service
        row = service.submit_proposal(
            ReceivingProposalDTO(
                command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=self.member, origin_id=self.origin,
                product_id=product, unit="kg", measurement_mode="DIRECT", occurred_on=day,
                measured_quantity=D(quantity), notes="" if day == TODAY else "Lançada depois",
            )
        )
        return service.confirm(ReceivingDecisionDTO(row.id, str(uuid4()), row.version, D(quantity), ""))

    def release(self, product, quantity, day=TODAY):
        return self.svcs.custody_authorization_service.authorize_release(
            CustodyAuthorizationCreateDTO(
                member_id=self.member, product_id=product, quantity=D(quantity), unit="kg",
                authorization_date=day, document_reference="Termo", command_id=str(uuid4()),
            )
        )

    def sell(self, product, quantity, price):
        return self.svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=self.buyer, sale_date=TODAY,
                items=[SaleItemCreateDTO(product_id=product, quantity=D(quantity), unit_price=D(price), unit="kg")],
            )
        )

    def harvest(self, product, quantity):
        self.svcs.production_service.record_production(
            ProductionRecordCreateDTO(
                production_date=TODAY, member_id=self.member, product_id=product, quantity=D(quantity), unit="kg"
            )
        )

    def cost(self, product, amount, category=CostCategory.INPUTS):
        self.svcs.cost_service.create_cost(
            ProductionCostCreateDTO(
                cost_date=TODAY, category=category, amount=D(amount), description="Custo", product_id=product,
                allocation_method=AllocationMethod.DIRECT if product else AllocationMethod.PROPORTIONAL,
            )
        )

    def indicator(self, product):
        return self.svcs.economic_service.get_indicators_by_product(product)

    def stock(self, product):
        row = self.svcs.inventory_service.get_product_balance(product)
        listed = next(r for r in self.svcs.inventory_service.get_stock_position() if r.product_id == product)
        assert row == listed
        assert row.total_entries - row.total_exits == row.balance
        return row.total_entries, row.total_exits, row.balance


@pytest.fixture
def coop(db_session):
    return _Coop()


def _sell_everything(coop, product, quantity, price):
    coop.deliver(product, quantity)
    coop.release(product, quantity)
    coop.sell(product, quantity, price)


# --- C5 ---
@pytest.mark.parametrize(
    ("variable", "fixed", "shown"),
    [
        ("1000", None, "Inviável"),  # custo 10/kg, venda 5/kg: perde R$ 5 em cada quilo
        ("200", None, "0,0 kg"),  # custo 2/kg, venda 5/kg, sem fixo: lucro desde o primeiro quilo
        ("200", "90", "30,0 kg"),  # 90 / (5 - 2)
        ("500", None, "0,0 kg"),  # custo 5/kg = preço: nem lucro nem prejuízo
        ("500", "1", "Inviável"),
    ],
)
def test_break_even_never_hides_a_loss(coop, variable, fixed, shown):
    product = coop.product("Cacau")
    coop.harvest(product, "100")
    coop.cost(product, variable)
    if fixed:
        coop.cost(product, fixed, CostCategory.INDIRECT)
    _sell_everything(coop, product, "100", "5")
    assert coop.indicator(product).formatted_break_even == shown


def test_missing_data_is_named_instead_of_becoming_a_zero(coop, tmp_path):
    unsold, unharvested = coop.product("Sem venda"), coop.product("Sem colheita")
    coop.harvest(unsold, "10")
    coop.cost(unsold, "50")
    coop.cost(unharvested, "50")
    _sell_everything(coop, unharvested, "10", "9")

    row = coop.indicator(unsold)
    assert (row.formatted_cup, row.formatted_break_even) == ("R$ 5,0000/kg", "Sem venda")
    row = coop.indicator(unharvested)
    assert (row.formatted_cup, row.formatted_break_even) == ("Sem colheita", "Sem colheita")

    renderer = _Renderer()
    ReportService(pdf_renderer=renderer).generate_economic_indicators_pdf(None, None, tmp_path / "i.pdf")
    assert "R$ 5,0000/kg" in renderer.text  # as mesmas casas da tela
    assert "R$ 0,00/kg" not in renderer.text


# --- C6 ---
def test_statement_separates_harvest_from_delivery_and_shows_the_balance(coop, tmp_path):
    product = coop.product("Castanha")
    coop.harvest(product, "40")
    coop.deliver(product, "30", TODAY - timedelta(days=20))
    recent = coop.deliver(product, "20.125")
    coop.release(product, "35")  # 30 da antiga e 5 da nova

    renderer = _Renderer()
    ReportService(pdf_renderer=renderer).generate_member_statement_pdf(
        coop.member, TODAY - timedelta(days=5), TODAY, tmp_path / "e.pdf"
    )
    text = renderer.text
    assert "COLHEITAS (1) 40,00 kg" in text and "1. Colheitas Registradas" in text
    assert "ENTREGAS (" not in text and "Entregas de Produção" not in text
    # Só a entrega do período aparece na lista: 20,125 trazidos e aceitos, nada recusado, 5 liberados e 15,125 guardados.
    assert text.count("20,125 kg") == 2 and "30,00 kg" not in text
    assert f"{recent.id[:8].upper()} 20,125 kg 0,00 kg 20,125 kg 5,00 kg 15,125 kg" in text
    # O saldo de hoje não depende do período do extrato.
    assert f"em {TODAY:%d/%m/%Y}, somando todas as entregas: Castanha: 15,125 kg" in text


def test_statement_says_when_nothing_is_kept(coop, tmp_path):
    renderer = _Renderer()
    ReportService(pdf_renderer=renderer).generate_member_statement_pdf(coop.member, None, None, tmp_path / "e.pdf")
    assert "Nenhuma colheita registrada neste período." in renderer.text
    assert "Nenhuma entrega conferida neste período." in renderer.text
    assert "somando todas as entregas: nenhum produto." in renderer.text


# --- C9 ---
def test_management_pdfs_have_a_line_to_sign(coop, tmp_path):
    renderer = _Renderer()
    reports = ReportService(pdf_renderer=renderer)
    for generate in (
        reports.generate_financial_statement_pdf,
        reports.generate_production_report_pdf,
        reports.generate_economic_indicators_pdf,
    ):
        generate(TODAY, TODAY, tmp_path / "g.pdf")
        # O Qt ignora "border-top" em div: a linha precisa ser texto, como no extrato individual.
        assert re.search(r"_{20,} Diretoria Executiva", renderer.text), generate.__name__
        assert re.search(r"_{20,} Conselho Fiscal", renderer.text), generate.__name__


# --- C10 ---
def test_undone_operations_are_not_arrivals_nor_exits(coop):
    product = coop.product("Mel")
    kept = coop.deliver(product, "100")
    coop.release(product, "60")
    before = coop.stock(product)
    assert before == (D("100.000"), D("0.000"), D("100.000"))

    sale = coop.sell(product, "25", "8")
    assert coop.stock(product) == (D("100.000"), D("25.000"), D("75.000"))
    coop.svcs.sale_service.cancel_sale(sale.id)
    assert coop.stock(product) == before

    extra = coop.deliver(product, "7")
    assert coop.stock(product)[0] == D("107.000")
    coop.svcs.receiving_service.reverse(
        extra.id, str(uuid4()), extra.version, "Lançada duas vezes"
    )
    assert coop.stock(product) == before
    assert kept.accepted_quantity == D("100.000")
