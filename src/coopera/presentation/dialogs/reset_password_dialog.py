# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo administrativo para redefinição de senha de operador."""

import html

from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from coopera.application.dtos import UserDTO
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.password_visibility import create_show_password_checkbox
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette


class ResetPasswordDialog(QDialog):
    """Modal para o administrador atribuir uma nova senha temporária a um operador."""

    def __init__(self, target_user: UserDTO, parent=None) -> None:
        super().__init__(parent)
        self.target_user = target_user
        self.temporary_password: str | None = None

        self.setWindowTitle(f"Redefinir Senha — {target_user.username}")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)
        layout.setContentsMargins(0, 0, 0, 0)

        # Cabeçalho
        title_box = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setStyleSheet("background: transparent;")
        icon_lbl.setPixmap(load_sidebar_icon("audit", color=palette.primary, size=20).pixmap(20, 20))
        title_lbl = QLabel(f"Redefinir Senha de {target_user.username}")
        title_lbl.setStyleSheet(
            f"font-size: 15px; font-weight: bold; color: {palette.primary_green}; background: transparent;"
        )
        title_box.addWidget(icon_lbl)
        title_box.addWidget(title_lbl)
        title_box.addStretch()
        layout.addLayout(title_box)

        # Aviso
        info_box = QFrame()
        info_box.setObjectName("resetInfoBox")
        info_box.setStyleSheet(
            f"QFrame#resetInfoBox {{ background-color: {palette.warning_bg}; "
            f"border-left: 4px solid {palette.warning_amber}; border-radius: 6px; padding: 10px; }}"
        )
        info_layout = QVBoxLayout(info_box)
        info_layout.setContentsMargins(8, 6, 8, 6)
        info_text = QLabel(
            f"Defina uma nova senha temporária para <b>{html.escape(target_user.full_name)}</b>. "
            "No próximo login, o operador será compulsoriamente orientado a criar uma nova senha pessoal."
        )
        info_text.setStyleSheet("font-size: 12px; color: #78350F; background: transparent; border: none;")
        info_text.setWordWrap(True)
        info_layout.addWidget(info_text)
        layout.addWidget(info_box)

        # Formulário
        form_layout = QVBoxLayout()
        form_layout.setSpacing(10)

        lbl_pass = QLabel("Nova Senha Temporária (mínimo de 10 caracteres) *")
        lbl_pass.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.input_password = QLineEdit()
        self.input_password.setAccessibleName("Nova Senha Temporária")
        self.input_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_password.setPlaceholderText("Defina a senha temporária")
        self.input_password.setStyleSheet(self._input_style())
        lbl_pass.setBuddy(self.input_password)
        form_layout.addWidget(lbl_pass)
        form_layout.addWidget(self.input_password)

        lbl_confirm = QLabel("Confirmar Senha Temporária *")
        lbl_confirm.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.input_confirm = QLineEdit()
        self.input_confirm.setAccessibleName("Confirmar Senha Temporária")
        self.input_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_confirm.setPlaceholderText("Repita a senha temporária")
        self.input_confirm.setStyleSheet(self._input_style())
        lbl_confirm.setBuddy(self.input_confirm)
        form_layout.addWidget(lbl_confirm)
        form_layout.addWidget(self.input_confirm)

        self.chk_show_password = create_show_password_checkbox(
            self,
            [self.input_password, self.input_confirm],
        )
        form_layout.addWidget(self.chk_show_password)

        layout.addLayout(form_layout)

        # Botões
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_cancel)

        self.btn_submit = QPushButton("Gravar Senha Temporária")
        self.btn_submit.setObjectName("primaryBtn")
        self.btn_submit.setDefault(True)
        self.btn_submit.clicked.connect(self._handle_submit)
        btn_box.addWidget(self.btn_submit)

        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_box,
            preferred_width=460,
            min_width=380,
            min_height=280,
            body_margins=(24, 18, 24, 14),
            footer_margins=(24, 10, 24, 16),
        )

    @staticmethod
    def _input_style() -> str:
        return (
            f"QLineEdit {{ border: 1px solid {palette.border_control}; border-radius: 6px; padding: 7px 10px; font-size: 13px; background-color: {palette.bg_card}; color: {palette.text_primary}; }}"
            f"QLineEdit:focus {{ border: 2px solid {palette.border_focus}; }}"
        )

    def _handle_submit(self) -> None:
        password = self.input_password.text()
        confirm = self.input_confirm.text()

        if len(password) < 10:
            QMessageBox.warning(self, "Aviso", "A senha temporária deve possuir no mínimo 10 caracteres.")
            self.input_password.setFocus()
            return

        if password != confirm:
            QMessageBox.warning(self, "Aviso", "A confirmação da senha não coincide.")
            self.input_confirm.setFocus()
            return

        self.temporary_password = password
        self.accept()
