# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para verificar o desacoplamento headless do ReportService."""

import decimal
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from coopera.application.dtos import EconomicIndicatorsDTO, EconomicReportSummaryDTO
from coopera.application.ports.pdf_renderer import PdfRendererProtocol
from coopera.application.report_service import ReportService, _format_quantity
from coopera.domain.entities import (
    Buyer,
    FinancialCategory,
    FinancialTransaction,
    Member,
    Product,
    ProductionCost,
    ProductionRecord,
    Sale,
    SaleItem,
)
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    PaymentMethod,
    PaymentStatus,
    SaleStatus,
    TransactionType,
)
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository


class MockHeadlessPdfRenderer(PdfRendererProtocol):
    """Renderer simulado em memória que não depende de qualquer biblioteca gráfica."""

    def __init__(self):
        self.rendered_calls: list[tuple[str, Path]] = []

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        p = Path(output_path)
        self.rendered_calls.append((html_content, p))
        p.parent.mkdir(parents=True, exist_ok=True)
        # Cria um arquivo dummy simulando o PDF gerado
        p.write_bytes(b"%PDF-1.4 Mock PDF Content")
        return p


def test_report_service_generates_pdf_using_injected_headless_renderer(db_session, tmp_path: Path):
    mock_renderer = MockHeadlessPdfRenderer()

    coop_repo = CooperativeRepository(session=db_session)
    finance_repo = FinanceRepository(session=db_session)
    member_repo = MemberRepository(session=db_session)

    # Cria dados de teste
    cat = finance_repo.add_category(FinancialCategory(name="Vendas", category_type=TransactionType.ENTRADA))
    finance_repo.add_transaction(FinancialTransaction(
        transaction_date=date(2025, 4, 1),
        description="Venda Local de Mel",
        amount=Decimal("350.00"),
        transaction_type=TransactionType.ENTRADA,
        category_id=cat.id,
        payment_method=PaymentMethod.PIX,
    ))

    service = ReportService(
        coop_repo=coop_repo,
        finance_repo=finance_repo,
        member_repo=member_repo,
        pdf_renderer=mock_renderer,
    )

    out_pdf = tmp_path / "demonstrativo_headless.pdf"
    result_path = service.generate_financial_statement_pdf(
        start_date=date(2025, 4, 1),
        end_date=date(2025, 4, 30),
        output_path=out_pdf,
    )

    assert result_path == out_pdf
    assert out_pdf.exists()
    assert len(mock_renderer.rendered_calls) == 1

    captured_html, target = mock_renderer.rendered_calls[0]
    assert target == out_pdf
    assert "Demonstrativo Financeiro do Período" in captured_html
    assert "Venda Local de Mel" in captured_html
    assert "R$ 350,00" in captured_html


def test_rep01_a_registro_sem_avaliacao_entre_dois_valorados(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP01-A: Registro sem avaliação entre dois valorados.

    Oráculo:
    - Sem TypeError.
    - Subtotal conhecido correto: R$ 350,00 (150.00 + 200.00).
    - Card exibe indicação de 'conhecido (parcial)' / 'Valor econômico conhecido (parcial)'.
    - Card indica 1 registro sem avaliação / pendente.
    - Linha com total_value=None exibe 'Não informado' e '—'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Sebastião da Silva", community="Ilha de Cotijuba"))
    prods = product_repo.list_all()
    p1 = prods[0].id
    p2 = prods[1].id

    # Reg 1: Avaliado em R$ 150,00
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=p1,
            production_date=date(2025, 5, 1),
            quantity=Decimal("10.000"),
            unit="lata",
            unit_price=Decimal("15.00"),
            total_value=Decimal("150.00"),
        )
    )
    # Reg 2: Sem avaliação (total_value=None, unit_price=None)
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=p2,
            production_date=date(2025, 5, 2),
            quantity=Decimal("5.000"),
            unit="kg",
            unit_price=None,
            total_value=None,
        )
    )
    # Reg 3: Avaliado em R$ 200,00
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=p1,
            production_date=date(2025, 5, 3),
            quantity=Decimal("20.000"),
            unit="lata",
            unit_price=Decimal("10.00"),
            total_value=Decimal("200.00"),
        )
    )

    out_pdf = tmp_path / "rep01_a.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Validações do card de valor econômico
    assert "conhecido (parcial)" in html.lower()
    assert (
        "Valor econômico conhecido (parcial)" in html
        or "VALOR ECONÔMICO CONHECIDO (PARCIAL)" in html
    )
    assert "R$ 350,00" in html
    assert "1" in html and "sem avaliação" in html

    # Validações das linhas individuais da tabela
    assert "R$ 150,00" in html
    assert "R$ 200,00" in html
    assert "Não informado" in html
    assert "—" in html


def test_rep01_b_todos_registros_sem_avaliacao(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP01-B: Todos os registros sem avaliação (total_value=None).

    Oráculo:
    - Sem TypeError.
    - Card exibe 'Valor não informado'.
    - Não apresenta falso total conhecido de R$ 0,00 na célula de total econômico.
    - Indica 2 registros sem avaliação.
    - Linhas exibem 'Não informado' e '—'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Raimunda Pereira", community="Vila Nova"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 5, 1),
            quantity=Decimal("12.000"),
            unit="kg",
            unit_price=None,
            total_value=None,
        )
    )
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[1].id,
            production_date=date(2025, 5, 2),
            quantity=Decimal("8.000"),
            unit="lata",
            unit_price=None,
            total_value=None,
        )
    )

    out_pdf = tmp_path / "rep01_b.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Card exibe 'VALOR ECONÔMICO (NÃO INFORMADO)' e 'Valor não informado', sem 'VALOR ECONÔMICO TOTAL' nem R$ 0,00
    assert "VALOR ECONÔMICO TOTAL" not in html
    assert "VALOR ECONÔMICO (NÃO INFORMADO)" in html
    assert "Valor não informado" in html
    assert "2 registros sem avaliação" in html or ("2" in html and "sem avaliação" in html)

    # Linhas da tabela
    assert "Não informado" in html
    assert "—" in html


