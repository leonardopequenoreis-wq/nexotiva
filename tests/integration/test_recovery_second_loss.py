# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""X-01 a X-04, segunda volta (27/12/2026): o que acontece depois da primeira saída.

A mesma cópia restaurada de novo, a volta ao computador consertado, a Sede que se perde outra vez, e o que já tinha
ido para a planilha. Nenhum desses pode travar a base, perder um lançamento sem aviso nem trazê-lo em dobro.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.orm import Session

from coopera.application.dtos import MemberUpdateDTO
from coopera.application.sync import local_mutation_coordinator, recovery_apply
from coopera.application.sync import management_service as management
from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash
from coopera.domain.exceptions import (
    CooperaDomainError,
    SyncCausalError,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    MemberModel,
    SyncDatasetMetadataModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncOriginStateModel,
    SyncPeerModel,
    SyncSequenceCounterModel,
)
from tests.integration.test_recovery_disagreement_r9 import _fetch_events, disagreeing  # noqa: F401
from tests.integration.test_recovery_ways_out import (  # noqa: F401
    CPF,
    NO,
    YES,
    _codes_now,
    _guarded,
    _inbox,
    _package,
    _person,
    _preview,
    _rejoin,
    _release,
    _restart,
    _talk,
    _view,
    _working,
    moved,
    rede,
)
from tests.integration.test_stage4_sync_r7 import (  # noqa: F401
    KEEP_REMOTE,
    Station,
    _confirm,
    _copy,
    _restore,
    net,
)


@pytest.fixture
def copies(rede, monkeypatch):  # noqa: F811
    """``take(estação)`` guarda uma cópia; ``put(cópia, identidade)`` a restaura num computador."""
    engines = []

    def take(station):
        station.session.commit()
        target = rede.folder / f"guardada-{uuid4()}"
        _copy(station.session.get_bind().url.database, target)
        return target

    def put(copy, device_id):
        target = rede.folder / f"{device_id}-{len(engines)}.sqlite"
        _copy(copy, target)
        engines.append(create_engine(f"sqlite:///{target.as_posix()}"))
        new = Station(device_id, Session(engines[-1]), monkeypatch, rede.folder)
        _restore(new, copy, target)
        return new

    yield take, put
    for engine in engines:
        engine.dispose()


def _apply(hub, **kwargs):
    with hub.here():
        return hub.sync.apply_recovery_quarantine(**kwargs)


def _edit(station, member_id, community, cpf=None):
    """Mudança feita pela tela: o documento continua no cadastro (``Station.move`` o apaga)."""
    with station.here():
        current = station.session.get(MemberModel, member_id)
        station.members.update_member(MemberUpdateDTO(
            id=member_id, name=current.name, community=community, cpf=cpf or current.cpf))


def _new_identity(station, monkeypatch, new_id):
    """Como o arquivo ``device_id``: a troca vale para tudo o que este computador fizer dali em diante."""
    monkeypatch.setattr(management, "renew_device_id", lambda: new_id)
    with station.here():
        assert station.sync.get_rejoin_identity().renewable
        assert station.sync.renew_rejoin_identity() == new_id
    station.id = new_id


# ------------------------------------------------------------------ dois cadastros repetidos, e a Sede já tinha escolhido
def test_what_own_entries_rest_on_wins_over_the_older_twin(rede):  # noqa: F811
    """Pela data, valeria o João de A. Na Sede valia o de B, e a Sede lançou por cima dele."""
    hub, a, b = rede.hub, rede.a, rede.b
    _person(a, "João de A")
    twin = _person(b, "João de B")
    b.send(hub)
    a.send(hub)
    _edit(hub, twin, "Mudança feita na Sede")
    hub.send(b)
    before = hub.people()
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert [item.slot for item in result.refused] == [(a.id, 1)] and result.waiting_slots == ()
    assert hub.people() == before and before["João de B"][0] == "Mudança feita na Sede"
    _release(hub, a, b)
    _talk(hub, b)


