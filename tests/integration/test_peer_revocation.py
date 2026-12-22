# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Revogação auditada de dispositivo (decisão do responsável pelo produto em 4/12/2026: "Sim, com aviso").

R é a estação local; P é o par simulado em segundo arquivo SQLite (ver ``test_recovery_challenge``).
"""

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from coopera.application.session_context import SessionContext
from coopera.application.sync.recovery_readiness import (
    NO_REQUIRED_PEERS,
    PEER_NOT_CONFIRMED,
    PEER_REVOCATION_NOT_AUDITED,
)
from coopera.domain.exceptions import PermissionDeniedError, SyncCausalError, ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncPairingModel,
    SyncPeerModel,
)
from tests.integration import test_recovery_challenge as challenge_tests
from tests.integration import test_recovery_readiness as readiness_tests

PEER = challenge_tests.PEER
stations = challenge_tests.stations
_mark_restored = readiness_tests._mark_restored

REASON = "Aparelho perdido no barco"


def _revocations(session):
    rows = session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "SyncPeerRevocation")).all()
    return [json.loads(row.details_json) for row in rows]


def _codes(readiness):
    return {(blocker.code, blocker.peer_device_id) for blocker in readiness.blockers}


def _peer_state(session):
    session.expire_all()
    peer = session.get(SyncPeerModel, PEER)
    pairings = session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == PEER)).all()
    return peer.status, tuple(sorted(item.status for item in pairings)), len(_revocations(session))


def test_revocation_blocks_transport_removes_keys_and_is_audited(db_session, stations, tmp_path):
    st = stations
    pairing = db_session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == PEER)).one()
    keystore = st["r"]._keystore
    assert keystore.contains_channel_keys(pairing.channel_key_ref)

    result = st["r"].revoke_peer(peer_id=PEER, reason=f"  {REASON}  ")
    assert result.peer_id == PEER and result.revoked_pairings == 1
    assert result.keys_removed and not result.during_recovery
    assert _peer_state(db_session) == ("REVOKED", ("REVOKED",), 1)
    assert not keystore.contains_channel_keys(pairing.channel_key_ref)
    record = _revocations(db_session)[-1]
    assert record["reason"] == REASON and record["revoked_pairing_ids"] == [pairing.pairing_id]
    assert record["previously_revoked_pairing_ids"] == [] and record["during_recovery"] is False
    db_session.expire_all()
    assert db_session.get(SyncPeerModel, PEER).revoked_at_utc is not None

    with pytest.raises(SyncCausalError, match="REVOKED"):
        st["r"].export_peer_package(peer_id=PEER, output_path=tmp_path / "lote.coopera-data")
    assert not (tmp_path / "lote.coopera-data").exists()
    with pytest.raises(SyncCausalError, match="já está revogado"):
        st["r"].revoke_peer(peer_id=PEER, reason=REASON)
    with pytest.raises(SyncCausalError, match="foi revogado e não pode voltar com a mesma identidade"):
        st["r"].export_join_package(spoke_device_id=PEER, spoke_device_name="P de novo",
                                    output_path=tmp_path / "volta.coopera-join")
    assert not (tmp_path / "volta.coopera-join").exists()
    assert len(_revocations(db_session)) == 1


def test_revocation_requires_reason_permission_and_known_peer(db_session, stations):
    st = stations
    before = _peer_state(db_session)
    for reason in ("", "   ", "curt", "x" * 501):
        with pytest.raises(ValidationError, match="motivo"):
            st["r"].revoke_peer(peer_id=PEER, reason=reason)
    with pytest.raises(ValidationError, match="não encontrado"):
        st["r"].revoke_peer(peer_id="desconhecido", reason=REASON)
    SessionContext.set_current_user(replace(SessionContext.get_current_user(), role=UserRole.GESTOR))
    with pytest.raises(PermissionDeniedError):
        st["r"].revoke_peer(peer_id=PEER, reason=REASON)
    assert _peer_state(db_session) == before


def test_revocation_during_recovery_dispenses_the_peer(db_session, stations):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    assert _codes(st["r"].get_recovery_readiness()) == {(PEER_NOT_CONFIRMED, PEER)}
    result = st["r"].revoke_peer(peer_id=PEER, reason=REASON)
    assert result.during_recovery
    readiness = st["r"].get_recovery_readiness()
    assert readiness.dispensed_peers == (PEER,) and readiness.required_peers == ()
    # Sem nenhum par exigido, a base continua bloqueada até a declaração escrita do administrador (inc. 12).
    assert _codes(readiness) == {(NO_REQUIRED_PEERS, None)}
    assert _revocations(db_session)[-1]["during_recovery"] is True


def test_revocation_gives_record_to_unaudited_revoked_pairing(db_session, stations):
    st = stations
    _mark_restored(db_session, st["generation"], datetime.now(UTC))
    pairing = db_session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == PEER)).one()
    pairing.status = "REVOKED"
    db_session.commit()
    assert (PEER_REVOCATION_NOT_AUDITED, PEER) in _codes(st["r"].get_recovery_readiness())
    st["r"].revoke_peer(peer_id=PEER, reason=REASON)
    record = _revocations(db_session)[-1]
    assert record["previously_revoked_pairing_ids"] == [pairing.pairing_id]
    assert record["revoked_pairing_ids"] == [pairing.pairing_id]
    assert st["r"].get_recovery_readiness().dispensed_peers == (PEER,)


def test_key_removal_failure_keeps_revocation(db_session, stations, monkeypatch):
    st = stations

    def broken_delete(_key_ref):
        raise OSError("disco indisponível")

    monkeypatch.setattr(st["r"]._keystore, "delete_channel_keys", broken_delete)
    result = st["r"].revoke_peer(peer_id=PEER, reason=REASON)
    assert not result.keys_removed
    assert _peer_state(db_session)[0] == "REVOKED"


def test_failure_before_commit_changes_nothing(db_session, stations, monkeypatch):
    st = stations
    before = _peer_state(db_session)

    def broken_audit(*_args, **_kwargs):
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(type(st["r"]), "_audit", staticmethod(broken_audit))
    with pytest.raises(RuntimeError, match="falha simulada"):
        st["r"].revoke_peer(peer_id=PEER, reason=REASON)
    monkeypatch.undo()
    assert _peer_state(db_session) == before
    pairing = db_session.scalars(select(SyncPairingModel).where(SyncPairingModel.peer_id == PEER)).one()
    assert st["r"]._keystore.contains_channel_keys(pairing.channel_key_ref)


def test_revocation_texts_are_plain_portuguese():
    from coopera.application.sync.management_service import PeerRevocationResultDTO
    from coopera.presentation.views.sync_view import SyncView

    normal = SyncView.revocation_warning("Barracão", False)
    assert "definitiva" in normal and "identidade nova" in normal and "ATENÇÃO" not in normal
    recovery = SyncView.revocation_warning("Barracão", True)
    assert "perdidos de vez" in recovery
    text = SyncView.format_peer_revocation(PeerRevocationResultDTO(
        peer_id="p", device_name="Barracão", revoked_at_utc="2026-12-04T12:00:00+00:00",
        revoked_pairings=1, during_recovery=True, keys_removed=False,
    ))
    assert "Barracão" in text and "não será mais exigido" in text and "responsável técnico" in text
