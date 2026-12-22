# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Uma palavra só para a "geração" da sincronização (B6, 6/12/2026).

Decisão do responsável pelo produto, "Geração em tudo": os textos da Sincronização usam "geração",
como os botões ("Recomeçar em nova geração") e as planilhas; "etapa de sincronização" sai. A tela
explica a palavra uma vez, na dica da linha "Geração ativa".
"""

from __future__ import annotations

import io
import os
import tokenize
from pathlib import Path

from coopera.application.sync.refusal_messages import GENERATION_HELP, describe_sync_refusal
from coopera.domain.exceptions import SyncPairingNotActiveError, SyncStaleGenerationError
from coopera.presentation.components.readable_tooltip import as_wrapped_tooltip

SRC = Path(__file__).resolve().parents[2] / "src" / "coopera"
SYNC_TEXT_FILES = [
    SRC / "application" / "sync" / "refusal_messages.py",
    SRC / "presentation" / "views" / "sync_view.py",
]


def _literals(path: Path) -> list[tuple[int, str]]:
    kinds = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}
    source = path.read_text(encoding="utf-8")
    return [(tok.start[0], tok.string) for tok in tokenize.generate_tokens(io.StringIO(source).readline)
            if tok.type in kinds]


def test_stale_package_refusal_says_generation():
    text = describe_sync_refusal(SyncStaleGenerationError("técnico"), {})
    assert "Este pacote foi feito numa geração da sincronização diferente da deste computador." in text
    assert "os pacotes da geração anterior não valem mais" in text
    assert "o dispositivo que ficou na geração anterior" in text
    assert "etapa" not in text


def test_missing_pairing_refusal_says_current_generation():
    error = SyncPairingNotActiveError("técnico", peer_id="estacao-barracao")
    text = describe_sync_refusal(error, {"estacao-barracao": "Barracão"})
    assert "pareamento ativo com o dispositivo «Barracão» na geração atual da sincronização" in text
    assert "etapa" not in text


def test_no_sync_text_says_etapa():
    found = [f"{path.name}:{line}: {text}" for path in SYNC_TEXT_FILES for line, text in _literals(path)
             if "etapa" in text.lower()]
    assert not found, "\n".join(found)


def _view_with_unpaired_peer():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from unittest.mock import Mock

    from PySide6.QtWidgets import QApplication

    from coopera.application.sync.management_service import SyncOverviewDTO, SyncPeerSummaryDTO
    from coopera.presentation.views.sync_view import SyncView

    QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [
        SyncPeerSummaryDTO("estacao-barracao", "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=False),
    ]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    view = SyncView(service)
    view.refresh()
    return view


def test_generation_is_explained_once_on_the_screen():
    assert GENERATION_HELP.startswith("Geração: ")
    assert "recomeço" in GENERATION_HELP and "aderir de novo" in GENERATION_HELP
    view = _view_with_unpaired_peer()
    try:
        assert view.lbl_generation.toolTip() == as_wrapped_tooltip(GENERATION_HELP)
    finally:
        view.close()


def test_unpaired_peer_hint_says_generation():
    from coopera.application.dtos import UserDTO
    from coopera.application.session_context import SessionContext
    from coopera.domain.value_objects import UserRole

    SessionContext.set_current_user(UserDTO(id="adm", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR))
    try:
        view = _view_with_unpaired_peer()
        try:
            hint = view.combo_peers.toolTip()
            assert "«Barracão» não tem pareamento ativo nesta geração da sincronização." in hint, hint
            assert "etapa" not in hint
        finally:
            view.close()
    finally:
        SessionContext.clear()
