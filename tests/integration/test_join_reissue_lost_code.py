# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Novo pacote de adesão quando o código se perdeu (incremento 57, 5/12/2026).

Decisão do responsável pelo produto ("Allow a new package (Recommended)"): se o pareamento com a
estação veio de um pacote de adesão registrado aqui e esta estação nunca recebeu nada dela (nenhum
lançamento, comprovante, entrega ou outro registro depois do pacote), a estação principal pode
preparar outro, depois de confirmar um aviso. O pareamento anterior é encerrado com auditoria e a
chave dele é apagada depois de confirmar: o pacote anterior deixa de valer. Fora disso, a recusa
continua, em português claro e com o nome da estação. Bases sintéticas (fixture ``join``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.sync.management_service import SyncManagementService
from coopera.domain.exceptions import SyncCausalError, SyncJoinReissueRequiredError
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncOriginStateModel,
    SyncPairingModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
)
from tests.integration.test_spoke_join import (  # noqa: F401 - join é fixture
    NEW,
    _accept,
    _audits,
    _identity,
    _issue,
    _members,
    join,
)


def _reissue(st, tmp_path, name):
    return st["h"].export_join_package(
        spoke_device_id=NEW, spoke_device_name="Estação nova", output_path=tmp_path / name,
        hub_device_name="Sede", replace_unused_join=True,
    )


def _pairings(session):
    session.expire_all()
    return session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == NEW)
                           .order_by(SyncPairingModel.created_at_utc)).all()


def _state(session, st):
    rows = _pairings(session)
    return ([(p.pairing_id, p.status, p.channel_key_ref) for p in rows], sorted(st["h_keys"]._store),
            session.scalar(select(func.count()).select_from(AuditLogModel)))


