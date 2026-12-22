# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Fase 9.4: Transporte .coopera-data (HMAC/ZIP) e Device ID Recovery."""

import uuid
import zipfile
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.device_recovery_service import DeviceRecoveryService
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.pairing_service import SyncPairingService
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import (
    SyncOperation,
    SyncPairingStatus,
    SyncPeerRole,
    SyncPeerStatus,
)
from coopera.infrastructure.database.models import AuditLogModel, SyncPairingModel, SyncPeerModel
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository
from coopera.infrastructure.sync.package_transport import SyncPackageTransport


def _setup_paired_channel(db_session, gen_id: str, peer_id: str, keystore: FakeSecureChannelKeyStore, tx_key: bytes, rx_key: bytes):
    now = datetime.now(UTC)
    db_session.add(
        SyncPeerModel(
            peer_id=peer_id,
            device_name=f"Peer {peer_id}",
            role=SyncPeerRole.SPOKE.value,
            public_identity_key="pub-" + peer_id,
            status=SyncPeerStatus.PAIRED.value,
            paired_at_utc=now,
            created_at_utc=now,
            updated_at_utc=now,
        )
    )
    db_session.commit()

    psvc = SyncPairingService(db_session, keystore)
    pairing = psvc.create_pending_pairing(peer_id=peer_id, sync_generation_id=gen_id, channel_epoch=1)
    psvc.activate_pairing(
        pairing_id=pairing.pairing_id,
        tx_key=tx_key,
        rx_key=rx_key,
        peer_ephemeral_key="eph-pub-1",
        transcript_json='{"t":1}',
        transcript_hash="a" * 64,
        local_transcript_signature="sig-l",
        peer_transcript_signature="sig-r",
        kdf_salt="salt-1",
    )
    return pairing


def test_coopera_data_package_roundtrip_and_tamper_rejection(db_session, tmp_path):
    """Exporta e importa .coopera-data (batch e ACK) autenticados via HMAC-SHA256 e recusa adulteração."""
    local_dev = str(uuid.uuid4())
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=local_dev)
    peer_id = "peer-transport-01"

    # Par de chaves simétricas direcionais (emissor usa tx_key, receptor usa rx_key == tx_key do emissor)
    key_a_to_b = b"K" * 32
    key_b_to_a = b"M" * 32
    ks_sender = FakeSecureChannelKeyStore()
    ks_receiver = FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, gen_id, peer_id, ks_sender, tx_key=key_a_to_b, rx_key=key_b_to_a)
    # Receptor tem as mesmas chaves com direções invertidas (rx = key_a_to_b, tx = key_b_to_a)
    ks_receiver.store_channel_keys(pairing.channel_key_ref, tx_key=key_b_to_a, rx_key=key_a_to_b)

    repo = SyncEventRepository(db_session)
    mid = str(uuid.uuid4())
    repo.record_event(
        entity_type="Member",
        entity_id=mid,
        operation=SyncOperation.CREATE,
        base_version=0,
        new_version=1,
        raw_payload={"id": mid, "name": "Dona Socorro", "is_active": True},
        source_device_id=local_dev,
        sync_generation_id=gen_id,
    )
    db_session.commit()

    batch = SyncBatchExportService(db_session).export_batch_for_peer(
        peer_id=peer_id, origin_device_id=local_dev, sender_device_id=local_dev
    )

    pkg_path = tmp_path / "sync_lote_01.coopera-data"
    sender_transport = SyncPackageTransport(db_session, ks_sender)
    sender_transport.export_batch_package(batch=batch, peer_id=peer_id, output_path=pkg_path)
    assert pkg_path.is_file()

    # Importação autenticada pelo receptor
    receiver_transport = SyncPackageTransport(db_session, ks_receiver)
    imported_batch = receiver_transport.import_batch_package(package_path=pkg_path, peer_id=peer_id)
    assert imported_batch == batch

    # Gera ACK e valida roundtrip de pacote ACK
    ack = SyncInboxService(db_session).ingest_batch(imported_batch, responder_device_id=peer_id)
    ack_path = tmp_path / "sync_ack_01.coopera-data"
    receiver_transport.export_ack_package(ack=ack, peer_id=peer_id, output_path=ack_path)
    imported_ack = sender_transport.import_ack_package(package_path=ack_path, peer_id=peer_id)
    assert imported_ack == ack

    # Adulteração de 1 byte no batch.json dentro do ZIP deve falhar na verificação HMAC
    tampered_path = tmp_path / "tampered.coopera-data"
    with zipfile.ZipFile(pkg_path, "r") as zin, zipfile.ZipFile(tampered_path, "w") as zout:
        zout.writestr("manifest.json", zin.read("manifest.json"))
        zout.writestr("batch.json", zin.read("batch.json") + b" ")

    with pytest.raises(SyncCausalError, match="HMAC-SHA256 falhou"):
        receiver_transport.import_batch_package(package_path=tampered_path, peer_id=peer_id)

    # Zip Slip no pacote deve ser bloqueado
    zipslip_path = tmp_path / "zipslip.coopera-data"
    with zipfile.ZipFile(zipslip_path, "w") as zout:
        zout.writestr("../evil.txt", b"boom")

    with pytest.raises(ValidationError, match="Entrada ZIP"):
        receiver_transport.import_batch_package(package_path=zipslip_path, peer_id=peer_id)


