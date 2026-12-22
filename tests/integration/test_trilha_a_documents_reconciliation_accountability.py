# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Trilha A: Documentos (CND10), Conciliação OFX/CSV (F02) e Prestação de Contas (CND12)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    ContributionPolicyCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    MemberCreateDTO,
    OperationalDocumentCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    BankReconciliationStatus,
    CommercialModality,
    DocumentEntityType,
    DocumentStatus,
    PaymentMethod,
    TitleOriginType,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.reports.pyside_pdf_renderer import PySidePdfRenderer
from coopera.presentation.main_window import MainWindow

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SAMPLE_OFX = """OFXHEADER:100
DATA:OFXSGML
<OFX>
<BANKMSGSRSV1>
<STMTTRNRS>
<STMTRS>
<BANKTRANLIST>
<STMTTRN>
<TRNTYPE>CREDIT
<DTPOSTED>20261208120000[-3:BRT]
<TRNAMT>1250.50
<FITID>FIT-001
<MEMO>PIX CLIENTE PNAE
</STMTTRN>
<STMTTRN>
<TRNTYPE>DEBIT
<DTPOSTED>20261208150000[-3:BRT]
<TRNAMT>-300.00
<FITID>FIT-002
<MEMO>REPASSE COOPERADO MARIA
</STMTTRN>
</BANKTRANLIST>
</STMTRS>
</STMTTRNRS>
</BANKMSGSRSV1>
</OFX>
"""

SAMPLE_CSV_BR = """Data;Descrição;Valor;Documento
08/12/2026;Depósito Feira Local;450,00;DOC-10
08/12/2026;Compra Embalagens;-120,75;DOC-11
"""


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _admin_user() -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username="admin_trilha_a",
        full_name="Administrador Trilha A",
        role=UserRole.ADMINISTRADOR,
        is_active=True,
    )


def test_cnd10_operational_documents_lifecycle_rbac_and_alerts(db_session):
    """Valida cadastro, vencimento, status, RBAC e alerta no Dashboard (CND10)."""
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services()

    member = svcs.member_service.create_member(MemberCreateDTO(name="João da Roça"))
    today = date.today()

    doc_caf = svcs.document_service.create_document(
        OperationalDocumentCreateDTO(
            entity_type=DocumentEntityType.MEMBER.value,
            entity_id=member.id,
            doc_type="CAF / DAP",
            title="CAF Familiar 2026",
            reference_code="CAF-PA-2026-001",
            status=DocumentStatus.VALIDATED.value,
            issue_date=today - timedelta(days=300),
            expires_on=today + timedelta(days=10),
        )
    )
    assert doc_caf.is_expiring_soon is True
    assert doc_caf.is_expired is False

    doc_ata = svcs.document_service.create_document(
        OperationalDocumentCreateDTO(
            entity_type=DocumentEntityType.COOPERATIVE.value,
            doc_type="Estatuto / Ata de Assembleia",
            title="Ata AGE 2026 pendente de registro",
            status=DocumentStatus.PENDING.value,
        )
    )
    assert doc_ata.entity_label == "Cooperativa"

    alerts_only = svcs.document_service.list_documents(only_alerts=True)
    assert len(alerts_only) == 2

    dash_alerts = svcs.dashboard_service.get_actionable_alerts(reference_date=today)
    doc_alert = next((a for a in dash_alerts if a.code == "DOCUMENT_ALERTS"), None)
    assert doc_alert is not None
    assert doc_alert.target_view == "reports"
    assert doc_alert.target_tab == 1
    assert doc_alert.count == 2

    updated = svcs.document_service.update_status(doc_ata.id, DocumentStatus.VALIDATED)
    assert updated.status == DocumentStatus.VALIDATED.value

    # RBAC: CONSULTA não pode criar nem remover documentos
    consulta = UserDTO(
        id=str(uuid4()),
        username="consulta_doc",
        full_name="Consulta",
        role=UserRole.CONSULTA,
        is_active=True,
    )
    SessionContext.set_current_user(consulta)
    with pytest.raises(PermissionDeniedError):
        svcs.document_service.create_document(
            OperationalDocumentCreateDTO(
                entity_type=DocumentEntityType.COOPERATIVE.value,
                doc_type="Outro",
                title="Tentativa sem permissão",
            )
        )

    SessionContext.set_current_user(admin)
    svcs.document_service.delete_document(doc_ata.id, reason="Teste encerrado")
    remaining = svcs.document_service.list_documents()
    assert len(remaining) == 1


