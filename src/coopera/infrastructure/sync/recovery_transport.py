# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Troca autenticada de referências de recuperação, sem aplicar eventos."""

import json
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import select

from coopera.application.session_context import SessionContext
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.recovery_evidence import (
    MAX_RECOVERY_EVIDENCE_EVENTS,
    RECOVERY_CHALLENGE_FILENAME,
    RECOVERY_CHALLENGE_KIND,
    RECOVERY_EVIDENCE_FILENAME,
    RECOVERY_EVIDENCE_KIND,
    RecoveryChallengeDTO,
    RecoveryEvidenceDTO,
    parse_recovery_challenge,
    parse_recovery_evidence,
)
from coopera.application.sync.recovery_quarantine import (
    MAX_RECOVERY_EVENTS,
    RECOVERY_EVENTS_FILENAME,
    RECOVERY_EVENTS_KIND,
    RecoveryEventsPackageDTO,
    parse_recovery_events,
)
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import Permission
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncGenerationModel,
    SyncPairingModel,
    SyncPeerModel,
)
from coopera.infrastructure.sync.package_transport import SyncPackageTransport

__all__ = ["MAX_RECOVERY_EVENTS", "MAX_RECOVERY_EVIDENCE_EVENTS", "RecoveryEvidenceTransport"]


