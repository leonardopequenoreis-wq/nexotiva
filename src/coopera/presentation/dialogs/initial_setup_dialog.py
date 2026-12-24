# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de configuração inicial e cadastro do primeiro Administrador da Nexotiva.

Exibido exclusivamente em instalações novas (onde nenhum usuário jamais foi cadastrado).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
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
from coopera.application.cooperative_service import (
    VALID_BRAZILIAN_UFS,
    CooperativeService,
    CooperativeUpdateDTO,
)
from coopera.application.dtos import UserDTO
from coopera.application.save_watch import SaveWatch
from coopera.config import config
from coopera.domain.exceptions import ValidationError, WeakPasswordError
from coopera.presentation.components.brand_logo import BrandLogo
from coopera.presentation.components.password_visibility import (
    create_show_password_checkbox,
    forget_passwords,
)
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.components.screen_feedback import NOT_SAVED, plain_reason
from coopera.presentation.styles.tokens import ACTIVE_THEME


class InitialSetupDialog(QDialog):
    """Assistente de inicialização para cadastro seguro do primeiro Administrador."""

    def __init__(
        self,
        auth_service: AuthService | None = None,
        parent=None,
        *,
        cooperative_service: CooperativeService | None = None,
    ) -> None:
        """``cooperative_service``: quando informado, o assistente também pede o nome da cooperativa.

        U3 (Inc 225): sem isto o sistema abria com "Minha Cooperativa" no cabeçalho e o nome só
        podia ser trocado num menu que pouca gente encontra.
        """
        super().__init__(parent)
        c = ACTIVE_THEME.colors
        t = ACTIVE_THEME.typography
        self.auth_service = auth_service or AuthService()
        self.cooperative_service = cooperative_service
        self.created_admin: UserDTO | None = None

        self.setWindowTitle("Configuração Inicial")
        self.setStyleSheet(f"QDialog {{ background-color: {c.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(12)

        # Cabeçalho Nexotiva
        title_box = QHBoxLayout()
        title_box.setSpacing(12)
        self.brand_symbol = BrandLogo(
            variant="symbol",
            height=38,
            accessible_name=f"Símbolo {config.app_name}",
            parent=self,
        )
        title_lbl = QLabel(f"Bem-vindo à {config.app_name}")
        title_lbl.setStyleSheet(
            f"font-family: {t.brand_family}; font-size: 19px; font-weight: 700; color: {c.primary}; background: transparent;"
        )
        title_box.addWidget(self.brand_symbol)
        title_box.addWidget(title_lbl)
        title_box.addStretch()
        layout.addLayout(title_box)

        # Caixa explicativa
        info_box = QFrame()
        info_box.setObjectName("setupInfoBox")
        info_box.setStyleSheet(
            f"QFrame#setupInfoBox {{ background-color: {c.primary_light}; "
            f"border-left: 4px solid {c.primary}; border-radius: 8px; padding: 10px; }}"
        )
        info_layout = QVBoxLayout(info_box)
        info_layout.setContentsMargins(8, 6, 8, 6)
        info_text = QLabel(
            "<b>Primeira Inicialização do Sistema</b><br>"
            "Para iniciar o uso da cooperativa, defina os dados do primeiro <b>Administrador</b> responsável. "
            "Esta conta terá acesso integral a todas as operações de gestão e segurança."
        )
        info_text.setStyleSheet(
            f"font-size: 12.5px; color: {c.primary_dark}; background: transparent; border: none;"
        )
        info_text.setWordWrap(True)
        info_layout.addWidget(info_text)
        layout.addWidget(info_box)

        # Formulário
        form_layout = QVBoxLayout()
        form_layout.setSpacing(10)

        # U3 (Inc 225): dados da cooperativa, só quando o assistente sabe gravá-los.
        self.input_coop_name: QLineEdit | None = None
        self.input_coop_city: QLineEdit | None = None
        self.combo_coop_state: QComboBox | None = None
        if self.cooperative_service is not None:
            label_style = (
                f"font-size: 12.5px; font-weight: 700; color: {c.text_primary}; background: transparent;"
            )
            lbl_coop = QLabel("Nome da Cooperativa *")
            lbl_coop.setStyleSheet(label_style)
            self.input_coop_name = QLineEdit()
            self.input_coop_name.setAccessibleName("Nome da Cooperativa")
            self.input_coop_name.setPlaceholderText("Ex: Cooperativa Mista do Arapiuns")
            self.input_coop_name.setStyleSheet(self._input_style())
            lbl_coop.setBuddy(self.input_coop_name)
            form_layout.addWidget(lbl_coop)
            form_layout.addWidget(self.input_coop_name)

            lbl_place = QLabel("Cidade e UF da Cooperativa")
            lbl_place.setStyleSheet(label_style)
            place_row = QHBoxLayout()
            place_row.setSpacing(8)
            self.input_coop_city = QLineEdit()
            self.input_coop_city.setAccessibleName("Cidade da Cooperativa")
            self.input_coop_city.setPlaceholderText("Ex: Santarém")
            self.input_coop_city.setStyleSheet(self._input_style())
            lbl_place.setBuddy(self.input_coop_city)
            self.combo_coop_state = QComboBox()
            self.combo_coop_state.setAccessibleName("UF da Cooperativa")
            self.combo_coop_state.addItem("— UF —", "")
            for uf in sorted(VALID_BRAZILIAN_UFS):
                self.combo_coop_state.addItem(uf, uf)
            place_row.addWidget(self.input_coop_city, 1)
            place_row.addWidget(self.combo_coop_state)
            form_layout.addWidget(lbl_place)
            form_layout.addLayout(place_row)

        lbl_name = QLabel("Nome Completo do Responsável *")
        lbl_name.setStyleSheet(
            f"font-size: 12.5px; font-weight: 700; color: {c.text_primary}; background: transparent;"
        )
        self.input_full_name = QLineEdit()
        self.input_full_name.setAccessibleName("Nome Completo do Responsável")
        self.input_full_name.setPlaceholderText("Ex: Maria Francisca dos Santos")
        self.input_full_name.setStyleSheet(self._input_style())
        lbl_name.setBuddy(self.input_full_name)
        form_layout.addWidget(lbl_name)
        form_layout.addWidget(self.input_full_name)

        lbl_user = QLabel("Nome de Usuário (Login) *")
        lbl_user.setStyleSheet(
            f"font-size: 12.5px; font-weight: 700; color: {c.text_primary}; background: transparent;"
        )
        self.input_username = QLineEdit()
        self.input_username.setAccessibleName("Nome de Usuário (Login)")
        self.input_username.setPlaceholderText("Ex: maria.santos ou admin")
        self.input_username.setStyleSheet(self._input_style())
        lbl_user.setBuddy(self.input_username)
        form_layout.addWidget(lbl_user)
        form_layout.addWidget(self.input_username)

        lbl_pass = QLabel("Senha de Acesso (mínimo de 10 caracteres) *")
        lbl_pass.setStyleSheet(
            f"font-size: 12.5px; font-weight: 700; color: {c.text_primary}; background: transparent;"
        )
        self.input_password = QLineEdit()
        self.input_password.setAccessibleName("Senha de Acesso")
        self.input_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_password.setPlaceholderText("Defina uma senha ou frase-senha segura")
        self.input_password.setStyleSheet(self._input_style())
        lbl_pass.setBuddy(self.input_password)
        form_layout.addWidget(lbl_pass)
        form_layout.addWidget(self.input_password)

        lbl_confirm = QLabel("Confirmar Senha *")
        lbl_confirm.setStyleSheet(
            f"font-size: 12.5px; font-weight: 700; color: {c.text_primary}; background: transparent;"
        )
        self.input_confirm = QLineEdit()
        self.input_confirm.setAccessibleName("Confirmar Senha")
        self.input_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_confirm.setPlaceholderText("Repita a senha informada acima")
        self.input_confirm.setStyleSheet(self._input_style())
        lbl_confirm.setBuddy(self.input_confirm)
        form_layout.addWidget(lbl_confirm)
        form_layout.addWidget(self.input_confirm)

        self.finished.connect(lambda _code: forget_passwords(self))
        self.chk_show_password = create_show_password_checkbox(
            self,
            [self.input_password, self.input_confirm],
            color=c.text_primary,
        )
        form_layout.addWidget(self.chk_show_password)

        layout.addLayout(form_layout)

        tip_lbl = QLabel(
            "Dica: Você pode usar uma frase com espaços (ex: <i>castanha do pará safra 2026</i>)."
        )
        tip_lbl.setStyleSheet(
            f"font-size: 12px; color: {c.text_muted}; background: transparent;"
        )
        layout.addWidget(tip_lbl)

        # Botões de Ação
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setAccessibleName("Cancelar configuração inicial")
        self.btn_cancel.setStyleSheet(
            f"QPushButton {{ font-family: {t.brand_family}; background-color: {c.bg_main}; color: {c.text_secondary}; "
            f"border: 1px solid {c.border_control}; border-radius: 6px; padding: 10px 18px; font-weight: 600; font-size: 13px; }}"
            f"QPushButton:focus {{ border: 2px solid {c.border_focus}; }}"
        )
        self.btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_cancel)

        self.btn_submit = QPushButton("Criar Administrador e Iniciar")
        self.btn_submit.setDefault(True)
        self.btn_submit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_submit.setAccessibleName("Criar Administrador e Iniciar")
        self.btn_submit.setStyleSheet(
            f"QPushButton {{ font-family: {t.brand_family}; background-color: {c.brand_surface}; color: {c.on_brand_surface}; "
            "border: none; border-radius: 6px; padding: 10px 22px; font-weight: 700; font-size: 13px; }"
            f"QPushButton:hover {{ background-color: {c.brand_surface_hover}; }}"
            f"QPushButton:focus {{ border: 2px solid {c.border_focus}; }}"
        )
        self.btn_submit.clicked.connect(self._handle_submit)
        btn_box.addWidget(self.btn_submit)

        make_dialog_scrollable(
            self,
            layout,
            btn_box,
            preferred_width=540,
            min_width=400,
            min_height=320,
            body_margins=(28, 22, 28, 14),
            footer_margins=(28, 12, 28, 18),
        )

    def _save_cooperative(self, coop_name: str) -> None:
        """Grava nome, cidade e UF da cooperativa logo após criar o Administrador (U3, Inc 225).

        Uma falha aqui não desfaz o Administrador: o aviso explica onde completar depois.
        """
        if self.cooperative_service is None or not coop_name:
            return
        city = self.input_coop_city.text().strip() if self.input_coop_city is not None else ""
        state = self.combo_coop_state.currentData() if self.combo_coop_state is not None else ""
        try:
            self.cooperative_service.update_cooperative(
                CooperativeUpdateDTO(trade_name=coop_name, city=city or None, state=state or None)
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Dados da Cooperativa",
                "O Administrador foi criado, mas os dados da cooperativa não foram gravados:\n"
                f"{plain_reason(exc, 'Falha inesperada.')}\n\nVocê pode completá-los depois, no botão “Configurar”, ao lado do nome da cooperativa no topo da tela.",
            )

    @staticmethod
    def _input_style() -> str:
        c = ACTIVE_THEME.colors
        return (
            f"QLineEdit {{ border: 1px solid {c.border_control}; border-radius: 6px; padding: 8px 10px; "
            f"min-height: 20px; font-size: 13px; background-color: {c.bg_card}; color: {c.text_primary}; }}"
            f"QLineEdit:focus {{ border: 2px solid {c.border_focus}; }}"
        )

    def _handle_submit(self) -> None:
        full_name = self.input_full_name.text().strip()
        username = self.input_username.text().strip()
        password = self.input_password.text()
        confirm = self.input_confirm.text()

        coop_name = self.input_coop_name.text().strip() if self.input_coop_name is not None else ""
        if self.input_coop_name is not None and len(coop_name) < 2:
            QMessageBox.warning(self, "Aviso", "Por favor, informe o nome da cooperativa.")
            self.input_coop_name.setFocus()
            return

        if not full_name:
            QMessageBox.warning(self, "Aviso", "Por favor, informe o nome completo do responsável.")
            self.input_full_name.setFocus()
            return

        if not username:
            QMessageBox.warning(self, "Aviso", "Por favor, informe um nome de usuário para login.")
            self.input_username.setFocus()
            return

        if len(password) < 10:
            QMessageBox.warning(
                self,
                "Senha Fraca",
                "A senha deve possuir pelo menos 10 caracteres. Você pode usar frases-senha com espaços.",
            )
            self.input_password.setFocus()
            return

        if password != confirm:
            QMessageBox.warning(self, "Aviso", "A confirmação de senha não coincide com a senha digitada.")
            self.input_confirm.setFocus()
            return

        watch = SaveWatch()
        try:
            admin_dto = self.auth_service.bootstrap_first_admin(
                full_name=full_name,
                username=username,
                password=password,
            )
            self.created_admin = admin_dto
            self._save_cooperative(coop_name)
            QMessageBox.information(
                self,
                "Configuração Concluída",
                f"Administrador '{admin_dto.username}' cadastrado com sucesso!\n"
                "O sistema está pronto para uso.",
            )
            self.accept()
        except (WeakPasswordError, ValidationError) as val_err:
            QMessageBox.warning(self, "Erro de Validação", str(val_err))
        except Exception as exc:
            if watch.saved():
                reason = plain_reason(
                    exc,
                    "O Administrador já foi criado. Feche o programa, abra outra vez e entre com o usuário e a "
                    "senha que você acabou de criar.",
                )
            else:
                reason = f"Não foi possível concluir o cadastro. {plain_reason(exc, NOT_SAVED)}"
            QMessageBox.critical(self, "Erro na Inicialização", reason)