def test_f02_bank_reconciliation_idempotent_ofx_csv_matching_and_guards(db_session):
    """Valida importação idempotente OFX/CSV, sugestões, bloqueio de dupla conciliação e estorno (F02)."""
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services()

    # 1. Importação OFX + reimportação idempotente
    res1 = svcs.bank_reconciliation_service.import_statement(
        SAMPLE_OFX, source_format="OFX", source_filename="extrato_dez.ofx"
    )
    assert res1.total_parsed == 2
    assert res1.imported_count == 2
    assert res1.skipped_duplicates == 0

    res2 = svcs.bank_reconciliation_service.import_statement(
        SAMPLE_OFX, source_format="OFX", source_filename="extrato_dez.ofx"
    )
    assert res2.imported_count == 0
    assert res2.skipped_duplicates == 2

    # 2. Importação CSV pt-BR + reimportação idempotente
    csv1 = svcs.bank_reconciliation_service.import_statement(
        SAMPLE_CSV_BR, source_format="CSV", source_filename="extrato_dez.csv"
    )
    assert csv1.imported_count == 2
    csv2 = svcs.bank_reconciliation_service.import_statement(
        SAMPLE_CSV_BR, source_format="CSV", source_filename="extrato_dez.csv"
    )
    assert csv2.imported_count == 0
    assert csv2.skipped_duplicates == 2

    entries = svcs.bank_reconciliation_service.list_entries()
    assert len(entries) == 4
    credit_ofx = next(e for e in entries if e.external_fitid == "FIT-001")
    debit_ofx = next(e for e in entries if e.external_fitid == "FIT-002")
    assert credit_ofx.amount == Decimal("1250.50")
    assert credit_ofx.direction == "CREDIT"
    assert debit_ofx.amount == Decimal("300.00")
    assert debit_ofx.direction == "DEBIT"

    # 3. Cria lançamento de entrada compatível e baixa de título compatível
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats_in = svcs.finance_service.list_categories(TransactionType.ENTRADA)
    tx_in = svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.ENTRADA,
            amount=Decimal("1250.50"),
            transaction_date=date(2026, 12, 8),
            category_id=cats_in[0].id,
            description="Recebimento PNAE",
            payment_method=PaymentMethod.PIX,
        )
    )
    member = svcs.member_service.create_member(MemberCreateDTO(name="Maria Conciliação"))
    title_pay = svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE,
            issue_date=date(2026, 12, 1),
            first_due_date=date(2026, 12, 8),
            total_amount=Decimal("300.00"),
            origin_type=TitleOriginType.MEMBER_SETTLEMENT,
            description="Repasse Maria",
            member_id=member.id,
        )
    )[0]
    stt = svcs.title_service.settle_title(
        FinancialTitleSettlementCreateDTO(
            title_id=title_pay.id,
            command_id=f"stt-{uuid4()}",
            settlement_date=date(2026, 12, 8),
            amount=Decimal("300.00"),
            payment_method=PaymentMethod.PIX,
        )
    )

    sugs_in = svcs.bank_reconciliation_service.suggest_matches(credit_ofx.id)
    assert any(s.target_kind == "TRANSACTION" and s.target_id == tx_in.id for s in sugs_in)

    matched = svcs.bank_reconciliation_service.reconcile_entry(
        credit_ofx.id, transaction_id=tx_in.id, notes="Conferido"
    )
    assert matched.reconciliation_status == BankReconciliationStatus.MATCHED.value

    # Impede conciliar o mesmo lançamento financeiro com outro item do extrato
    csv_credit = next(e for e in entries if e.external_fitid == "DOC-10")
    with pytest.raises(ValidationError):
        svcs.bank_reconciliation_service.reconcile_entry(csv_credit.id, transaction_id=tx_in.id)

    # Concilia débito OFX com baixa de título
    sugs_out = svcs.bank_reconciliation_service.suggest_matches(debit_ofx.id)
    assert any(s.target_kind == "SETTLEMENT" and s.target_id == stt.id for s in sugs_out)
    svcs.bank_reconciliation_service.reconcile_entry(debit_ofx.id, settlement_id=stt.id)

    # Ignorar exige motivo e desvincular devolve para UNMATCHED
    with pytest.raises(ValidationError):
        svcs.bank_reconciliation_service.ignore_entry(csv_credit.id, " ")
    ignored = svcs.bank_reconciliation_service.ignore_entry(csv_credit.id, "Transferência interna")
    assert ignored.reconciliation_status == BankReconciliationStatus.IGNORED.value
    reopened = svcs.bank_reconciliation_service.unmatch_entry(csv_credit.id, "Revisão contábil")
    assert reopened.reconciliation_status == BankReconciliationStatus.UNMATCHED.value

    # Alerta acionável no Dashboard aponta para Financeiro aba 3 (Conciliação)
    dash_alerts = svcs.dashboard_service.get_actionable_alerts()
    bank_alert = next((a for a in dash_alerts if a.code == "UNRECONCILED_BANK_ENTRIES"), None)
    assert bank_alert is not None
    assert bank_alert.target_view == "finance"
    assert bank_alert.target_tab == 3
    assert bank_alert.count == 2


