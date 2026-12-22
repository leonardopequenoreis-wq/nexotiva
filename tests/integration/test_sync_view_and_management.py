# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da fachada SyncManagementService e da tela headless SyncView."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy.exc import OperationalError

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.contracts import (
    SyncBatchV1,
    SyncEventV1,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import SyncManagementService
from coopera.application.sync.pairing_service import SyncPairingService
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.reconciliation_service import (
    ReconciliationSummary,
    SyncReconciliationService,
)
from coopera.config import config
from coopera.domain.value_objects import (
    SyncOperation,
    SyncPeerRole,
    SyncPeerStatus,
    SyncResolutionStrategy,
    UserRole,
)
from coopera.infrastructure.database.models import MemberModel, SyncPeerModel
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository
from coopera.presentation.components.sidebar import Sidebar
from coopera.presentation.views.sync_view import SyncView


def _ensure_qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_member_event(
    *,
    gen_id: str,
    origin: str,
    seq: int,
    member_id: str,
    name: str,
    operation: SyncOperation,
    base_version: int,
    new_version: int,
    base_state_hash: str | None,
) -> SyncEventV1:
    now = datetime.now(UTC)
    payload = project_sync_payload(
        "Member",
        {
            "id": member_id,
            "name": name,
            "internal_code": None,
            "cpf": None,
            "phone": None,
            "address": None,
            "community": "Comunidade Norte",
            "admission_date": None,
            "is_active": True,
            "notes": None,
            "version": new_version,
            "deleted_at": None,
            "created_at": now,
            "updated_at": now,
        },
    )
    new_hash = hashlib.sha256(jcs_canonical_bytes(payload)).hexdigest()
    ev_id = str(uuid.uuid4())
    fp = compute_event_fingerprint_v1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=seq,
        entity_type="Member",
        entity_id=member_id,
        operation=operation,
        base_version=base_version,
        new_version=new_version,
        base_state_hash=base_state_hash,
        new_state_hash=new_hash,
        payload=payload,
        created_at_utc=now,
    )
    return SyncEventV1(
        event_id=ev_id,
        protocol_version=1,
        sync_generation_id=gen_id,
        origin_device_id=origin,
        sequence=seq,
        entity_type="Member",
        entity_id=member_id,
        operation=operation,
        base_version=base_version,
        new_version=new_version,
        base_state_hash=base_state_hash,
        new_state_hash=new_hash,
        payload=payload,
        event_fingerprint=fp,
        created_at_utc=now,
    )


def _ingest(db_session, gen_id: str, origin: str, events: list[SyncEventV1]):
    batch = SyncBatchV1(
        protocol_version=1,
        schema_version=config.sync.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id=origin,
        origin_device_id=origin,
        created_at_utc=datetime.now(UTC),
        first_sequence=events[0].sequence,
        last_sequence=events[-1].sequence,
        events_count=len(events),
        events=tuple(events),
    )
    return SyncInboxService(db_session).ingest_batch(batch)


