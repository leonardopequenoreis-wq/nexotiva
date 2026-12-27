# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Recusas das telas de quarentena, liberação e recomeço em português claro (4/12/2026).

Quando liberar ou recomeçar é recusado por impedimentos, a tela lista cada impedimento com o
mesmo texto de “O que falta para liberar?” (com o nome cadastrado do dispositivo), diz que nada
foi alterado e o que fazer. Os textos dos impedimentos deixam de dizer que a aplicação e a
liberação "ainda não existem nesta versão".
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from coopera.application.sync import recovery_readiness
from coopera.application.sync.management_service import SyncOverviewDTO, SyncPeerSummaryDTO
from coopera.application.sync.recovery_readiness import (
    OWN_DIVERGENCES,
    ReadinessBlockerDTO,
    RecoveryReadinessDTO,
)
from coopera.application.sync.refusal_messages import (
    READINESS_TEXT,
    describe_blocker,
    describe_sync_refusal,
)
from coopera.domain.exceptions import SyncCausalError, SyncRecoveryBlockedError
from coopera.presentation.views.sync_view import SyncView

NAMES = {"estacao-barracao": "Barracão"}
CODES = sorted(
    value for name, value in vars(recovery_readiness).items()
    if name.isupper() and isinstance(value, str) and value.upper() == value and "_" in value
)


def _rotate_blocked() -> SyncRecoveryBlockedError:
    return SyncRecoveryBlockedError(
        "Antes de recomeçar, resolva os outros impedimentos (PAR_SEM_CONFIRMACAO_POSTERIOR). Nada foi alterado.",
        operation="rotate", blockers=(("PAR_SEM_CONFIRMACAO_POSTERIOR", "estacao-barracao", 0),),
    )


def _release_blocked() -> SyncRecoveryBlockedError:
    return SyncRecoveryBlockedError(
        "A liberação ainda tem impedimentos (DIVERGENCIAS_NA_DEVOLUCAO, PAR_COM_DIVERGENCIA). Nada foi alterado.",
        operation="release",
        blockers=(("DIVERGENCIAS_NA_DEVOLUCAO", None, 1), ("PAR_COM_DIVERGENCIA", "estacao-barracao", 1)),
    )


def _plain(text: str) -> str:
    return text.split("Código para o suporte:")[0]


def test_every_readiness_code_has_a_plain_text():
    assert len(CODES) >= 16
    missing = [code for code in CODES if code not in READINESS_TEXT]
    assert missing == []
    assert SyncView._READINESS_TEXT is READINESS_TEXT


def test_no_text_says_the_feature_does_not_exist_yet():
    for text in READINESS_TEXT.values():
        assert "ainda não existe" not in text, text
    ready = SyncView.format_recovery_readiness(Mock(
        recovery_pending=True, required_peers=("p",), dispensed_peers=(), uninvolved_peers=(), ready=True,
    ))
    assert "ainda não existe" not in ready and "Liberar sincronização" in ready
    assert "nada foi liberado" in ready.lower()


def test_divergence_texts_point_to_the_new_generation_path():
    for code in ("DIVERGENCIAS_NA_DEVOLUCAO", "DIVERGENCIAS_EM_EVENTOS_DE_OUTROS", "PAR_COM_DIVERGENCIA"):
        assert "Recomeçar em nova geração" in READINESS_TEXT[code], code
    assert "Aplicar eventos guardados" in READINESS_TEXT["QUARENTENA_AINDA_NAO_APLICADA"]


def test_blocker_text_uses_the_registered_device_name():
    assert describe_blocker("PAR_SEM_CONFIRMACAO_POSTERIOR", "estacao-barracao", 0, NAMES).startswith("Barracão:")
    assert describe_blocker("PAR_SEM_CONFIRMACAO_POSTERIOR", "estacao-x", 0, NAMES).startswith("estacao-x:")
    unknown = describe_blocker("CODIGO_NOVO", None, 0, NAMES)
    assert "CODIGO_NOVO" in unknown and "responsável técnico" in unknown


@pytest.mark.parametrize(
    ("make", "must_have"),
    [
        (_rotate_blocked, ["ainda não pode recomeçar em nova geração", "Nada foi alterado",
                           "Barracão: sem confirmação", "Pedir evidência atualizada", "O que fazer:"]),
        (_release_blocked, ["ainda não pode ser liberada", "Nada foi alterado", "Barracão: 1 posição",
                            "Recomeçar em nova geração", "O que fazer:", "O que falta para liberar?"]),
    ],
)
def test_blocked_rotation_and_release_explain_each_blocker(make, must_have):
    text = describe_sync_refusal(make(), NAMES)
    plain = _plain(text)
    for phrase in must_have:
        assert phrase in plain, (phrase, plain)
    for code in CODES:
        assert code not in plain, (code, plain)
    assert text.rstrip().endswith("Código para o suporte: RECOVERY_BLOCKED")


