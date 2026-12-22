# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Relatório "pronto para liberar?" — somente leitura, com a política de participantes decidida.

Política: todo par com pareamento já estabelecido nesta geração é exigido; só a revogação
explícita registrada na auditoria dispensa um par. A confirmação precisa responder a um pedido
emitido depois da restauração.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.recovery_quarantine import RecoveryCoverageDTO
from coopera.application.sync.recovery_readiness import (
    DAMAGED_QUARANTINE,
    MISSING_SEQUENCES,
    NO_REQUIRED_PEERS,
    NOT_IN_RECOVERY,
    OTHER_DIVERGENCES,
    OWN_DIVERGENCES,
    PEER_CONFIRMATION_INCOMPLETE,
    PEER_DIVERGENCE,
    PEER_HAS_OTHER_ORIGIN_EVENTS,
    PEER_NOT_CONFIRMED,
    PEER_REVOCATION_NOT_AUDITED,
    PEER_WITHOUT_ACTIVE_PAIRING,
    QUARANTINE_NOT_APPLIED,
    RESTORE_TIME_UNKNOWN,
    UNREADABLE_RECORDS,
    PeerConfirmationFacts,
    PeerFacts,
    evaluate_recovery_readiness,
)
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncPairingModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from tests.integration import test_recovery_challenge as challenge_tests
from tests.integration import test_recovery_quarantine as quarantine_tests
from tests.integration.test_sync_transport_and_recovery import _setup_paired_channel

PEER = challenge_tests.PEER
stations = challenge_tests.stations
quarantine_dir = quarantine_tests.quarantine_dir

RESTORED = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def _coverage(**overrides) -> RecoveryCoverageDTO:
    values = {
        "generation_id": "g", "local_device_id": "r", "local_counter": 2, "journal_sequences_count": 2,
        "highest_known_sequence": 2, "quarantined_sequences": (), "missing_sequences": (),
        "divergent_sequences": (), "quarantine_packages": 0, "damaged_quarantine_packages": 0,
        "unreadable_records": 0,
    }
    values.update(overrides)
    return RecoveryCoverageDTO(**values)


def _confirmed(**overrides) -> PeerConfirmationFacts:
    values = {"recorded_at_utc": RESTORED + timedelta(minutes=5),
              "challenge_issued_at_utc": RESTORED + timedelta(minutes=1),
              "divergent_count": 0, "only_remote_other_slots": frozenset()}
    values.update(overrides)
    return PeerConfirmationFacts(**values)


def _peer(peer_id="p", **overrides) -> PeerFacts:
    values = {"peer_device_id": peer_id, "device_name": peer_id, "peer_status": "PAIRED",
              "has_active_pairing": True, "ever_established": True, "revoked": False,
              "revocation_audited": False, "confirmation": _confirmed()}
    values.update(overrides)
    return PeerFacts(**values)


def _evaluate(peers=(), coverage=None, *, status="RECOVERY_INCOMPLETE", restored=RESTORED, unreadable=0,
              local_other=frozenset()):
    return evaluate_recovery_readiness(
        generation_id="g", generation_status=status, restored_at_utc=restored,
        peers=tuple(peers) if peers else (_peer(),), coverage=coverage or _coverage(), unreadable_records=unreadable,
        local_other_slots=local_other,
    )


def _codes(result):
    return [(item.code, item.peer_device_id) for item in result.blockers]


def test_all_conditions_met_is_ready_but_releases_nothing():
    result = _evaluate()
    assert result.ready and result.recovery_pending and result.blockers == ()
    assert result.required_peers == ("p",)


def test_active_generation_has_no_pending_recovery():
    result = _evaluate(status="ACTIVE")
    assert not result.ready and not result.recovery_pending
    assert _codes(result) == [(NOT_IN_RECOVERY, None)]


@pytest.mark.parametrize(("peers", "coverage", "kwargs", "expected"), [
    ((_peer(confirmation=None),), None, {}, (PEER_NOT_CONFIRMED, "p")),
    ((_peer(confirmation=_confirmed(challenge_issued_at_utc=RESTORED - timedelta(seconds=1))),), None, {},
     (PEER_NOT_CONFIRMED, "p")),
    ((_peer(has_active_pairing=False),), None, {}, (PEER_WITHOUT_ACTIVE_PAIRING, "p")),
    ((_peer(confirmation=_confirmed(divergent_count=2)),), None, {}, (PEER_DIVERGENCE, "p")),
    ((_peer(confirmation=_confirmed(only_remote_other_slots=None)),), None, {},
     (PEER_CONFIRMATION_INCOMPLETE, "p")),
    ((_peer(confirmation=_confirmed(only_remote_other_slots=frozenset({("q", 1)}))),), None, {},
     (PEER_HAS_OTHER_ORIGIN_EVENTS, "p")),
    ((), _coverage(other_divergent=(("q", 1),)), {}, (OTHER_DIVERGENCES, None)),
    ((), _coverage(other_quarantined=(("q", 1),)), {}, (QUARANTINE_NOT_APPLIED, None)),
    ((_peer(revoked=True),), None, {}, (PEER_REVOCATION_NOT_AUDITED, "p")),
    ((), _coverage(missing_sequences=(3,)), {}, (MISSING_SEQUENCES, None)),
    ((), _coverage(divergent_sequences=(1,)), {}, (OWN_DIVERGENCES, None)),
    ((), _coverage(damaged_quarantine_packages=1), {}, (DAMAGED_QUARANTINE, None)),
    ((), _coverage(unreadable_records=1), {}, (UNREADABLE_RECORDS, None)),
    ((), None, {"unreadable": 1}, (UNREADABLE_RECORDS, None)),
    ((), _coverage(quarantined_sequences=(3,)), {}, (QUARANTINE_NOT_APPLIED, None)),
    ((), None, {"restored": None}, (RESTORE_TIME_UNKNOWN, None)),
])
def test_each_condition_blocks(peers, coverage, kwargs, expected):
    result = _evaluate(peers, coverage, **kwargs)
    assert not result.ready and expected in _codes(result)


def test_participation_policy():
    result = _evaluate((
        _peer("p"),
        _peer("revogado", revoked=True, revocation_audited=True, has_active_pairing=False, confirmation=None),
        _peer("nunca-pareado", ever_established=False, has_active_pairing=False, confirmation=None),
        _peer("q", confirmation=None),
    ))
    assert result.required_peers == ("p", "q")
    assert result.dispensed_peers == ("revogado",) and result.uninvolved_peers == ("nunca-pareado",)
    assert _codes(result) == [(PEER_NOT_CONFIRMED, "q")]


def test_no_required_peer_blocks_conservatively():
    result = _evaluate((_peer(ever_established=False, has_active_pairing=False, confirmation=None),))
    assert (NO_REQUIRED_PEERS, None) in _codes(result) and not result.ready


# --- integração: fatos coletados do banco ---

def _mark_restored(db_session, generation, when):
    row = db_session.get(SyncGenerationModel, generation)
    row.status = "RECOVERY_INCOMPLETE"
    row.recovery_metadata_json = json.dumps({"reason": "RESTORE_REQUIRES_RECOVERY", "restored_at_utc": when.isoformat()})
    db_session.commit()


def _confirm(st, monkeypatch, tmp_path, name="c"):
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / f"pedido-{name}.coopera-data")
    answer = challenge_tests._respond(st, monkeypatch, tmp_path / f"pedido-{name}.coopera-data",
                                      tmp_path / f"resposta-{name}.coopera-data")
    return st["r"].compare_recovery_package(peer_id=PEER, package_path=answer)


def _state(db_session):
    db_session.expire_all()
    return (
        db_session.scalar(select(func.count()).select_from(AuditLogModel)),
        db_session.scalar(select(func.count()).select_from(SyncEventModel)),
        tuple(db_session.execute(select(SyncSequenceCounterModel.last_sequence)).scalars()),
        db_session.get(SyncGenerationModel, db_session.scalar(select(SyncGenerationModel.generation_id))).status,
    )


def test_readiness_follows_confirmations_after_restore(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    _setup_paired_channel(db_session, st["generation"], "estacao-q", FakeSecureChannelKeyStore(), b"C" * 32, b"D" * 32)
    early = _confirm(st, monkeypatch, tmp_path, "antes")
    assert early.freshness == "COMPROVADA"
    _mark_restored(db_session, st["generation"], datetime.now(UTC))

    before = _state(db_session)
    result = st["r"].get_recovery_readiness()
    assert _state(db_session) == before  # somente leitura: nem auditoria nova
    assert result.recovery_pending and not result.ready
    assert set(result.required_peers) == {PEER, "estacao-q"}
    # Confirmação de antes da restauração não vale.
    assert {(PEER_NOT_CONFIRMED, PEER), (PEER_NOT_CONFIRMED, "estacao-q")} <= set(_codes(result))

    _confirm(st, monkeypatch, tmp_path, "depois")
    codes = _codes(st["r"].get_recovery_readiness())
    assert (PEER_NOT_CONFIRMED, PEER) not in codes and (PEER_NOT_CONFIRMED, "estacao-q") in codes

    # Revogação explícita e auditada dispensa Q; sem auditoria, não.
    pairing = db_session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == "estacao-q")).one()
    pairing.status = "REVOKED"
    db_session.commit()
    assert (PEER_REVOCATION_NOT_AUDITED, "estacao-q") in _codes(st["r"].get_recovery_readiness())
    AuditRepository(db_session).log(
        action=AuditAction.UPDATE, entity_name="DeviceIdentity", entity_id="revogacao-sintetica",
        details={"recovery_mode": "RESET_AND_REVOKE_FOR_REPAIRING", "reason": "ensaio",
                 "revoked_pairing_ids": [pairing.pairing_id]},
    )
    result = st["r"].get_recovery_readiness()
    assert result.dispensed_peers == ("estacao-q",) and result.required_peers == (PEER,)
    assert result.ready, _codes(result)


def test_quarantine_and_incomplete_records_keep_it_blocked(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    template = quarantine_tests._template(db_session, st["r_id"])
    quarantine_tests._into_inbox(st["p_session"], quarantine_tests._forge(template, 2, label="2"))
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    comparison = _confirm(st, monkeypatch, tmp_path)
    assert comparison.sequence_reuse_risk

    codes = _codes(st["r"].get_recovery_readiness())
    assert (MISSING_SEQUENCES, None) in codes  # R:2 conhecido só por P, ainda sem cópia aqui

    package = quarantine_tests._ask_events(st, monkeypatch, tmp_path)
    st["r"].quarantine_recovery_events(peer_id=PEER, package_path=package)
    codes = _codes(st["r"].get_recovery_readiness())
    assert (MISSING_SEQUENCES, None) not in codes and codes == [(QUARANTINE_NOT_APPLIED, None)]

    # Registro de comparação antigo, sem a contagem de outras origens: exige nova confirmação.
    row = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "SyncRecoveryComparison")).one()
    details = json.loads(row.details_json)
    details.pop("only_remote_other_origins")
    row.details_json = json.dumps(details)
    db_session.commit()
    assert (PEER_CONFIRMATION_INCOMPLETE, PEER) in _codes(st["r"].get_recovery_readiness())


def test_unreadable_restore_time_blocks(db_session, stations):
    st = stations
    row = db_session.get(SyncGenerationModel, st["generation"])
    row.status = "RECOVERY_INCOMPLETE"
    row.recovery_metadata_json = "{ilegível"
    db_session.commit()
    assert (RESTORE_TIME_UNKNOWN, None) in _codes(st["r"].get_recovery_readiness())


def test_ui_text_lists_blockers_and_never_says_released():
    from coopera.presentation.views.sync_view import SyncView

    blocked = _evaluate((_peer(confirmation=None),), _coverage(quarantined_sequences=(3,)))
    text = SyncView.format_recovery_readiness(blocked)
    assert "Ainda não é possível liberar" in text
    assert "sem confirmação" in text and "quarentena" in text
    ready = SyncView.format_recovery_readiness(_evaluate())
    assert "nada foi liberado" in ready.lower()
    assert "não há recuperação pendente" in SyncView.format_recovery_readiness(_evaluate(status="ACTIVE")).lower()


def test_confirmation_whose_request_record_vanished_does_not_count(db_session, stations, tmp_path, monkeypatch):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    assert _confirm(st, monkeypatch, tmp_path).freshness == "COMPROVADA"
    assert (PEER_NOT_CONFIRMED, PEER) not in _codes(st["r"].get_recovery_readiness())
    # Sem o registro do pedido não há como datar a confirmação em relação à restauração.
    db_session.query(AuditLogModel).filter(AuditLogModel.entity_name == "SyncRecoveryChallenge").delete()
    db_session.commit()
    assert (PEER_NOT_CONFIRMED, PEER) in _codes(st["r"].get_recovery_readiness())


def test_other_origin_slots_are_covered_by_local_copy_or_quarantine():
    peer = _peer(confirmation=_confirmed(only_remote_other_slots=frozenset({("q", 1), ("q", 2)})))
    partly = _evaluate((peer,), local_other=frozenset({("q", 1)}))
    assert [(b.code, b.count) for b in partly.blockers] == [(PEER_HAS_OTHER_ORIGIN_EVENTS, 1)]
    covered = _evaluate((peer,), _coverage(other_quarantined=(("q", 2),)), local_other=frozenset({("q", 1)}))
    assert [(b.code, b.count) for b in covered.blockers] == [(QUARANTINE_NOT_APPLIED, 1)]


def test_other_device_event_moves_from_missing_to_quarantine(db_session, stations, quarantine_dir, tmp_path, monkeypatch):
    st = stations
    template = quarantine_tests._template(db_session, st["r_id"])
    quarantine_tests._into_inbox(st["p_session"], quarantine_tests._forge(template, 1, label="Q", origin="estacao-q"))
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    _confirm(st, monkeypatch, tmp_path)
    blockers = st["r"].get_recovery_readiness().blockers
    assert [(b.code, b.peer_device_id, b.count) for b in blockers] == [(PEER_HAS_OTHER_ORIGIN_EVENTS, PEER, 1)]

    st["r"].quarantine_recovery_events(peer_id=PEER, package_path=quarantine_tests._ask_events(st, monkeypatch, tmp_path))
    assert _codes(st["r"].get_recovery_readiness()) == [(QUARANTINE_NOT_APPLIED, None)]
