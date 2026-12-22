# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes do Comprovante / Extrato Individual do Cooperado em PDF (incremento 96).

Cobre:
- RBAC (REPORT_VIEW obrigatório) e recusa de cooperado inexistente;
- Isolamento estrito de dados (somente entregas e lançamentos do cooperado selecionado);
- Precisão monetária exata com Decimal e agrupamento físico por unidade (sem somar kg + L);
- Escape de HTML em campos cadastrais, campos de assinatura do produtor e rodapé Nexotiva;
- Renderização real de PDF via PySidePdfRenderer;
- Integração na ReportsView (seletor acessível, aviso sem seleção e renderização em 980x620).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import TransactionType, UserRole
from coopera.presentation.views.reports_view import ReportsView


class _CaptureHtmlPdfRenderer:
    """Dublê de renderizador PDF que captura o HTML e grava um cabeçalho PDF mínimo."""

    def __init__(self) -> None:
        self.last_html: str = ""
        self.last_path: Path | None = None

    def render_html_to_pdf(self, html_content: str, output_path: Path) -> Path:
        self.last_html = html_content
        self.last_path = Path(output_path)
        self.last_path.parent.mkdir(parents=True, exist_ok=True)
        self.last_path.write_bytes(b"%PDF-1.4\n%fake\n")
        return self.last_path


def _seed_two_members(svcs):
    m1 = svcs.member_service.create_member(
        MemberCreateDTO(
            name="Maria <Silva> da Conceição",
            internal_code="COOP-001",
            cpf="11144477735",
            community="Comunidade São Sebastião",
            admission_date=date(2023, 3, 15),
        )
    )
    m2 = svcs.member_service.create_member(
        MemberCreateDTO(
            name="João Outro Produtor",
            internal_code="COOP-002",
            community="Comunidade Vizinha",
        )
    )
    p_kg = svcs.product_service.create_product(ProductCreateDTO(name="Castanha-da-Amazônia", default_unit="kg"))
    p_lt = svcs.product_service.create_product(ProductCreateDTO(name="Óleo de Copaíba", default_unit="L"))

    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date(2026, 11, 10),
            member_id=m1.id,
            product_id=p_kg.id,
            quantity=Decimal("120.500"),
            unit="kg",
            unit_price=Decimal("10.00"),
            lot_or_location="SAF Norte",
        )
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date(2026, 11, 12),
            member_id=m1.id,
            product_id=p_lt.id,
            quantity=Decimal("5.000"),
            unit="L",
            unit_price=Decimal("40.00"),
            lot_or_location="Mata Alta",
        )
    )
    # Produção de outro cooperado que NÃO pode aparecer no extrato de m1
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=date(2026, 11, 11),
            member_id=m2.id,
            product_id=p_kg.id,
            quantity=Decimal("999.000"),
            unit="kg",
            unit_price=Decimal("50.00"),
            lot_or_location="Lote Secreto Outro",
        )
    )

    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)

    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 11, 15),
            description="Adiantamento de safra para Maria",
            amount=Decimal("450.25"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=m1.id,
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 11, 16),
            description="Integralização cota-parte Maria",
            amount=Decimal("100.00"),
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
            member_id=m1.id,
        )
    )
    # Transação de outro cooperado que NÃO pode vazar para m1
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 11, 17),
            description="Repasse exclusivo de João",
            amount=Decimal("7777.00"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=m2.id,
        )
    )
    return m1, m2


def test_member_statement_pdf_requires_report_view_permission(test_engine, tmp_path):
    renderer = _CaptureHtmlPdfRenderer()
    report_svc = ReportService(pdf_renderer=renderer)
    no_perm_user = UserDTO(
        id="u-operador-sem-relatorio",
        username="tecnico.campo",
        full_name="Técnico Sem Relatório",
        role=UserRole.TECNICO,
        is_active=True,
    )
    with SessionContext.scope_user(no_perm_user), pytest.raises(PermissionDeniedError):
        report_svc.generate_member_statement_pdf(
            "qualquer-id", date(2026, 11, 1), date(2026, 11, 30), tmp_path / "out.pdf"
        )


