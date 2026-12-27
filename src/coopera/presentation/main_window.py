# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Janela principal da aplicação COOPERA (PySide6) com suporte pleno a RBAC e auditoria."""

import logging
from datetime import date

from PySide6.QtCore import QCoreApplication, QDate, QSize, QThread, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from coopera.application.bootstrap import AppServices, build_application_services
from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.exceptions import CooperaDomainError, UnauthenticatedError
from coopera.domain.value_objects import ROLE_PERMISSIONS, Permission
from coopera.presentation.components.action_state import (
    CONSULT_MODE_REASON,
    consult_mode_active,
    set_consult_mode,
)
from coopera.presentation.components.background_task import run_in_background
from coopera.presentation.components.brand_logo import load_brand_icon
from coopera.presentation.components.consult_banner import ConsultBanner
from coopera.presentation.components.header import Header
from coopera.presentation.components.responsive_layout import install_responsive_window_fit
from coopera.presentation.components.screen_feedback import file_reason, load_screen, plain_reason
from coopera.presentation.components.sidebar import Sidebar
from coopera.presentation.dialogs.about_dialog import AboutDialog
from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog
from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog
from coopera.presentation.views.audit_view import AuditLogView
from coopera.presentation.views.backup_view import BackupView, format_backup_success_message
from coopera.presentation.views.costs_view import CostsView
from coopera.presentation.views.dashboard_view import DashboardView
from coopera.presentation.views.economic_view import EconomicView
from coopera.presentation.views.finance_view import FinanceView
from coopera.presentation.views.inventory_view import InventoryView
from coopera.presentation.views.management_view import ManagementView
from coopera.presentation.views.members_view import MembersView
from coopera.presentation.views.planning_view import PlanningView
from coopera.presentation.views.production_view import ProductionView
from coopera.presentation.views.receiving_view import ReceivingView, prefill_from_production
from coopera.presentation.views.reports_view import ReportsView
from coopera.presentation.views.sales_view import SalesView
from coopera.presentation.views.sync_view import SyncView
from coopera.presentation.views.users_view import UsersView

logger = logging.getLogger(__name__)


class _AdaptiveStackedWidget(QStackedWidget):
    """Stack que evita que abas inativas largas/altas travem o redimensionamento da janela."""

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(520, 360)


