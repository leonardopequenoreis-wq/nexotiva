# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes do Incremento 103: correção dos 5 achados de UX da avaliação v0.9.1-rec.102.

Cobre:
- UX-V1: tabela de Vendas cabe sem rolagem horizontal em 980x620 com barra lateral aberta;
- UX-P1: Extrato Individual em PDF inclui linha visível explícita de assinatura para impressão;
- UX-D2: Sidebar usa indicador visual QFrame ('offlineStatusDot') sem glifo '●' ausente na fonte;
- UX-D1: DashboardView usa subtítulos concisos de 1 linha nos cards financeiros;
- UX-B1: BackupView posiciona 'Criar na Pasta Padrão' e 'Backup Rápido' lado a lado para liberar altura à tabela.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from PySide6.QtWidgets import QApplication, QFrame, QLabel

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.report_service import ReportService
from coopera.domain.value_objects import BuyerType, PaymentStatus
from coopera.presentation.components.sidebar import Sidebar
from coopera.presentation.styles.fonts import load_nexotiva_fonts
from coopera.presentation.views.backup_view import BackupView
from coopera.presentation.views.dashboard_view import DashboardView
from coopera.presentation.views.sales_view import SalesView


class _CaptureHtmlPdfRenderer:
    def __init__(self) -> None:
        self.last_html: str = ""

    def render_html_to_pdf(self, html_content: str, output_path: Path) -> Path:
        self.last_html = html_content
        p = Path(output_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4\n%fake\n")
        return p


def test_ux_v1_sales_table_fits_980x620_without_horizontal_scroll(test_engine):
    QApplication.instance() or QApplication([])
    load_nexotiva_fonts()
    svcs = build_application_services()
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Prefeitura Municipal (PNAE)", buyer_type=BuyerType.INSTITUCIONAL)
    )
    prod = svcs.product_service.create_product(ProductCreateDTO(name="Óleo de Copaíba", default_unit="L"))
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 11, 10),
            payment_status=PaymentStatus.PENDING,
            items=[SaleItemCreateDTO(product_id=prod.id, quantity=Decimal("5.000"), unit="L", unit_price=Decimal("40.00"))],
        ),
        allow_negative_stock=True,
    )

    svcs.sale_service.register_sale_payment(sale.id, received_amount="10.00", record_in_finance=False)
    view = SalesView(svcs.sale_service, svcs.buyer_service, svcs.product_service)
    view.resize(736, 548)  # área útil em 980x620 com sidebar aberta
    view.show()
    view.period_combo.choose_silently(all_history=True)  # as vendas do teste têm data fixa ou antiga
    view.refresh()
    QApplication.processEvents()

    assert view.table.horizontalScrollBar().maximum() == 0, (
        view.width(), view.table.viewport().width(),
        [view.table.columnWidth(col) for col in range(6)],
        view.table.font().toString(), view.table.horizontalHeader().font().toString(),
    )
    assert view.table.item(0, 5).text() == "Parcial"
    view.close()


def test_ux_p1_member_statement_pdf_has_visible_signature_lines(test_engine, tmp_path):
    svcs = build_application_services()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Maria Assinatura", community="Sede"))
    renderer = _CaptureHtmlPdfRenderer()
    report_svc = ReportService(pdf_renderer=renderer)
    report_svc.generate_member_statement_pdf(member.id, None, None, tmp_path / "sig.pdf")
    assert "________________" in renderer.last_html
    assert renderer.last_html.count("________________") >= 2


def test_ux_d2_sidebar_replaces_missing_bullet_glyph_with_dot_frame(test_engine):
    QApplication.instance() or QApplication([])
    sb = Sidebar()
    sb.show()
    QApplication.processEvents()
    assert sb.findChild(QFrame, "offlineStatusDot") is not None
    assert not any("●" in lbl.text() for lbl in sb.findChildren(QLabel))
    sb.close()


def test_ux_d1_and_ux_b1_dashboard_subtitles_and_backup_buttons_compact(test_engine):
    QApplication.instance() or QApplication([])
    svcs = build_application_services()

    dash = DashboardView(svcs.dashboard_service)
    dash.resize(736, 548)
    dash.show()
    dash.refresh()
    QApplication.processEvents()
    income_labels = [lbl.text() for lbl in dash.card_income.findChildren(QLabel)]
    balance_labels = [lbl.text() for lbl in dash.card_balance.findChildren(QLabel)]
    assert "Receitas registradas" in income_labels
    assert "Entradas menos saídas do mês" in balance_labels
    dash.close()

    bkp = BackupView(svcs.backup_service, svcs.restore_coordinator)
    bkp.resize(736, 548)
    bkp.show()
    bkp.refresh()
    QApplication.processEvents()
    assert abs(bkp.btn_create_local.y() - bkp.btn_quick_backup.y()) <= 2
    bkp.close()