def test_member_statement_pdf_rejects_missing_member(test_engine, tmp_path):
    renderer = _CaptureHtmlPdfRenderer()
    report_svc = ReportService(pdf_renderer=renderer)
    with pytest.raises(ValidationError):
        report_svc.generate_member_statement_pdf(
            "id-inexistente", date(2026, 11, 1), date(2026, 11, 30), tmp_path / "out.pdf"
        )


def test_member_statement_pdf_isolates_member_data_and_formats_exact_totals(test_engine, tmp_path):
    svcs = build_application_services()
    m1, _m2 = _seed_two_members(svcs)
    renderer = _CaptureHtmlPdfRenderer()
    report_svc = ReportService(pdf_renderer=renderer)

    out_pdf = tmp_path / "extrato_maria.pdf"
    result = report_svc.generate_member_statement_pdf(
        m1.id, date(2026, 11, 1), date(2026, 11, 30), out_pdf
    )
    assert result == out_pdf and out_pdf.is_file()

    html_doc = renderer.last_html
    # Cabeçalho, escape de HTML e identificação do cooperado
    assert "Extrato Individual do Cooperado" in html_doc
    assert "Maria &lt;Silva&gt; da Conceição" in html_doc
    assert "Maria <Silva>" not in html_doc
    assert "COOP-001" in html_doc
    assert "Comunidade São Sebastião" in html_doc

    # Produção de m1: 120,50 kg * 10,00 = 1.205,00 + 5,00 L * 40,00 = 200,00 -> R$ 1.405,00
    assert "120,50 kg" in html_doc
    assert "5,00 L" in html_doc
    assert "R$ 1.405,00" in html_doc
    assert "Castanha-da-Amazônia" in html_doc
    assert "Óleo de Copaíba" in html_doc

    # Financeiro vinculado a m1
    assert "Adiantamento de safra para Maria" in html_doc
    assert "R$ 450,25" in html_doc
    assert "Integralização cota-parte Maria" in html_doc
    assert "R$ 100,00" in html_doc

    # Isolamento: dados de m2 não vazam
    assert "João Outro Produtor" not in html_doc
    assert "Lote Secreto Outro" not in html_doc
    assert "Repasse exclusivo de João" not in html_doc
    assert "7.777,00" not in html_doc

    # Assinatura do produtor e rodapé Nexotiva
    assert "Assinatura do Cooperado" in html_doc
    assert "Nexotiva" in html_doc


def test_member_statement_pdf_renders_real_pdf_bytes(test_engine, tmp_path):
    QApplication.instance() or QApplication([])
    svcs = build_application_services()
    m1, _ = _seed_two_members(svcs)
    out_pdf = tmp_path / "extrato_real.pdf"
    svcs.report_service.generate_member_statement_pdf(
        m1.id, date(2026, 11, 1), date(2026, 11, 30), out_pdf
    )
    raw = out_pdf.read_bytes()
    assert raw.startswith(b"%PDF-") and len(raw) > 2000


def test_reports_view_has_individual_statement_card_and_warns_without_selection(test_engine, monkeypatch):
    QApplication.instance() or QApplication([])
    svcs = build_application_services()
    m1, _ = _seed_two_members(svcs)

    view = ReportsView(svcs.report_service, svcs.member_service)
    view.resize(736, 548)
    view.show()
    view.refresh()
    QApplication.processEvents()

    assert hasattr(view, "individual_member_combo")
    assert view.individual_member_combo.accessibleName()
    assert view.individual_member_combo.findData(m1.id) >= 1

    # Sem cooperado selecionado -> aviso amigável em pt-BR
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, title, text, *a, **k: warnings.append((title, text)) or QMessageBox.StandardButton.Ok),
    )
    view.individual_member_combo.setCurrentIndex(0)
    view._generate_member_statement_pdf()
    assert len(warnings) == 1
    assert "selecione um cooperado" in warnings[0][1].lower()
    view.close()
