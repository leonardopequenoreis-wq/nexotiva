# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Planilha da readesão (27/12/2026): tudo o que a Sede não tem, e nada do que ela já tem.

O que falta nela some sem aviso; o que sobra é lançado em dobro. Vale também quando um posto toma o lugar da Sede.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from coopera.application.audit_service import AuditService
from coopera.application.cost_service import CostService
from coopera.application.dtos import ProductionCostCreateDTO
from coopera.application.sync import spoke_join
from coopera.domain.exceptions import (
    CooperaDomainError,
    SyncCausalError,
)
from coopera.domain.value_objects import AllocationMethod, CostCategory
from coopera.infrastructure.database.models import (
    AuditLogModel,
    ProductionCostModel,
    SyncEventModel,
    SyncGenerationModel,
)
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from tests.integration.test_recovery_disagreement_r9 import _fetch_events, disagreeing  # noqa: F401
from tests.integration.test_recovery_second_loss import _apply, _edit, copies  # noqa: F401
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
    KEEP_LOCAL,
    KEEP_REMOTE,
    Station,
    _confirm,
    _copy,
    _restore,
    net,
)


# ------------------------------------------------------------------ o que foi para a planilha não volta sozinho
def test_what_went_to_the_spreadsheet_does_not_come_back_in_the_next_recovery(rede, moved):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("Já enviado")
    a.send(hub)
    hub.send(a)
    a.member("Só na cópia")
    new = moved(a, "posto-computador-novo-1")
    _accepted, report = _rejoin(hub, new)
    assert "Só na cópia" in report and "Já enviado" not in report
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Computador antigo do posto")
    rede.copy()
    new.member("Relançado à mão")
    new.send(hub)
    before = set(hub.people())
    rede.restore()  # a Sede volta a antes do relançamento, e pede de volta o que os postos têm
    _guarded(rede, new, b)
    _apply(hub)
    assert set(hub.people()) == before == {"Maria", "Já enviado", "Relançado à mão"}
    _release(hub, new, b)
    _talk(hub, new)
    held = {(row.origin_device_id, row.sequence) for row in new.session.scalars(select(SyncEventModel))}
    assert (a.id, 1) in held and (a.id, 2) not in held, "o que a Sede guarda continua aqui para devolver"


def test_entries_that_waited_here_and_the_hub_lost_go_to_the_spreadsheet(rede, moved):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    a.move(hub.shared, "Mudança de A")
    hub.move(hub.shared, "Mudança da Sede")
    hub.member("Atrás do conflito")
    path, _ = hub.export(a)
    a.load(hub, path)
    assert a.waiting() == 2
    new = moved(a, "posto-computador-novo-1")
    rede.restore()
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou")
    _release(hub, b)
    accepted, report = _rejoin(hub, new)
    assert accepted.local_only_events == 3 and report.count("à espera de uma decisão") == 2
    assert all(name in report for name in ("Mudança de A", "Mudança da Sede", "Atrás do conflito"))


def test_records_of_an_older_generation_go_to_the_spreadsheet(rede, copies):  # noqa: F811
    """A segunda Sede veio da cópia de terça; a terceira, da de segunda. O que é de terça só ficou no posto."""
    take, put = copies
    hub, a = rede.hub, rede.a
    monday = take(hub)
    a.member("De A na terça")
    a.send(hub)
    hub.member("Da Sede na terça")
    hub.move(hub.shared, "Mudou na terça")
    hub.send(a)
    second = put(take(hub), "sede-computador-novo-01")
    _restart(second)
    _accepted, report = _rejoin(second, a)
    assert "terça" not in report, "nada se perdeu nesta troca"
    a.member("De A na quarta")
    a.send(second)
    third = put(monday, "sede-computador-novo-02")
    _restart(third)
    accepted, report = _rejoin(third, a)
    assert accepted.local_only_events == 4 and report.count("Registro como está nesta estação") == 3
    assert all(name in report for name in ("De A na terça", "Da Sede na terça", "Mudou na terça", "De A na quarta"))
    _accepted, again = _rejoin(put_again(third, put, take), a)
    assert "terça" not in again and "quarta" not in again, "o que já saiu numa planilha não sai de novo"


def put_again(hub, put, take):
    new = put(take(hub), "sede-computador-novo-03")
    _restart(new)
    return new