def test_unused_package_needs_confirmation_then_a_new_one_replaces_it(db_session, join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    first = _issue(st, tmp_path, "adesao-1.coopera-join")
    before = _state(db_session, st)

    # Sem confirmação: pergunta, com o nome da estação, e nada muda.
    with pytest.raises(SyncJoinReissueRequiredError) as asked:
        _issue(st, tmp_path, "adesao-2.coopera-join")
    assert asked.value.station_name == "Estação nova" and asked.value.previous_join_id == first.join_id
    message = str(asked.value)
    assert "«Estação nova»" in message and NEW not in message and "deixa de valer" in message
    assert not (tmp_path / "adesao-2.coopera-join").exists()
    assert _state(db_session, st) == before

    # Com confirmação: pareamento anterior encerrado, chave anterior apagada, pacote novo.
    second = _reissue(st, tmp_path, "adesao-2.coopera-join")
    assert second.join_id != first.join_id and second.join_code != first.join_code
    old, new = _pairings(db_session)
    assert old.status == "SUPERSEDED" and old.closed_at_utc is not None
    assert new.status == "ACTIVE" and first.join_id not in new.channel_key_ref
    assert old.channel_key_ref not in st["h_keys"]._store and new.channel_key_ref in st["h_keys"]._store
    reissued = _audits(db_session, "JOIN_PACKAGE_REISSUED")
    assert len(reissued) == 1
    assert reissued[0]["previous_join_id"] == first.join_id and reissued[0]["join_id"] == second.join_id
    assert reissued[0]["previous_pairing_id"] == old.pairing_id and reissued[0]["spoke_device_name"] == "Estação nova"
    assert [item["join_id"] for item in _audits(db_session, "JOIN_PACKAGE_ISSUED")] == [first.join_id, second.join_id]

    # O pacote novo funciona na estação e a sincronização segue.
    accepted = _accept(st, monkeypatch, second)
    assert accepted.join_id == second.join_id
    MemberService().create_member(MemberCreateDTO(name="Cooperada sintética C"))
    batch = st["h"].export_peer_package(peer_id=NEW, output_path=tmp_path / "lote.coopera-data")
    with _identity(monkeypatch, NEW):
        imported = st["n"].import_peer_package(
            peer_id=st["h_id"], package_path=batch.package_path, ack_output_path=tmp_path / "ack.coopera-data")
    assert imported.applied_count == 1
    assert _members(st["n_session"])[-1] == "Cooperada sintética C"
    # Inc 218: 2 cooperadas + 12 categorias padrão no retrato, mais a cooperada nova.
    assert st["h"].import_ack_package(peer_id=NEW, package_path=imported.ack_path).events_count == 2 + 12 + 1


def test_station_that_joined_with_the_old_package_stops_syncing(db_session, join, tmp_path, monkeypatch):  # noqa: F811
    """O código não se perdeu de fato e a estação aderiu com o pacote anterior: ela para de sincronizar."""
    st = join
    first = _issue(st, tmp_path, "adesao-1.coopera-join")
    _reissue(st, tmp_path, "adesao-2.coopera-join")
    _accept(st, monkeypatch, first)  # a estação não fala com a principal ao aderir
    MemberService().create_member(MemberCreateDTO(name="Cooperada sintética C"))
    batch = st["h"].export_peer_package(peer_id=NEW, output_path=tmp_path / "lote.coopera-data")
    with _identity(monkeypatch, NEW), pytest.raises(Exception):  # noqa: B017 - autenticação do canal
        st["n"].import_peer_package(peer_id=st["h_id"], package_path=batch.package_path)
    assert "Cooperada sintética C" not in _members(st["n_session"])


def test_reissue_can_repeat_while_nothing_was_received(db_session, join, tmp_path):  # noqa: F811
    st = join
    _issue(st, tmp_path, "adesao-1.coopera-join")
    _reissue(st, tmp_path, "adesao-2.coopera-join")
    last = _reissue(st, tmp_path, "adesao-3.coopera-join")
    statuses = [p.status for p in _pairings(db_session)]
    assert statuses == ["SUPERSEDED", "SUPERSEDED", "ACTIVE"]
    assert len(st["h_keys"]._store) == 1 and last.join_id in next(iter(st["h_keys"]._store))
    assert len(_audits(db_session, "JOIN_PACKAGE_REISSUED")) == 2


def _sent_to_station(db_session, st, tmp_path, monkeypatch, first):
    MemberService().create_member(MemberCreateDTO(name="Cooperada sintética C"))
    st["h"].export_peer_package(peer_id=NEW, output_path=tmp_path / "lote.coopera-data")


def _receipt_from_station(db_session, st, tmp_path, monkeypatch, first):
    _accept(st, monkeypatch, first)
    MemberService().create_member(MemberCreateDTO(name="Cooperada sintética C"))
    batch = st["h"].export_peer_package(peer_id=NEW, output_path=tmp_path / "lote.coopera-data")
    with _identity(monkeypatch, NEW):
        imported = st["n"].import_peer_package(
            peer_id=st["h_id"], package_path=batch.package_path, ack_output_path=tmp_path / "ack.coopera-data")
    st["h"].import_ack_package(peer_id=NEW, package_path=imported.ack_path)


def _entries_from_station(db_session, st, tmp_path, monkeypatch, first):
    db_session.add(SyncOriginStateModel(
        sync_generation_id=st["generation"], origin_device_id=NEW, status="ACTIVE",
        baseline_frontier_sequence=0, last_applied_contiguous_sequence=1, custody_contiguous_sequence=1,
        highest_seen_sequence=1, updated_at_utc=datetime.now(UTC),
    ))
    db_session.commit()


def _receipt_without_progress(db_session, st, tmp_path, monkeypatch, first):
    # Comprovante que não avança nada (só o horário do ponto de controle muda).
    checkpoint = db_session.get(SyncPeerStreamCheckpointModel, (NEW, st["generation"], st["h_id"]))
    checkpoint.updated_at_utc = checkpoint.updated_at_utc + timedelta(seconds=5)
    db_session.commit()


def _recovery_record_mentions_station(db_session, st, tmp_path, monkeypatch, first):
    SyncManagementService._audit(db_session, "SyncRecoveryChallengeResponse", "desafio-sintetico", {
        "peer_id": NEW, "event": "RECOVERY_RESPONSE_RECEIVED"})
    row = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_id == "desafio-sintetico")).one()
    row.timestamp = datetime.now(UTC) + timedelta(seconds=5)
    db_session.commit()


