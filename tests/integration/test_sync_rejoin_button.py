# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Botão próprio para a readesão com troca dos dados (decisão "Botão separado", 4/12/2026).

"Aderir com código" só fica ativo numa instalação sem sincronização, então a estação que ficou
na geração encerrada pelo recomeço não tinha como iniciar a readesão pela tela. Agora há o botão
"Readesão com troca dos dados". Antes de pedir a pasta do backup e o nome da planilha, uma prévia
só de leitura confere o pacote e o código e mostra o que vai para a planilha.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from coopera.application.sync.management_service import (
    RejoinIdentityDTO,
    SyncOverviewDTO,
    SyncPeerSummaryDTO,
)
from coopera.application.sync.spoke_join import (
    JoinAcceptedDTO,
    JoinPackageIssuedDTO,
    RejoinPreviewDTO,
)
from coopera.domain.exceptions import SyncCausalError, SyncOperationAlreadyDoneError
from coopera.presentation.views.sync_view import SyncView
from tests.integration import test_spoke_join as join_tests
from tests.integration import test_spoke_rejoin as rejoin_tests
from tests.integration.test_spoke_join import join  # noqa: F401 - fixture
from tests.integration.test_spoke_rejoin import (  # noqa: F401 - fixtures
    PEER,
    quarantine_dir,
    stations,
)

PREVIEW = RejoinPreviewDTO(hub_device_id="estacao-sede", hub_device_name="Sede", local_only_events=3,
                           local_entities=12)


def _app():
    return QApplication.instance() or QApplication([])


def _view(service, *, generation="geracao-antiga", peers=None) -> SyncView:
    service.get_overview.return_value = SyncOverviewDTO(generation, "estacao-barracao", 1, 0, 0)
    service.get_rejoin_identity.return_value = RejoinIdentityDTO("estacao-barracao", renewable=False, already_used=False)
    service.list_peers.return_value = peers or []
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    view = SyncView(service)
    view.refresh()
    return view


class _Dialogs:
    """Respostas das janelas; registra o que foi mostrado."""

    def __init__(self, monkeypatch, *, answers=None):
        self.questions: list[tuple[str, str]] = []
        self.warnings: list[tuple[str, str]] = []
        self.infos: list[tuple[str, str]] = []
        self.folders = 0
        answers = list(answers or [])

        def question(_parent, title, text, *_rest):
            self.questions.append((title, text))
            yes = answers.pop(0) if answers else True
            return QMessageBox.StandardButton.Yes if yes else QMessageBox.StandardButton.No

        def folder(*_args):
            self.folders += 1
            return "C:/backups"

        monkeypatch.setattr(QMessageBox, "question", question)
        monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, text, *_r: self.warnings.append((title, text)))
        monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text, *_r: self.infos.append((title, text)))
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("C:/pacotes/volta.coopera-join", ""))
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", folder)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("C:/rel/so-aqui.csv", ""))
        monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kw: ("ABCD-EFGH-JKLM", True))


def test_rejoin_button_is_enabled_on_a_station_that_already_syncs():
    _app()
    # Decisão D2: só quem aderiu a uma estação principal (par com papel HUB) tem o botão ativo.
    sede = SyncPeerSummaryDTO("estacao-sede", "Sede", "HUB", "PAIRED", 0, 0, has_active_pairing=True)
    view = _view(Mock(), peers=[sede])
    assert view.btn_rejoin.text() == "Readesão com troca dos dados"
    assert view.btn_rejoin.isEnabled() and not view.btn_join.isEnabled()
    fresh = _view(Mock(), generation=None)
    assert not fresh.btn_rejoin.isEnabled() and fresh.btn_join.isEnabled()
    view.close()
    fresh.close()


def test_rejoin_shows_preview_before_asking_for_folders_and_then_swaps(monkeypatch):
    app = _app()
    service = Mock()
    service.preview_rejoin.return_value = PREVIEW
    service.import_join_package.return_value = JoinAcceptedDTO(
        join_id="j", hub_device_id="estacao-sede", hub_device_name="Sede", sync_generation_id="nova",
        entities_count=10, origin_frontiers=(), replaced_local_data=True, previous_generation_id="antiga",
        backup_path="C:/backups/b.coopera-backup", report_path="C:/rel/so-aqui.csv", local_only_events=3,
        removed_records=12,
    )
    dialogs = _Dialogs(monkeypatch)
    view = _view(service)

    view._on_rejoin()
    app.processEvents()

    service.preview_rejoin.assert_called_once_with(
        package_path="C:/pacotes/volta.coopera-join", join_code="ABCD-EFGH-JKLM")
    confirm = dialogs.questions[-1][1]
    assert "«Sede»" in confirm and "3 lançamentos" in confirm and "12 registros" in confirm
    service.import_join_package.assert_called_once_with(
        package_path="C:/pacotes/volta.coopera-join", join_code="ABCD-EFGH-JKLM", replace_local_data=True,
        backup_dir="C:/backups", report_path="C:/rel/so-aqui.csv",
    )
    assert dialogs.warnings == []
    assert dialogs.infos[-1][0] == "Readesão concluída" and "Sede" in dialogs.infos[-1][1]
    view.close()


