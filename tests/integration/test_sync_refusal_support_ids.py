# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Recusas com o nome do dispositivo e a identidade só para o suporte (decisão "Sim, corrija o aviso", 5/12/2026).

A tela já mostrava o nome cadastrado nos avisos de numeração repetida, origem bloqueada e falta de
pareamento; a identidade sumia. Seguindo o padrão do incremento 44 (nomes primeiro, identidades para o
suporte), a identidade volta numa linha própria, antes do código para o suporte, só quando o nome a
substituiu no texto.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from coopera.application.sync.management_service import SyncOverviewDTO, SyncPeerSummaryDTO
from coopera.application.sync.refusal_messages import describe_sync_refusal
from coopera.domain.exceptions import (
    SyncEquivocationError,
    SyncOriginSuspendedError,
    SyncPairingNotActiveError,
)
from coopera.presentation.views.sync_view import SyncView

SEDE = "5f1c2a9e-0000-4000-8000-0000000005ed"
BARRACAO = "5f1c2a9e-0000-4000-8000-0000000000ba"
NAMES = {SEDE: "Sede", BARRACAO: "Barracão"}


def _equivocation():
    return SyncEquivocationError("EQUIVOCATION_DETECTED: …", origin_device_id=SEDE, sequence=2)


def _suspended():
    return SyncOriginSuspendedError("suspensa", origin_device_id=SEDE, reason="EQUIVOCATION_DETECTED")


def _pairing():
    return SyncPairingNotActiveError("sem pareamento", peer_id=BARRACAO)


@pytest.mark.parametrize(
    ("make", "name", "device_id", "code"),
    [
        (_equivocation, "Sede", SEDE, "EQUIVOCATION_DETECTED"),
        (_suspended, "Sede", SEDE, "ORIGIN_SUSPENDED"),
        (_pairing, "Barracão", BARRACAO, "PAIRING_NOT_ACTIVE"),
    ],
)
def test_name_in_the_text_and_identity_only_for_support(make, name, device_id, code):
    text = describe_sync_refusal(make(), NAMES)
    body, support = text.split(f"Identidade de «{name}», para o suporte: {device_id}")
    assert f"«{name}»" in body and device_id not in body
    assert support.strip() == f"Código para o suporte: {code}"


@pytest.mark.parametrize("make", [_equivocation, _suspended, _pairing])
def test_unknown_device_keeps_identifier_without_repeating_it(make):
    text = describe_sync_refusal(make(), {})
    assert "para o suporte:" in text and "Identidade de" not in text


def test_import_screen_shows_name_and_support_identity(monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [
        SyncPeerSummaryDTO(SEDE, "Sede", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True),
    ]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    service.import_peer_package.side_effect = _equivocation()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("fixture.coopera-data", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("comprovante.coopera-data", ""))
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[2]))
    view = SyncView(service)
    view.refresh()

    view.btn_import_pkg.click()
    app.processEvents()

    assert len(shown) == 1
    message = shown[0]
    assert message.startswith("O dispositivo «Sede» enviou")
    assert f"Identidade de «Sede», para o suporte: {SEDE}" in message
    view.close()
