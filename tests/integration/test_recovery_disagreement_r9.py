# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""S-21 do exame duplo-cego (24/12/2026): a Sede restaurada quando os postos discordam entre si.

O posto A voltou a uma cópia antiga por fora do programa e reusou um número: B guarda uma versão, A guarda outra.
A Sede restaurada não tinha nenhuma das duas e ficava sem saída: não aplicava, não liberava e não recomeçava.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from PySide6.QtWidgets import QMessageBox
from sqlalchemy import select

from coopera.application.sync import management_service as management
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.recovery_apply import RecoveryQuarantineApplier, dependents_of
from coopera.domain.exceptions import SyncCausalError, SyncPeersDisagreeError
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import SyncEventModel, SyncOriginStateModel
from coopera.presentation.views.sync_view import SyncView
from tests.integration.test_stage4_sync_r7 import (  # noqa: F401
    KEEP_LOCAL,
    KEEP_REMOTE,
    _confirm,
    _copy,
    _paths,
    _restore,
    net,
)


def _fetch_events(hub, post):
    challenge, answer = _paths(hub, 2)
    with hub.here():
        hub.sync.export_recovery_challenge(peer_id=post.id, output_path=challenge)
    with post.here():
        answer = post.sync.respond_recovery_events(peer_id=hub.id, challenge_path=challenge, output_path=answer)
    with hub.here():
        hub.sync.quarantine_recovery_events(peer_id=post.id, package_path=answer)


def _back_to(copy, station):
    """Volta o banco do posto por fora do programa."""
    station.session.rollback()
    station.session.expire_all()
    file = station.session.get_bind().url.database
    station.session.get_bind().dispose()
    _copy(copy, file)


@pytest.fixture
def disagreeing(net, monkeypatch, tmp_path, request):  # noqa: F811
    """``request.param``: quantos lançamentos A fez depois do número repetido."""
    hub, a, b = net
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    hub_file, a_file = DatabaseManager.get_active_db_path(), a.session.get_bind().url.database
    _copy(hub_file, tmp_path / "sede-antes.sqlite")
    a.session.commit()
    _copy(a_file, tmp_path / "a-antes.sqlite")
    a.member("Versão que B recebeu")
    a.send(hub)
    hub.send(b)
    _back_to(tmp_path / "a-antes.sqlite", a)
    a.member("Versão que A tem")
    for number in range(request.param):
        a.member(f"Depois {number}")
    b.member("Só de B")
    _restore(hub, tmp_path / "sede-antes.sqlite", hub_file)
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    return hub, a, b, request.param


def _codes(hub):
    return {blocker.code for blocker in hub.sync.get_recovery_readiness().blockers}


@pytest.mark.parametrize("disagreeing", [0, 1, 3], indirect=True)
def test_the_hub_leaves_the_disputed_versions_out_and_starts_again(disagreeing, tmp_path):
    hub, a, b, later = disagreeing
    with hub.here():
        with pytest.raises(SyncPeersDisagreeError, match="versões diferentes") as refused:
            hub.sync.apply_recovery_quarantine()
        assert refused.value.count == 1
        applied = hub.sync.apply_recovery_quarantine(exclude_divergent=True)
        assert applied.excluded_slots == tuple((a.id, number) for number in range(1, later + 2))
        assert applied.applied_other == ((b.id, 1),)
        assert "Só de B" in hub.people() and "Versão que A tem" not in hub.people()
        coverage = hub.sync.get_recovery_coverage()
        assert coverage.other_divergent == applied.excluded_slots and coverage.other_quarantined == ()
    for post in (a, b):
        _confirm(hub, post)
    with hub.here():
        assert _codes(hub) == {"DIVERGENCIAS_EM_EVENTOS_DE_OUTROS"}
        with pytest.raises(SyncCausalError):
            hub.sync.release_recovered_generation(confirmed_peer_ids=(a.id, b.id))
        report = tmp_path / "descartadas.csv"
        result = hub.sync.rotate_generation_after_divergence(
            reason="Os postos A e B discordam de um cadastro", report_path=report,
        )
        assert result.discarded_slots == applied.excluded_slots
        assert result.discarded_versions == later + 2, "as duas versões do número repetido e o que veio depois"
        listed = report.read_bytes().decode("utf-8-sig")
        assert "Versão que A tem" in listed and "Versão que B recebeu" in listed
        assert all(f"Depois {number}" in listed for number in range(later))
        assert not hub.sync.get_recovery_readiness().recovery_pending