class RecoveryEvidenceTransport(SyncPackageTransport):
    """Canal somente diagnóstico; não modifica geração, checkpoints ou registros de negócio.

    A autenticidade vem da chave direcional do pareamento ATIVO na geração atual (também em
    ``RECOVERY_INCOMPLETE``). O conteúdo autenticado ainda é validado estritamente: o par pode
    estar desatualizado, com defeito ou comprometido.
    """

    def _resolve_active_pairing_and_keys(self, *, peer_id, sync_generation_id):
        meta = self.session.get(SyncDatasetMetadataModel, 1)
        generation = self.session.get(SyncGenerationModel, sync_generation_id)
        if (meta is None or meta.current_generation_id != sync_generation_id or generation is None
                or generation.status not in {"ACTIVE", "RECOVERY_INCOMPLETE"}):
            raise SyncCausalError("Geração de recuperação incompatível.")
        peer = self.session.get(SyncPeerModel, peer_id)
        pairing = self.session.scalar(select(SyncPairingModel).where(
            SyncPairingModel.peer_id == peer_id,
            SyncPairingModel.sync_generation_id == sync_generation_id,
            SyncPairingModel.status == "ACTIVE",
        ))
        if peer is None or peer.status == "REVOKED" or pairing is None or not pairing.channel_key_ref:
            raise SyncCausalError("Dispositivo ou pareamento indisponível para recuperação.")
        keys = self.keystore.load_channel_keys(pairing.channel_key_ref)
        if keys is None:
            raise SyncCausalError("Chaves do pareamento indisponíveis para recuperação.")
        return pairing, keys[0], keys[1]

    def export_evidence(self, evidence: RecoveryEvidenceDTO, peer_id: str, output_path: Path) -> Path:
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        if not isinstance(evidence, RecoveryEvidenceDTO):
            raise ValidationError("Evidência de recuperação inválida.")
        if len(evidence.events) > MAX_RECOVERY_EVIDENCE_EVENTS:
            raise ValidationError(
                "Evidência de recuperação inválida: excede o limite de "
                f"{MAX_RECOVERY_EVIDENCE_EVENTS} referências."
            )
        payload = jcs_canonical_bytes(asdict(evidence))
        return self._write_package(output_path=output_path, peer_id=peer_id,
            sync_generation_id=evidence.generation_id, package_kind=RECOVERY_EVIDENCE_KIND,
            payload_filename=RECOVERY_EVIDENCE_FILENAME, payload_bytes=payload)

    def import_evidence(
        self, peer_id: str, package_path: Path, *, package_bytes: bytes | None = None
    ) -> RecoveryEvidenceDTO:
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        payload = self._read_and_verify_package(package_path=package_path, expected_peer_id=peer_id,
            expected_kind=RECOVERY_EVIDENCE_KIND, expected_payload_filename=RECOVERY_EVIDENCE_FILENAME,
            package_bytes=package_bytes)
        try:
            raw = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise ValidationError("Evidência de recuperação inválida: JSON.") from exc
        meta = self.session.get(SyncDatasetMetadataModel, 1)
        if meta is None or not meta.current_generation_id:
            raise SyncCausalError("Geração de recuperação incompatível.")
        return parse_recovery_evidence(
            raw,
            expected_dataset_id=meta.dataset_id,
            expected_generation_id=meta.current_generation_id,
            expected_producer_device_id=peer_id,
            local_device_id=config.sync.device_id,
            max_events=MAX_RECOVERY_EVIDENCE_EVENTS,
        )

    def export_challenge(self, challenge: RecoveryChallengeDTO, output_path: Path) -> Path:
        """Grava o pedido autenticado para o par respondente."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        if not isinstance(challenge, RecoveryChallengeDTO):
            raise ValidationError("Pedido de evidência inválido.")
        return self._write_package(output_path=output_path, peer_id=challenge.responder_device_id,
            sync_generation_id=challenge.generation_id, package_kind=RECOVERY_CHALLENGE_KIND,
            payload_filename=RECOVERY_CHALLENGE_FILENAME, payload_bytes=jcs_canonical_bytes(asdict(challenge)))

    def import_challenge(self, peer_id: str, package_path: Path) -> RecoveryChallengeDTO:
        """Autentica o pedido do par e confirma que ele é dirigido a esta estação e geração."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        payload = self._read_and_verify_package(package_path=package_path, expected_peer_id=peer_id,
            expected_kind=RECOVERY_CHALLENGE_KIND, expected_payload_filename=RECOVERY_CHALLENGE_FILENAME)
        try:
            raw = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise ValidationError("Pedido de evidência inválido: JSON.") from exc
        meta = self.session.get(SyncDatasetMetadataModel, 1)
        if meta is None or not meta.current_generation_id:
            raise SyncCausalError("Geração de recuperação incompatível.")
        return parse_recovery_challenge(
            raw,
            expected_dataset_id=meta.dataset_id,
            expected_generation_id=meta.current_generation_id,
            expected_requester_device_id=peer_id,
            local_device_id=config.sync.device_id,
        )

    def export_events(self, package: RecoveryEventsPackageDTO, peer_id: str, output_path: Path) -> Path:
        """Grava a devolução autenticada dos eventos completos de uma origem."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        if not isinstance(package, RecoveryEventsPackageDTO):
            raise ValidationError("Devolução de eventos inválida.")
        if len(package.events) > MAX_RECOVERY_EVENTS:
            raise ValidationError(
                f"Devolução de eventos inválida: excede o limite de {MAX_RECOVERY_EVENTS} eventos."
            )
        return self._write_package(output_path=output_path, peer_id=peer_id,
            sync_generation_id=package.generation_id, package_kind=RECOVERY_EVENTS_KIND,
            payload_filename=RECOVERY_EVENTS_FILENAME, payload_bytes=jcs_canonical_bytes(package.to_dict()))

    def import_events(
        self, peer_id: str, package_path: Path, *, package_bytes: bytes | None = None
    ) -> RecoveryEventsPackageDTO:
        """Autentica a devolução e valida cada evento; não grava nada no banco."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        payload = self._read_and_verify_package(package_path=package_path, expected_peer_id=peer_id,
            expected_kind=RECOVERY_EVENTS_KIND, expected_payload_filename=RECOVERY_EVENTS_FILENAME,
            package_bytes=package_bytes)
        try:
            raw = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise ValidationError("Devolução de eventos inválida: JSON.") from exc
        meta = self.session.get(SyncDatasetMetadataModel, 1)
        if meta is None or not meta.current_generation_id:
            raise SyncCausalError("Geração de recuperação incompatível.")
        return parse_recovery_events(
            raw,
            expected_dataset_id=meta.dataset_id,
            expected_generation_id=meta.current_generation_id,
            expected_producer_device_id=peer_id,
            local_device_id=config.sync.device_id,
            max_events=MAX_RECOVERY_EVENTS,
        )
