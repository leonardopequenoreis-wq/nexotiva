# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de ativação inicial do Hub e corte causal v0.9."""

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.projections import SYNCABLE_PROJECTIONS, project_sync_payload
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    Permission,
    RevisionKind,
    SyncGenerationStatus,
    SyncOriginStreamStatus,
)
from coopera.infrastructure.database.models import (
    BuyerModel,
    FinancialCategoryModel,
    FinancialTransactionModel,
    InventoryMovementModel,
    MemberModel,
    ProductionCostModel,
    ProductionOriginModel,
    ProductionRecordModel,
    ProductModel,
    ReceivingModel,
    SaleItemModel,
    SaleModel,
    SalePaymentModel,
    SalePaymentReversalModel,
    SalePaymentReviewModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncLegacySequenceCounterModel,
    SyncOriginStateModel,
    SyncSequenceCounterModel,
)


class ActivationStateError(ValidationError):
    """Erro de violação de invariante de ativação de sincronização."""


# Mapeamento oficial de tipos de entidade sincronizáveis para seus modelos ORM
SYNCABLE_ENTITY_MODELS: list[tuple[str, Any]] = [
    ("Member", MemberModel),
    ("Product", ProductModel),
    ("ProductionRecord", ProductionRecordModel),
    ("ProductionOrigin", ProductionOriginModel),
    ("Receiving", ReceivingModel),
    ("Buyer", BuyerModel),
    ("Sale", SaleModel),
    ("SaleItem", SaleItemModel),
    ("SalePayment", SalePaymentModel),
    ("SalePaymentReversal", SalePaymentReversalModel),
    ("SalePaymentReview", SalePaymentReviewModel),
    ("ProductionCost", ProductionCostModel),
    ("FinancialCategory", FinancialCategoryModel),
    ("FinancialTransaction", FinancialTransactionModel),
    ("InventoryMovement", InventoryMovementModel),
]


def extract_entity_dict(instance: Any) -> dict[str, Any]:
    """Extrai atributos de colunas de uma instância ORM em dicionário primitivo com escala determinística."""
    from decimal import Decimal
    result: dict[str, Any] = {}
    table = instance.__table__
    for col in table.columns:
        val = getattr(instance, col.name)
        if isinstance(val, Decimal) and hasattr(col.type, "scale") and col.type.scale is not None:
            val = val.quantize(Decimal(10) ** -col.type.scale)
        elif isinstance(val, datetime) and (val.tzinfo is None or val.utcoffset() is None):
            val = val.replace(tzinfo=UTC)
        result[col.name] = val
    return result


def compute_canonical_dataset_state_hash(session: Session) -> tuple[str, list[dict[str, Any]]]:
    """Computa o CanonicalDatasetStateHashV1 e hashes individuais de entidades de negócio.

    Garante deny-by-default estrito: metadados, logs, usuários e configurações são
    expressamente excluídos do cálculo da projeção de estado do dataset.
    """
    entity_records: list[dict[str, Any]] = []

    for entity_type, model_cls in SYNCABLE_ENTITY_MODELS:
        if entity_type not in SYNCABLE_PROJECTIONS:
            continue
        stmt = select(model_cls)
        instances = session.execute(stmt).scalars().all()
        for inst in instances:
            raw_data = extract_entity_dict(inst)
            projected = project_sync_payload(entity_type, raw_data)
            canonical_bytes = jcs_canonical_bytes(projected)
            state_hash = hashlib.sha256(canonical_bytes).hexdigest()
            version = int(raw_data.get("version", 1))

            entity_records.append({
                "entity_type": entity_type,
                "entity_id": str(inst.id),
                "entity_version": version,
                "state_hash": state_hash,
                "projected_payload": projected,
            })

    # Ordenação determinística estrita por (entity_type, entity_id)
    entity_records.sort(key=lambda r: (r["entity_type"], r["entity_id"]))

    dataset_summary = [
        {"entity_type": r["entity_type"], "entity_id": r["entity_id"], "state_hash": r["state_hash"]}
        for r in entity_records
    ]
    dataset_hash = hashlib.sha256(jcs_canonical_bytes(dataset_summary)).hexdigest()
    return dataset_hash, entity_records


