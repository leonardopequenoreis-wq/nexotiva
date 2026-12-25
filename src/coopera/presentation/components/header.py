# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Barra superior de cabeçalho da janela principal Nexotiva."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyleOption,
    QVBoxLayout,
    QWidget,
)

from coopera.application.dtos import UserDTO
from coopera.config import config
from coopera.presentation.components.brand_logo import BrandLogo, load_sidebar_icon
from coopera.presentation.styles.tokens import ACTIVE_THEME
from coopera.utils.formatting import format_date


class _ElidingLabel(QLabel):
    """QLabel que desenha texto elidido à direita mantendo text() e toolTip() completos."""

    def __init__(self, text: str = "", parent: QWidget | None = None, *, min_hint_width: int = 80) -> None:
        super().__init__(text, parent)
        self._min_hint_width = min_hint_width
        self.setToolTip(text or "")

    def setText(self, text: str) -> None:  # noqa: N802
        cleaned = text or ""
        super().setText(cleaned)
        self.setToolTip(cleaned)
        self.updateGeometry()
        self.update()

    def elided_text(self) -> str:
        avail = self.contentsRect().width()
        full = self.text()
        if avail <= 10 or not full:
            return full
        return QFontMetrics(self.font()).elidedText(full, Qt.TextElideMode.ElideRight, avail)

    def sizeHint(self) -> QSize:  # noqa: N802
        sh = super().sizeHint()
        max_w = self.maximumWidth()
        if max_w < 16777215:
            return QSize(min(sh.width(), max_w), sh.height())
        return sh

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        sh = super().sizeHint()
        max_w = self.maximumWidth()
        cap = min(self._min_hint_width, max_w) if max_w < 16777215 else self._min_hint_width
        return QSize(min(sh.width(), cap), sh.height())

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        opt = QStyleOption()
        opt.initFrom(self)
        self.style().drawPrimitive(self.style().PrimitiveElement.PE_Widget, opt, painter, self)
        rect = self.contentsRect()
        elided = self.elided_text()
        self.style().drawItemText(
            painter,
            rect,
            int(self.alignment()) | int(Qt.TextFlag.TextSingleLine),
            self.palette(),
            self.isEnabled(),
            elided,
            self.foregroundRole(),
        )
        painter.end()


