# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Identidade de lançamento: uma base copiada não pode lançar com a identidade de outro computador.

Decisão do responsável pelo produto em 4/12/2026 ("Sim, recusar"): com geração ativa, se a
identidade deste computador não tiver contador próprio na geração, os lançamentos são recusados.
Antes, o coordenador adotava a única origem existente na base, e uma cópia passava a numerar
lançamentos como o computador original.

R é a base de teste (hub com contador próprio). P é uma cópia do arquivo de R, usada com a
identidade substituída temporariamente, como no pedido de atualidade.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, SyncDeviceIdentityError
from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.database.models import SyncEventModel, SyncSequenceCounterModel
from tests.integration import test_recovery_challenge as challenge_tests

PEER = challenge_tests.PEER
_identity = challenge_tests._identity
stations = challenge_tests.stations  # mesma fixture de duas estações do pedido de atualidade


def _counters(session) -> dict[str, int]:
    return dict(session.execute(
        select(SyncSequenceCounterModel.origin_device_id, SyncSequenceCounterModel.last_sequence)
    ).all())


def _add_counter(session, generation_id: str, device_id: str) -> None:
    session.add(SyncSequenceCounterModel(
        sync_generation_id=generation_id, origin_device_id=device_id,
        last_sequence=0, updated_at_utc=datetime.now(UTC),
    ))
    session.commit()


def test_copied_database_does_not_adopt_previous_device_identity(stations, monkeypatch):
    st = stations
    with _identity(monkeypatch, PEER), pytest.raises(SyncDeviceIdentityError) as refused:
        LocalSyncMutationCoordinator(st["p_session"]).device_id  # noqa: B018 - a leitura é o teste
    message = str(refused.value)
    assert PEER in message
    assert "não tem numeração própria" in message
    assert "copiada" in message
    assert st["r_id"] not in message  # a mensagem não sugere adotar a outra identidade
    assert isinstance(refused.value, SyncCausalError)  # mesmo tratamento das demais recusas causais


def test_copied_database_refuses_mutation_without_writing(stations, monkeypatch):
    st = stations
    session = st["p_session"]
    counters_before = _counters(session)
    events_before = session.scalar(select(func.count(SyncEventModel.event_id)))
    with _identity(monkeypatch, PEER):
        coordinator = LocalSyncMutationCoordinator(session)
        with pytest.raises(SyncDeviceIdentityError):
            coordinator.prepare_mutation("Member", "11111111-1111-4111-8111-111111111111", SyncOperation.CREATE)
    session.rollback()
    assert session.scalar(select(func.count(SyncEventModel.event_id))) == events_before
    assert _counters(session) == counters_before == {st["r_id"]: counters_before[st["r_id"]]}


def test_refuses_when_several_counters_and_none_is_own(stations, monkeypatch):
    st = stations
    _add_counter(st["p_session"], st["generation"], "estacao-q")
    with _identity(monkeypatch, PEER), pytest.raises(SyncDeviceIdentityError):
        LocalSyncMutationCoordinator(st["p_session"]).device_id  # noqa: B018


def test_own_counter_is_used(stations, monkeypatch):
    st = stations
    _add_counter(st["p_session"], st["generation"], PEER)
    with _identity(monkeypatch, PEER):
        assert LocalSyncMutationCoordinator(st["p_session"]).device_id == PEER


def test_hub_with_own_counter_keeps_its_identity(stations, db_session):
    assert LocalSyncMutationCoordinator(db_session).device_id == stations["r_id"] == config.sync.device_id


def test_explicit_device_id_is_caller_responsibility(stations):
    # Identidade explícita (testes e serviços que já resolveram a identidade) não é reinterpretada;
    # a alocação de sequência continua exigindo o contador dessa identidade.
    assert LocalSyncMutationCoordinator(stations["p_session"], device_id="explicita").device_id == "explicita"


def test_legacy_mode_without_generation_keeps_configured_identity(db_session):
    coordinator = LocalSyncMutationCoordinator(db_session)
    assert coordinator.get_active_generation_id() is None
    assert coordinator.device_id == config.sync.device_id