@pytest.mark.parametrize("what_happened", [
    _sent_to_station, _receipt_from_station, _entries_from_station, _receipt_without_progress,
    _recovery_record_mentions_station,
], ids=["entrega", "comprovante", "lancamentos", "comprovante-sem-avanco", "registro-de-recuperacao"])
def test_station_with_any_exchange_after_the_package_is_refused_by_name(
        db_session, join, tmp_path, monkeypatch, what_happened):  # noqa: F811
    st = join
    first = _issue(st, tmp_path, "adesao-1.coopera-join")
    what_happened(db_session, st, tmp_path, monkeypatch, first)
    before = _state(db_session, st)
    for confirmed in (False, True):
        with pytest.raises(SyncCausalError) as refused:
            st["h"].export_join_package(
                spoke_device_id=NEW, spoke_device_name="Estação nova", output_path=tmp_path / "adesao-2.coopera-join",
                hub_device_name="Sede", replace_unused_join=confirmed)
        assert not isinstance(refused.value, SyncJoinReissueRequiredError)
        message = str(refused.value)
        assert "«Estação nova»" in message and NEW not in message and "Nada foi alterado" in message
        assert "Revogar dispositivo" in message
    assert not (tmp_path / "adesao-2.coopera-join").exists()
    assert _state(db_session, st) == before


def _pairing_made_another_way(db_session, st):
    pairing = _pairings(db_session)[0]
    pairing.peer_ephemeral_key = "chave-efemera-sintetica"
    db_session.commit()


def _no_record_of_the_package(db_session, st):
    db_session.execute(delete(AuditLogModel).where(AuditLogModel.entity_name == "SyncSpokeJoin"))
    db_session.commit()


def _record_for_another_station(db_session, st):
    row = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "SyncSpokeJoin")).one()
    details = json.loads(row.details_json)
    row.details_json = json.dumps({**details, "spoke_device_id": "outra-estacao"})
    db_session.commit()


@pytest.mark.parametrize("change", [_pairing_made_another_way, _no_record_of_the_package, _record_for_another_station],
                         ids=["pareamento-de-outro-jeito", "sem-registro-do-pacote", "registro-de-outra-estacao"])
def test_pairing_not_made_by_a_recorded_package_is_refused(db_session, join, tmp_path, change):  # noqa: F811
    st = join
    _issue(st, tmp_path, "adesao-1.coopera-join")
    change(db_session, st)
    before = _state(db_session, st)
    with pytest.raises(SyncCausalError) as refused:
        _reissue(st, tmp_path, "adesao-2.coopera-join")
    assert not isinstance(refused.value, SyncJoinReissueRequiredError)
    assert "«Estação nova»" in str(refused.value) and "Nada foi alterado" in str(refused.value)
    assert not (tmp_path / "adesao-2.coopera-join").exists()
    assert _state(db_session, st) == before


