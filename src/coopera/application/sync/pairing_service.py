# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de gerenciamento do ciclo de vida de emparelhamento criptográfico."""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.application.sync.keystore import SecureChannelKeyStoreProtocol
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    OOBVerificationMethod,
    Permission,
    SyncPairingStatus,
)
from coopera.infrastructure.database.models import SyncPairingModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository


class PairingError(ValidationError):
    """Erro em operações do ciclo de vida de emparelhamento."""


class SyncPairingService:
    """Gerencia a persistência atômica e verificação de chaves do emparelhamento."""

    def __init__(self, session: Session, keystore: SecureChannelKeyStoreProtocol):
        self.session = session
        self.keystore = keystore

    def create_pending_pairing(
        self,
        peer_id: str,
        sync_generation_id: str,
        channel_epoch: int = 1,
        pairing_id: str | None = None,
        peer_ephemeral_key: str | None = None,
    ) -> SyncPairingModel:
        """Cria um registro inicial em status PENDING (campos de evidência parciais)."""
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        pid = pairing_id or str(uuid.uuid4())
        now = datetime.now(UTC)

        pairing = SyncPairingModel(
            pairing_id=pid,
            peer_id=peer_id,
            sync_generation_id=sync_generation_id,
            channel_epoch=channel_epoch,
            status=SyncPairingStatus.PENDING.value,
            peer_ephemeral_key=peer_ephemeral_key,
            transcript_json=None,
            transcript_hash=None,
            local_transcript_signature=None,
            peer_transcript_signature=None,
            kdf_salt=None,
            kdf_version=1,
            oob_verification_method=None,
            oob_verified_at_utc=None,
            established_at_utc=None,
            closed_at_utc=None,
            channel_key_ref=None,
            created_at_utc=now,
        )
        self.session.add(pairing)
        self._audit_pairing_transition(
            pid,
            "pairing_pending_created",
            {"peer_id": peer_id, "sync_generation_id": sync_generation_id, "channel_epoch": channel_epoch},
        )
        self.session.commit()
        return pairing

    def _audit_pairing_transition(self, pairing_id: str, event: str, details: dict[str, Any]) -> None:
        operator = SessionContext.get_current_username() if SessionContext.is_authenticated() else "SYSTEM"
        user_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None
        AuditRepository(self.session).log(
            action=AuditAction.UPDATE,
            entity_name="SyncPairing",
            entity_id=pairing_id,
            user=operator,
            user_id=user_id,
            details={"event": event, **details},
            session=self.session,
        )

    def handle_pending_restart(self, pairing_id: str) -> None:
        """Política K2: se o processo reiniciar durante PENDING, marca RECOVERY_REQUIRED.

        Evita que um emparelhamento incompleto sem chave privada seja reusado.
        """
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        stmt = (
            update(SyncPairingModel)
            .where(
                SyncPairingModel.pairing_id == pairing_id,
                SyncPairingModel.status == SyncPairingStatus.PENDING.value,
            )
            .values(status=SyncPairingStatus.RECOVERY_REQUIRED.value)
        )
        result = self.session.execute(stmt)
        if getattr(result, "rowcount", 0):
            self._audit_pairing_transition(
                pairing_id,
                "pairing_pending_restart_recovery_required",
                {"new_status": SyncPairingStatus.RECOVERY_REQUIRED.value},
            )
        self.session.commit()

    def cancel_pending_pairing(self, pairing_id: str) -> None:
        """Cancelamento explícito pelo usuário enquanto ainda PENDING exclui o registro."""
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        stmt = delete(SyncPairingModel).where(
            SyncPairingModel.pairing_id == pairing_id,
            SyncPairingModel.status == SyncPairingStatus.PENDING.value,
        )
        result = self.session.execute(stmt)
        if getattr(result, "rowcount", 0):
            self._audit_pairing_transition(pairing_id, "pairing_pending_cancelled", {})
        self.session.commit()

    def activate_pairing(
        self,
        pairing_id: str,
        tx_key: bytes,
        rx_key: bytes,
        peer_ephemeral_key: str,
        transcript_json: str,
        transcript_hash: str,
        local_transcript_signature: str,
        peer_transcript_signature: str,
        kdf_salt: str,
        oob_verification_method: str = OOBVerificationMethod.QR_PLUS_SAS.value,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        """Transiciona para ACTIVE persistindo a chave no Keystore e a referência opaca no BD."""
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        if not isinstance(tx_key, bytes) or len(tx_key) < 16 or not isinstance(rx_key, bytes) or len(rx_key) < 16:
            raise PairingError("Chaves de canal tx_key e rx_key devem ter ao menos 16 bytes.")
        for field_name, field_val in (
            ("peer_ephemeral_key", peer_ephemeral_key),
            ("transcript_json", transcript_json),
            ("transcript_hash", transcript_hash),
            ("local_transcript_signature", local_transcript_signature),
            ("peer_transcript_signature", peer_transcript_signature),
            ("kdf_salt", kdf_salt),
            ("oob_verification_method", oob_verification_method),
        ):
            if not isinstance(field_val, str) or not field_val.strip():
                raise PairingError(f"Evidência criptográfica obrigatória ausente ou vazia: {field_name}.")
        try:
            parsed_transcript = json.loads(transcript_json)
            if not isinstance(parsed_transcript, dict):
                raise ValueError("transcript_json deve ser um objeto JSON.")
        except Exception as exc:
            raise PairingError(f"transcript_json inválido: {exc}") from exc

        pairing = self.session.execute(
            select(SyncPairingModel).where(SyncPairingModel.pairing_id == pairing_id)
        ).scalar_one_or_none()

        if not pairing:
            raise PairingError(f"Emparelhamento {pairing_id} não encontrado.")
        if pairing.status != SyncPairingStatus.PENDING.value:
            raise PairingError(f"Apenas emparelhamentos PENDING podem ser ativados (atual: {pairing.status}).")

        key_ref = f"channel_key_{pairing.sync_generation_id}_{pairing_id}"
        now = datetime.now(UTC)

        # 1. Armazenar segredos no KeyStore do SO
        self.keystore.store_channel_keys(key_ref, tx_key, rx_key, metadata=metadata)

        try:
            # 2. Atualizar linha no banco com evidências completas
            pairing.status = SyncPairingStatus.ACTIVE.value
            pairing.peer_ephemeral_key = peer_ephemeral_key
            pairing.transcript_json = transcript_json
            pairing.transcript_hash = transcript_hash
            pairing.local_transcript_signature = local_transcript_signature
            pairing.peer_transcript_signature = peer_transcript_signature
            pairing.kdf_salt = kdf_salt
            pairing.oob_verification_method = oob_verification_method
            pairing.oob_verified_at_utc = now
            pairing.established_at_utc = now
            pairing.channel_key_ref = key_ref

            self._audit_pairing_transition(
                pairing_id,
                "pairing_activated",
                {
                    "peer_id": pairing.peer_id,
                    "sync_generation_id": pairing.sync_generation_id,
                    "new_status": SyncPairingStatus.ACTIVE.value,
                },
            )
            self.session.commit()
            return key_ref
        except Exception:
            self.session.rollback()
            # Best-effort cleanup de chave órfã se falhar o commit
            self.keystore.delete_channel_keys(key_ref)
            raise

    def validate_active_pairing(self, pairing_id: str) -> bool:
        """Valida que uma pairing ACTIVE possui chave válida no KeyStore.

        Se a chave estiver ausente, transiciona imediatamente para RECOVERY_REQUIRED.
        """
        SessionContext.require_any_permission(
            Permission.SYNC_EXECUTE,
            Permission.SYNC_MANAGE_DEVICE,
            Permission.SYNC_RESOLVE_CONFLICT,
        )
        pairing = self.session.execute(
            select(SyncPairingModel).where(SyncPairingModel.pairing_id == pairing_id)
        ).scalar_one_or_none()

        if not pairing:
            return False
        if pairing.status != SyncPairingStatus.ACTIVE.value:
            return False

        if not pairing.channel_key_ref or not self.keystore.contains_channel_keys(pairing.channel_key_ref):
            # Transiciona atomicamente para RECOVERY_REQUIRED
            pairing.status = SyncPairingStatus.RECOVERY_REQUIRED.value
            self._audit_pairing_transition(
                pairing_id,
                "pairing_missing_key_recovery_required",
                {
                    "peer_id": pairing.peer_id,
                    "new_status": SyncPairingStatus.RECOVERY_REQUIRED.value,
                },
            )
            self.session.commit()
            return False

        return True
