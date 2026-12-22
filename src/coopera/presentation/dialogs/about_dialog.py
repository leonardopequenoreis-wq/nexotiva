# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo institucional 'Sobre a Nexotiva' com marca, versão, origem histórica e licenças."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from coopera.config import config
from coopera.presentation.components.brand_logo import BrandLogo
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.tokens import ACTIVE_THEME


class AboutDialog(QDialog):
    """Exibe identidade oficial, versão, nota histórica COOPERA e licenças da Nexotiva."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        c = ACTIVE_THEME.colors
        t = ACTIVE_THEME.typography

        self.setWindowTitle(f"Sobre a {config.app_name}")
        self.setModal(True)
        self.setStyleSheet(f"QDialog {{ background-color: {c.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        self.brand_logo = BrandLogo(
            variant="horizontal_signature",
            height=62,
            accessible_name=f"{config.app_name} — {config.app_subtitle}",
            parent=self,
        )
        layout.addWidget(self.brand_logo, alignment=Qt.AlignmentFlag.AlignCenter)

        slogan = QLabel(config.app_slogan)
        slogan.setAlignment(Qt.AlignmentFlag.AlignCenter)
        slogan.setStyleSheet(
            f"font-family: {t.brand_family}; font-size: 14px; font-weight: 600; "
            f"color: {c.primary}; background: transparent;"
        )
        layout.addWidget(slogan)

        card = QFrame()
        card.setObjectName("aboutInfoCard")
        card.setStyleSheet(
            f"QFrame#aboutInfoCard {{ background-color: {c.bg_main}; border: 1px solid {c.border}; border-radius: 10px; }}"
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)

        info_lines = [
            f"<b>Versão:</b> {config.version} (arquitetura desktop 100% offline-first)",
            f"<b>Continuidade histórica:</b> Anteriormente denominado {config.historical_name} (v0.1–v0.9.1).",
            f"<b>Autoria:</b> {config.author}",
            "<b>Licença do software:</b> Apache License 2.0",
            ("<b>Componentes e fontes:</b> PySide6 (LGPL-3.0-only), SQLAlchemy/Alembic/openpyxl (MIT), "
            "rfc8785 (Apache-2.0) e Montserrat (SIL Open Font License 1.1)."),
        ]
        for html in info_lines:
            lbl = QLabel(html)
            lbl.setWordWrap(True)
            lbl.setStyleSheet(
                f"font-size: 12.5px; color: {c.text_primary}; background: transparent; border: none;"
            )
            card_layout.addWidget(lbl)

        layout.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_close = QPushButton("Fechar")
        btn_close.setObjectName("primaryBtn")
        btn_close.setAccessibleName("Fechar janela Sobre a Nexotiva")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_row,
            preferred_width=520,
            min_width=380,
            min_height=280,
            body_margins=(24, 20, 24, 16),
            footer_margins=(24, 10, 24, 16),
        )
