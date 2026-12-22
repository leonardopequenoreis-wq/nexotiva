# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressões da auditoria de interface em Qt offscreen."""

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from coopera.application.dtos import BuyerCreateDTO, ProductCreateDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import BuyerType, Permission, UserRole
from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.dialogs.sale_dialog import SaleDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.theme import get_application_stylesheet
from coopera.presentation.views.products_view import ProductsView


@pytest.fixture
def window(test_engine):
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(get_application_stylesheet())
    widget = MainWindow()
    widget.resize(1366, 768)
    widget.show()
    yield widget
    widget.close()


def test_product_catalog_loads_on_open(window, monkeypatch):
    product = window.product_service.create_product(ProductCreateDTO(name="Açaí congelado"))

    def inspect_catalog(dialog):
        view = dialog.findChild(ProductsView)
        assert any(row.id == product.id for row in view.current_products)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", inspect_catalog)
    window.view_production.open_products_catalog_modal()


@pytest.mark.parametrize("role", list(UserRole))
def test_write_actions_follow_operator_permissions(window, role):
    user = UserDTO(id="ui-role", username="operador", full_name="Operador", role=role)
    admin = SessionContext.get_current_user()
    window.set_authenticated_operator(admin)
    window.set_authenticated_operator(user)
    actions = {
        "dashboard": [
            (window.view_dashboard.btn_quick_member, Permission.MEMBER_WRITE),
            (window.view_dashboard.btn_quick_tx, Permission.FINANCE_WRITE),
        ],
        "members": [(window.view_members.btn_new, Permission.MEMBER_WRITE)],
        "production": [(window.view_production.btn_new, Permission.PRODUCTION_WRITE)],
        "inventory": [(window.view_inventory.btn_new_adjustment, Permission.INVENTORY_WRITE)],
        "finance": [(window.view_finance.btn_new_tx, Permission.FINANCE_WRITE)],
        "sales": [
            (window.view_sales.btn_new_sale, Permission.SALES_WRITE),
            (window.view_sales.btn_buyers, Permission.SALES_WRITE),
        ],
        "costs": [(window.view_costs.btn_new, Permission.COSTS_WRITE)],
    }
    for key, buttons in actions.items():
        nav = window.sidebar.buttons[key]
        if nav.isHidden():
            continue
        nav.click()
        for button, permission in buttons:
            assert (button.isVisible() and button.isEnabled()) == SessionContext.has_permission(permission)


@pytest.mark.parametrize("size", [(1366, 768), (1920, 1080)])
def test_sync_keeps_room_to_read_conflicts_and_pending_rows(window, size):
    window.resize(*size)
    window.sidebar.buttons["sync"].click()
    QApplication.processEvents()
    view = window.view_sync
    assert view.table_conflicts.viewport().height() >= 2 * view.table_conflicts.verticalHeader().defaultSectionSize()
    assert view.table_pending.viewport().height() >= 2 * view.table_pending.verticalHeader().defaultSectionSize()
    assert view.txt_local_payload.viewport().height() >= 4 * view.txt_local_payload.fontMetrics().lineSpacing()


def test_return_to_admin_reenables_write_action(window):
    admin = SessionContext.get_current_user()
    reader = UserDTO(id="ui-reader", username="consulta", full_name="Consulta", role=UserRole.CONSULTA)
    window.set_authenticated_operator(reader)
    window.sidebar.buttons["members"].click()
    assert not window.view_members.btn_new.isEnabled()

    window.set_authenticated_operator(admin)
    window.sidebar.buttons["members"].click()
    assert window.view_members.btn_new.isEnabled()

def test_sale_dialog_keeps_multiple_items_readable(window):
    buyer = window.buyer_service.create_buyer(BuyerCreateDTO("Mercado da comunidade", BuyerType.MERCADO))
    products = [
        window.product_service.create_product(ProductCreateDTO(name))
        for name in ("Óleo de andiroba prensado a frio", "Castanha-do-brasil beneficiada")
    ]
    dialog = SaleDialog([buyer], products, parent=window)
    dialog.show()
    for index in range(len(products)):
        dialog.prod_combo.setCurrentIndex(index)
        dialog.qty_input.setText("2")
        dialog.price_input.setText("15,50")
        dialog.add_item_btn.click()
    QApplication.processEvents()

    assert dialog.table.rowCount() == 2
    assert dialog.table.viewport().height() >= 2 * dialog.table.verticalHeader().defaultSectionSize()
    assert dialog.prod_combo.width() >= dialog.prod_combo.sizeHint().width()
    assert dialog.height() < 768
    dialog.close()

