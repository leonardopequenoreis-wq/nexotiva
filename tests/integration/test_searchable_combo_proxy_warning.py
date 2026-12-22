# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Aviso do Qt "inconsistent changes reported by source model" nos combos com busca (21/12/2026).

O log técnico do executável (que passou a receber os avisos nativos do Qt, C-11) mostrou dois avisos
na conferência na tela de D1/D3; vinham de Relatórios.refresh(). Causa: ``combo.clear()`` esvazia o campo de texto, e ``textChanged`` chamava
``set_query``, que invalidava o filtro do proxy dentro da notificação de remoção do modelo de origem,
antes de o próprio proxy processá-la. Agora a consulta fica guardada até a mudança terminar.
"""

import os

import pytest
from PySide6.QtCore import qInstallMessageHandler
from PySide6.QtWidgets import QApplication, QComboBox

from coopera.presentation.components.searchable_combo import configure_searchable_combo

WARNING = "inconsistent changes reported by source model"


@pytest.fixture
def qt_messages():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    messages: list[str] = []
    previous = qInstallMessageHandler(lambda _mode, _ctx, msg: messages.append(msg))
    yield messages
    qInstallMessageHandler(previous)


def _inconsistent(messages):
    return [m for m in messages if WARNING in m]


def test_refilling_a_searchable_combo_does_not_confuse_the_proxy(qt_messages):
    combo = QComboBox()
    proxy = configure_searchable_combo(combo)
    for _ in range(3):  # como o refresh() das telas: limpa e preenche de novo
        combo.clear()
        combo.addItems(["Ana Souza", "Bia Lima", "José"])
    assert _inconsistent(qt_messages) == []
    assert proxy.rowCount() == 1  # o campo mostra "Ana Souza", e o filtro segue o texto do campo


def test_search_still_ignores_accents_after_refill(qt_messages):
    combo = QComboBox()
    proxy = configure_searchable_combo(combo)
    combo.addItems(["x"])
    combo.clear()
    assert proxy.rowCount() == 0 and proxy._query == ""  # a consulta guardada foi aplicada no fim
    combo.addItems(["Ana", "Ângela", "José"])
    combo.lineEdit().setText("ang")
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == ["Ângela"]
    combo.lineEdit().setText("jose")
    assert [proxy.index(r, 0).data() for r in range(proxy.rowCount())] == ["José"]
    assert _inconsistent(qt_messages) == []


def test_query_typed_during_a_source_change_is_applied_when_it_ends(qt_messages):
    combo = QComboBox()
    proxy = configure_searchable_combo(combo)
    combo.addItems(["Ana", "Bia"])
    model = combo.model()
    model.layoutAboutToBeChanged.emit()
    proxy.set_query("bia")
    assert proxy._query != "bia"  # adiada enquanto a origem muda
    model.layoutChanged.emit()
    assert proxy._query == "bia" and proxy.rowCount() == 1


def test_reports_view_refresh_does_not_trigger_the_warning(test_engine, qt_messages):
    """Origem real dos dois avisos do log: Relatórios.refresh() limpa os dois combos de cooperado.

    ``blockSignals`` no combo não silencia o ``textChanged`` do campo de texto interno, por isso
    a correção fica no proxy, e não na tela.
    """
    from coopera.application.dtos import MemberCreateDTO
    from coopera.application.member_service import MemberService
    from coopera.presentation.main_window import MainWindow

    MemberService().create_member(MemberCreateDTO(name="Produtora Sintética Relatório", community="Ramal 1"))
    window = MainWindow()
    for view in ("reports", "dashboard", "reports"):
        window._on_navigate(view)
    QApplication.processEvents()
    combo = window.view_reports.member_combo
    assert combo.count() == 2 and combo._search_proxy.rowCount() >= 1
    window.close()
    assert _inconsistent(qt_messages) == []