@pytest.mark.parametrize("disagreeing", [1], indirect=True)
@pytest.mark.parametrize("accepts", [True, False])
def test_the_screen_offers_to_leave_the_disputed_versions_out(disagreeing, monkeypatch, accepts):
    hub, _a, _b, _later = disagreeing
    asked, told = [], []
    yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **_k: (
        asked.append(args[2]), yes if len(asked) == 1 or accepts else no)[1])
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **_k: told.append(args[2]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **_k: told.append("ERRO " + args[2]))
    view = SyncView.__new__(SyncView)
    monkeypatch.setattr(SyncView, "refresh", lambda _self: None)
    view.sync_service = hub.sync
    with hub.here():
        view._on_apply_quarantine()
    assert len(asked) == 2 and "versões diferentes de 1 lançamento que falta" in asked[1]
    assert ("Só de B" in hub.people()) is accepts
    assert len(told) == (1 if accepts else 0) and not any(text.startswith("ERRO") for text in told)


def test_a_queue_waiting_for_a_decision_has_no_missing_number_either(net):  # noqa: F811
    hub, a, _b = net
    hub.move(hub.shared, "da Sede")
    a.move(hub.shared, "de A")
    a.member("Perdida no meio")
    a.member("Última")
    events = [SyncBatchExportService._model_to_event_v1(row) for row in a.session.scalars(select(SyncEventModel).where(
        SyncEventModel.origin_device_id == a.id).order_by(SyncEventModel.sequence))]
    generation = events[0].sync_generation_id

    def apply(some):
        applier = RecoveryQuarantineApplier(
            hub.session, generation_id=generation, local_device_id=hub.id, operator="admin", operator_id=None,
            now=datetime.now(UTC),
        )
        return applier.apply(some)

    with hub.here():
        with pytest.raises(SyncCausalError, match="ordem causal"):
            apply([events[0], events[2]])
        hub.session.rollback()
        assert apply(events)[1] == [(a.id, 1), (a.id, 2), (a.id, 3)]
        state = hub.session.scalar(select(SyncOriginStateModel).where(SyncOriginStateModel.origin_device_id == a.id))
        assert (state.last_applied_contiguous_sequence, state.custody_contiguous_sequence) == (0, 3)


@pytest.mark.parametrize("disputed", ["cadastro", "alteração"])
def test_what_another_station_built_on_the_disputed_version_leaves_with_it(net, monkeypatch, tmp_path, disputed):  # noqa: F811
    """B alterou o registro que só existe na versão disputada e seguiu lançando: a recuperação não pode travar."""
    hub, a, b = net
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    hub_file = DatabaseManager.get_active_db_path()
    _copy(hub_file, tmp_path / "sede.sqlite")
    a.session.commit()
    _copy(a.session.get_bind().url.database, tmp_path / "a.sqlite")

    def launch(community):
        if disputed == "cadastro":
            return a.member(community)
        a.move(hub.shared, community)
        return hub.shared

    member_id = launch("Versão de B")
    a.send(hub)
    hub.send(b)
    _back_to(tmp_path / "a.sqlite", a)
    launch("Versão de A")
    b.move(member_id, "Mudado por B")
    b.member("Depois em B")
    _restore(hub, tmp_path / "sede.sqlite", hub_file)
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    with hub.here():
        applied = hub.sync.apply_recovery_quarantine(exclude_divergent=True)
    assert applied.excluded_slots == ((a.id, 1), (b.id, 1), (b.id, 2)) and applied.applied_other == ()
    for post in (a, b):
        _confirm(hub, post)
    with hub.here():
        report = tmp_path / "descartadas.csv"
        hub.sync.rotate_generation_after_divergence(reason="Os postos discordam do registro", report_path=report)
    listed = report.read_bytes().decode("utf-8-sig")
    for text in ("Versão de B", "Versão de A", "Mudado por B", "Depois em B"):
        assert text in listed


