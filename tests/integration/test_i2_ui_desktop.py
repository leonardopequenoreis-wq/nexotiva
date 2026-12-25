# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração UI/Qt (PySide6) para as telas desktop do Bloco I2.

Cobre:
- FinanceView: abas Fluxo de Caixa, Títulos (Pagar / Receber) e Política de Contribuição;
- SalesView: abas Vendas da Cooperativa e Mediação & Particulares (privadas ocultas por padrão);
- MembersView + MemberAccountDialog: Conta Operacional Individual reconciliada ao centavo;
- RBAC (CONSULTA em modo somente leitura);
- Ausência de percentual padrão obrigatório (D07) e isolamento de estoque/caixa em mediação/particular.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import (
    CommercialModality,
    ContributionPolicyState,
    TitleOriginType,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.commercial_operations_panel import CommercialOperationDialog
from coopera.presentation.views.contribution_panel import ContributionPolicyDialog
from coopera.presentation.views.titles_panel import SettleTitleDialog, TitleDialog
from tests.open_tabs import open_every_tab


def _ensure_qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _admin_user() -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username="admin_ui_i2",
        full_name="Administrador I2",
        role=UserRole.ADMINISTRADOR,
    )


def _consulta_user() -> UserDTO:
    return UserDTO(
        id=str(uuid4()),
        username="consulta_ui_i2",
        full_name="Conselho Fiscal",
        role=UserRole.CONSULTA,
    )


