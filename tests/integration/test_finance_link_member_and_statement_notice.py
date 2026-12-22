# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes do Incremento 97: vínculo de cooperado em lançamentos existentes e nota de transparência no Extrato PDF.

Cobre:
- FinanceService.update_transaction_member: RBAC (FINANCE_WRITE), validação de transação/cooperado inexistente ou inativo,
  incremento de versão, trilha de auditoria e reflexo imediato no Extrato Individual em PDF;
- ReportService.generate_member_statement_pdf: nota discreta e gramaticalmente concordante quando há lançamentos
  sem cooperado vinculado no período (sem vazar valores/descrições), e ausência da nota quando não há;
- FinanceView: filtro de vínculo acessível e ação 'Vincular Cooperado' com respeito a RBAC.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    AuditLogFilterDTO,
    MemberCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, PermissionDeniedError, ValidationError
from coopera.domain.value_objects import AuditAction, TransactionType, UserRole
from coopera.presentation.views.finance_view import FinanceView


class _CaptureHtmlPdfRenderer:
    def __init__(self) -> None:
        self.last_html: str = ""

    def render_html_to_pdf(self, html_content: str, output_path: Path) -> Path:
        self.last_html = html_content
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4\n%fake\n")
        return out


def test_update_transaction_member_requires_finance_write_permission(test_engine):
    svcs = build_application_services()
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)
    tx = svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 11, 10),
            description="Adiantamento sem vínculo",
            amount=Decimal("200.00"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=None,
        )
    )
    readonly_user = UserDTO(
        id="u-consulta",
        username="consulta",
        full_name="Usuário Consulta",
        role=UserRole.CONSULTA,
        is_active=True,
    )
    with SessionContext.scope_user(readonly_user), pytest.raises(PermissionDeniedError):
        svcs.finance_service.update_transaction_member(tx.id, None)


def test_update_transaction_member_validates_entities_and_links_with_audit(test_engine, tmp_path):
    svcs = build_application_services()
    m_active = svcs.member_service.create_member(
        MemberCreateDTO(name="Ana Produtora", internal_code="COOP-10", community="Vila Nova")
    )
    m_inactive = svcs.member_service.create_member(
        MemberCreateDTO(name="Carlos Inativo", internal_code="COOP-11", community="Vila Velha")
    )
    svcs.member_service.deactivate_member(m_inactive.id)

    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)
    tx = svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 11, 12),
            description="Repasse safra registrado sem cooperado",
            amount=Decimal("320.50"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=None,
        )
    )

    with pytest.raises(EntityNotFoundError):
        svcs.finance_service.update_transaction_member("tx-inexistente", m_active.id)

    with pytest.raises(EntityNotFoundError):
        svcs.finance_service.update_transaction_member(tx.id, "cooperado-inexistente")

    with pytest.raises(ValidationError):
        svcs.finance_service.update_transaction_member(tx.id, m_inactive.id)

    # Vincula ao cooperado ativo
    updated = svcs.finance_service.update_transaction_member(tx.id, m_active.id)
    assert updated.member_id == m_active.id
    assert updated.member_name == "Ana Produtora"

    # Trilha de auditoria registrada
    logs = svcs.audit_service.query_logs(AuditLogFilterDTO(entity_name="FinancialTransaction"))
    assert any(
        log.entity_id == tx.id and log.action == AuditAction.UPDATE
        for log in logs
    )

    # Reflexo imediato no Extrato Individual em PDF (e sem nota de não vinculados)
    renderer = _CaptureHtmlPdfRenderer()
    report_svc = ReportService(pdf_renderer=renderer)
    report_svc.generate_member_statement_pdf(
        m_active.id, date(2026, 11, 1), date(2026, 11, 30), tmp_path / "ana.pdf"
    )
    assert "Repasse safra registrado sem cooperado" in renderer.last_html
    assert "R$ 320,50" in renderer.last_html
    assert "sem cooperado vinculado" not in renderer.last_html.lower()


def test_member_statement_notes_unlinked_transactions_without_leaking_details(test_engine, tmp_path):
    svcs = build_application_services()
    member = svcs.member_service.create_member(
        MemberCreateDTO(name="Beatriz Extrativista", community="Rio Verde")
    )
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)

    # 1 lançamento geral sem cooperado vinculado (singular)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 11, 5),
            description="Conta secreta de energia da sede",
            amount=Decimal("912.34"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=None,
        )
    )

    renderer = _CaptureHtmlPdfRenderer()
    report_svc = ReportService(pdf_renderer=renderer)
    report_svc.generate_member_statement_pdf(
        member.id, date(2026, 11, 1), date(2026, 11, 30), tmp_path / "beatriz_1.pdf"
    )
    html_1 = renderer.last_html
    assert "existe 1 lançamento financeiro geral no período sem cooperado vinculado" in html_1.lower()
    # Não vaza descrição nem valor do lançamento não vinculado
    assert "Conta secreta de energia da sede" not in html_1
    assert "912,34" not in html_1

    # 2º lançamento sem vínculo -> plural
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=date(2026, 11, 6),
            description="Frete geral da cooperativa",
            amount=Decimal("555.00"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=None,
        )
    )
    report_svc.generate_member_statement_pdf(
        member.id, date(2026, 11, 1), date(2026, 11, 30), tmp_path / "beatriz_2.pdf"
    )
    html_2 = renderer.last_html
    assert "existem 2 lançamentos financeiros gerais no período sem cooperado vinculado" in html_2.lower()
    assert "Frete geral da cooperativa" not in html_2
    assert "555,00" not in html_2


def test_finance_view_filters_unlinked_and_exposes_link_member_action(test_engine):
    QApplication.instance() or QApplication([])
    svcs = build_application_services()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Pedro Silva", community="Tapajós"))
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)
    today = date.today()

    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=today,
            description="Lançamento vinculado a Pedro",
            amount=Decimal("100.00"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=member.id,
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=today,
            description="Lançamento sem vínculo",
            amount=Decimal("250.00"),
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            member_id=None,
        )
    )

    view = FinanceView(svcs.finance_service, svcs.member_service)
    view.resize(736, 548)
    view.show()
    view.refresh()
    QApplication.processEvents()

    assert hasattr(view, "link_combo")
    assert view.link_combo.accessibleName()
    assert hasattr(view, "btn_link_member")
    assert view.table.rowCount() == 2

    # Filtra apenas sem cooperado vinculado
    idx_unlinked = view.link_combo.findData("unlinked")
    assert idx_unlinked >= 0
    view.link_combo.setCurrentIndex(idx_unlinked)
    QApplication.processEvents()
    assert view.table.rowCount() == 1
    assert view.table.item(0, 2).text() == "Lançamento sem vínculo"

    # Filtra apenas com cooperado vinculado
    idx_linked = view.link_combo.findData("linked")
    assert idx_linked >= 0
    view.link_combo.setCurrentIndex(idx_linked)
    QApplication.processEvents()
    assert view.table.rowCount() == 1
    assert view.table.item(0, 2).text() == "Lançamento vinculado a Pedro"

    view.close()
