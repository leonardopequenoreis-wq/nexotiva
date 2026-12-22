# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o fluxo de geração de relatórios e exportação analítica (v0.5)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from coopera.application.report_service import ReportService
from coopera.domain.entities import FinancialTransaction, ProductionCost, ProductionRecord
from coopera.domain.value_objects import (
    AllocationMethod,
    CostCategory,
    PaymentMethod,
    TransactionType,
)


class TestReportFlow:
    def test_generate_financial_statement_pdf(
        self,
        report_service: ReportService,
        finance_repo,
        tmp_path: Path,
    ):
        """Valida que o relatório financeiro em PDF é gerado e possui tamanho coerente."""
        cats = finance_repo.list_categories()
        cat_id = cats[0].id if cats else None

        # Adiciona transações de teste
        t1 = FinancialTransaction(
            transaction_date=date.today(),
            amount=Decimal("1500.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=cat_id,
            description="Venda de cacau",
            payment_method=PaymentMethod.PIX,
        )
        t2 = FinancialTransaction(
            transaction_date=date.today(),
            amount=Decimal("400.00"),
            transaction_type=TransactionType.SAIDA,
            category_id=cat_id,
            description="Manutenção de motor de popa",
            payment_method=PaymentMethod.DINHEIRO,
        )
        finance_repo.add_transaction(t1)
        finance_repo.add_transaction(t2)

        out_pdf = tmp_path / "fin_report.pdf"
        result = report_service.generate_financial_statement_pdf(
            start_date=date.today(), end_date=date.today(), output_path=out_pdf
        )

        assert result.exists()
        assert result.stat().st_size > 1000  # Tamanho mínimo válido de PDF

    def test_generate_production_report_pdf(
        self,
        report_service: ReportService,
        member_repo,
        product_repo,
        production_repo,
        tmp_path: Path,
    ):
        """Valida que o relatório de produção em PDF é gerado sem erros."""
        from coopera.domain.entities import Member
        mem = member_repo.add(Member(name="João Teste Extrativista", community="Ilha das Onças"))
        products = product_repo.list_all()
        m_id = mem.id
        p_id = products[0].id if products else "p1"

        rec = ProductionRecord(
            member_id=m_id,
            product_id=p_id,
            production_date=date.today(),
            quantity=Decimal("50.000"),
            unit="lata",
            unit_price=Decimal("45.00"),
            total_value=Decimal("2250.00"),
            lot_or_location="Lote Teste 01",
        )
        production_repo.add(rec)

        out_pdf = tmp_path / "prod_report.pdf"
        result = report_service.generate_production_report_pdf(
            start_date=None, end_date=None, output_path=out_pdf, member_id=m_id
        )

        assert result.exists()
        assert result.stat().st_size > 1000

    def test_generate_economic_indicators_pdf(
        self,
        report_service: ReportService,
        product_repo,
        cost_repo,
        tmp_path: Path,
    ):
        """Valida geração do boletim de viabilidade econômica em PDF."""
        products = product_repo.list_all()
        p_id = products[0].id if products else "p1"

        cost = ProductionCost(
            product_id=p_id,
            cost_date=date.today(),
            category=CostCategory.INPUTS,
            description="Manejo e adubação",
            amount=Decimal("300.00"),
            allocation_method=AllocationMethod.DIRECT,
        )
        cost_repo.add(cost)

        out_pdf = tmp_path / "economic_report.pdf"
        result = report_service.generate_economic_indicators_pdf(
            start_date=None, end_date=None, output_path=out_pdf
        )

        assert result.exists()
        assert result.stat().st_size > 1000

    def test_export_anonymized_research_dataset_xlsx(
        self,
        report_service: ReportService,
        tmp_path: Path,
    ):
        """Valida geração do arquivo Excel unificado com múltiplas abas anonimizadas (LGPD)."""
        out_xlsx = tmp_path / "anonymized_dataset.xlsx"
        result = report_service.export_anonymized_research_dataset(out_xlsx, format_type="xlsx")

        assert result.exists()
        wb = load_workbook(result)
        expected_sheets = {
            "Cooperados_Anonimizados",
            "Entregas_Producao",
            "Comercializacao_Vendas",
            "Custos_Producao",
        }
        for s in expected_sheets:
            assert s in wb.sheetnames
