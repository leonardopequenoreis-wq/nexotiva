# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para gestão de entregas e colheitas de produção."""

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from coopera.application.dtos import (
    ProductionRecordCreateDTO,
    ProductionRecordDTO,
    ProductionSummaryDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.entities import ProductionRecord
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.utils.validators import parse_decimal, parse_quantity


class ProductionService:
    """Casos de uso para registro e consolidação da produção agroflorestal dos cooperados."""

    def __init__(
        self,
        production_repo: ProductionRepository | None = None,
        member_repo: MemberRepository | None = None,
        product_repo: ProductRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.production_repo = production_repo or ProductionRepository()
        self.member_repo = member_repo or MemberRepository(session=self.production_repo.session)
        self.product_repo = product_repo or ProductRepository(session=self.production_repo.session)
        self.audit_repo = audit_repo or AuditRepository(session=self.production_repo.session)

    def _to_dto(
        self,
        entity: ProductionRecord,
        *,
        member_name: str | None = None,
        member_internal_code: str | None = None,
        member_cpf: str | None = None,
        member_community: str | None = None,
        product_name: str | None = None,
    ) -> ProductionRecordDTO:
        if member_name is None:
            member = self.member_repo.get_by_id(entity.member_id)
            if member:
                member_name = member.name
                member_internal_code = member.internal_code
                member_cpf = member.cpf
                member_community = member.community
            else:
                member_name = "Cooperado Desconhecido"

        if product_name is None:
            product = self.product_repo.get_by_id(entity.product_id)
            product_name = product.name if product else "Produto Desconhecido"

        # O mesmo filtro vale para o retorno do lançamento e para a consulta.
        can_read_finance = SessionContext.has_permission(Permission.FINANCE_READ)
        return ProductionRecordDTO(
            id=entity.id,
            production_date=entity.production_date,
            member_id=entity.member_id,
            member_name=member_name,
            product_id=entity.product_id,
            product_name=product_name,
            quantity=entity.quantity,
            unit=entity.unit,
            lot_or_location=entity.lot_or_location,
            unit_price=entity.unit_price if can_read_finance else None,
            total_value=entity.total_value if can_read_finance else None,
            notes=entity.notes,
            member_internal_code=member_internal_code,
            member_cpf=member_cpf,
            member_community=member_community,
        )

    def record_production(
        self, dto: ProductionRecordCreateDTO, user: str = "administrador"
    ) -> ProductionRecordDTO:
        """Registra uma nova colheita ou entrega de produção do cooperado."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)

        # N08 (Inc 169), como S13 no Inc 156: com sessão autenticada, o nome vem sempre da sessão.
        operator_name = SessionContext.get_current_username() if SessionContext.is_authenticated() else user
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        member = self.member_repo.get_by_id(dto.member_id)
        if not member:
            raise EntityNotFoundError(f"Cooperado com ID {dto.member_id} não encontrado.")
        if not member.is_active:
            raise ValidationError(
                f"O cooperado '{member.name}' está inativo e não pode receber novos registros de produção."
            )

        product = self.product_repo.get_by_id(dto.product_id)
        if not product:
            raise EntityNotFoundError(f"Produto com ID {dto.product_id} não encontrado.")
        if not product.is_active:
            raise ValidationError(
                f"O produto '{product.name}' está inativo e não pode receber novos registros de produção."
            )

        qty = parse_quantity(dto.quantity)
        u_price = parse_decimal(dto.unit_price) if dto.unit_price is not None and str(dto.unit_price).strip() != "" else None

        t_val = None
        if dto.total_value is not None and str(dto.total_value).strip() != "":
            t_val = parse_decimal(dto.total_value)
        elif u_price is not None:
            computed_total = (qty * u_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            t_val = parse_decimal(computed_total)

        record = ProductionRecord(
            member_id=dto.member_id,
            product_id=dto.product_id,
            production_date=dto.production_date,
            quantity=qty,
            unit=dto.unit.strip() if dto.unit else product.default_unit,
            lot_or_location=dto.lot_or_location.strip() if dto.lot_or_location else (member.community or None),
            unit_price=u_price,
            total_value=t_val,
            notes=dto.notes.strip() if dto.notes else None,
        )
        record.validate()

        session = self.production_repo.session
        try:
            saved = self.production_repo.add(record, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="ProductionRecord",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "member": member.name,
                    "product": product.name,
                    "quantity": str(saved.quantity),
                    "unit": saved.unit,
                },
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        return self._to_dto(saved)

    def list_records(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        member_id: str | None = None,
        product_id: str | None = None,
        lot_or_location: str | None = None,
    ) -> list[ProductionRecordDTO]:
        """Lista registros de produção filtrados."""
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        records = self.production_repo.list_records(
            start_date=start_date,
            end_date=end_date,
            member_id=member_id,
            product_id=product_id,
            lot_or_location=lot_or_location,
        )
        if not records:
            return []
        members_by_id = {m.id: m for m in self.member_repo.list_all(include_inactive=True)}
        products_by_id = {p.id: p.name for p in self.product_repo.list_all(include_inactive=True)}
        result: list[ProductionRecordDTO] = []
        for r in records:
            mem = members_by_id.get(r.member_id)
            result.append(
                self._to_dto(
                    r,
                    member_name=mem.name if mem else "Cooperado Desconhecido",
                    member_internal_code=mem.internal_code if mem else None,
                    member_cpf=mem.cpf if mem else None,
                    member_community=mem.community if mem else None,
                    product_name=products_by_id.get(r.product_id, "Produto Desconhecido"),
                )
            )
        return result

    def get_period_summary(self, start_date: date, end_date: date) -> ProductionSummaryDTO:
        """Consolida os volumes de produção e o valor econômico no período."""
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        count, by_unit, total_val = self.production_repo.get_period_summary(start_date, end_date)
        return ProductionSummaryDTO(
            start_date=start_date,
            end_date=end_date,
            total_records=count,
            volume_by_unit=by_unit,
            total_economic_value=total_val if SessionContext.has_permission(Permission.FINANCE_READ) else None,
        )

    def get_monthly_summary(self, year: int, month: int) -> ProductionSummaryDTO:
        """Consolida os volumes de produção de um mês civil específico."""
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        _, last_day = calendar.monthrange(year, month)
        start_date = date(year, month, 1)
        end_date = date(year, month, last_day)
        return self.get_period_summary(start_date, end_date)