@pytest.mark.parametrize("origin_verified", [False, True])
def test_restore_confirmation_requires_phrase_and_origin_authorization(window, origin_verified):
    dialog = ConfirmRestoreDialog({}, "fixture.coopera-backup", origin_verified=origin_verified, parent=window)
    assert not dialog.btn_restore.isEnabled()
    dialog.input_confirm.setText("restaura")
    assert not dialog.btn_restore.isEnabled()
    # Inc 196 (Decisão 1): aceita RESTAURAR sem distinção de caixa e ignorando espaços nas pontas
    dialog.input_confirm.setText("restaurar")
    assert dialog.btn_restore.isEnabled() is origin_verified
    dialog.input_confirm.setText("RESTAURAR")
    assert dialog.btn_restore.isEnabled() is origin_verified
    if not origin_verified:
        assert not dialog.allow_unverified_origin
        dialog.chk_allow_unverified.setChecked(True)
        assert not dialog.btn_restore.isEnabled()  # S03 (Inc 155): falta a senha
        dialog.input_password.setText("senha-do-operador")
        assert dialog.btn_restore.isEnabled()
        assert dialog.allow_unverified_origin
        dialog.chk_allow_unverified.setChecked(False)
        assert not dialog.btn_restore.isEnabled()


def test_login_error_clears_password_and_allows_retry(window, monkeypatch):
    service = window.auth_service
    password = "SenhaSintetica!2026"
    service.bootstrap_first_admin(username="ensaio", full_name="Operador de ensaio", password=password)
    SessionContext.clear()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:3]))
    dialog = LoginDialog(service, parent=window)
    dialog.input_username.setText("ensaio")
    dialog.input_password.setText("incorreta")
    dialog._handle_login()
    assert len(warnings) == 1
    assert warnings[0][0] == "Falha no Acesso"
    assert dialog.input_password.text() == ""
    assert dialog.authenticated_user is None
    assert not SessionContext.is_authenticated()

    dialog.input_password.setText(password)
    dialog._handle_login()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.authenticated_user.username == "ensaio"


def test_login_uses_new_session_after_required_password_change(window, monkeypatch):
    from coopera.presentation.dialogs.force_change_password_dialog import ForceChangePasswordDialog

    service = window.auth_service
    admin = service.bootstrap_first_admin(
        username="admin.troca",
        full_name="Administrador de ensaio",
        password="senha-original-12345",
    )
    temporary_password = "senha-temporaria-12345"
    window.user_service.reset_password(admin.id, temporary_password)
    SessionContext.clear()

    def submit_password_change(dialog):
        dialog.input_old.setText(temporary_password)
        dialog.input_new.setText("nova-senha-definitiva-12345")
        dialog.input_confirm.setText("nova-senha-definitiva-12345")
        dialog._handle_submit()
        return dialog.result()

    monkeypatch.setattr(ForceChangePasswordDialog, "exec", submit_password_change)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    dialog = LoginDialog(service, parent=window)
    dialog.input_username.setText(admin.username)
    dialog.input_password.setText(temporary_password)
    dialog._handle_login()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert not dialog.authenticated_user.must_change_password
    window.set_authenticated_operator(dialog.authenticated_user)
    assert SessionContext.has_permission(Permission.USER_MANAGE)


@pytest.mark.parametrize("size", [(1366, 768), (1920, 1080)])
def test_all_main_views_render_cleanly_at_target_resolutions(window, size):
    """Auditoria de UI/UX: todas as telas principais abrem sem erro nem colapso visual."""
    from PySide6.QtWidgets import QPushButton

    window.resize(*size)
    QApplication.processEvents()
    visited = 0
    for nav_btn in window.sidebar.buttons.values():
        if nav_btn.isHidden():
            continue
        nav_btn.click()
        QApplication.processEvents()
        current_page = window.stack.currentWidget()
        assert current_page is not None
        assert current_page.width() >= 600
        assert current_page.height() >= 400
        for btn in current_page.findChildren(QPushButton):
            if btn.isVisible():
                assert btn.width() > 0 and btn.height() > 0
        visited += 1
    assert visited >= 10


def test_cooperative_settings_and_initial_setup_dialogs_fit_1366x768(window):
    """Auditoria de UI/UX: diálogos institucionais e de configuração inicial cabem em 1366x768."""
    from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog
    from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog

    coop_dlg = CooperativeSettingsDialog(window.cooperative_service, parent=window)
    coop_dlg.show()
    QApplication.processEvents()
    assert 0 < coop_dlg.width() <= 1366
    assert 0 < coop_dlg.height() <= 768
    coop_dlg.close()

    setup_dlg = InitialSetupDialog(window.auth_service, parent=window)
    setup_dlg.show()
    QApplication.processEvents()
    assert 0 < setup_dlg.width() <= 1366
    assert 0 < setup_dlg.height() <= 768
    setup_dlg.close()
