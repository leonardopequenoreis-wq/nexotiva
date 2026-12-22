# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Liberação de base restaurada sem nenhum dispositivo exigido (regra decidida em 4/12/2026).

Só o impedimento ``NENHUM_PAR_EXIGIDO`` pode ser superado, e só por declaração escrita do
administrador, gravada na auditoria. Todas as demais conferências continuam valendo.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.recovery_readiness import NO_REQUIRED_PEERS, RESTORE_TIME_UNKNOWN
from coopera.config import config
from coopera.domain.exceptions import PermissionDeniedError, SyncCausalError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncSequenceCounterModel,
)
from tests.integration import test_recovery_challenge as challenge_tests
from tests.integration import test_recovery_readiness as readiness_tests

PEER = challenge_tests.PEER
stations = challenge_tests.stations
_mark_restored = readiness_tests._mark_restored
DECLARATION = "Esta base só foi usada neste computador da sede; nenhum outro aparelho lançou nela."


@pytest.fixture
def solo(db_session):
    """Estação que nunca pareou com ninguém, restaurada de backup."""
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    MemberService().create_member(MemberCreateDTO(name="Cooperada da sede"))
    _mark_restored(db_session, generation, datetime.now(UTC))
    return {"generation": generation, "r": SyncManagementService(db_session, FakeSecureChannelKeyStore())}


def _codes(readiness):
    return {blocker.code for blocker in readiness.blockers}


def _status(db_session, generation):
    db_session.expire_all()
    row = db_session.get(SyncGenerationModel, generation)
    releases = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "SyncRecoveryRelease")).all()
    return row.status, len(releases)


def test_solo_station_is_released_only_with_written_declaration(db_session, solo):
    st = solo
    readiness = st["r"].get_recovery_readiness()
    assert _codes(readiness) == {NO_REQUIRED_PEERS} and readiness.required_peers == ()
    with pytest.raises(SyncCausalError, match="NENHUM_PAR_EXIGIDO"):
        st["r"].release_recovered_generation(confirmed_peer_ids=())
    for short in ("", "   ", "ninguém usou"):
        with pytest.raises(ValidationError, match="declaração"):
            st["r"].release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=short)
    with pytest.raises(SyncCausalError, match="não corresponde"):
        st["r"].release_recovered_generation(confirmed_peer_ids=("intruso",), no_peer_declaration=DECLARATION)
    assert _status(db_session, st["generation"]) == ("RECOVERY_INCOMPLETE", 0)

    result = st["r"].release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=f"  {DECLARATION} ")
    assert result.released_by_declaration and result.generation_status == "ACTIVE" and result.local_counter == 1
    assert _status(db_session, st["generation"]) == ("ACTIVE", 1)
    record = json.loads(db_session.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_name == "SyncRecoveryRelease")).one().details_json)
    assert record["released_by_declaration"] is True and record["no_peer_declaration"] == DECLARATION
    assert record["confirmed_peers"] == []

    MemberService().create_member(MemberCreateDTO(name="Depois da liberação"))
    db_session.expire_all()
    assert sorted(db_session.scalars(select(SyncEventModel.sequence).where(
        SyncEventModel.protocol_version == 1))) == [1, 2]


def test_declaration_refused_when_a_peer_is_required(db_session, stations):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    with pytest.raises(SyncCausalError, match="só vale para base sem nenhum dispositivo exigido"):
        st["r"].release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=DECLARATION)
    assert _status(db_session, st["generation"]) == ("RECOVERY_INCOMPLETE", 0)


def test_declaration_after_revoking_the_only_peer(db_session, stations):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    st["r"].revoke_peer(peer_id=PEER, reason="Aparelho destruído na enchente")
    result = st["r"].release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=DECLARATION)
    assert result.released_by_declaration and result.dispensed_peers == (PEER,)


def test_declaration_does_not_override_other_blockers(db_session, solo):
    st = solo
    counter = db_session.scalars(select(SyncSequenceCounterModel)).one()
    counter.last_sequence -= 1
    db_session.commit()
    with pytest.raises(SyncCausalError, match="numeração deste computador"):
        st["r"].release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=DECLARATION)
    counter.last_sequence += 1
    row = db_session.get(SyncGenerationModel, st["generation"])
    row.recovery_metadata_json = json.dumps({"reason": "RESTORE_REQUIRES_RECOVERY"})
    db_session.commit()
    assert _codes(st["r"].get_recovery_readiness()) == {NO_REQUIRED_PEERS, RESTORE_TIME_UNKNOWN}
    with pytest.raises(SyncCausalError, match="MOMENTO_DA_RESTAURACAO_DESCONHECIDO"):
        st["r"].release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=DECLARATION)
    assert _status(db_session, st["generation"]) == ("RECOVERY_INCOMPLETE", 0)


def test_declaration_release_requires_administrator(db_session, solo):
    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        solo["r"].release_recovered_generation(confirmed_peer_ids=(), no_peer_declaration=DECLARATION)


def test_declaration_texts_are_plain_portuguese():
    from coopera.application.sync.recovery_readiness import RecoveryReleaseResultDTO
    from coopera.presentation.views.sync_view import SyncView

    assert "numeração repetida" in SyncView.declaration_warning()
    text = SyncView.format_recovery_release(RecoveryReleaseResultDTO(
        generation_id="g", release_id="r", released_at_utc="2026-12-04T12:00:00+00:00",
        generation_status="ACTIVE", confirmed_peers=(), dispensed_peers=(), local_counter=1,
        released_by_declaration=True,
    ))
    assert "declaração do administrador" in text and "Dispositivos que confirmaram" not in text
