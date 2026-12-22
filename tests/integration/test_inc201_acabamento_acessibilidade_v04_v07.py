# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de regressão do Inc 201 — Acabamento, acessibilidade e experiência do operador (V-04 a V-07)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import AuditLogDTO, BackupMetadataDTO, MemberCreateDTO, UserCreateDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.presentation.dialogs.audit_details_dialog import (
    AuditDetailsDialog,
    format_audit_details_ptbr,
    format_audit_details_summary,
)
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.audit_view import AuditLogView
from coopera.presentation.views.backup_view import BackupView
from coopera.presentation.views.commercial_operations_panel import CommercialOperationsPanel
from coopera.presentation.views.dashboard_view import DashboardView
from coopera.presentation.views.production_view import ProductionView
from coopera.presentation.views.reports_view import ReportsView
from coopera.presentation.views.stock_reservations_panel import StockReservationsPanel


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _make_user(user_service, username: str, full_name: str, role: UserRole):
    return user_service.create_user(
        UserCreateDTO(
            username=username,
            full_name=full_name,
            password="SenhaForte#2026",
            role=role,
            must_change_password=False,
        )
    )


def test_v04_default_export_dir_uses_documents_with_safe_fallback(
    qapp,
    user_service,
    report_service,
    member_service,
    product_service,
    audit_service,
    tmp_path,
    monkeypatch,
):
    """V-04: exportações sugerem pasta Documentos configurada no Windows, com fallback seguro."""
    from coopera.presentation.components.export_paths import (
        default_export_path,
        get_default_export_dir,
    )

    docs_dir = tmp_path / "DocumentosTeste"
    docs_dir.mkdir()
    monkeypatch.setattr(
        QStandardPaths,
        "writableLocation",
        staticmethod(
            lambda loc: str(docs_dir)
            if loc == QStandardPaths.StandardLocation.DocumentsLocation
            else str(tmp_path)
        ),
    )

    assert get_default_export_dir() == docs_dir
    suggested_pdf = default_export_path("Financeiro_2026-12.pdf")
    assert Path(suggested_pdf) == docs_dir / "Financeiro_2026-12.pdf"

    # Fallback seguro quando Documentos não existe / indisponível
    missing_dir = tmp_path / "PastaInexistente_XYZ"
    monkeypatch.setattr(
        QStandardPaths,
        "writableLocation",
        staticmethod(
            lambda loc: str(missing_dir)
            if loc == QStandardPaths.StandardLocation.DocumentsLocation
            else str(tmp_path)
        ),
    )
    fallback_dir = get_default_export_dir()
    assert fallback_dir.exists() and fallback_dir.is_dir()

    # Integração com ReportsView e AuditLogView usando Documentos
    monkeypatch.setattr(
        QStandardPaths,
        "writableLocation",
        staticmethod(
            lambda loc: str(docs_dir)
            if loc == QStandardPaths.StandardLocation.DocumentsLocation
            else str(tmp_path)
        ),
    )
    admin = _make_user(user_service, "admin.v04", "Carlos Almeida", UserRole.ADMINISTRADOR)
    captured: list[str] = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda _p, _t, path, *_a, **_k: captured.append(path) or ("", "")),
    )

    with SessionContext.scope_user(admin):
        reports = ReportsView(
            report_service=report_service,
            member_service=member_service,
        )
        reports.refresh()
        reports._generate_financial_pdf()
        reports._export_financial_xlsx()

        audit_view = AuditLogView(audit_service=audit_service)
        audit_view.refresh()
        audit_view._export_csv()

    assert len(captured) >= 3
    for path_str in captured:
        p = Path(path_str)
        assert p.parent == docs_dir, f"Destino inicial não apontou para Documentos: {path_str}"
        assert p.name.endswith((".pdf", ".xlsx", ".csv"))


