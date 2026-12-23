# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Componente de cartão estatístico Nexotiva para dashboards e resumos."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout

from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.styles.tokens import ACTIVE_THEME

# Mapeamento retrocompatível de emojis/chaves legadas para ícones vetoriais lineares Nexotiva
_ICON_TO_SVG: dict[str, str] = {
    "📊": "dashboard",
    "👥": "members",
    "🌾": "production",
    "🌱": "production",
    "💰": "finance",
    "💵": "finance",
    "🏦": "finance",
    "🏷️": "sales",
    "🛒": "sales",
    "📦": "inventory",
    "💸": "costs",
    "📉": "costs",
    "📈": "economic",
    "📄": "reports",
    "🔄": "sync",
    "💾": "backup",
    "🛡️": "audit",
    "⚙️": "users",
    "dashboard": "dashboard",
    "members": "members",
    "production": "production",
    "finance": "finance",
    "sales": "sales",
    "inventory": "inventory",
    "costs": "costs",
    "economic": "economic",
    "reports": "reports",
    "sync": "sync",
    "backup": "backup",
    "audit": "audit",
    "users": "users",
}

_VALUE_FONT_MAX_PX = 19
_VALUE_FONT_MIN_PX = 14


class StatCard(QFrame):
    """Cartão de indicador visual com ícone SVG linear, título (Montserrat) e valor (Segoe UI).

    Ajusta dinamicamente o tamanho da fonte do valor (entre 19 px e 14 px) e aplica
    reticências à direita com tooltip completo caso o espaço ainda seja insuficiente,
    evitando corte silencioso em resoluções compactas (980x620).
    """

    def __init__(
        self,
        title: str,
        value: str,
        subtitle: str = "",
        icon: str = "",
        variant: str = "default",  # default, success, danger, warning
        border_color: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        c = ACTIVE_THEME.colors
        t = ACTIVE_THEME.typography
        self._title = title
        self._raw_value = value
        self._value_font_px = _VALUE_FONT_MAX_PX
        self.setObjectName("statCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumHeight(104)
        # Minimum, e não Fixed: em janela estreita o título quebra linha e o cartão precisa crescer;
        # com Fixed o texto era cortado e os cartões da mesma linha ficavam com alturas diferentes.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setAccessibleName(f"{title}: {value}")
        self.setToolTip(f"{title}: {value}")

        if border_color is not None:
            accent_color = border_color
        else:
            accent_color = c.primary
            if variant == "success":
                accent_color = c.income_green
            elif variant == "danger":
                accent_color = c.expense_red
            elif variant == "warning":
                accent_color = c.warning_amber

        self.setStyleSheet(f"""
            QFrame#statCard {{
                background-color: {c.bg_card};
                border: 1px solid {c.border};
                border-left: 4px solid {accent_color};
                border-radius: 10px;
                padding: 0px;
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)

        top_layout = QHBoxLayout()
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(6)

        self.icon_label = QLabel()
        self.icon_label.setStyleSheet("background: transparent;")
        svg_key = _ICON_TO_SVG.get(icon.strip()) if icon else None
        if svg_key:
            qicon = load_sidebar_icon(svg_key, color=accent_color, size=16)
            if not qicon.isNull():
                self.icon_label.setPixmap(qicon.pixmap(16, 16))
                self.icon_label.setFixedSize(18, 18)
                top_layout.addWidget(self.icon_label)

        self.title_label = QLabel(title.upper())
        self.title_label.setWordWrap(True)
        self.title_label.setToolTip(title)
        self.title_label.setStyleSheet(
            f"font-family: {t.brand_family}; font-size: 12px; font-weight: 700; "
            f"color: {c.text_secondary}; letter-spacing: 0.3px; background: transparent;"
        )
        top_layout.addWidget(self.title_label, 1)
        layout.addLayout(top_layout)

        # Valor Principal (Segoe UI tabular — DEC-03)
        self.value_label = QLabel(value)
        self.value_label.setMinimumWidth(0)
        self.value_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.value_label.setToolTip(value)
        self._apply_value_style(_VALUE_FONT_MAX_PX)
        layout.addWidget(self.value_label)

        if subtitle:
            self.sub_label = QLabel(subtitle)
            self.sub_label.setWordWrap(True)
            self.sub_label.setToolTip(subtitle)
            self.sub_label.setStyleSheet(
                f"font-family: {t.tabular_family}; font-size: 12px; color: {c.text_muted}; background: transparent;"
            )
            layout.addWidget(self.sub_label)

    @property
    def raw_value(self) -> str:
        """Valor completo sem elisão."""
        return self._raw_value

    @property
    def current_value_font_px(self) -> int:
        """Tamanho atual em pixels da fonte aplicada ao valor."""
        return self._value_font_px

    def _apply_value_style(self, size_px: int) -> None:
        c = ACTIVE_THEME.colors
        t = ACTIVE_THEME.typography
        self._value_font_px = size_px
        self.value_label.setStyleSheet(
            f"font-family: {t.tabular_family}; font-size: {size_px}px; font-weight: 800; "
            f"color: {c.text_primary}; background: transparent;"
        )

    def _fit_value_text(self) -> None:
        text = self._raw_value or ""
        self.value_label.setToolTip(text)

        if self.value_label.wordWrap():
            self._apply_value_style(16)
            self.value_label.setText(text)
            return

        avail = self.value_label.contentsRect().width()
        if avail <= 10:
            avail = self.width() - 30
        if avail <= 10:
            self._apply_value_style(_VALUE_FONT_MAX_PX)
            self.value_label.setText(text)
            return

        chosen_px = _VALUE_FONT_MIN_PX
        chosen_fm: QFontMetrics | None = None
        for px in range(_VALUE_FONT_MAX_PX, _VALUE_FONT_MIN_PX - 1, -1):
            probe = QFont("Segoe UI")
            probe.setPixelSize(px)
            probe.setWeight(QFont.Weight.ExtraBold)
            fm = QFontMetrics(probe)
            chosen_fm = fm
            if fm.horizontalAdvance(text) <= avail:
                chosen_px = px
                break

        self._apply_value_style(chosen_px)
        assert chosen_fm is not None  # noqa: S101 - estreitamento de tipo; o laço acima sempre define
        if chosen_fm.horizontalAdvance(text) <= avail:
            self.value_label.setText(text)
        else:
            elided = chosen_fm.elidedText(text, Qt.TextElideMode.ElideRight, avail)
            self.value_label.setText(elided)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_value_text()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._fit_value_text()

    def update_value(self, new_value: str, new_subtitle: str = "") -> None:
        """Atualiza o valor exibido no cartão ajustando fonte/elisão sem corte silencioso."""
        self._raw_value = new_value
        self.setAccessibleName(f"{self._title}: {new_value}")
        self.setToolTip(f"{self._title}: {new_value}")
        self._fit_value_text()
        if new_subtitle and hasattr(self, "sub_label"):
            self.sub_label.setText(new_subtitle)
            self.sub_label.setToolTip(new_subtitle)

    def mark_unread(self) -> None:
        """Não deu para ler: "—" no lugar do valor, e o subtítulo (que pode ter número) também sai."""
        self.update_value("—")
        if hasattr(self, "sub_label") and not hasattr(self, "_subtitle_before_unread"):
            self._subtitle_before_unread = self.sub_label.text()
            self.sub_label.setText("Sem leitura agora")
            self.sub_label.setToolTip("Sem leitura agora")

    def clear_unread(self) -> None:
        """Devolve o subtítulo escondido por ``mark_unread``, antes de uma nova leitura."""
        subtitle = self.__dict__.pop("_subtitle_before_unread", None)
        if subtitle is not None:
            self.sub_label.setText(subtitle)
            self.sub_label.setToolTip(subtitle)

    def set_value(self, new_value: str, new_subtitle: str = "") -> None:
        """Alias de update_value para compatibilidade com views existentes."""
        self.update_value(new_value, new_subtitle)
