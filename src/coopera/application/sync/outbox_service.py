# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para empacotamento e exportação de eventos de sincronização (Outbox)."""

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from coopera.application.export_service import validate_safe_export_path
from coopera.application.session_context import SessionContext
from coopera.application.sync.contracts import SyncBatch
from coopera.config import config
from coopera.domain.value_objects import Permission
from coopera.infrastructure.sync.generation_guard import require_operational_generation
from coopera.utils.atomic_io import safe_create_temp_file
from coopera.utils.serialization import CooperaJsonSerializer

if TYPE_CHECKING:
    from coopera.infrastructure.repositories.sync_repo import SyncEventRepository


class SyncOutboxService:
    """Gerencia a extração, montagem em lote e exportação de eventos da outbox."""

    def __init__(self, sync_repo: "SyncEventRepository | None" = None):
        if sync_repo is None:
            from coopera.infrastructure.repositories.sync_repo import SyncEventRepository

            self.sync_repo = SyncEventRepository()
        else:
            self.sync_repo = sync_repo

    def _is_v09_active(self) -> bool:
        """Verifica se existe geração v0.9 ativa no dataset."""
        return require_operational_generation(self.sync_repo.session) is not None

    def generate_export_batch(
        self,
        since_sequence: int = 0,
        limit: int = 500,
        source_device_id: str | None = None,
    ) -> SyncBatch:
        """Gera um lote imutável de eventos a partir da sequência especificada."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        if self._is_v09_active():
            from coopera.domain.exceptions import LegacySyncExportDisabledError

            raise LegacySyncExportDisabledError(
                "Exportação de lote legado v0.8 (SyncBatch) desabilitada após ativação de geração v0.9."
            )

        dev_id = source_device_id or config.sync.device_id
        events_list = self.sync_repo.get_events_since(
            source_device_id=dev_id,
            since_sequence=since_sequence,
            limit=limit,
        )

        first_seq = events_list[0].sequence if events_list else since_sequence
        last_seq = events_list[-1].sequence if events_list else since_sequence

        return SyncBatch(
            protocol_version=config.sync.protocol_version,
            schema_version=config.sync.schema_version,
            app_version=config.version,
            batch_id=str(uuid.uuid4()),
            source_device_id=dev_id,
            created_at_utc=datetime.now(UTC),
            first_sequence=first_seq,
            last_sequence=last_seq,
            events_count=len(events_list),
            events=tuple(events_list),
        )

    @staticmethod
    def batch_to_dict(batch: SyncBatch) -> dict[str, Any]:
        """Converte um SyncBatch em dicionário pronto para serialização canônica."""
        return {
            "protocol_version": batch.protocol_version,
            "schema_version": batch.schema_version,
            "app_version": batch.app_version,
            "batch_id": batch.batch_id,
            "source_device_id": batch.source_device_id,
            "created_at_utc": batch.created_at_utc,
            "first_sequence": batch.first_sequence,
            "last_sequence": batch.last_sequence,
            "events_count": batch.events_count,
            "events": [
                {
                    "event_id": ev.event_id,
                    "source_device_id": ev.source_device_id,
                    "sequence": ev.sequence,
                    "entity_type": ev.entity_type,
                    "entity_id": ev.entity_id,
                    "operation": ev.operation.value if hasattr(ev.operation, "value") else str(ev.operation),
                    "base_version": ev.base_version,
                    "new_version": ev.new_version,
                    "payload": ev.payload,
                    "created_at_utc": ev.created_at_utc,
                }
                for ev in batch.events
            ],
        }

    def export_batch_to_json(
        self,
        batch: SyncBatch,
        target_path: Path | str | None = None,
    ) -> str:
        """Serializa o lote para JSON determinístico e opcionalmente grava no caminho indicado."""
        SessionContext.require_permission(Permission.SYNC_EXECUTE)
        require_operational_generation(self.sync_repo.session)
        payload_dict = self.batch_to_dict(batch)
        json_data = CooperaJsonSerializer.dumps(payload_dict)

        if target_path:
            p = validate_safe_export_path(target_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = safe_create_temp_file(p.parent, prefix=".coopera_outbox_", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json_data)
                os.replace(tmp_name, p)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

        return json_data