class SyncActivationService:
    """Orquestrador da transação atômica de ativação do primeiro Hub (G1)."""

    def __init__(self, session: Session):
        self.session = session

    def execute_initial_hub_activation(
        self,
        local_device_id: str,
        *,
        audit: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> str:
        """Executa a ativação inicial do Hub em transação única atômica.

        ``audit``, quando informado, é chamado com o ``generation_id`` e os
        detalhes da ativação depois que a G1 existe e **antes** do commit, na
        mesma transação: se o registro falhar, a ativação também não é gravada.

        Retorna o generation_id da G1 criada.
        """
        # S08 (Inc 156): o chamador de hoje já confere; o serviço confere também.
        SessionContext.require_permission(Permission.SYNC_MANAGE_DEVICE)

        # 1. Pré-condição: assert sync_dataset_metadata possui zero linhas
        existing_meta = self.session.execute(
            select(func.count()).select_from(SyncDatasetMetadataModel)
        ).scalar_one()
        if existing_meta > 0:
            raise ActivationStateError(
                "Ativação do Hub abortada: sync_dataset_metadata já contém registro de dataset."
            )

        # 2. Obter contador legado autoritativo
        legacy_counter_stmt = select(SyncLegacySequenceCounterModel.last_sequence).where(
            SyncLegacySequenceCounterModel.source_device_id == local_device_id
        )
        legacy_seq = self.session.execute(legacy_counter_stmt).scalar_one_or_none() or 0

        # Invariante defensiva: legacy_seq não pode ser menor que o MAX sequence legado existente
        max_seq_stmt = select(func.coalesce(func.max(SyncEventModel.sequence), 0)).where(
            SyncEventModel.origin_device_id == local_device_id,
            SyncEventModel.protocol_version == 0,
        )
        max_seq = self.session.execute(max_seq_stmt).scalar_one()
        if legacy_seq < max_seq:
            raise ActivationStateError(
                f"Inconsistência causal detectada: contador legado ({legacy_seq}) "
                f"é menor que o maior sequence registrado no journal ({max_seq})."
            )

        now = datetime.now(UTC)
        dataset_id = str(uuid.uuid4())
        g1_id = str(uuid.uuid4())

        # 3. Inserir singleton com current_generation_id temporariamente NULL dentro da transação
        meta = SyncDatasetMetadataModel(
            id=1,
            dataset_id=dataset_id,
            current_generation_id=None,
            created_at_utc=now,
            updated_at_utc=now,
        )
        self.session.add(meta)
        self.session.flush()

        # 4. Computar baseline hash e projeções
        baseline_hash, entity_records = compute_canonical_dataset_state_hash(self.session)

        # 5. Inserir G1 ACTIVE
        generation = SyncGenerationModel(
            generation_id=g1_id,
            dataset_id=dataset_id,
            parent_generation_id=None,
            generation_number=1,
            status=SyncGenerationStatus.ACTIVE.value,
            baseline_state_hash=baseline_hash,
            activated_at_utc=now,
        )
        self.session.add(generation)
        self.session.flush()

        # 6. Semear sync_entity_heads com BASELINE RevisionRefs
        for rec in entity_records:
            head = SyncEntityHeadModel(
                sync_generation_id=g1_id,
                entity_type=rec["entity_type"],
                entity_id=rec["entity_id"],
                revision_kind=RevisionKind.BASELINE.value,
                origin_device_id=None,
                event_id=None,
                sequence=0,
                entity_version=rec["entity_version"],
                state_hash=rec["state_hash"],
                updated_at_utc=now,
            )
            self.session.add(head)

        # 7. Semear alocador de sequências generation-aware com S_legacy
        counter = SyncSequenceCounterModel(
            sync_generation_id=g1_id,
            origin_device_id=local_device_id,
            last_sequence=legacy_seq,
            updated_at_utc=now,
        )
        self.session.add(counter)

        # 8. Semear sync_origin_state com marcas d'água iniciais S_legacy
        origin_state = SyncOriginStateModel(
            sync_generation_id=g1_id,
            origin_device_id=local_device_id,
            status=SyncOriginStreamStatus.ACTIVE.value,
            baseline_frontier_sequence=legacy_seq,
            last_applied_contiguous_sequence=legacy_seq,
            custody_contiguous_sequence=legacy_seq,
            highest_seen_sequence=legacy_seq,
            updated_at_utc=now,
        )
        self.session.add(origin_state)

        # 9. Finalizar ponteiro do singleton para G1
        self.session.execute(
            update(SyncDatasetMetadataModel)
            .where(SyncDatasetMetadataModel.id == 1)
            .values(current_generation_id=g1_id, updated_at_utc=now)
        )

        # 10. Trilha de auditoria na mesma transação (AuditLog não sincroniza
        # nem entra no hash de base, calculado no passo 4).
        if audit is not None:
            audit(g1_id, {
                "event": "INITIAL_HUB_ACTIVATION",
                "dataset_id": dataset_id,
                "generation_number": 1,
                "local_device_id": local_device_id,
                "baseline_state_hash": baseline_hash,
                "baseline_entities": len(entity_records),
                "legacy_sequence": legacy_seq,
            })

        self.session.commit()
        return g1_id
