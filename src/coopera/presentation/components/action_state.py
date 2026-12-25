# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Estado de botões de ação com o motivo de estarem desativados (Inc 150).

Modo de consulta (25/12/2026): a base restaurada recusa gravar registros sincronizados. Os botões
marcados com ``guard_consult_mode`` ficam desligados enquanto ele durar, sem que cada tela precise
conhecer a recuperação. É só orientação: quem recusa a gravação é ``require_operational_generation``.
"""

from __future__ import annotations

from PySide6.QtWidgets import QAbstractButton, QWidget

_HELP = "actionHelpText"
_WANTED = "actionWanted"  # último estado pedido pela tela
_REASON = "actionReason"
_SYNCED_WRITE = "actionSyncedWrite"

CONSULT_MODE_REASON = (
    "Base em modo de consulta (cópia restaurada): novos lançamentos ficam bloqueados até concluir a "
    "recuperação\nem Sincronização. A faixa amarela no alto da janela mostra o próximo passo."
)

_state = {"consult_mode": False}


def consult_mode_active() -> bool:
    return _state["consult_mode"]


def set_consult_mode(active: bool, root: QWidget | None = None) -> None:
    """Liga ou desliga o modo de consulta e repinta os botões marcados dentro de ``root``."""
    changed = _state["consult_mode"] != active
    _state["consult_mode"] = active
    if changed and root is not None:
        for button in root.findChildren(QAbstractButton):
            if button.property(_SYNCED_WRITE):
                set_action_state(button, bool(button.property(_WANTED)), button.property(_REASON) or "")


def guard_consult_mode(*buttons: QAbstractButton) -> None:
    """Marca as ações que a base recusa no modo de consulta (a lista é medida em ``test_consult_mode``)."""
    for button in buttons:
        wanted = button.property(_WANTED)
        if wanted is None:
            wanted = button.isEnabledTo(button.parentWidget())
        button.setProperty(_SYNCED_WRITE, True)
        set_action_state(button, bool(wanted), button.property(_REASON) or "")


def set_action_state(button: QAbstractButton, enabled: bool, reason: str = "") -> None:
    """Liga ou desliga o botão; desligado, a dica diz por quê, seguida da explicação própria dele.

    A explicação própria é a dica que o botão já tinha na primeira chamada.
    """
    help_text = button.property(_HELP)
    if help_text is None:
        help_text = button.toolTip()
        button.setProperty(_HELP, help_text)
    button.setProperty(_WANTED, enabled)
    button.setProperty(_REASON, reason)
    if _state["consult_mode"] and button.property(_SYNCED_WRITE):
        enabled, reason = False, CONSULT_MODE_REASON
    button.setEnabled(enabled)
    if enabled or not reason:
        button.setToolTip(help_text)
    else:
        button.setToolTip(f"{reason}\n\n{help_text}" if help_text else reason)