def test_what_own_entries_rest_on_indirectly_wins_too(rede):  # noqa: F811
    """A Sede lançou sobre a mudança de B, e a mudança de B sobre o cadastro: os dois já tinham entrado aqui."""
    hub, a, b = rede.hub, rede.a, rede.b
    _person(a, "João de A")
    twin = _person(b, "João de B")
    _edit(b, twin, "Mudança de B")
    b.send(hub)
    a.send(hub)
    _edit(hub, twin, "Mudança feita na Sede")
    hub.send(b)
    before = hub.people()
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert [item.slot for item in result.refused] == [(a.id, 1)] and hub.people() == before


def test_the_twin_deep_in_the_queue_is_found(rede):  # noqa: F811
    """As duas filas têm lançamentos em que a Sede se apoiou, e só um deles impede o outro."""
    hub, a, b = rede.hub, rede.a, rede.b
    for number in range(3):
        a.member(f"Comum {number}")
    _person(a, "João de A")
    after = a.member("Depois em A")
    b.member("Antes em B")
    twin = _person(b, "João de B")
    b.send(hub)
    a.send(hub)
    _edit(hub, twin, "Na Sede, B")
    hub.move(after, "Na Sede, A")
    hub.send(b)
    before = hub.people()
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert [item.slot for item in result.refused] == [(a.id, 4)] and hub.people() == before
    assert len(result.applied_own_sequences) == 2
    _release(hub, a, b)


def test_a_document_that_changed_hands_keeps_both(rede):  # noqa: F811
    """Os dois já valeram na Sede, um depois do outro: nenhum pode ser recusado, só a ordem muda."""
    hub, a, b = rede.hub, rede.a, rede.b
    theirs = _person(b, "João de B")  # lançado antes, entregue depois
    first = _person(a, "João de A")
    a.send(hub)
    _edit(hub, first, "Vila", cpf="111.444.777-35")
    b.send(hub)
    _edit(hub, theirs, "Mudança feita na Sede")
    hub.send(a)
    before = hub.people()
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert result.refused == () and hub.people() == before and {"João de A", "João de B"} <= set(before)


def test_an_older_person_enters_when_the_document_is_free_again(rede):  # noqa: F811
    """O repetido vai para o fim da fila, e não direto para a recusa: aqui o documento já ficou livre."""
    hub, a, b = rede.hub, rede.a, rede.b
    _person(a, "João de A")
    twin = _person(b, "João de B")
    b.send(hub)
    a.send(hub)
    hub.move(twin, "Sem o documento")
    hub.send(b)
    rede.restore()
    _guarded(rede, a, b)
    assert _apply(hub).refused == () and {"João de A", "João de B"} <= set(hub.people())


def test_without_a_culprit_among_the_returned_the_refusal_is_the_usual(rede):  # noqa: F811
    """O cadastro repetido já estava na cópia: recusa-se o que chegou, sem procurar culpado."""
    hub, a, b = rede.hub, rede.a, rede.b
    _person(hub, "João da Sede")
    rede.copy()
    a.member("De A")
    _person(b, "João de B")
    b.member("De B")
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert [item.slot for item in result.refused] == [(b.id, 1)]
    assert {"De A", "De B", "João da Sede", "Maria"} == set(hub.people())


def test_the_search_for_the_culprit_leaves_no_trace(rede, monkeypatch):  # noqa: F811
    """A busca apaga registros de verdade para tentar: depois de cada uma, tudo volta e o vínculo é conferido na hora."""
    hub, a, b = rede.hub, rede.a, rede.b
    _person(a, "João de A")
    a.member("Outra de A")
    twin = _person(b, "João de B")
    b.send(hub)
    a.send(hub)
    _edit(hub, twin, "Mudança feita na Sede")
    hub.send(b)
    rede.restore()
    _guarded(rede, a, b)
    seen, search = [], recovery_apply.RecoveryQuarantineApplier._blocker_of

    def watched(self, event, own, other):
        before = compute_canonical_dataset_state_hash(self.session)[0]
        found = search(self, event, own, other)
        assert compute_canonical_dataset_state_hash(self.session)[0] == before
        assert self.session.execute(text("PRAGMA defer_foreign_keys")).scalar() == 0
        seen.append(found)
        return found

    monkeypatch.setattr(recovery_apply.RecoveryQuarantineApplier, "_blocker_of", watched)
    _apply(hub)
    assert seen[0] == (a.id, 1)


