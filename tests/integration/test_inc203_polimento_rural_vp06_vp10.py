# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressão do Inc 203 — Polimento rural, impressão e acabamento P3 (VP-06 a VP-10)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QTextEdit

from coopera.application.buyer_service import BuyerService
from coopera.application.commercial_operation_service import CommercialOperationService
from coopera.application.dtos import AuditLogDTO, BackupMetadataDTO, MemberCreateDTO, UserCreateDTO
from coopera.application.management_types import MonthPoint
from coopera.application.member_account_service import MemberAccountService
from coopera.application.member_service import MemberService
from coopera.application.planning_service import PlanningService
from coopera.application.product_service import ProductService
from coopera.application.receiving_service import ReceivingService
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.application.title_service import TitleService
from coopera.application.user_service import UserService
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.presentation.components.cash_chart import CashChart
from coopera.presentation.dialogs.audit_details_dialog import AuditDetailsDialog
from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog
from coopera.presentation.views.commercial_operations_panel import CommercialOperationsPanel
from coopera.presentation.views.members_view import MembersView
from coopera.presentation.views.planning_view import PlanningView
from coopera.presentation.views.receiving_view import ReceivingView
from coopera.presentation.views.titles_panel import TitlesPanel


def _ensure_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _ensure_admin_session() -> None:
    with SessionContext.system_scope():
        user_service = UserService()
        users = user_service.list_users()
        admin = next((u for u in users if u.role == UserRole.ADMINISTRADOR), None)
        if admin is None:
            admin = user_service.create_user(
                UserCreateDTO(
                    username="admin.inc203",
                    full_name="Administrador Inc 203",
                    password="senha-forte-inc203-2026",
                    role=UserRole.ADMINISTRADOR,
                    must_change_password=False,
                )
            )
    SessionContext.set_current_user(admin)


def test_vp06_rural_helper_legends_in_planning_member_account_and_receiving(db_session):
    """VP-06: legendas curtas em linguagem rural em Planejamento, Conta Individual e Recebimentos."""
    _ensure_qapp()
    _ensure_admin_session()
    member_service = MemberService()
    member = member_service.create_member(
        MemberCreateDTO(name="Maria da Castanha", community="Comunidade Tapajós")
    )

    planning = PlanningView(PlanningService())
    account_dlg = MemberAccountDialog(MemberAccountService(), member)
    receiving = ReceivingView(ReceivingService(), member_service, ProductService())
    try:
        planning_texts = " ".join(lbl.text() for lbl in planning.findChildren(QLabel))
        assert "capital de giro" in planning_texts.lower()

        account_texts = " ".join(lbl.text() for lbl in account_dlg.findChildren(QLabel))
        assert "custódia" in account_texts.lower()
        assert "saldo" in account_texts.lower()

        receiving_texts = " ".join(lbl.text() for lbl in receiving.findChildren(QLabel))
        assert "custódia" in receiving_texts.lower()
        assert "cooperado" in receiving_texts.lower()
    finally:
        planning.close()
        account_dlg.close()
        receiving.close()
        planning.deleteLater()
        account_dlg.deleteLater()
        receiving.deleteLater()
        QApplication.processEvents()


def test_vp07_modality_column_width_and_titles_two_row_action_bar(db_session):
    """VP-07: largura mínima da coluna Modalidade e barra de ações em 2 linhas sem corte em Títulos."""
    _ensure_qapp()
    _ensure_admin_session()
    member_service = MemberService()
    comm_panel = CommercialOperationsPanel(
        CommercialOperationService(),
        member_service,
        ProductService(),
        BuyerService(),
    )
    titles_panel = TitlesPanel(TitleService(), member_service)
    try:
        comm_panel.resize(1280, 620)
        comm_panel.show()
        QApplication.processEvents()
        assert comm_panel.table.columnWidth(1) >= 170

        titles_panel.resize(980, 640)
        titles_panel.show()
        QApplication.processEvents()
        y_primary = titles_panel.btn_new_title.mapTo(
            titles_panel, titles_panel.btn_new_title.rect().topLeft()
        ).y()
        y_secondary = titles_panel.btn_reverse.mapTo(
            titles_panel, titles_panel.btn_reverse.rect().topLeft()
        ).y()
        assert y_secondary > y_primary
    finally:
        comm_panel.close()
        titles_panel.close()
        comm_panel.deleteLater()
        titles_panel.deleteLater()
        QApplication.processEvents()


