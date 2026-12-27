# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Pontos de Coleta Comunitários e Programação de Expedição (Trilha B — CND09 / F26).

Atende à dispersão territorial de pequenas cooperativas rurais com pontos de
coleta, responsáveis locais e agenda de coleta/expedição por data e volume.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.dtos import (
    CollectionPointCreateDTO,
    CollectionPointDTO,
    CollectionScheduleCreateDTO,
    CollectionScheduleDTO,
)
from coopera.application.receiving_contracts import ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import ensure_utc, utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    LogisticsDirection,
    LogisticsScheduleStatus,
    Permission,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CollectionPointModel,
    CollectionScheduleModel,
    MemberModel,
    ProductModel,
    ReceivingModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.validators import parse_quantity

ZERO_QTY = Decimal("0.000")


def collected_on(row: CollectionScheduleModel) -> date:
    """O dia de uma coleta concluída e ainda sem recebimento: o agendado, ou o da conclusão, se veio antes.

    ``updated_at`` é o momento da conclusão: depois dela, só a ligação com o recebimento altera a linha.

    Com a data de amanhã, o produto que já está no galpão não poderia ser liberado nem sair hoje (X-07, 27/12/2026).
    """
    return min(row.scheduled_date, ensure_utc(row.updated_at).astimezone().date())