def test_an_older_change_the_hub_passed_over_goes_to_the_spreadsheet(rede, copies):  # noqa: F811
    """A Sede tem a Maria numa versão de número maior, mas nunca teve a mudança daqui."""
    take, put = copies
    hub, a = rede.hub, rede.a
    monday = take(hub)
    a.move(hub.shared, "Mudança que se perdeu")
    a.send(hub)
    second = put(take(hub), "sede-computador-novo-01")
    _restart(second)
    _rejoin(second, a)
    third = put(monday, "sede-computador-novo-02")
    _restart(third)
    third.move(hub.shared, "Outra")
    third.move(hub.shared, "Mais outra")
    accepted, report = _rejoin(third, a)
    assert accepted.local_only_events == 1 and "Mudança que se perdeu" in report


def test_records_that_came_in_a_snapshot_go_to_the_spreadsheet(rede, moved):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    hub.member("Veio no retrato")
    second = moved(a, "posto-computador-novo-1")
    _rejoin(hub, second)
    third = moved(second, "posto-computador-novo-2")
    rede.restore()
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Trocado")
    _release(hub, b)
    accepted, report = _rejoin(hub, third)
    assert accepted.local_only_events == 1 and "Veio no retrato" in report


@pytest.mark.parametrize("changed_later", [False, True])
def test_what_the_new_hub_received_in_a_snapshot_is_not_to_be_entered_again(rede, moved, changed_later):  # noqa: F811
    """A Sede se perdeu e a cópia de B tomou o lugar. B aderiu por retrato: tem os registros, não os lançamentos."""
    hub, a, b = rede.hub, rede.a, rede.b
    entered = a.member("De A")
    _person(hub, "João da Sede")
    refused = _person(a, "João de A")
    hub.member("Da Sede")
    a.send(hub)
    hub.send(a)
    assert _inbox(hub, "REJECTED")
    second = moved(b, "posto-b-computador-02")
    _rejoin(hub, second)
    new_hub = moved(second, "posto-b-computador-03")
    with new_hub.here():
        new_hub.sync.revoke_peer(peer_id=hub.id, reason="Sede perdida")
    _restart(new_hub)
    if changed_later:
        new_hub.move(entered, "Mudou na nova Sede")
        new_hub.move(entered, "Mudou de novo")
    a.member("Só em A")
    accepted, report = _rejoin(new_hub, a)
    assert "Só em A" in report and refused in report, "o recusado também não chegou lá"
    assert "De A" not in report and "Da Sede" not in report and "João da Sede" not in report
    assert accepted.local_only_events == 2 and a.people() == new_hub.people()
    again = moved(new_hub, "posto-b-computador-04")
    _restart(again)
    assert _rejoin(again, a)[0].local_only_events == 0


def _takes_over(moved, station, hub, new_id):  # noqa: F811
    """A cópia do posto, num computador novo, vira a Sede no lugar da que se perdeu."""
    new = moved(station, new_id)
    with new.here():
        new.sync.revoke_peer(peer_id=hub.id, reason="Sede perdida")
    _restart(new)
    return new


def test_a_change_whose_number_was_used_again_is_listed(rede, moved):  # noqa: F811
    """A nova Sede entrou por retrato e só conhece o número. O identificador mostra que é outro lançamento."""
    hub, a, b = rede.hub, rede.a, rede.b
    a.move(hub.shared, "Mudança de A")
    hub.move(hub.shared, "Mudança perdida na Sede")
    hub.member("Atrás do conflito")
    path, _ = hub.export(a)
    a.load(hub, path)
    hub_only = moved(b, "posto-b-computador-02")
    rede.restore()
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Não respondeu")
    _release(hub, b)
    hub.move(hub.shared, "Outra 1")
    hub.member("Mesmo número 2")
    _rejoin(hub, hub_only)
    new_hub = _takes_over(moved, hub_only, hub, "posto-b-computador-03")
    accepted, report = _rejoin(new_hub, moved(a, "posto-a-computador-02"))
    assert accepted.local_only_events == 3
    assert all(name in report for name in ("Mudança de A", "Mudança perdida na Sede", "Atrás do conflito"))