class Header(QFrame):
    """Cabeçalho superior branco limpo com controle da barra lateral, título ativo e cooperativa."""

    cooperative_settings_requested = Signal()
    sidebar_toggle_requested = Signal()
    logout_requested = Signal()
    day_changed = Signal(date, date)  # dia anterior, dia novo

    def __init__(self, parent=None):
        super().__init__(parent)
        self._sidebar_collapsed = False
        self._operator_name = ""
        self._operator_role = ""
        c = ACTIVE_THEME.colors
        t = ACTIVE_THEME.typography
        self.setFixedHeight(72)
        self.setObjectName("header")

        self.setStyleSheet(f"""
            QFrame#header {{
                background-color: {c.bg_card};
                border-bottom: 1px solid {c.border};
            }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(12)

        # Botão para recolher e abrir a barra lateral (adendo prioritário)
        self.btn_toggle_sidebar = QPushButton()
        self.btn_toggle_sidebar.setObjectName("sidebarToggleBtn")
        self.btn_toggle_sidebar.setFixedSize(36, 36)
        self.btn_toggle_sidebar.setIcon(load_sidebar_icon("menu", color=c.primary, size=18))
        self.btn_toggle_sidebar.setIconSize(QSize(18, 18))
        self.btn_toggle_sidebar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_sidebar.setStyleSheet(
            f"QPushButton#sidebarToggleBtn {{ background-color: {c.bg_card}; "
            f"border: 1px solid {c.border_control}; border-radius: 6px; padding: 0px; }}"
            f"QPushButton#sidebarToggleBtn:hover {{ background-color: {c.primary_light}; border-color: {c.primary}; }}"
            f"QPushButton#sidebarToggleBtn:focus {{ border: 2px solid {c.border_focus}; }}"
        )
        self.btn_toggle_sidebar.clicked.connect(self.sidebar_toggle_requested.emit)
        layout.addWidget(self.btn_toggle_sidebar)

        # Logotipo horizontal compacto (exibido quando a barra lateral está recolhida — §8 >= 110px)
        self.compact_logo = BrandLogo(
            variant="horizontal",
            height=28,
            accessible_name=f"{config.app_name} — {config.app_subtitle}",
            parent=self,
        )
        self.compact_logo.setVisible(False)
        layout.addWidget(self.compact_logo)

        # Lado esquerdo: Título e Subtítulo dinâmicos da tela ativa (prioridade horizontal)
        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)

        self.title_label = _ElidingLabel("Painel Principal")
        self.title_label.setObjectName("viewTitle")
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setMinimumWidth(140)
        self.title_label.setStyleSheet(
            f"font-family: {t.brand_family}; font-size: 18px; font-weight: 700; "
            f"color: {c.primary}; background: transparent;"
        )

        self.sub_label = _ElidingLabel("Visão geral e indicadores da cooperativa")
        self.sub_label.setObjectName("viewSubtitle")
        self.sub_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.sub_label.setMinimumWidth(140)
        self.sub_label.setStyleSheet(
            f"font-family: {t.tabular_family}; font-size: 12px; "
            f"color: {c.text_secondary}; background: transparent;"
        )

        text_box.addWidget(self.title_label)
        text_box.addWidget(self.sub_label)
        layout.addLayout(text_box, 1)

        # Lado direito: Identificação elidida da cooperativa, botão de configuração e Data
        right_container = QWidget(self)
        right_container.setStyleSheet("background: transparent;")
        right_container.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        right_box = QVBoxLayout(right_container)
        right_box.setContentsMargins(0, 0, 0, 0)
        right_box.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        right_box.setSpacing(2)

        coop_row = QHBoxLayout()
        coop_row.setContentsMargins(0, 0, 0, 0)
        coop_row.setSpacing(8)
        coop_row.setAlignment(Qt.AlignmentFlag.AlignRight)

        self.coop_label = _ElidingLabel(config.default_cooperative_name, min_hint_width=145)
        self.coop_label.setStyleSheet(
            f"font-weight: 700; font-size: 13px; color: {c.primary}; background: transparent;"
        )
        self.coop_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.coop_label.setMaximumWidth(220)
        self.coop_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

        self.btn_coop_settings = QPushButton(" Configurar")
        self.btn_coop_settings.setIcon(load_sidebar_icon("users", color=c.primary, size=14))
        self.btn_coop_settings.setIconSize(QSize(14, 14))
        self.btn_coop_settings.setAccessibleName("Configurar dados da cooperativa")
        self.btn_coop_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_coop_settings.setToolTip("Editar nome, CNPJ, cidade e UF da cooperativa")
        self.btn_coop_settings.setStyleSheet(
            f"QPushButton {{ background-color: {c.primary_light}; color: {c.primary}; "
            f"border: 1px solid {c.border_control}; border-radius: 6px; padding: 3px 10px; "
            "font-size: 12px; font-weight: 600; }"
            f"QPushButton:hover {{ border-color: {c.primary}; }}"
            f"QPushButton:focus {{ border: 2px solid {c.border_focus}; }}"
        )
        self.btn_coop_settings.clicked.connect(self.cooperative_settings_requested.emit)
        self.btn_coop_settings.setVisible(False)

        coop_row.addWidget(self.coop_label)
        coop_row.addWidget(self.btn_coop_settings)

        # J11-05: operador ativo + botão Sair permanecem acessíveis com a barra lateral recolhida
        self.compact_session_box = QWidget(self)
        self.compact_session_box.setObjectName("compactSessionBox")
        self.compact_session_box.setStyleSheet("background: transparent;")
        compact_session_layout = QHBoxLayout(self.compact_session_box)
        compact_session_layout.setContentsMargins(0, 0, 0, 0)
        compact_session_layout.setSpacing(6)

        self.lbl_compact_operator = QLabel("")
        self.lbl_compact_operator.setAccessibleName("Operador e perfil ativos")
        self.lbl_compact_operator.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {c.primary}; "
            f"background-color: {c.primary_light}; border: 1px solid {c.border_subtle}; "
            "border-radius: 6px; padding: 3px 8px;"
        )
        compact_session_layout.addWidget(self.lbl_compact_operator)

        self.btn_compact_logout = QPushButton(" Sair")
        self.btn_compact_logout.setIcon(load_sidebar_icon("logout", color=c.primary, size=14))
        self.btn_compact_logout.setIconSize(QSize(14, 14))
        self.btn_compact_logout.setAccessibleName("Encerrar sessão do operador")
        self.btn_compact_logout.setToolTip("Encerrar sessão do operador atual")
        self.btn_compact_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compact_logout.setStyleSheet(
            f"QPushButton {{ background-color: {c.bg_card}; color: {c.primary}; "
            f"border: 1px solid {c.border_control}; border-radius: 6px; padding: 3px 9px; "
            "font-size: 12px; font-weight: 700; }"
            f"QPushButton:hover {{ background-color: {c.primary_light}; border-color: {c.primary}; }}"
            f"QPushButton:focus {{ border: 2px solid {c.border_focus}; }}"
        )
        self.btn_compact_logout.clicked.connect(self.logout_requested.emit)
        compact_session_layout.addWidget(self.btn_compact_logout)
        self.compact_session_box.setVisible(False)
        coop_row.addWidget(self.compact_session_box)

        self.date_label = QLabel()
        self.date_label.setStyleSheet(
            f"font-size: 12px; color: {c.text_muted}; background: transparent;"
        )
        self.date_label.setAlignment(Qt.AlignmentFlag.AlignRight)

        right_box.addLayout(coop_row)
        right_box.addWidget(self.date_label)
        layout.addWidget(right_container, 0)

        self.set_sidebar_collapsed(False)
        self._day: date | None = None
        self.refresh_day()
        self._day_timer = QTimer(self)
        self._day_timer.setInterval(60_000)
        self._day_timer.timeout.connect(self.refresh_day)
        self._day_timer.start()

    def refresh_day(self) -> None:
        """Mostra a data de hoje e avisa as telas quando o dia vira com o programa aberto (25/12/2026)."""
        today, before = date.today(), self._day
        if today == before:
            return
        self._day = today
        self.date_label.setText(f"Data: {format_date(today)} • Local")
        if before is not None:
            self.day_changed.emit(before, today)

    def _sync_compact_session_visibility(self) -> None:
        show_compact = self._sidebar_collapsed and bool(self._operator_name)
        self.compact_session_box.setVisible(show_compact)

    def set_operator_info(self, user: UserDTO | None) -> None:
        """Atualiza o resumo compacto de operador e perfil exibido com a barra recolhida."""
        if user is None:
            self._operator_name = ""
            self._operator_role = ""
            self.lbl_compact_operator.setText("")
        else:
            self._operator_name = user.full_name.split()[0] if user.full_name else user.username
            self._operator_role = user.role_label
            self.lbl_compact_operator.setText(f"{self._operator_name} • {self._operator_role}")
        self._sync_compact_session_visibility()

    def set_sidebar_collapsed(self, collapsed: bool) -> None:
        """Sincroniza rótulo acessível, tooltip, logotipo compacto e sessão no cabeçalho."""
        self._sidebar_collapsed = bool(collapsed)
        if collapsed:
            self.btn_toggle_sidebar.setAccessibleName("Abrir barra lateral")
            self.btn_toggle_sidebar.setToolTip("Abrir barra lateral (Ctrl+B)")
        else:
            self.btn_toggle_sidebar.setAccessibleName("Recolher barra lateral")
            self.btn_toggle_sidebar.setToolTip("Recolher barra lateral (Ctrl+B)")
        self.compact_logo.setVisible(collapsed)
        self._sync_compact_session_visibility()

    def set_title(self, title: str, subtitle: str = "") -> None:
        """Atualiza dinamicamente o título do cabeçalho."""
        self.refresh_day()
        self.title_label.setText(title)
        self.sub_label.setText(subtitle)

    def set_cooperative_info(
        self, name: str, location: str = "", *, can_edit: bool = False
    ) -> None:
        """Atualiza o nome institucional, localização e visibilidade do botão de edição."""
        display = f"{name} ({location})" if location else name
        self.coop_label.setText(display)
        self.btn_coop_settings.setVisible(can_edit)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Em larguras maiores permite mais espaço ao nome da cooperativa sem esmagar o título
        max_coop_w = 260 if self.width() >= 960 else 185
        self.coop_label.setMaximumWidth(max_coop_w)
        self.coop_label.updateGeometry()
        self.coop_label.update()
        self.title_label.update()
        self.sub_label.update()
