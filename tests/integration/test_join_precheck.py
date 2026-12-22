# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conferência antes de pedir nomes e arquivo em "Preparar adesão de estação" (incremento 59, 5/12/2026).

Achado da conferência no exe11: a recusa (estação que já trocou dados) e a pergunta (código
perdido) só apareciam depois de o operador preencher os nomes e escolher onde salvar. Agora a
tela confere logo depois da identidade, com uma consulta só de leitura; a conferência definitiva
continua na hora de gravar. Bases sintéticas (fixture ``join``).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from coopera.application.session_context import SessionContext
from coopera.application.sync.spoke_join import JoinPreparationCheckDTO
from coopera.domain.exceptions import (
    PermissionDeniedError,
    SyncCausalError,
    SyncJoinReissueRequiredError,
    ValidationError,
)
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncOriginStateModel,
    SyncPairingModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
)
from tests.integration.test_spoke_join import (  # noqa: F401 - join é fixture
    NEW,
    _issue,
    join,
)


def _snapshot(session, st, tmp_path):
    session.expire_all()
    return (
        [(p.pairing_id, p.status, p.closed_at_utc) for p in session.scalars(select(SyncPairingModel))],
        [(p.peer_id, p.status, p.updated_at_utc) for p in session.scalars(select(SyncPeerModel))],
        [(c.peer_id, c.origin_device_id, c.last_sent_sequence, c.updated_at_utc)
         for c in session.scalars(select(SyncPeerStreamCheckpointModel))],
        session.scalar(select(func.count()).select_from(AuditLogModel)),
        sorted(st["h_keys"]._store), sorted(p.name for p in tmp_path.iterdir()),
    )


def test_new_station_passes_and_nothing_is_written(db_session, join, tmp_path):  # noqa: F811
    st = join
    before = _snapshot(db_session, st, tmp_path)
    checked = st["h"].check_join_preparation(spoke_device_id=f"  {NEW} ")
    assert checked == JoinPreparationCheckDTO(spoke_device_id=NEW, known_name=None)
    assert _snapshot(db_session, st, tmp_path) == before


def test_unused_package_asks_for_confirmation_without_writing(db_session, join, tmp_path):  # noqa: F811
    st = join
    first = _issue(st, tmp_path, "adesao-1.coopera-join")
    before = _snapshot(db_session, st, tmp_path)
    checked = st["h"].check_join_preparation(spoke_device_id=NEW)
    assert checked.needs_reissue_confirmation and checked.known_name == "Estação nova"
    assert checked.previous_join_id == first.join_id
    assert _snapshot(db_session, st, tmp_path) == before
    # Confirmado antes, o pacote sai direto com a confirmação.
    second = st["h"].export_join_package(spoke_device_id=NEW, spoke_device_name="Estação nova",
                                         output_path=tmp_path / "adesao-2.coopera-join", replace_unused_join=True)
    assert second.join_id != first.join_id


def test_station_that_exchanged_data_is_refused_by_name(db_session, join, tmp_path):  # noqa: F811
    st = join
    _issue(st, tmp_path, "adesao-1.coopera-join")
    db_session.add(SyncOriginStateModel(
        sync_generation_id=st["generation"], origin_device_id=NEW, status="ACTIVE",
        baseline_frontier_sequence=0, last_applied_contiguous_sequence=1, custody_contiguous_sequence=1,
        highest_seen_sequence=1, updated_at_utc=datetime.now(UTC),
    ))
    db_session.commit()
    before = _snapshot(db_session, st, tmp_path)
    with pytest.raises(SyncCausalError, match="«Estação nova»") as refused:
        st["h"].check_join_preparation(spoke_device_id=NEW)
    assert not isinstance(refused.value, SyncJoinReissueRequiredError)
    assert _snapshot(db_session, st, tmp_path) == before


@pytest.mark.parametrize(("identity", "message"), [
    ("com espaço", "Identidade da estação nova inválida"),
    (None, "deste computador"),
], ids=["identidade-invalida", "este-computador"])
def test_invalid_identity_is_refused_before_names(join, identity, message):  # noqa: F811
    st = join
    with pytest.raises(ValidationError, match=message):
        st["h"].check_join_preparation(spoke_device_id=identity or st["h_id"])