@pytest.fixture(params=[False, True], ids=["outro registro", "o mesmo registro"])
def waiting(request, net, monkeypatch, tmp_path):  # noqa: F811
    """A cópia da Sede já tinha um conflito com A aberto; A lançou mais depois dela."""
    hub, a, b = net
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    hub_file = DatabaseManager.get_active_db_path()
    hub.move(hub.shared, "da Sede")
    a.move(hub.shared, "de A")
    a.send(hub)
    assert hub.conflicts() == 1
    hub.session.commit()
    _copy(hub_file, tmp_path / "sede.sqlite")
    person = a.member("Depois em A")
    if request.param:
        a.move(hub.shared, "de A outra vez")
    a.send(hub)
    hub.resolve(KEEP_REMOTE)
    hub.send(b)
    b.move(person, "Mudado por B")  # B se apoia no que, na Sede restaurada, espera a decisão
    _restore(hub, tmp_path / "sede.sqlite", hub_file)
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    return hub, a, b


def test_a_copy_taken_with_an_open_conflict_can_be_recovered(waiting):
    hub, a, b = waiting
    # O número que a Sede deu à decisão perdida volta com os outros dela.
    with hub.here():
        applied = hub.sync.apply_recovery_quarantine()
    assert applied.applied_own_sequences and (a.id, 2) in applied.applied_other and (b.id, 1) in applied.applied_other
    for post in (a, b):
        _confirm(hub, post)
    with hub.here():
        hub.sync.release_recovered_generation(confirmed_peer_ids=tuple(sorted((a.id, b.id))))
    for _ in range(4):
        for sender, receiver in ((a, hub), (b, hub), (hub, a), (hub, b)):
            sender.send(receiver)
            while receiver.conflicts():
                receiver.resolve(KEEP_LOCAL)
    assert hub.people() == a.people() == b.people()
    assert hub.people()["Depois em A"][0] == "Mudado por B"


def test_what_is_missing_for_another_reason_is_still_refused(net):  # noqa: F811
    """Só sai o que se apoia na versão deixada de fora; o resto pode vir de outro dispositivo."""
    hub, a, b = net
    lost, kept = a.member("Perdida"), a.member("Boa")
    a.move(kept, "Boa mudada")
    a.send(hub)
    hub.send(b)
    b.move(lost, "Mudada por B")
    events = {}
    for station in (a, b):
        for row in station.session.scalars(select(SyncEventModel).where(
                SyncEventModel.origin_device_id == station.id)):
            events[(row.origin_device_id, row.sequence)] = SyncBatchExportService._model_to_event_v1(row)
    first, *_others = [events[slot] for slot in sorted(events) if slot[0] == a.id]
    rest = {slot: event for slot, event in events.items() if event is not first}
    known = {"known_versions": set(), "known_entities": set()}
    # Com o número vazio aqui, sai toda a fila de A; com outro lançamento no lugar dele, só o que se apoia nele.
    assert dependents_of([first], rest, known_slots=set(), **known) == set(rest)
    assert dependents_of([first], rest, known_slots={(a.id, 1)}, **known) == {(b.id, 1)}
    assert dependents_of([first], rest, known_slots={(a.id, 1)}, known_entities={lost}, known_versions={
        (first.entity_id, first.new_version, first.new_state_hash)}) == set()