def test_refused_preview_stops_before_any_folder_is_asked(monkeypatch):
    app = _app()
    service = Mock()
    when = datetime(2026, 12, 4, 19, 47, tzinfo=UTC)
    service.preview_rejoin.side_effect = SyncOperationAlreadyDoneError(
        "x", operation="rejoin", done_at_utc=when, report_path="C:/rel/so-aqui.csv", peer_device_id="estacao-sede",
        peer_name="Sede")
    dialogs = _Dialogs(monkeypatch)
    view = _view(service)

    view._on_rejoin()
    app.processEvents()

    assert dialogs.folders == 0 and not service.import_join_package.called
    assert dialogs.warnings[0][0] == "Readesão já feita" and "já foi feita" in dialogs.warnings[0][1]

    service.preview_rejoin.side_effect = SyncCausalError("A estação principal não reconhece a geração. Nada foi gravado.")
    view._on_rejoin()
    assert dialogs.warnings[1] == ("Readesão não realizada",
                                   "A estação principal não reconhece a geração. Nada foi gravado.")
    assert dialogs.folders == 0 and not service.import_join_package.called
    view.close()


@pytest.mark.parametrize("refuse_at", [0, 1])
def test_cancel_changes_nothing(monkeypatch, refuse_at):
    _app()
    service = Mock()
    service.preview_rejoin.return_value = PREVIEW
    answers = [True, True]
    answers[refuse_at] = False
    _Dialogs(monkeypatch, answers=answers)
    view = _view(service)
    view._on_rejoin()
    assert not service.import_join_package.called
    view.close()


def test_hub_guidance_and_issued_package_point_to_the_new_button():
    _app()
    peers = [SyncPeerSummaryDTO("estacao-barracao", "Barracão", "REGISTERED", "PAIRED", 0, 0,
                                has_active_pairing=False)]
    view = _view(Mock(), generation="geracao-nova", peers=peers)
    view.combo_peers.setCurrentIndex(0)
    view._update_exchange_buttons()
    tips = view.combo_peers.toolTip()
    assert "Readesão com troca dos dados" in tips, tips
    issued = {"join_id": "j", "package_path": "C:/v.coopera-join", "join_code": "ABCD", "spoke_device_id": "b",
              "spoke_device_name": "Barracão", "sync_generation_id": "g", "entities_count": 3,
              "origin_frontiers": ()}
    rejoin_text = SyncView.format_join_issued(JoinPackageIssuedDTO(**issued, is_rejoin=True))
    assert "“Readesão com troca dos dados”" in rejoin_text
    assert "“Aderir com código”" in SyncView.format_join_issued(JoinPackageIssuedDTO(**issued))
    view.close()


def test_service_preview_reads_only_and_refuses_after_the_rejoin(db_session, stations, quarantine_dir,  # noqa: F811
                                                                 tmp_path, monkeypatch):
    st = stations
    rejoin_tests._rotated(db_session, st, monkeypatch, tmp_path)
    issued = rejoin_tests._issue(st, tmp_path)
    assert issued.is_rejoin is True
    before = rejoin_tests._p_state(st)

    with join_tests._identity(monkeypatch, PEER):
        preview = rejoin_tests._p(st).preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)
        with pytest.raises(SyncCausalError, match="Código de adesão incorreto"):
            rejoin_tests._p(st).preview_rejoin(package_path=issued.package_path, join_code=_wrong(issued.join_code))
    assert preview.hub_device_id == st["r_id"] and preview.hub_device_name == "Sede"
    assert preview.local_only_events == 2 and preview.local_entities > 0
    assert rejoin_tests._p_state(st) == before
    assert not (tmp_path / "backups").exists()

    rejoin_tests._rejoin(st, monkeypatch, issued, tmp_path)
    with join_tests._identity(monkeypatch, PEER), pytest.raises(SyncOperationAlreadyDoneError):
        rejoin_tests._p(st).preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)


def _wrong(code: str) -> str:
    """Mesmo formato, último símbolo trocado por outro do alfabeto."""
    from coopera.application.sync.spoke_join import JOIN_CODE_ALPHABET

    last = next(ch for ch in JOIN_CODE_ALPHABET if ch != code[-1])
    return code[:-1] + last


def test_package_for_a_new_installation_is_not_a_rejoin(join, tmp_path):  # noqa: F811
    assert join_tests._issue(join, tmp_path).is_rejoin is False
