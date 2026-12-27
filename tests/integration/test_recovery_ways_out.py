# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""X-01 a X-04 da auditoria independente (27/12/2026): a base restaurada sempre tem saída dentro do programa.

X-01: a cópia restaurada em outro computador ficava em consulta para sempre.
X-02: um cadastro repetido devolvido por um posto prendia a Sede em consulta para sempre.
X-03: o que um posto devolveu e foi revogado antes de entrar prendia a base para sempre.
X-04: o comprovante de quem já tinha mais do que a Sede enviou de novo parava a troca para sempre.
"""

from __future__ import annotations

import csv
import json
from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from coopera.application.dtos import MemberCreateDTO, MemberUpdateDTO
from coopera.application.sync import management_service as management
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.application.sync.recovery_guidance import BTN_REJOIN, BTN_ROTATE, next_recovery_step
from coopera.domain.exceptions import (
    CooperaDomainError,
    SyncCausalError,
    SyncQuarantineNotAppliedError,
    SyncRecoveryBlockedError,
    ValidationError,
)
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    AuditLogModel,
    CollectionPointModel,
    MemberModel,
    SyncInboxEventModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
    SyncSequenceCounterModel,
)
from coopera.presentation.views.sync_view import SyncView
from tests.integration.test_recovery_disagreement_r9 import _codes, _fetch_events
from tests.integration.test_stage4_sync_r7 import (  # noqa: F401
    Station,
    _confirm,
    _copy,
    _paths,
    _restore,
    _restore_and_recover,
    net,
)

CPF = "529.982.247-25"


@pytest.fixture
def rede(net, monkeypatch, tmp_path):  # noqa: F811
    """A rede, com a cópia da Sede guardada antes dos lançamentos do teste."""
    hub, a, b = net
    monkeypatch.setattr(management, "recovery_quarantine_dir", lambda: tmp_path / "quarentena")
    database = DatabaseManager.get_active_db_path()
    index = import_module(
        "coopera.infrastructure.database.migrations.versions.009_performance_indexes_and_cpf_uniqueness")
    for station in net:  # a rede de teste nasce sem migrações, e só elas criam a trava do CPF repetido
        station.session.execute(text(
            f"CREATE UNIQUE INDEX ux_members_cpf_active ON members ({index._NORMALIZED_CPF_SQL}) "
            "WHERE cpf IS NOT NULL AND trim(cpf) != '' AND deleted_at IS NULL"))
        station.session.commit()

    def copy():
        hub.session.commit()
        _copy(database, tmp_path / "antes.sqlite")

    def restore():
        _restore(hub, tmp_path / "antes.sqlite", database)

    copy()
    return SimpleNamespace(hub=hub, a=a, b=b, net=net, copy=copy, restore=restore, folder=tmp_path, database=database)


@pytest.fixture
def moved(rede, monkeypatch):
    """``moved(estação, identidade)``: a cópia de agora restaurada em outro computador (sem as chaves do antigo)."""
    engines = []

    def move(station, device_id, source=None):
        station.session.commit()
        source = source or station.session.get_bind().url.database
        backup, target = rede.folder / f"{device_id}.copia", rede.folder / f"{device_id}.sqlite"
        _copy(source, backup)
        _copy(backup, target)
        engines.append(create_engine(f"sqlite:///{target.as_posix()}"))
        new = Station(device_id, Session(engines[-1]), monkeypatch, rede.folder)
        _restore(new, backup, target)
        return new

    yield move
    for engine in engines:
        engine.dispose()


def _person(station, name, cpf=CPF):
    with station.here():
        return station.members.create_member(MemberCreateDTO(name=name, community="Vila", cpf=cpf)).id


def _inbox(station, status):
    station.session.expire_all()
    return [(row.origin_device_id, row.sequence, row.rejection_code) for row in station.session.scalars(
        select(SyncInboxEventModel).where(SyncInboxEventModel.status == status).order_by(
            SyncInboxEventModel.origin_device_id, SyncInboxEventModel.sequence))]


def _release(hub, *posts):
    for post in posts:
        _confirm(hub, post)
    with hub.here():
        assert _codes(hub) == set()
        hub.sync.release_recovered_generation(confirmed_peer_ids=tuple(sorted(post.id for post in posts)))


# ------------------------------------------------------------------ X-04: comprovante além do enviado de novo
@pytest.mark.parametrize("entries", [3, 5, 9])
def test_the_restored_hub_keeps_sending_after_more_than_one_package(rede, monkeypatch, entries):
    """Cada pacote leva 2 lançamentos; o posto já tinha todos e confirma além do enviado."""
    hub, a = rede.hub, rede.a
    for number in range(entries):
        hub.member(f"Antes da perda {number}")
    hub.send(a)
    _restore_and_recover(rede.net, rede.folder, rede.database)
    monkeypatch.setattr(management, "MAX_PACKAGE_EVENTS", 2)
    hub.member("Depois da volta")
    hub.send(a)
    assert hub.pending(a) == 1, "o comprovante conta tudo o que o posto já tinha"
    hub.send(a)
    assert hub.pending(a) == 0 and a.people() == hub.people()


def test_a_receipt_above_what_was_recorded_here_is_still_refused(rede):
    """O posto conhece números que esta base não tem: é cópia antiga trazida à mão, e não recuperação."""
    hub, a = rede.hub, rede.a
    for number in range(3):
        hub.member(f"Perdido {number}")
    path, _ = hub.export(a)
    [receipt] = _paths(hub, 1)
    a.load(hub, path, receipt)
    hub.session.rollback()
    hub.session.expire_all()
    hub.session.get_bind().dispose()
    _copy(rede.folder / "antes.sqlite", rede.database)
    hub.member("Mesmo número")
    hub.export(a)
    with hub.here(), pytest.raises(SyncCausalError, match="último número"):
        hub.sync.import_ack_package(peer_id=a.id, package_path=receipt)
    point = hub.session.scalar(select(SyncPeerStreamCheckpointModel).where(
        SyncPeerStreamCheckpointModel.peer_id == a.id, SyncPeerStreamCheckpointModel.origin_device_id == hub.id))
    assert point.last_acknowledged_custody_sequence < point.last_sent_sequence


# ------------------------------------------------------------------ X-02: cadastro repetido na devolução
def test_a_repeated_person_is_refused_and_the_rest_enters(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    _person(hub, "João da Sede")
    rede.copy()
    a.member("Antes em A")
    _person(a, "João do posto")
    a.member("Depois em A")
    rede.restore()
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    with hub.here():
        result = hub.sync.apply_recovery_quarantine()
        assert result.applied_other == ((a.id, 1), (a.id, 3)) and result.waiting_slots == ()
        [refused] = result.refused
        assert (refused.slot, refused.entity_type, refused.summary, refused.code) == (
            (a.id, 2), "Member", "João do posto", "DOMAIN_INTEGRITY_VIOLATION")
    assert set(hub.people()) == {"Maria", "João da Sede", "Antes em A", "Depois em A"}
    assert _inbox(hub, "REJECTED") == [(a.id, 2, "DOMAIN_INTEGRITY_VIOLATION")]
    record = json.loads(hub.session.scalars(select(AuditLogModel.details_json).where(
        AuditLogModel.entity_name == "SyncRecoveryQuarantineApply")).one())
    assert record["refused_other"] == {a.id: [[2, 2]]} and "João" not in json.dumps(record)
    logged = [json.loads(text) for text in hub.session.scalars(select(AuditLogModel.details_json).where(
        AuditLogModel.entity_name == "SyncInboxEvent"))]
    assert [item["sequence"] for item in logged if item["source"] == "sync_recovery_rejected"] == [2]
    _release(hub, a, b)
    a.member("Vida normal em A")
    assert a.send(hub).applied_count == 1
    hub.member("Vida normal na Sede")
    hub.send(a)
    assert "Vida normal na Sede" in a.people() and "Vida normal em A" in hub.people()


def test_the_own_person_stays_even_if_the_other_was_recorded_first(rede):
    """O posto cadastrou antes, mas na Sede valia o cadastro dela: a recuperação não pode inverter."""
    hub, a, b = rede.hub, rede.a, rede.b
    _person(a, "João do posto")
    _person(hub, "João da Sede")
    hub.send(a)
    a.send(hub)
    before = hub.people()
    assert _inbox(hub, "REJECTED") == [(a.id, 1, "DOMAIN_INTEGRITY_VIOLATION")]
    rede.restore()
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    with hub.here():
        result = hub.sync.apply_recovery_quarantine()
    assert [item.slot for item in result.refused] == [(a.id, 1)] and len(result.applied_own_sequences) == 1
    assert hub.people() == before and "João da Sede" in before
    _release(hub, a, b)


def test_what_depends_on_the_refused_person_waits_for_a_decision(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    _person(hub, "João da Sede")
    rede.copy()
    twin = _person(a, "João do posto")
    a.move(twin, "Outra vila")
    a.member("Depois em A")
    b.member("Só de B")
    rede.restore()
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    with hub.here():
        result = hub.sync.apply_recovery_quarantine()
    assert [item.slot for item in result.refused] == [(a.id, 1)]
    assert result.waiting_slots == ((a.id, 2), (a.id, 3)) and (b.id, 1) in result.applied_other
    assert "Só de B" in hub.people() and "Depois em A" not in hub.people()
    _release(hub, a, b)
    with hub.here():
        [first] = [row for row in hub.sync.list_pending_dependency_events() if row.sequence == 2]
        hub.sync.reject_pending_dependency_event(first.event_id, reason="Cadastro repetido da Sede")
    assert "Depois em A" in hub.people() and hub.waiting() == 0


def test_a_change_that_repeats_a_document_is_refused_and_the_next_one_enters(rede):
    """A mudança recusada não leva junto a seguinte, que já corrige o documento."""
    hub, a, b = rede.hub, rede.a, rede.b
    _person(hub, "João da Sede")
    rede.copy()
    with a.here():
        current = a.session.get(MemberModel, hub.shared)
        for cpf in (CPF, "111.444.777-35"):
            a.members.update_member(MemberUpdateDTO(
                id=current.id, name=current.name, community=current.community, cpf=cpf))
    rede.restore()
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    with hub.here():
        result = hub.sync.apply_recovery_quarantine()
    assert [item.slot for item in result.refused] == [(a.id, 1)] and result.applied_other == ((a.id, 2),)
    hub.session.expire_all()
    assert hub.session.get(MemberModel, hub.shared).cpf.replace(".", "").replace("-", "") == "11144477735"
    _release(hub, a, b)


def test_an_own_entry_is_never_refused(rede, monkeypatch):
    """O lançamento desta estação que não entra continua parando tudo: perdê-lo em silêncio seria pior."""
    hub, a, b = rede.hub, rede.a, rede.b
    hub.member("Própria perdida")
    hub.send(a)
    a.member("De A")
    rede.restore()
    for post in (a, b):
        _confirm(hub, post)
        _fetch_events(hub, post)
    original = SyncReconciliationService._apply_payload_to_orm

    def fail_for_own(self, **kwargs):
        if kwargs["payload"]["name"] == "Própria perdida":
            raise ValidationError("regra")
        return original(self, **kwargs)

    monkeypatch.setattr(SyncReconciliationService, "_apply_payload_to_orm", fail_for_own)
    with hub.here(), pytest.raises(ValidationError, match="Nada foi aplicado"):
        hub.sync.apply_recovery_quarantine()
    assert "De A" not in hub.people() and _inbox(hub, "REJECTED") == []
    assert "Própria perdida" not in hub.people(), "tudo ou nada"


def test_the_screen_names_what_was_refused(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    _person(hub, "João da Sede")
    rede.copy()
    _person(a, "João do posto")
    rede.restore()
    _confirm(hub, a)
    _fetch_events(hub, a)
    with hub.here():
        text = SyncView.format_recovery_apply(hub.sync.apply_recovery_quarantine(), {a.id: "Posto A"})
    assert "1 lançamento recusado" in text and "«João do posto»" in text and "Posto A" in text and b.id not in text


# ------------------------------------------------------------------ X-03: posto revogado com lançamentos guardados
def _guarded(rede, *posts):
    for post in posts:
        _confirm(rede.hub, post)
        _fetch_events(rede.hub, post)


def test_revoking_says_first_what_would_be_lost_and_applying_saves_it(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    hub.member("Própria perdida")
    hub.send(a)
    a.member("De A")
    rede.restore()
    _guarded(rede, a)
    with hub.here():
        with pytest.raises(SyncQuarantineNotAppliedError, match="Aplicar eventos guardados") as refusal:
            hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou")
        assert refusal.value.count == 2 and hub.session.get(SyncPeerModel, a.id).status == "PAIRED"
        hub.sync.apply_recovery_quarantine()
        assert hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou").discarded_events == 0
    _release(hub, b)
    assert {"Própria perdida", "De A"} <= set(hub.people())


def test_what_another_post_also_returned_is_not_lost(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    hub.member("Própria perdida")
    hub.send(a)
    hub.send(b)
    rede.restore()
    _guarded(rede, a, b)
    with hub.here():
        assert hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou").discarded_events == 0
        hub.sync.apply_recovery_quarantine()
    _release(hub, b)
    assert "Própria perdida" in hub.people()


def test_only_entries_of_the_revoked_post_do_not_block_the_release(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("De A")
    rede.restore()
    _guarded(rede, a, b)
    with hub.here():
        assert hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou", report_path=rede.folder / "perdidos.csv").discarded_events == 1
        coverage = hub.sync.get_recovery_coverage()
        assert coverage.revoked_quarantine_packages == 1 and coverage.other_quarantined == ()
        assert "que não se abrem mais: 1." in SyncView.format_recovery_coverage(coverage)
    record = json.loads(hub.session.scalars(select(AuditLogModel.details_json).where(
        AuditLogModel.entity_name == management.PEER_REVOCATION_ENTITY, AuditLogModel.entity_id == a.id)).one())
    assert record["discarded_quarantine"] == {a.id: [[1, 1]]} and record["report_path"].endswith("perdidos.csv")
    assert "De A" in (rede.folder / "perdidos.csv").read_text(encoding="utf-8-sig")
    _release(hub, b)


def test_a_damaged_copy_of_a_revoked_post_does_not_block_anything(rede):
    """Vale também para a base que já tinha chegado a este ponto antes da correção."""
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("De A")
    b.member("De B")
    rede.restore()
    _guarded(rede, a, b)
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou", report_path=rede.folder / "perdidos.csv")
    for path in (rede.folder / "quarentena").iterdir():
        content = path.read_bytes()
        with hub.here():
            if hub.sync.get_recovery_coverage().other_quarantined == ((b.id, 1),):
                path.write_bytes(content + b"x")
                if hub.sync.get_recovery_coverage().other_quarantined != ((b.id, 1),):
                    path.write_bytes(content)  # esta era a de B, que continua valendo
    with hub.here():
        assert hub.sync.get_recovery_coverage().damaged_quarantine_packages == 0
        assert hub.sync.apply_recovery_quarantine().applied_other == ((b.id, 1),)
    _release(hub, b)


def _restart(station, **kwargs):
    with station.here():
        return station.sync.rotate_generation_after_divergence(reason="Computador perdido no ensaio", **kwargs)


def _codes_now(station):
    with station.here():
        return {blocker.code for blocker in station.sync.get_recovery_readiness().blockers}


def _working(station):
    with station.here():
        return not station.sync.get_recovery_readiness().recovery_pending


def test_own_entries_nobody_can_return_have_a_way_out(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    hub.member("Própria perdida")
    hub.send(a)
    rede.restore()
    _guarded(rede, a)
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou", report_path=rede.folder / "perdidos.csv")
        before = hub.sync.get_recovery_readiness()
        assert not before.gaps_without_source, "B ainda não respondeu: pode ter o que falta"
        with pytest.raises(CooperaDomainError, match="Nada foi alterado"):
            hub.sync.rotate_generation_after_divergence(reason="Cedo demais no ensaio")
    _confirm(hub, b)
    with hub.here():
        readiness = hub.sync.get_recovery_readiness()
        assert readiness.gaps_without_source
        step = next_recovery_step(readiness, {})
        assert step.button == BTN_ROTATE and "à mão" in step.detail and "aderir de novo" in step.detail
        warning = SyncView.restart_warning(readiness)
        assert "1 lançamento feito aqui" in warning and "não está" in warning and "aderir de novo" in warning
        with pytest.raises(CooperaDomainError):
            hub.sync.release_recovered_generation(confirmed_peer_ids=(b.id,))
    people = hub.people()
    result = _restart(hub)
    assert result.report_path is None and not result.new_computer and len(result.lost_sequences) == 1
    assert "Falta lançar de novo à mão 1 lançamento feito" in SyncView.format_rotation(result, {})
    assert hub.people() == people
    hub.member("Depois do recomeço")
    _rejoin(hub, b)
    assert b.people().keys() == hub.people().keys()


def test_a_post_that_still_has_the_entries_keeps_the_restart_closed(rede):
    hub, a, b = rede.hub, rede.a, rede.b
    hub.member("Própria perdida")
    hub.send(a)
    rede.restore()
    for post in (a, b):
        _confirm(hub, post)
    with hub.here():
        readiness = hub.sync.get_recovery_readiness()
        assert not readiness.gaps_without_source and next_recovery_step(readiness, {}).button != BTN_ROTATE
    with pytest.raises(CooperaDomainError, match="Nada foi alterado"):
        _restart(hub)


# ------------------------------------------------------------------ X-01: a cópia em outro computador
def _package(hub, post, name="Posto"):
    with hub.here():
        return hub.sync.export_join_package(
            spoke_device_id=post.id, spoke_device_name=name, hub_device_name="Sede",
            output_path=hub.folder / f"{hub.id}-{post.id}.coopera-join")


def _preview(hub, post):
    issued = _package(hub, post)
    with post.here():
        return issued, post.sync.preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)


def _rejoin(hub, post, issued=None):
    issued = issued or _package(hub, post)
    report = post.folder / f"so-em-{post.id}-{hub.id}.csv"
    with post.here():
        result = post.sync.import_join_package(
            package_path=issued.package_path, join_code=issued.join_code, replace_local_data=True,
            backup_dir=post.folder / f"backup-{post.id}-{hub.id}", report_path=report)
    with report.open(encoding="utf-8-sig", newline="") as handle:
        return result, "\n".join(";".join(row) for row in csv.reader(handle, delimiter=";"))


def _talk(hub, post):
    """Um lançamento de cada lado chega ao outro."""
    hub.member(f"Da Sede para {post.id}")
    hub.send(post)
    post.member(f"De {post.id}")
    post.send(hub)
    assert post.people().keys() == hub.people().keys()


def test_the_hub_on_a_new_computer_goes_on_and_the_posts_come_back(rede, moved):
    hub, a, b = rede.hub, rede.a, rede.b
    hub.member("Na cópia")
    hub.send(a)
    new = moved(hub, "sede-computador-novo-01")
    hub.member("Só no computador perdido")
    a.member("Só em A")
    with new.here():
        readiness = new.sync.get_recovery_readiness()
        assert [blocker.code for blocker in readiness.blockers] == ["COMPUTADOR_NOVO"]
        step = next_recovery_step(readiness, {})
        assert step.button == BTN_ROTATE and step.admin_only and "computador antigo" in step.detail
        assert "não deve mais ser usado" in SyncView.restart_warning(readiness)
        with pytest.raises(CooperaDomainError):
            new.sync.release_recovered_generation(confirmed_peer_ids=(a.id, b.id))
    people = new.people()
    result = _restart(new)
    assert result.new_computer and result.report_path is None and result.lost_sequences == ()
    assert "Não lance mais nada no outro" in SyncView.format_rotation(result, {})
    assert new.people() == people and _working(new)
    new.member("Primeiro do computador novo")
    assert new.session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
        SyncSequenceCounterModel.origin_device_id == new.id)) == 1

    issued, preview = _preview(new, a)
    assert preview.replaced_hub and not preview.new_computer and preview.local_only_events == 1
    assert "passou para outro computador" in SyncView.format_rejoin_preview(preview)
    accepted, report = _rejoin(new, a, issued)
    assert "Só em A" in report and "Na cópia" not in report and not accepted.new_computer
    old_hub = a.session.get(SyncPeerModel, hub.id)
    assert (old_hub.status, old_hub.revocation_reason) == ("REVOKED", "COMPUTADOR_SUBSTITUIDO")
    _rejoin(new, b)
    for post in (a, b):
        _talk(new, post)


def test_the_old_computer_turned_on_again_changes_nothing(rede, moved):
    hub, a = rede.hub, rede.a
    new = moved(hub, "sede-computador-novo-01")
    _restart(new)
    _rejoin(new, a)
    hub.member("Do computador antigo")
    path, _ = hub.export(a)
    before = a.people()
    with pytest.raises(CooperaDomainError):
        a.load(hub, path)
    a.session.rollback()
    assert a.people() == before
    _talk(new, a)


def test_a_lone_base_goes_on_in_another_computer_twice(rede, moved):
    """Quem trabalha com um computador só: troca, e depois troca de novo."""
    hub, a, b = rede.hub, rede.a, rede.b
    with hub.here():
        for post in (a, b):
            hub.sync.revoke_peer(peer_id=post.id, reason="Não existe mais")
    current = hub
    for turn in (1, 2):
        current = moved(current, f"sede-computador-novo-0{turn}")
        with current.here():
            readiness = current.sync.get_recovery_readiness()
            assert "outras estações" not in next_recovery_step(readiness, {}).detail
            assert "aderir de novo" not in SyncView.restart_warning(readiness)
            with pytest.raises(SyncRecoveryBlockedError, match="COMPUTADOR_NOVO"):
                current.sync.release_recovered_generation(
                    confirmed_peer_ids=(), no_peer_declaration="Nenhum outro aparelho usou esta base.")
        assert _restart(current).new_computer
        current.member(f"No computador {turn}")
    assert {"Maria", "No computador 1", "No computador 2"} == set(current.people())


def test_the_post_knows_the_hub_after_two_moves(rede, moved):
    """O posto que ficou fora na primeira troca reconhece a Sede pela linhagem inteira."""
    hub, a = rede.hub, rede.a
    a.member("Só em A")
    first = moved(hub, "sede-computador-novo-01")
    _restart(first)
    second = moved(first, "sede-computador-novo-02")
    _restart(second)
    _accepted, report = _rejoin(second, a)
    assert "Só em A" in report and a.session.get(SyncPeerModel, hub.id).status == "REVOKED"
    _talk(second, a)


def test_a_package_of_the_generation_already_left_is_refused(rede, moved):
    """A Sede antiga, ligada de novo, prepara um pacote com código: é de uma geração que este posto já deixou."""
    hub, a = rede.hub, rede.a
    new = moved(hub, "sede-computador-novo-01")
    _restart(new)
    third = moved(a, "posto-computador-novo-1")
    _rejoin(new, a)
    _rejoin(new, third)
    issued = _package(hub, SimpleNamespace(id="posto-computador-novo-2"))
    fourth = moved(third, "posto-computador-novo-2")
    with fourth.here(), pytest.raises(CooperaDomainError, match="não reconhece a geração"):
        fourth.sync.preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)


def test_received_entries_without_a_decision_go_to_the_spreadsheet(rede, moved):
    hub, a = rede.hub, rede.a
    hub.move(hub.shared, "Da Sede")
    a.move(hub.shared, "De A")
    a.send(hub)
    assert hub.conflicts() == 1
    new = moved(hub, "sede-computador-novo-01")
    with pytest.raises(ValidationError, match="planilha"):
        _restart(new)
    assert _codes_now(new) == {"COMPUTADOR_NOVO"}, "nada mudou"
    report = rede.folder / "de-fora.csv"
    result = _restart(new, report_path=report)
    assert result.discarded_versions == 1 and "De A" in report.read_text(encoding="utf-8-sig")


def test_a_post_on_a_new_computer_comes_back_to_its_hub(rede, moved):
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("Já enviado")
    a.send(hub)
    b.member("De B")
    b.send(hub)
    hub.send(a)
    a.member("Só na cópia de A")
    new = moved(a, "posto-computador-novo-1")
    with new.here():
        readiness = new.sync.get_recovery_readiness()
        assert readiness.main_station_id == hub.id
        step = next_recovery_step(readiness, {hub.id: "Sede"})
        assert step.button == BTN_REJOIN and "Sede" in step.detail
    with pytest.raises(SyncCausalError, match="Esta estação é um posto"):
        _restart(new)
    issued, preview = _preview(hub, new)
    assert preview.new_computer and not preview.replaced_hub and preview.local_only_events == 1
    accepted, report = _rejoin(hub, new, issued)
    assert "Só na cópia de A" in report and "Já enviado" not in report and "De B" not in report
    assert accepted.new_computer and "computador antigo deste posto" in SyncView.format_join_accepted(accepted)
    assert new.people().keys() == hub.people().keys() and new.pending(hub) == 0
    _talk(hub, new)
    assert "Só na cópia de A" not in hub.people(), "foi para a planilha: não pode chegar também sozinho"

    _talk(hub, b)


def test_the_old_post_computer_is_accepted_only_until_it_is_revoked(rede, moved):
    """Enquanto a Sede não o revoga, o que ele tem no pen drive entra; depois, não. A tela manda revogar antes."""
    hub, a = rede.hub, rede.a
    a.member("No pen drive")
    path, _ = a.export(hub)
    new = moved(a, "posto-computador-novo-1")
    accepted, report = _rejoin(hub, new)
    text = SyncView.format_join_accepted(accepted)
    assert "No pen drive" in report and "Antes de relançar" in text and "em dobro" in text
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Computador trocado")
        with pytest.raises(CooperaDomainError):
            hub.sync.import_peer_package(peer_id=a.id, package_path=path)
    hub.session.rollback()
    assert "No pen drive" not in hub.people()
    _talk(hub, new)


def test_a_post_with_records_only_it_has_is_not_sent_to_a_button_that_refuses(rede, moved):
    """A02: com títulos ou custódia, a readesão é recusada. A tela diz isso antes, e não aponta o botão."""
    a = rede.a
    a.session.add(CollectionPointModel(id=str(uuid4()), name="Porto do Ensaio", community="Vila"))
    new = moved(a, "posto-computador-novo-1")
    with new.here():
        step = next_recovery_step(new.sync.get_recovery_readiness(), {rede.hub.id: "Sede"})
    assert step.button != BTN_REJOIN and "estação nova" in step.detail and "Sede" in step.detail
    with pytest.raises(ValidationError, match="ficam só nesta estação"):
        _preview(rede.hub, new)
    with new.here():
        new.sync.revoke_peer(peer_id=rede.hub.id, reason="Sede perdida no ensaio")
    assert _restart(new).new_computer, "sem a Sede, a base segue com o que tem"
    assert new.session.scalar(select(func.count()).select_from(CollectionPointModel)) == 1


def test_a_post_on_a_new_computer_comes_back_after_the_hub_restarted(rede, moved):
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("Já enviado")
    a.send(hub)
    b.member("De B")
    b.send(hub)
    hub.send(a)
    a.member("Só na cópia de A")
    post = moved(a, "posto-computador-novo-1")
    new = moved(hub, "sede-computador-novo-01")
    _restart(new)
    issued, preview = _preview(new, post)
    assert preview.new_computer and preview.replaced_hub and preview.local_only_events == 1
    _accepted, report = _rejoin(new, post, issued)
    assert "Só na cópia de A" in report and "Já enviado" not in report and "De B" not in report
    _talk(new, post)


def test_an_old_receipt_does_not_hide_what_the_new_hub_lost(rede, moved):
    """A cópia da Sede é mais antiga do que o comprovante do posto: o que ela não tem sai na planilha."""
    hub, a = rede.hub, rede.a
    a.member("Confirmado e perdido")
    a.move(hub.shared, "Mudança confirmada e perdida")
    a.send(hub)
    hub.member("Da Sede, só o posto tem")
    hub.send(a)
    post = moved(a, "posto-computador-novo-1")
    new = moved(hub, "sede-computador-novo-01", source=rede.folder / "antes.sqlite")
    _restart(new)
    _accepted, report = _rejoin(new, post)
    for lost in ("Confirmado e perdido", "Mudança confirmada e perdida", "Da Sede, só o posto tem"):
        assert lost in report
    assert post.people() == new.people() and "Confirmado e perdido" not in new.people()
    _talk(new, post)


def test_a_receipt_of_what_the_hub_refused_does_not_hide_it(rede, moved):
    hub, a = rede.hub, rede.a
    _person(hub, "João da Sede")
    _person(a, "João do posto")
    a.move(hub.shared, "Aceita")
    a.send(hub)
    assert _inbox(hub, "REJECTED") == [(a.id, 1, "DOMAIN_INTEGRITY_VIOLATION")]
    new = moved(a, "posto-computador-novo-1")
    accepted, report = _rejoin(hub, new)
    assert accepted.local_only_events == 1 and "João do posto" in report and "Aceita" not in report
    assert "não está valendo lá" in report and "Não chegou" not in report


def test_the_post_takes_the_place_of_a_hub_that_is_gone(rede, moved):
    """Sede e computador do posto perdidos: a cópia do posto vira a Sede, por decisão do Administrador."""
    a = rede.a
    new = moved(a, "posto-computador-novo-1")
    with new.here():
        new.sync.revoke_peer(peer_id=rede.hub.id, reason="Sede perdida no ensaio")
    assert _restart(new).new_computer
    new.member("Na nova Sede")
    assert set(new.people()) == {"Maria", "Na nova Sede"}


def test_a_received_entry_waiting_in_the_old_copy_does_not_come_back(rede, moved):
    hub, a = rede.hub, rede.a
    a.move(hub.shared, "De A")
    hub.move(hub.shared, "Da Sede")
    path, _ = hub.export(a)
    a.load(hub, path)
    assert a.waiting() == 1
    new = moved(a, "posto-computador-novo-1")
    _rejoin(hub, new)
    assert new.waiting() == 0 and new.conflicts() == 0
    assert new.people() == hub.people()
    _talk(hub, new)
    assert new.session.scalar(select(func.count()).select_from(SyncInboxEventModel).where(
        SyncInboxEventModel.rejection_code == "REPLACED_BY_REJOIN")) == 1


# ------------------------------------------------------------------ na tela
def _view(station, monkeypatch, answers=()):
    said, asked, replies = [], [], list(answers)
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, staticmethod(lambda _p, _t, text, *_a: said.append(text)))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(
        lambda _p, _t, text, *_a: asked.append(text) or replies.pop(0)))
    monkeypatch.setattr(QInputDialog, "getMultiLineText", staticmethod(lambda *_a, **_k: ("Motivo do ensaio", True)))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(
        lambda *_a, **_k: pytest.fail("não há nada para a planilha")))
    view = SyncView(station.sync)
    view.refresh()
    return view, said, asked


YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No


def test_the_screen_restarts_the_new_computer_without_asking_for_a_file(rede, moved, monkeypatch):
    new = moved(rede.hub, "sede-computador-novo-01")
    with new.here():
        view, said, asked = _view(new, monkeypatch, [NO, YES])
        assert view.btn_rotate_generation.isEnabled()
        view._on_rotate_generation()
        assert len(asked) == 1 and said == [] and _codes_now(new) == {"COMPUTADOR_NOVO"}
        view._on_rotate_generation()
        assert "assumiu o lugar do antigo" in said[-1] and _working(new)
        view.close()


def test_the_screen_sends_the_post_to_the_rejoin(rede, moved, monkeypatch):
    new = moved(rede.a, "posto-computador-novo-1")
    with new.here():
        view, said, asked = _view(new, monkeypatch)
        view._on_rotate_generation()
        assert asked == [] and BTN_REJOIN in said[-1]
        assert view.btn_rejoin.isEnabled() and not view.btn_rejoin.isHidden()
        view.close()