def test_rep01_c_avaliado_em_valor_zero_eh_conhecido(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP01-C: Registro com total_value=Decimal('0.00').

    Oráculo:
    - Decimal('0.00') é tratado como valor conhecido legítimo, não como ausência.
    - Card exibe 'VALOR ECONÔMICO TOTAL' e 'R$ 0,00'.
    - Não exibe rótulo parcial ('conhecido (parcial)') nem contagem de pendências.
    - Linha exibe 'R$ 0,00', não 'Não informado'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Manoel de Souza", community="Combu"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 5, 1),
            quantity=Decimal("10.000"),
            unit="kg",
            unit_price=Decimal("0.00"),
            total_value=Decimal("0.00"),
        )
    )

    out_pdf = tmp_path / "rep01_c.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Card nominal completo
    assert "VALOR ECONÔMICO TOTAL" in html
    assert "R$ 0,00" in html
    assert "conhecido (parcial)" not in html.lower()
    assert "sem avaliação econômica" not in html


def test_rep01_d_ausencia_simultanea_unit_price_e_total_value(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP01-D: Ausência simultânea de unit_price e total_value em registro individual.

    Oráculo:
    - unit_price exibe '—'.
    - total_value exibe 'Não informado'.
    - Não inventa valores numéricos ou zeros arbitrários na linha.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Carlos Barbosa", community="Furo das Marinhas"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 5, 10),
            quantity=Decimal("15.000"),
            unit="litro",
            unit_price=None,
            total_value=None,
        )
    )

    out_pdf = tmp_path / "rep01_d.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Linha exibe traço em preço unitário e Não informado no total
    assert ">—<" in html or " — " in html or ">—</td>" in html
    assert "Não informado" in html


def test_rep01_e_caso_nominal_todos_valorados(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP01-E: Caso nominal: todos os registros valorados.

    Oráculo:
    - Rótulo 'VALOR ECONÔMICO TOTAL'.
    - Soma exata de conhecidos: R$ 200,75 (120.50 + 80.25).
    - Não exibe rótulo parcial nem pendências.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Ana Maria", community="Murucupi"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 5, 1),
            quantity=Decimal("10.000"),
            unit="kg",
            unit_price=Decimal("12.05"),
            total_value=Decimal("120.50"),
        )
    )
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[1].id,
            production_date=date(2025, 5, 2),
            quantity=Decimal("5.000"),
            unit="lata",
            unit_price=Decimal("16.05"),
            total_value=Decimal("80.25"),
        )
    )

    out_pdf = tmp_path / "rep01_e.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VALOR ECONÔMICO TOTAL" in html
    assert "R$ 200,75" in html
    assert "conhecido (parcial)" not in html.lower()
    assert "sem avaliação econômica" not in html


def test_rep01_f_sem_registros_no_periodo(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP01-F: Produção sem qualquer registro no período (records=[]).

    Oráculo:
    - '0 colheitas'.
    - 'R$ 0,00' no valor econômico total.
    - 'VALOR ECONÔMICO TOTAL'.
    - Mensagem 'Nenhum registro de produção encontrado.' na tabela.
    - Sem erros ou exceções.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )

    out_pdf = tmp_path / "rep01_f.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "0 colheitas" in html
    assert "VALOR ECONÔMICO TOTAL" in html
    assert "R$ 0,00" in html
    assert "Nenhum registro de produção encontrado." in html


def test_rep01_g_soma_exata_sob_contexto_prec_5(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP01-G: Soma exata de R$ 1.000,05 + R$ 0,02 sob contexto decimal com precisão 5.

    Demonstra que a acumulação inteira de centavos é imune à perda de precisão
    decorrente de decimal.getcontext().prec. Em prec=5, a soma tradicional
    1000.05 + 0.02 arredonda para 1000.1. A acumulação de centavos preserva 1000.07.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="João das Neves", community="Tapará"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 5, 1),
            quantity=Decimal("10.000"),
            unit="kg",
            unit_price=None,
            total_value=Decimal("1000.05"),
        )
    )
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 5, 2),
            quantity=Decimal("1.000"),
            unit="kg",
            unit_price=None,
            total_value=Decimal("0.02"),
        )
    )

    out_pdf = tmp_path / "rep01_g_prec5.pdf"
    with decimal.localcontext(decimal.Context(prec=5)):
        service.generate_production_report_pdf(
            start_date=date(2025, 5, 1),
            end_date=date(2025, 5, 31),
            output_path=out_pdf,
        )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VALOR ECONÔMICO TOTAL" in html
    assert "R$ 1.000,07" in html


def test_rep01_g_soma_exata_28_digitos_mock_sem_sqlite(tmp_path: Path):
    """REP01-G: Soma exata de 28 dígitos inteiros + centavos sob precisão padrão 28.

    Verifica que Decimal("1234567890123456789012345678.01") + Decimal("0.01")
    acumulados em centavos inteiros produzem exatamente ...878,02 sem perder os centavos,
    enquanto a soma decimal direta truncaria os centavos sob precisão padrão 28.
    Utiliza objetos simulados sem persistência SQLite.
    """
    mock_renderer = MockHeadlessPdfRenderer()

    mock_coop_repo = MagicMock()
    mock_coop_repo.get_current.return_value = None

    mock_member_repo = MagicMock()
    mock_member_repo.list_all.return_value = []
    mock_member_repo.get_by_id.return_value = None

    mock_product_repo = MagicMock()
    mock_product_repo.list_all.return_value = []

    mock_production_repo = MagicMock()
    rec1 = ProductionRecord(
        id="rec-huge-1",
        member_id="m-1",
        product_id="p-1",
        production_date=date(2025, 5, 1),
        quantity=Decimal("1.000"),
        unit="kg",
        unit_price=None,
        total_value=Decimal("1234567890123456789012345678.01"),
    )
    rec2 = ProductionRecord(
        id="rec-huge-2",
        member_id="m-1",
        product_id="p-1",
        production_date=date(2025, 5, 2),
        quantity=Decimal("1.000"),
        unit="kg",
        unit_price=None,
        total_value=Decimal("0.01"),
    )
    mock_production_repo.list_records.return_value = [rec1, rec2]

    service = ReportService(
        coop_repo=mock_coop_repo,
        member_repo=mock_member_repo,
        product_repo=mock_product_repo,
        production_repo=mock_production_repo,
        pdf_renderer=mock_renderer,
    )

    out_pdf = tmp_path / "rep01_g_huge.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VALOR ECONÔMICO TOTAL" in html
    assert "1.234.567.890.123.456.789.012.345.678,02" in html


