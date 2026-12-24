# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para gestão de entregas e colheitas de produção."""

import calendar
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from coopera.application.corrections import changed_fields, required_reason, snapshot
from coopera.application.dtos import (
    ProductionRecordCreateDTO,
    ProductionRecordDTO,
    ProductionSummaryDTO,
)
from coopera.application.member_privacy import one_cpf_check, visible_cpf
from coopera.application.session_context import SessionContext
from coopera.application.writing_turn import refuse_if_changed, writing_turn
from coopera.domain.calculations import calculate_line_amount
from coopera.domain.entities import Member, Product, ProductionRecord
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.utils.validators import parse_decimal, parse_quantity

_CORRECTABLE_LABELS = {
    "production_date": "production_date",
    "quantity": "quantity",
    "unit": "unit",
    "lot_or_location": "lot_or_location",
    "unit_price": "unit_price",
    "total_value": "total_value",
    "notes": "notes",
}
_CORRECTABLE = ("member_id", "product_id", *_CORRECTABLE_LABELS)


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
            member_cpf=visible_cpf(member_cpf),
            member_community=member_community,
            version=entity.version,
        )

    def _validated_record(
        self, dto: ProductionRecordCreateDTO, current: ProductionRecord | None = None
    ) -> tuple[ProductionRecord, Member, Product]:
        """Confere os dados da colheita; ``current`` é a colheita em correção, que pode citar inativos."""
        member = self.member_repo.get_by_id(dto.member_id)
        if not member:
            raise EntityNotFoundError(f"Cooperado com ID {dto.member_id} não encontrado.")
        if not member.is_active and (current is None or current.member_id != member.id):
            raise ValidationError(
                f"O cooperado '{member.name}' está inativo e não pode receber novos registros de produção."
            )

        product = self.product_repo.get_by_id(dto.product_id)
        if not product:
            raise EntityNotFoundError(f"Produto com ID {dto.product_id} não encontrado.")
        if not product.is_active and (current is None or current.product_id != product.id):
            raise ValidationError(
                f"O produto '{product.name}' está inativo e não pode receber novos registros de produção."
            )

        unit = (dto.unit or "").strip() or product.default_unit
        kept = current is not None and current.product_id == product.id and current.unit.casefold() == unit.casefold()
        if unit.casefold() != product.default_unit.strip().casefold() and not kept:
            # R30: sacas e quilos somados na mesma coluna; a colheita antiga em outra unidade ainda é corrigida.
            raise ValidationError(
                f"O produto '{product.name}' é medido em {product.default_unit}. Informe a quantidade nessa unidade."
            )
        check_money_date(dto.production_date, date.today(), what="da colheita")
        qty = parse_quantity(dto.quantity, exact=True)
        u_price = parse_decimal(dto.unit_price, exact=True) if dto.unit_price is not None and str(dto.unit_price).strip() != "" else None

        t_val = None
        if dto.total_value is not None and str(dto.total_value).strip() != "":
            t_val = parse_decimal(dto.total_value, exact=True)
        elif u_price is not None:
            computed_total = calculate_line_amount(qty, u_price)
            t_val = parse_decimal(computed_total)

        record = ProductionRecord(
            member_id=dto.member_id,
            product_id=dto.product_id,
            production_date=dto.production_date,
            quantity=qty,
            unit=unit,
            lot_or_location=dto.lot_or_location.strip() if dto.lot_or_location else (member.community or None),
            unit_price=u_price,
            total_value=t_val,
            notes=dto.notes.strip() if dto.notes else None,
        )
        record.validate()
        return record, member, product

    def record_production(
        self, dto: ProductionRecordCreateDTO
    ) -> ProductionRecordDTO:
        """Registra uma nova colheita ou entrega de produção do cooperado."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)

        # N08 (Inc 169), como S13 no Inc 156: com sessão autenticada, o nome vem sempre da sessão.
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        record, member, product = self._validated_record(dto)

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

    def _editable(self, record_id: str, expected_version: int | None) -> ProductionRecord:
        record = self.production_repo.get_by_id(record_id, fresh=True)
        refuse_if_changed(expected_version, record.version if record else None)
        if record is None:
            raise EntityNotFoundError("Colheita não encontrada. Atualize a tela.")
        return record

    def correct_production(
        self, record_id: str, dto: ProductionRecordCreateDTO, *, reason: str, expected_version: int | None = None
    ) -> ProductionRecordDTO:
        """Corrige uma colheita lançada errado (C7). O motivo e o valor anterior ficam na auditoria."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)
        why = required_reason(reason, what="da correção")
        with writing_turn(self.production_repo):
            record = self._editable(record_id, expected_version)
            fixed, member, product = self._validated_record(dto, current=record)
            if fixed.unit_price is None and fixed.total_value is None and not SessionContext.has_permission(
                Permission.FINANCE_READ
            ):
                # Quem não vê preço recebe o campo vazio: vazio aqui é "não mexi", e não "apague".
                fixed.unit_price, fixed.total_value = record.unit_price, record.total_value
                total = None
                if record.unit_price is not None:
                    total = fixed.quantity * record.unit_price
                elif record.total_value is not None and record.quantity > 0:  # só o total: mantém o valor por unidade
                    total = record.total_value * fixed.quantity / record.quantity
                if total is not None:
                    fixed.total_value = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            before = self._audit_snapshot(record)
            for field in _CORRECTABLE:
                setattr(record, field, getattr(fixed, field))
            changes = changed_fields(before, self._audit_snapshot(record))
            if not changes:
                raise ValidationError("Nada foi alterado. Mude algum campo ou cancele.")
            return self._save_correction(
                record, AuditAction.UPDATE, {"member": member.name, "product": product.name, "reason": why, "changes": changes}
            )

    def annul_production(self, record_id: str, *, reason: str, expected_version: int | None = None) -> None:
        """Tira das contas uma colheita que não existiu. O registro continua no banco (C7)."""
        SessionContext.require_permission(Permission.PRODUCTION_WRITE)
        why = required_reason(reason, what="da anulação")
        with writing_turn(self.production_repo):
            record = self._editable(record_id, expected_version)
            details = {"operation": "Anulação", "reason": why, **self._audit_snapshot(record)}
            record.deleted_at = datetime.now(UTC)
            self._save_correction(record, AuditAction.DELETE, details)

    def _audit_snapshot(self, record: ProductionRecord) -> dict[str, object]:
        member = self.member_repo.get_by_id(record.member_id)
        product = self.product_repo.get_by_id(record.product_id)
        return {
            "member": member.name if member else None,
            "product": product.name if product else None,
            **snapshot(record, _CORRECTABLE_LABELS),
        }

    def _save_correction(
        self, record: ProductionRecord, action: AuditAction, details: dict[str, object]
    ) -> ProductionRecordDTO:
        record.updated_at = datetime.now(UTC)
        session = self.production_repo.session
        saved = self.production_repo.update(record, commit=False)
        self.audit_repo.log(
            action=action,
            entity_name="ProductionRecord",
            entity_id=record.id,
            user=SessionContext.get_current_username(),
            user_id=SessionContext.get_current_user_id(),
            details=details,
            session=session,
        )
        return self._to_dto(saved)

    def oldest_record_date(self) -> date | None:
        """Dia do registro mais antigo, para o filtro de anos alcançar todo o histórico."""
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        return self.production_repo.oldest_record_date()

    @one_cpf_check()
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

    def get_period_summary(
        self, start_date: date, end_date: date, product_id: str | None = None
    ) -> ProductionSummaryDTO:
        """Consolida os volumes de produção e o valor econômico no período (e no produto, se pedido)."""
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        count, by_unit, total_val, unvalued = self.production_repo.get_period_summary(
            start_date, end_date, product_id
        )
        return ProductionSummaryDTO(
            start_date=start_date,
            end_date=end_date,
            total_records=count,
            volume_by_unit=by_unit,
            total_economic_value=total_val if SessionContext.has_permission(Permission.FINANCE_READ) else None,
            unvalued_records=unvalued,
        )

    def get_monthly_summary(self, year: int, month: int) -> ProductionSummaryDTO:
        """Consolida os volumes de produção de um mês civil específico."""
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        _, last_day = calendar.monthrange(year, month)
        start_date = date(year, month, 1)
        end_date = date(year, month, last_day)
        return self.get_period_summary(start_date, end_date)