def test_v05_backup_restore_action_is_accessible_keyboard_and_preserves_security(
    qapp,
    user_service,
    backup_service,
    restore_coordinator,
    tmp_path,
    monkeypatch,
):
    """V-05: ação Restaurar exposta como botão acessível fora do cellWidget, operável por teclado."""
    admin = _make_user(user_service, "admin.v05", "Carlos Almeida", UserRole.ADMINISTRADOR)
    gestor = _make_user(user_service, "gestor.v05", "Maria Oliveira", UserRole.GESTOR)

    fake_bkp_file = tmp_path / "coopera_backup_20261215.coopera-backup"
    fake_bkp_file.write_bytes(b"fake")
    fake_meta = BackupMetadataDTO(
        file_name=fake_bkp_file.name,
        file_path=str(fake_bkp_file),
        file_size_bytes=41676,
        created_at_utc="2026-12-15T12:00:00Z",
        created_at_local="15/12/2026 09:00:00",
        app_version="0.9.4",
        schema_version="020",
        backup_format_version=2,
        cooperative_name="Cooperativa Teste",
        sha256_hash="0" * 64,
        members_count=2,
        productions_count=1,
        sales_count=0,
        transactions_count=0,
        costs_count=0,
    )

    monkeypatch.setattr(backup_service, "list_available_backups", lambda: [fake_meta])

    with SessionContext.scope_user(admin):
        view = BackupView(backup_service, restore_coordinator)
        view.refresh()

        assert hasattr(view, "btn_restore_selected"), "BackupView precisa de botão acessível dedicado para restaurar"
        btn = view.btn_restore_selected
        assert isinstance(btn, QPushButton)
        assert "restaurar" in btn.accessibleName().lower()

        # Sem seleção -> desabilitado com explicação clara
        view.table.clearSelection()
        QApplication.processEvents()
        assert not btn.isEnabled()
        assert "selecione" in btn.toolTip().lower()

        # Com linha selecionada -> habilitado e aciona exatamente _prompt_and_restore
        called_paths: list[Path] = []
        monkeypatch.setattr(view, "_prompt_and_restore", lambda p: called_paths.append(p))
        view.table.selectRow(0)
        QApplication.processEvents()
        assert btn.isEnabled()
        btn.click()
        assert called_paths == [fake_bkp_file]

    # Perfil sem BACKUP_RESTORE mantém o botão bloqueado
    with SessionContext.scope_user(gestor):
        view.refresh()
        assert not view.btn_restore_selected.isEnabled()


def test_v06_initial_focus_not_on_logout_and_dashboard_empty_states_by_permission(
    qapp,
    user_service,
    member_service,
    dashboard_service,
):
    """V-06: foco inicial não cai em Sair; tabelas vazias do Dashboard exibem estado vazio contextual."""
    admin = _make_user(user_service, "admin.v06", "Carlos Almeida", UserRole.ADMINISTRADOR)
    consulta = _make_user(user_service, "cons.v06", "Francisco Silva", UserRole.CONSULTA)
    tecnico = _make_user(user_service, "tec.v06", "Ana Conceição", UserRole.TECNICO)

    win = MainWindow()
    win.show()
    QApplication.processEvents()

    try:
        # 1. Admin no Painel Inicial -> foco não está em Sair, e estados vazios mostram ação de escrita
        win.set_authenticated_operator(admin)
        QApplication.processEvents()
        assert win.focusWidget() is not win.sidebar.btn_logout, "Foco inicial não deve cair em Sair"
        assert hasattr(win.view_dashboard, "tx_empty_state")
        assert hasattr(win.view_dashboard, "mem_empty_state")
        assert not win.view_dashboard.tx_empty_state.isHidden()
        assert not win.view_dashboard.mem_empty_state.isHidden()
        assert win.view_dashboard.tx_table.isHidden()
        assert win.view_dashboard.mem_table.isHidden()
        assert win.view_dashboard.tx_empty_state.action_button is not None
        assert not win.view_dashboard.tx_empty_state.action_button.isHidden()
        assert win.view_dashboard.mem_empty_state.action_button is not None
        assert not win.view_dashboard.mem_empty_state.action_button.isHidden()

        # 2. Consulta no Painel Inicial -> foco não está em Sair, estados vazios SEM botão de escrita
        win.set_authenticated_operator(consulta)
        QApplication.processEvents()
        assert win.focusWidget() is not win.sidebar.btn_logout
        assert not win.view_dashboard.tx_empty_state.isHidden()
        assert not win.view_dashboard.mem_empty_state.isHidden()
        assert (
            win.view_dashboard.tx_empty_state.action_button is None
            or win.view_dashboard.tx_empty_state.action_button.isHidden()
        )
        assert (
            win.view_dashboard.mem_empty_state.action_button is None
            or win.view_dashboard.mem_empty_state.action_button.isHidden()
        )

        # 3. Técnico em Produção -> foco não está em Sair
        win.set_authenticated_operator(tecnico)
        QApplication.processEvents()
        assert win.focusWidget() is not win.sidebar.btn_logout

        # 4. Quando há cooperado cadastrado, tabela aparece e estado vazio some
        with SessionContext.scope_user(admin):
            member_service.create_member(MemberCreateDTO(name="João Pedro da Silva", community="Vila Nova"))
        dash = DashboardView(dashboard_service)
        with SessionContext.scope_user(admin):
            dash.refresh()
        assert dash.mem_empty_state.isHidden()
        assert not dash.mem_table.isHidden()
    finally:
        win.close()
        win.deleteLater()
        QApplication.processEvents()