def test_rep01_g_rejeicao_subcentavos_sem_quantizacao(tmp_path: Path):
    """REP01-G: Rejeição estrita de subcentavos no total_value sem quantização automática.

    Demonstra que valores como Decimal('100.005') não são silenciosamente arredondados
    nem quantizados, mas rejeitados com ValueError conforme a política P03-A.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    mock_coop_repo = MagicMock()
    mock_coop_repo.get_current.return_value = None
    mock_member_repo = MagicMock()
    mock_member_repo.list_all.return_value = []
    mock_product_repo = MagicMock()
    mock_product_repo.list_all.return_value = []

    mock_production_repo = MagicMock()
    rec = ProductionRecord(
        id="rec-subcent",
        member_id="m-1",
        product_id="p-1",
        production_date=date(2025, 5, 1),
        quantity=Decimal("1.000"),
        unit="kg",
        unit_price=None,
        total_value=Decimal("100.005"),
    )
    mock_production_repo.list_records.return_value = [rec]

    service = ReportService(
        coop_repo=mock_coop_repo,
        member_repo=mock_member_repo,
        product_repo=mock_product_repo,
        production_repo=mock_production_repo,
        pdf_renderer=mock_renderer,
    )

    out_pdf = tmp_path / "rep01_g_subcent.pdf"
    with pytest.raises(ValueError, match="frações de centavo"):
        service.generate_production_report_pdf(
            start_date=date(2025, 5, 1),
            end_date=date(2025, 5, 31),
            output_path=out_pdf,
        )


def test_rep02_a_unidades_heterogeneas_lata_e_kg(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP02-A: Produção com unidades heterogêneas (150 latas + 200 kg).

    Oráculo:
    - HTML contém '150,00 lata' e '200,00 kg'.
    - HTML NÃO contém '350 un.', '350,00 un.' nem soma dimensional espúria.
    - Card exibe rótulo 'VOLUME FÍSICO POR UNIDADE'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Sebastião dos Santos", community="Cotijuba"))
    prods = product_repo.list_all()

    # 150 latas
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("150.000"),
            unit="lata",
            unit_price=Decimal("10.00"),
            total_value=Decimal("1500.00"),
        )
    )
    # 200 kg
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[1].id,
            production_date=date(2025, 6, 2),
            quantity=Decimal("200.000"),
            unit="kg",
            unit_price=Decimal("10.00"),
            total_value=Decimal("2000.00"),
        )
    )

    out_pdf = tmp_path / "rep02_a.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 6, 1),
        end_date=date(2025, 6, 30),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VOLUME FÍSICO POR UNIDADE" in html
    assert "150,00 lata" in html
    assert "200,00 kg" in html
    assert "350 un." not in html
    assert "350,00 un." not in html
    assert "350 un" not in html


def test_rep02_b_unidade_unica_kg(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP02-B: Produção com unidade única (apenas registros em kg).

    Oráculo:
    - Card exibe rótulo 'VOLUME FÍSICO TOTAL'.
    - Volume explicitamente rotulado com a unidade 'kg': '200,00 kg'.
    - Não utiliza sufixo genérico 'un.' no card de volume total.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Benedita Silva", community="Combu"))
    prods = product_repo.list_all()

    # 120 kg
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("120.000"),
            unit="kg",
            unit_price=Decimal("10.00"),
            total_value=Decimal("1200.00"),
        )
    )
    # 80 kg
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[1].id,
            production_date=date(2025, 6, 2),
            quantity=Decimal("80.000"),
            unit="kg",
            unit_price=Decimal("10.00"),
            total_value=Decimal("800.00"),
        )
    )

    out_pdf = tmp_path / "rep02_b.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 6, 1),
        end_date=date(2025, 6, 30),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VOLUME FÍSICO TOTAL" in html
    assert "200,00 kg" in html
    assert "200,00 un." not in html


def test_rep02_c_tres_unidades_heterogeneas_lata_kg_litro(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP02-C: Três unidades heterogêneas simultâneas (lata, kg, litro).

    Oráculo:
    - Exibe subtotais por unidade: '100,00 kg', '50,00 lata', '25,00 litro'.
    - Não produz total global fictício de 175 unidades.
    - Card rotulado como 'VOLUME FÍSICO POR UNIDADE'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Raimundo Farias", community="Furo das Marinhas"))
    prods = product_repo.list_all()

    # 100 kg
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("100.000"),
            unit="kg",
            unit_price=Decimal("5.00"),
            total_value=Decimal("500.00"),
        )
    )
    # 50 lata
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[1].id,
            production_date=date(2025, 6, 2),
            quantity=Decimal("50.000"),
            unit="lata",
            unit_price=Decimal("10.00"),
            total_value=Decimal("500.00"),
        )
    )
    # 25 litro
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 3),
            quantity=Decimal("25.000"),
            unit="litro",
            unit_price=Decimal("20.00"),
            total_value=Decimal("500.00"),
        )
    )

    out_pdf = tmp_path / "rep02_c.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 6, 1),
        end_date=date(2025, 6, 30),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VOLUME FÍSICO POR UNIDADE" in html
    assert "100,00 kg" in html
    assert "50,00 lata" in html
    assert "25,00 litro" in html
    assert "175 un." not in html
    assert "175,00 un." not in html


def test_rep02_d_multiplos_registros_mesma_unidade(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP02-D: Múltiplos registros de entrega na mesma unidade (lata).

    Oráculo:
    - Soma correta dos registros: 15 + 25 + 10 = 50,00 lata.
    - Card com 'VOLUME FÍSICO TOTAL'.
    - Exibe '50,00 lata'.
    - Não apresenta '50,00 un.'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Rosa Maria", community="Murucupi"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("15.000"),
            unit="lata",
            unit_price=Decimal("10.00"),
            total_value=Decimal("150.00"),
        )
    )
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 2),
            quantity=Decimal("25.000"),
            unit="lata",
            unit_price=Decimal("10.00"),
            total_value=Decimal("250.00"),
        )
    )
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 3),
            quantity=Decimal("10.000"),
            unit="lata",
            unit_price=Decimal("10.00"),
            total_value=Decimal("100.00"),
        )
    )

    out_pdf = tmp_path / "rep02_d.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 6, 1),
        end_date=date(2025, 6, 30),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VOLUME FÍSICO TOTAL" in html
    assert "50,00 lata" in html
    assert "50,00 un." not in html


def test_rep02_e_quantidades_fisicas_fracionarias_sem_arredondamento(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP02-E: Preservação de quantidades fracionárias legítimas sem arredondamento intermediário.

    Oráculo:
    - 12.345 kg + 6.789 kg = 19.134 kg.
    - Total no card: '19,134 kg'.
    - Linhas individuais na tabela preservam '12,345 kg' e '6,789 kg' (sem truncar para 12,35 ou 6,79).
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Manoel Ferreira", community="Abaetetuba"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("12.345"),
            unit="kg",
            unit_price=None,
            total_value=None,
        )
    )
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 2),
            quantity=Decimal("6.789"),
            unit="kg",
            unit_price=None,
            total_value=None,
        )
    )

    out_pdf = tmp_path / "rep02_e.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 6, 1),
        end_date=date(2025, 6, 30),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "19,134 kg" in html
    assert "12,345 kg" in html
    assert "6,789 kg" in html


def test_rep02_f_coexistencia_unidades_heterogeneas_e_sem_avaliacao(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP02-F: Coexistência de unidades heterogêneas e registros sem avaliação econômica.

    Oráculo:
    - Unidades heterogêneas: 10 kg, 5 lata, 20 litro -> 'VOLUME FÍSICO POR UNIDADE'.
    - Subtotais por unidade presentes: '10,00 kg', '5,00 lata', '20,00 litro'.
    - Nenhum total geral fictício como '35 un.'.
    - Econômico (preservação REP-01):
      - Card 'VALOR ECONÔMICO CONHECIDO (PARCIAL)'.
      - Total conhecido correto: 'R$ 300,00' (100.00 + 200.00).
      - Indica '1 registro sem avaliação econômica pendente'.
      - Linha do registro não avaliado exibe 'Não informado' e '—'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Antônia Ribeiro", community="Vila Nova"))
    prods = product_repo.list_all()

    # Reg 1: 10 kg valorado em R$ 100,00
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("10.000"),
            unit="kg",
            unit_price=Decimal("10.00"),
            total_value=Decimal("100.00"),
        )
    )
    # Reg 2: 5 lata sem avaliação (total_value=None, unit_price=None)
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[1].id,
            production_date=date(2025, 6, 2),
            quantity=Decimal("5.000"),
            unit="lata",
            unit_price=None,
            total_value=None,
        )
    )
    # Reg 3: 20 litro valorado em R$ 200,00
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 3),
            quantity=Decimal("20.000"),
            unit="litro",
            unit_price=Decimal("10.00"),
            total_value=Decimal("200.00"),
        )
    )

    out_pdf = tmp_path / "rep02_f.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 6, 1),
        end_date=date(2025, 6, 30),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Dimensão Física (REP-02)
    assert "VOLUME FÍSICO POR UNIDADE" in html
    assert "10,00 kg" in html
    assert "5,00 lata" in html
    assert "20,00 litro" in html
    assert "35 un." not in html
    assert "35,00 un." not in html

    # Dimensão Econômica (REP-01 preservada)
    assert "VALOR ECONÔMICO CONHECIDO (PARCIAL)" in html
    assert "R$ 300,00" in html
    assert "1 registro sem avaliação" in html or ("1" in html and "sem avaliação" in html)
    assert "Não informado" in html
    assert "—" in html


def test_rep02_g_agregacao_exata_prec_5(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """REP02-G: Agregação física exata sob Context(prec=5).

    Demonstra que Decimal("1000.005") + Decimal("0.002") na mesma unidade
    são somados com exatidão inteira resultando em 1.000,007 kg, mesmo sob
    precisão restrita (prec=5), onde a adição Decimal ordinária truncaria centavos/milésimos.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="João de Deus", community="Vila do Mel"))
    prods = product_repo.list_all()

    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("1000.005"),
            unit="kg",
            unit_price=None,
            total_value=None,
        )
    )
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 2),
            quantity=Decimal("0.002"),
            unit="kg",
            unit_price=None,
            total_value=None,
        )
    )

    out_pdf = tmp_path / "rep02_g_prec5.pdf"
    with decimal.localcontext(decimal.Context(prec=5)):
        service.generate_production_report_pdf(
            start_date=date(2025, 6, 1),
            end_date=date(2025, 6, 30),
            output_path=out_pdf,
        )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "VOLUME FÍSICO TOTAL" in html
    assert "1.000,007 kg" in html or "1000,007 kg" in html


