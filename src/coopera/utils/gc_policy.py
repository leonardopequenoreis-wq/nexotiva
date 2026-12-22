# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Coleta de lixo do Python sempre na thread principal quando há interface Qt (R5-01, 21/12/2026).

A coleta cíclica do Python finaliza os objetos na thread que a disparou. Se um objeto Qt sem
dono (uma tela fechada presa num ciclo de referência) for finalizado numa thread de trabalho,
como a da restauração, os timers internos dele não se desregistram e o próximo
``processEvents()`` da thread principal pode cair com "access violation" (nota de 13/12/2026 e
Inc 220).

Por isso, no aplicativo gráfico, a coleta automática fica desligada e a interface coleta na
thread principal (``coopera.presentation.gc_bridge``). O código fora da interface que precisa
de uma coleta pontual, como a liberação dos arquivos do SQLite na restauração, chama
``collect_garbage()``:

- na thread principal, coleta direto;
- numa thread de trabalho com a interface ativa, pede a coleta à thread principal e espera até
  ``timeout`` segundos; se o prazo vencer, segue sem coletar ali;
- sem interface (linha de comando, migração), coleta direto, como antes.
"""

import gc
import threading
from collections.abc import Callable

MainThreadRequester = Callable[[float], bool]

# Dicionário em vez de variável global reatribuída: o requisitante é trocado ao instalar e ao
# remover a ponte da interface.
_state: dict[str, MainThreadRequester | None] = {"requester": None}


def set_main_thread_requester(requester: MainThreadRequester | None) -> None:
    """Registra (ou remove, com ``None``) quem executa a coleta na thread principal."""
    _state["requester"] = requester


def collect_garbage(timeout: float = 5.0) -> bool:
    """Coleta o lixo cíclico sem finalizar objetos fora da thread principal.

    Retorna ``True`` se a coleta aconteceu e ``False`` se o pedido à thread principal venceu o
    prazo. A coleta aqui é sempre de melhor esforço: quem chama segue em frente nos dois casos.
    """
    if threading.current_thread() is threading.main_thread():
        gc.collect()
        return True
    requester = _state["requester"]
    if requester is None:
        gc.collect()
        return True
    return requester(timeout)
