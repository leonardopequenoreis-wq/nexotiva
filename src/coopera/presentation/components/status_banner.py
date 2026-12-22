# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Banner semântico não-modal (WCAG 1.4.1 e AA/AAA) do Design System Nexotiva."""

from __future__ import annotations

from typing import ClassVar, Literal

from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.styles.tokens import ACTIVE_THEME

BannerLevel = Literal["success", "error", "warning", "info"]


class StatusBanner(QFrame):
    """Exibe mensagens de feedback semântico com ícone SVG linear + texto e alto contraste."""

    _LEVEL_META: ClassVar[dict[BannerLevel, tuple[str, str]]] = {
        "success": ("check", "Sucesso"),
        "error": ("close", "Erro"),
        "warning": ("alert", "Atenção"),
        "info": ("about", "Informação"),
    }

    def __init__(
        self,
        message: str = "",
        level: BannerLevel = "info",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("statusBanner")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)

        self._icon_label = QLabel()
        self._icon_label.setFixedSize(18, 18)
        self._icon_label.setStyleSheet("background: transparent;")
        layout.addWidget(self._icon_label)

        self._text_label = QLabel()
        self._text_label.setWordWrap(True)
        self._text_label.setStyleSheet("background: transparent; font-size: 13px; font-weight: 500;")
        layout.addWidget(self._text_label, 1)

        self.set_message(message, level)

    def set_message(self, message: str, level: BannerLevel = "info") -> None:
        """Atualiza o texto e o nível semântico do banner."""
        c = ACTIVE_THEME.colors
        styles: dict[BannerLevel, tuple[str, str, str]] = {
            "success": (c.income_bg, c.income_green, c.income_green),
            "error": (c.expense_bg, c.expense_red, c.expense_red),
            "warning": (c.warning_bg, c.warning_amber, c.warning_border),
            "info": (c.info_bg, c.info_blue, c.info_blue),
        }
        bg, fg, border = styles[level]
        icon_key, prefix = self._LEVEL_META[level]

        self.setStyleSheet(
            f"QFrame#statusBanner {{ background-color: {bg}; border: 1px solid {border}; border-radius: 8px; }}"
        )
        icon = load_sidebar_icon(icon_key, color=fg, size=16)
        if not icon.isNull():
            self._icon_label.setPixmap(icon.pixmap(16, 16))
        self._icon_label.setStyleSheet("background: transparent;")
        self._text_label.setText(message)
        self._text_label.setStyleSheet(f"background: transparent; color: {fg}; font-size: 13px; font-weight: 500;")
        self.setAccessibleName(f"{prefix}: {message}")
