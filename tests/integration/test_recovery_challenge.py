# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pedido de evidência (desafio de atualidade) e registro auditado das comparações.

R é a estação local (pode estar bloqueada). P é simulada num segundo arquivo SQLite no mesmo
processo, com a identidade do dispositivo substituída temporariamente — não é uma segunda
instalação nem outro processo.
"""

import json
import sqlite3
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import SyncManagementService
from coopera.config import config
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncEventModel,
    SyncGenerationModel,
)
from tests.integration.test_sync_transport_and_recovery import _setup_paired_channel

PEER = "estacao-p"


@contextmanager
def _identity(monkeypatch, device_id: str):
    with monkeypatch.context() as patch:
        patch.setattr(type(config.sync), "device_id", property(lambda _self: device_id))
        yield


@pytest.fixture
def stations(db_session, tmp_path):
    """R (base de teste) e P (cópia independente em arquivo) pareadas com chaves direcionais."""
    r_id = config.sync.device_id
    generation = SyncActivationService(db_session).execute_initial_hub_activation(r_id)
    MemberService().create_member(MemberCreateDTO(name="Registro sintético"))
    p_path = tmp_path / "estacao-p.sqlite"
    with sqlite3.connect(DatabaseManager.get_active_db_path()) as source, sqlite3.connect(p_path) as target:
        source.backup(target)
    source.close()
    target.close()
    r_keys, p_keys = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    _setup_paired_channel(db_session, generation, PEER, r_keys, b"A" * 32, b"B" * 32)
    engine = create_engine(f"sqlite:///{p_path.as_posix()}")
    p_session = Session(engine)
    _setup_paired_channel(p_session, generation, r_id, p_keys, b"B" * 32, b"A" * 32)
    try:
        yield {
            "r_id": r_id, "generation": generation, "r": SyncManagementService(db_session, r_keys),
            "p_session": p_session, "p_keys": p_keys,
        }
    finally:
        p_session.close()
        engine.dispose()


def _respond(st, monkeypatch, challenge_path, output_path, *, identity=PEER):
    with _identity(monkeypatch, identity):
        return SyncManagementService(st["p_session"], st["p_keys"]).respond_recovery_challenge(
            peer_id=st["r_id"], challenge_path=challenge_path, output_path=output_path,
        )


def _audit(session, entity_name):
    rows = session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == entity_name).order_by(AuditLogModel.timestamp)
    ).all()
    return [json.loads(row.details_json) for row in rows]


def test_answered_challenge_proves_freshness_and_is_audited(db_session, stations, tmp_path, monkeypatch):
    st = stations
    db_session.get(SyncGenerationModel, st["generation"]).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    events_before = db_session.scalars(select(SyncEventModel.event_id)).all()

    challenge = st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    assert challenge.responder_device_id == PEER and len(challenge.nonce) == 64
    answer = _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta.coopera-data")
    comparison = st["r"].compare_recovery_package(peer_id=PEER, package_path=answer)

    assert comparison.freshness == "COMPROVADA"
    assert comparison.challenge_id == challenge.challenge_id
    assert comparison.peer_device_id == PEER and comparison.matching_count == 1
    assert len(comparison.package_sha256) == 64
    issued = _audit(db_session, "SyncRecoveryChallenge")
    assert issued[-1]["nonce"] == challenge.nonce and issued[-1]["peer_device_id"] == PEER
    recorded = _audit(db_session, "SyncRecoveryComparison")[-1]
    assert recorded["freshness"] == "COMPROVADA" and recorded["package_sha256"] == comparison.package_sha256
    assert recorded["challenge_id"] == challenge.challenge_id and recorded["sequence_reuse_risk"] is False
    assert _audit(st["p_session"], "SyncRecoveryChallengeResponse")[-1]["challenge_id"] == challenge.challenge_id
    assert "Registro sintético" not in json.dumps(recorded)

    # Repetir a mesma comparação é idempotente quanto à atualidade.
    assert st["r"].compare_recovery_package(peer_id=PEER, package_path=answer).freshness == "COMPROVADA"
    # Outra resposta ao mesmo pedido não comprova atualidade.
    other = _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta-2.coopera-data")
    assert st["r"].compare_recovery_package(peer_id=PEER, package_path=other).freshness == "PEDIDO_JA_UTILIZADO"

    assert db_session.get(SyncGenerationModel, st["generation"]).status == "RECOVERY_INCOMPLETE"
    assert db_session.scalars(select(SyncEventModel.event_id)).all() == events_before


def test_unsolicited_or_unknown_challenge_is_not_fresh(db_session, stations, tmp_path, monkeypatch):
    st = stations
    with _identity(monkeypatch, PEER):
        unsolicited = SyncManagementService(st["p_session"], st["p_keys"]).export_recovery_evidence(
            peer_id=st["r_id"], output_path=tmp_path / "livre.coopera-data",
        )
    assert st["r"].compare_recovery_package(peer_id=PEER, package_path=unsolicited).freshness == "NAO_SOLICITADA"

    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    answer = _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta.coopera-data")
    # O registro do pedido some (por exemplo, nova restauração): a resposta deixa de ser comprovável.
    db_session.query(AuditLogModel).filter(AuditLogModel.entity_name == "SyncRecoveryChallenge").delete()
    db_session.commit()
    assert st["r"].compare_recovery_package(peer_id=PEER, package_path=answer).freshness == "PEDIDO_DESCONHECIDO"


def test_challenge_for_another_responder_is_refused(stations, tmp_path, monkeypatch):
    st = stations
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    with pytest.raises(ValidationError, match="Pedido de evidência inválido"):
        _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "x.coopera-data",
                 identity="terceira-estacao")
    assert not (tmp_path / "x.coopera-data").exists()


def test_inventory_lists_paired_peers_without_fresh_evidence(db_session, stations, tmp_path, monkeypatch):
    st = stations
    _setup_paired_channel(db_session, st["generation"], "estacao-q", FakeSecureChannelKeyStore(), b"C" * 32, b"D" * 32)
    inventory = {item.peer_device_id: item for item in st["r"].get_recovery_inventory().peers}
    assert set(inventory) == {PEER, "estacao-q"}
    assert inventory[PEER].last_fresh_comparison is None

    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    answer = _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta.coopera-data")
    st["r"].compare_recovery_package(peer_id=PEER, package_path=answer)
    inventory = {item.peer_device_id: item for item in st["r"].get_recovery_inventory().peers}
    fresh = inventory[PEER].last_fresh_comparison
    assert fresh is not None and fresh.freshness == "COMPROVADA" and not fresh.sequence_reuse_risk
    assert inventory["estacao-q"].last_fresh_comparison is None
    assert inventory["estacao-q"].has_active_pairing


def test_tampered_comparison_record_is_ignored_by_inventory(db_session, stations, tmp_path, monkeypatch):
    st = stations
    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    answer = _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta.coopera-data")
    st["r"].compare_recovery_package(peer_id=PEER, package_path=answer)
    row = db_session.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_name == "SyncRecoveryComparison")
    ).one()
    row.details_json = "{não é json"
    db_session.commit()
    inventory = st["r"].get_recovery_inventory()
    assert inventory.unreadable_records == 1
    assert {item.peer_device_id: item for item in inventory.peers}[PEER].last_fresh_comparison is None


def test_ui_offers_request_flow_in_blocked_mode_and_explains_freshness(db_session, stations, tmp_path, monkeypatch):
    from dataclasses import replace

    from PySide6.QtWidgets import QApplication

    from coopera.presentation.views.sync_view import SyncView

    st = stations
    db_session.get(SyncGenerationModel, st["generation"]).status = "RECOVERY_INCOMPLETE"
    db_session.commit()
    app = QApplication.instance() or QApplication([])
    view = SyncView(sync_service=st["r"])
    try:
        view.refresh()
        app.processEvents()
        for button in (view.btn_request_evidence, view.btn_answer_request, view.btn_recovery_inventory):
            assert button.isEnabled() and button.accessibleName()
        assert not view.btn_export_pkg.isEnabled()
    finally:
        view.close()

    st["r"].export_recovery_challenge(peer_id=PEER, output_path=tmp_path / "pedido.coopera-data")
    answer = _respond(st, monkeypatch, tmp_path / "pedido.coopera-data", tmp_path / "resposta.coopera-data")
    comparison = st["r"].compare_recovery_package(peer_id=PEER, package_path=answer)
    assert "Atualidade: comprovada" in SyncView.format_recovery_comparison(comparison)
    stale = SyncView.format_recovery_comparison(replace(comparison, freshness="NAO_SOLICITADA"))
    assert "pode ser antigo" in stale
    inventory_text = SyncView.format_recovery_inventory(st["r"].get_recovery_inventory())
    assert "confirmado em" in inventory_text and "não indica quais" in inventory_text