class LogisticsService:
    """Cadastro de pontos de coleta comunitários e programação de coletas/expedições."""

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
        receiving_service=None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self._session_factory = session_factory
        self._receiving_service = receiving_service

    @property
    def receiving_service(self):
        if self._receiving_service is None:
            from coopera.application.receiving_service import ReceivingService

            self._receiving_service = ReceivingService()
        return self._receiving_service

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_point_dto(session: Session, row: CollectionPointModel) -> CollectionPointDTO:
        resp_display = row.responsible_name or "Não definido"
        if row.responsible_member_id:
            m = session.get(MemberModel, row.responsible_member_id)
            if m:
                resp_display = m.name
        return CollectionPointDTO(
            id=row.id,
            name=row.name,
            community=row.community,
            responsible_member_id=row.responsible_member_id,
            responsible_display=resp_display,
            contact_info=row.contact_info,
            is_active=row.is_active,
            notes=row.notes,
        )

    @staticmethod
    def _to_schedule_dto(session: Session, row: CollectionScheduleModel) -> CollectionScheduleDTO:
        pt = session.get(CollectionPointModel, row.collection_point_id)
        prod = session.get(ProductModel, row.product_id) if row.product_id else None
        return CollectionScheduleDTO(
            id=row.id,
            collection_point_id=row.collection_point_id,
            collection_point_name=pt.name if pt else row.collection_point_id[:8],
            community=pt.community if pt else "—",
            product_id=row.product_id,
            product_name=prod.name if prod else None,
            contract_id=row.contract_id,
            scheduled_date=row.scheduled_date,
            collected_on=collected_on(row) if row.status == LogisticsScheduleStatus.COMPLETED.value else None,
            direction=row.direction,
            planned_quantity=Decimal(str(row.planned_quantity)).quantize(Decimal("0.001")),
            actual_quantity=(
                Decimal(str(row.actual_quantity)).quantize(Decimal("0.001"))
                if row.actual_quantity is not None
                else None
            ),
            unit=row.unit,
            status=row.status,
            vehicle_or_transport=row.vehicle_or_transport,
            destination=row.destination,
            notes=row.notes,
            receiving_id=row.receiving_id,
        )

    def create_collection_point(self, dto: CollectionPointCreateDTO) -> CollectionPointDTO:
        """Cadastra ponto de coleta comunitário e responsável local."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE, Permission.SALES_WRITE
        )
        name = (dto.name or "").strip()
        community = (dto.community or "").strip()
        if not name:
            raise ValidationError("Informe o nome do ponto de coleta (ex.: Porto Rio Claro).")
        if not community:
            raise ValidationError("Informe a comunidade ou localidade do ponto de coleta.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                if dto.responsible_member_id:
                    m = s.get(MemberModel, dto.responsible_member_id)
                    if m is None or m.deleted_at is not None:
                        raise EntityNotFoundError("Cooperado responsável não encontrado.")

                now = utc_now()
                row = CollectionPointModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    name=name[:140],
                    community=community[:120],
                    responsible_member_id=dto.responsible_member_id or None,
                    responsible_name=(dto.responsible_name or "").strip()[:140] or None,
                    contact_info=(dto.contact_info or "").strip()[:120] or None,
                    is_active=True,
                    notes=(dto.notes or "").strip() or None,
                )
                s.add(row)
                s.flush()

                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="CollectionPoint",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"name": row.name, "community": row.community},
                    session=s,
                )
                s.commit()
                return self._to_point_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def list_collection_points(self, *, active_only: bool = True) -> list[CollectionPointDTO]:
        """Lista pontos de coleta comunitários cadastrados."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ, Permission.INVENTORY_READ, Permission.SALES_READ
        )
        with self._create_session() as s:
            stmt = select(CollectionPointModel).where(CollectionPointModel.deleted_at.is_(None))
            if active_only:
                stmt = stmt.where(CollectionPointModel.is_active.is_(True))
            stmt = stmt.order_by(CollectionPointModel.community.asc(), CollectionPointModel.name.asc())
            return [self._to_point_dto(s, r) for r in s.execute(stmt).scalars().all()]

    def create_schedule(self, dto: CollectionScheduleCreateDTO) -> CollectionScheduleDTO:
        """Agenda coleta comunitária ou expedição por ponto, data e volume (F26)."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE, Permission.SALES_WRITE
        )
        qty = parse_quantity(dto.planned_quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("O volume previsto na programação deve ser maior que zero.")
        unit = (dto.unit or "").strip()[:30]
        if not unit:
            raise ValidationError("Informe a unidade de medida da programação.")
        try:
            direction = LogisticsDirection(dto.direction)
        except ValueError as exc:
            raise ValidationError("Direção logística inválida (use COLLECTION ou DISPATCH).") from exc

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                pt = s.get(CollectionPointModel, dto.collection_point_id)
                if pt is None or pt.deleted_at is not None:
                    raise EntityNotFoundError("Ponto de coleta não encontrado.")

                now = utc_now()
                row = CollectionScheduleModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    collection_point_id=pt.id,
                    product_id=dto.product_id or None,
                    contract_id=dto.contract_id or None,
                    scheduled_date=dto.scheduled_date,
                    direction=direction.value,
                    planned_quantity=qty,
                    actual_quantity=None,
                    unit=unit,
                    status=LogisticsScheduleStatus.SCHEDULED.value,
                    vehicle_or_transport=(dto.vehicle_or_transport or "").strip()[:140] or None,
                    destination=(dto.destination or "").strip()[:160] or None,
                    notes=(dto.notes or "").strip() or None,
                    recorded_by=operator_name,
                )
                s.add(row)
                s.flush()

                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="CollectionSchedule",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "collection_point_id": pt.id,
                        "scheduled_date": row.scheduled_date.isoformat(),
                        "direction": row.direction,
                        "planned_quantity": str(qty),
                        "unit": unit,
                    },
                    session=s,
                )
                s.commit()
                return self._to_schedule_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def complete_schedule(
        self,
        schedule_id: str,
        actual_quantity: Decimal | str,
        *,
        notes: str = "",
    ) -> CollectionScheduleDTO:
        """Conclui uma coleta/expedição registrando o volume efetivo transportado."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE, Permission.SALES_WRITE
        )
        qty = parse_quantity(actual_quantity, exact=True)
        if qty < ZERO_QTY:
            raise ValidationError("A quantidade efetiva não pode ser negativa.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    select(CollectionScheduleModel).where(
                        CollectionScheduleModel.id == schedule_id,
                        CollectionScheduleModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Programação de coleta/expedição não encontrada.")
                if row.status == LogisticsScheduleStatus.CANCELLED.value:
                    raise ValidationError("Não é possível concluir uma programação cancelada.")
                self._refuse_if_received(s, row)

                now = utc_now()
                row.actual_quantity = qty
                row.status = LogisticsScheduleStatus.COMPLETED.value
                if notes.strip():
                    row.notes = notes.strip()
                row.updated_at = now
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="CollectionSchedule",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"status": row.status, "actual_quantity": str(qty)},
                    session=s,
                )
                s.commit()
                return self._to_schedule_dto(s, row)
            except Exception:
                s.rollback()
                raise

    @classmethod
    def _refuse_if_received(cls, s: Session, row: CollectionScheduleModel) -> None:
        """E16: depois de virar recebimento, a coleta não muda; a correção é feita no recebimento."""
        if row.receiving_id is not None or s.get(ReceivingModel, cls._collection_receiving_ids(row.id)[0]):
            raise ValidationError(
                "Esta coleta já gerou um recebimento. Corrija ou recuse o recebimento em Recebimentos."
            )

    @staticmethod
    def _collection_receiving_ids(schedule_id: str) -> tuple[str, str]:
        """Identificadores fixos do recebimento e do comando derivados da coleta.

        Assim, se a estação cair entre gravar o recebimento e ligá-lo à coleta, a nova tentativa
        encontra o mesmo recebimento em vez de criar outro.
        """
        def _v4(label: str) -> str:
            # O recebimento exige UUID v4: bits de versão e variante fixados sobre um hash estável.
            digest = sha256(f"nexotiva:{label}:{schedule_id}".encode()).digest()[:16]
            return str(UUID(bytes=digest, version=4))

        return _v4("collection-receiving"), _v4("collection-receiving-command")

    def create_receiving_from_collection(
        self,
        schedule_id: str,
        *,
        member_id: str,
        notes: str = "",
    ) -> CollectionScheduleDTO:
        """Gera a proposta de recebimento (pendente de conferência) de uma coleta concluída.

        Preenche cooperado, produto, quantidade efetiva, unidade e data da coleta; a origem é o
        ponto de coleta. Uma coleta gera no máximo um recebimento; repetir devolve o mesmo.
        DECISÃO (11/12/2026, responsável pelo produto: "Manter um recebimento"): coleta coletiva
        (vários cooperados no mesmo transporte) gera um único recebimento, de um cooperado; para
        dividir, programe uma coleta por cooperado.
        """
        SessionContext.require_any_permission(
            Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE, Permission.SALES_WRITE
        )
        SessionContext.require_permission(Permission.RECEIVING_SUBMIT)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        receipt_id, command_id = self._collection_receiving_ids(schedule_id)

        with self._create_session() as s:
            row = s.execute(
                select(CollectionScheduleModel).where(
                    CollectionScheduleModel.id == schedule_id,
                    CollectionScheduleModel.deleted_at.is_(None),
                )
            ).scalar_one_or_none()
            if row is None:
                raise EntityNotFoundError("Programação de coleta não encontrada.")
            linked_id = row.receiving_id or (receipt_id if s.get(ReceivingModel, receipt_id) else None)
            if linked_id is not None:
                existing = s.get(ReceivingModel, linked_id)
                if existing is not None and existing.member_id != member_id:
                    raise ValidationError(
                        "Esta coleta já gerou o recebimento de outro cooperado. Uma coleta gera um só recebimento."
                    )
            else:
                if row.direction != LogisticsDirection.COLLECTION.value:
                    raise ValidationError("Só uma coleta gera recebimento; expedições não.")
                if row.status != LogisticsScheduleStatus.COMPLETED.value:
                    raise ValidationError("A coleta precisa estar concluída para gerar o recebimento.")
                if not row.product_id:
                    raise ValidationError("Informe o produto da coleta para gerar o recebimento.")
                qty = Decimal(str(row.actual_quantity or 0)).quantize(Decimal("0.001"))
                if qty <= ZERO_QTY:
                    raise ValidationError("A coleta concluída não tem quantidade efetiva para receber.")
                point = s.get(CollectionPointModel, row.collection_point_id)
                point_name = point.name if point else row.collection_point_id[:8]
                product_id, unit, occurred_on = row.product_id, row.unit, collected_on(row)

        if linked_id is None:
            # X-15 (27/12/2026): a origem cabe em 150 letras, e o nome do ponto pode ter 140. Sem o começo ele cabe
            # inteiro; cortar o nome juntaria dois pontos parecidos na mesma origem.
            labelled = f"Ponto de coleta: {point_name}"
            origin = self.receiving_service.create_origin(member_id, labelled if len(labelled) <= 150 else point_name)
            self.receiving_service.submit_proposal(
                ReceivingProposalDTO(
                    command_id=command_id,
                    receipt_id=receipt_id,
                    member_id=member_id,
                    origin_id=origin.id,
                    product_id=product_id,
                    unit=unit,
                    measurement_mode="DIRECT",
                    occurred_on=occurred_on,
                    measured_quantity=qty,
                    notes=notes,
                )
            )
            linked_id = receipt_id

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()
                row = s.get(CollectionScheduleModel, schedule_id)
                if row.receiving_id is None:
                    now = utc_now()
                    row.receiving_id = linked_id
                    row.updated_at = now
                    row.version += 1
                    self.audit_repo.log(
                        action=AuditAction.UPDATE,
                        entity_name="CollectionSchedule",
                        entity_id=row.id,
                        user=operator_name,
                        user_id=operator_id,
                        details={"receiving_id": linked_id, "member_id": member_id},
                        session=s,
                    )
                elif row.receiving_id != linked_id:
                    raise ValidationError("Esta coleta já está ligada a outro recebimento.")
                result = self._to_schedule_dto(s, row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def cancel_schedule(self, schedule_id: str, reason: str) -> CollectionScheduleDTO:
        """Cancela uma programação logística com motivo obrigatório."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE, Permission.SALES_WRITE
        )
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 3:
            raise ValidationError("Informe um motivo com pelo menos 3 caracteres para cancelar.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    select(CollectionScheduleModel).where(
                        CollectionScheduleModel.id == schedule_id,
                        CollectionScheduleModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Programação de coleta/expedição não encontrada.")
                self._refuse_if_received(s, row)

                now = utc_now()
                row.status = LogisticsScheduleStatus.CANCELLED.value
                row.notes = clean_reason
                row.updated_at = now
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="CollectionSchedule",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"status": row.status, "reason": clean_reason},
                    session=s,
                )
                s.commit()
                return self._to_schedule_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def list_schedules(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        collection_point_id: str | None = None,
        status: str | None = None,
    ) -> list[CollectionScheduleDTO]:
        """Lista programações de coleta e expedição ordenadas por data."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ, Permission.INVENTORY_READ, Permission.SALES_READ
        )
        with self._create_session() as s:
            stmt = select(CollectionScheduleModel).where(CollectionScheduleModel.deleted_at.is_(None))
            if start_date:
                stmt = stmt.where(CollectionScheduleModel.scheduled_date >= start_date)
            if end_date:
                stmt = stmt.where(CollectionScheduleModel.scheduled_date <= end_date)
            if collection_point_id:
                stmt = stmt.where(CollectionScheduleModel.collection_point_id == collection_point_id)
            if status:
                stmt = stmt.where(CollectionScheduleModel.status == status)
            stmt = stmt.order_by(CollectionScheduleModel.scheduled_date.asc())
            return [self._to_schedule_dto(s, r) for r in s.execute(stmt).scalars().all()]