def test_sync_management_service_package_roundtrip(db_session, tmp_path, monkeypatch):
    """SyncManagementService exporta e importa pacote .coopera-data autenticado e aplica ACK."""
    ks_sender = FakeSecureChannelKeyStore()
    ks_receiver = FakeSecureChannelKeyStore()
    svc_sender = SyncManagementService(session=db_session, keystore=ks_sender)

    gen_id = svc_sender.activate_local_generation()
    overview = svc_sender.get_overview()
    assert overview.active_generation_id == gen_id

    peer_id = "peer-ui-01"
    now = datetime.now(UTC)
    db_session.add(
        SyncPeerModel(
            peer_id=peer_id,
            device_name="Tablet Campo 01",
            role=SyncPeerRole.SPOKE.value,
            public_identity_key="pub-ui-01",
            status=SyncPeerStatus.REGISTERED.value,
            created_at_utc=now,
            updated_at_utc=now,
        )
    )
    db_session.commit()

    _ensure_qapp()
    view = SyncView(svc_sender)
    view.refresh()
    assert "Sem pareamento ativo" in view.combo_peers.currentText()
    assert not view.btn_export_pkg.isEnabled()

    psvc = SyncPairingService(db_session, ks_sender)
    pairing = psvc.create_pending_pairing(peer_id=peer_id, sync_generation_id=gen_id, channel_epoch=1)
    psvc.activate_pairing(
        pairing_id=pairing.pairing_id,
        tx_key=b"T" * 32,
        rx_key=b"R" * 32,
        peer_ephemeral_key="eph-ui-1",
        transcript_json='{"ok":1}',
        transcript_hash="b" * 64,
        local_transcript_signature="sig-l",
        peer_transcript_signature="sig-r",
        kdf_salt="salt-ui",
    )
    view.refresh()
    assert "Pareamento ativo" in view.combo_peers.currentText()
    assert view.btn_export_pkg.isEnabled()
    ks_receiver.store_channel_keys(pairing.channel_key_ref, tx_key=b"R" * 32, rx_key=b"T" * 32)

    mid = str(uuid.uuid4())
    SyncEventRepository(db_session).record_event(
        entity_type="Member",
        entity_id=mid,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        raw_payload={"id": mid, "name": "Cooperado UI", "is_active": True},
        sync_generation_id=gen_id,
    )
    db_session.commit()

    pkg = tmp_path / "lote_ui.coopera-data"
    exp_res = svc_sender.export_peer_package(peer_id=peer_id, output_path=pkg)
    assert exp_res.events_count == 1
    assert pkg.is_file()

    # Tentar importar um lote cujo sender_device_id diverge do peer autenticado deve falhar (F-05)
    from coopera.domain.exceptions import SyncCausalError
    from coopera.infrastructure.sync.package_transport import SyncPackageTransport

    svc_receiver = SyncManagementService(session=db_session, keystore=ks_receiver)
    with pytest.raises(SyncCausalError, match="sender_device_id"):
        svc_receiver.import_peer_package(peer_id=peer_id, package_path=pkg)

    # Pacote autêntico originado e assinado pelo peer remoto 'peer-ui-01'
    remote_mid = str(uuid.uuid4())
    remote_ev = _make_member_event(
        gen_id=gen_id,
        origin=peer_id,
        seq=1,
        member_id=remote_mid,
        name="Cooperado Remoto UI",
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
    )
    remote_batch = SyncBatchV1(
        protocol_version=1,
        schema_version=config.schema_version,
        app_version=config.version,
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        sender_device_id=peer_id,
        origin_device_id=peer_id,
        created_at_utc=now,
        first_sequence=1,
        last_sequence=1,
        events_count=1,
        events=(remote_ev,),
    )
    remote_pkg = tmp_path / "lote_remoto_ui.coopera-data"
    SyncPackageTransport(db_session, ks_sender).export_batch_package(
        batch=remote_batch,
        peer_id=peer_id,
        output_path=remote_pkg,
    )

    ack_pkg = tmp_path / "ack_ui.coopera-data"
    def busy_after_commit(*args, **kwargs):
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise OperationalError("SELECT", (), error)

    with monkeypatch.context() as patch:
        patch.setattr(SyncReconciliationService, "reconcile_pending_origins", busy_after_commit)
        imp_res = svc_receiver.import_peer_package(peer_id=peer_id, package_path=remote_pkg, ack_output_path=ack_pkg)
    assert imp_res.pending_origins_deferred
    assert imp_res.events_count == 1
    assert imp_res.applied_count == 1
    assert ack_pkg.is_file()

    # ACK autêntico emitido pelo peer remoto confirmando o lote local exportado por svc_sender
    from coopera.application.sync.contracts import SyncAckV1

    sender_ack = SyncAckV1(
        protocol_version=1,
        ack_id=str(uuid.uuid4()),
        batch_id=str(uuid.uuid4()),
        sync_generation_id=gen_id,
        responder_device_id=peer_id,
        origin_device_id=config.sync.device_id,
        acknowledged_custody_sequence=1,
        applied_contiguous_sequence=1,
        highest_seen_sequence=1,
        created_at_utc=now,
    )
    sender_ack_pkg = tmp_path / "ack_from_peer_ui.coopera-data"
    SyncPackageTransport(db_session, ks_receiver).export_ack_package(
        ack=sender_ack,
        peer_id=peer_id,
        output_path=sender_ack_pkg,
    )

    ack_res = svc_sender.import_ack_package(peer_id=peer_id, package_path=sender_ack_pkg)
    assert ack_res.events_count == 1

    peers = svc_sender.list_peers()
    assert len(peers) == 1
    assert peers[0].last_sent_sequence == 1
    assert peers[0].last_acknowledged_custody_sequence == 1


