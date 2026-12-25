# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Inspeção de Qualidade / Classificação Opcional (Trilha C — CND07 / F13).

Registra parâmetros técnicos opcionais (classe/tipo, umidade %, impureza %,
amostra e veredito) sem impor campos rígidos a cooperativas que não realizam
classificação laboratorial.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.dtos import QualityInspectionCreateDTO, QualityInspectionDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.sync.principal_station import principal_station_name
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    QualityVerdict,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    MemberModel,
    ProductModel,
    QualityInspectionModel,
    ReceivingModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.validators import parse_percent, parse_quantity

ZERO = Decimal("0.00")
HUNDRED = Decimal("100.00")


class QualityInspectionService:
    """Registro e consulta de laudos de qualidade de lotes e recebimentos."""

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_dto(session: Session, row: QualityInspectionModel) -> QualityInspectionDTO:
        p = session.get(ProductModel, row.product_id)
        m = session.get(MemberModel, row.member_id) if row.member_id else None
        return QualityInspectionDTO(
            id=row.id,
            receiving_id=row.receiving_id,
            product_id=row.product_id,
            product_name=p.name if p else row.product_id[:8],
            member_id=row.member_id,
            member_name=m.name if m else None,
            inspection_date=row.inspection_date,
            lot_code=row.lot_code,
            grade_or_class=row.grade_or_class,
            moisture_pct=(
                Decimal(str(row.moisture_pct)).quantize(Decimal("0.01"))
                if row.moisture_pct is not None
                else None
            ),
            impurity_pct=(
                Decimal(str(row.impurity_pct)).quantize(Decimal("0.01"))
                if row.impurity_pct is not None
                else None
            ),
            sample_quantity=(
                Decimal(str(row.sample_quantity)).quantize(Decimal("0.001"))
                if row.sample_quantity is not None
                else None
            ),
            sample_unit=row.sample_unit,
            verdict=row.verdict,
            inspector_name=row.inspector_name,
            notes=row.notes,
        )

    def principal_station(self) -> str | None:
        """Nome da Sede, que fixa o preço e não vê os laudos desta estação. ``None`` na própria Sede."""
        SessionContext.require_any_permission(Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE)
        with self._create_session() as s:
            return principal_station_name(s)

    def record_inspection(self, dto: QualityInspectionCreateDTO) -> QualityInspectionDTO:
        """Registra um laudo de qualidade opcional com validação de faixas (0..100%)."""
        SessionContext.require_any_permission(Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE)
        try:
            verdict = QualityVerdict(dto.verdict)
        except ValueError as exc:
            raise ValidationError("Veredito de qualidade inválido.") from exc
        check_money_date(dto.inspection_date, date.today(), what="da inspeção")

        moisture = None
        if dto.moisture_pct is not None:
            moisture = parse_percent(dto.moisture_pct, exact=True)
            if moisture < ZERO or moisture > HUNDRED:
                raise ValidationError("A umidade (%) deve estar entre 0,00 e 100,00.")

        impurity = None
        if dto.impurity_pct is not None:
            impurity = parse_percent(dto.impurity_pct, exact=True)
            if impurity < ZERO or impurity > HUNDRED:
                raise ValidationError("A impureza (%) deve estar entre 0,00 e 100,00.")

        sample_qty = None
        if dto.sample_quantity is not None:
            sample_qty = parse_quantity(dto.sample_quantity, exact=True)
            if sample_qty <= Decimal("0.000"):
                raise ValidationError("A quantidade de amostra deve ser maior que zero.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        inspector = (dto.inspector_name or operator_name or "Operador").strip()[:120]

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                prod = s.get(ProductModel, dto.product_id)
                if prod is None or prod.deleted_at is not None:
                    raise EntityNotFoundError("Produto não encontrado para inspeção de qualidade.")

                if dto.receiving_id:
                    brought = s.get(ReceivingModel, dto.receiving_id)
                    if brought is None or brought.deleted_at is not None:
                        raise EntityNotFoundError("Entrega não encontrada para o laudo de qualidade.")
                    if brought.product_id != prod.id:
                        raise ValidationError(f"A entrega informada é de outro produto: {brought.product_name}.")
                    if dto.member_id and brought.member_id != dto.member_id:
                        raise ValidationError(f"A entrega informada é de outro cooperado: {brought.member_name}.")

                now = utc_now()
                row = QualityInspectionModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    receiving_id=dto.receiving_id or None,
                    product_id=prod.id,
                    member_id=dto.member_id or None,
                    inspection_date=dto.inspection_date,
                    lot_code=(dto.lot_code or "").strip()[:80] or None,
                    grade_or_class=(dto.grade_or_class or "").strip()[:80] or None,
                    moisture_pct=moisture,
                    impurity_pct=impurity,
                    sample_quantity=sample_qty,
                    sample_unit=(dto.sample_unit or prod.default_unit or "").strip()[:30] or None,
                    verdict=verdict.value,
                    inspector_name=inspector,
                    notes=(dto.notes or "").strip() or None,
                )
                s.add(row)
                s.flush()

                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="QualityInspection",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "product_id": prod.id,
                        "verdict": row.verdict,
                        "grade_or_class": row.grade_or_class,
                        "moisture_pct": str(moisture) if moisture is not None else None,
                    },
                    session=s,
                )
                s.commit()
                return self._to_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def update_verdict(
        self,
        inspection_id: str,
        verdict: QualityVerdict | str,
        *,
        notes: str = "",
    ) -> QualityInspectionDTO:
        """Atualiza o veredito de um laudo de qualidade (ex.: PENDING -> APPROVED)."""
        SessionContext.require_any_permission(Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE)
        try:
            target = verdict if isinstance(verdict, QualityVerdict) else QualityVerdict(verdict)
        except ValueError as exc:
            raise ValidationError("Veredito de qualidade inválido.") from exc

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    select(QualityInspectionModel).where(
                        QualityInspectionModel.id == inspection_id,
                        QualityInspectionModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Inspeção de qualidade não encontrada.")

                now = utc_now()
                row.verdict = target.value
                if notes.strip():
                    row.notes = notes.strip()
                row.updated_at = now
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="QualityInspection",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"verdict": row.verdict},
                    session=s,
                )
                s.commit()
                return self._to_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def list_inspections(
        self,
        *,
        product_id: str | None = None,
        verdict: str | None = None,
        receiving_id: str | None = None,
    ) -> list[QualityInspectionDTO]:
        """Lista laudos de qualidade registrados."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ, Permission.INVENTORY_READ, Permission.REPORT_VIEW
        )
        with self._create_session() as s:
            stmt = select(QualityInspectionModel).where(QualityInspectionModel.deleted_at.is_(None))
            if product_id:
                stmt = stmt.where(QualityInspectionModel.product_id == product_id)
            if verdict:
                stmt = stmt.where(QualityInspectionModel.verdict == verdict)
            if receiving_id:
                stmt = stmt.where(QualityInspectionModel.receiving_id == receiving_id)
            stmt = stmt.order_by(QualityInspectionModel.inspection_date.desc())
            return [self._to_dto(s, r) for r in s.execute(stmt).scalars().all()]
