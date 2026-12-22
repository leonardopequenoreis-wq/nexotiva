# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Objetos do Qt só são liberados pela coleta de lixo na thread principal (13/12/2026).

Causa da queda nativa (access violation) no ``processEvents()`` do teste do painel de backup:
com a coleta automática ligada, um teste com threads disparava a coleta dentro de uma thread de
trabalho, que destruía telas de testes anteriores fora da thread do Qt. O timer de layout adiado
dessas telas não se desregistrava e o despachante da thread principal entregava o evento a um
objeto já liberado. A queda dependia do reaproveitamento da memória, por isso aparecia e sumia
conforme a coleta da suíte.

Os testes usam um ``QObject`` simples (sem timers), que pode ser destruído em outra thread sem
risco: se a proteção do ``conftest`` sumir, eles falham sem derrubar o processo.
"""

from __future__ import annotations

import gc
import threading
import weakref

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication


def _orphan_qobject_in_cycle(destroyed_in: list[str]) -> weakref.ref:
    """Cria um QObject preso num ciclo de referência (só a coleta cíclica o libera) e o abandona."""
    obj = QObject()
    obj.setObjectName("orfao-em-ciclo")
    obj.self_ref = obj  # ciclo: a contagem de referências sozinha nunca chega a zero
    return weakref.ref(obj, lambda _ref: destroyed_in.append(threading.current_thread().name))


# Teto de alocações na thread de trabalho. A coleta do Python 3.14 é incremental: num heap grande
# (a suíte inteira) ela precisa de muitas coletas jovens até alcançar o objeto abandonado.
_MAX_WORKER_ALLOCATIONS = 1_000_000


def _allocate_in_worker(destroyed_in: list[str]) -> int:
    """Aloca contêineres vivos numa thread de trabalho até o objeto ser liberado ou até o teto.

    Objetos vivos (e não lixo) mantêm a memória limitada com a coleta desligada: tudo é liberado
    pela contagem de referências quando a lista é descartada. Devolve quantos foram alocados.
    """
    allocated = [0]

    def churn() -> None:
        keep: list[list] = []
        for i in range(_MAX_WORKER_ALLOCATIONS):
            keep.append([])
            if i % 5_000 == 0 and destroyed_in:
                break
        allocated[0] = len(keep)

    worker = threading.Thread(target=churn, name="trabalho-alocador")
    worker.start()
    worker.join()
    return allocated[0]


def test_automatic_gc_is_off_during_the_suite():
    assert not gc.isenabled()


def test_qt_object_in_cycle_is_not_freed_by_worker_thread_allocations():
    QApplication.instance() or QApplication([])
    gc.collect()  # zera os contadores: nenhuma coleta automática na thread principal até o join
    destroyed_in: list[str] = []
    ref = _orphan_qobject_in_cycle(destroyed_in)

    allocated = _allocate_in_worker(destroyed_in)

    assert destroyed_in == [], (
        f"objeto do Qt liberado fora da thread principal após {allocated} alocações"
    )
    assert ref() is not None


def test_garbage_left_by_a_test_is_freed_on_the_main_thread_at_teardown():
    QApplication.instance() or QApplication([])
    destroyed_in: list[str] = []
    ref = _orphan_qobject_in_cycle(destroyed_in)

    gc.collect(0)  # o mesmo que a fixture do conftest faz ao fim de cada teste

    assert destroyed_in == ["MainThread"]
    assert ref() is None
