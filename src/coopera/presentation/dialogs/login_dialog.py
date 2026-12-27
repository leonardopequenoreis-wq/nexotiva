# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de autenticação e login de operadores na Nexotiva."""

from __future__ import annotations

import logging

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from coopera.application.auth_service import AuthService
from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.exceptions import AccountLockedError, InvalidCredentialsError
from coopera.presentation.components.brand_logo import BrandLogo
from coopera.presentation.components.password_visibility import (
    create_show_password_checkbox,
    forget_passwords,
)
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.dialogs.force_change_password_dialog import ForceChangePasswordDialog
from coopera.presentation.styles.tokens import ACTIVE_THEME
from coopera.utils.storage_failure import entry_advice

logger = logging.getLogger(__name__)


class LoginDialog(QDialog):
    """Tela modal de identificação e autenticação do operador."""

    def __init__(self, auth_service: AuthService | None = None, parent=None) -> None:
        super().__init__(parent)
        c = ACTIVE_THEME.colors
        t = ACTIVE_THEME.typography
        self.auth_service = auth_service or AuthService()
        self.authenticated_user: UserDTO | None = None
        self._waiting = False

        self.setWindowTitle("Acesso ao Sistema")
        self.setStyleSheet(f"QDialog {{ background-color: {c.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(14)

        # Cabeçalho Institucional Nexotiva
        title_box = QVBoxLayout()
        title_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_box.setSpacing(6)

        self.brand_logo = BrandLogo(
            variant="horizontal_signature",
            height=62,
            accessible_name=f"{config.app_name} — {config.app_subtitle}",
            parent=self,
        )
        title_box.addWidget(self.brand_logo, alignment=Qt.AlignmentFlag.AlignCenter)

        slogan_lbl = QLabel(config.app_slogan)
        slogan_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        slogan_lbl.setStyleSheet(
            f"font-family: {t.tabular_family}; font-size: 12px; color: {c.text_secondary}; background: transparent;"
        )
        title_box.addWidget(slogan_lbl)

        layout.addLayout(title_box)

        # Campos de Entrada
        form_layout = QVBoxLayout()
        form_layout.setSpacing(10)

        lbl_user = QLabel("Nome de Usuário")
        lbl_user.setStyleSheet(
            f"font-size: 12.5px; font-weight: 700; color: {c.text_primary}; background: transparent;"
        )
        self.input_username = QLineEdit()
        self.input_username.setAccessibleName("Nome de Usuário")
        self.input_username.setPlaceholderText("Seu login de operador")
        self.input_username.setStyleSheet(self._input_style())
        lbl_user.setBuddy(self.input_username)
        form_layout.addWidget(lbl_user)
        form_layout.addWidget(self.input_username)

        lbl_pass = QLabel("Senha")
        lbl_pass.setStyleSheet(
            f"font-size: 12.5px; font-weight: 700; color: {c.text_primary}; background: transparent;"
        )
        self.input_password = QLineEdit()
        self.input_password.setAccessibleName("Senha")
        self.input_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_password.setPlaceholderText("Sua senha pessoal")
        self.input_password.setStyleSheet(self._input_style())
        lbl_pass.setBuddy(self.input_password)
        form_layout.addWidget(lbl_pass)
        form_layout.addWidget(self.input_password)

        self.finished.connect(lambda _code: forget_passwords(self))
        self.chk_show_password = create_show_password_checkbox(
            self,
            [self.input_password],
            color=c.text_primary,
        )
        form_layout.addWidget(self.chk_show_password)

        layout.addLayout(form_layout)

        # Botão de Ação
        btn_box = QVBoxLayout()
        btn_box.setSpacing(8)

        self.btn_login = QPushButton("Acessar Sistema")
        self.btn_login.setObjectName("primaryBtn")
        self.btn_login.setDefault(True)
        self.btn_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_login.setStyleSheet(
            f"QPushButton {{ font-family: {t.brand_family}; background-color: {c.brand_surface}; color: {c.on_brand_surface}; "
            "border: none; border-radius: 6px; padding: 10px; font-weight: 700; font-size: 13.5px; }"
            f"QPushButton:hover {{ background-color: {c.brand_surface_hover}; }}"
            f"QPushButton:focus {{ border: 2px solid {c.border_focus}; }}"
        )
        self.btn_login.clicked.connect(self._handle_login)
        btn_box.addWidget(self.btn_login)

        self.btn_exit = QPushButton("Encerrar")
        self.btn_exit.setAutoDefault(False)
        self.btn_exit.setDefault(False)
        self.btn_exit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_exit.setStyleSheet(
            f"QPushButton {{ background-color: transparent; color: {c.text_muted}; border: none; font-size: 12px; padding: 4px; }}"
            f"QPushButton:focus {{ border: 2px solid {c.border_focus}; border-radius: 4px; }}"
        )
        self.btn_exit.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_exit)

        make_dialog_scrollable(
            self,
            layout,
            btn_box,
            preferred_width=450,
            min_width=360,
            min_height=300,
            body_margins=(32, 24, 32, 12),
            footer_margins=(32, 10, 32, 20),
        )

    @staticmethod
    def _input_style() -> str:
        c = ACTIVE_THEME.colors
        return (
            f"QLineEdit {{ border: 1px solid {c.border_control}; border-radius: 6px; padding: 8px 10px; "
            f"font-size: 13px; background-color: {c.bg_card}; color: {c.text_primary}; }}"
            f"QLineEdit:focus {{ border: 2px solid {c.border_focus}; }}"
        )

    def _wait(self, seconds: float) -> None:
        """Espera depois de várias senhas erradas, com a janela respondendo e sem aceitar outra tentativa."""
        controls = (self.input_username, self.input_password, self.btn_login, self.btn_exit)
        label = self.btn_login.text()
        self._waiting = True
        for control in controls:
            control.setEnabled(False)
        self.btn_login.setText("Aguarde...")
        pause = QEventLoop()
        QTimer.singleShot(int(seconds * 1000), pause.quit)
        try:
            pause.exec()
        finally:
            self._waiting = False
            self.btn_login.setText(label)
            for control in controls:
                control.setEnabled(True)

    def reject(self) -> None:
        # Fechar no meio da espera deixaria a conferência da senha terminar com a janela já fechada.
        if not self._waiting:
            super().reject()

    def _handle_login(self) -> None:
        if self._waiting:
            return
        username = self.input_username.text().strip()
        password = self.input_password.text()

        if not username:
            QMessageBox.warning(self, "Aviso", "Por favor, informe seu nome de usuário.")
            self.input_username.setFocus()
            return

        if not password:
            QMessageBox.warning(self, "Aviso", "Por favor, digite sua senha.")
            self.input_password.setFocus()
            return

        try:
            user_dto = self.auth_service.login(username=username, password=password, wait=self._wait)
            self.authenticated_user = user_dto

            if user_dto.must_change_password:
                force_dialog = ForceChangePasswordDialog(
                    username=user_dto.username,
                    auth_service=self.auth_service,
                    parent=self,
                    current_password=password,  # U10 (Inc 225): já conferida no login
                )
                if force_dialog.exec() == QDialog.DialogCode.Accepted:
                    self.authenticated_user = SessionContext.get_current_user()
                    self.accept()
                else:
                    SessionContext.clear()
                    self.authenticated_user = None
                    self.input_password.clear()
                    self.input_password.setFocus()
                    return
            else:
                self.authenticated_user = SessionContext.get_current_user()
                self.accept()

        except InvalidCredentialsError as cred_err:
            QMessageBox.warning(self, "Falha no Acesso", str(cred_err))
            self.input_password.clear()
            self.input_password.setFocus()
        except AccountLockedError as lock_err:
            QMessageBox.critical(
                self,
                "Acesso Bloqueado",
                f"{lock_err}\nPor motivos de segurança, aguarde o tempo indicado antes de tentar novamente.",
            )
            self.input_password.setFocus()  # a espera desligou os campos e tirou o foco
        except Exception as exc:
            logger.exception("Falha inesperada no login.")
            SessionContext.clear()
            self.authenticated_user = None
            reason = f"Não foi possível concluir o login. {entry_advice(exc) or 'Tente novamente.'}"
            QMessageBox.critical(self, "Erro no Acesso", reason)
            self.input_password.clear()