class MainWindow(QMainWindow):
    """Janela principal do sistema desktop COOPERA."""

    def __init__(self, services: AppServices | None = None, parent=None):
        super().__init__(parent)
        # U13 (Inc 224): o programa de verdade (app.py) liga a pergunta ao fechar pelo X; telas
        # montadas em testes e ferramentas fecham direto, sem caixa modal.
        self.confirm_close = False
        self.setWindowTitle(f"{config.app_name} — {config.app_subtitle}")
        app_icon = load_brand_icon("app_icon", size=64)
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)
        self.resize(1200, 760)
        self.setMinimumSize(860, 480)
        install_responsive_window_fit(self, preferred_width=1200, preferred_height=760)

        # -------------------------------------------------------------
        # Serviços de Aplicação injetados fora da camada de apresentação
        # -------------------------------------------------------------
        app_services = services or build_application_services()
        self.auth_service = app_services.auth_service
        self.user_service = app_services.user_service
        self.audit_service = app_services.audit_service
        self.member_service = app_services.member_service
        self.finance_service = app_services.finance_service
        self.product_service = app_services.product_service
        self.production_service = app_services.production_service
        self.buyer_service = app_services.buyer_service
        self.inventory_service = app_services.inventory_service
        self.receiving_service = app_services.receiving_service
        self.management_service = app_services.management_service
        self.planning_service = app_services.planning_service
        self.sale_service = app_services.sale_service
        self.cost_service = app_services.cost_service
        self.economic_service = app_services.economic_service
        self.report_service = app_services.report_service
        self.backup_service = app_services.backup_service
        self.restore_coordinator = app_services.restore_coordinator
        self.dashboard_service = app_services.dashboard_service
        self.sync_service = app_services.sync_service
        self.cooperative_service = app_services.cooperative_service
        self.title_service = app_services.title_service
        self.contribution_service = app_services.contribution_service
        self.commercial_operation_service = app_services.commercial_operation_service
        self.member_account_service = app_services.member_account_service
        self.custody_authorization_service = app_services.custody_authorization_service
        self.stock_reservation_service = app_services.stock_reservation_service
        self.sale_delivery_service = app_services.sale_delivery_service
        self.document_service = app_services.document_service
        self.bank_reconciliation_service = app_services.bank_reconciliation_service
        self.contract_supply_service = app_services.contract_supply_service
        self.contract_fulfillment_service = app_services.contract_fulfillment_service
        self.automatic_contribution_service = app_services.automatic_contribution_service
        self.logistics_service = app_services.logistics_service
        self.price_fixation_service = app_services.price_fixation_service
        self.quality_inspection_service = app_services.quality_inspection_service
        self.cooperative_profile_service = app_services.cooperative_profile_service
        self.storage_security_service = app_services.storage_security_service
        self._storage_warning_box: QMessageBox | None = None
        self._reauthenticating = False
        self._pending_initial_focus_view: str | None = None
        self._initial_focus_timer = QTimer(self)
        self._initial_focus_timer.setSingleShot(True)
        self._initial_focus_timer.timeout.connect(self._apply_pending_initial_focus)

        self._init_ui()

    def _init_ui(self) -> None:
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)

        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Barra Lateral de Navegação
        self.sidebar = Sidebar(self)
        self.sidebar.navigate.connect(self._on_navigate)
        self.sidebar.logout_requested.connect(self._handle_logout)
        self.sidebar.about_requested.connect(self.open_about_dialog)
        main_layout.addWidget(self.sidebar)

        # 2. Área de Conteúdo (Cabeçalho + Stack de Telas)
        content_box = QVBoxLayout()
        content_box.setContentsMargins(0, 0, 0, 0)
        content_box.setSpacing(0)

        # Cabeçalho Superior
        self.header = Header(self)
        self.header.cooperative_settings_requested.connect(self.open_cooperative_settings)
        self.header.sidebar_toggle_requested.connect(self.toggle_sidebar)
        self.header.logout_requested.connect(self._handle_logout)
        self.header.day_changed.connect(self._extend_periods_to_today)
        self.sidebar.collapsed_changed.connect(self.header.set_sidebar_collapsed)
        content_box.addWidget(self.header)

        # Aviso persistente da base restaurada (25/12/2026)
        self.consult_banner = ConsultBanner(self)
        self.consult_banner.open_sync_requested.connect(lambda: self._navigate_to_target("sync", -1))
        content_box.addWidget(self.consult_banner)

        # Stack de Telas
        self.stack = _AdaptiveStackedWidget(self)

        self.view_dashboard = DashboardView(self.dashboard_service, self)
        self.view_dashboard.action_new_member.connect(self._quick_new_member)
        self.view_dashboard.action_new_transaction.connect(self._quick_new_transaction)
        self.view_dashboard.action_quick_backup.connect(self._quick_backup)
        self.view_dashboard.action_navigate_target.connect(self._navigate_to_target)

        self.view_members = MembersView(
            self.member_service,
            self,
            member_account_service=self.member_account_service,
        )
        self.view_production = ProductionView(
            self.production_service, self.member_service, self.product_service, self
        )
        self.view_finance = FinanceView(
            self.finance_service,
            self.member_service,
            self,
            title_service=self.title_service,
            contribution_service=self.contribution_service,
            bank_reconciliation_service=self.bank_reconciliation_service,
        )
        self.view_sales = SalesView(
            self.sale_service,
            self.buyer_service,
            self.product_service,
            self,
            commercial_operation_service=self.commercial_operation_service,
            member_service=self.member_service,
            contribution_service=self.contribution_service,
            sale_delivery_service=self.sale_delivery_service,
            stock_reservation_service=self.stock_reservation_service,
            contract_supply_service=self.contract_supply_service,
            contract_fulfillment_service=self.contract_fulfillment_service,
            automatic_contribution_service=self.automatic_contribution_service,
        )
        self.view_inventory = InventoryView(
            self.inventory_service,
            self.product_service,
            self,
            custody_authorization_service=self.custody_authorization_service,
            stock_reservation_service=self.stock_reservation_service,
            member_service=self.member_service,
            buyer_service=self.buyer_service,
            price_fixation_service=self.price_fixation_service,
        )
        self.view_costs = CostsView(
            self.cost_service, self.product_service, self
        )
        self.view_economic = EconomicView(self.economic_service, self)
        self.view_reports = ReportsView(
            self.report_service,
            self.member_service,
            self,
            document_service=self.document_service,
            contribution_service=self.contribution_service,
        )

        self.view_backup = BackupView(self.backup_service, self.restore_coordinator, self)
        self.view_backup.restore_completed.connect(self._handle_restore_completed)
        self.view_backup.session_locked.connect(self._handle_session_locked)
        self.view_backup.session_reauth_required.connect(self._handle_restore_reauth_required)

        self.view_audit = AuditLogView(self.audit_service, self)
        self.view_users = UsersView(self.user_service, self)
        self.view_sync = SyncView(self.sync_service, self)
        self.view_sync.recovery_state_changed.connect(self._refresh_consult_mode)

        self.stack.addWidget(self.view_dashboard)
        self.stack.addWidget(self.view_members)
        self.stack.addWidget(self.view_production)
        self.stack.addWidget(self.view_finance)
        self.stack.addWidget(self.view_sales)
        self.stack.addWidget(self.view_inventory)
        self.stack.addWidget(self.view_costs)
        self.stack.addWidget(self.view_economic)
        self.stack.addWidget(self.view_reports)
        self.stack.addWidget(self.view_backup)
        self.stack.addWidget(self.view_audit)
        self.stack.addWidget(self.view_users)
        self.stack.addWidget(self.view_sync)
        self.view_receiving = ReceivingView(
            self.receiving_service,
            self.member_service,
            self.product_service,
            self,
            logistics_service=self.logistics_service,
            quality_inspection_service=self.quality_inspection_service,
        )
        self.stack.addWidget(self.view_receiving)
        self.view_production.delivery_requested.connect(self._open_delivery_from_production)
        self.view_management = ManagementView(self.management_service, self)
        self.view_planning = PlanningView(self.planning_service, self)
        self.stack.addWidget(self.view_management)
        self.stack.addWidget(self.view_planning)

        content_box.addWidget(self.stack)
        main_layout.addLayout(content_box)
        self._setup_shortcuts()

    def _setup_shortcuts(self) -> None:
        """Registra atalhos de teclado padrão para produtividade operacional."""
        self.shortcut_refresh = QShortcut(QKeySequence("F5"), self)
        self.shortcut_refresh.activated.connect(self._refresh_active_view)

        self.shortcut_new = QShortcut(QKeySequence("Ctrl+N"), self)
        self.shortcut_new.activated.connect(self._trigger_new_in_active_view)

        self.shortcut_toggle_sidebar = QShortcut(QKeySequence("Ctrl+B"), self)
        self.shortcut_toggle_sidebar.activated.connect(self.toggle_sidebar)

    def toggle_sidebar(self) -> bool:
        """Recolhe ou abre a barra lateral de navegação."""
        return self.sidebar.toggle_collapsed()

    def set_sidebar_collapsed(self, collapsed: bool) -> None:
        """Define explicitamente o estado recolhido/aberto da barra lateral."""
        self.sidebar.set_collapsed(collapsed)

    def _refresh_active_view(self) -> None:
        """Atualiza a tela atualmente aberta (atalho F5)."""
        if not SessionContext.is_authenticated():
            return
        widget = self.stack.currentWidget()
        refresh_fn = getattr(widget, "refresh", None)
        if callable(refresh_fn):
            load_screen(widget, refresh_fn)

    def _trigger_new_in_active_view(self) -> None:
        """Aciona o diálogo de criação principal da tela ativa (atalho Ctrl+N)."""
        if not SessionContext.is_authenticated():
            return
        widget = self.stack.currentWidget()
        action_map = {
            self.view_members: "open_new_member_dialog",
            self.view_production: "open_new_production_dialog",
            self.view_finance: "open_new_transaction_dialog",
            self.view_sales: "_open_new_sale_dialog",
            self.view_inventory: "_open_adjustment_dialog",
            self.view_receiving: "open_new_dialog",
            self.view_costs: "_open_new_cost_dialog",
        }
        method_name = action_map.get(widget)
        if method_name:
            fn = getattr(widget, method_name, None)
            if callable(fn) and not self._refused_in_consult_mode():
                fn()

    def authenticate_and_initialize(self) -> bool:
        """Executa a verificação de estado e autentica o operador antes de abrir a janela principal."""
        status = self.auth_service.check_system_initialization_status()

        if status == "UNINITIALIZED":
            # Instalação 100% virgem (nenhum usuário cadastrado)
            setup_dialog = InitialSetupDialog(
                auth_service=self.auth_service,
                parent=self,
                cooperative_service=self.cooperative_service,  # U3 (Inc 225)
            )
            if setup_dialog.exec() != InitialSetupDialog.DialogCode.Accepted:
                return False

            admin_dto = setup_dialog.created_admin
            if not admin_dto:
                return False

            self.set_authenticated_operator(admin_dto)
            return True

        if status == "INCONSISTENT":
            # Banco com usuários mas sem nenhum Administrador ativo
            QMessageBox.critical(
                self,
                "Inconsistência Administrativa Crítica",
                "A base de dados possui operadores cadastrados, mas nenhum Administrador ativo foi encontrado.\n\n"
                "Por motivos de conformidade e integridade, o assistente de primeira instalação não pode ser acionado.\n"
                "Entre em contato com o suporte técnico para recuperação.",
            )
            return False

        # Instalação configurada normalmente: exige Login
        login_dialog = LoginDialog(auth_service=self.auth_service, parent=self)
        if login_dialog.exec() != LoginDialog.DialogCode.Accepted:
            return False

        user_dto = login_dialog.authenticated_user
        if not user_dto:
            return False

        self.set_authenticated_operator(user_dto)
        return True

    def _close_storage_warning_box(self) -> None:
        """Fecha e descarta o aviso não-modal da pasta de dados da sessão anterior."""
        box = self._storage_warning_box
        self._storage_warning_box = None
        if box is not None:
            try:
                box.close()
                box.deleteLater()
            except RuntimeError:
                pass

    def _clear_session_state(self, *, close_storage_warning: bool = True) -> None:
        """J11-03: limpa tabelas, filtros, abas, avisos e estado da sessão anterior antes do próximo operador."""
        if close_storage_warning:
            self._close_storage_warning_box()
        self.sidebar.apply_user_session(None)
        self.header.set_operator_info(None)
        self.consult_banner.hide()
        set_consult_mode(False, self)
        for view in (
            self.view_dashboard,
            self.view_management,
            self.view_planning,
            self.view_members,
            self.view_production,
            self.view_receiving,
            self.view_finance,
            self.view_sales,
            self.view_inventory,
            self.view_costs,
            self.view_economic,
            self.view_reports,
            self.view_backup,
            self.view_audit,
            self.view_users,
            self.view_sync,
        ):
            reset_fn = getattr(view, "reset_session", None)
            if callable(reset_fn):
                reset_fn()

    def set_authenticated_operator(self, user: UserDTO) -> None:
        """Registra a sessão ativa do operador e ajusta permissões de UI."""
        keep_storage_warning = Permission.USER_MANAGE in ROLE_PERMISSIONS.get(user.role, set())
        self._clear_session_state(close_storage_warning=not keep_storage_warning)
        SessionContext.set_current_user(user)
        self.sidebar.apply_user_session(user)
        self.header.set_operator_info(user)
        self._refresh_header_cooperative_info()
        self._apply_feature_profile()
        initial_view = "dashboard" if SessionContext.has_permission(Permission.FINANCE_READ) else "production"
        self.sidebar.set_active(initial_view)
        self._on_navigate(initial_view)
        self._focus_initial_control(initial_view)
        self._pending_initial_focus_view = initial_view
        self._initial_focus_timer.start(0)
        self._warn_storage_exposure()

    def _apply_pending_initial_focus(self) -> None:
        if not isValid(self) or self._pending_initial_focus_view is None:
            return
        view_key = self._pending_initial_focus_view
        self._pending_initial_focus_view = None
        self._focus_initial_control(view_key)

    def _focus_initial_control(self, view_key: str) -> None:
        """V-06: posiciona o foco inicial em uma ação útil da tela ativa (nunca em Sair)."""
        if not isValid(self):
            return
        if view_key == "dashboard" and self.view_dashboard.focus_initial_control():
            return
        if view_key == "production":
            for candidate in (
                getattr(self.view_production, "btn_new", None),
                getattr(self.view_production, "search_input", None),
                getattr(self.view_production, "table", None),
            ):
                if candidate is not None and isValid(candidate) and candidate.isVisible() and candidate.isEnabled():
                    candidate.setFocus()
                    return
        nav_btn = self.sidebar.buttons.get(view_key)
        if nav_btn is not None and isValid(nav_btn) and nav_btn.isVisible() and nav_btn.isEnabled():
            nav_btn.setFocus()

    def _warn_storage_exposure(self) -> None:
        """S09 (Inc 163): avisa o Administrador, uma vez por execução, se a pasta de dados está exposta.

        O aviso não bloqueia a janela e não muda nenhuma permissão.
        """
        if self._storage_warning_box is not None or not SessionContext.has_permission(Permission.USER_MANAGE):
            return
        try:
            findings = self.storage_security_service.check_data_locations()
        except Exception as exc:  # o diagnóstico nunca impede o uso do aplicativo
            logger.warning("Diagnóstico da pasta de dados indisponível: %s", exc)
            return
        if not findings:
            return
        parts = ["Encontramos um risco na pasta onde o Nexotiva guarda os dados.\n"]
        for finding in findings:
            parts.append(f"Pasta: {finding.path}")
            parts.extend(f"• {problem}" for problem in finding.problems)
            parts.append("")
        parts.append(
            "O que fazer: use uma conta do Windows para cada pessoa que opera o Nexotiva, mantenha a "
            "pasta de dados no disco do computador (não em pen drive nem na rede) e ative o BitLocker. "
            "O Nexotiva não mudou as permissões desta pasta."
        )
        box = QMessageBox(QMessageBox.Icon.Warning, "Proteção da pasta de dados", "\n".join(parts),
                          QMessageBox.StandardButton.Ok, self)
        box.setModal(False)
        self._storage_warning_box = box
        box.show()  # show(), não open(): open() deixaria o aviso modal sobre a janela

    def _refresh_header_cooperative_info(self) -> None:
        """Atualiza no cabeçalho o nome institucional e a permissão de edição da cooperativa."""
        try:
            coop = self.cooperative_service.get_current()
            self.header.set_cooperative_info(
                coop.trade_name,
                coop.location_label,
                can_edit=SessionContext.has_permission(Permission.USER_MANAGE),
            )
        except Exception:
            self.header.set_cooperative_info(
                config.default_cooperative_name,
                can_edit=SessionContext.has_permission(Permission.USER_MANAGE),
            )

    def open_cooperative_settings(self) -> None:
        """Abre o diálogo modal para personalização dos dados institucionais da cooperativa."""
        dialog = CooperativeSettingsDialog(
            self.cooperative_service,
            parent=self,
            profile_service=self.cooperative_profile_service,
        )
        accepted = dialog.exec() == CooperativeSettingsDialog.DialogCode.Accepted
        if accepted or dialog.outdated or dialog.saved_cooperative is not None:
            # J-E09: os dados podem ter sido gravados e os módulos não; o cabeçalho mostra o nome que vale.
            self._refresh_header_cooperative_info()
        if accepted or dialog.outdated:
            self._apply_feature_profile()

    def _apply_feature_profile(self) -> None:
        """Aplica visibilidade de abas opcionais conforme o perfil salvo da cooperativa (CND13)."""
        try:
            prof = self.cooperative_profile_service.get_profile()
        except Exception:
            # A07 (Inc 121): a falha não some em silêncio; as abas ficam como estão (visíveis).
            logger.warning("Não foi possível ler o perfil de módulos da cooperativa.", exc_info=True)
            return
        if self.view_finance.tabs is not None and self.view_finance.bank_reconciliation_panel is not None:
            idx = self.view_finance.tabs.indexOf(self.view_finance.bank_reconciliation_panel)
            if idx >= 0:
                self.view_finance.tabs.setTabVisible(idx, prof.enable_bank_reconciliation)
        if self.view_reports.tabs is not None and self.view_reports.documents_panel is not None:
            idx = self.view_reports.tabs.indexOf(self.view_reports.documents_panel)
            if idx >= 0:
                self.view_reports.tabs.setTabVisible(idx, prof.enable_documents)
        if self.view_sales.tabs is not None and self.view_sales.contracts_panel is not None:
            idx = self.view_sales.tabs.indexOf(self.view_sales.contracts_panel)
            if idx >= 0:
                self.view_sales.tabs.setTabVisible(idx, prof.enable_contracts_supply)
        if self.view_receiving.logistics_panel is not None:
            idx = self.view_receiving.tabs.indexOf(self.view_receiving.logistics_panel)
            if idx >= 0:
                self.view_receiving.tabs.setTabVisible(idx, prof.enable_logistics)
        if self.view_receiving.quality_panel is not None:
            idx = self.view_receiving.tabs.indexOf(self.view_receiving.quality_panel)
            if idx >= 0:
                self.view_receiving.tabs.setTabVisible(idx, prof.enable_quality_inspection)
        if self.view_inventory.custody_panel is not None:
            self.view_inventory.custody_panel.btn_fix_price.setVisible(prof.enable_custody_fixation)

    def open_about_dialog(self) -> None:
        """Abre a janela institucional Sobre a Nexotiva."""
        dialog = AboutDialog(parent=self)
        dialog.exec()

    def _handle_logout(self) -> None:
        """Efetua logout da sessão ativa, limpa dados da interface e retorna à tela de login."""
        confirm = QMessageBox.question(
            self,
            "Confirmar Saída",
            "Deseja realmente encerrar sua sessão no sistema?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        self.auth_service.logout()
        self._clear_session_state()
        self.hide()
        self._sign_in_again()

    def _sign_in_again(self) -> None:
        """Com a janela escondida, volta ao login; se a pessoa desistir, encerra o programa de verdade.

        O Qt só encerra ao fechar a última janela à mostra, e esta já está escondida: sem o pedido explícito,
        o processo continuava vivo e invisível, com a base aberta e a sessão só no arquivo -wal (25/12/2026).
        """
        if self.authenticate_and_initialize():
            self.show()
        elif self.close() and QThread.currentThread().loopLevel():
            QCoreApplication.exit(0)

    def _reauthenticate_once(self) -> None:
        """Encerra a sessão ativa, limpa o estado visual e reapresenta o login uma única vez (J8-00)."""
        if self._reauthenticating:
            return
        self._reauthenticating = True
        try:
            SessionContext.clear()
            self._clear_session_state()
            self.hide()
            self._sign_in_again()
        finally:
            self._reauthenticating = False

    def _handle_session_locked(self) -> None:
        """C-14 (Inc 182): a conta foi bloqueada numa operação sensível; volta para o login."""
        self._reauthenticate_once()

    def _handle_restore_reauth_required(self) -> None:
        """J8-00: rollback concluído encerrou a sessão; volta para o login uma única vez."""
        self._reauthenticate_once()

    def _handle_restore_completed(self) -> None:
        """Trata o encerramento da sessão pós-restauração da base de dados (VP-05: aviso unificado)."""
        if self._reauthenticating:
            return
        self._reauthenticate_once()

    def _refresh_consult_mode(self) -> None:
        """Confere se a base restaurada está em modo de consulta e ajusta a faixa e os botões."""
        if not SessionContext.is_authenticated():
            return
        try:
            mode = self.sync_service.get_consult_mode()
        except Exception as exc:  # sem leitura, fica como estava; o serviço continua recusando
            logger.warning("Estado da recuperação indisponível: %s", exc)
            return
        set_consult_mode(mode.active is True, self)
        sync_button = self.sidebar.buttons.get("sync")
        self.consult_banner.show_mode(
            mode, can_open_sync=sync_button is not None and not sync_button.isHidden()
        )

    def _refused_in_consult_mode(self) -> bool:
        """Atalhos e ações rápidas abrem formulários sem passar pelo botão: avisa antes de abrir."""
        if not consult_mode_active():
            return False
        QMessageBox.information(self, "Modo de consulta", CONSULT_MODE_REASON.replace("\n", " "))
        return True

    def _extend_periods_to_today(self, before: date, today: date) -> None:
        """Um período que ia até "hoje" continua indo até hoje depois da meia-noite.

        Sem isto, a Auditoria e a Análise Gerencial deixavam de fora, sem avisar, o que foi lançado no dia novo.
        """
        analysis = self.view_management
        this_year = QDate(before.year, 1, 1)
        if today.year != before.year and analysis.end.date() == QDate(before) and analysis.start.date() == this_year:
            # "Este ano até hoje" passa a ser o ano novo: dois anos juntos passariam do limite de 366 dias.
            analysis.start.setDate(QDate(today.year, 1, 1))
        for field in (self.view_audit.date_to, analysis.end):
            if field.date() == QDate(before.year, before.month, before.day):
                field.setDate(QDate(today.year, today.month, today.day))

    def _on_navigate(self, key: str) -> None:
        """Trata a troca de páginas via menu lateral."""
        try:
            SessionContext.get_current_user()
        except UnauthenticatedError as exc:
            visible = self.isVisible()
            SessionContext.clear()
            self.hide()
            QMessageBox.warning(self, "Sessão indisponível", str(exc))
            if visible:
                self._sign_in_again()
            return
        if key != "sync":  # a tela Sincronização avisa sozinha quando termina de carregar
            self._refresh_consult_mode()
        if key == "dashboard":
            self.stack.setCurrentWidget(self.view_dashboard)
            self.header.set_title(
                "Painel de Gestão",
                "Visão geral de indicadores econômico-produtivos da cooperativa",
            )
            load_screen(self.view_dashboard, self.view_dashboard.refresh)
        elif key == "management":
            self.stack.setCurrentWidget(self.view_management)
            self.header.set_title("Análise Gerencial", "Caixa, evolução mensal e composição dos resultados")
            load_screen(self.view_management, self.view_management.refresh)
        elif key == "planning":
            self.stack.setCurrentWidget(self.view_planning)
            self.header.set_title("Planejamento", "Cenários de preço, margem e capital de giro")
            load_screen(self.view_planning, self.view_planning.refresh)
        elif key == "members":
            self.stack.setCurrentWidget(self.view_members)
            self.header.set_title(
                "Quadro de Cooperados",
                "Cadastro, histórico e situação dos produtores rurais vinculados",
            )
            load_screen(self.view_members, self.view_members.refresh)
        elif key == "production":
            self.stack.setCurrentWidget(self.view_production)
            self.header.set_title(
                "Gestão da Produção",
                "Colheitas, entregas por cooperado e volumes por produto",
            )
            load_screen(self.view_production, self.view_production.refresh)
        elif key == "finance":
            self.stack.setCurrentWidget(self.view_finance)
            self.header.set_title(
                "Controle Financeiro",
                "Entradas, saídas operacionais e fluxo de caixa do período",
            )
            load_screen(self.view_finance, self.view_finance.refresh)
        elif key == "sales":
            self.stack.setCurrentWidget(self.view_sales)
            self.header.set_title(
                "Comercialização & Vendas",
                "Contratos de fornecimento, clientes e faturamento agroflorestal",
            )
            load_screen(self.view_sales, self.view_sales.refresh)
        elif key == "receiving":
            self.stack.setCurrentWidget(self.view_receiving)
            self.header.set_title("Recebimentos", "Conferência de entregas e saldos em custódia")
            load_screen(self.view_receiving, self.view_receiving.refresh)
        elif key == "inventory":
            self.stack.setCurrentWidget(self.view_inventory)
            self.header.set_title(
                "Controle de Estoque Físico",
                "Saldos atuais e histórico de entradas e saídas",
            )
            load_screen(self.view_inventory, self.view_inventory.refresh)
        elif key == "costs":
            self.stack.setCurrentWidget(self.view_costs)
            self.header.set_title(
                "Custos de Produção",
                "Lançamento e análise de custos diretos e indiretos da cooperativa",
            )
            load_screen(self.view_costs, self.view_costs.refresh)
        elif key == "economic":
            self.stack.setCurrentWidget(self.view_economic)
            self.header.set_title(
                "Indicadores Econômicos",
                "CUP, Margem Bruta, Ponto de Equilíbrio e rentabilidade por produto",
            )
            load_screen(self.view_economic, self.view_economic.refresh)
        elif key == "reports":
            self.stack.setCurrentWidget(self.view_reports)
            self.header.set_title(
                "Relatórios & Exportações",
                "Emissão de documentos formais A4 em PDF e exportação para Excel/CSV",
            )
            load_screen(self.view_reports, self.view_reports.refresh)
        elif key == "backup":
            self.stack.setCurrentWidget(self.view_backup)
            self.header.set_title(
                "Cópias de Segurança & Restauração",
                "Cópias de segurança e restauração com conferência de integridade",
            )
            load_screen(self.view_backup, self.view_backup.refresh)
        elif key == "audit":
            self.stack.setCurrentWidget(self.view_audit)
            self.header.set_title(
                "Trilha de Auditoria & Conformidade",
                "Rastreamento cronológico de acessos, alterações e operações do sistema",
            )
            load_screen(self.view_audit, self.view_audit.refresh)
        elif key == "users":
            self.stack.setCurrentWidget(self.view_users)
            self.header.set_title(
                "Controle de Operadores & Acesso",
                "Gestão de usuários, papéis, regras de permissão e senhas",
            )
            load_screen(self.view_users, self.view_users.refresh)
        elif key == "sync":
            self.stack.setCurrentWidget(self.view_sync)
            self.header.set_title(
                "Sincronização Local & Conflitos",
                "Envio e recebimento de dados entre dispositivos",
            )
            load_screen(self.view_sync, self.view_sync.refresh)

    def _navigate_to_target(self, key: str, tab_index: int = 0) -> None:
        """Drill-down acionável a partir dos alertas do Dashboard (F31/F32)."""
        if key not in self.sidebar.buttons or self.sidebar.buttons[key].isHidden():
            return
        self.sidebar.set_active(key)
        self._on_navigate(key)
        if tab_index >= 0:
            widget = self.stack.currentWidget()
            tabs = getattr(widget, "tabs", None)
            if tabs is not None and tab_index < tabs.count() and tabs.isTabVisible(tab_index):
                tabs.setCurrentIndex(tab_index)

    def _open_delivery_from_production(self, record) -> None:
        """Inc 223: "Registrar entrega desta colheita" leva a Recebimentos com o formulário preenchido."""
        if not SessionContext.has_permission(Permission.RECEIVING_SUBMIT):
            return
        button = self.sidebar.buttons.get("receiving")
        if button is None or button.isHidden():
            return
        self._navigate_to_target("receiving", 0)
        self.view_receiving.open_new_dialog(prefill=prefill_from_production(record))

    def _quick_new_member(self) -> None:
        if not SessionContext.has_permission(Permission.MEMBER_WRITE) or self._refused_in_consult_mode():
            return
        self.sidebar.set_active("members")
        self._on_navigate("members")
        self.view_members.open_new_member_dialog()

    def _quick_new_transaction(self) -> None:
        if not SessionContext.has_permission(Permission.FINANCE_WRITE) or self._refused_in_consult_mode():
            return
        self.sidebar.set_active("finance")
        self._on_navigate("finance")
        self.view_finance.open_new_transaction_dialog()

    def _quick_backup(self) -> None:
        if not SessionContext.has_permission(Permission.BACKUP_CREATE):
            return
        try:
            meta = run_in_background(
                self,
                "Cópia de segurança",
                "Fazendo a cópia de segurança. Aguarde...",
                self.backup_service.create_auto_backup_if_stale,
            )
            if meta is None:
                QMessageBox.information(
                    self,
                    "Backup em Dia",
                    "As cópias de segurança locais já estão atualizadas.",
                )
            else:
                QMessageBox.information(
                    self,
                    "Backup Rápido Concluído",
                    format_backup_success_message(meta, quick=True),
                )
            self.view_dashboard.refresh()
            if SessionContext.has_any_permission(Permission.BACKUP_CREATE, Permission.BACKUP_RESTORE):
                self.view_backup.refresh()
        except (CooperaDomainError, PermissionError, OSError) as exc:
            QMessageBox.warning(
                self,
                "Backup Rápido Não Concluído",
                file_reason(exc, "A cópia de segurança não foi feita. Seus dados continuam como estavam. Tente de novo."),
            )
        except Exception as exc:
            QMessageBox.critical(
                self,
                "Erro no Backup Rápido",
                plain_reason(exc, "A cópia de segurança não foi feita. Seus dados continuam como estavam. Tente de novo."),
            )

    def closeEvent(self, event) -> None:
        """Impede o encerramento enquanto uma restauração ou uma cópia estiver em andamento."""
        if hasattr(self, "view_backup") and self.view_backup.is_restore_in_progress():
            QMessageBox.warning(
                self,
                "Restauração em Andamento",
                f"Não é possível fechar a {config.app_name} enquanto a restauração da base de dados estiver em execução.\n"
                "Aguarde a conclusão da operação.",
            )
            event.ignore()
            return
        if hasattr(self, "view_backup") and self.view_backup.is_backup_in_progress():
            QMessageBox.warning(
                self,
                "Cópia de Segurança em Andamento",
                f"A cópia de segurança ainda está sendo gravada. Se o {config.app_name} fechar agora, ela não "
                "fica pronta.\nAguarde a conclusão e feche de novo.",
            )
            event.ignore()
            return
        if not self._close_confirmed():
            event.ignore()
            return
        super().closeEvent(event)

    def _close_confirmed(self) -> bool:
        """U13 (Inc 224): pergunta antes de fechar pelo X, com o foco em "Não".

        Só pergunta com a janela à mostra e alguém logado: depois de "Sair" (janela escondida e
        sessão limpa) o fechamento pedido pelo próprio programa não deve perguntar de novo.
        """
        if not self.confirm_close or not self.isVisible() or not SessionContext.is_authenticated():
            return True
        answer = QMessageBox.question(
            self,
            f"Fechar o {config.app_name}",
            f"Deseja fechar o {config.app_name}?\n\n"
            "Tudo o que você registrou já está gravado. Para voltar, será preciso entrar de novo.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes
