# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Liberação controlada da geração bloqueada pela restauração.

Regra decidida pelo responsável pelo produto em 4/12/2026 ("Admin + nova confirmação"): só
administrador, e cada par exigido precisa confirmar respondendo a um pedido feito depois da última
aplicação da quarentena.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.session_context import SessionContext
from coopera.application.sync.recovery_readiness import (
    PEER_NOT_CONFIRMED_AFTER_APPLY,
    PeerConfirmationFacts,
    PeerFacts,
    evaluate_recovery_readiness,
)
from coopera.domain.exceptions import (
    PermissionDeniedError,
    SyncCausalError,
    SyncRecoveryBlockedError,
)
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncSequenceCounterModel,
)
from tests.integration import test_recovery_apply as apply_tests
from tests.integration import test_recovery_readiness as readiness_tests

PEER = apply_tests.PEER
stations = apply_tests.stations
quarantine_dir = apply_tests.quarantine_dir
_mark_restored = readiness_tests._mark_restored
_confirm = readiness_tests._confirm
_coverage = readiness_tests._coverage
_lost = apply_tests._lost
_template = apply_tests._template
_into_inbox = apply_tests._into_inbox
_ask_events = apply_tests._ask_events
_audit = apply_tests._audit


def _snapshot(db_session, generation):
    db_session.expire_all()
    row = db_session.get(SyncGenerationModel, generation)
    return (
        row.status, row.recovery_metadata_json,
        db_session.scalar(select(func.count()).select_from(AuditLogModel).where(
            AuditLogModel.entity_name == "SyncRecoveryRelease")),
        tuple(db_session.execute(select(SyncSequenceCounterModel.last_sequence)).scalars()),
    )


def _restored_with_applied_quarantine(db_session, st, monkeypatch, tmp_path):
    """R perdeu R:2 (só P tem); R guarda a devolução e aplica."""
    _into_inbox(st["p_session"], _lost(_template(db_session, st["r_id"]), 2, "Perdida R2"))
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    st["r"].quarantine_recovery_events(peer_id=PEER, package_path=_ask_events(st, monkeypatch, tmp_path))
    _confirm(st, monkeypatch, tmp_path, "antes-da-aplicacao")
    assert st["r"].apply_recovery_quarantine().applied_own_sequences == (2,)


def _codes(readiness):
    return {(blocker.code, blocker.peer_device_id) for blocker in readiness.blockers}


def test_release_requires_fresh_confirmation_after_apply_then_resumes(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _restored_with_applied_quarantine(db_session, st, monkeypatch, tmp_path)

    # A confirmação de antes da aplicação não serve mais.
    readiness = st["r"].get_recovery_readiness()
    assert _codes(readiness) == {(PEER_NOT_CONFIRMED_AFTER_APPLY, PEER)}
    assert readiness.applied_at_utc is not None
    before = _snapshot(db_session, st["generation"])
    with pytest.raises(SyncCausalError, match="PAR_SEM_CONFIRMACAO_APOS_APLICACAO") as refused:
        st["r"].release_recovered_generation(confirmed_peer_ids=(PEER,))
    # A recusa leva os impedimentos, para a tela explicar cada um em português.
    assert isinstance(refused.value, SyncRecoveryBlockedError) and refused.value.operation == "release"
    assert refused.value.blockers == ((PEER_NOT_CONFIRMED_AFTER_APPLY, PEER, 0),)
    assert _snapshot(db_session, st["generation"]) == before

    # Nova confirmação, pedida depois da aplicação: sem impedimentos.
    assert _confirm(st, monkeypatch, tmp_path, "depois-da-aplicacao").divergent == ()
    assert st["r"].get_recovery_readiness().ready

    # A lista confirmada pelo operador precisa ser exatamente a de pares exigidos.
    for wrong in ((), ("outro",), (PEER, PEER), (PEER, "outro")):
        with pytest.raises(SyncCausalError, match="não corresponde"):
            st["r"].release_recovered_generation(confirmed_peer_ids=wrong)
    assert _snapshot(db_session, st["generation"]) == before

    result = st["r"].release_recovered_generation(confirmed_peer_ids=(PEER,))
    assert result.generation_status == "ACTIVE" and result.confirmed_peers == (PEER,)
    assert result.local_counter == 2
    db_session.expire_all()
    generation = db_session.get(SyncGenerationModel, st["generation"])
    assert generation.status == "ACTIVE"
    metadata = json.loads(generation.recovery_metadata_json)
    assert metadata["reason"] == "RECOVERY_RELEASED" and metadata["release_id"] == result.release_id
    assert metadata["previous_recovery_metadata"]["reason"] == "RESTORE_REQUIRES_RECOVERY"
    record = _audit(db_session, "SyncRecoveryRelease")[-1]
    assert record["confirmed_peers"] == [PEER] and record["local_counter"] == 2
    assert record["applied_at_utc"] and record["restored_at_utc"]

    # A operação normal volta, continuando a numeração sem repetir.
    MemberService().create_member(MemberCreateDTO(name="Depois da liberação"))
    db_session.expire_all()
    sequences = sorted(db_session.scalars(select(SyncEventModel.sequence).where(
        SyncEventModel.origin_device_id == st["r_id"], SyncEventModel.protocol_version == 1)))
    assert sequences == [1, 2, 3]

    with pytest.raises(SyncCausalError, match="Não há sincronização bloqueada"):
        st["r"].release_recovered_generation(confirmed_peer_ids=(PEER,))


def test_release_requires_device_management_permission(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    _confirm(st, monkeypatch, tmp_path)
    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        st["r"].release_recovered_generation(confirmed_peer_ids=(PEER,))


def test_release_refuses_when_own_numbering_is_inconsistent(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    _confirm(st, monkeypatch, tmp_path)
    assert st["r"].get_recovery_readiness().ready
    counter = db_session.scalars(select(SyncSequenceCounterModel)).one()
    # Contador atrás do journal: o relatório não acusa (não há lacuna), mas liberar faria o
    # próximo lançamento repetir a sequência 1.
    counter.last_sequence -= 1
    db_session.commit()
    before = _snapshot(db_session, st["generation"])
    with pytest.raises(SyncCausalError, match="numeração deste computador"):
        st["r"].release_recovered_generation(confirmed_peer_ids=(PEER,))
    assert _snapshot(db_session, st["generation"]) == before


def test_release_refused_outside_recovery(db_session, stations, quarantine_dir):
    with pytest.raises(SyncCausalError, match="Não há sincronização bloqueada"):
        stations["r"].release_recovered_generation(confirmed_peer_ids=(PEER,))


def test_post_apply_confirmation_rule():
    restored = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    applied = restored + timedelta(hours=1)

    def peer(issued):
        return PeerFacts(
            peer_device_id="p", device_name="P", peer_status="ACTIVE", has_active_pairing=True,
            ever_established=True, revoked=False, revocation_audited=False,
            confirmation=PeerConfirmationFacts(recorded_at_utc=issued, challenge_issued_at_utc=issued,
                                               divergent_count=0, only_remote_other_slots=frozenset()),
        )

    def evaluate(issued, applied_at):
        return evaluate_recovery_readiness(
            generation_id="g", generation_status="RECOVERY_INCOMPLETE", restored_at_utc=restored,
            peers=(peer(issued),), coverage=_coverage(), unreadable_records=0, applied_at_utc=applied_at,
        )

    between = evaluate(restored + timedelta(minutes=30), applied)
    assert _codes(between) == {(PEER_NOT_CONFIRMED_AFTER_APPLY, "p")} and not between.ready
    assert evaluate(applied + timedelta(minutes=1), applied).ready
    assert evaluate(restored + timedelta(minutes=30), None).ready  # sem aplicação, vale a regra anterior


def test_release_texts_are_plain_portuguese():
    from coopera.application.sync.recovery_readiness import (
        ReadinessBlockerDTO,
        RecoveryReleaseResultDTO,
    )
    from coopera.presentation.views.sync_view import SyncView

    readiness = evaluate_recovery_readiness(
        generation_id="g", generation_status="RECOVERY_INCOMPLETE",
        restored_at_utc=datetime(2026, 12, 4, tzinfo=UTC), peers=(), coverage=_coverage(), unreadable_records=0,
    )
    blocked = replace(readiness, blockers=(ReadinessBlockerDTO(PEER_NOT_CONFIRMED_AFTER_APPLY, "estacao-p"),))
    text = SyncView.format_recovery_readiness(blocked)
    assert PEER_NOT_CONFIRMED_AFTER_APPLY not in text and "estacao-p: confirmou antes da aplicação" in text
    released = SyncView.format_recovery_release(RecoveryReleaseResultDTO(
        generation_id="g", release_id="r", released_at_utc="2026-12-04T12:00:00+00:00", generation_status="ACTIVE",
        confirmed_peers=("estacao-p",), dispensed_peers=("estacao-q",), local_counter=3,
    ))
    assert "foi liberada" in released and "estacao-p" in released and "a partir de 3" in released
    assert "estacao-q" in released