@pytest.mark.parametrize("by_snapshot", [True, False])
def test_what_was_decided_after_the_join_is_not_to_be_entered_again(rede, moved, by_snapshot):  # noqa: F811
    """Esperava na Sede quando B aderiu. A decisão chegou a B num segundo retrato, ou na troca comum."""
    hub, a, b = rede.hub, rede.a, rede.b
    a.move(hub.shared, "De A")
    a.member("Atrás do conflito")
    hub.move(hub.shared, "Da Sede")
    a.send(hub)
    assert hub.waiting() == 2
    second = moved(b, "posto-b-computador-02")
    _rejoin(hub, second)
    hub.resolve(KEEP_REMOTE)
    if by_snapshot:
        third = moved(second, "posto-b-computador-03")
        _rejoin(hub, third)
    else:
        third = second
        hub.send(third)
    new_hub = _takes_over(moved, third, hub, "posto-b-computador-04")
    assert new_hub.people() == hub.people() and "Atrás do conflito" in new_hub.people()
    accepted, report = _rejoin(new_hub, a)
    assert accepted.local_only_events == 0, report


@pytest.mark.parametrize("a_joined", [True, False])
def test_what_came_in_the_snapshot_of_a_later_generation_is_known(rede, moved, a_joined):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    entered = a.member("De A")
    a.send(hub)
    second = moved(hub, "sede-computador-novo-01")
    _restart(second)
    _rejoin(second, b)
    if a_joined:
        _rejoin(second, a)
    new_hub = _takes_over(moved, b, second, "posto-b-computador-02")
    if a_joined:
        new_hub.move(entered, "Mudou depois")
    accepted, report = _rejoin(new_hub, a)
    assert accepted.local_only_events == 0, report


def test_what_waited_at_the_post_that_took_over_is_known(rede, moved):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    b.move(hub.shared, "De B")
    hub.move(hub.shared, "Da Sede")
    hub.member("Atrás do conflito")
    path, _ = hub.export(b)
    b.load(hub, path)
    assert b.waiting() == 2
    hub.send(a)
    second = moved(b, "posto-b-computador-02")
    _rejoin(hub, second)
    new_hub = _takes_over(moved, second, hub, "posto-b-computador-03")
    assert a.people() == new_hub.people()
    accepted, report = _rejoin(new_hub, a)
    assert accepted.local_only_events == 0, report


def test_what_the_new_hub_lost_in_its_own_rejoin_is_listed_to_the_others(rede, copies, moved):  # noqa: F811
    """B tinha o lançamento no histórico, mas a readesão o deixou de fora dos dados: a nova Sede não o tem."""
    take, put = copies
    hub, a, b = rede.hub, rede.a, rede.b
    copy = take(hub)
    hub.member("Perdido na Sede")
    hub.send(a)
    hub.send(b)
    second = put(copy, "sede-computador-novo-01")
    _restart(second)
    assert "Perdido na Sede" in _rejoin(second, b)[1]
    new_hub = _takes_over(moved, b, second, "posto-b-computador-02")
    assert "Perdido na Sede" not in new_hub.people()
    accepted, report = _rejoin(new_hub, a)
    assert accepted.local_only_events == 1 and "Perdido na Sede" in report


def test_a_join_made_by_an_older_version_still_works(rede, moved, monkeypatch):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("De A")
    a.send(hub)
    second = moved(b, "posto-b-computador-02")
    with monkeypatch.context() as patch:
        patch.setattr(spoke_join, "_pack_hub_knowledge", lambda _data: {})
        _rejoin(hub, second)
    new_hub = _takes_over(moved, second, hub, "posto-b-computador-03")
    assert _rejoin(new_hub, a)[0].local_only_events == 0


@pytest.mark.parametrize("value", [None, [], {"g": 1}, {"g": {"o": "1"}}, {"g": {"o": True}}, {"g": {"o": -1}}])
def test_malformed_snapshot_frontiers_are_refused(rede, moved, monkeypatch, value):  # noqa: F811
    new = moved(rede.a, "posto-computador-novo-1")
    monkeypatch.setattr(spoke_join, "_snapshot_frontiers", lambda _session: value)
    issued = _package(rede.hub, new)
    with new.here(), pytest.raises(CooperaDomainError, match="Lista de lançamentos"):
        new.sync.preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)


def _states(station, origin: str) -> list[int]:
    """Situação informada de cada lançamento da origem: 0 não vale, 1 decidido, 2 à espera."""
    return [state for origins in spoke_join._held_events(station.session).values()
            for _sequence, _event_id, state in origins.get(origin, [])]