@pytest.mark.parametrize("manifest", [b"null", b"[]", b"{", b"[" * 1200 + b"]" * 1200])
def test_transport_rejects_invalid_manifest_types_and_depth(db_session, tmp_path, manifest):
    package = tmp_path / "fixture.coopera-data"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", manifest)
        archive.writestr("batch.json", "{}")
    transport = SyncPackageTransport(db_session, FakeSecureChannelKeyStore())
    with pytest.raises(ValidationError, match="Manifesto"):
        transport.import_batch_package(package_path=package, peer_id="fixture")


def test_device_id_recovery_blocks_silent_regeneration_and_supports_restore_or_reset(db_session, tmp_path):
    """Perda de device_id após ativação/pareamento bloqueia regeneração silenciosa e permite recuperação auditada."""
    local_dev = str(uuid.uuid4())
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=local_dev)
    ks = FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, gen_id, "peer-rec-1", ks, tx_key=b"A" * 32, rx_key=b"B" * 32)

    dev_file = tmp_path / "device_id"
    recovery = DeviceRecoveryService(db_session)

    # 1. Arquivo ausente em nó já ativado/pareado -> RECOVERY_REQUIRED fail-closed
    status = recovery.inspect_device_identity(dev_file)
    assert status.state == "RECOVERY_REQUIRED"
    with pytest.raises(SyncCausalError, match="DEVICE_ID_RECOVERY_REQUIRED"):
        recovery.require_valid_device_id(dev_file)

    # 2. Tentativa de restaurar UUID desconhecido é rejeitada
    with pytest.raises(SyncCausalError, match="não encontrado no histórico local"):
        recovery.recover_existing_device_id(dev_file, str(uuid.uuid4()))

    # 3. Restauração do UUID legítimo registrado no histórico local -> sucesso + auditoria
    restored = recovery.recover_existing_device_id(dev_file, local_dev)
    assert restored == local_dev
    assert recovery.require_valid_device_id(dev_file) == local_dev

    # 4. Fluxo explícito de reset para repareamento -> revoga pairing ativo e gera novo UUID v4
    new_dev = recovery.reset_and_revoke_for_re_pairing(dev_file, reason="Troca física de HD da cooperativa")
    assert new_dev != local_dev
    assert dev_file.read_text(encoding="utf-8").strip() == new_dev

    reloaded_pairing = db_session.execute(
        select(SyncPairingModel).where(SyncPairingModel.pairing_id == pairing.pairing_id)
    ).scalar_one()
    assert reloaded_pairing.status == SyncPairingStatus.REVOKED.value

    audits = db_session.execute(
        select(AuditLogModel).where(AuditLogModel.entity_name == "DeviceIdentity")
    ).scalars().all()
    assert len(audits) == 2