def test_other_rotation_and_release_refusals_keep_their_text():
    assert describe_sync_refusal(SyncCausalError("Não há divergência. Nada foi alterado."), NAMES) is None


def _view(service) -> SyncView:
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [
        SyncPeerSummaryDTO("estacao-barracao", "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True),
    ]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    view = SyncView(service)
    view.refresh()
    return view


def divergence_readiness() -> RecoveryReadinessDTO:
    return RecoveryReadinessDTO("g", "RECOVERY_INCOMPLETE", True, False, None, (), (), (),
                                (ReadinessBlockerDTO(OWN_DIVERGENCES, count=1),), None)


def test_rotation_screen_shows_the_explanation(monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_recovery_readiness.return_value = divergence_readiness()
    service.rotate_generation_after_divergence.side_effect = _rotate_blocked()
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args, **kw: ("Motivo de ensaio bem explicado", True))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("descartadas.csv", ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    view = _view(service)

    view._on_rotate_generation()
    app.processEvents()

    assert shown == [("Nova geração não iniciada", describe_sync_refusal(_rotate_blocked(), NAMES))]
    view.close()


def test_release_screen_shows_the_explanation(monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_recovery_readiness.return_value = Mock(ready=True, blockers=(), required_peers=("estacao-barracao",))
    service.release_recovered_generation.side_effect = _release_blocked()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    view = _view(service)

    view._on_release_generation()
    app.processEvents()

    assert shown == [("Sincronização não liberada", describe_sync_refusal(_release_blocked(), NAMES))]
    view.close()


def test_apply_screen_keeps_plain_messages_that_were_already_plain(monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_recovery_coverage.return_value = Mock(divergent_sequences=(), other_divergent=())
    service.apply_recovery_quarantine.side_effect = SyncCausalError("Mensagem já em português. Nada foi aplicado.")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    view = _view(service)

    view._on_apply_quarantine()
    app.processEvents()

    assert shown == [("Eventos guardados não aplicados", "Mensagem já em português. Nada foi aplicado.")]
    view.close()


# --- Achados da conferência na tela (executável recompilado, 4/12/2026) ---

BARRACAO = "5f1c2a9e-0000-4000-8000-0000000000ba"


def _blocked_readiness():
    return Mock(
        recovery_pending=True, ready=False, required_peers=(BARRACAO,), dispensed_peers=(BARRACAO,),
        uninvolved_peers=(BARRACAO,),
        blockers=(ReadinessBlockerDTO("PAR_SEM_CONFIRMACAO_POSTERIOR", BARRACAO),
                  ReadinessBlockerDTO("DIVERGENCIAS_NA_DEVOLUCAO", None, 1)),
    )


def test_readiness_text_shows_device_names_instead_of_identifiers():
    text = SyncView.format_recovery_readiness(_blocked_readiness(), {BARRACAO: "Barracão"})
    assert BARRACAO not in text
    assert "Dispositivos exigidos: Barracão" in text and "• Barracão: sem confirmação" in text
    assert "PAR_SEM_CONFIRMACAO_POSTERIOR" not in text
    # Sem nomes, continua mostrando o identificador (uso antigo).
    assert BARRACAO in SyncView.format_recovery_readiness(_blocked_readiness())


def test_release_not_ready_says_it_once_and_uses_names(monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_recovery_readiness.return_value = _blocked_readiness()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [
        SyncPeerSummaryDTO(BARRACAO, "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True),
    ]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    view = SyncView(service)
    view.refresh()

    view._on_release_generation()
    app.processEvents()

    assert len(shown) == 1
    assert shown[0][1].count("Ainda não é possível liberar") == 1
    assert BARRACAO not in shown[0][1] and "Barracão" in shown[0][1]
    view.close()


def test_rotation_texts_match_the_rejoin_with_data_swap():
    from coopera.application.sync.generation_rotation import GenerationRotationResultDTO

    warning = SyncView.rotation_warning()
    assert "reinstalad" not in warning
    assert "troca dos dados" in warning and "planilha" in warning
    text = SyncView.format_rotation(GenerationRotationResultDTO(
        rotation_id="x", previous_generation_id="g1", new_generation_id="g2", new_generation_number=2,
        discarded_versions=1, discarded_slots=(("r", 1),), peer_divergences=((BARRACAO, 1),),
        peers_to_rejoin=(BARRACAO,), report_path="D:/descartadas.csv", entities_in_baseline=3,
    ), {BARRACAO: "Barracão"})
    assert BARRACAO not in text and "Precisam aderir de novo: Barracão" in text and "Barracão (1)" in text


def test_peer_without_pairing_explains_the_rejoin(monkeypatch):
    QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = [
        SyncPeerSummaryDTO(BARRACAO, "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=False),
    ]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    view = SyncView(service)
    view.refresh()
    assert not view.btn_export_pkg.isEnabled()
    tip = view.combo_peers.toolTip()
    assert "Barracão" in tip and "Preparar adesão de estação" in tip and "troca dos dados" in tip
    view.close()
