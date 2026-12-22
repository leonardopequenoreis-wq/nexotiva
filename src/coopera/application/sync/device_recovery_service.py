# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de verificação e recuperação explícita de identidade de dispositivo (Device ID Recovery)."""

import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.device_identity import DAMAGED, MISSING, identity_file_problem_message
from coopera.domain.exceptions import SyncCausalError, SyncDeviceIdentityError, ValidationError
from coopera.domain.value_objects import AuditAction, Permission, SyncPairingStatus
from coopera.infrastructure.database.models import (
    SyncGenerationModel,
    SyncOriginStateModel,
    SyncPairingModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.atomic_io import safe_create_temp_file


def _is_valid_uuid4(raw: str) -> bool:
    try:
        parsed = uuid.UUID(raw.strip())
        return parsed.version == 4 and str(parsed) == raw.strip().lower()
    except (ValueError, AttributeError):
        return False


def _atomic_write_device_id(device_id_file: Path, value: str) -> None:
    """Publica atomicamente o arquivo device_id com flush, fsync e os.replace."""
    device_id_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = safe_create_temp_file(device_id_file.parent, prefix=".coopera_devid_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(value)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, device_id_file)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class DeviceIdentityStatus:
    """Estado de integridade da identidade local do dispositivo."""

    state: str  # 'OK', 'UNINITIALIZED', 'RECOVERY_REQUIRED'
    device_id: str | None
    has_existing_sync_state: bool
    reason: str


class DeviceRecoveryService:
    """Impede geração silenciosa de novo device_id em nós já pareados e provê recuperação auditada."""

    def __init__(self, session: Session):
        self.session = session

    def _has_existing_sync_state(self) -> bool:
        gen_count = self.session.execute(select(func.count()).select_from(SyncGenerationModel)).scalar_one()
        pair_count = self.session.execute(select(func.count()).select_from(SyncPairingModel)).scalar_one()
        return (gen_count + pair_count) > 0

    def inspect_device_identity(self, device_id_file: Path) -> DeviceIdentityStatus:
        """Inspeciona o arquivo de device_id frente ao estado de gerações/emparelhamentos no banco."""
        # A-N09 (Inc 186): guarda própria; só a sincronização usa a identidade validada.
        SessionContext.require_any_permission(Permission.SYNC_EXECUTE, Permission.SYNC_MANAGE_DEVICE)
        has_sync = self._has_existing_sync_state()

        if not device_id_file.is_file():
            if has_sync:
                return DeviceIdentityStatus(
                    state="RECOVERY_REQUIRED",
                    device_id=None,
                    has_existing_sync_state=True,
                    reason="Arquivo device_id ausente em nó com gerações ou emparelhamentos já registrados.",
                )
            return DeviceIdentityStatus(
                state="UNINITIALIZED",
                device_id=None,
                has_existing_sync_state=False,
                reason="Nó ainda não inicializado.",
            )

        raw = device_id_file.read_text(encoding="utf-8").strip()
        if not _is_valid_uuid4(raw):
            if has_sync:
                return DeviceIdentityStatus(
                    state="RECOVERY_REQUIRED",
                    device_id=None,
                    has_existing_sync_state=True,
                    reason="Arquivo device_id corrompido em nó já pareado/ativado.",
                )
            return DeviceIdentityStatus(
                state="UNINITIALIZED",
                device_id=None,
                has_existing_sync_state=False,
                reason="Arquivo device_id inválido em nó sem estado de sincronização.",
            )

        return DeviceIdentityStatus(
            state="OK",
            device_id=raw,
            has_existing_sync_state=has_sync,
            reason="Identidade local íntegra.",
        )

    def resolve_validated_device_id(self, device_id_file: Path | None = None) -> str:
        """Resolve a identidade local validando o estado do banco antes de permitir sincronização."""
        # A-N09 (Inc 186): guarda própria; só a sincronização usa a identidade validada.
        SessionContext.require_any_permission(Permission.SYNC_EXECUTE, Permission.SYNC_MANAGE_DEVICE)
        env_id = os.environ.get("COOPERA_DEVICE_ID")
        if env_id and env_id.strip():
            return env_id.strip()
        target_file = device_id_file or (config.data_dir / "device_id")
        return self.require_valid_device_id(target_file)

    def require_valid_device_id(self, device_id_file: Path) -> str:
        """Gate fail-closed: bloqueia operação se device_id foi perdido/corrompido após pareamento."""
        # A-N09 (Inc 186): guarda própria; só a sincronização usa a identidade validada.
        SessionContext.require_any_permission(Permission.SYNC_EXECUTE, Permission.SYNC_MANAGE_DEVICE)
        status = self.inspect_device_identity(device_id_file)
        if status.state == "RECOVERY_REQUIRED":
            problem = DAMAGED if device_id_file.is_file() else MISSING
            raise SyncDeviceIdentityError(identity_file_problem_message(problem))
        if status.state == "OK" and status.device_id:
            return status.device_id
        # Nó virgem sem estado de sync: inicialização segura e atômica permitida
        new_id = str(uuid.uuid4())
        _atomic_write_device_id(device_id_file, new_id)
        return new_id

    def recover_existing_device_id(self, device_id_file: Path, expected_device_id: str) -> str:
        """Restaura um device_id existente comprovadamente registrado no histórico local."""
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        clean_id = expected_device_id.strip().lower()
        if not _is_valid_uuid4(clean_id):
            raise ValidationError(f"expected_device_id inválido (deve ser UUID v4): {expected_device_id!r}")

        in_counters = self.session.execute(
            select(func.count())
            .select_from(SyncSequenceCounterModel)
            .where(SyncSequenceCounterModel.origin_device_id == clean_id)
        ).scalar_one()
        in_origins = self.session.execute(
            select(func.count())
            .select_from(SyncOriginStateModel)
            .where(SyncOriginStateModel.origin_device_id == clean_id)
        ).scalar_one()
        if (in_counters + in_origins) == 0:
            raise SyncCausalError(
                f"Device ID '{clean_id}' não encontrado no histórico local (sync_sequence_counters / sync_origin_state)."
            )

        previous_content = device_id_file.read_text(encoding="utf-8") if device_id_file.is_file() else None
        AuditRepository(self.session).log(
            entity_name="DeviceIdentity",
            entity_id=clean_id,
            action=AuditAction.UPDATE,
            details={"recovery_mode": "RESTORED_EXISTING_ID"},
            session=self.session,
        )
        self.session.flush()

        file_published = False
        try:
            _atomic_write_device_id(device_id_file, clean_id)
            file_published = True
            self.session.commit()
        except Exception:
            self.session.rollback()
            if file_published:
                try:
                    if previous_content is not None:
                        _atomic_write_device_id(device_id_file, previous_content)
                    else:
                        device_id_file.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        return clean_id

    def reset_and_revoke_for_re_pairing(self, device_id_file: Path, *, reason: str) -> str:
        """Fluxo explícito de reemissão de identidade: revoga pairings ativos/pendentes e audita."""
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        if not reason or not reason.strip():
            raise ValidationError("Motivo explícito obrigatório para reemissão de identidade (repareamento).")

        now = datetime.now(UTC)
        pairings = self.session.execute(
            select(SyncPairingModel).where(
                SyncPairingModel.status.in_(
                    [
                        SyncPairingStatus.ACTIVE.value,
                        SyncPairingStatus.PENDING.value,
                        SyncPairingStatus.RECOVERY_REQUIRED.value,
                    ]
                )
            )
        ).scalars().all()

        revoked_ids: list[str] = []
        for p in pairings:
            p.status = SyncPairingStatus.REVOKED.value
            p.closed_at_utc = now
            revoked_ids.append(p.pairing_id)

        new_id = str(uuid.uuid4())
        previous_content = device_id_file.read_text(encoding="utf-8") if device_id_file.is_file() else None
        AuditRepository(self.session).log(
            entity_name="DeviceIdentity",
            entity_id=new_id,
            action=AuditAction.UPDATE,
            details={
                "recovery_mode": "RESET_AND_REVOKE_FOR_REPAIRING",
                "reason": reason.strip(),
                "revoked_pairing_ids": revoked_ids,
            },
            session=self.session,
        )
        self.session.flush()

        file_published = False
        try:
            _atomic_write_device_id(device_id_file, new_id)
            file_published = True
            self.session.commit()
        except Exception:
            self.session.rollback()
            if file_published:
                try:
                    if previous_content is not None:
                        _atomic_write_device_id(device_id_file, previous_content)
                    else:
                        device_id_file.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        return new_id