def test_i2_desktop_ui_end_to_end_and_privacy(db_session, tmp_path: Path, monkeypatch):
    """Valida todas as telas desktop do Bloco I2 integradas na MainWindow em 980x620."""
    def _fail_msgbox(parent, title, text, *args, **kwargs):
        raise AssertionError(f"QMessageBox inesperado: {title} — {text}")

    monkeypatch.setattr(QMessageBox, "warning", _fail_msgbox)
    monkeypatch.setattr(QMessageBox, "critical", _fail_msgbox)
    app = _ensure_qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_admin_user())

    # 1. Cadastros base (cooperado + produto + recebimento em custódia)
    member = svcs.member_service.create_member(
        MemberCreateDTO(
            name="Maria da Silva",
            cpf="52998224725",
            community="Comunidade Rio Claro",
            admission_date=date(2026, 1, 10),
        )
    )
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Castanha-do-Brasil", default_unit="kg", category="Extrativismo")
    )
    origin = svcs.receiving_service.create_origin(member.id, "Lote Comunidade Rio Claro")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date.today(),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("100.000"),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal("100.000"),
            reason="",
        )
    )

    window = MainWindow(services=svcs)
    window.resize(980, 620)
    window.set_authenticated_operator(_admin_user())
    window.show()
    app.processEvents()

    # 2. FinanceView -> Aba Títulos (emissão + baixa parcial via diálogos)
    window.sidebar.buttons["finance"].click()
    app.processEvents()
    assert window.view_finance.tabs is not None
    finance_tabs = [window.view_finance.tabs.tabText(i) for i in range(window.view_finance.tabs.count())]
    assert finance_tabs == ["Fluxo de Caixa", "Títulos", "Contribuição", "Conciliação"]
    assert window.view_finance.titles_panel is not None
    assert window.view_finance.contribution_panel is not None

    # Verifica estado inicial sem política de contribuição (UNCONFIGURED, nunca 15%)
    window.view_finance.tabs.setCurrentIndex(2)
    app.processEvents()
    assert "Não configurada" in window.view_finance.contribution_panel.lbl_vigente_title.text()

    # Cria política livre (4,00%) via ContributionPolicyDialog
    pol_dlg = ContributionPolicyDialog(svcs.contribution_service, parent=window)
    assert pol_dlg.rate_input.text() == ""  # Sem valor padrão 15%
    pol_dlg.name_input.setText("Assembleia 2026")
    pol_dlg.rate_input.setText("4,00")
    pol_dlg.doc_input.setText("Ata AGO 01/2026")
    pol_dlg._on_save()
    assert pol_dlg.created_policy is not None
    assert pol_dlg.created_policy.rate_percent == Decimal("4.00")

    window.view_finance.contribution_panel.refresh()
    app.processEvents()
    assert "4,00%" in window.view_finance.contribution_panel.lbl_vigente_title.text()
    assert window.view_finance.contribution_panel.policies_table.rowCount() == 1

    # Emite título a pagar ao cooperado via TitleDialog
    window.view_finance.tabs.setCurrentIndex(1)
    app.processEvents()
    title_dlg = TitleDialog(svcs.title_service, [member], parent=window)
    idx_pay = title_dlg.type_combo.findData(TitleType.PAYABLE)
    title_dlg.type_combo.setCurrentIndex(idx_pay)
    title_dlg.desc_input.setText("Acerto entrega castanha")
    title_dlg.amount_input.setText("500,00")
    idx_m = title_dlg.member_combo.findData(member.id)
    title_dlg.member_combo.setCurrentIndex(idx_m)
    title_dlg._on_save()
    assert len(title_dlg.created_titles) == 1
    created_title = title_dlg.created_titles[0]

    # Com dinheiro em caixa, a baixa parcial de R$ 200,00 não pergunta nada
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(date.today(), "Saldo inicial", "200.00", TransactionType.ENTRADA))
    settle_dlg = SettleTitleDialog(svcs.title_service, created_title, parent=window)
    settle_dlg.amount_input.setText("200,00")
    settle_dlg._on_confirm()

    window.view_finance.titles_panel.refresh()
    app.processEvents()
    assert window.view_finance.titles_panel.table.rowCount() == 1
    assert "Maria da Silva" in window.view_finance.titles_panel.table.item(0, 3).text()
    assert "300,00" in window.view_finance.titles_panel.table.item(0, 6).text()

    # 3. SalesView -> Aba Mediação & Particulares
    window.sidebar.buttons["sales"].click()
    app.processEvents()
    assert window.view_sales.tabs is not None
    sales_tabs = [window.view_sales.tabs.tabText(i) for i in range(window.view_sales.tabs.count())]
    assert sales_tabs == ["Vendas da Cooperativa", "Mediação e Particulares", "Contratos && Oferta"]
    assert window.view_sales.commercial_panel is not None
    window.view_sales.tabs.setCurrentIndex(1)
    app.processEvents()

    # Registra Mediação Direta (com apuração de contribuição 4% sobre R$ 1.000 = R$ 40,00)
    comm_dlg = CommercialOperationDialog(
        svcs.commercial_operation_service,
        [member],
        [product],
        [],
        contribution_service=svcs.contribution_service,
        parent=window,
    )
    comm_dlg.buyer_combo.setEditText("Empório Verde")
    comm_dlg.product_combo.setEditText("Castanha-do-Brasil")
    comm_dlg.qty_input.setText("50,000")
    comm_dlg.gross_input.setText("1000,00")
    comm_dlg.assess_check.setChecked(True)
    comm_dlg._on_save()
    assert comm_dlg.created_operation is not None

    # Registra Venda Particular (privada)
    priv_dlg = CommercialOperationDialog(
        svcs.commercial_operation_service,
        [member],
        [product],
        [],
        contribution_service=svcs.contribution_service,
        parent=window,
    )
    idx_priv = priv_dlg.modality_combo.findData(CommercialModality.PRIVATE_MEMBER)
    priv_dlg.modality_combo.setCurrentIndex(idx_priv)
    assert priv_dlg.assess_check.isChecked() is False
    priv_dlg.buyer_combo.setEditText("Feira Local")
    priv_dlg.product_combo.setEditText("Castanha-do-Brasil")
    priv_dlg.qty_input.setText("10,000")
    priv_dlg.gross_input.setText("200,00")
    priv_dlg._on_save()
    assert priv_dlg.created_operation is not None

    # Venda particular deve estar oculta por padrão
    panel = window.view_sales.commercial_panel
    panel.refresh()
    app.processEvents()
    assert panel.include_private_check.isChecked() is False
    assert panel.table.rowCount() == 1
    assert "Maria da Silva" in panel.table.item(0, 2).text()

    # Ao marcar o checkbox, ambas aparecem
    panel.include_private_check.setChecked(True)
    app.processEvents()
    assert panel.table.rowCount() == 2

    # 4. MembersView -> Conta Operacional Individual
    window.sidebar.buttons["members"].click()
    app.processEvents()
    assert window.view_members.btn_member_account.isVisible()
    window.view_members.table.selectRow(0)
    app.processEvents()
    assert window.view_members.btn_member_account.isEnabled()

    acc_dlg = MemberAccountDialog(svcs.member_account_service, member, parent=window)
    app.processEvents()
    assert acc_dlg.statement is not None
    assert acc_dlg.statement.total_payable_open == Decimal("300.00")
    assert acc_dlg.statement.total_contributions_assessed == Decimal("40.00")
    assert acc_dlg.titles_table.rowCount() == 1
    assert acc_dlg.contrib_table.rowCount() == 1
    assert acc_dlg.ops_table.rowCount() == 1  # privada oculta por padrão
    assert acc_dlg.custody_table.rowCount() == 1

    # Ao marcar incluir particulares na conta individual, exibe as 2 operações
    acc_dlg.include_private_check.setChecked(True)
    app.processEvents()
    assert acc_dlg.ops_table.rowCount() == 2

    acc_dlg.close()
    window.close()