@pytest.mark.parametrize("restarted", [False, True])
def test_what_the_hub_refused_from_this_post_stays_refused(rede, moved, restarted):  # noqa: F811
    """O histórico daqui diz que valia. Na Sede não valia, e os dados daqui passaram a ser os dela."""
    hub, b = rede.hub, rede.b
    _person(hub, "João da Sede")
    _person(b, "João de B")
    b.send(hub)
    if restarted:  # outra geração, a mesma identidade
        hub, second = moved(hub, "sede-computador-novo-01"), b
        _restart(hub)
    else:
        second = moved(b, "posto-b-computador-02")
    _rejoin(hub, second)
    assert _states(second, b.id) == [0]


def test_what_was_recorded_after_taking_over_is_informed(rede, moved):  # noqa: F811
    second = moved(rede.b, "posto-b-computador-02")
    _rejoin(rede.hub, second)
    new_hub = _takes_over(moved, second, rede.hub, "posto-b-computador-03")
    new_hub.member("Lançado já como Sede")
    assert _states(new_hub, new_hub.id) == [1]


def test_the_last_join_is_the_last_one_recorded_even_with_a_slow_clock(rede, moved):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    a.member("De A")
    a.send(hub)
    second = moved(b, "posto-b-computador-02")
    _rejoin(hub, second)
    accepted = second.session.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_name == "SyncSpokeJoin", AuditLogModel.details_json.contains("hub_knowledge"),
    ).order_by(text("rowid DESC"))).first()
    accepted.timestamp -= timedelta(days=800)
    second.session.commit()
    new_hub = _takes_over(moved, second, hub, "posto-b-computador-03")
    accepted, report = _rejoin(new_hub, a)
    assert accepted.local_only_events == 0, report


@pytest.mark.parametrize("damage", ["não é base64", "AAAA", 7])
def test_a_damaged_list_is_refused_in_plain_words(rede, moved, damage):  # noqa: F811
    new = moved(rede.a, "posto-computador-novo-1")
    _rejoin(rede.hub, new)
    kept = new.session.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_name == "SyncSpokeJoin", AuditLogModel.details_json.contains("hub_knowledge"),
    ).order_by(text("rowid DESC"))).first()
    kept.details_json = json.dumps({**json.loads(kept.details_json), "hub_knowledge": damage})
    new.session.commit()
    with pytest.raises(CooperaDomainError, match="está danificada"):
        spoke_join._held_events(new.session)


def test_the_list_kept_for_the_program_stays_out_of_the_audit_screen(rede, moved):  # noqa: F811
    new = moved(rede.a, "posto-computador-novo-1")
    _rejoin(rede.hub, new)
    kept = new.session.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_name == "SyncSpokeJoin", AuditLogModel.details_json.contains("hub_knowledge"),
    ).order_by(AuditLogModel.timestamp.desc())).first()
    shown = AuditService()._to_dto(kept).details_json
    assert "lista guardada para o suporte" in shown and json.loads(kept.details_json)["hub_knowledge"] not in shown


def test_a_post_that_is_only_behind_loses_nothing(rede, moved):  # noqa: F811
    hub, a = rede.hub, rede.a
    a.move(hub.shared, "De A")
    a.send(hub)
    hub.move(hub.shared, "Da Sede, depois")
    accepted, _report = _rejoin(hub, moved(a, "posto-computador-novo-1"))
    assert accepted.local_only_events == 0


def test_numbers_the_hub_used_again_do_not_stop_the_new_post(rede, moved):  # noqa: F811
    hub, a, b = rede.hub, rede.a, rede.b
    for number in range(3):
        hub.member(f"Perdido {number}")
    hub.send(a)
    new = moved(a, "posto-computador-novo-1")
    rede.restore()
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Quebrou")
    _release(hub, b)
    hub.member("Mesmo número 0")
    _accepted, report = _rejoin(hub, new)
    assert all(f"Perdido {number}" in report for number in range(3))
    assert "outra versão" in report, "o primeiro número já é de outro lançamento"
    hub.member("Mesmo número 1")
    hub.member("Mesmo número 2")
    hub.send(new)
    assert new.people() == hub.people() and "Mesmo número 2" in new.people()
    _talk(hub, new)


