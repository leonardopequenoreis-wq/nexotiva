# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tela de sincronização: desistir em qualquer pergunta não muda nada, e a recusa aparece explicada.

As operações pedem confirmação, arquivo e motivo antes de agir. Aqui a pessoa responde às primeiras
perguntas e desiste na seguinte, em todos os pontos possíveis. O serviço só pode ser chamado depois da
última resposta, e a recusa dele tem de virar aviso na tela, nunca erro técnico.
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMessageBox,
)

from coopera.domain.exceptions import ValidationError  # noqa: E402
from coopera.domain.value_objects import SyncResolutionStrategy  # noqa: E402
from coopera.infrastructure.database.models import SyncGenerationModel  # noqa: E402
from coopera.presentation.views.sync_view import SyncView  # noqa: E402
from tests.integration import test_recovery_challenge as challenge  # noqa: E402
from tests.integration import test_refused_commands_leave_no_trace as scenario  # noqa: E402

stations = challenge.stations
REFUSAL = "Recusado de propósito pelo teste."
CHANGES = (
    "export_recovery_evidence", "export_recovery_challenge", "respond_recovery_challenge", "respond_recovery_events",
    "quarantine_recovery_events", "apply_recovery_quarantine", "rotate_generation_after_divergence",
    "release_recovered_generation", "export_join_package", "revoke_peer", "import_join_package",
    "activate_local_generation", "export_peer_package", "import_peer_package", "import_ack_package", "resolve_conflict",
    "retry_pending_events", "reject_pending_dependency_event", "reject_pending_waiting_on", "compare_recovery_package",
)
HANDLERS = {
    "_on_activate_v09": "activate_local_generation", "_on_export_package": "export_peer_package",
    "_on_import_package": "import_peer_package", "_on_import_ack": "import_ack_package",
    "_on_export_evidence": "export_recovery_evidence", "_on_compare_evidence": "compare_recovery_package",
    "_on_request_evidence": "export_recovery_challenge", "_on_answer_request": "respond_recovery_challenge",
    "_on_send_events": "respond_recovery_events", "_on_quarantine_events": "quarantine_recovery_events",
    "_on_apply_quarantine": "apply_recovery_quarantine", "_on_rotate_generation": "rotate_generation_after_divergence",
    "_on_release_generation": "release_recovered_generation", "_on_prepare_join": "export_join_package",
    "_on_join": "import_join_package", "_on_rejoin": "import_join_package", "_on_revoke_peer": "revoke_peer",
}


class _Person:
    """Responde às ``patience`` primeiras perguntas e desiste da seguinte."""

    def __init__(self, monkeypatch, folder):
        self.patience, self.asked, self.notices = 0, 0, []
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No

        def ask(accept, give_up):
            def answer(*_args, **_kwargs):
                self.asked += 1
                return accept if self.asked <= self.patience else give_up
            return answer

        def notice(_parent, title="", text="", *args, **_kwargs):
            if args:  # aviso com botões também é uma pergunta
                return ask(yes, no)()
            self.notices.append(f"{title}: {text}")
            return QMessageBox.StandardButton.Ok

        monkeypatch.setattr(QMessageBox, "question", ask(yes, no))
        for name in ("information", "warning", "critical"):
            monkeypatch.setattr(QMessageBox, name, notice)
        monkeypatch.setattr(QMessageBox, "exec", lambda box: self.notices.append(box.text()) or 0)
        monkeypatch.setattr(QDialog, "exec", ask(QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected))
        chosen = str(folder / "arquivo.coopera-data")
        monkeypatch.setattr(QFileDialog, "getSaveFileName", ask((chosen, ""), ("", "")))
        monkeypatch.setattr(QFileDialog, "getOpenFileName", ask((chosen, ""), ("", "")))
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", ask(str(folder), ""))
        for name in ("getText", "getMultiLineText"):
            monkeypatch.setattr(QInputDialog, name, ask(("Motivo sintético", True), ("", False)))


@pytest.fixture
def screen(db_session, stations, monkeypatch, tmp_path):
    db_session.get(SyncGenerationModel, stations["generation"]).status = "ACTIVE"
    db_session.commit()
    QApplication.instance() or QApplication([])
    service, calls = stations["r"], []
    person = _Person(monkeypatch, tmp_path)
    view = SyncView(sync_service=service)
    view.refresh()

    def refuse(name):
        def call(*_args, **_kwargs):
            calls.append(name)
            raise ValidationError(REFUSAL)
        return call

    for name in CHANGES:
        monkeypatch.setattr(service, name, refuse(name))
    monkeypatch.setattr(service, "count_pending_export_events", lambda **_k: 3)
    yield view, person, calls
    view.close()


@pytest.mark.parametrize("handler", sorted(HANDLERS))
def test_giving_up_at_any_question_changes_nothing(screen, handler):
    view, person, calls = screen
    before = scenario._counts()
    for patience in range(8):
        person.patience, person.asked = patience, 0
        person.notices.clear()
        calls.clear()
        getattr(view, handler)()
        assert set(calls) <= {HANDLERS[handler]}, f"{handler} com {patience} respostas"
        assert not calls or person.asked <= patience, f"{handler} agiu depois de a pessoa desistir"
        explained = any(REFUSAL in n or "O arquivo foi recusado" in n for n in person.notices)
        assert not calls or explained, f"{handler} escondeu a recusa: {person.notices}"
        assert not any("Traceback" in n for n in person.notices)
    assert scenario._counts() == before


def test_without_a_selected_station_the_buttons_do_nothing(screen):
    view, person, calls = screen
    person.patience = 9
    view.combo_peers.clear()
    for handler in (
        "_on_export_package", "_on_import_package", "_on_import_ack", "_on_export_evidence", "_on_request_evidence",
        "_on_answer_request", "_on_send_events", "_on_quarantine_events", "_on_compare_evidence",
    ):
        getattr(view, handler)()
    assert calls == [] and person.asked == 0


def test_nothing_new_to_export_is_said_before_choosing_a_file(screen, monkeypatch):
    view, person, calls = screen
    monkeypatch.setattr(view.sync_service, "count_pending_export_events", lambda **_k: 0)
    view._on_export_package()
    assert calls == [] and person.asked == 0 and "Não há lançamentos novos" in person.notices[0]


def test_conflict_and_pending_actions_need_a_selection(screen):
    view, person, calls = screen
    person.patience = 9
    view._on_resolve_selected(SyncResolutionStrategy.KEEP_LOCAL)
    view._on_reject_selected_pending()
    assert calls == []
    view._on_copy_device_id()
    view._on_copy_device_id()  # segundo clique com o aviso "copiado" ainda na tela
    assert QApplication.clipboard().text()
