# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Nomes no lugar de identificadores na adesão e na readesão (decisão "Sim, corrija os nomes", 5/12/2026).

Conferência no executável (incremento 43): a estação principal aparecia sempre como "Estação
principal", porque a tela nunca enviava o nome dela; a recusa de pacote de outra estação mostrava
só identificadores; e "Preparar adesão de estação" falava em "estação nova" mesmo numa readesão.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from coopera.application.sync.management_service import SyncOverviewDTO, SyncPeerSummaryDTO
from coopera.application.sync.spoke_join import JoinPackageIssuedDTO, JoinPreparationCheckDTO
from coopera.domain.exceptions import ValidationError
from coopera.presentation.views.sync_view import SyncView
from tests.integration import test_spoke_join as join_tests
from tests.integration.test_spoke_join import join  # noqa: F401 - fixture

ISSUED = JoinPackageIssuedDTO(join_id="j", package_path="C:/p/a.coopera-join", join_code="ABCD", spoke_device_id="b",
                              spoke_device_name="Barracão", sync_generation_id="g", entities_count=3,
                              origin_frontiers=())


def _app():
    return QApplication.instance() or QApplication([])


class _Inputs:
    """Respostas de QInputDialog.getText em ordem; guarda rótulo e texto pré-preenchido."""

    def __init__(self, monkeypatch, answers):
        self.calls: list[tuple[str, str]] = []
        self.warnings: list[tuple[str, str]] = []
        answers = list(answers)

        def get_text(_parent, _title, label, *rest, **kw):
            prefilled = kw.get("text", rest[1] if len(rest) > 1 else "")
            self.calls.append((label, prefilled))
            answer = answers.pop(0)
            if isinstance(answer, tuple):
                return answer
            return (prefilled if answer is None else answer), True

        monkeypatch.setattr(QInputDialog, "getText", get_text)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: ("C:/p/a.coopera-join", ""))
        monkeypatch.setattr(QMessageBox, "warning", lambda _p, t, m, *a: self.warnings.append((t, m)))
        monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)


def _view(service, peers=()):
    service.get_overview.return_value = SyncOverviewDTO("geracao-nova", "estacao-sede", 1, 0, 0)
    service.list_peers.return_value = list(peers)
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    service.export_join_package.return_value = ISSUED
    # Conferência antes dos nomes (incremento 59): por padrão, estação que pode receber pacote.
    service.check_join_preparation.side_effect = lambda *, spoke_device_id: JoinPreparationCheckDTO(
        spoke_device_id=spoke_device_id.strip(), known_name=None)
    view = SyncView(service)
    view.refresh()
    return view


def test_prepare_join_sends_this_station_name_prefilled_with_the_last_one(monkeypatch):
    _app()
    service = Mock()
    service.suggest_hub_device_name.return_value = "Sede"
    inputs = _Inputs(monkeypatch, ["estacao-roca", "Roça do Rio", None])
    view = _view(service)

    view._on_prepare_join()

    assert "estação nova" not in inputs.calls[0][0]
    assert inputs.calls[1] == ("Nome da estação nova:", "")
    assert "desta estação" in inputs.calls[2][0] and inputs.calls[2][1] == "Sede"
    service.export_join_package.assert_called_once_with(
        spoke_device_id="estacao-roca", spoke_device_name="Roça do Rio", output_path="C:/p/a.coopera-join",
        hub_device_name="Sede",
    )
    view.close()


def test_known_station_gets_its_name_prefilled_and_rejoin_wording(monkeypatch):
    _app()
    service = Mock()
    service.suggest_hub_device_name.return_value = ""
    peers = [SyncPeerSummaryDTO("estacao-barracao", "Barracão", "SPOKE", "PAIRED", 0, 0, has_active_pairing=False)]
    inputs = _Inputs(monkeypatch, [" estacao-barracao ", None, "Sede da Cooperativa"])
    view = _view(service, peers)

    view._on_prepare_join()

    label, prefilled = inputs.calls[1]
    assert prefilled == "Barracão" and "readesão" in label and "estação nova" not in label
    assert inputs.calls[2][1] == ""
    service.export_join_package.assert_called_once_with(
        spoke_device_id="estacao-barracao", spoke_device_name="Barracão", output_path="C:/p/a.coopera-join",
        hub_device_name="Sede da Cooperativa",
    )
    view.close()


def test_empty_station_name_cancels_without_preparing(monkeypatch):
    _app()
    service = Mock()
    service.suggest_hub_device_name.return_value = ""
    # Inc 197 (J9-02): nome em branco exibe aviso e mantém o diálogo aberto até cancelar ou preencher
    inputs = _Inputs(monkeypatch, ["estacao-roca", "Roça do Rio", "   ", ("", False)])
    view = _view(service)
    view._on_prepare_join()
    assert len(inputs.warnings) == 1
    assert not service.export_join_package.called
    view.close()


def test_hub_name_suggestion_comes_from_the_last_issued_package(db_session, join, tmp_path):  # noqa: F811
    st = join
    assert st["h"].suggest_hub_device_name() == ""
    join_tests._issue(st, tmp_path)
    assert join_tests._audits(db_session, "JOIN_PACKAGE_ISSUED")[-1]["hub_device_name"] == "Sede"
    assert st["h"].suggest_hub_device_name() == "Sede"


def test_refusal_for_another_station_shows_names(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = join_tests._issue(st, tmp_path)
    with pytest.raises(ValidationError, match="preparado para outra estação") as refused:
        join_tests._accept(st, monkeypatch, issued, identity="outra-estacao")
    text = str(refused.value)
    assert "«Estação nova»" in text and "«Sede»" in text
    assert "outra-estacao" in text and join_tests.NEW in text  # identidades ficam para o suporte
    join_tests._untouched(st)


def test_refusal_on_the_station_that_prepared_the_package(join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    issued = join_tests._issue(st, tmp_path)
    with pytest.raises(ValidationError, match="preparado neste próprio computador") as refused:
        join_tests._accept(st, monkeypatch, issued, identity=st["h_id"])
    assert "«Estação nova»" in str(refused.value)
    join_tests._untouched(st)
