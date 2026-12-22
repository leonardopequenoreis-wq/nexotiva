# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo para criação e edição de operadores do sistema."""

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from coopera.application.dtos import UserCreateDTO, UserDTO, UserUpdateDTO
from coopera.domain.value_objects import UserRole
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.password_visibility import create_show_password_checkbox
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette

_EMPTY_ROLE_DESCRIPTION = "Escolha um perfil acima para ver o que esse operador poderá fazer."
_ROLE_DESCRIPTIONS: dict[UserRole, str] = {
    UserRole.ADMINISTRADOR: (
        "Acesso completo ao sistema, incluindo operadores, cópias de segurança, auditoria e configurações."
    ),
    UserRole.GESTOR: (
        "Gerencia cadastros, produção, vendas, financeiro, relatórios e sincronização, sem gerenciar operadores nem backups."
    ),
    UserRole.FINANCEIRO: (
        "Controla vendas, fluxo de caixa, títulos, custos, indicadores e relatórios; apenas consulta cooperados e produção."
    ),
    UserRole.TECNICO: (
        "Registra cooperados, produção, recebimentos e estoque em campo; sem acesso ao financeiro nem à administração."
    ),
    UserRole.CONSULTA: (
        "Apenas visualiza telas e relatórios para acompanhamento, sem permissão para cadastrar, alterar ou excluir dados."
    ),
}


