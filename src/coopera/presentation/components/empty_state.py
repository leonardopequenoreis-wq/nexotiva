# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Componente padronizado de estado vazio contextual do Design System Nexotiva."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from coopera.presentation.styles.tokens import ACTIVE_THEME


class EmptyState(QFrame):
    """Exibe orientação clara quando uma lista ou tabela ainda não possui registros."""

    action_triggered = Signal()

    def __init__(
        self,
        title: str,
        description: str,
        action_label: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("emptyStateCard")
        c = ACTIVE_THEME.colors

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 28, 24, 28)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.title_label = QLabel(title)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet(
            f"background: transparent; color: {c.primary}; font-size: 15px; font-weight: 700;"
        )
        layout.addWidget(self.title_label)

        self.description_label = QLabel(description)
        self.description_label.setWordWrap(True)
        self.description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.description_label.setStyleSheet(
            f"background: transparent; color: {c.text_secondary}; font-size: 13px;"
        )
        layout.addWidget(self.description_label)

        self.action_button: QPushButton | None = None
        if action_label:
            btn = QPushButton(action_label)
            btn.setObjectName("primaryBtn")
            btn.setAccessibleName(action_label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(self.action_triggered.emit)
            layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)
            self.action_button = btn

        self.setAccessibleName(f"{title}. {description}")
