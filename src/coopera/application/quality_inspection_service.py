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

from coopera.application.code_labels import QUALITY_VERDICT_LABELS
from coopera.application.dtos import (
    QualityDeliveryDTO,
    QualityInspectionCreateDTO,
    QualityInspectionDTO,
)
from coopera.application.fixation_rules import fixed_quantity_of_member
from coopera.application.lot_quality import ENDED_DELIVERY, reports_by_lot
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.sync.principal_station import principal_station_name
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.receiving import ReceivingStatus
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
from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository
from coopera.utils.formatting import format_date, format_member_display, format_quantity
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
    def _sees_delivery(delivery: ReceivingModel) -> bool:
        """Como na aba Entregas: quem não confere entregas só vê as que registrou."""
        return SessionContext.has_permission(Permission.RECEIVING_DECIDE) or (
            delivery.collected_by_id == SessionContext.get_current_user_id()
        )

    @staticmethod
    def _delivery(
        session: Session, receiving_id: str, product_id: str, member_id: str | None
    ) -> ReceivingModel:
        """A entrega do laudo, que precisa ser do mesmo produto e do mesmo cooperado."""
        brought = session.get(ReceivingModel, receiving_id)
        if brought is None or brought.deleted_at is not None:
            raise EntityNotFoundError("Entrega não encontrada para o laudo de qualidade.")
        if brought.product_id != product_id:
            raise ValidationError(f"A entrega informada é de outro produto: {brought.product_name}.")
        if member_id and brought.member_id != member_id:
            raise ValidationError(f"A entrega informada é de outro cooperado: {brought.member_name}.")
        if brought.status in ENDED_DELIVERY:
            raise ValidationError("A entrega informada foi recusada ou estornada. Escolha uma entrega que ainda vale.")
        return brought

    @staticmethod
    def _require_whose(verdict: QualityVerdict, *, linked: bool, own_stock: bool) -> None:
        """25/12/2026: o laudo reprovado sem entrega não bloqueava nada, e ninguém era avisado."""
        if linked and own_stock:
            raise ValidationError("O laudo é de uma entrega ou do produto da cooperativa, e não dos dois.")
        if verdict == QualityVerdict.REJECTED and not linked and not own_stock:
            raise ValidationError(
                "Informe a entrega reprovada. É por ela que o sistema bloqueia a liberação e o preço. Se o produto é da "
                "própria cooperativa, escolha essa opção na lista."
                + (
                    "" if SessionContext.has_permission(Permission.RECEIVING_DECIDE)
                    else " Você só vê as entregas que registrou: para as outras, peça a um Gestor."
                )
            )

    def list_deliveries(self, product_id: str) -> list[QualityDeliveryDTO]:
        """Entregas do produto que ainda valem, da mais nova para a mais antiga."""
        SessionContext.require_any_permission(Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE)
        if not SessionContext.has_permission(Permission.RECEIVING_READ):
            return []
        with self._create_session() as s:
            rows = [
                (delivery, member) for delivery, member in s.execute(
                    select(ReceivingModel, MemberModel)
                    .outerjoin(MemberModel, MemberModel.id == ReceivingModel.member_id)
                    .where(
                        ReceivingModel.product_id == product_id, ReceivingModel.deleted_at.is_(None),
                        ReceivingModel.status.not_in(ENDED_DELIVERY),
                    ).order_by(ReceivingModel.occurred_on.desc(), ReceivingModel.created_at.desc())
                ) if self._sees_delivery(delivery)
            ]
            people: dict[str, set[str]] = {}
            for delivery, _member in rows:
                people.setdefault(delivery.member_name.strip().casefold(), set()).add(delivery.member_id)
            return [
                QualityDeliveryDTO(
                    id=delivery.id, occurred_on=delivery.occurred_on,
                    member_label=format_member_display(
                        delivery.member_name, member.internal_code if member else None,
                        community=member.community if member else None,
                        is_homonym=len(people[delivery.member_name.strip().casefold()]) > 1,
                    ),
                    quantity=delivery.net_quantity if delivery.accepted_quantity is None else delivery.accepted_quantity,
                    unit=delivery.unit, is_pending=delivery.status == ReceivingStatus.PENDING.value,
                ) for delivery, member in rows
            ]

    @classmethod
    def _to_dto(cls, session: Session, row: QualityInspectionModel) -> QualityInspectionDTO:
        p = session.get(ProductModel, row.product_id)
        m = session.get(MemberModel, row.member_id) if row.member_id else None
        delivery = session.get(ReceivingModel, row.receiving_id) if row.receiving_id else None
        if delivery is not None and not cls._sees_delivery(delivery):
            delivery = None
        return QualityInspectionDTO(
            id=row.id,
            receiving_id=row.receiving_id,
            product_id=row.product_id,
            product_name=p.name if p else row.product_id[:8],
            member_id=row.member_id,
            member_name=delivery.member_name if delivery else m.name if m else None,
            delivered_on=delivery.occurred_on if delivery else None,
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

    def is_rejected(self, receiving_id: str) -> bool:
        """A entrega tem laudo reprovado em vigor."""
        SessionContext.require_any_permission(
            Permission.PRODUCTION_READ, Permission.INVENTORY_READ, Permission.REPORT_VIEW
        )
        with self._create_session() as s:
            delivery = s.get(ReceivingModel, receiving_id)
            if delivery is None:
                return False
            report = reports_by_lot(s, delivery.member_id, delivery.product_id).of(receiving_id)
            return report is not None and report.verdict == QualityVerdict.REJECTED.value

    def what_the_rejection_leaves(self, inspection_id: str) -> list[str]:
        """O que o laudo reprovado não alcança sozinho, para a pessoa resolver. Vazio quando não há nada a dizer."""
        SessionContext.require_any_permission(Permission.PRODUCTION_WRITE, Permission.INVENTORY_WRITE)
        with self._create_session() as s:
            report = s.get(QualityInspectionModel, inspection_id)
            if report is None or report.verdict != QualityVerdict.REJECTED.value:
                return []
            delivery = s.get(ReceivingModel, report.receiving_id) if report.receiving_id else None
            member_id = delivery.member_id if delivery else report.member_id
            if member_id is None:
                return []  # produto da cooperativa: não bloqueia nada (decisão de 11/12/2026)
            product_id = delivery.product_id if delivery else report.product_id
            said = []
            current = reports_by_lot(s, member_id, product_id).of(report.receiving_id)
            if current is not None and current.id != report.id and current.verdict != QualityVerdict.REJECTED.value:
                said.append(
                    f"Esta reprovação não bloqueia nada: a entrega tem um laudo mais novo, de "
                    f"{format_date(current.inspection_date)}, com o veredito "
                    f"{QUALITY_VERDICT_LABELS[current.verdict]}, e é ele que vale. Se o produto está reprovado, reprove "
                    "aquele laudo."
                )
            released = sum(
                (row.quantity for row in ReceivingRepository(session=s).active_releases(
                    member_id=member_id, product_id=product_id)),
                Decimal("0.000"),
            )
            priced = fixed_quantity_of_member(s, member_id, product_id)
            unit = delivery.unit if delivery else (report.sample_unit or "")
            if released > 0 or priced > 0:
                done = " e ".join(filter(None, [
                    f"{format_quantity(released, unit)} liberados para venda" if released > 0 else "",
                    f"{format_quantity(priced, unit)} com preço fixado" if priced > 0 else "",
                ]))
                said.append(
                    f"Este cooperado já tem {done} deste produto, e a reprovação não desfaz isso. Se for o lote "
                    "reprovado, revogue a liberação em Estoque, na aba Custódia, e cancele o título em Financeiro, na aba "
                    "Títulos."
                )
            if (principal := principal_station_name(s)) is not None:
                said.append(
                    f"«{principal}» fixa o preço e não vê este laudo. Se o produto já foi liberado, avise lá antes que o "
                    "preço seja fixado."
                )
            return said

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
                    self._delivery(s, dto.receiving_id, prod.id, dto.member_id)
                self._require_whose(
                    verdict, linked=bool(dto.receiving_id or dto.member_id), own_stock=dto.own_stock
                )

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
                        "receiving_id": row.receiving_id,
                        "own_stock": dto.own_stock,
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
        receiving_id: str | None = None,
        own_stock: bool = False,
    ) -> QualityInspectionDTO:
        """Atualiza o veredito de um laudo de qualidade (ex.: PENDING -> APPROVED).

        ``receiving_id`` completa o laudo que não dizia de qual entrega é; o que já dizia não muda de entrega.
        """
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

                if receiving_id:
                    if row.receiving_id and row.receiving_id != receiving_id:
                        raise ValidationError("Este laudo já é de outra entrega. Registre um laudo novo para esta.")
                    if not row.receiving_id:
                        self._delivery(s, receiving_id, row.product_id, row.member_id)
                        row.receiving_id = receiving_id
                self._require_whose(target, linked=bool(row.receiving_id or row.member_id), own_stock=own_stock)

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
                    details={"verdict": row.verdict, "receiving_id": row.receiving_id, "own_stock": own_stock},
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
