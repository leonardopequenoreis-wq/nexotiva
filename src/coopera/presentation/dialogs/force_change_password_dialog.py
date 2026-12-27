# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo compulsório para alteração de senha de operador no primeiro acesso ou após redefinição."""

import html
import logging

from PySide6.QtCore import Qt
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

from coopera.application.auth_service import AuthService
from coopera.domain.exceptions import (
    AccountLockedError,
    InvalidCredentialsError,
    ValidationError,
    WeakPasswordError,
)
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.password_visibility import (
    create_show_password_checkbox,
    forget_passwords,
)
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette
from coopera.utils.storage_failure import storage_advice

logger = logging.getLogger(__name__)


class ForceChangePasswordDialog(QDialog):
    """Modal de alteração de senha mandatória para operadores com flag must_change_password."""

    def __init__(
        self,
        username: str,
        auth_service: AuthService | None = None,
        parent=None,
        *,
        current_password: str | None = None,
    ) -> None:
        """``current_password``: a senha temporária que o login acabou de conferir (U10, Inc 225).

        Com ela, o campo "Senha Atual" some: pedir de novo a senha digitada segundos antes só
        atrapalhava. O serviço continua conferindo essa senha na troca, como antes.
        """
        super().__init__(parent)
        self.username = username
        self._known_current_password = current_password or None
        self.auth_service = auth_service or AuthService()
        self.password_changed_successfully = False

        self.setWindowTitle("Alteração Obrigatória de Senha")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        # Impede fechar pelo 'X' sem concluir
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowCloseButtonHint)

        layout = QVBoxLayout()
        layout.setSpacing(14)
        layout.setContentsMargins(0, 0, 0, 0)

        # Cabeçalho
        title_box = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setStyleSheet("background: transparent;")
        icon_lbl.setPixmap(load_sidebar_icon("audit", color=palette.primary, size=20).pixmap(20, 20))
        title_lbl = QLabel("Definição de Nova Senha")
        title_lbl.setStyleSheet(
            f"font-size: 16px; font-weight: bold; color: {palette.primary_green}; background: transparent;"
        )
        title_box.addWidget(icon_lbl)
        title_box.addWidget(title_lbl)
        title_box.addStretch()
        layout.addLayout(title_box)

        # Aviso
        info_box = QFrame()
        info_box.setObjectName("forceChangeInfoBox")
        info_box.setStyleSheet(
            f"QFrame#forceChangeInfoBox {{ background-color: {palette.warning_bg}; "
            f"border-left: 4px solid {palette.warning_amber}; border-radius: 6px; padding: 10px; }}"
        )
        info_layout = QVBoxLayout(info_box)
        info_layout.setContentsMargins(8, 6, 8, 6)
        info_text = QLabel(
            f"Olá, <b>{html.escape(self.username)}</b>. Por razões de segurança, você deve definir uma nova senha "
            "pessoal antes de acessar as rotinas da cooperativa."
        )
        info_text.setStyleSheet("font-size: 12px; color: #78350F; background: transparent; border: none;")
        info_text.setWordWrap(True)
        info_layout.addWidget(info_text)
        layout.addWidget(info_box)

        # Formulário
        form_layout = QVBoxLayout()
        form_layout.setSpacing(10)

        # Senha Atual / Temporária
        lbl_old = QLabel("Senha Atual (ou Temporária) *")
        lbl_old.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.input_old = QLineEdit()
        self.input_old.setAccessibleName("Senha Atual ou Temporária")
        self.input_old.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_old.setPlaceholderText("Digite a senha usada para entrar agora")
        self.input_old.setStyleSheet(self._input_style())
        lbl_old.setBuddy(self.input_old)
        form_layout.addWidget(lbl_old)
        form_layout.addWidget(self.input_old)
        self.lbl_old = lbl_old
        if self._known_current_password is not None:
            lbl_old.hide()
            self.input_old.hide()

        # Nova Senha
        lbl_new = QLabel("Nova Senha Pessoal (mínimo de 10 caracteres) *")
        lbl_new.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.input_new = QLineEdit()
        self.input_new.setAccessibleName("Nova Senha Pessoal")
        self.input_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_new.setPlaceholderText("Defina sua nova senha definitiva")
        self.input_new.setStyleSheet(self._input_style())
        lbl_new.setBuddy(self.input_new)
        form_layout.addWidget(lbl_new)
        form_layout.addWidget(self.input_new)

        # Confirmação
        lbl_confirm = QLabel("Confirmar Nova Senha *")
        lbl_confirm.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;")
        self.input_confirm = QLineEdit()
        self.input_confirm.setAccessibleName("Confirmar Nova Senha")
        self.input_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_confirm.setPlaceholderText("Repita a nova senha")
        self.input_confirm.setStyleSheet(self._input_style())
        lbl_confirm.setBuddy(self.input_confirm)
        form_layout.addWidget(lbl_confirm)
        form_layout.addWidget(self.input_confirm)

        self.finished.connect(self._forget_passwords)
        self.chk_show_password = create_show_password_checkbox(
            self,
            [self.input_old, self.input_new, self.input_confirm],
        )
        form_layout.addWidget(self.chk_show_password)

        layout.addLayout(form_layout)

        # Botões
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        self.btn_cancel = QPushButton("Cancelar e Sair")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_cancel)

        self.btn_submit = QPushButton("Gravar Nova Senha")
        self.btn_submit.setObjectName("primaryBtn")
        self.btn_submit.setDefault(True)
        self.btn_submit.clicked.connect(self._handle_submit)
        btn_box.addWidget(self.btn_submit)

        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_box,
            preferred_width=490,
            min_width=380,
            min_height=300,
            body_margins=(24, 20, 24, 16),
            footer_margins=(24, 10, 24, 16),
        )

    @staticmethod
    def _input_style() -> str:
        return (
            f"QLineEdit {{ border: 1px solid {palette.border_control}; border-radius: 6px; padding: 7px 10px; font-size: 13px; background-color: {palette.bg_card}; color: {palette.text_primary}; }}"
            f"QLineEdit:focus {{ border: 2px solid {palette.border_focus}; }}"
        )

    def _forget_passwords(self, _code: int = 0) -> None:
        self._known_current_password = None
        forget_passwords(self)

    def reject(self) -> None:
        """Botão, Esc e fechar a janela passam por aqui: sem senha nova, a sessão termina e fica na auditoria."""
        self.auth_service.logout()  # sem sessão aberta (limite de tentativas), não registra de novo
        super().reject()

    def _handle_submit(self) -> None:
        old_pwd = self._known_current_password or self.input_old.text()
        new_pwd = self.input_new.text()
        confirm_pwd = self.input_confirm.text()

        if not old_pwd:
            QMessageBox.warning(self, "Aviso", "Por favor, informe sua senha atual.")
            self.input_old.setFocus()
            return

        if len(new_pwd) < 10:
            QMessageBox.warning(
                self,
                "Senha Fraca",
                "A nova senha deve possuir pelo menos 10 caracteres. Frases com espaços são permitidas.",
            )
            self.input_new.setFocus()
            return

        if new_pwd != confirm_pwd:
            QMessageBox.warning(self, "Aviso", "A confirmação da nova senha não coincide.")
            self.input_confirm.setFocus()
            return

        try:
            self.auth_service.change_own_password(current_password=old_pwd, new_password=new_pwd)
            self.password_changed_successfully = True
            QMessageBox.information(
                self,
                "Senha Atualizada",
                "Sua senha foi atualizada com sucesso!\nO acesso ao sistema está liberado.",
            )
            self.accept()
        except AccountLockedError as lock_err:
            # N11 (Inc 172): o limite de tentativas encerrou a sessão; volta para o login.
            QMessageBox.critical(
                self,
                "Acesso Bloqueado",
                f"{lock_err}\nA sessão foi encerrada. Entre de novo depois do tempo indicado.",
            )
            self.reject()
        except InvalidCredentialsError:
            QMessageBox.warning(self, "Erro", "A senha atual informada está incorreta.")
            self.input_old.setFocus()
        except (WeakPasswordError, ValidationError) as val_err:
            QMessageBox.warning(self, "Senha Inválida", str(val_err))
        except Exception as exc:
            logger.exception("Falha inesperada na troca de senha.")
            QMessageBox.critical(
                self,
                "Erro",
                f"Não foi possível atualizar a senha. {storage_advice(exc) or 'Encerre a sessão e tente novamente.'}",
            )
