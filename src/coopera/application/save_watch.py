# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Responde "chegou a gravar?" quando um comando termina com erro inesperado (22/12/2026).

Alguns serviços leem o registro de volta depois de confirmar a transação. Se só essa leitura falha, o
lançamento já está no banco, e dizer "não gravou" faria a pessoa lançar de novo.
"""

from coopera.infrastructure.database.connection import DatabaseManager


class SaveWatch:
    """Crie antes do comando; ``saved()`` diz se houve gravação confirmada nesta thread desde então."""

    def __init__(self) -> None:
        self._start = DatabaseManager.committed_writes()

    def saved(self) -> bool:
        return DatabaseManager.committed_writes() > self._start