def test_the_spreadsheet_does_not_list_what_the_hub_already_has(rede, moved, copies):  # noqa: F811
    """A cópia do posto é mais antiga do que o comprovante: ele não sabe que chegou, mas a Sede sabe."""
    take, put = copies
    hub, a = rede.hub, rede.a
    a.member("Enviado depois da cópia")
    copy = take(a)
    a.send(hub)
    new_hub = moved(hub, "sede-computador-novo-01")
    _restart(new_hub)
    accepted, report = _rejoin(new_hub, put(copy, "posto-computador-novo-1"))
    assert accepted.local_only_events == 0 and "Enviado depois da cópia" not in report
    assert "Enviado depois da cópia" in new_hub.people()


@pytest.mark.parametrize("strategy", [KEEP_LOCAL, KEEP_REMOTE])
def test_a_change_the_hub_already_decided_is_not_to_be_entered_again(rede, moved, strategy):  # noqa: F811
    """O posto ainda não recebeu a decisão: a versão dele é outra, mas a Sede a viu e escolheu."""
    hub, a = rede.hub, rede.a
    hub.move(hub.shared, "Da Sede")
    a.move(hub.shared, "De A")
    a.send(hub)
    hub.resolve(strategy)
    accepted, report = _rejoin(hub, moved(a, "posto-computador-novo-1"))
    assert accepted.local_only_events == 0, report


def test_a_record_already_deleted_here_is_not_a_loss(rede, moved):  # noqa: F811
    """Veio excluído num retrato, e a Sede voltou a uma cópia que não o conhece."""
    hub, a, b = rede.hub, rede.a, rede.b
    with hub.here():
        costs = CostService(ProductionCostRepository(hub.session), ProductRepository(hub.session))
        cost = costs.create_cost(ProductionCostCreateDTO(
            category=next(iter(CostCategory)), allocation_method=AllocationMethod.PROPORTIONAL,
            description="Custo lançado errado", amount=Decimal("10.00"), cost_date=date.today()))
        costs.delete_cost(cost.id, reason="Lançado errado")
    second = moved(a, "posto-computador-novo-1")
    _rejoin(hub, second)
    assert second.session.get(ProductionCostModel, cost.id).deleted_at is not None
    third = moved(second, "posto-computador-novo-2")
    rede.restore()
    with hub.here():
        hub.sync.revoke_peer(peer_id=a.id, reason="Trocado")
    _release(hub, b)
    accepted, report = _rejoin(hub, third)
    assert accepted.local_only_events == 0, report


def test_what_waits_at_the_hub_is_not_to_be_entered_again(rede, moved):  # noqa: F811
    hub, a = rede.hub, rede.a
    hub.move(hub.shared, "Da Sede")
    a.move(hub.shared, "De A")
    a.send(hub)
    assert hub.conflicts() == 1
    new = moved(a, "posto-computador-novo-1")
    accepted, report = _rejoin(hub, new)
    assert accepted.local_only_events == 1 and "à espera de uma decisão: não lance de novo" in report


def test_a_package_that_does_not_say_what_the_hub_has_is_refused(rede, moved, monkeypatch):  # noqa: F811
    hub = rede.hub
    new = moved(rede.a, "posto-computador-novo-1")
    monkeypatch.setattr(spoke_join, "_held_events", lambda _session: None)
    issued = _package(hub, new)
    with new.here(), pytest.raises(SyncCausalError, match="versão anterior do Nexotiva"):
        new.sync.preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)


@pytest.mark.parametrize("held", [[], {"g": 1}, "x", 3])
def test_a_malformed_list_of_what_the_hub_has_is_refused(rede, moved, monkeypatch, held):  # noqa: F811
    hub = rede.hub
    new = moved(rede.a, "posto-computador-novo-1")
    generation = hub.session.scalar(select(SyncGenerationModel.generation_id))
    value = {generation: {hub.id: [[1, "id", 9]]}} if held == 3 else {generation: held} if held == {"g": 1} else held
    monkeypatch.setattr(spoke_join, "_held_events", lambda _session: value)
    issued = _package(hub, new)
    with new.here(), pytest.raises(CooperaDomainError, match=r"Lista de lançamentos|versão anterior"):
        new.sync.preview_rejoin(package_path=issued.package_path, join_code=issued.join_code)