def test_v07_audit_labels_ptbr_and_technical_details_preserved(qapp):
    """V-07: campos visíveis da Auditoria em pt-BR, mantendo identificadores originais nos detalhes técnicos."""
    payload = {
        "policy_state": "UNCONFIGURED",
        "applied_rate_percent": "0.00",
        "contribution_status": "CALCULATED",
        "type": "ENTRY_PRODUCTION",
        "previous_payment_status": "PENDENTE",
        "buyer": "Mercado Regional",
        "verdict": "APPROVED",
        "grade_or_class": "Tipo A",
        "moisture_pct": "8.5",
    }
    raw_json = json.dumps(payload, ensure_ascii=False)

    summary = format_audit_details_summary(raw_json, max_chars=400)
    pretty = format_audit_details_ptbr(raw_json)

    for forbidden in (
        "UNCONFIGURED",
        "Applied rate percent",
        "CALCULATED",
        "Previous payment status",
        "Grade or class",
        "Moisture pct",
        "ENTRY_PRODUCTION",
        "APPROVED",
    ):
        assert forbidden not in summary, f"Termo em inglês vazou no resumo: {forbidden} -> {summary}"
        assert forbidden not in pretty, f"Termo em inglês vazou nos detalhes amigáveis: {forbidden} -> {pretty}"

    assert "Não configurada" in pretty
    assert "Percentual aplicado" in pretty
    assert "Entrada direta de produção" in pretty
    assert "Aprovado" in pretty
    assert "Umidade (%)" in pretty

    log = AuditLogDTO(
        id="evt-001",
        timestamp=datetime(2026, 12, 15, 15, 30, tzinfo=UTC),
        user="admin.val",
        user_id="usr-1",
        action=AuditAction.CREATE,
        entity_name="QUALITY_INSPECTION",
        entity_id="qi-001",
        details_json=raw_json,
    )
    dlg = AuditDetailsDialog(log)
    try:
        # Detalhes técnicos preservam as chaves originais
        assert "moisture_pct" in dlg.text_details.toPlainText()
        assert "ENTRY_PRODUCTION" in dlg.text_details.toPlainText()
    finally:
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()


def test_v07_tables_avoid_column_clipping_and_hidden_column_gap(
    qapp,
    user_service,
):
    """V-07: Reservas cabe em 1280x720, Mediação não corta Valor Bruto e Produção do Técnico não deixa vão à direita."""
    admin = _make_user(user_service, "admin.v07", "Carlos Almeida", UserRole.ADMINISTRADOR)
    tecnico = _make_user(user_service, "tec.v07", "Ana Conceição", UserRole.TECNICO)
    svcs = build_application_services()

    with SessionContext.scope_user(admin):
        # 1. Estoque -> Reservas em largura equivalente a 1280x720 @ 125% (~760px de conteúdo)
        res_panel = StockReservationsPanel(
            reservation_service=svcs.stock_reservation_service,
            product_service=svcs.product_service,
            buyer_service=svcs.buyer_service,
        )
        try:
            res_panel.resize(860, 480)
            res_panel.show()
            QApplication.processEvents()
            res_panel.refresh()
            res_panel.empty_state.setVisible(False)
            res_panel.table.setVisible(True)
            QApplication.processEvents()
            col_widths = [res_panel.table.columnWidth(c) for c in range(res_panel.table.columnCount())]
            total_res_w = sum(col_widths)
            assert total_res_w <= res_panel.table.viewport().width() + 2, (
                f"Reservas estourou largura ({total_res_w} > {res_panel.table.viewport().width()}, cols={col_widths})"
            )
        finally:
            res_panel.close()
            res_panel.deleteLater()
            QApplication.processEvents()

        # 2. Mediação e Particulares em largura confortável (~1000px de conteúdo)
        comm_panel = CommercialOperationsPanel(
            commercial_service=svcs.commercial_operation_service,
            member_service=svcs.member_service,
            product_service=svcs.product_service,
            buyer_service=svcs.buyer_service,
            contribution_service=svcs.contribution_service,
        )
        try:
            comm_panel.resize(1060, 520)
            comm_panel.show()
            comm_panel.refresh()
            QApplication.processEvents()
            total_comm_w = sum(comm_panel.table.columnWidth(c) for c in range(comm_panel.table.columnCount()))
            assert total_comm_w <= comm_panel.table.viewport().width() + 2, (
                f"Mediação estourou largura ({total_comm_w} > {comm_panel.table.viewport().width()}), cortando Valor Bruto"
            )
        finally:
            comm_panel.close()
            comm_panel.deleteLater()
            QApplication.processEvents()

    # 3. Produção como Técnico (colunas 5 e 6 ocultas) preenche 100% da largura visível
    with SessionContext.scope_user(tecnico):
        prod_view = ProductionView(
            production_service=svcs.production_service,
            member_service=svcs.member_service,
            product_service=svcs.product_service,
        )
        try:
            prod_view.resize(1000, 520)
            prod_view.show()
            prod_view.refresh()
            QApplication.processEvents()
            assert prod_view.table.isColumnHidden(5)
            assert prod_view.table.isColumnHidden(6)
            visible_w = sum(
                prod_view.table.columnWidth(c)
                for c in range(prod_view.table.columnCount())
                if not prod_view.table.isColumnHidden(c)
            )
            assert visible_w >= prod_view.table.viewport().width() - 4, (
                f"Produção do Técnico deixou espaço vazio à direita: {visible_w} < {prod_view.table.viewport().width()}"
            )
        finally:
            prod_view.close()
            prod_view.deleteLater()
            QApplication.processEvents()