def test_rep02_h_formatacao_quarta_casa_e_milesimos_prec_5(tmp_path: Path):
    """REP02-H: Formatação sem arredondamento sob prec=5.

    - Formatar Decimal("12.3456") sem perder a quarta casa decimal (exibe 12,3456 kg)
      utilizando objetos simulados sem persistência SQLite (já que o schema da tabela SQLite possui escala 3).
    - Verificar que Decimal("1000.005") aparece como 1.000,005, não 1.000,00.
    - Demonstrar que _format_quantity não utiliza normalize() destrutivo sob prec=5.
    """
    mock_renderer = MockHeadlessPdfRenderer()

    mock_coop_repo = MagicMock()
    mock_coop_repo.get_current.return_value = None

    mock_member_repo = MagicMock()
    mock_member_repo.list_all.return_value = []
    mock_member_repo.get_by_id.return_value = None

    mock_product_repo = MagicMock()
    mock_product_repo.list_all.return_value = []

    mock_production_repo = MagicMock()
    rec1 = ProductionRecord(
        id="rec-4dec",
        member_id="m-1",
        product_id="p-1",
        production_date=date(2025, 6, 1),
        quantity=Decimal("12.3456"),
        unit="kg",
        unit_price=None,
        total_value=None,
    )
    rec2 = ProductionRecord(
        id="rec-thousand",
        member_id="m-1",
        product_id="p-2",
        production_date=date(2025, 6, 2),
        quantity=Decimal("1000.005"),
        unit="lata",
        unit_price=None,
        total_value=None,
    )
    mock_production_repo.list_records.return_value = [rec1, rec2]

    service = ReportService(
        coop_repo=mock_coop_repo,
        member_repo=mock_member_repo,
        product_repo=mock_product_repo,
        production_repo=mock_production_repo,
        pdf_renderer=mock_renderer,
    )

    out_pdf = tmp_path / "rep02_h_prec5.pdf"
    with decimal.localcontext(decimal.Context(prec=5)):
        service.generate_production_report_pdf(
            start_date=date(2025, 6, 1),
            end_date=date(2025, 6, 30),
            output_path=out_pdf,
        )

        # Asserção unitária direta de _format_quantity sob prec=5
        assert _format_quantity(Decimal("12.3456")) == "12,3456"
        assert _format_quantity(Decimal("1000.005")) == "1.000,005"

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Quarta casa decimal preservada intacta
    assert "12,3456 kg" in html
    # 1.000,005 preservado com milésimos e separador de milhar, sem truncar para 1.000,00
    assert "1.000,005 lata" in html
    assert "1.000,00 lata" not in html


