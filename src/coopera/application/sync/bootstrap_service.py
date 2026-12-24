# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de bootstrap e adoção de linhagem de gerações (G2+) para nós Spoke."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.application.sync.activation_service import (
    SYNCABLE_ENTITY_MODELS,
    compute_canonical_dataset_state_hash,
)
from coopera.application.sync.audit_trail import log_sync_write
from coopera.application.sync.contracts import RevisionRefV1
from coopera.application.sync.reconciliation_service import validate_sale_ledger_snapshot_record
from coopera.application.sync.snapshot_links import check_links_at_the_end, require_complete_links
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    SyncGenerationStatus,
    SyncOriginStreamStatus,
)
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncGenerationModel,
    SyncOriginStateModel,
    SyncSequenceCounterModel,
)


class BootstrapValidationError(ValidationError):
    """Erro de validação de envelope ou integridade de bootstrap."""


class NonemptyDatabaseBootstrapError(ValidationError):
    """Erro levantado ao tentar juntar-se a um dataset com banco de dados não vazio."""


@dataclass(frozen=True)
class GenerationDescriptorDTO:
    """Descritor imutável de uma geração na linhagem histórica."""

    generation_id: str
    dataset_id: str
    parent_generation_id: str | None
    generation_number: int
    status: SyncGenerationStatus | str
    baseline_state_hash: str
    activated_at_utc: datetime
    closed_at_utc: datetime | None = None
    closure_reason: str | None = None
    recovery_metadata_json: str | None = None


@dataclass(frozen=True)
class EntityHeadDTO:
    """Descritor da cabeça causal de uma entidade sincronizável."""

    entity_type: str
    entity_id: str
    revision_ref: RevisionRefV1


@dataclass(frozen=True)
class AuthenticatedBootstrapPackage:
    """Pacote de bootstrap já autenticado na fronteira de segurança do transporte."""

    dataset_id: str
    current_generation_id: str
    generation_ancestry: list[GenerationDescriptorDTO]
    snapshot_entities: dict[str, list[dict[str, Any]]]
    entity_heads: list[EntityHeadDTO]


def has_any_local_business_records(session: Session) -> bool:
    """Verifica se existem registros preexistentes em tabelas de negócio sincronizáveis."""
    for _, model_cls in SYNCABLE_ENTITY_MODELS:
        count = session.execute(select(func.count()).select_from(model_cls)).scalar_one()
        if count > 0:
            return True
    return False


def validate_generation_ancestry(
    ancestry: list[GenerationDescriptorDTO], expected_dataset_id: str, expected_current_gen_id: str
) -> None:
    """Valida a cadeia de linhagem de gerações (raiz até a geração atual)."""
    if not ancestry:
        raise BootstrapValidationError("Linhagem de gerações não pode ser vazia no bootstrap.")

    seen_ids: set[str] = set()
    prev_id: str | None = None
    prev_number: int | None = None

    for idx, desc in enumerate(ancestry):
        if desc.dataset_id != expected_dataset_id:
            raise BootstrapValidationError(
                f"Descritor de geração {desc.generation_id} possui dataset_id divergente."
            )

        if desc.generation_id in seen_ids:
            raise BootstrapValidationError(
                f"Linhagem contém ciclo ou geração duplicada: {desc.generation_id}"
            )
        seen_ids.add(desc.generation_id)

        # Continuidade de parentesco
        if idx == 0:
            if desc.parent_generation_id is not None:
                # Na raiz do pacote recebido de um novo Spoke, parent deve ser None
                pass
        else:
            if desc.parent_generation_id != prev_id:
                raise BootstrapValidationError(
                    f"Descontinuidade de linhagem: geração {desc.generation_id} aponta para "
                    f"parent {desc.parent_generation_id}, esperado {prev_id}."
                )
            if prev_number is not None and desc.generation_number != prev_number + 1:
                raise BootstrapValidationError(
                    f"Descontinuidade no generation_number: {desc.generation_number} após {prev_number}."
                )

        status_str = desc.status.value if hasattr(desc.status, "value") else str(desc.status)
        is_last = idx == (len(ancestry) - 1)

        if is_last:
            if status_str != SyncGenerationStatus.ACTIVE.value:
                raise BootstrapValidationError("A geração final da linhagem deve estar em status ACTIVE.")
            if desc.generation_id != expected_current_gen_id:
                raise BootstrapValidationError(
                    f"Geração final {desc.generation_id} diverge de current_generation_id {expected_current_gen_id}."
                )
        else:
            if status_str == SyncGenerationStatus.ACTIVE.value:
                raise BootstrapValidationError(
                    f"Geração ancestral intermediária {desc.generation_id} não pode estar ACTIVE."
                )

        prev_id = desc.generation_id
        prev_number = desc.generation_number


