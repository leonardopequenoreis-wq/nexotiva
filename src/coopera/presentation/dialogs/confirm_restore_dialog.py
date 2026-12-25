# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de confirmação de segurança para restauração de cópia de segurança."""

from html import escape
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from coopera.application.dtos import RestoreAccountsDTO, format_backup_datetime
from coopera.application.restore_coordinator import RestoreConsultModeDTO
from coopera.application.sync.recovery_guidance import BTN_RELEASE
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.password_visibility import create_show_password_checkbox
from coopera.presentation.components.responsive_layout import (
    DialogScrollArea,
    fit_dialog_to_rect,
    get_available_screen_rect,
    install_responsive_dialog_fit,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import plural


def accounts_text(users: int | None, admins: int | None) -> str:
    """Ex.: "2 ativos, 1 administrador"."""
    if users is None or admins is None:
        return "Não foi possível contar"
    ativos = "1 ativo" if users == 1 else f"{users} ativos"
    adm = "1 administrador" if admins == 1 else f"{admins} administradores"
    return f"{ativos}, {adm}"


def consult_mode_text(mode: RestoreConsultModeDTO) -> str:
    """O que acontece com os lançamentos depois de restaurar **esta** cópia."""
    if mode.required is False:
        return (
            "<b>Depois da restauração:</b> esta cópia não participa da sincronização. O programa volta a "
            "aceitar lançamentos assim que você entrar de novo."
        )
    if mode.required is None:
        return (
            "<b>Depois da restauração:</b> não foi possível conferir se esta cópia participa da "
            "sincronização. Se participar, o programa abre em modo de consulta, sem novos lançamentos, até "
            "concluir a recuperação em Sincronização."
        )
    text = (
        "<b>Depois da restauração, o programa abre em modo de consulta.</b> Esta cópia participa da "
        "sincronização: você poderá consultar, emitir relatórios e fazer cópias, mas não registrar entregas, "
        "vendas, pagamentos nem ajustes até concluir a recuperação em Sincronização. "
    )
    if mode.stations:
        names = ", ".join(f"«{escape(name)}»" for name in mode.stations)
        return text + (
            f"Será preciso trocar arquivos, por pen drive, com: {names}. Se alguma delas não puder "
            "responder, só o Administrador a dispensa, e o que só ela tinha se perde."
        )
    return text + (
        "Nenhuma outra estação está pareada nesta cópia: o Administrador libera em Sincronização, "
        f"com «{BTN_RELEASE}» e uma declaração escrita."
    )


class ConfirmRestoreDialog(QDialog):
    """Modal de confirmação explícita com inspeção de metadados e trava de digitação."""

    def __init__(
        self,
        metadata: dict[str, Any],
        file_name: str,
        parent=None,
        *,
        origin_verified: bool = True,
        accounts: RestoreAccountsDTO | None = None,
        consult_mode: RestoreConsultModeDTO | None = None,
    ):
        super().__init__(parent)
        self.input_password: QLineEdit | None = None
        self.chk_show_password: QCheckBox | None = None
        self.metadata = metadata
        self.file_name = file_name
        self.origin_verified = origin_verified
        self.chk_allow_unverified: QCheckBox | None = None
        self.setWindowTitle("Confirmação de Restauração de Dados")
        self.setMinimumWidth(480)
        self.setMinimumHeight(320)
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        # Conteúdo rolável e botões fixos (Inc 155): a janela que abre é limitada à tela e, sem
        # rolagem, o Qt espremia a tabela e sobrepunha os textos quebrados em várias linhas.
        outer = QVBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0, 0, 0, 16)
        self.content_scroll = DialogScrollArea(self)
        self.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._content = QFrame()
        self._content.setObjectName("restoreContent")
        self._content.setStyleSheet("QFrame#restoreContent { background: transparent; }")
        self.content_scroll.setWidget(self._content)
        outer.addWidget(self.content_scroll, 1)
        layout = QVBoxLayout(self._content)
        layout.setSpacing(14)
        layout.setContentsMargins(24, 20, 24, 8)

        # Cabeçalho com Alerta (ícone SVG linear, evitando glifo ausente na fonte)
        title_box = QHBoxLayout()
        title_box.setSpacing(8)
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(22, 22)
        icon_lbl.setStyleSheet("background: transparent;")
        alert_icon = load_sidebar_icon("alert", color=palette.expense_red, size=20)
        if not alert_icon.isNull():
            icon_lbl.setPixmap(alert_icon.pixmap(20, 20))
        title_lbl = QLabel("Restaurar Cópia de Segurança")
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {palette.expense_red}; background: transparent;")
        title_box.addWidget(icon_lbl)
        title_box.addWidget(title_lbl)
        title_box.addStretch()
        layout.addLayout(title_box)

        # Aviso explicativo
        warn_box = QFrame()
        warn_box.setObjectName("restoreWarnBox")
        warn_box.setStyleSheet(
            f"QFrame#restoreWarnBox {{ background-color: {palette.warning_bg}; "
            f"border-left: 4px solid {palette.warning_amber}; border-radius: 6px; padding: 10px; }}"
        )
        warn_layout = QVBoxLayout(warn_box)
        warn_layout.setContentsMargins(8, 6, 8, 6)
        warn_text = QLabel(
            "<b>ATENÇÃO:</b> Os dados atuais do sistema serão substituídos integralmente "
            "pelos dados contidos nesta cópia de segurança.<br>"
            "Uma cópia de emergência dos dados atuais será "
            "criada imediatamente antes da substituição para viabilizar reversão em caso de anomalia."
        )
        warn_text.setStyleSheet("font-size: 12px; color: #78350F; background: transparent; border: none;")
        warn_text.setWordWrap(True)
        warn_layout.addWidget(warn_text)
        # 25/12/2026: a pessoa só descobria depois de restaurar que a base não aceitava mais lançamentos.
        self.lbl_consult_mode: QLabel | None = None
        if consult_mode is not None:
            self.lbl_consult_mode = QLabel(consult_mode_text(consult_mode))
            self.lbl_consult_mode.setAccessibleName("Como a base fica depois da restauração")
            self.lbl_consult_mode.setStyleSheet(
                "font-size: 12px; color: #78350F; background: transparent; border: none;"
            )
            self.lbl_consult_mode.setWordWrap(True)
            warn_layout.addWidget(self.lbl_consult_mode)
        layout.addWidget(warn_box)

        # Tabela com Metadados da Cópia
        meta_table = QTableWidget()
        meta_table.setTabKeyNavigation(False)
        meta_table.setAccessibleName("Metadados do backup selecionado")
        meta_table.setColumnCount(2)
        meta_table.setRowCount(7)
        meta_table.setHorizontalHeaderLabels(["Propriedade", "Detalhes"])
        meta_header = meta_table.horizontalHeader()
        meta_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        meta_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        meta_table.setColumnWidth(0, 195)
        meta_table.verticalHeader().setVisible(False)
        meta_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        meta_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        meta_table.setStyleSheet(
            f"QTableWidget {{ border: 1px solid {palette.border_control}; border-radius: 6px; }}"
        )

        db_info = metadata.get("database", {})
        counts = db_info.get("counts", {})
        coop_info = metadata.get("cooperative", {})
        origin_label = (
            "Verificada neste computador"
            if self.origin_verified
            else "Cópia de outra instalação (sem assinatura deste computador)"
        )
        raw_version = metadata.get("app_version")
        version_text = (
            raw_version.strip()
            if isinstance(raw_version, str) and raw_version.strip()
            else "Versão não informada"
        )
        members_count = counts.get("members", 0)
        prod_count = counts.get("production_records", 0)
        sales_count = counts.get("sales", 0)

        details = [
            ("Arquivo Selecionado", self.file_name),
            ("Data da Cópia", format_backup_datetime(metadata.get("created_at_local"))),
            ("Cooperativa de Origem", coop_info.get("trade_name") or "Não identificada"),
            ("Versão do Nexotiva", version_text),
            ("Cooperados", f"{members_count} {plural(members_count, 'cadastro', 'cadastros')}"),
            (
                "Produção e Vendas",
                (f"{prod_count} {plural(prod_count, 'colheita', 'colheitas')} | "
                f"{sales_count} {plural(sales_count, 'venda', 'vendas')}"),
            ),
            ("Origem da Cópia", origin_label),
        ]

        for row, (prop, val) in enumerate(details):
            item_p = QTableWidgetItem(prop)
            item_p.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            item_p.setForeground(Qt.GlobalColor.black)
            item_p.setToolTip(prop)
            item_v = QTableWidgetItem(str(val))
            item_v.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            item_v.setForeground(Qt.GlobalColor.black)
            item_v.setToolTip(str(val))
            meta_table.setItem(row, 0, item_p)
            meta_table.setItem(row, 1, item_v)

        layout.addWidget(meta_table)

        # S03 (Inc 155): a cópia substitui também os operadores; a comparação fica fora da tabela
        # para estar sempre visível.
        self.lbl_accounts: QLabel | None = None
        if accounts is not None:
            self.lbl_accounts = QLabel(
                "<b>Operadores</b> — na cópia: "
                f"{accounts_text(accounts.backup_active_users, accounts.backup_active_admins)}"
                " · na base atual: "
                f"{accounts_text(accounts.current_active_users, accounts.current_active_admins)}"
            )
            self.lbl_accounts.setWordWrap(True)
            self.lbl_accounts.setStyleSheet(
                f"font-size: 12px; color: {palette.text_primary}; background: transparent;"
            )
            layout.addWidget(self.lbl_accounts)

        if not self.origin_verified:
            unverified_box = QFrame()
            unverified_box.setObjectName("restoreUnverifiedBox")
            unverified_box.setStyleSheet(
                "QFrame#restoreUnverifiedBox { background-color: #FEF2F2; border-left: 4px solid #DC2626; "
                "border-radius: 6px; padding: 10px; }"
            )
            unv_layout = QVBoxLayout(unverified_box)
            unv_layout.setContentsMargins(8, 6, 8, 6)
            unv_lbl = QLabel(
                "<b>Cópia de outra instalação:</b> Esta cópia foi criada em outro computador, em outra conta "
                "do Windows ou sem assinatura deste computador. Ela não é inválida por isso, mas só prossiga "
                "se você tiver certeza de que o arquivo é autêntico e de fonte confiável."
            )
            unv_lbl.setStyleSheet("font-size: 12px; color: #991B1B; background: transparent; border: none;")
            unv_lbl.setWordWrap(True)
            unv_layout.addWidget(unv_lbl)

            self.chk_allow_unverified = QCheckBox(
                "Confirmo que esta cópia de outra instalação é confiável e autorizo restaurar."
            )
            self.chk_allow_unverified.setAccessibleName(
                "Autorizar restauração de cópia de outra instalação"
            )
            self.chk_allow_unverified.setStyleSheet("font-size: 12px; font-weight: bold; color: #7F1D1D;")
            self.chk_allow_unverified.toggled.connect(self._update_restore_button_state)
            unv_layout.addWidget(self.chk_allow_unverified)

            pwd_lbl = QLabel("Sua senha de acesso (obrigatória para cópia de outra instalação):")
            pwd_lbl.setStyleSheet("font-size: 12px; color: #7F1D1D; background: transparent; border: none;")
            unv_layout.addWidget(pwd_lbl)
            self.input_password = QLineEdit()
            self.input_password.setEchoMode(QLineEdit.EchoMode.Password)
            self.input_password.setAccessibleName("Senha do operador para autorizar a restauração")
            self.input_password.textChanged.connect(self._update_restore_button_state)
            pwd_lbl.setBuddy(self.input_password)
            unv_layout.addWidget(self.input_password)
            self.chk_show_password = create_show_password_checkbox(
                self,
                [self.input_password],
                color="#7F1D1D",
            )
            unv_layout.addWidget(self.chk_show_password)
            layout.addWidget(unverified_box)

        # Trava de confirmação por digitação
        type_lbl = QLabel("Para confirmar e prosseguir com a restauração, digite <b>RESTAURAR</b> abaixo:")
        type_lbl.setStyleSheet(f"font-size: 12px; color: {palette.text_primary}; background: transparent;")
        layout.addWidget(type_lbl)

        self.input_confirm = QLineEdit()
        self.input_confirm.setAccessibleName("Confirmação de restauração: digite RESTAURAR")
        self.input_confirm.setPlaceholderText("Digite RESTAURAR para habilitar o botão")
        self.input_confirm.textChanged.connect(self._on_text_changed)
        type_lbl.setBuddy(self.input_confirm)
        layout.addWidget(self.input_confirm)

        # Botões de Ação
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setAccessibleName("Cancelar restauração")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_cancel)

        self.btn_restore = QPushButton("Substituir e Restaurar Dados")
        self.btn_restore.setAccessibleName("Substituir e restaurar dados")
        self.btn_restore.setAutoDefault(False)
        self.btn_restore.setDefault(False)
        self.btn_restore.setStyleSheet(
            f"QPushButton {{ background-color: {palette.expense_red}; color: #FFFFFF; border: none; "
            "border-radius: 6px; padding: 8px 18px; font-weight: bold; font-size: 12px; }"
            f"QPushButton:focus {{ border: 2px solid {palette.border_focus}; }}"
            "QPushButton:disabled { background-color: #CBD5E1; color: #475569; }"
        )
        self.btn_restore.clicked.connect(self.accept)
        btn_box.addWidget(self.btn_restore)

        btn_box.setContentsMargins(24, 8, 24, 0)
        outer.addLayout(btn_box)
        self._update_restore_button_state()
        self._fit_to_screen()
        install_responsive_dialog_fit(
            self,
            preferred_width=680,
            min_width=480,
            min_height=320,
        )

    def _fit_to_screen(self) -> None:
        """Abre com a altura do conteúdo, sem passar da área livre da tela (o resto rola)."""
        wanted = self._content.sizeHint().height() + 16 + 8 + self.btn_restore.sizeHint().height() + 12
        avail = get_available_screen_rect(self)
        fit_dialog_to_rect(self, avail, preferred_width=680, preferred_height=max(wanted, 360))

    @property
    def allow_unverified_origin(self) -> bool:
        """Retorna True somente quando o operador confirmou explicitamente uma cópia sem assinatura local."""
        return (
            not self.origin_verified
            and self.chk_allow_unverified is not None
            and self.chk_allow_unverified.isChecked()
        )

    @property
    def operator_password(self) -> str | None:
        """Senha digitada para autorizar cópia não verificada (conferida no serviço)."""
        return self.input_password.text() if self.input_password is not None else None

    def prepare_password_retry(self) -> None:
        """Limpa apenas a senha para nova tentativa, preservando as demais confirmações (Decisão 3)."""
        if self.input_password is not None:
            self.input_password.clear()
        if self.chk_show_password is not None:
            self.chk_show_password.setChecked(False)
        self._update_restore_button_state()
        if self.input_password is not None:
            self.input_password.setFocus()

    def _update_restore_button_state(self) -> None:
        typed_ok = self.input_confirm.text().strip().upper() == "RESTAURAR"
        reasons: list[str] = []
        if not self.origin_verified:
            if self.chk_allow_unverified is None or not self.chk_allow_unverified.isChecked():
                reasons.append("Confirme que a cópia de outra instalação é confiável.")
            if self.input_password is None or not self.input_password.text():
                reasons.append("Informe sua senha de acesso para autorizar a restauração.")
        if not typed_ok:
            reasons.append("Digite RESTAURAR no campo de confirmação.")
        set_action_state(self.btn_restore, not reasons, reason=" ".join(reasons))

    def _on_text_changed(self, text: str) -> None:
        self._update_restore_button_state()