@pytest.mark.parametrize("b_knows", [True, False])
def test_the_culprit_can_be_a_change(rede, b_knows):  # noqa: F811
    """A Sede já tinha lançado sobre a Ana; o que não valia era só o CPF que A pôs nela depois."""
    hub, a, b = rede.hub, rede.a, rede.b
    ana = a.member("Ana de A")
    a.send(hub)
    _edit(hub, ana, "Mudança da Sede")
    hub.send(a)
    _edit(a, ana, "Mudança de A", cpf=CPF)
    changed = a.session.scalar(select(func.max(SyncEventModel.sequence)).where(SyncEventModel.origin_device_id == a.id))
    _person(hub, "João da Sede")
    a.send(hub)
    if b_knows:
        hub.send(b)
    else:
        hub.send(a)
    before = hub.people()
    assert before["Ana de A"][0] == "Mudança da Sede"
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert [item.slot for item in result.refused] == [(a.id, changed)] and hub.people() == before


def test_an_own_entry_waits_for_the_change_that_frees_the_document(rede, monkeypatch):  # noqa: F811
    """O relógio de A estava adiantado: pela data, o João da Sede vem antes da troca de CPF que o deixou entrar."""
    hub, a, b = rede.hub, rede.a, rede.b
    _edit(hub, hub.shared, "Vila", cpf=CPF)
    hub.send(a)
    rede.copy()

    class Ahead(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(hours=2)

    with monkeypatch.context() as patch:
        patch.setattr(local_mutation_coordinator, "datetime", Ahead)
        _edit(a, hub.shared, "Vila", cpf="111.444.777-35")
    a.send(hub)
    _person(hub, "João da Sede")
    hub.send(a)
    before = hub.people()
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert result.refused == () and hub.people() == before and "João da Sede" in before
    _release(hub, a, b)


@pytest.mark.parametrize("who", ["a Sede", "outro posto"])
def test_refusing_the_repeated_one_opens_the_way_for_the_rest(rede, who):  # noqa: F811
    """Preso atrás do cadastro repetido de A vem a troca de CPF que deixou o João entrar. É o repetido que sai."""
    hub, a, b = rede.hub, rede.a, rede.b
    _edit(hub, hub.shared, "Vila", cpf=CPF)
    hub.send(a)
    hub.send(b)
    _person(hub, "Pedro da Sede", cpf="111.444.777-35")
    rede.copy()
    _person(a, "Pedro de A", cpf="111.444.777-35")
    _edit(a, hub.shared, "Vila", cpf="123.456.789-09")
    a.send(hub)
    if who == "a Sede":
        _person(hub, "João", cpf=CPF)
    else:
        hub.send(b)
        entered = _person(b, "João", cpf=CPF)
        b.send(hub)
        _edit(hub, entered, "Mudança feita na Sede")
    hub.send(a)
    before = hub.people()
    assert "João" in before and "Pedro de A" not in before
    rede.restore()
    _guarded(rede, a, b)
    result = _apply(hub)
    assert [item.slot for item in result.refused] == [(a.id, 1)] and hub.people() == before


# ------------------------------------------------------------------ a volta ao computador de antes
def test_the_hub_goes_back_to_the_repaired_computer(rede, moved):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    second = moved(hub, "sede-computador-novo-01")
    _restart(second)
    _rejoin(second, a)
    _talk(second, a)
    back = moved(second, hub.id)
    assert _restart(back).new_computer
    issued, preview = _preview(back, a)
    assert preview.replaced_hub
    _rejoin(back, a, issued)
    a.session.expire_all()
    here, gone = a.session.get(SyncPeerModel, hub.id), a.session.get(SyncPeerModel, second.id)
    assert (here.status, here.revoked_at_utc, here.revocation_reason) == ("PAIRED", None, None)
    assert (gone.status, gone.revocation_reason) == ("REVOKED", "COMPUTADOR_SUBSTITUIDO")
    _rejoin(back, b)  # este perdeu a primeira troca
    for post in (a, b):
        _talk(back, post)


def test_a_hub_revoked_by_a_person_does_not_come_back(rede, moved):  # noqa: F811
    hub, a = rede.hub, rede.a
    second = moved(hub, "sede-computador-novo-01")
    _restart(second)
    _rejoin(second, a)
    a.session.get(SyncPeerModel, hub.id).revocation_reason = "REVOGACAO_ADMINISTRATIVA"
    back = moved(second, hub.id)
    _restart(back)
    with pytest.raises(CooperaDomainError, match="foi revogada"):
        _preview(back, a)


@pytest.mark.parametrize("revoked", [False, True])
def test_the_post_goes_back_to_the_repaired_computer(rede, moved, monkeypatch, revoked):  # noqa: F811
    hub, a = rede.hub, rede.a
    a.member("De A")
    a.send(hub)
    second = moved(a, "posto-computador-novo-1")
    _rejoin(hub, second)
    _talk(hub, second)
    if revoked:
        with hub.here():
            hub.sync.revoke_peer(peer_id=a.id, reason="Computador trocado")
    second.member("Ainda não enviado")
    back = moved(second, a.id)
    with back.here():
        assert _codes_now(back) == {"COMPUTADOR_NOVO"}
        assert back.sync.get_rejoin_identity().already_used, "a própria cópia mostra que esta identidade participou"
    with pytest.raises(CooperaDomainError, match="identidade nova"):
        _package(hub, back)
    hub.session.rollback()
    _new_identity(back, monkeypatch, "posto-computador-novo-2")
    record = json.loads(back.session.scalars(select(AuditLogModel.details_json).where(
        AuditLogModel.entity_name == "DeviceIdentity", AuditLogModel.entity_id == back.id)).one())
    assert (record["previous_device_id"], record["device_id"]) == (a.id, back.id)
    accepted, report = _rejoin(hub, back)
    assert accepted.new_computer and "Ainda não enviado" in report and "De A" not in report
    _talk(hub, back)


def test_a_used_identity_is_refused_even_with_the_package_in_hand(rede, moved):  # noqa: F811
    """A Sede pode não saber que a identidade participou (voltou a uma cópia antiga); a base do posto sabe."""
    hub = rede.hub
    new = moved(rede.a, "posto-computador-novo-1")
    issued = _package(hub, new)
    seen = new.session.scalars(select(SyncOriginStateModel)).first()
    new.session.add(SyncOriginStateModel(**{
        column.name: getattr(seen, column.name) for column in SyncOriginStateModel.__table__.columns
        if column.name != "origin_device_id"}, origin_device_id=new.id))
    new.session.commit()
    before = new.people()
    with new.here(), pytest.raises(SyncCausalError, match="numeração dos lançamentos se repetiria"):
        new.sync.preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)
    assert new.people() == before


