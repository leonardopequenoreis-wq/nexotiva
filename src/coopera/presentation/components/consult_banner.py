# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Faixa que fica à vista enquanto a base restaurada está em modo de consulta (25/12/2026)."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from coopera.application.sync.recovery_guidance import ConsultModeDTO
from coopera.presentation.styles.palette import palette


class ConsultBanner(QFrame):
    """Diz o que está bloqueado, por quê e qual é o próximo passo."""

    open_sync_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("consultBanner")
        self.setAccessibleName("Aviso de base em modo de consulta")
        self.setStyleSheet(
            f"QFrame#consultBanner {{ background-color: {palette.warning_bg}; "
            f"border-left: 4px solid {palette.warning_amber}; }}"
        )
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 6, 16, 6)
        row.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.lbl_state = self._label(bold=True)
        self.lbl_step = self._label()
        texts.addWidget(self.lbl_state)
        texts.addWidget(self.lbl_step)
        row.addLayout(texts, 1)
        self.btn_open_sync = QPushButton("Ir para Sincronização")
        self.btn_open_sync.setObjectName("secondaryBtn")
        self.btn_open_sync.setAccessibleName("Abrir a tela Sincronização para concluir a recuperação")
        self.btn_open_sync.clicked.connect(self.open_sync_requested)
        row.addWidget(self.btn_open_sync, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    def _label(self, *, bold: bool = False) -> QLabel:
        label = QLabel(self)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setStyleSheet(
            f"font-size: 12px; {'font-weight: bold; ' if bold else ''}color: #78350F; "
            "background: transparent; border: none;"
        )
        return label

    def show_mode(self, mode: ConsultModeDTO, *, can_open_sync: bool) -> None:
        """Atualiza a faixa; some quando a base volta a aceitar lançamentos."""
        if mode.active is not True:
            self.hide()
            return
        when = _local_moment(mode.restored_at_utc)
        self.lbl_state.setText(
            f"Modo de consulta: esta base veio de uma cópia de segurança restaurada{when}. Você pode consultar, "
            "emitir relatórios e fazer cópias; registrar entregas, vendas, pagamentos e ajustes está bloqueado."
        )
        if not can_open_sync:
            step = "Peça ao Administrador ou ao Gestor para concluir a recuperação na tela Sincronização."
        elif mode.step is None:
            step = "Próximo passo: abra Sincronização e use «O que falta para liberar?»."
        else:
            step = f"Próximo passo: {mode.step.summary}"
        self.lbl_step.setText(step)
        self.btn_open_sync.setVisible(can_open_sync)
        self.show()


def _local_moment(value: str | None) -> str:
    if not value:
        return ""
    return f" em {datetime.fromisoformat(value).astimezone():%d/%m/%Y às %H:%M}"
