# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Estado de botões de ação com o motivo de estarem desativados (Inc 150)."""

from __future__ import annotations

from PySide6.QtWidgets import QAbstractButton

_HELP = "actionHelpText"


def set_action_state(button: QAbstractButton, enabled: bool, reason: str = "") -> None:
    """Liga ou desliga o botão; desligado, a dica diz por quê, seguida da explicação própria dele.

    A explicação própria é a dica que o botão já tinha na primeira chamada.
    """
    help_text = button.property(_HELP)
    if help_text is None:
        help_text = button.toolTip()
        button.setProperty(_HELP, help_text)
    button.setEnabled(enabled)
    if enabled or not reason:
        button.setToolTip(help_text)
    else:
        button.setToolTip(f"{reason}\n\n{help_text}" if help_text else reason)