@pytest.mark.parametrize("case", ["em uso", "sem parentesco"])
def test_a_package_that_does_not_follow_this_station_is_refused(rede, moved, case):  # noqa: F811
    """Na mesma geração, só um computador novo; em outra, só se as duas vierem de uma geração em comum."""
    hub = rede.hub
    new = moved(rede.a, "posto-computador-novo-1")
    issued = _package(hub, new)
    meta = new.session.get(SyncDatasetMetadataModel, 1)
    current = new.session.get(SyncGenerationModel, meta.current_generation_id)
    generation_id = current.generation_id
    if case == "sem parentesco":
        generation_id = str(uuid4())
        current.status = "CLOSED"
        current.closed_at_utc = datetime.now(UTC)
        new.session.flush()
        new.session.add(SyncGenerationModel(**{
            column.name: getattr(current, column.name) for column in SyncGenerationModel.__table__.columns
            if column.name not in ("generation_id", "status", "closed_at_utc")},
            generation_id=generation_id, status="ACTIVE"))
        new.session.flush()
        new.session.get(SyncGenerationModel, generation_id).parent_generation_id = None
        meta.current_generation_id = generation_id
        # a geração da Sede é desconhecida aqui, como depois de um recomeço
        for model in (SyncOriginStateModel,):
            new.session.execute(delete(model))
    else:
        new.session.add(SyncSequenceCounterModel(
            sync_generation_id=generation_id, origin_device_id=new.id, last_sequence=0, updated_at_utc=datetime.now(UTC)))
    new.session.commit()
    before = new.people()
    with new.here(), pytest.raises(SyncCausalError, match="não reconhece a geração"):
        new.sync.preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)
    assert new.people() == before