def test_rep02_i_escape_seguro_caracteres_especiais_em_unidade(
    db_session, tmp_path: Path, member_repo, product_repo, production_repo, cooperative_repo
):
    """Apresentação Segura: Escapar caracteres especiais em unidades físicas interpoladas no HTML.

    Oráculo:
    - Unidades com '<', '>', '&', '"' têm sua representação escapada no HTML gerado.
    - O identificador interno de agrupamento permanece íntegro.
    - Não gera injeção HTML / tags espúrias.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        pdf_renderer=mock_renderer,
    )
    mem = member_repo.add(Member(name="Carlos Mendes", community="Furo do Maguari"))
    prods = product_repo.list_all()

    special_unit = "lata <SAF> & 'especial'"
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prods[0].id,
            production_date=date(2025, 6, 1),
            quantity=Decimal("15.000"),
            unit=special_unit,
            unit_price=None,
            total_value=None,
        )
    )

    out_pdf = tmp_path / "rep02_i_escape.pdf"
    service.generate_production_report_pdf(
        start_date=date(2025, 6, 1),
        end_date=date(2025, 6, 30),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Caracteres devem ser escapados
    assert "&lt;SAF&gt;" in html
    assert "&amp;" in html
    # Não pode conter a tag crua <SAF> no corpo HTML
    assert "<SAF>" not in html
    assert (
        "&lt;SAF&gt;" in html and "&amp;" in html and "15,00" in html
    )


def _make_dummy_summary(
    indicators: list[EconomicIndicatorsDTO],
    avg_revenue: Decimal = Decimal("500.00"),
    reconciliation_notes: list[str] | None = None,
) -> EconomicReportSummaryDTO:
    tot_rev = sum((i.revenue for i in indicators), Decimal("0.00"))
    tot_cost = sum((i.total_cost for i in indicators), Decimal("0.00"))
    margin = tot_rev - tot_cost
    margin_pct = (
        (margin / tot_rev * 100).quantize(Decimal("0.01"))
        if tot_rev > Decimal("0.00")
        else Decimal("0.00")
    )
    return EconomicReportSummaryDTO(
        indicators=indicators,
        total_revenue=tot_rev,
        represented_revenue=tot_rev,
        soft_deleted_revenue=Decimal("0.00"),
        orphan_revenue=Decimal("0.00"),
        total_direct_costs=tot_cost,
        represented_direct_costs=tot_cost,
        soft_deleted_direct_costs=Decimal("0.00"),
        orphan_direct_costs=Decimal("0.00"),
        total_allocated_indirect=Decimal("0.00"),
        represented_allocated_indirect=Decimal("0.00"),
        soft_deleted_allocated_indirect=Decimal("0.00"),
        unallocated_indirect=Decimal("0.00"),
        total_economic_costs=tot_cost,
        global_margin=margin,
        global_margin_pct=margin_pct,
        average_revenue_per_member=avg_revenue,
        reconciliation_notes=reconciliation_notes or [],
    )


def test_rep03_a_ponto_equilibrio_zero_exibe_zero_com_unidade(tmp_path: Path):
    """REP03-A: Decimal('0.0000') deve gerar zero com unidade no HTML capturado pelo renderizador headless.

    Oráculo:
    - HTML contém '0.0 kg'.
    - A célula correspondente ao produto não exibe 'Inviável'.
    - Não ocorre coerção booleana destrutiva onde bool(Decimal('0.0000')) levaria a 'Inviável'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    mock_coop_repo = MagicMock()
    mock_coop_repo.get_current.return_value = None
    service = ReportService(coop_repo=mock_coop_repo, pdf_renderer=mock_renderer)

    dto_zero = EconomicIndicatorsDTO(
        product_id="p-castanha",
        product_name="Castanha do Brasil",
        product_unit="kg",
        revenue=Decimal("1000.00"),
        direct_cost=Decimal("400.00"),
        allocated_indirect_cost=Decimal("0.00"),
        total_cost=Decimal("400.00"),
        produced_quantity=Decimal("100.000"),
        unit_production_cost=Decimal("4.00"),
        gross_margin=Decimal("600.00"),
        gross_margin_pct=Decimal("60.00"),
        break_even=Decimal("0.0000"),
        is_active=True,
    )

    service._economic_service = MagicMock()
    service._economic_service.get_economic_report_summary.return_value = _make_dummy_summary(
        [dto_zero], avg_revenue=Decimal("500.00")
    )
    service._economic_service.get_all_products_indicators.return_value = [dto_zero]
    service._economic_service.get_average_revenue_per_member.return_value = Decimal("500.00")

    out_pdf = tmp_path / "rep03_a.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "Castanha do Brasil" in html
    assert "0,0 kg" in html
    assert "Inviável" not in html


def test_rep03_b_ponto_equilibrio_none_exibe_inviavel(tmp_path: Path):
    """REP03-B: None deve gerar 'Inviável'.

    Oráculo:
    - HTML contém 'Inviável'.
    - HTML não contém '0.0 litro' nem valor numérico falso.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    mock_coop_repo = MagicMock()
    mock_coop_repo.get_current.return_value = None
    service = ReportService(coop_repo=mock_coop_repo, pdf_renderer=mock_renderer)

    dto_inviavel = EconomicIndicatorsDTO(
        product_id="p-copaiba",
        product_name="Óleo de Copaíba",
        product_unit="litro",
        revenue=Decimal("500.00"),
        direct_cost=Decimal("700.00"),
        allocated_indirect_cost=Decimal("100.00"),
        total_cost=Decimal("800.00"),
        produced_quantity=Decimal("50.000"),
        unit_production_cost=Decimal("16.00"),
        gross_margin=Decimal("-300.00"),
        gross_margin_pct=Decimal("-60.00"),
        break_even=None,
        is_active=True,
    )

    service._economic_service = MagicMock()
    service._economic_service.get_economic_report_summary.return_value = _make_dummy_summary(
        [dto_inviavel], avg_revenue=Decimal("250.00")
    )
    service._economic_service.get_all_products_indicators.return_value = [dto_inviavel]
    service._economic_service.get_average_revenue_per_member.return_value = Decimal("250.00")

    out_pdf = tmp_path / "rep03_b.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "Óleo de Copaíba" in html
    assert "Inviável" in html
    assert "0,0 litro" not in html


def test_rep03_c_ponto_equilibrio_positivo_preserva_formatacao(tmp_path: Path):
    """REP03-C: Valor positivo deve continuar formatado corretamente.

    Oráculo:
    - Decimal('150.5') formatado como '150.5 saca'.
    - HTML não exibe 'Inviável'.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    mock_coop_repo = MagicMock()
    mock_coop_repo.get_current.return_value = None
    service = ReportService(coop_repo=mock_coop_repo, pdf_renderer=mock_renderer)

    dto_pos = EconomicIndicatorsDTO(
        product_id="p-farinha",
        product_name="Farinha de Mandioca",
        product_unit="saca",
        revenue=Decimal("3000.00"),
        direct_cost=Decimal("1200.00"),
        allocated_indirect_cost=Decimal("300.00"),
        total_cost=Decimal("1500.00"),
        produced_quantity=Decimal("30.000"),
        unit_production_cost=Decimal("50.00"),
        gross_margin=Decimal("1500.00"),
        gross_margin_pct=Decimal("50.00"),
        break_even=Decimal("150.5"),
        is_active=True,
    )

    service._economic_service = MagicMock()
    service._economic_service.get_economic_report_summary.return_value = _make_dummy_summary(
        [dto_pos], avg_revenue=Decimal("1500.00")
    )
    service._economic_service.get_all_products_indicators.return_value = [dto_pos]
    service._economic_service.get_average_revenue_per_member.return_value = Decimal("1500.00")

    out_pdf = tmp_path / "rep03_c.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    assert "Farinha de Mandioca" in html
    assert "150,5 saca" in html
    assert "Inviável" not in html


