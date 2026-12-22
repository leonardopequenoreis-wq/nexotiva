# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de regressão do Inc 202 — Polimento visual P2 (VP-01 a VP-05)."""

from __future__ import annotations

import calendar
from datetime import date

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import RestoreResultDTO, UserCreateDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import UserRole
from coopera.presentation.dialogs.force_change_password_dialog import ForceChangePasswordDialog
from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.theme import get_application_stylesheet
from coopera.presentation.styles.tokens import ACTIVE_THEME
from coopera.presentation.views.bank_reconciliation_panel import BankReconciliationPanel
from coopera.presentation.views.dashboard_view import DashboardView
from coopera.presentation.views.products_view import ProductsView
from coopera.presentation.views.reports_view import ReportsView
from coopera.presentation.views.stock_reservations_panel import StockReservationsPanel
from coopera.presentation.views.titles_panel import TitlesPanel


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


def test_vp01_modal_titles_do_not_duplicate_brand_name(qapp, user_service, auth_service):
    """VP-01: diálogos modais não repetem o nome da marca no windowTitle (Qt já acrescenta o app name)."""
    admin = _make_user(user_service, "admin.vp01", "Carlos Almeida", UserRole.ADMINISTRADOR)

    d_setup = InitialSetupDialog(user_service)
    d_login = LoginDialog(auth_service)
    d_pwd = ForceChangePasswordDialog(admin.username, auth_service)
    try:
        for dlg in (d_setup, d_login, d_pwd):
            assert "nexotiva" not in dlg.windowTitle().lower(), (
                f"Título duplicado com nome da marca: {dlg.windowTitle()!r}"
            )
    finally:
        for dlg in (d_setup, d_login, d_pwd):
            dlg.close()
            dlg.deleteLater()
        QApplication.processEvents()


def test_vp02_dashboard_empty_state_has_stretch_pinned_below_header(qapp, dashboard_service):
    """VP-02: cards EmptyState no Dashboard ocupam stretch=1 para colar o título da seção no topo."""
    dash = DashboardView(dashboard_service)
    try:
        tx_layout = dash.tx_section.layout()
        idx_tx_empty = tx_layout.indexOf(dash.tx_empty_state)
        assert idx_tx_empty >= 0
        assert tx_layout.stretch(idx_tx_empty) >= 1

        mem_parent_layout = dash.mem_empty_state.parentWidget()
        assert mem_parent_layout is not None
        # Localiza o QVBoxLayout contendo mem_empty_state
        found_stretch = 0
        for child_layout in dash.findChildren(type(tx_layout)):
            idx = child_layout.indexOf(dash.mem_empty_state)
            if idx >= 0:
                found_stretch = child_layout.stretch(idx)
                break
        assert found_stretch >= 1
    finally:
        dash.close()
        dash.deleteLater()
        QApplication.processEvents()


def test_vp03_four_empty_subpanels_show_contextual_empty_state(qapp, user_service):
    """VP-03: Produtos, Reservas, Títulos e Conciliação exibem EmptyState contextual por permissão."""
    admin = _make_user(user_service, "admin.vp03", "Carlos Almeida", UserRole.ADMINISTRADOR)
    consulta = _make_user(user_service, "cons.vp03", "Francisco Silva", UserRole.CONSULTA)
    svcs = build_application_services()

    with SessionContext.scope_user(admin):
        panels = [
            ProductsView(svcs.product_service),
            StockReservationsPanel(svcs.stock_reservation_service, svcs.product_service, svcs.buyer_service),
            TitlesPanel(svcs.title_service, svcs.member_service),
            BankReconciliationPanel(svcs.bank_reconciliation_service),
        ]
        try:
            for panel in panels:
                panel.refresh()
                assert hasattr(panel, "empty_state"), f"{type(panel).__name__} precisa de empty_state"
                assert not panel.empty_state.isHidden()
                assert panel.table.isHidden()
                assert panel.empty_state.action_button is not None
                assert not panel.empty_state.action_button.isHidden()

            # Como CONSULTA (somente leitura), botão de escrita fica oculto
            with SessionContext.scope_user(consulta):
                for panel in panels:
                    panel.refresh()
                    assert not panel.empty_state.isHidden()
                    assert (
                        panel.empty_state.action_button is None
                        or panel.empty_state.action_button.isHidden()
                    )
        finally:
            for panel in panels:
                panel.close()
                panel.deleteLater()
            QApplication.processEvents()


def test_vp04_reports_current_month_syncs_visible_date_edits(qapp, report_service, member_service):
    """VP-04: com Mês Atual selecionado, date_start e date_end exibem 01/MM até último dia do mês."""
    today = date.today()
    _, last_day = calendar.monthrange(today.year, today.month)
    expected_start = QDate(today.year, today.month, 1)
    expected_end = QDate(today.year, today.month, last_day)

    view = ReportsView(report_service=report_service, member_service=member_service)
    try:
        assert view.radio_current_month.isChecked()
        assert view.date_start.date() == expected_start
        assert view.date_end.date() == expected_end

        # Troca para Personalizado, altera datas e volta para Mês Atual -> resincroniza
        view.radio_custom.setChecked(True)
        view.date_start.setDate(QDate(2025, 1, 10))
        view.date_end.setDate(QDate(2025, 1, 20))
        view.radio_current_month.setChecked(True)
        assert view.date_start.date() == expected_start
        assert view.date_end.date() == expected_end
    finally:
        view.close()
        view.deleteLater()
        QApplication.processEvents()


def test_vp05_single_restore_notice_and_harmonized_disabled_primary_button(
    qapp, user_service, monkeypatch
):
    """VP-05: restauração exibe 1 único aviso antes do login; primaryBtn:disabled usa bg_main."""
    c = ACTIVE_THEME.colors
    qss = get_application_stylesheet()
    primary_disabled_block = qss.split("QPushButton#primaryBtn:disabled")[1].split("}")[0]
    assert c.bg_main in primary_disabled_block

    admin = _make_user(user_service, "admin.vp05", "Carlos Almeida", UserRole.ADMINISTRADOR)
    infos: list[tuple[str, str]] = []
    reauth_calls: list[int] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, title, text, *_a, **_k: infos.append((title, text)) or QMessageBox.StandardButton.Ok),
    )

    win = MainWindow()
    try:
        win.set_authenticated_operator(admin)
        monkeypatch.setattr(win, "_reauthenticate_once", lambda: reauth_calls.append(1))
        fake_result = RestoreResultDTO(
            success=True,
            message="Base restaurada com sucesso.",
            safety_snapshot_path="C:/tmp/safety.coopera-backup",
            backup_date="16/12/2026 09:00:00",
            restored_at_local="16/12/2026 09:00:05",
        )
        win.view_backup._on_restore_success(fake_result)
        QApplication.processEvents()
        assert len(infos) == 1, f"Esperado 1 aviso consolidado pós-restauração, obtidos {len(infos)}: {infos}"
        assert "Restauração Concluída" in infos[0][0]
        assert "login" in infos[0][1].lower()
        assert len(reauth_calls) == 1
    finally:
        win.close()
        win.deleteLater()
        QApplication.processEvents()