def test_the_post_restores_the_same_copy_again(rede, copies, monkeypatch):  # noqa: F811
    take, put = copies
    hub, a = rede.hub, rede.a
    copy = take(a)
    first = put(copy, "posto-computador-novo-1")
    _rejoin(hub, first)
    _talk(hub, first)
    again = put(copy, first.id)
    with again.here():
        identity = again.sync.get_rejoin_identity()
        assert identity.renewable and not identity.already_used, "a cópia é de antes: só a Sede sabe"
    with pytest.raises(CooperaDomainError, match="identidade nova"):
        _package(hub, again)
    hub.session.rollback()
    _new_identity(again, monkeypatch, "posto-computador-novo-2")
    _rejoin(hub, again)
    assert again.people() == hub.people()
    _talk(hub, again)


def test_the_hub_restarts_twice_from_the_same_copy(rede, copies):  # noqa: F811
    """A segunda Sede nem conhece a geração em que o posto está. O que se fez nela sai na planilha do posto."""
    take, put = copies
    hub, a, b = rede.hub, rede.a, rede.b
    copy = take(hub)
    second = put(copy, "sede-computador-novo-01")
    _restart(second)
    _rejoin(second, a)
    second.member("Feito na segunda Sede")
    second.send(a)
    a.member("Enviado à segunda Sede")
    a.send(second)
    a.member("Não enviado")
    left = a.session.get(SyncGenerationModel, _generation_of(a))
    third = put(copy, "sede-computador-novo-02")
    _restart(third)
    issued, preview = _preview(third, a)
    assert preview.replaced_hub and not preview.new_computer and preview.local_only_events == 3
    _accepted, report = _rejoin(third, a, issued)
    for lost in ("Feito na segunda Sede", "Enviado à segunda Sede", "Não enviado"):
        assert lost in report and lost not in third.people()
    a.session.refresh(left)
    assert (left.status, left.closure_reason) == ("CLOSED", "REPLACED_BY_REJOIN")
    assert {a.session.get(SyncPeerModel, item.id).status for item in (hub, second)} == {"REVOKED"}
    _rejoin(third, b)
    for post in (a, b):
        _talk(third, post)


def _generation_of(station):
    with station.here():
        return station.sync.get_overview().active_generation_id


def test_the_other_post_joins_the_post_that_took_over(rede, moved):  # noqa: F811
    """Sede perdida: a cópia de A vira a Sede num computador novo, e B passa para ela."""
    hub, a, b = rede.hub, rede.a, rede.b
    b.member("De B, já na Sede")
    b.send(hub)
    hub.send(a)
    b.member("Só em B")
    new = moved(a, "posto-computador-novo-1")
    with new.here():
        new.sync.revoke_peer(peer_id=hub.id, reason="Sede perdida")
    _restart(new)
    issued, preview = _preview(new, b)
    assert preview.replaced_hub
    _accepted, report = _rejoin(new, b, issued)
    assert "Só em B" in report and "De B, já na Sede" not in report
    assert b.session.get(SyncPeerModel, hub.id).status == "REVOKED"
    _talk(new, b)
