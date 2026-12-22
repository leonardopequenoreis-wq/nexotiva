# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Botão de readesão desativado na estação principal (decisão D2, 5/12/2026).

A readesão com troca dos dados é feita nas outras estações, com o pacote preparado na principal.
Nas conferências do exe7 e do exe8 o botão estava ativo na Sede, e a tentativa só era recusada
depois de escolher o pacote e digitar o código. Agora o botão só fica ativo numa estação que já
aderiu a uma estação principal (conhece um par com papel ``HUB``); na principal ele fica
desativado, com uma dica. A recusa do serviço continua como segunda barreira.
"""

from __future__ import annotations

from unittest.mock import Mock

from PySide6.QtWidgets import QApplication

from coopera.application.sync.management_service import SyncOverviewDTO, SyncPeerSummaryDTO
from coopera.presentation.views.sync_view import SyncView
from tests.integration.test_spoke_join import (  # noqa: F401 - fixture
    NEW,
    _accept,
    _identity,
    _issue,
    join,
)

HUB_TIP = "Preparar adesão de estação"


def _app():
    return QApplication.instance() or QApplication([])


def _view(*, generation, peers):
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO(generation, "local", len(peers), 0, 0)
    service.list_peers.return_value = peers
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    view = SyncView(service)
    view.refresh()
    return view


def _peer(peer_id, name, role):
    return SyncPeerSummaryDTO(peer_id, name, role, "PAIRED", 0, 0, has_active_pairing=True)


def test_disabled_on_the_principal_station_with_a_tip():
    _app()
    sede = _view(generation="g", peers=[_peer("b", "Barracão", "SPOKE")])
    assert not sede.btn_rejoin.isEnabled()
    assert "estação principal" in sede.btn_rejoin.toolTip() and HUB_TIP in sede.btn_rejoin.toolTip()
    assert sede.btn_prepare_join.isEnabled()
    sede.close()


def test_disabled_on_a_principal_station_without_other_stations_yet():
    _app()
    view = _view(generation="g", peers=[])
    assert not view.btn_rejoin.isEnabled() and HUB_TIP in view.btn_rejoin.toolTip()
    view.close()


def test_enabled_on_a_station_that_joined_a_principal_station():
    _app()
    barracao = _view(generation="g", peers=[_peer("s", "Sede", "HUB")])
    assert barracao.btn_rejoin.isEnabled() and barracao.btn_rejoin.toolTip() == ""
    barracao.close()


def test_without_sync_the_button_stays_disabled_without_the_principal_tip():
    _app()
    fresh = _view(generation=None, peers=[])
    assert not fresh.btn_rejoin.isEnabled() and HUB_TIP not in fresh.btn_rejoin.toolTip()
    fresh.close()


def test_roles_from_the_database_after_a_real_join(join, tmp_path, monkeypatch):  # noqa: F811
    _app()
    st = join
    _accept(st, monkeypatch, _issue(st, tmp_path))

    sede = SyncView(st["h"])
    sede.refresh()
    assert not sede.btn_rejoin.isEnabled() and HUB_TIP in sede.btn_rejoin.toolTip()
    sede.close()

    with _identity(monkeypatch, NEW):
        station = SyncView(st["n"])
        station.refresh()
        assert station.btn_rejoin.isEnabled()
        station.close()