def test_vp08_audit_backup_labels_ptbr_and_brazilian_file_size(db_session):
    """VP-08: tradução das 3 chaves residuais de backup na Auditoria e vírgula decimal em KB/MB."""
    _ensure_qapp()
    dto = AuditLogDTO(
        id="log-vp08",
        timestamp=datetime(2026, 12, 16, 15, 0, 0, tzinfo=UTC),
        user="admin.inc203",
        action=AuditAction.CREATE,
        entity_name="BACKUP",
        entity_id="bkp-001",
        user_id="u1",
        details_json=json.dumps(
            {
                "file_size": 48332,
                "sha256": "abc123def456",
                "members": 12,
            }
        ),
    )
    dlg = AuditDetailsDialog(dto)
    try:
        parts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
        parts.extend(w.toPlainText() for w in dlg.findChildren(QTextEdit) if w.isVisibleTo(dlg))
        parts.extend(w.toPlainText() for w in dlg.findChildren(QPlainTextEdit) if w.isVisibleTo(dlg))
        text = "\n".join(parts)
        assert "Tamanho:" in text
        assert "Assinatura SHA-256:" in text
        assert "Cooperados:" in text
        assert "File size:" not in text
        assert "Sha256:" not in text
        assert "Members:" not in text
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()

    bkp_kb = BackupMetadataDTO(
        file_path="C:/tmp/a.coopera-backup",
        file_name="a.coopera-backup",
        file_size_bytes=48332,
        created_at_utc="2026-12-16T12:00:00+00:00",
        created_at_local="16/12/2026 09:00:00",
        app_version="0.9.4",
        schema_version="020",
        backup_format_version=1,
        cooperative_name="Coop Teste",
        sha256_hash="0" * 64,
        members_count=5,
        productions_count=2,
        sales_count=1,
        transactions_count=3,
        costs_count=1,
    )
    bkp_mb = BackupMetadataDTO(
        file_path="C:/tmp/b.coopera-backup",
        file_name="b.coopera-backup",
        file_size_bytes=1_572_864,
        created_at_utc="2026-12-16T12:00:00+00:00",
        created_at_local="16/12/2026 09:00:00",
        app_version="0.9.4",
        schema_version="020",
        backup_format_version=1,
        cooperative_name="Coop Teste",
        sha256_hash="0" * 64,
        members_count=5,
        productions_count=2,
        sales_count=1,
        transactions_count=3,
        costs_count=1,
    )
    assert bkp_kb.formatted_size == "47,2 KB"
    assert bkp_mb.formatted_size == "1,50 MB"


def test_vp09_members_double_click_hint_and_cash_chart_accessible_summary(db_session):
    """VP-09: dica de duplo clique em Cooperados e resumo acessível atualizado no CashChart."""
    _ensure_qapp()
    _ensure_admin_session()
    members_view = MembersView(MemberService())
    chart = CashChart()
    try:
        assert "duplo clique" in members_view.table.toolTip().lower()
        chart.set_points(())
        assert "sem movimenta" in chart.accessibleDescription().lower()
        chart.set_points(
            (MonthPoint(month="2026-12", income=Decimal("180.00"), expenses=Decimal("60.00")),)
        )
        desc = chart.accessibleDescription()
        assert "R$ 180,00" in desc
        assert "R$ 60,00" in desc
        assert "saldo" in desc.lower()
    finally:
        members_view.close()
        chart.close()
        members_view.deleteLater()
        chart.deleteLater()
        QApplication.processEvents()


def test_vp10_pdf_signature_blocks_have_extra_breathing_room(db_session):
    """VP-10: aumento de +8 px acima das linhas de assinatura nos PDFs gerenciais."""
    svc = ReportService()
    footer_html = svc._get_footer_signatures_html()
    member_footer_html = svc._get_member_statement_footer_html("Maria da Castanha")
    assert "margin-top: 43px" in footer_html
    assert "margin-top: 42px" in member_footer_html