def test_revoked_station_is_refused(db_session, join, tmp_path):  # noqa: F811
    st = join
    _issue(st, tmp_path)
    st["h"].revoke_peer(peer_id=NEW, reason="Ensaio sintético de revogação")
    with pytest.raises(SyncCausalError, match="revogado"):
        st["h"].check_join_preparation(spoke_device_id=NEW)


def test_check_requires_device_management_permission(join):  # noqa: F811
    st = join
    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        st["h"].check_join_preparation(spoke_device_id=NEW)


# --- Tela: recusa e pergunta antes dos nomes e do arquivo --------------------------------------

def _screen(monkeypatch, *, checked=None, check_error=None, answer=None):
    from unittest.mock import Mock

    from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

    from tests.integration.test_sync_join_names import ISSUED, _app, _Inputs, _view

    _app()
    events: list[str] = []
    service = Mock()
    service.suggest_hub_device_name.return_value = "Sede"
    inputs = _Inputs(monkeypatch, [NEW, None, None])
    original_get_text = QInputDialog.getText  # a resposta de _Inputs

    def get_text(*args, **kwargs):
        events.append("nome-ou-identidade")
        return original_get_text(*args, **kwargs)

    monkeypatch.setattr(QInputDialog, "getText", get_text)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: events.append("salvar") or ("C:/p/a.coopera-join", ""))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda _p, _t, text, _b, default: events.append(("pergunta", text, default)) or answer)
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, text: events.append(("aviso", title, text)))
    view = _view(service)
    service.check_join_preparation.side_effect = check_error  # None: usa o retorno abaixo
    service.check_join_preparation.return_value = checked
    service.export_join_package.return_value = ISSUED
    return view, service, inputs, events


def test_screen_refuses_right_after_the_identity(monkeypatch):
    refusal = SyncCausalError("A estação «Barracão» já está pareada com esta estação e já trocou pacotes…")
    view, service, _inputs, events = _screen(monkeypatch, check_error=refusal)
    view._on_prepare_join()
    assert events == ["nome-ou-identidade", ("aviso", "Adesão não preparada", str(refusal))]
    service.check_join_preparation.assert_called_once_with(spoke_device_id=NEW)
    assert not service.export_join_package.called
    view.close()


def test_screen_asks_before_names_and_sends_the_confirmation(monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    checked = JoinPreparationCheckDTO(spoke_device_id=NEW, known_name="Galpão do Rio",
                                      needs_reissue_confirmation=True, previous_join_id="j-anterior")
    view, service, inputs, events = _screen(monkeypatch, checked=checked, answer=QMessageBox.StandardButton.Yes)
    view._on_prepare_join()

    kinds = [event if isinstance(event, str) else event[0] for event in events]
    assert kinds == ["nome-ou-identidade", "pergunta", "nome-ou-identidade", "nome-ou-identidade", "salvar"]
    _kind, text, default = events[1]
    assert "«Galpão do Rio»" in text and "reinstal" in text and default == QMessageBox.StandardButton.No
    label, prefilled = inputs.calls[1]
    assert prefilled == "Galpão do Rio" and "deixará de valer" in label
    service.export_join_package.assert_called_once_with(
        spoke_device_id=NEW, spoke_device_name="Galpão do Rio", output_path="C:/p/a.coopera-join",
        hub_device_name="Sede", replace_unused_join=True,
    )
    view.close()


def test_screen_stops_at_no_before_names(monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    checked = JoinPreparationCheckDTO(spoke_device_id=NEW, known_name="Galpão do Rio",
                                      needs_reissue_confirmation=True, previous_join_id="j-anterior")
    view, service, _inputs, events = _screen(monkeypatch, checked=checked, answer=QMessageBox.StandardButton.No)
    view._on_prepare_join()
    kinds = [event if isinstance(event, str) else event[0] for event in events]
    assert kinds == ["nome-ou-identidade", "pergunta"]
    assert not service.export_join_package.called
    view.close()
