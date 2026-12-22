# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para o ciclo de vida de emparelhamento e porta KeyStore (KEY-01 a KEY-10)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from coopera.application.sync.keystore import (
    FakeSecureChannelKeyStore,
    UnavailableSecureChannelKeyStore,
)
from coopera.application.sync.pairing_service import PairingError, SyncPairingService
from coopera.domain.value_objects import SyncPairingStatus, SyncPeerRole, SyncPeerStatus
from coopera.infrastructure.database.models import (
    SyncGenerationModel,
    SyncPairingModel,
    SyncPeerModel,
)


@pytest.fixture
def fake_keystore() -> FakeSecureChannelKeyStore:
    return FakeSecureChannelKeyStore()


@pytest.fixture
def test_generation_and_peer(db_session):
    """Cria uma geração e um peer pré-requisitos para os testes de pairing."""
    now = datetime.now(UTC)
    gen = SyncGenerationModel(
        generation_id="gen-test-p1",
        dataset_id="dataset-test-01",
        parent_generation_id=None,
        generation_number=1,
        status="ACTIVE",
        baseline_state_hash="sha256_baseline_test",
        activated_at_utc=now,
    )
    db_session.add(gen)

    peer = SyncPeerModel(
        peer_id="peer-spoke-01",
        device_name="Spoke Ribeirinho 01",
        role=SyncPeerRole.SPOKE.value,
        public_identity_key="pk_ed25519_test_spoke",
        status=SyncPeerStatus.REGISTERED.value,
        created_at_utc=now,
        updated_at_utc=now,
    )
    db_session.add(peer)
    db_session.commit()
    return gen, peer


def test_key_01_pairing_starts_as_pending(db_session, fake_keystore, test_generation_and_peer):
    """KEY-01: Emparelhamento inicial é criado em status PENDING sem chaves secretas."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(
        peer_id=peer.peer_id,
        sync_generation_id=gen.generation_id,
        channel_epoch=1,
    )
    assert pairing.status == SyncPairingStatus.PENDING.value
    assert pairing.channel_key_ref is None
    assert pairing.transcript_hash is None


def test_key_02_pending_restart_transitions_to_recovery_required(db_session, fake_keystore, test_generation_and_peer):
    """KEY-02: Política K2: reinício durante status PENDING transiciona para RECOVERY_REQUIRED."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(
        peer_id=peer.peer_id,
        sync_generation_id=gen.generation_id,
    )
    pid = pairing.pairing_id

    # Simula reinício de aplicação/processo
    svc.handle_pending_restart(pid)

    row = db_session.execute(select(SyncPairingModel).where(SyncPairingModel.pairing_id == pid)).scalar_one()
    assert row.status == SyncPairingStatus.RECOVERY_REQUIRED.value


def test_key_03_cancel_pending_deletes_record(db_session, fake_keystore, test_generation_and_peer):
    """KEY-03: Cancelamento explícito enquanto PENDING exclui o registro."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(
        peer_id=peer.peer_id,
        sync_generation_id=gen.generation_id,
    )
    pid = pairing.pairing_id

    svc.cancel_pending_pairing(pid)
    row = db_session.execute(select(SyncPairingModel).where(SyncPairingModel.pairing_id == pid)).scalar_one_or_none()
    assert row is None


def test_key_04_activate_pairing_persists_key_ref_and_keystore(db_session, fake_keystore, test_generation_and_peer):
    """KEY-04: Ativação bem-sucedida armazena segredos no KeyStore e grava channel_key_ref."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(
        peer_id=peer.peer_id,
        sync_generation_id=gen.generation_id,
    )
    pid = pairing.pairing_id

    tx_key = b"A" * 32
    rx_key = b"B" * 32

    key_ref = svc.activate_pairing(
        pairing_id=pid,
        tx_key=tx_key,
        rx_key=rx_key,
        peer_ephemeral_key="eph_pub_peer",
        transcript_json='{"sas": "123456"}',
        transcript_hash="hash_t_123",
        local_transcript_signature="sig_loc_123",
        peer_transcript_signature="sig_rem_123",
        kdf_salt="salt_xyz",
    )

    row = db_session.execute(select(SyncPairingModel).where(SyncPairingModel.pairing_id == pid)).scalar_one()
    assert row.status == SyncPairingStatus.ACTIVE.value
    assert row.channel_key_ref == key_ref
    assert fake_keystore.contains_channel_keys(key_ref)
    assert fake_keystore.load_channel_keys(key_ref) == (tx_key, rx_key)


def test_key_05_activate_non_pending_raises_error(db_session, fake_keystore, test_generation_and_peer):
    """KEY-05: Tentar ativar pairing que não está PENDING falha com erro explícito."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id)
    svc.handle_pending_restart(pairing.pairing_id)  # Virou RECOVERY_REQUIRED

    with pytest.raises(PairingError, match="Apenas emparelhamentos PENDING podem ser ativados"):
        svc.activate_pairing(
            pairing_id=pairing.pairing_id,
            tx_key=b"1" * 32,
            rx_key=b"2" * 32,
            peer_ephemeral_key="e",
            transcript_json="{}",
            transcript_hash="h",
            local_transcript_signature="s1",
            peer_transcript_signature="s2",
            kdf_salt="salt",
        )


def test_key_06_validation_transitions_to_recovery_required_when_key_missing(
    db_session, fake_keystore, test_generation_and_peer
):
    """KEY-06: Validação de pairing ACTIVE cuja chave desapareceu do KeyStore vira RECOVERY_REQUIRED."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id)
    key_ref = svc.activate_pairing(
        pairing_id=pairing.pairing_id,
        tx_key=b"1" * 32,
        rx_key=b"2" * 32,
        peer_ephemeral_key="e",
        transcript_json="{}",
        transcript_hash="h",
        local_transcript_signature="s1",
        peer_transcript_signature="s2",
        kdf_salt="salt",
    )

    assert svc.validate_active_pairing(pairing.pairing_id) is True

    # Simula perda das chaves no KeyStore (ex: redefinição de credenciais do SO)
    fake_keystore.delete_channel_keys(key_ref)

    assert svc.validate_active_pairing(pairing.pairing_id) is False
    row = db_session.execute(select(SyncPairingModel).where(SyncPairingModel.pairing_id == pairing.pairing_id)).scalar_one()
    assert row.status == SyncPairingStatus.RECOVERY_REQUIRED.value


