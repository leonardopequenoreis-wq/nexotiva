# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tela de gerenciamento de operadores e controle de acesso (COOPERA v0.7)."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.application.user_service import UserService
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import (
    CannotDeactivateLastAdminError,
    CannotDemoteLastAdminError,
    CooperaDomainError,
)
from coopera.domain.value_objects import Permission
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.dialogs.reset_password_dialog import ResetPasswordDialog
from coopera.presentation.dialogs.user_form_dialog import UserFormDialog
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import plural


class UsersView(QWidget):
    """Tela administrativa de gerenciamento de operadores, papéis e senhas."""

    def __init__(self, user_service: UserService | None = None, parent=None) -> None:
        super().__init__(parent)
        self.user_service = user_service or UserService()
        self.current_users: list[UserDTO] = []

        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)

        # -------------------------------------------------------------
        # 1. Barra Superior e Ação de Novo Operador
        # -------------------------------------------------------------
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        header_box = QVBoxLayout()
        header_box.setSpacing(2)
        title_lbl = QLabel("Controle de Operadores & Acesso")
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.text_primary};")
        subtitle_lbl = QLabel("Cadastre, edite e gerencie as permissões e credenciais de acesso à Nexotiva.")
        subtitle_lbl.setWordWrap(True)
        subtitle_lbl.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary};")
        header_box.addWidget(title_lbl)
        header_box.addWidget(subtitle_lbl)
        top_bar.addLayout(header_box, 1)

        self.btn_new = QPushButton("+ Novo Operador")
        self.btn_new.setObjectName("primaryBtn")
        self.btn_new.clicked.connect(self._create_user)
        top_bar.addWidget(self.btn_new)

        layout.addLayout(top_bar)

        # -------------------------------------------------------------
        # 2. Barra de Busca
        # -------------------------------------------------------------
        search_bar = QHBoxLayout()
        self.input_search = QLineEdit()
        self.input_search.setAccessibleName("Filtrar operadores por login ou nome completo")
        self.input_search.setPlaceholderText("Filtrar operadores por login ou nome completo...")
        self.input_search.setClearButtonEnabled(True)
        self.input_search.textChanged.connect(self._filter_table)
        search_bar.addWidget(self.input_search)

        layout.addLayout(search_bar)

        # -------------------------------------------------------------
        # 3. Tabela de Operadores
        # -------------------------------------------------------------
        self.table = QTableWidget()
        self.table.setTabKeyNavigation(False)
        self.table.setAccessibleName("Tabela de operadores do sistema")
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Login (Usuário)",
            "Nome Completo",
            "Perfil (Função)",
            "Situação",
            "Último Acesso",
            "Troca Pendente?",
        ])
        configure_responsive_table(
            self.table,
            {0: 125, 1: 185, 2: 125, 3: 85, 4: 130, 5: 120},
            fit_content_cols=(0, 2, 3, 4, 5),
            stretch_col=1,
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_action_buttons)
        self.table.doubleClicked.connect(self._edit_user)
        layout.addWidget(self.table)

        # -------------------------------------------------------------
        # 4. Rodapé e Ações na Linha Selecionada
        # -------------------------------------------------------------
        footer_bar = QHBoxLayout()

        self.lbl_count = QLabel("Carregando operadores...")
        self.lbl_count.setStyleSheet(f"font-size: 12px; color: {palette.text_secondary};")
        footer_bar.addWidget(self.lbl_count)

        footer_bar.addStretch()

        self.btn_edit = QPushButton("Editar Dados")
        self.btn_edit.setObjectName("secondaryBtn")
        self.btn_edit.clicked.connect(self._edit_user)
        footer_bar.addWidget(self.btn_edit)

        self.btn_reset = QPushButton("Redefinir Senha")
        self.btn_reset.setObjectName("secondaryBtn")
        self.btn_reset.clicked.connect(self._reset_password)
        footer_bar.addWidget(self.btn_reset)

        self.btn_toggle_active = QPushButton("Inativar / Ativar")
        self.btn_toggle_active.setObjectName("secondaryBtn")
        self.btn_toggle_active.clicked.connect(self._toggle_active)
        footer_bar.addWidget(self.btn_toggle_active)

        layout.addLayout(footer_bar)
        self._update_action_buttons()

    @staticmethod
    def _action_btn_style() -> str:
        return (
            f"QPushButton {{ background-color: {palette.bg_card}; color: {palette.text_primary}; "
            f"border: 1px solid {palette.border_control}; border-radius: 6px; padding: 7px 14px; font-weight: 600; font-size: 12px; }}"
            "QPushButton:hover { background-color: #F1F5F9; }"
            f"QPushButton:focus {{ border: 2px solid {palette.border_focus}; }}"
        )

    def _clear_data(self, status_text: str = "Nenhum operador carregado.") -> None:
        self.current_users = []
        self.table.clearSelection()
        self.table.setRowCount(0)
        self.lbl_count.setText(status_text)
        self._update_action_buttons()

    def reset_session(self) -> None:
        """Limpa busca, seleção e lista de operadores ao encerrar ou trocar sessão."""
        self.input_search.blockSignals(True)
        try:
            self.input_search.clear()
        finally:
            self.input_search.blockSignals(False)
        self._clear_data("Nenhum operador carregado.")

    def refresh(self) -> None:
        """Recarrega a lista de operadores a partir do banco de dados."""
        if not SessionContext.has_permission(Permission.USER_MANAGE):
            self._clear_data("Seu perfil de acesso não permite consultar operadores.")
            QMessageBox.warning(
                self,
                "Acesso Restrito",
                "Seu perfil de acesso não permite consultar ou gerenciar operadores.",
            )
            return
        try:
            self.current_users = self.user_service.list_users(include_inactive=True)
        except CooperaDomainError as exc:
            self._clear_data("Seu perfil de acesso não permite consultar operadores.")
            QMessageBox.warning(self, domain_error_title(exc, "Acesso Restrito"), str(exc))
            return
        except Exception as exc:
            self._clear_data("Não foi possível carregar os operadores.")
            QMessageBox.critical(self, "Erro ao Listar Operadores", f"Falha na consulta: {exc}")
            return

        self._filter_table(self.input_search.text())

    def _render_users(self, users: list[UserDTO], *, filtered: bool = False) -> None:
        self.table.clearSelection()
        self.table.setRowCount(len(users))
        for row, u in enumerate(users):
            item_user = QTableWidgetItem(u.username)
            item_user.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            item_user.setData(Qt.ItemDataRole.UserRole, u)

            item_name = QTableWidgetItem(u.full_name)
            item_name.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

            item_role = QTableWidgetItem(u.role_label)
            item_role.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

            item_status = QTableWidgetItem(u.status_label)
            item_status.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter)
            if not u.is_active:
                item_status.setForeground(Qt.GlobalColor.red)
            else:
                item_status.setForeground(Qt.GlobalColor.darkGreen)

            item_last = QTableWidgetItem(u.formatted_last_login)
            item_last.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter)

            change_text = "SIM (Pendente)" if u.must_change_password else "Não"
            item_change = QTableWidgetItem(change_text)
            item_change.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter)
            if u.must_change_password:
                item_change.setForeground(Qt.GlobalColor.darkYellow)

            self.table.setItem(row, 0, item_user)
            self.table.setItem(row, 1, item_name)
            self.table.setItem(row, 2, item_role)
            self.table.setItem(row, 3, item_status)
            self.table.setItem(row, 4, item_last)
            self.table.setItem(row, 5, item_change)

        finalize_table_display(self.table)
        if filtered and not users:
            self.lbl_count.setText("Nenhum operador encontrado para essa busca.")
        elif filtered:
            self.lbl_count.setText(
                f"{len(users)} {plural(len(users), 'operador encontrado', 'operadores encontrados')} "
                f"(de {len(self.current_users)} {plural(len(self.current_users), 'cadastrado', 'cadastrados')})"
            )
        else:
            self.lbl_count.setText(
                f"{len(users)} {plural(len(users), 'operador cadastrado', 'operadores cadastrados')}"
            )
        self._update_action_buttons()

    def _filter_table(self, query: str) -> None:
        clean_q = query.strip().lower()
        if not clean_q:
            self._render_users(self.current_users, filtered=False)
            return

        filtered = [
            u for u in self.current_users
            if clean_q in u.username.lower() or clean_q in u.full_name.lower()
        ]
        self._render_users(filtered, filtered=True)

    def _update_action_buttons(self) -> None:
        can_manage = SessionContext.has_permission(Permission.USER_MANAGE)
        has_selection = self._get_selected_user() is not None
        no_profile = "Seu perfil de acesso não permite gerenciar operadores."
        set_action_state(self.btn_new, can_manage, no_profile)
        reason = no_profile if not can_manage else "Selecione um operador na tabela primeiro."
        set_action_state(self.btn_edit, can_manage and has_selection, reason)
        set_action_state(self.btn_reset, can_manage and has_selection, reason)
        set_action_state(self.btn_toggle_active, can_manage and has_selection, reason)

    def _get_selected_user(self) -> UserDTO | None:
        selection_model = self.table.selectionModel()
        selected_rows = selection_model.selectedRows() if selection_model is not None else []
        if not selected_rows:
            return None
        selected_row = selected_rows[0].row()
        if selected_row < 0 or selected_row >= self.table.rowCount():
            return None
        item = self.table.item(selected_row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _create_user(self) -> None:
        dialog = UserFormDialog(parent=self)
        while dialog.exec() == UserFormDialog.DialogCode.Accepted:
            dto = getattr(dialog, "result_create_dto", None)
            if not dto:
                break
            try:
                self.user_service.create_user(dto)
                QMessageBox.information(self, "Sucesso", f"Operador '{dto.username}' cadastrado com sucesso.")
                self.refresh()
                break
            except CooperaDomainError as err:
                QMessageBox.warning(self, "Não Permitido", str(err))
            except Exception as exc:
                QMessageBox.critical(self, "Erro", f"Não foi possível criar o operador: {exc}")

    def _edit_user(self) -> None:
        user = self._get_selected_user()
        if not user:
            QMessageBox.information(self, "Aviso", "Selecione um operador na tabela para editar.")
            return

        dialog = UserFormDialog(user_dto=user, parent=self)
        while dialog.exec() == UserFormDialog.DialogCode.Accepted:
            dto = getattr(dialog, "result_update_dto", None)
            if not dto:
                break
            try:
                self.user_service.update_user(dto)
                QMessageBox.information(self, "Sucesso", f"Dados do operador '{user.username}' atualizados.")
                self.refresh()
                break
            except (CannotDemoteLastAdminError, CooperaDomainError) as err:
                QMessageBox.warning(self, "Não Permitido", str(err))
            except Exception as exc:
                QMessageBox.critical(self, "Erro", f"Não foi possível atualizar o operador: {exc}")

    def _reset_password(self) -> None:
        user = self._get_selected_user()
        if not user:
            QMessageBox.information(self, "Aviso", "Selecione um operador na tabela para redefinir a senha.")
            return

        dialog = ResetPasswordDialog(target_user=user, parent=self)
        if dialog.exec() == ResetPasswordDialog.DialogCode.Accepted:
            pwd = dialog.temporary_password
            if pwd:
                try:
                    self.user_service.reset_password(user.id, pwd)
                    QMessageBox.information(
                        self,
                        "Senha Redefinida",
                        f"A nova senha temporária para '{user.username}' foi registrada com sucesso.\n"
                        "No próximo acesso, o operador será obrigado a definir uma nova senha.",
                    )
                    self.refresh()
                except CooperaDomainError as err:
                    QMessageBox.warning(self, "Não Permitido", str(err))
                except Exception as exc:
                    QMessageBox.critical(self, "Erro", f"Não foi possível redefinir a senha: {exc}")

    def _toggle_active(self) -> None:
        user = self._get_selected_user()
        if not user:
            QMessageBox.information(self, "Aviso", "Selecione um operador para alterar a situação.")
            return

        action_name = "inativar" if user.is_active else "reativar"
        resp = QMessageBox.question(
            self,
            f"Confirmar {action_name.capitalize()}",
            f"Deseja realmente {action_name} o operador '{user.username}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return

        try:
            if user.is_active:
                self.user_service.deactivate_user(user.id)
                QMessageBox.information(self, "Sucesso", f"Operador '{user.username}' inativado.")
            else:
                self.user_service.activate_user(user.id)
                QMessageBox.information(self, "Sucesso", f"Operador '{user.username}' reativado.")
            self.refresh()
        except CannotDeactivateLastAdminError as err:
            QMessageBox.warning(self, "Ação Bloqueada", str(err))
        except Exception as exc:
            QMessageBox.critical(self, "Erro", f"Não foi possível alterar a situação: {exc}")