def test_rep03_d_coexistencia_zero_e_none_no_mesmo_relatorio(tmp_path: Path):
    """REP03-D: Verificar os dois casos, zero e None, no mesmo relatório, associados aos produtos corretos.

    Oráculo:
    - 'Açaí Médio' deve exibir '0.0 lata', jamais 'Inviável'.
    - 'Cacau Nativo' deve exibir 'Inviável', jamais '0.0 kg'.
    - Ambos os produtos figuram no mesmo HTML na respectiva linha.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    mock_coop_repo = MagicMock()
    mock_coop_repo.get_current.return_value = None
    service = ReportService(coop_repo=mock_coop_repo, pdf_renderer=mock_renderer)

    dto_zero = EconomicIndicatorsDTO(
        product_id="p-acai",
        product_name="Açaí Médio",
        product_unit="lata",
        revenue=Decimal("2000.00"),
        direct_cost=Decimal("800.00"),
        allocated_indirect_cost=Decimal("0.00"),
        total_cost=Decimal("800.00"),
        produced_quantity=Decimal("100.000"),
        unit_production_cost=Decimal("8.00"),
        gross_margin=Decimal("1200.00"),
        gross_margin_pct=Decimal("60.00"),
        break_even=Decimal("0.0000"),
        is_active=True,
    )
    dto_inviavel = EconomicIndicatorsDTO(
        product_id="p-cacau",
        product_name="Cacau Nativo",
        product_unit="kg",
        revenue=Decimal("500.00"),
        direct_cost=Decimal("600.00"),
        allocated_indirect_cost=Decimal("200.00"),
        total_cost=Decimal("800.00"),
        produced_quantity=Decimal("50.000"),
        unit_production_cost=Decimal("16.00"),
        gross_margin=Decimal("-300.00"),
        gross_margin_pct=Decimal("-60.00"),
        break_even=None,
        is_active=True,
    )

    service._economic_service = MagicMock()
    service._economic_service.get_economic_report_summary.return_value = _make_dummy_summary(
        [dto_zero, dto_inviavel], avg_revenue=Decimal("850.00")
    )
    service._economic_service.get_all_products_indicators.return_value = [dto_zero, dto_inviavel]
    service._economic_service.get_average_revenue_per_member.return_value = Decimal("850.00")

    out_pdf = tmp_path / "rep03_d.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Ambas as linhas existem
    assert "Açaí Médio" in html
    assert "Cacau Nativo" in html

    # Linha do Açaí: 0,0 lata e NÃO Inviável
    acai_row = html.split("Açaí Médio")[1].split("</tr>")[0]
    assert "0,0 lata" in acai_row
    assert "Inviável" not in acai_row

    # Linha do Cacau: Inviável e NÃO 0,0 kg
    cacau_row = html.split("Cacau Nativo")[1].split("</tr>")[0]
    assert "Inviável" in cacau_row
    assert "0,0 kg" not in cacau_row


def test_rep03_e_conciliacao_fin04_preservada_sem_alterar_calculos(
    db_session,
    tmp_path: Path,
    member_repo,
    product_repo,
    production_repo,
    cost_repo,
    sale_repo,
    buyer_repo,
    cooperative_repo,
):
    """REP03-E: Comprovar que o relatório mantém os totais econômicos conciliados de FIN-04.

    Garante que a correção de exibição do ponto de equilíbrio não altera:
    - Cálculos de CUP, margem bruta, receita total ou custos totais.
    - Conciliação global do boletim (sumário executivo e grade detalhada).
    Executa ponta a ponta com base real SQLite isolada.
    """
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        cost_repo=cost_repo,
        sale_repo=sale_repo,
        buyer_repo=buyer_repo,
        pdf_renderer=mock_renderer,
    )

    mem = member_repo.add(Member(name="Benedito Souza", community="Combu"))
    buyer = buyer_repo.add(
        Buyer(name="Mercado Ver-o-Peso", buyer_type=BuyerType.MERCADO, document="12345678000199")
    )

    # Produto 1: Açaí (sem custos indiretos -> custo fixo = 0 -> PE = 0.000)
    prod_acai = product_repo.add(Product(name="Açaí Especial", default_unit="lata"))
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prod_acai.id,
            production_date=date(2025, 7, 1),
            quantity=Decimal("100.000"),
            unit="lata",
            unit_price=Decimal("20.00"),
            total_value=Decimal("2000.00"),
        )
    )
    cost_repo.add(
        ProductionCost(
            product_id=prod_acai.id,
            cost_date=date(2025, 7, 5),
            category=CostCategory.INPUTS,
            description="Colheita e transporte fluvial",
            amount=Decimal("800.00"),
            allocation_method=AllocationMethod.DIRECT,
        )
    )
    sale1 = Sale(
        buyer_id=buyer.id,
        sale_date=date(2025, 7, 10),
        status=SaleStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    item1 = SaleItem(
        sale_id=sale1.id,
        product_id=prod_acai.id,
        quantity=Decimal("100.000"),
        unit="lata",
        unit_price=Decimal("20.00"),
        subtotal=Decimal("2000.00"),
    )
    sale_repo.add_with_items(sale1, [item1])

    # Produto 2: Andiroba (com custos indiretos e margem de contribuição <= 0 -> Inviável)
    prod_andiroba = product_repo.add(Product(name="Andiroba Bruta", default_unit="kg"))
    production_repo.add(
        ProductionRecord(
            member_id=mem.id,
            product_id=prod_andiroba.id,
            production_date=date(2025, 7, 2),
            quantity=Decimal("50.000"),
            unit="kg",
            unit_price=Decimal("10.00"),
            total_value=Decimal("500.00"),
        )
    )
    cost_repo.add(
        ProductionCost(
            product_id=prod_andiroba.id,
            cost_date=date(2025, 7, 6),
            category=CostCategory.INPUTS,
            description="Coleta e secagem",
            amount=Decimal("600.00"),
            allocation_method=AllocationMethod.DIRECT,
        )
    )
    cost_repo.add(
        ProductionCost(
            product_id=prod_andiroba.id,
            cost_date=date(2025, 7, 7),
            category=CostCategory.INDIRECT,
            description="Armazenamento e galpão",
            amount=Decimal("200.00"),
            allocation_method=AllocationMethod.DIRECT,
        )
    )
    sale2 = Sale(
        buyer_id=buyer.id,
        sale_date=date(2025, 7, 12),
        status=SaleStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    item2 = SaleItem(
        sale_id=sale2.id,
        product_id=prod_andiroba.id,
        quantity=Decimal("50.000"),
        unit="kg",
        unit_price=Decimal("10.00"),
        subtotal=Decimal("500.00"),
    )
    sale_repo.add_with_items(sale2, [item2])

    out_pdf = tmp_path / "rep03_e_conciliacao.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 7, 1),
        end_date=date(2025, 7, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Sumário executivo global conciliado (FIN-04)
    # Receita total: 2000.00 + 500.00 = R$ 2.500,00
    assert "RECEITA TOTAL" in html
    assert "R$ 2.500,00" in html

    # Custos totais: 800.00 + 800.00 = R$ 1.600,00
    assert "CUSTOS TOTAIS" in html
    assert "R$ 1.600,00" in html

    # Margem global: 2500.00 - 1600.00 = R$ 900,00 (36,00%)
    assert "MARGEM GLOBAL" in html
    assert "R$ 900,00" in html
    assert "36,00%" in html

    # Linha do Açaí:
    acai_row = html.split("Açaí Especial")[1].split("</tr>")[0]
    assert "R$ 2.000,00" in acai_row
    assert "R$ 800,00" in acai_row
    assert "R$ 8,0000/lata" in acai_row
    assert "R$ 1.200,00" in acai_row
    assert "60,00%" in acai_row
    assert "0,0 lata" in acai_row
    assert "Inviável" not in acai_row
    assert "Lucrativo" in acai_row

    # Linha da Andiroba:
    andiroba_row = html.split("Andiroba Bruta")[1].split("</tr>")[0]
    assert "R$ 500,00" in andiroba_row
    assert "R$ 800,00" in andiroba_row
    assert "R$ 16,0000/kg" in andiroba_row
    assert "R$ -300,00" in andiroba_row
    assert "-60,00%" in andiroba_row
    assert "Inviável" in andiroba_row
    assert "0,0 kg" not in andiroba_row
    assert "Prejuízo" in andiroba_row


def test_rep03_adv01_custo_indireto_sem_receita_mantem_custo_e_margem_negativa(
    db_session: Session,
    tmp_path: Path,
    member_repo,
    product_repo,
    production_repo,
    cost_repo,
    sale_repo,
    buyer_repo,
    cooperative_repo,
):
    """ADV01: Custo indireto sem receitas elegíveis -> Custo R$ 150, Margem -R$ 150, nota de não alocado."""
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        cost_repo=cost_repo,
        sale_repo=sale_repo,
        buyer_repo=buyer_repo,
        pdf_renderer=mock_renderer,
    )

    cost_repo.add(
        ProductionCost(
            cost_date=date(2025, 5, 10),
            category=CostCategory.INDIRECT,
            amount=Decimal("150.00"),
            allocation_method=AllocationMethod.PROPORTIONAL,
            description="Energia elétrica do galpão",
            product_id=None,
        )
    )

    out_pdf = tmp_path / "rep03_adv01.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Cards globais
    assert "RECEITA TOTAL" in html
    assert "R$ 0,00" in html
    assert "CUSTOS TOTAIS" in html
    assert "R$ 150,00" in html
    assert "MARGEM GLOBAL" in html
    assert "R$ -150,00" in html

    # Notas metodológicas
    assert "NOTAS METODOLÓGICAS E CONCILIAÇÃO HISTÓRICA (FIN-04)" in html
    assert "não alocado" in html
    assert "R$ 150,00" in html
    assert "Nota Metodológica: Custo indireto de R$ 150,00 mantido como não alocado devido à ausência de receitas elegíveis no período." in html
    assert "R$ R$" not in html


def test_rep03_adv02_produto_soft_deleted_segregado_com_receita_global(
    db_session: Session,
    tmp_path: Path,
    member_repo,
    product_repo,
    production_repo,
    cost_repo,
    sale_repo,
    buyer_repo,
    cooperative_repo,
):
    """ADV02: Produto ativo (R$ 750) + soft-deleted (R$ 250) -> Receita R$ 1.000, soft-deleted fora da grade e nota."""
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        cost_repo=cost_repo,
        sale_repo=sale_repo,
        buyer_repo=buyer_repo,
        pdf_renderer=mock_renderer,
    )

    p_act = product_repo.add(Product(name="Açaí Ativo ADV", default_unit="kg", is_active=True))
    p_del = product_repo.add(Product(name="Cacau Excluído ADV", default_unit="kg", is_active=True))

    p_del.deleted_at = datetime.now(UTC)
    product_repo.update(p_del)

    buyer = buyer_repo.add(Buyer(name="Comprador ADV02", buyer_type=BuyerType.MERCADO))

    sale1 = Sale(
        buyer_id=buyer.id,
        sale_date=date(2025, 5, 10),
        status=SaleStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    item1 = SaleItem(
        sale_id=sale1.id,
        product_id=p_act.id,
        quantity=Decimal("75.000"),
        unit="kg",
        unit_price=Decimal("10.00"),
        subtotal=Decimal("750.00"),
    )
    sale_repo.add_with_items(sale1, [item1])

    sale2 = Sale(
        buyer_id=buyer.id,
        sale_date=date(2025, 5, 12),
        status=SaleStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    item2 = SaleItem(
        sale_id=sale2.id,
        product_id=p_del.id,
        quantity=Decimal("25.000"),
        unit="kg",
        unit_price=Decimal("10.00"),
        subtotal=Decimal("250.00"),
    )
    sale_repo.add_with_items(sale2, [item2])

    out_pdf = tmp_path / "rep03_adv02.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Card Receita Global totaliza R$ 1.000,00 (750 + 250)
    assert "RECEITA TOTAL" in html
    assert "R$ 1.000,00" in html

    # Tabela contém o ativo, mas NÃO o excluído
    assert "Açaí Ativo ADV" in html
    assert "Cacau Excluído ADV" not in html

    # Nota metodológica de conciliação histórica para soft-deleted
    assert "NOTAS METODOLÓGICAS E CONCILIAÇÃO HISTÓRICA (FIN-04)" in html
    assert "Conciliação Histórica" in html
    assert "soft-deleted" in html
    assert "R$ 250,00" in html
    assert "Conciliação Histórica: Foram identificados R$ 250,00 em receitas, R$ 0,00 em custos diretos e R$ 0,00 em custos indiretos alocados a produtos excluídos (soft-deleted), segregados sem reativação de catálogo." in html
    assert "R$ R$" not in html


def test_rep03_adv03_referencia_orfa_conserva_totais_e_aviso_integridade(
    db_session: Session,
    tmp_path: Path,
    member_repo,
    product_repo,
    production_repo,
    cost_repo,
    sale_repo,
    buyer_repo,
    cooperative_repo,
):
    """ADV03: Referência órfã com receita R$ 150 e custo direto R$ 45 -> Totais R$ 150 e R$ 45, margem R$ 105, aviso de integridade."""
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        cost_repo=cost_repo,
        sale_repo=sale_repo,
        buyer_repo=buyer_repo,
        pdf_renderer=mock_renderer,
    )

    prod_orphan = product_repo.add(Product(name="Produto Órfão ADV", default_unit="kg"))
    orphan_id = prod_orphan.id

    buyer = buyer_repo.add(Buyer(name="Comprador ADV03", buyer_type=BuyerType.MERCADO))

    sale = Sale(
        buyer_id=buyer.id,
        sale_date=date(2025, 5, 10),
        status=SaleStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    item = SaleItem(
        sale_id=sale.id,
        product_id=orphan_id,
        quantity=Decimal("10.000"),
        unit="kg",
        unit_price=Decimal("15.00"),
        subtotal=Decimal("150.00"),
    )
    sale_repo.add_with_items(sale, [item])

    cost_repo.add(
        ProductionCost(
            cost_date=date(2025, 5, 10),
            category=CostCategory.INPUTS,
            amount=Decimal("45.00"),
            allocation_method=AllocationMethod.DIRECT,
            description="Custo órfão ADV",
            product_id=orphan_id,
        )
    )
    db_session.commit()

    raw = db_session.get_bind().raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("PRAGMA foreign_keys = OFF;")
        cur.execute("DELETE FROM products WHERE id = ?", (orphan_id,))
        raw.commit()
    finally:
        raw.close()
    db_session.expire_all()

    out_pdf = tmp_path / "rep03_adv03.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Cards globais:
    # Receita global = R$ 150,00
    assert "RECEITA TOTAL" in html
    assert "R$ 150,00" in html

    # Custos totais = R$ 45,00
    assert "CUSTOS TOTAIS" in html
    assert "R$ 45,00" in html

    # Margem global = 150 - 45 = R$ 105,00
    assert "MARGEM GLOBAL" in html
    assert "R$ 105,00" in html

    # A referência órfã NÃO figura na tabela de produtos
    assert "Produto Órfão ADV" not in html

    # Aviso de integridade referencial com o ID órfão
    assert "NOTAS METODOLÓGICAS E CONCILIAÇÃO HISTÓRICA (FIN-04)" in html
    assert "Alerta de Integridade Referencial" in html
    assert orphan_id in html
    assert "R$ 150,00" in html
    assert "R$ 45,00" in html
    assert f"Alerta de Integridade Referencial: Detectados R$ 150,00 em receitas e R$ 45,00 em custos diretos vinculados a referências órfãs de produtos ({orphan_id})." in html
    assert "R$ R$" not in html


def test_rep03_adv04_produto_inativo_identificado_na_tabela(
    db_session: Session,
    tmp_path: Path,
    member_repo,
    product_repo,
    production_repo,
    cost_repo,
    sale_repo,
    buyer_repo,
    cooperative_repo,
):
    """ADV04: Produto inativo com movimento -> Listado na tabela acompanhado de '(Inativo)'."""
    mock_renderer = MockHeadlessPdfRenderer()
    service = ReportService(
        coop_repo=cooperative_repo,
        member_repo=member_repo,
        product_repo=product_repo,
        production_repo=production_repo,
        cost_repo=cost_repo,
        sale_repo=sale_repo,
        buyer_repo=buyer_repo,
        pdf_renderer=mock_renderer,
    )

    p_inact = product_repo.add(
        Product(name="Murici do Campo", default_unit="kg", is_active=False)
    )

    buyer = buyer_repo.add(Buyer(name="Comprador ADV04", buyer_type=BuyerType.MERCADO))

    sale = Sale(
        buyer_id=buyer.id,
        sale_date=date(2025, 5, 10),
        status=SaleStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
    )
    item = SaleItem(
        sale_id=sale.id,
        product_id=p_inact.id,
        quantity=Decimal("30.000"),
        unit="kg",
        unit_price=Decimal("10.00"),
        subtotal=Decimal("300.00"),
    )
    sale_repo.add_with_items(sale, [item])

    cost_repo.add(
        ProductionCost(
            cost_date=date(2025, 5, 10),
            category=CostCategory.INPUTS,
            amount=Decimal("100.00"),
            allocation_method=AllocationMethod.DIRECT,
            description="Colheita de murici",
            product_id=p_inact.id,
        )
    )

    out_pdf = tmp_path / "rep03_adv04.pdf"
    service.generate_economic_indicators_pdf(
        start_date=date(2025, 5, 1),
        end_date=date(2025, 5, 31),
        output_path=out_pdf,
    )

    assert len(mock_renderer.rendered_calls) == 1
    html = mock_renderer.rendered_calls[0][0]

    # Produto deve figurar na tabela de indicadores acompanhado de '(Inativo)'
    assert "Murici do Campo (Inativo)" in html

    # Linha do produto
    murici_row = html.split("Murici do Campo (Inativo)")[1].split("</tr>")[0]
    assert "R$ 300,00" in murici_row
    assert "R$ 100,00" in murici_row
    assert "R$ 200,00" in murici_row