def test_i2_desktop_ui_rbac_readonly_consulta(db_session, monkeypatch):
    """Operador CONSULTA vê telas I2 em modo somente leitura sem botões de escrita habilitados."""
    def _fail_msgbox(parent, title, text, *args, **kwargs):
        raise AssertionError(f"QMessageBox inesperado: {title} — {text}")

    monkeypatch.setattr(QMessageBox, "warning", _fail_msgbox)
    monkeypatch.setattr(QMessageBox, "critical", _fail_msgbox)
    app = _ensure_qapp()
    svcs = build_application_services()

    # Cria cooperado e título como admin
    SessionContext.set_current_user(_admin_user())
    member = svcs.member_service.create_member(
        MemberCreateDTO(
            name="João Produtor",
            cpf="11144477735",
            community="Vila Nova",
            admission_date=date(2026, 2, 1),
        )
    )
    svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE,
            issue_date=date.today(),
            first_due_date=date.today(),
            total_amount=Decimal("120.00"),
            origin_type=TitleOriginType.MANUAL,
            description="Taxa associativa",
            member_id=member.id,
        )
    )

    # Troca para CONSULTA
    window = MainWindow(services=svcs)
    window.set_authenticated_operator(_consulta_user())
    app.processEvents()

    window.sidebar.buttons["finance"].click()
    app.processEvents()
    assert window.view_finance.titles_panel is not None
    open_every_tab(window.view_finance)
    assert window.view_finance.titles_panel.btn_new_title.isEnabled() is False
    assert window.view_finance.titles_panel.btn_settle.isEnabled() is False
    assert window.view_finance.contribution_panel is not None
    assert window.view_finance.contribution_panel.btn_new_policy.isEnabled() is False
    assert window.view_finance.contribution_panel.btn_close_policy.isEnabled() is False

    window.sidebar.buttons["sales"].click()
    app.processEvents()
    assert window.view_sales.commercial_panel is not None
    open_every_tab(window.view_sales)
    assert window.view_sales.commercial_panel.btn_new_op.isEnabled() is False

    # CONSULTA ainda pode consultar Conta Individual (leitura)
    window.sidebar.buttons["members"].click()
    app.processEvents()
    window.view_members.table.selectRow(0)
    app.processEvents()
    assert window.view_members.btn_member_account.isEnabled() is True

    # Verifica que política isenta (0,00%) é distinta de não configurada
    SessionContext.set_current_user(_admin_user())
    pol_dlg = ContributionPolicyDialog(svcs.contribution_service, parent=window)
    pol_dlg.name_input.setText("Isenção Deliberada")
    pol_dlg.exempt_check.setChecked(True)
    pol_dlg.from_date.setDate(QDate(2026, 1, 1))
    pol_dlg._on_save()
    state, pol = svcs.contribution_service.resolve_policy(CommercialModality.MEDIATED_DIRECT, date.today())
    assert state == ContributionPolicyState.EXEMPT_ZERO
    assert pol is not None and pol.rate_percent == Decimal("0.00")

    window.close()