def test_cnd12_contribution_accountability_pdf_and_ui_980x620(db_session, tmp_path: Path):
    """Valida prestação de contas (D07 + PDF A4) e acoplamento nas abas PySide6 em 980x620."""
    app = _ensure_qapp()
    admin = _admin_user()
    SessionContext.set_current_user(admin)
    svcs = build_application_services(pdf_renderer=PySidePdfRenderer())

    today = date.today()
    start_d = today.replace(day=1)

    # Sem política configurada (D07)
    empty_rep = svcs.contribution_service.build_accountability_report(start_d, today)
    assert empty_rep.active_policies_count == 0
    assert "não há taxa obrigatória" in empty_rep.policy_configuration_note

    # Cria política livre (5%) e apura contribuição + despesa operacional
    member = svcs.member_service.create_member(MemberCreateDTO(name="Ana Transparência"))
    svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(
            name="Custeio Livre 5%",
            rate_percent=Decimal("5.00"),
            applicable_modality=CommercialModality.COOP_LED,
            effective_from=start_d,
            reference_document="Ata AGE 01/2026",
        )
    )
    ass = svcs.contribution_service.assess_contribution(
        command_id=f"ass-{uuid4()}",
        modality=CommercialModality.COOP_LED,
        operation_type="SALE",
        operation_id=str(uuid4()),
        member_id=member.id,
        operation_date=today,
        base_amount=Decimal("2000.00"),
    )
    svcs.contribution_service.recognize_assessment(ass.id, create_receivable_title=False)

    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats_out = svcs.finance_service.list_categories(TransactionType.SAIDA)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.SAIDA,
            amount=Decimal("180.00"),
            transaction_date=today,
            category_id=cats_out[0].id,
            description="Energia elétrica galpão",
            payment_method=PaymentMethod.PIX,
        )
    )

    rep = svcs.contribution_service.build_accountability_report(start_d, today)
    assert rep.active_policies_count == 1
    assert rep.total_pending == Decimal("100.00")
    assert rep.total_operational_expenses == Decimal("180.00")
    assert len(rep.by_policy) == 1
    assert len(rep.expenses_by_category) == 1

    pdf_out = tmp_path / "prestacao_contas_trilha_a.pdf"
    generated = svcs.report_service.generate_contribution_accountability_pdf(
        start_d, today, pdf_out, contribution_service=svcs.contribution_service
    )
    assert generated.is_file()
    raw_pdf = generated.read_bytes()
    assert raw_pdf.startswith(b"%PDF-")
    assert len(raw_pdf) > 1500

    # Validação da UI Desktop em 980x620
    window = MainWindow(services=svcs)
    window.resize(980, 620)
    window.set_authenticated_operator(admin)
    window.show()
    app.processEvents()

    assert window.view_finance.tabs is not None
    assert window.view_finance.tabs.count() == 4
    assert window.view_finance.tabs.tabText(3) == "Conciliação"

    assert window.view_reports.tabs is not None
    assert window.view_reports.tabs.count() == 2
    assert window.view_reports.tabs.tabText(1) == "Documentos && Pendências"

    # Testa drill-down direto para ambas as novas abas
    window._navigate_to_target("finance", 3)
    app.processEvents()
    assert window.view_finance.tabs.currentIndex() == 3

    window._navigate_to_target("reports", 1)
    app.processEvents()
    assert window.view_reports.tabs.currentIndex() == 1

    window.close()
