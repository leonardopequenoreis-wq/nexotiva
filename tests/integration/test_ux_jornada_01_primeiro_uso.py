# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Jornada UX 01 — Primeiro uso e regressões do Inc 188 (perfil, textos e Operadores).

Simula em PySide6 offscreen a jornada completa de uma cooperativa abrindo o Nexotiva
pela primeira vez:
1. Cadastro do primeiro Administrador (InitialSetupDialog) e login (LoginDialog).
2. Configuração institucional e perfil de módulos da cooperativa (CooperativeSettingsDialog).
3. Criação de um operador de cada perfil (ADMINISTRADOR, GESTOR, FINANCEIRO, TECNICO, CONSULTA).
4. Login real de cada perfil com troca obrigatória de senha (ForceChangePasswordDialog) e
   conferência do que cada um vê e não vê na MainWindow.
5. Desvios realistas: campos vazios, login inválido/duplicado, senha curta/repetida,
   cancelamento no meio da troca obrigatória e ações sem permissão.
6. Verificações do Inc 188: J1-01, J1-02 (texto), J1-03, J1-04 e J1-06.
"""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
)

from coopera.application.backup_service import BackupService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BackupHealthDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    UserCreateDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import (
    CannotDeactivateLastAdminError,
    DuplicateEntityError,
    PermissionDeniedError,
    WeakPasswordError,
)
from coopera.domain.value_objects import UserRole
from coopera.presentation.dialogs.confirm_restore_dialog import ConfirmRestoreDialog
from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog
from coopera.presentation.dialogs.force_change_password_dialog import ForceChangePasswordDialog
from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.dialogs.reset_password_dialog import ResetPasswordDialog
from coopera.presentation.dialogs.user_form_dialog import UserFormDialog
from coopera.presentation.main_window import MainWindow
from coopera.presentation.views.users_view import UsersView


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _pwd(tag: str) -> str:
    """Gera senha sintética válida (>=10 caracteres) somente para os testes."""
    return f"castanha {tag} 2026"


@pytest.fixture
def captured_boxes(monkeypatch):
    """Intercepta todos os QMessageBox para inspecionar o texto mostrado à pessoa."""
    boxes: dict[str, list[tuple[str, str]]] = {
        "warning": [],
        "critical": [],
        "information": [],
        "question": [],
    }
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda parent, title, text, *a, **k: (
            boxes["warning"].append((title, text)),
            QMessageBox.StandardButton.Ok,
        )[1],
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text, *a, **k: (
            boxes["critical"].append((title, text)),
            QMessageBox.StandardButton.Ok,
        )[1],
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda parent, title, text, *a, **k: (
            boxes["information"].append((title, text)),
            QMessageBox.StandardButton.Ok,
        )[1],
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda parent, title, text, *a, **k: (
            boxes["question"].append((title, text)),
            QMessageBox.StandardButton.Yes,
        )[1],
    )
    return boxes


def _bootstrap_admin_via_dialog(
    svcs, username: str = "maria.admin", full_name: str = "Maria Francisca"
) -> str:
    """Cria o primeiro Administrador percorrendo o InitialSetupDialog real."""
    SessionContext.clear()
    assert svcs.auth_service.check_system_initialization_status() == "UNINITIALIZED"
    pwd = _pwd("admin-ini")
    dlg = InitialSetupDialog(auth_service=svcs.auth_service)
    dlg.input_full_name.setText(full_name)
    dlg.input_username.setText(username)
    dlg.input_password.setText(pwd)
    dlg.input_confirm.setText(pwd)
    dlg._handle_submit()
    assert dlg.created_admin is not None
    assert dlg.created_admin.username == username
    assert dlg.created_admin.role == UserRole.ADMINISTRADOR
    dlg.close()
    return pwd


def _create_operator_via_form(
    svcs, *, full_name: str, username: str, role: UserRole, temp_pwd: str
) -> None:
    """Cria um operador preenchendo o UserFormDialog real e persistindo via UserService."""
    dlg = UserFormDialog()
    dlg.input_full_name.setText(full_name)
    dlg.input_username.setText(username)
    role_idx = dlg.combo_role.findData(role)
    assert role_idx >= 0
    dlg.combo_role.setCurrentIndex(role_idx)
    dlg.input_password.setText(temp_pwd)
    dlg.input_confirm.setText(temp_pwd)
    assert dlg.check_must_change.isChecked() is True
    dlg._handle_save()
    dto = getattr(dlg, "result_create_dto", None)
    assert dto is not None
    svcs.user_service.create_user(dto)
    dlg.close()


def _login_with_mandatory_change(
    monkeypatch, svcs, *, username: str, temp_pwd: str, new_pwd: str
):
    """Simula login real no LoginDialog com troca compulsória no ForceChangePasswordDialog."""
    SessionContext.clear()
    original_exec = ForceChangePasswordDialog.exec

    def _auto_complete_force_change(self: ForceChangePasswordDialog) -> int:
        self.input_old.setText(temp_pwd)
        self.input_new.setText(new_pwd)
        self.input_confirm.setText(new_pwd)
        self._handle_submit()
        return (
            QDialog.DialogCode.Accepted
            if self.password_changed_successfully
            else QDialog.DialogCode.Rejected
        )

    monkeypatch.setattr(ForceChangePasswordDialog, "exec", _auto_complete_force_change)
    try:
        login = LoginDialog(auth_service=svcs.auth_service)
        login.input_username.setText(username)
        login.input_password.setText(temp_pwd)
        login._handle_login()
        user = login.authenticated_user
        login.close()
        return user
    finally:
        monkeypatch.setattr(ForceChangePasswordDialog, "exec", original_exec)


def _visible_sidebar_keys(window: MainWindow) -> set[str]:
    return {key for key, btn in window.sidebar.buttons.items() if not btn.isHidden()}


# ---------------------------------------------------------------------------
# 1. Caminho feliz completo da Jornada 1 (Primeiro uso)
# ---------------------------------------------------------------------------


def test_jornada_01_caminho_feliz_primeiro_uso_e_cinco_perfis(
    db_session, monkeypatch, captured_boxes
):
    """Percorre o primeiro uso completo: admin inicial, cooperativa, 5 perfis e telas visíveis."""
    app = _qapp()
    svcs = build_application_services()
    admin_pwd = _bootstrap_admin_via_dialog(svcs)
    monkeypatch.setattr(svcs.storage_security_service, "check_data_locations", list)

    SessionContext.clear()
    login_admin = LoginDialog(auth_service=svcs.auth_service)
    login_admin.input_username.setText("maria.admin")
    login_admin.input_password.setText(admin_pwd)
    login_admin._handle_login()
    assert login_admin.authenticated_user is not None
    admin_user = login_admin.authenticated_user
    login_admin.close()

    window = MainWindow(services=svcs)
    window.set_authenticated_operator(admin_user)
    app.processEvents()

    assert window.stack.currentWidget() is window.view_dashboard
    assert not window.header.btn_coop_settings.isHidden()

    # Configura dados institucionais e perfil de módulos da cooperativa
    coop_dlg = CooperativeSettingsDialog(
        svcs.cooperative_service,
        parent=window,
        profile_service=svcs.cooperative_profile_service,
    )
    coop_dlg.input_trade_name.setText("Coop. Agroextrativista Tapajós Vivo")
    coop_dlg.input_legal_name.setText("Cooperativa Agroextrativista Tapajós Vivo Ltda.")
    coop_dlg.input_city.setText("Santarém")
    pa_idx = coop_dlg.combo_state.findData("PA")
    assert pa_idx >= 0
    coop_dlg.combo_state.setCurrentIndex(pa_idx)
    coop_dlg.chk_mod_recon.setChecked(False)
    coop_dlg.chk_mod_quality.setChecked(False)
    coop_dlg._on_save()
    assert coop_dlg.saved_cooperative is not None
    coop_dlg.close()

    window._refresh_header_cooperative_info()
    window._apply_feature_profile()
    assert "Tapajós Vivo" in window.header.coop_label.text()
    assert "Santarém/PA" in window.header.coop_label.text()

    # Vai à tela de Operadores e cria um operador de cada um dos 5 perfis
    window._on_navigate("users")
    assert window.stack.currentWidget() is window.view_users
    assert window.view_users.table.rowCount() == 1

    operators_spec = [
        ("Raimundo Silva", "raimundo.admin", UserRole.ADMINISTRADOR),
        ("Antônia Souza", "antonia.gestor", UserRole.GESTOR),
        ("Carlos Mendes", "carlos.fin", UserRole.FINANCEIRO),
        ("Dona Lúcia Campo", "lucia.tec", UserRole.TECNICO),
        ("João Fiscal", "joao.consulta", UserRole.CONSULTA),
    ]
    for full_name, uname, role in operators_spec:
        _create_operator_via_form(
            svcs,
            full_name=full_name,
            username=uname,
            role=role,
            temp_pwd=_pwd(f"tmp-{uname}"),
        )

    window.view_users.refresh()
    assert window.view_users.table.rowCount() == 6

    expected_nav: dict[UserRole, tuple[str, set[str], bool]] = {
        UserRole.ADMINISTRADOR: (
            "dashboard",
            {
                "dashboard", "members", "production", "receiving", "management", "planning",
                "finance", "sales", "inventory", "costs", "economic", "reports",
                "sync", "backup", "audit", "users",
            },
            True,
        ),
        UserRole.GESTOR: (
            "dashboard",
            {
                "dashboard", "members", "production", "receiving", "management", "planning",
                "finance", "sales", "inventory", "costs", "economic", "reports",
                "sync", "audit",
            },
            False,
        ),
        UserRole.FINANCEIRO: (
            "dashboard",
            {
                "dashboard", "members", "production", "management", "planning",
                "finance", "sales", "inventory", "costs", "economic", "reports",
            },
            False,
        ),
        UserRole.TECNICO: (
            "production",
            {"members", "production", "receiving", "inventory"},
            False,
        ),
        UserRole.CONSULTA: (
            "dashboard",
            {
                "dashboard", "members", "production", "management", "planning",
                "finance", "sales", "inventory", "costs", "economic", "reports", "audit",
            },
            False,
        ),
    }

    for _full_name, uname, role in operators_spec:
        temp_pwd = _pwd(f"tmp-{uname}")
        final_pwd = _pwd(f"def-{uname}")
        logged_user = _login_with_mandatory_change(
            monkeypatch, svcs, username=uname, temp_pwd=temp_pwd, new_pwd=final_pwd
        )
        assert logged_user is not None
        assert logged_user.role == role
        assert logged_user.must_change_password is False

        window.set_authenticated_operator(logged_user)
        app.processEvents()

        initial_key, allowed_keys, can_edit_coop = expected_nav[role]
        assert window.sidebar._active_key == initial_key
        assert _visible_sidebar_keys(window) == allowed_keys
        assert (not window.header.btn_coop_settings.isHidden()) is can_edit_coop

        for key in sorted(allowed_keys):
            window._on_navigate(key)
            app.processEvents()

        if role == UserRole.CONSULTA:
            window._on_navigate("members")
            assert not window.view_members.btn_new.isEnabled()
            window._on_navigate("finance")
            assert not window.view_finance.btn_new_tx.isEnabled()
            window._on_navigate("dashboard")
            assert not window.view_dashboard.btn_quick_member.isEnabled()
            assert not window.view_dashboard.btn_quick_tx.isEnabled()

        if role == UserRole.FINANCEIRO:
            window._on_navigate("members")
            assert not window.view_members.btn_new.isEnabled()
            window._on_navigate("finance")
            assert window.view_finance.btn_new_tx.isEnabled()

    assert captured_boxes["critical"] == []
    window.close()


# ---------------------------------------------------------------------------
# 2. Desvios realistas na Jornada 1
# ---------------------------------------------------------------------------


def test_jornada_01_desvios_realistas(db_session, monkeypatch, captured_boxes):
    """Cobre campos vazios, login inválido/duplicado, senha repetida, cancelamento e RBAC."""
    _qapp()
    svcs = build_application_services()
    SessionContext.clear()

    setup = InitialSetupDialog(auth_service=svcs.auth_service)
    setup._handle_submit()
    assert any("nome completo" in msg.lower() for _, msg in captured_boxes["warning"])

    setup.input_full_name.setText("Maria Francisca")
    setup._handle_submit()
    assert any("nome de usuário" in msg.lower() for _, msg in captured_boxes["warning"])

    setup.input_username.setText("maria.admin")
    setup.input_password.setText("curta123")
    setup.input_confirm.setText("curta123")
    setup._handle_submit()
    assert any("10 caracteres" in msg for _, msg in captured_boxes["warning"])

    setup.input_password.setText(_pwd("ok-1"))
    setup.input_confirm.setText(_pwd("ok-2"))
    setup._handle_submit()
    assert any("não coincide" in msg.lower() for _, msg in captured_boxes["warning"])

    setup.input_username.setText("maria admin")
    setup.input_password.setText(_pwd("ok-1"))
    setup.input_confirm.setText(_pwd("ok-1"))
    setup._handle_submit()
    assert setup.created_admin is None
    assert any("espaços" in msg.lower() for _, msg in captured_boxes["warning"])

    setup.input_username.setText("maria.admin")
    setup._handle_submit()
    assert setup.created_admin is not None
    setup.close()

    svcs.user_service.create_user(
        UserCreateDTO(
            username="joao.consulta",
            full_name="João Fiscal",
            password=_pwd("tmp-joao"),
            role=UserRole.CONSULTA,
            must_change_password=True,
        )
    )

    with pytest.raises(DuplicateEntityError):
        svcs.user_service.create_user(
            UserCreateDTO(
                username="JOAO.CONSULTA",
                full_name="Outro João",
                password=_pwd("tmp-outro"),
                role=UserRole.CONSULTA,
            )
        )

    admin_id = setup.created_admin.id
    with pytest.raises(CannotDeactivateLastAdminError):
        svcs.user_service.deactivate_user(admin_id)

    SessionContext.clear()
    login_bad = LoginDialog(auth_service=svcs.auth_service)
    login_bad.input_username.setText("joao.consulta")
    login_bad.input_password.setText(_pwd("errada"))
    login_bad._handle_login()
    assert login_bad.authenticated_user is None
    assert login_bad.input_password.text() == ""
    assert any("incorretos" in msg.lower() for _, msg in captured_boxes["warning"])
    login_bad.close()

    svcs.auth_service.login("joao.consulta", _pwd("tmp-joao"))
    force_dlg = ForceChangePasswordDialog(username="joao.consulta", auth_service=svcs.auth_service)
    force_dlg.input_old.setText(_pwd("tmp-joao"))
    force_dlg.input_new.setText(_pwd("tmp-joao"))
    force_dlg.input_confirm.setText(_pwd("tmp-joao"))
    force_dlg._handle_submit()
    assert force_dlg.password_changed_successfully is False
    assert any("diferente da atual" in msg.lower() for _, msg in captured_boxes["warning"])

    force_dlg._handle_cancel()
    assert SessionContext.is_authenticated() is False
    force_dlg.close()

    _login_with_mandatory_change(
        monkeypatch,
        svcs,
        username="joao.consulta",
        temp_pwd=_pwd("tmp-joao"),
        new_pwd=_pwd("def-joao"),
    )
    with pytest.raises(PermissionDeniedError):
        svcs.user_service.list_users()
    with pytest.raises(PermissionDeniedError):
        svcs.cooperative_profile_service.save_profile(svcs.cooperative_profile_service.get_profile())

    assert captured_boxes["critical"] == []


# ---------------------------------------------------------------------------
# 3. Verificações do Inc 188 (J1-01, J1-02 texto, J1-03, J1-04 e J1-06)
# ---------------------------------------------------------------------------


def test_inc188_j1_01_perfil_modulos_persiste_em_dois_logins_seguidos(
    db_session, monkeypatch, captured_boxes
):
    """J1-01: dois logins seguidos com módulo desativado continuam ocultando as abas."""
    app = _qapp()
    svcs = build_application_services()
    _bootstrap_admin_via_dialog(svcs)
    monkeypatch.setattr(svcs.storage_security_service, "check_data_locations", list)

    svcs.user_service.create_user(
        UserCreateDTO(
            username="antonia.gestor",
            full_name="Antônia Gestora",
            password=_pwd("gestor-1"),
            role=UserRole.GESTOR,
            must_change_password=False,
        )
    )
    svcs.user_service.create_user(
        UserCreateDTO(
            username="carlos.fin",
            full_name="Carlos Financeiro",
            password=_pwd("fin-1"),
            role=UserRole.FINANCEIRO,
            must_change_password=False,
        )
    )

    coop_dlg = CooperativeSettingsDialog(
        svcs.cooperative_service,
        profile_service=svcs.cooperative_profile_service,
    )
    coop_dlg.chk_mod_recon.setChecked(False)
    coop_dlg.chk_mod_quality.setChecked(False)
    coop_dlg._on_save()
    coop_dlg.close()

    # Dois logins seguidos (inclusive a partir de uma janela nova e com perfis distintos)
    gestor = svcs.auth_service.login("antonia.gestor", _pwd("gestor-1"))
    window = MainWindow(services=svcs)
    window.set_authenticated_operator(gestor)
    app.processEvents()

    recon_idx = window.view_finance.tabs.indexOf(window.view_finance.bank_reconciliation_panel)
    qual_idx = window.view_receiving.tabs.indexOf(window.view_receiving.quality_panel)
    assert recon_idx >= 0 and qual_idx >= 0
    assert not window.view_finance.tabs.isTabVisible(recon_idx)
    assert not window.view_receiving.tabs.isTabVisible(qual_idx)

    fin = svcs.auth_service.login("carlos.fin", _pwd("fin-1"))
    window.set_authenticated_operator(fin)
    app.processEvents()
    assert not window.view_finance.tabs.isTabVisible(recon_idx)
    assert not window.view_receiving.tabs.isTabVisible(qual_idx)

    assert captured_boxes["critical"] == []
    window.close()


def test_inc188_j1_02_textos_configuracao_cooperativa(db_session, captured_boxes):
    """J1-02 (texto): grupo 'Módulos e modelo de catálogo (opcional)' e botão 'Aplicar modelo'."""
    _qapp()
    svcs = build_application_services()
    _bootstrap_admin_via_dialog(svcs)

    dlg = CooperativeSettingsDialog(
        svcs.cooperative_service,
        profile_service=svcs.cooperative_profile_service,
    )
    group_titles = [gb.title() for gb in dlg.findChildren(QGroupBox)]
    apply_text = dlg.btn_apply_template.text()
    all_texts = " | ".join(group_titles + [apply_text])
    dlg.close()

    assert "Módulos e modelo de catálogo (opcional)" in group_titles
    assert apply_text == "Aplicar modelo"
    assert not re.search(r"\b(D04|CND\d+)\b", all_texts)
    assert "opt-in" not in all_texts.lower()


def test_inc188_j1_03_barra_lateral_historico_estoque_e_alerta_backup(
    db_session, monkeypatch, captured_boxes, tmp_path
):
    """J1-03: 'Funciona sem internet', remoção de 'Kardex' na UI/acessibilidade e alerta do Painel."""
    app = _qapp()
    empty_data_dir = tmp_path / "data_sem_backup"
    empty_data_dir.mkdir()
    monkeypatch.setenv("COOPERA_DATA_DIR", str(empty_data_dir))

    svcs = build_application_services()
    _bootstrap_admin_via_dialog(svcs)
    monkeypatch.setattr(svcs.storage_security_service, "check_data_locations", list)

    svcs.member_service.create_member(MemberCreateDTO(name="Produtora Rosa", community="Ramal 1"))

    window = MainWindow(services=svcs)
    window.set_authenticated_operator(SessionContext.get_current_user())
    app.processEvents()

    # 1. Rodapé da barra lateral em português simples
    sidebar_labels = [lbl.text() for lbl in window.sidebar.findChildren(QLabel)]
    assert "Funciona sem internet" in sidebar_labels
    assert all("offline-first" not in txt.lower() for txt in sidebar_labels)

    # 2. Estoque: subtítulo do cabeçalho, aba, rótulo do filtro e nomes de acessibilidade sem "Kardex"
    window._on_navigate("inventory")
    app.processEvents()
    assert window.header.sub_label.text() == "Saldos atuais e histórico de entradas e saídas"

    inv = window.view_inventory
    tab_idx = inv.tabs.indexOf(inv.tab_kardex)
    assert tab_idx >= 0
    assert inv.tabs.tabText(tab_idx) == "Entradas e saídas"

    inv_labels = [lbl.text() for lbl in inv.tab_kardex.findChildren(QLabel)]
    assert "Período do histórico:" in inv_labels
    assert inv.kardex_period_combo.accessibleName() == "Período do histórico"
    assert "kardex" not in inv.table_kardex.accessibleName().lower()
    assert "histórico de entradas e saídas" in inv.table_kardex.accessibleName().lower()

    # 3. Cancelamento de venda não menciona "Kardex" na caixa de confirmação
    window._on_navigate("sales")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda parent, title, text, *a, **k: (
            captured_boxes["question"].append((title, text)),
            QMessageBox.StandardButton.No,
        )[1],
    )
    window.view_sales._cancel_sale("venda-inexistente-cancelada-na-confirmacao")
    assert captured_boxes["question"]
    cancel_msg = captured_boxes["question"][-1][1]
    assert "kardex" not in cancel_msg.lower()
    assert "histórico de entradas e saídas" in cancel_msg.lower()

    # 4. Alerta de backup no Painel orienta "Acesse Cópias de Segurança..." (sem cópia e cópia antiga)
    window._on_navigate("dashboard")
    app.processEvents()
    alert_text = window.view_dashboard.alerts_label.text()
    assert "Backup:" in alert_text
    assert "Acesse Cópias de Segurança para proteger os dados." in alert_text
    assert "Acesse Backup" not in alert_text

    monkeypatch.setattr(
        BackupService,
        "inspect_backup_health",
        staticmethod(
            lambda **_kwargs: BackupHealthDTO(
                has_backup=True,
                last_backup_date=date(2026, 11, 1),
                days_since_last_backup=10,
                is_stale=True,
            )
        ),
    )
    window.view_dashboard.refresh()
    app.processEvents()
    stale_alert_text = window.view_dashboard.alerts_label.text()
    assert "Backup:" in stale_alert_text
    assert "Acesse Cópias de Segurança para atualizar." in stale_alert_text
    assert "Acesse Backup" not in stale_alert_text

    window.close()


def test_inc188_j1_04_operadores_concordancia_busca_vazia_e_botoes_selecao(
    db_session, captured_boxes
):
    """J1-04: singular/plural no rodapé, busca vazia clara e ações desabilitadas sem seleção."""
    _qapp()
    svcs = build_application_services()
    _bootstrap_admin_via_dialog(svcs)

    view = UsersView(user_service=svcs.user_service)
    view.refresh()

    # Com 1 operador e sem seleção
    assert view.lbl_count.text() == "1 operador cadastrado"
    assert not view.btn_edit.isEnabled()
    assert not view.btn_reset.isEnabled()
    assert not view.btn_toggle_active.isEnabled()

    # Seleciona a linha 0 -> habilita ações
    view.table.selectRow(0)
    assert view.btn_edit.isEnabled()
    assert view.btn_reset.isEnabled()
    assert view.btn_toggle_active.isEnabled()

    # Busca sem resultado -> mensagem clara e botões voltam a ficar desabilitados
    view.input_search.setText("nome-que-nao-existe")
    assert view.lbl_count.text() == "Nenhum operador encontrado para essa busca."
    assert not view.btn_edit.isEnabled()
    assert not view.btn_reset.isEnabled()
    assert not view.btn_toggle_active.isEnabled()

    # Com 2 operadores cadastrados -> plural correto
    svcs.user_service.create_user(
        UserCreateDTO(
            username="joao.consulta",
            full_name="João Fiscal",
            password=_pwd("tmp-joao"),
            role=UserRole.CONSULTA,
        )
    )
    view.input_search.clear()
    view.refresh()
    assert view.lbl_count.text() == "2 operadores cadastrados"
    view.close()


def test_inc188_j1_06_redefinir_senha_warning_para_dominio_e_critical_para_inesperado(
    db_session, monkeypatch, captured_boxes
):
    """J1-06: CooperaDomainError em _reset_password abre warning; erro inesperado abre critical."""
    _qapp()
    svcs = build_application_services()
    _bootstrap_admin_via_dialog(svcs)

    view = UsersView(user_service=svcs.user_service)
    view.refresh()
    view.table.selectRow(0)

    def _accept_reset(self: ResetPasswordDialog) -> int:
        self.temporary_password = _pwd("reset-x")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ResetPasswordDialog, "exec", _accept_reset)

    # 1. Erro de domínio -> warning (não critical)
    def _raise_domain(_uid: str, _pwd_val: str):
        raise WeakPasswordError("A senha informada não atende às regras mínimas de segurança.")

    monkeypatch.setattr(svcs.user_service, "reset_password", _raise_domain)
    view._reset_password()
    assert captured_boxes["critical"] == []
    assert len(captured_boxes["warning"]) == 1
    assert "regras mínimas" in captured_boxes["warning"][0][1]

    # 2. Erro inesperado -> critical
    def _raise_unexpected(_uid: str, _pwd_val: str):
        raise RuntimeError("falha simulada de disco")

    monkeypatch.setattr(svcs.user_service, "reset_password", _raise_unexpected)
    view._reset_password()
    assert len(captured_boxes["critical"]) == 1
    # Rodada 6: o texto técnico vai para o log; a pessoa lê que nada foi gravado.
    assert "Nada foi gravado" in captured_boxes["critical"][0][1]
    assert "falha simulada" not in captured_boxes["critical"][0][1]

    view.close()


# ---------------------------------------------------------------------------
# Regressões focadas do Inc 189 (J1-02 confirmação, J1-05, J1-07 e J1-08)
# ---------------------------------------------------------------------------


def test_inc189_j1_02_confirmacao_aplicar_modelo_catalogo(db_session, monkeypatch, captured_boxes):
    """J1-02 (confirmação): pergunta antes de aplicar modelo informando contagem e preservação."""
    _qapp()
    svcs = build_application_services()
    _bootstrap_admin_via_dialog(svcs)

    dlg = CooperativeSettingsDialog(
        svcs.cooperative_service,
        profile_service=svcs.cooperative_profile_service,
    )
    horti_idx = dlg.combo_catalog_template.findData("HORTIFRUTI")
    assert horti_idx >= 0
    dlg.combo_catalog_template.setCurrentIndex(horti_idx)

    # 1. Cancelar a confirmação -> nenhum produto é criado
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda parent, title, text, *a, **k: (
            captured_boxes["question"].append((title, text)),
            QMessageBox.StandardButton.No,
        )[1],
    )
    dlg._on_apply_template()
    assert len(captured_boxes["question"]) == 1
    q_first = captured_boxes["question"][0][1]
    assert "5" in q_first
    assert "não serão alterados" in q_first.lower() or "mantidos" in q_first.lower()
    assert svcs.product_service.list_products(include_inactive=True) == []

    # 2. Com 1 produto do modelo já cadastrado, avisa exatamente 4 novos e 1 mantido; confirmar cria só 4
    svcs.product_service.create_product(ProductCreateDTO(name="Tomate", default_unit="kg", category="Legumes"))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda parent, title, text, *a, **k: (
            captured_boxes["question"].append((title, text)),
            QMessageBox.StandardButton.Yes,
        )[1],
    )
    dlg._on_apply_template()
    assert len(captured_boxes["question"]) == 2
    q_second = captured_boxes["question"][1][1]
    assert "4" in q_second
    assert "1" in q_second
    assert "mantido" in q_second.lower()
    assert len(svcs.product_service.list_products(include_inactive=True)) == 5

    # 3. Quando todos já existem, informa sem perguntar novamente e mantém 5 produtos
    info_before = len(captured_boxes["information"])
    dlg._on_apply_template()
    assert len(captured_boxes["question"]) == 2
    assert len(captured_boxes["information"]) == info_before + 1
    info_msg = captured_boxes["information"][-1][1].lower()
    assert "já estão cadastrados" in info_msg
    assert len(svcs.product_service.list_products(include_inactive=True)) == 5
    dlg.close()


def test_inc189_j1_05_novo_operador_sem_perfil_padrao_e_descricao_curta(db_session, captured_boxes):
    """J1-05: novo operador inicia sem perfil, recusa salvar sem escolha e descreve o perfil escolhido."""
    _qapp()
    svcs = build_application_services()
    admin = svcs.auth_service.bootstrap_first_admin(
        full_name="Admin Raiz", username="maria.admin", password=_pwd("admin-189")
    )

    dlg = UserFormDialog()
    assert dlg.combo_role.currentText() == "Selecione o perfil..."
    assert dlg.combo_role.currentData() is None
    assert hasattr(dlg, "lbl_role_description")
    assert dlg.lbl_role_description.text().strip()

    # Tentar salvar sem escolher perfil -> aviso claro, sem exceção e sem criar DTO
    dlg.input_full_name.setText("Pedro Produtor")
    dlg.input_username.setText("pedro.produtor")
    dlg.input_password.setText(_pwd("pedro-1"))
    dlg.input_confirm.setText(_pwd("pedro-1"))
    dlg._handle_save()
    assert not hasattr(dlg, "result_create_dto")
    assert len(captured_boxes["warning"]) == 1
    assert "perfil" in captured_boxes["warning"][0][1].lower()

    # Cada perfil exibe uma descrição curta e distinta
    descriptions: dict[UserRole, str] = {}
    for role in UserRole:
        idx = dlg.combo_role.findData(role)
        assert idx >= 0
        dlg.combo_role.setCurrentIndex(idx)
        desc = dlg.lbl_role_description.text().strip()
        assert desc
        descriptions[role] = desc
    assert len(set(descriptions.values())) == len(UserRole)

    # Escolhendo TECNICO, Salvar funciona normalmente
    dlg.combo_role.setCurrentIndex(dlg.combo_role.findData(UserRole.TECNICO))
    dlg._handle_save()
    assert dlg.result_create_dto.role == UserRole.TECNICO
    dlg.close()

    # Em edição, já vem preenchido com o perfil do operador e sua descrição
    edit_dlg = UserFormDialog(user_dto=admin)
    assert edit_dlg.combo_role.currentData() == UserRole.ADMINISTRADOR
    assert edit_dlg.lbl_role_description.text().strip() == descriptions[UserRole.ADMINISTRADOR]
    edit_dlg.close()


def test_inc189_j1_07_mostrar_senha_nos_seis_dialogos(db_session, captured_boxes):
    """J1-07: 'Mostrar senha' desligado por padrão, esconde ao fechar, sem persistir, nos 6 diálogos."""
    _qapp()
    svcs = build_application_services()
    admin = svcs.auth_service.bootstrap_first_admin(
        full_name="Admin Senha", username="admin.senha", password=_pwd("admin-s")
    )

    factories = [
        (
            "InitialSetupDialog",
            lambda: InitialSetupDialog(auth_service=svcs.auth_service),
            lambda d: [d.input_password, d.input_confirm],
        ),
        (
            "LoginDialog",
            lambda: LoginDialog(auth_service=svcs.auth_service),
            lambda d: [d.input_password],
        ),
        (
            "UserFormDialog",
            lambda: UserFormDialog(),
            lambda d: [d.input_password, d.input_confirm],
        ),
        (
            "ForceChangePasswordDialog",
            lambda: ForceChangePasswordDialog(username="admin.senha", auth_service=svcs.auth_service),
            lambda d: [d.input_old, d.input_new, d.input_confirm],
        ),
        (
            "ResetPasswordDialog",
            lambda: ResetPasswordDialog(target_user=admin),
            lambda d: [d.input_password, d.input_confirm],
        ),
        (
            "ConfirmRestoreDialog",
            lambda: ConfirmRestoreDialog({}, "copia.coopera-backup", origin_verified=False),
            lambda d: [d.input_password],
        ),
    ]

    for name, make_dialog, get_fields in factories:
        dlg = make_dialog()
        fields = get_fields(dlg)
        assert all(f is not None for f in fields), name

        toggles = [
            chk for chk in dlg.findChildren(QCheckBox)
            if chk.text().strip().lower() == "mostrar senha"
        ]
        assert len(toggles) == 1, f"{name}: esperado 1 checkbox 'Mostrar senha', encontrado {len(toggles)}"
        chk = toggles[0]
        assert chk.accessibleName() == "Mostrar senha", name
        assert not chk.isChecked(), f"{name}: deve iniciar desligado"
        assert all(f.echoMode() == QLineEdit.EchoMode.Password for f in fields), name

        # Liga -> mostra em texto claro em todos os campos de senha do diálogo
        chk.setChecked(True)
        assert all(f.echoMode() == QLineEdit.EchoMode.Normal for f in fields), name

        # Desliga -> volta a mascarar
        chk.setChecked(False)
        assert all(f.echoMode() == QLineEdit.EchoMode.Password for f in fields), name

        # Liga novamente e fecha -> volta a esconder automaticamente ao fechar
        chk.setChecked(True)
        assert all(f.echoMode() == QLineEdit.EchoMode.Normal for f in fields), name
        dlg.reject()
        dlg.close()
        assert not chk.isChecked(), f"{name}: deve desligar ao fechar"
        assert all(f.echoMode() == QLineEdit.EchoMode.Password for f in fields), name

        # Nova abertura não guarda preferência
        dlg2 = make_dialog()
        chk2 = next(c for c in dlg2.findChildren(QCheckBox) if c.text().strip().lower() == "mostrar senha")
        assert not chk2.isChecked(), f"{name}: não deve guardar preferência"
        assert all(f.echoMode() == QLineEdit.EchoMode.Password for f in get_fields(dlg2)), name
        dlg2.close()

    # Modos sem campo de senha não exibem o checkbox
    edit_user_dlg = UserFormDialog(user_dto=admin)
    assert not any(c.text().strip().lower() == "mostrar senha" for c in edit_user_dlg.findChildren(QCheckBox))
    edit_user_dlg.close()

    verified_restore_dlg = ConfirmRestoreDialog({}, "copia.coopera-backup", origin_verified=True)
    assert not any(
        c.text().strip().lower() == "mostrar senha" for c in verified_restore_dlg.findChildren(QCheckBox)
    )
    verified_restore_dlg.close()


def test_inc189_j1_08_tecnico_sem_painel_inicial_e_decisao_pendente(db_session, monkeypatch, captured_boxes):
    """J1-08: barra lateral oculta Painel Inicial para TECNICO e registra DECISÃO PENDENTE."""
    app = _qapp()
    svcs = build_application_services()
    admin = svcs.auth_service.bootstrap_first_admin(
        full_name="Admin Campo", username="admin.campo", password=_pwd("admin-c")
    )
    monkeypatch.setattr(svcs.storage_security_service, "check_data_locations", list)

    svcs.user_service.create_user(
        UserCreateDTO(
            username="pedro.tecnico",
            full_name="Pedro Campo",
            password=_pwd("tec-189"),
            role=UserRole.TECNICO,
            must_change_password=False,
        )
    )
    tecnico = svcs.auth_service.login("pedro.tecnico", _pwd("tec-189"))

    window = MainWindow(services=svcs)
    window.set_authenticated_operator(tecnico)
    app.processEvents()
    assert window.sidebar._active_key == "production"
    assert window.sidebar.buttons["dashboard"].isHidden() is True
    assert _visible_sidebar_keys(window) == {"members", "production", "receiving", "inventory"}

    # Administrador continua vendo o Painel Inicial normalmente
    window.set_authenticated_operator(admin)
    app.processEvents()
    assert window.sidebar._active_key == "dashboard"
    assert window.sidebar.buttons["dashboard"].isHidden() is False
    window.close()

    sidebar_src = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "coopera"
        / "presentation"
        / "components"
        / "sidebar.py"
    ).read_text(encoding="utf-8")
    # Decidido em 20/12/2026 ("Manter oculto", Inc 219): a marcação registra a decisão.
    assert "DECISÃO PENDENTE" not in sidebar_src
    assert "Manter oculto" in sidebar_src and "painel de campo" in sidebar_src.lower()