def test_sync_view_headless_displays_and_resolves_conflict_and_sidebar_rbac(db_session):
    """SyncView exibe conflito OPEN, compara JSON local vs remoto, resolve via UI e Sidebar aplica RBAC."""
    _ensure_qapp()
    svc = SyncManagementService(session=db_session, keystore=FakeSecureChannelKeyStore())
    gen_id = svc.activate_local_generation()

    member_id = str(uuid.uuid4())
    ev_c = _make_member_event(
        gen_id=gen_id,
        origin="spoke-1",
        seq=1,
        member_id=member_id,
        name="Nome Inicial",
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        base_state_hash=None,
    )
    ev_a = _make_member_event(
        gen_id=gen_id,
        origin="spoke-1",
        seq=2,
        member_id=member_id,
        name="Nome Local A",
        operation=SyncOperation.UPDATE,
        base_version=1,
        new_version=2,
        base_state_hash=ev_c.new_state_hash,
    )
    ev_b = _make_member_event(
        gen_id=gen_id,
        origin="spoke-2",
        seq=1,
        member_id=member_id,
        name="Nome Remoto B",
        operation=SyncOperation.UPDATE,
        base_version=1,
        new_version=2,
        base_state_hash=ev_c.new_state_hash,
    )
    _ingest(db_session, gen_id, "spoke-1", [ev_c, ev_a])
    recon = SyncReconciliationService(db_session)
    assert recon.reconcile_origin_stream("spoke-1").applied_count == 2
    _ingest(db_session, gen_id, "spoke-2", [ev_b])
    assert recon.reconcile_origin_stream("spoke-2").conflict_count == 1

    view = SyncView(svc)
    view.refresh()

    assert view.table_conflicts.rowCount() == 1
    assert "Conflitos em aberto: 1" in view.lbl_conflicts.text()
    assert view.table_conflicts.item(0, 0).text() == "Cooperado"
    assert view.table_conflicts.item(0, 1).toolTip() == member_id

    view.table_conflicts.selectRow(0)
    assert "Nome Local A" in view.txt_local_payload.toPlainText()
    assert "Nome Remoto B" in view.txt_remote_payload.toPlainText()
    assert view.btn_keep_local.isEnabled() is True
    assert view.btn_keep_remote.isEnabled() is True

    view.refresh()
    assert not view.btn_keep_local.isEnabled()
    assert not view.btn_keep_remote.isEnabled()
    assert not view.resolve_selected_conflict(SyncResolutionStrategy.KEEP_REMOTE, confirm=False)

    view.table_conflicts.selectRow(0)
    resolved = view.resolve_selected_conflict(SyncResolutionStrategy.KEEP_REMOTE, confirm=False)
    assert resolved is True
    assert view.table_conflicts.rowCount() == 0
    assert "Conflitos em aberto: 0" in view.lbl_conflicts.text()
    assert db_session.get(MemberModel, member_id).name == "Nome Remoto B"

    # Valida visibilidade RBAC na Sidebar
    sidebar = Sidebar()
    prev_user = SessionContext.get_current_user()
    try:
        consulta = UserDTO(id="u-c", username="consulta", full_name="Consulta", role=UserRole.CONSULTA)
        SessionContext.set_current_user(consulta)
        sidebar.apply_user_session(consulta)
        assert sidebar.buttons["sync"].isHidden() is True

        gestor = UserDTO(id="u-g", username="gestor", full_name="Gestor", role=UserRole.GESTOR)
        SessionContext.set_current_user(gestor)
        sidebar.apply_user_session(gestor)
        assert sidebar.buttons["sync"].isHidden() is False
    finally:
        SessionContext.set_current_user(prev_user)


def test_sqlite_busy_on_later_discovery_keeps_completed_summaries(db_session, monkeypatch):
    recon = SyncReconciliationService(db_session)
    monkeypatch.setattr(recon, "_require_active_generation_id", lambda: "generation")
    discovered = Mock()
    discovered.scalars.return_value.all.return_value = ["remote"]
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    monkeypatch.setattr(db_session, "execute", Mock(side_effect=[discovered, OperationalError("SELECT", (), error)]))
    applied = ReconciliationSummary("remote", applied_count=1, conflict_count=0, last_applied_contiguous_sequence=1)
    monkeypatch.setattr(recon, "reconcile_origin_stream", lambda _origin: applied)

    summaries = recon.reconcile_pending_origins()

    assert len(summaries) == 2
    assert summaries[0] == applied
    assert not summaries[1].resumed