class UserFormDialog(QDialog):
    """Formulário para cadastrar ou editar os dados de um operador."""

    def __init__(self, user_dto: UserDTO | None = None, parent=None) -> None:
        super().__init__(parent)
        self.user_dto = user_dto
        self.is_edit_mode = user_dto is not None

        title = "Editar Operador" if self.is_edit_mode else "Novo Operador do Sistema"
        self.setWindowTitle(title)
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(12)

        # Cabeçalho
        title_box = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setStyleSheet("background: transparent;")
        icon_lbl.setPixmap(load_sidebar_icon("users", color=palette.primary, size=20).pixmap(20, 20))
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            f"font-size: 16px; font-weight: bold; color: {palette.primary_green}; background: transparent;"
        )
        title_box.addWidget(icon_lbl)
        title_box.addWidget(title_lbl)
        title_box.addStretch()
        layout.addLayout(title_box)

        # Campos do Formulário
        form_layout = QVBoxLayout()
        form_layout.setSpacing(10)

        # Nome Completo
        lbl_name = QLabel("Nome Completo *")
        lbl_name.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.input_full_name = QLineEdit()
        self.input_full_name.setAccessibleName("Nome Completo")
        self.input_full_name.setPlaceholderText("Ex: João da Silva Santos")
        self.input_full_name.setStyleSheet(self._input_style())
        lbl_name.setBuddy(self.input_full_name)
        if self.is_edit_mode and self.user_dto:
            self.input_full_name.setText(self.user_dto.full_name)
        form_layout.addWidget(lbl_name)
        form_layout.addWidget(self.input_full_name)

        # Nome de Usuário / Login
        lbl_user = QLabel("Nome de Usuário (Login) *")
        lbl_user.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.input_username = QLineEdit()
        self.input_username.setAccessibleName("Nome de Usuário (Login)")
        self.input_username.setPlaceholderText("Ex: joao.silva")
        self.input_username.setStyleSheet(self._input_style())
        lbl_user.setBuddy(self.input_username)
        if self.is_edit_mode and self.user_dto:
            self.input_username.setText(self.user_dto.username)
            self.input_username.setEnabled(False)  # Login não é alterado após cadastro
        form_layout.addWidget(lbl_user)
        form_layout.addWidget(self.input_username)

        # Perfil de Acesso
        lbl_role = QLabel("Perfil de Acesso (Função) *")
        lbl_role.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.combo_role = QComboBox()
        self.combo_role.setAccessibleName("Perfil de Acesso")
        lbl_role.setBuddy(self.combo_role)
        self.roles_map = [
            (UserRole.ADMINISTRADOR, "Administrador (Acesso Pleno & Segurança)"),
            (UserRole.GESTOR, "Gestor Geral (Operações & Relatórios)"),
            (UserRole.FINANCEIRO, "Financeiro (Fluxo de Caixa & Vendas)"),
            (UserRole.TECNICO, "Técnico de Campo (Cooperados & Produção)"),
            (UserRole.CONSULTA, "Consulta (Somente Leitura)"),
        ]
        self.combo_role.addItem("Selecione o perfil...", None)
        for role_enum, label in self.roles_map:
            self.combo_role.addItem(label, role_enum)

        if self.is_edit_mode and self.user_dto:
            role_idx = self.combo_role.findData(self.user_dto.role)
            if role_idx >= 0:
                self.combo_role.setCurrentIndex(role_idx)

        self.lbl_role_description = QLabel()
        self.lbl_role_description.setAccessibleName("Descrição do perfil de acesso selecionado")
        self.lbl_role_description.setWordWrap(True)
        self.lbl_role_description.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent;"
        )
        self.combo_role.currentIndexChanged.connect(self._update_role_description)
        self._update_role_description()

        form_layout.addWidget(lbl_role)
        form_layout.addWidget(self.combo_role)
        form_layout.addWidget(self.lbl_role_description)

        # Campos específicos para Novo Usuário
        self.chk_show_password: QCheckBox | None = None
        if not self.is_edit_mode:
            lbl_pass = QLabel("Senha Temporária Inicial (mínimo de 10 caracteres) *")
            lbl_pass.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
            self.input_password = QLineEdit()
            self.input_password.setAccessibleName("Senha Temporária Inicial")
            self.input_password.setEchoMode(QLineEdit.EchoMode.Password)
            self.input_password.setPlaceholderText("Defina uma senha para o primeiro acesso")
            self.input_password.setStyleSheet(self._input_style())
            lbl_pass.setBuddy(self.input_password)
            form_layout.addWidget(lbl_pass)
            form_layout.addWidget(self.input_password)

            lbl_confirm = QLabel("Confirmar Senha Inicial *")
            lbl_confirm.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
            self.input_confirm = QLineEdit()
            self.input_confirm.setAccessibleName("Confirmar Senha Inicial")
            self.input_confirm.setEchoMode(QLineEdit.EchoMode.Password)
            self.input_confirm.setPlaceholderText("Repita a senha inicial")
            self.input_confirm.setStyleSheet(self._input_style())
            lbl_confirm.setBuddy(self.input_confirm)
            form_layout.addWidget(lbl_confirm)
            form_layout.addWidget(self.input_confirm)

            self.chk_show_password = create_show_password_checkbox(
                self,
                [self.input_password, self.input_confirm],
            )
            form_layout.addWidget(self.chk_show_password)

            self.check_must_change = QCheckBox("Exigir alteração de senha no primeiro login")
            self.check_must_change.setAccessibleName("Exigir alteração de senha no primeiro login")
            self.check_must_change.setChecked(True)
            self.check_must_change.setStyleSheet(f"color: {palette.text_primary}; font-size: 12px;")
            form_layout.addWidget(self.check_must_change)
        else:
            # Em edição: opção de inativar/ativar
            self.check_active = QCheckBox("Operador Ativo no Sistema")
            self.check_active.setAccessibleName("Operador Ativo no Sistema")
            self.check_active.setChecked(self.user_dto.is_active if self.user_dto else True)
            self.check_active.setStyleSheet(f"color: {palette.text_primary}; font-size: 12px;")
            form_layout.addWidget(self.check_active)

        layout.addLayout(form_layout)

        # Botões de Ação
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Salvar Operador")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self._handle_save)
        btn_box.addWidget(self.btn_save)

        make_dialog_scrollable(
            self,
            layout,
            btn_box,
            preferred_width=480,
            min_width=380,
            min_height=300,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 12, 24, 16),
        )

    @staticmethod
    def _input_style() -> str:
        return (
            f"QLineEdit {{ border: 1px solid {palette.border_control}; border-radius: 6px; padding: 7px 10px; font-size: 13px; background-color: {palette.bg_card}; color: {palette.text_primary}; }}"
            f"QLineEdit:focus {{ border: 2px solid {palette.border_focus}; }}"
            f"QLineEdit:disabled {{ background-color: #F1F5F9; color: {palette.text_muted}; border-color: {palette.border}; }}"
        )

    def _update_role_description(self) -> None:
        selected_role = self.combo_role.currentData()
        if selected_role is None:
            self.lbl_role_description.setText(_EMPTY_ROLE_DESCRIPTION)
            return
        try:
            role_enum = UserRole(selected_role)
        except ValueError:
            self.lbl_role_description.setText(_EMPTY_ROLE_DESCRIPTION)
            return
        self.lbl_role_description.setText(_ROLE_DESCRIPTIONS.get(role_enum, _EMPTY_ROLE_DESCRIPTION))

    def _handle_save(self) -> None:
        full_name = self.input_full_name.text().strip()
        username = self.input_username.text().strip()
        selected_role = self.combo_role.currentData()

        if not full_name:
            QMessageBox.warning(self, "Aviso", "Por favor, informe o nome completo do operador.")
            self.input_full_name.setFocus()
            return

        if not username:
            QMessageBox.warning(self, "Aviso", "Por favor, informe o nome de usuário (login).")
            self.input_username.setFocus()
            return

        if selected_role is None:
            QMessageBox.warning(
                self,
                "Perfil Obrigatório",
                "Por favor, selecione o perfil de acesso do operador antes de salvar.",
            )
            self.combo_role.setFocus()
            return

        role = UserRole(selected_role)

        if not self.is_edit_mode:
            password = self.input_password.text()
            confirm = self.input_confirm.text()

            if len(password) < 10:
                QMessageBox.warning(
                    self,
                    "Senha Fraca",
                    "A senha inicial deve possuir no mínimo 10 caracteres.",
                )
                self.input_password.setFocus()
                return

            if password != confirm:
                QMessageBox.warning(self, "Aviso", "A confirmação de senha não confere.")
                self.input_confirm.setFocus()
                return

            self.result_create_dto = UserCreateDTO(
                username=username,
                full_name=full_name,
                password=password,
                role=role,
                must_change_password=self.check_must_change.isChecked(),
            )
        else:
            if not self.user_dto:
                return
            self.result_update_dto = UserUpdateDTO(
                id=self.user_dto.id,
                full_name=full_name,
                role=role,
                is_active=self.check_active.isChecked(),
            )

        self.accept()