class SyncBootstrapService:
    """Serviço de persistência transacional de bootstrap para nós Spoke."""

    def __init__(self, session: Session):
        self.session = session

    def execute_joining_spoke_bootstrap(
        self, local_device_id: str, package: AuthenticatedBootstrapPackage
    ) -> None:
        """Executa a adoção atômica do snapshot e da linhagem de gerações no Spoke."""
        # A-N09 (Inc 186): guarda própria, a mesma da adesão.
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)
        # 1. Assert unactivated precondition
        count = self.session.execute(
            select(func.count()).select_from(SyncDatasetMetadataModel)
        ).scalar_one()
        if count != 0:
            raise BootstrapValidationError("Nó já possui dataset ativado; bootstrap abortado.")

        # 2. Path C Guard: Fail closed se houver dados de negócio locais
        if has_any_local_business_records(self.session):
            raise NonemptyDatabaseBootstrapError(
                "FATAL: Banco local possui registros de negócio preexistentes. "
                "Fusão silenciosa com outro dataset é proibida."
            )

        # 3. Validar linhagem de gerações
        validate_generation_ancestry(
            package.generation_ancestry, package.dataset_id, package.current_generation_id
        )

        now = datetime.now(UTC)

        try:
            # 4. Inserir metadados singleton com current_generation_id temporariamente NULL
            meta = SyncDatasetMetadataModel(
                id=1,
                dataset_id=package.dataset_id,
                current_generation_id=None,
                created_at_utc=now,
                updated_at_utc=now,
            )
            self.session.add(meta)
            self.session.flush()

            # 5. Persistir descritores de geração da raiz até a geração atual
            for desc in package.generation_ancestry:
                status_val = desc.status.value if hasattr(desc.status, "value") else str(desc.status)
                gen_model = SyncGenerationModel(
                    generation_id=desc.generation_id,
                    dataset_id=desc.dataset_id,
                    parent_generation_id=desc.parent_generation_id,
                    generation_number=desc.generation_number,
                    status=status_val,
                    baseline_state_hash=desc.baseline_state_hash,
                    activated_at_utc=desc.activated_at_utc,
                    closed_at_utc=desc.closed_at_utc,
                    closure_reason=desc.closure_reason,
                    recovery_metadata_json=desc.recovery_metadata_json,
                )
                self.session.add(gen_model)
            self.session.flush()

            # 6. Inserir entidades do snapshot
            check_links_at_the_end(self.session)
            model_map = dict(SYNCABLE_ENTITY_MODELS)
            for entity_type, raw_records in package.snapshot_entities.items():
                model_cls = model_map.get(entity_type)
                if not model_cls:
                    continue
                for record_dict in raw_records:
                    # Inc 211: baixas, estornos e conferências seguem as regras dos lotes normais.
                    validate_sale_ledger_snapshot_record(entity_type, record_dict)
                    inst = model_cls(**record_dict)
                    self.session.add(inst)
            require_complete_links(self.session)

            # 7. Validar hash de estado contra a geração ativa recebida
            current_desc = package.generation_ancestry[-1]
            recomputed_hash, _ = compute_canonical_dataset_state_hash(self.session)
            if recomputed_hash != current_desc.baseline_state_hash:
                raise BootstrapValidationError(
                    f"Hash do snapshot adotado ({recomputed_hash}) diverge do baseline declarado ({current_desc.baseline_state_hash})."
                )

            # 8. Semear sync_entity_heads exatamente a partir do pacote
            for head in package.entity_heads:
                if isinstance(head, EntityHeadDTO):
                    e_type = head.entity_type
                    e_id = head.entity_id
                    ref = head.revision_ref
                elif isinstance(head, dict):
                    e_type = head["entity_type"]
                    e_id = head["entity_id"]
                    ref = head["revision_ref"]
                else:
                    ref = head
                    e_type = getattr(head, "entity_type", "Member")
                    e_id = getattr(head, "entity_id", ref.event_id or "")

                kind_str = ref.revision_kind.value if hasattr(ref.revision_kind, "value") else str(ref.revision_kind)
                head_model = SyncEntityHeadModel(
                    sync_generation_id=ref.sync_generation_id,
                    entity_type=e_type,
                    entity_id=e_id,
                    revision_kind=kind_str,
                    origin_device_id=ref.origin_device_id,
                    event_id=ref.event_id,
                    sequence=ref.sequence,
                    entity_version=ref.entity_version,
                    state_hash=ref.state_hash,
                    updated_at_utc=now,
                )
                self.session.add(head_model)

            # 9. Inicializar alocador de sequência e estado de origem do Spoke
            counter = SyncSequenceCounterModel(
                sync_generation_id=package.current_generation_id,
                origin_device_id=local_device_id,
                last_sequence=0,
                updated_at_utc=now,
            )
            self.session.add(counter)

            origin_state = SyncOriginStateModel(
                sync_generation_id=package.current_generation_id,
                origin_device_id=local_device_id,
                status=SyncOriginStreamStatus.ACTIVE.value,
                baseline_frontier_sequence=0,
                last_applied_contiguous_sequence=0,
                custody_contiguous_sequence=0,
                highest_seen_sequence=0,
                updated_at_utc=now,
            )
            self.session.add(origin_state)

            # 10. Atualizar ponteiro singleton para a geração atual adotada
            self.session.execute(
                update(SyncDatasetMetadataModel)
                .where(SyncDatasetMetadataModel.id == 1)
                .values(current_generation_id=package.current_generation_id, updated_at_utc=now)
            )

            # A-N08 (Inc 186): a adoção do snapshot vai para a trilha, na mesma transação.
            log_sync_write(
                self.session,
                action=AuditAction.CREATE,
                entity_name="SyncDatasetMetadata",
                entity_id=package.dataset_id,
                details={
                    "event": "spoke_bootstrap",
                    "dataset_id": package.dataset_id,
                    "current_generation_id": package.current_generation_id,
                    "local_device_id": local_device_id,
                    "generations_count": len(package.generation_ancestry),
                    "entity_heads_count": len(package.entity_heads),
                },
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