def test_failure_during_reissue_keeps_the_previous_package_valid(db_session, join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    _issue(st, tmp_path, "adesao-1.coopera-join")
    before = _state(db_session, st)
    original = SyncManagementService._audit

    def failing_on_issue(session, entity_name, entity_id, details):
        if details.get("event") == "JOIN_PACKAGE_ISSUED":
            raise RuntimeError("falha simulada na auditoria")
        return original(session, entity_name, entity_id, details)

    monkeypatch.setattr(SyncManagementService, "_audit", staticmethod(failing_on_issue))
    with pytest.raises(RuntimeError, match="falha simulada"):
        _reissue(st, tmp_path, "adesao-2.coopera-join")
    assert not (tmp_path / "adesao-2.coopera-join").exists()
    assert _state(db_session, st) == before
    assert [p.status for p in _pairings(db_session)] == ["ACTIVE"]


def test_commit_failure_during_reissue_keeps_the_previous_key(db_session, join, tmp_path, monkeypatch):  # noqa: F811
    st = join
    _issue(st, tmp_path, "adesao-1.coopera-join")
    before = _state(db_session, st)

    def failing_commit():
        raise RuntimeError("falha simulada ao confirmar a transação")

    monkeypatch.setattr(db_session, "commit", failing_commit)
    with pytest.raises(RuntimeError, match="falha simulada ao confirmar"):
        _reissue(st, tmp_path, "adesao-2.coopera-join")
    monkeypatch.undo()
    assert not (tmp_path / "adesao-2.coopera-join").exists()
    assert _state(db_session, st) == before


def test_station_of_a_previous_generation_still_gets_a_rejoin_package(db_session, join, tmp_path):  # noqa: F811
    """Sem pareamento nesta geração, o caminho da readesão não muda (nada a substituir)."""
    st = join
    db_session.add(SyncPeerModel(
        peer_id="estacao-antiga", device_name="Antiga", role="SPOKE", public_identity_key="sintetica",
        status="PAIRED", paired_at_utc=datetime.now(UTC), created_at_utc=datetime.now(UTC),
        updated_at_utc=datetime.now(UTC),
    ))
    db_session.commit()
    issued = st["h"].export_join_package(spoke_device_id="estacao-antiga", spoke_device_name="Antiga",
                                         output_path=tmp_path / "antiga.coopera-join", replace_unused_join=True)
    assert issued.spoke_device_name == "Antiga"
    assert _audits(db_session, "JOIN_PACKAGE_REISSUED") == []


# --- Tela: a recusa vira uma pergunta com aviso ------------------------------------------------

def _ui(monkeypatch, *, answer, peers=()):
    from unittest.mock import Mock

    from PySide6.QtWidgets import QMessageBox

    from tests.integration.test_sync_join_names import ISSUED, _app, _Inputs, _view

    _app()
    service = Mock()
    service.suggest_hub_device_name.return_value = "Sede"
    inputs = _Inputs(monkeypatch, [NEW, "Barracão", None])
    questions, warnings = [], []

    def question(_parent, title, text, buttons, default):
        questions.append((title, text, default))
        return answer

    monkeypatch.setattr(QMessageBox, "question", question)
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, text: warnings.append((title, text)))
    view = _view(service, peers)
    service.export_join_package.side_effect = [
        SyncJoinReissueRequiredError("Já foi preparado um pacote… deixa de valer.", station_name="Barracão",
                                     previous_join_id="j-anterior"),
        ISSUED,
    ]
    return view, service, inputs, questions, warnings


def _known_peer():
    from coopera.application.sync.management_service import SyncPeerSummaryDTO

    return [SyncPeerSummaryDTO(NEW, "Barracão", "SPOKE", "PAIRED", 2, 2, has_active_pairing=True)]


def test_screen_asks_with_a_warning_and_retries_only_after_yes(monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    view, service, inputs, questions, warnings = _ui(
        monkeypatch, answer=QMessageBox.StandardButton.Yes, peers=_known_peer())
    view._on_prepare_join()

    assert warnings == [] and len(questions) == 1
    _title, text, default = questions[0]
    assert default == QMessageBox.StandardButton.No
    assert "«Barracão»" in text and NEW not in text
    assert "código" in text and "deixa de valer" in text and "reinstal" in text
    first, second = service.export_join_package.call_args_list
    assert "replace_unused_join" not in first.kwargs
    assert second.kwargs == {**first.kwargs, "replace_unused_join": True}
    # Estação já pareada nesta etapa: o texto não promete readesão.
    assert "readesão" not in inputs.calls[1][0] and inputs.calls[1][1] == "Barracão"
    view.close()


def test_screen_does_nothing_when_the_answer_is_no(monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    view, service, _inputs, questions, warnings = _ui(monkeypatch, answer=QMessageBox.StandardButton.No)
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.text()) or 0)
    view._on_prepare_join()

    assert len(questions) == 1 and warnings == [] and shown == []
    assert service.export_join_package.call_count == 1
    view.close()
