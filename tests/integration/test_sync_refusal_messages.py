# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Recusas da sincronização explicadas em português claro (4/12/2026).

Quatro recusas do caminho de recuperação ganham tipo próprio e uma mensagem que diz o que
aconteceu, que nada foi aplicado e o que fazer. O texto técnico continua na exceção (e no
registro), mas não vai para a tela.
"""

from __future__ import annotations

import uuid
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.management_service import SyncOverviewDTO, SyncPeerSummaryDTO
from coopera.application.sync.refusal_messages import describe_sync_refusal
from coopera.config import config
from coopera.domain.exceptions import (
    SyncCausalError,
    SyncEquivocationError,
    SyncOriginSuspendedError,
    SyncPairingNotActiveError,
    SyncStaleGenerationError,
)
from coopera.infrastructure.sync.generation_guard import require_operational_generation
from coopera.presentation.views.sync_view import SyncView
from tests.integration.test_sync_inbox_and_ack import _make_batch, _make_v1_event

NAMES = {"estacao-sede": "Sede", "estacao-barracao": "Barracão"}
JARGON = ("fingerprint", "slot", "ACTIVE", "dataset", "peer", "seq=", "EQUIVOCATION", "SUPERSEDED")


def _equivocation() -> SyncEquivocationError:
    return SyncEquivocationError(
        "EQUIVOCATION_DETECTED: conflito de fingerprint no slot (g, estacao-sede, seq=2). Origem suspensa.",
        origin_device_id="estacao-sede", sequence=2,
    )


def _suspended() -> SyncOriginSuspendedError:
    return SyncOriginSuspendedError(
        "Fluxo da origem 'estacao-sede' não está ACTIVE (status: SUSPENDED).",
        origin_device_id="estacao-sede", reason="EQUIVOCATION_DETECTED",
    )


def _stale() -> SyncStaleGenerationError:
    return SyncStaleGenerationError("A geração informada diverge da geração atual do dataset.")


def _pairing() -> SyncPairingNotActiveError:
    return SyncPairingNotActiveError(
        "Nenhum emparelhamento ACTIVE encontrado para peer 'estacao-barracao' na geração 'g'.",
        peer_id="estacao-barracao",
    )


def _plain(text: str) -> str:
    """O texto para o produtor, sem a linha do código de suporte."""
    return text.split("Código para o suporte:")[0]


@pytest.mark.parametrize(
    ("make", "code", "must_have"),
    [
        (_equivocation, "EQUIVOCATION_DETECTED",
         ["«Sede»", "número", "copia à mão", "Nada deste pacote foi aplicado", "não reenvie",
          "restauração do programa", "recuperação coordenada"]),
        (_suspended, "ORIGIN_SUSPENDED",
         ["«Sede»", "bloqueados", "número de lançamento repetido", "Nada deste pacote foi aplicado",
          "restauração do programa", "recuperação coordenada"]),
        (_stale, "GENERATION_MISMATCH",
         ["geração da sincronização", "recomeço", "Nada deste pacote foi aplicado", "readesão com troca dos dados",
          "planilha"]),
        (_pairing, "PAIRING_NOT_ACTIVE",
         ["«Barracão»", "pareamento ativo", "recomeço", "Nada foi enviado nem aplicado", "código de adesão",
          "readesão"]),
    ],
)
def test_each_refusal_says_what_happened_and_what_to_do(make, code, must_have):
    text = describe_sync_refusal(make(), NAMES)
    assert text is not None
    plain = _plain(text)
    lowered = plain.lower()
    for phrase in must_have:
        assert phrase.lower() in lowered, (phrase, plain)
    assert "O que fazer:" in plain
    for word in JARGON:
        assert word not in plain, (word, plain)
    assert text.rstrip().endswith(f"Código para o suporte: {code}")


def test_unknown_device_falls_back_to_its_identifier():
    text = describe_sync_refusal(_equivocation(), {})
    assert "«estacao-sede»" in text


def test_suspension_for_another_reason_does_not_blame_repeated_numbering():
    other = SyncOriginSuspendedError("Fluxo suspenso.", origin_device_id="estacao-sede", reason="OUTRO_MOTIVO")
    plain = _plain(describe_sync_refusal(other, NAMES))
    assert "bloqueados" in plain and "repetido" not in plain


def test_other_refusals_keep_the_previous_generic_handling():
    assert describe_sync_refusal(SyncCausalError("Lote rejeitado: qualquer outro motivo."), NAMES) is None
    assert describe_sync_refusal(ValueError("x"), NAMES) is None


def test_inbox_raises_the_new_types_and_keeps_the_technical_text(db_session):
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    remote, ent_id = "estacao-sede", str(uuid.uuid4())
    first = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=1, entity_id=ent_id, name="Original")
    other = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=1, entity_id=ent_id, name="Outra")
    inbox = SyncInboxService(db_session)
    inbox.ingest_batch(_make_batch(gen_id, remote, [first]))

    with pytest.raises(SyncEquivocationError, match="EQUIVOCATION_DETECTED") as clash:
        inbox.ingest_batch(_make_batch(gen_id, remote, [other]))
    assert clash.value.origin_device_id == remote and clash.value.sequence == 1

    later = _make_v1_event(gen_id=gen_id, origin_device_id=remote, sequence=2, entity_id=str(uuid.uuid4()), name="X")
    with pytest.raises(SyncOriginSuspendedError, match="não está ACTIVE") as blocked:
        inbox.ingest_batch(_make_batch(gen_id, remote, [later]))
    assert blocked.value.origin_device_id == remote
    assert blocked.value.reason == "EQUIVOCATION_DETECTED"


def test_generation_guard_raises_stale_generation_type(db_session):
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    assert require_operational_generation(db_session, gen_id) == gen_id
    with pytest.raises(SyncStaleGenerationError, match="diverge da geração atual"):
        require_operational_generation(db_session, str(uuid.uuid4()))


@pytest.mark.parametrize("make", [_equivocation, _suspended, _stale, _pairing])
def test_import_screen_shows_the_plain_explanation(monkeypatch, make):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [
        SyncPeerSummaryDTO("estacao-sede", "Sede", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True),
        SyncPeerSummaryDTO("estacao-barracao", "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True),
    ]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    error = make()
    service.import_peer_package.side_effect = error
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("fixture.coopera-data", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("comprovante.coopera-data", ""))
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    view = SyncView(service)
    view.refresh()

    view.btn_import_pkg.click()
    app.processEvents()

    assert len(shown) == 1
    _title, message = shown[0]
    assert message == describe_sync_refusal(error, NAMES)
    assert str(error) not in message and "solicite outra cópia" not in message
    view.close()


def test_export_screen_explains_missing_pairing_after_restart(monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [
        SyncPeerSummaryDTO("estacao-barracao", "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=False),
    ]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    service.export_peer_package.side_effect = _pairing()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("saida.coopera-data", ""))
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    view = SyncView(service)
    view.refresh()

    view._on_export_package()
    app.processEvents()

    assert len(shown) == 1
    assert shown[0][1] == describe_sync_refusal(_pairing(), NAMES)
    assert "Nenhum emparelhamento" not in shown[0][1]
    view.close()