def test_key_07_keystore_cleanup_on_transaction_failure(db_session, fake_keystore, test_generation_and_peer):
    """KEY-07: Falha durante o commit da ativação limpa a chave do KeyStore para evitar órfãos."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id)

    # Força erro de validação/colisão no commit passando valor inválido ou mockando
    with pytest.raises(IntegrityError):
        svc.activate_pairing(
            pairing_id=pairing.pairing_id,
            tx_key=b"1" * 32,
            rx_key=b"2" * 32,
            peer_ephemeral_key="e",
            transcript_json="{}",
            transcript_hash="h",
            local_transcript_signature="s1",
            peer_transcript_signature="s2",
            kdf_salt="salt",
            oob_verification_method="METODO_INVALIDO_CHECK_CONSTRAINT",
        )

    # Chave deve ter sido limpa do KeyStore
    key_ref = f"channel_key_{pairing.sync_generation_id}_{pairing.pairing_id}"
    assert not fake_keystore.contains_channel_keys(key_ref)


def test_key_08_unavailable_keystore_fails_closed():
    """KEY-08: UnavailableSecureChannelKeyStore falha fechado exigindo autorização humana de dependência."""
    unavail = UnavailableSecureChannelKeyStore()
    with pytest.raises(RuntimeError, match=r"(?i)dependency authorization required"):
        unavail.store_channel_keys("ref", b"1", b"2")

    with pytest.raises(RuntimeError, match=r"(?i)dependency authorization required"):
        unavail.load_channel_keys("ref")


def test_key_09_explicit_pending_cancellation_follows_approved_semantics(db_session, fake_keystore, test_generation_and_peer):
    """KEY-09: Cancelamento explícito enquanto PENDING segue semântica aprovada de remoção."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id)
    assert pairing.status == SyncPairingStatus.PENDING.value

    # Cancelamento explícito
    svc.cancel_pending_pairing(pairing.pairing_id)

    # Registro foi excluído
    row = db_session.execute(
        select(SyncPairingModel).where(SyncPairingModel.pairing_id == pairing.pairing_id)
    ).scalar_one_or_none()
    assert row is None


def test_key_10_unexpected_restart_while_pending_becomes_recovery_required(db_session, fake_keystore, test_generation_and_peer):
    """KEY-10: Reinício inesperado enquanto PENDING não deleta a linha; transiciona para RECOVERY_REQUIRED."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id)

    # Dispositivo reinicia: eph key em memória é perdida
    svc.handle_pending_restart(pairing.pairing_id)

    row = db_session.execute(
        select(SyncPairingModel).where(SyncPairingModel.pairing_id == pairing.pairing_id)
    ).scalar_one()
    assert row.status == SyncPairingStatus.RECOVERY_REQUIRED.value


def test_key_11_failure_before_db_commit_does_not_produce_active_state(db_session, fake_keystore, test_generation_and_peer):
    """KEY-11: Falha após gravação no keystore mas antes de commit não deixa banco em ACTIVE."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id)

    with pytest.raises(IntegrityError):
        svc.activate_pairing(
            pairing_id=pairing.pairing_id,
            tx_key=b"1" * 32,
            rx_key=b"2" * 32,
            peer_ephemeral_key="e",
            transcript_json="{}",
            transcript_hash="h",
            local_transcript_signature="s1",
            peer_transcript_signature="s2",
            kdf_salt="salt",
            oob_verification_method="METODO_INVALIDO",
        )

    # No banco, não pode estar ACTIVE
    row = db_session.execute(
        select(SyncPairingModel).where(SyncPairingModel.pairing_id == pairing.pairing_id)
    ).scalar_one()
    assert row.status != SyncPairingStatus.ACTIVE.value
    assert row.status == SyncPairingStatus.PENDING.value


def test_key_12_best_effort_keystore_cleanup_path_exercised(db_session, fake_keystore, test_generation_and_peer):
    """KEY-12: Caminho de limpeza best-effort de chave no KeyStore é estritamente exercitado."""
    gen, peer = test_generation_and_peer
    svc = SyncPairingService(session=db_session, keystore=fake_keystore)

    pairing = svc.create_pending_pairing(peer_id=peer.peer_id, sync_generation_id=gen.generation_id)
    key_ref = f"channel_key_{pairing.sync_generation_id}_{pairing.pairing_id}"

    with pytest.raises(IntegrityError):
        svc.activate_pairing(
            pairing_id=pairing.pairing_id,
            tx_key=b"A" * 32,
            rx_key=b"B" * 32,
            peer_ephemeral_key="e",
            transcript_json="{}",
            transcript_hash="h",
            local_transcript_signature="s1",
            peer_transcript_signature="s2",
            kdf_salt="salt",
            oob_verification_method="METODO_INVALIDO",
        )

    # A chave deve ter sido limpa do KeyStore
    assert not fake_keystore.contains_channel_keys(key_ref)

