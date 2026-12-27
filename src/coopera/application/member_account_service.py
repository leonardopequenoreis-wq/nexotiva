# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Conta Operacional Individual do Cooperado (I2.3 — F07 / CND05).

Consolida em uma visão explicável e conciliável por origem:
- Entregas físicas aceitas em custódia (receivings);
- Títulos a pagar ao cooperado (obrigações, adiantamentos/baixas parciais e saldo aberto);
- Títulos a receber do cooperado (contribuições reconhecidas, descontos autorizados);
- Apurações de contribuição com percentual aplicado e documento de referência;
- Operações comerciais mediadas (e particulares apenas quando explicitamente autorizado).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.commercial_operation_service import CommercialOperationService
from coopera.application.contribution_service import ContributionService
from coopera.application.dtos import (
    FinancialTitleDTO,
    MemberAccountStatementDTO,
    MemberCustodyDeliveryItemDTO,
    MemberOpenMattersDTO,
)
from coopera.application.price_fixation_service import PriceFixationService
from coopera.application.private_cash import hidden_private_title_ids, private_title_ids
from coopera.application.receiving_service import ReceivingService
from coopera.application.session_context import SessionContext
from coopera.application.sync.principal_station import principal_station_name
from coopera.application.title_service import TitleService
from coopera.domain.entities import ensure_utc
from coopera.domain.exceptions import EntityNotFoundError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import (
    ContributionAssessmentStatus,
    Permission,
    PriceFixationStatus,
    TitleStatus,
    TitleType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CommercialOperationModel,
    ContributionAssessmentModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    MemberModel,
    PriceFixationModel,
    ProductModel,
    ReceivingModel,
)
from coopera.utils.formatting import (
    format_count,
    format_currency,
    format_date,
    format_quantity,
    plural,
)

ZERO = Decimal("0.00")


def _local_day(moment: datetime) -> date:
    return ensure_utc(moment).astimezone().date()


class MemberAccountService:
    """Consolidação explicável da conta operacional individual do cooperado."""

    def __init__(self, session_factory: Callable[[], Session] | None = None):
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _position_at_period_end(
        s: Session, titles: list[FinancialTitleDTO], start_date: date | None, end_date: date | None
    ) -> tuple[list[FinancialTitleDTO], list[str]]:
        """Títulos do período com o valor baixado até o fim dele, e os que foram cancelados depois.

        Fórmula, por título: baixado = soma das baixas até ``end_date`` - soma dos estornos até ``end_date``.
        Entram os emitidos no período e os anteriores que ainda tinham saldo no início dele ou tiveram baixa
        ou estorno durante ele.

        C3 (22/12/2026): filtrar só pela emissão escondia a dívida anterior em aberto, e usar o valor
        baixado de hoje mostrava em novembro um pagamento feito em dezembro.
        L-04/S-05 (24/12/2026): o estorno reabre a dívida dentro do período, e ela sumia do extrato. O título
        cancelado nunca entra na soma: cancelar é corrigir, e o certo costuma ser lançado de novo com a mesma
        data; somar os dois dobraria a dívida. O que foi cancelado depois do período é dito à parte, para
        explicar a diferença de um extrato já entregue. Depois de cancelado, o título não é mais alterado,
        então ``updated_at`` guarda esse dia.
        """
        if (start_date is None and end_date is None) or not titles:
            return titles, []
        settled: dict[str, Decimal] = {}
        settled_before: dict[str, Decimal] = {}
        moved: set[str] = set()  # baixa ou estorno dentro do período
        rows = s.execute(
            select(
                FinancialTitleSettlementModel.title_id, FinancialTitleSettlementModel.settlement_date,
                FinancialTitleSettlementModel.amount, FinancialTitleSettlementModel.is_reversal,
            )
            .join(FinancialTitleModel, FinancialTitleModel.id == FinancialTitleSettlementModel.title_id)
            .where(
                FinancialTitleModel.member_id == titles[0].member_id,
                FinancialTitleSettlementModel.deleted_at.is_(None),
            )
        )
        for title_id, day, amount, is_reversal in rows:
            value = -amount if is_reversal else amount
            if end_date is None or day <= end_date:
                settled[title_id] = settled.get(title_id, ZERO) + value
                if start_date is None or day >= start_date:
                    moved.add(title_id)
            if start_date is not None and day < start_date:
                settled_before[title_id] = settled_before.get(title_id, ZERO) + value
        cancelled_on = {
            title_id: _local_day(moment) for title_id, moment in s.execute(
                select(FinancialTitleModel.id, FinancialTitleModel.updated_at).where(
                    FinancialTitleModel.member_id == titles[0].member_id,
                    FinancialTitleModel.status == TitleStatus.CANCELLED.value,
                )
            )
        }
        result, cancelled_later = [], []
        for title in titles:
            gone = cancelled_on.get(title.id)
            if start_date is not None and title.issue_date < start_date and (
                (gone is not None and gone < start_date)
                or (settled_before.get(title.id, ZERO) >= title.original_amount and title.id not in moved)
            ):
                continue
            if gone is not None and end_date is not None and gone > end_date:
                cancelled_later.append(
                    f"{title.description}, {format_currency(title.original_amount)}, cancelado em {format_date(gone)}"
                )
            if gone is None:
                paid = settled.get(title.id, ZERO).quantize(Decimal("0.01"))
                status = (
                    TitleStatus.SETTLED
                    if paid >= title.original_amount
                    else TitleStatus.PARTIALLY_SETTLED if paid > ZERO else TitleStatus.OPEN
                )
                result.append(replace(title, settled_amount=paid, status=status))
            else:
                result.append(title)
        return result, cancelled_later

    def open_matters(self, member_id: str) -> MemberOpenMattersDTO:
        """O que o cooperado ainda tem guardado ou em aberto, para avisar antes de inativar.

        DECISÃO D3 (23/12/2026): avisar com os valores e pedir confirmação, sem proibir.
        """
        SessionContext.require_permission(Permission.MEMBER_READ)
        if not (
            SessionContext.has_permission(Permission.RECEIVING_DECIDE)
            and SessionContext.has_permission(Permission.FINANCE_READ)
        ):
            return MemberOpenMattersDTO((
                "Seu perfil não mostra tudo o que está guardado ou em aberto no nome dele. Confira com o Gestor antes.",
            ))
        with self._create_session() as s:
            lines = []
            lots = ReceivingService.decided_lots_of_member(s, member_id)
            products = {
                receipt_id: (product_id, name)
                for receipt_id, product_id, name in s.execute(
                    select(ReceivingModel.id, ProductModel.id, ProductModel.name)
                    .join(ProductModel, ProductModel.id == ReceivingModel.product_id)
                    .where(ReceivingModel.member_id == member_id)
                )
            }
            stored: dict[tuple[str, str], Decimal] = {}
            unpriced: dict[tuple[str, str], Decimal] = {}
            labels: dict[tuple[str, str], tuple[str, str]] = {}
            for lot in lots:
                product_id, name = products.get(lot.id, (lot.product_name, lot.product_name))
                key = (product_id, lot.unit.strip().casefold())
                labels[key] = (name, lot.unit.strip())
                stored[key] = stored.get(key, Decimal("0.000")) + lot.custody_balance
                unpriced[key] = unpriced.get(key, Decimal("0.000")) + lot.released_quantity
            for product_id, unit, fixed in s.execute(
                select(PriceFixationModel.product_id, PriceFixationModel.unit, PriceFixationModel.fixed_quantity).where(
                    PriceFixationModel.member_id == member_id,
                    PriceFixationModel.deleted_at.is_(None),
                    PriceFixationModel.status == PriceFixationStatus.CONFIRMED.value,
                )
            ):
                key = (product_id, unit.strip().casefold())
                if key in unpriced:
                    unpriced[key] -= fixed
            principal = principal_station_name(s)
            no_price = (
                "liberados para venda sem preço fixado" if principal is None
                else f"liberados para venda (o preço é fixado em «{principal}»; confira lá)"
            )
            for totals, state in ((stored, "guardados em custódia"), (unpriced, no_price)):
                for key in sorted(totals, key=labels.__getitem__):
                    if totals[key] > ZERO:
                        name, unit = labels[key]
                        lines.append(f"{format_quantity(totals[key], unit)} de {name} {state}")
            waiting = s.scalar(
                select(func.count()).select_from(ReceivingModel).where(
                    ReceivingModel.member_id == member_id,
                    ReceivingModel.deleted_at.is_(None),
                    ReceivingModel.status == ReceivingStatus.PENDING.value,
                )
            )
            if waiting:
                lines.append(f"{format_count(waiting)} {plural(waiting, 'entrega', 'entregas')} por conferir")
            hidden = hidden_private_title_ids(s)
            owed = {TitleType.PAYABLE.value: ZERO, TitleType.RECEIVABLE.value: ZERO}
            for title in s.scalars(
                select(FinancialTitleModel).where(
                    FinancialTitleModel.member_id == member_id,
                    FinancialTitleModel.deleted_at.is_(None),
                    FinancialTitleModel.status != TitleStatus.CANCELLED.value,
                )
            ):
                if title.id not in hidden:
                    owed[title.title_type] += max(ZERO, title.original_amount - title.settled_amount)
            if owed[TitleType.PAYABLE.value]:
                lines.append(f"{format_currency(owed[TitleType.PAYABLE.value])} que a cooperativa ainda deve a ele")
            if owed[TitleType.RECEIVABLE.value]:
                lines.append(f"{format_currency(owed[TitleType.RECEIVABLE.value])} que ele ainda deve à cooperativa")
            assessed = s.scalars(
                select(ContributionAssessmentModel).where(
                    ContributionAssessmentModel.member_id == member_id, ContributionAssessmentModel.deleted_at.is_(None)
                )
            )
            uncharged = sum(
                (
                    row.computed_amount for row in ContributionService.assessment_dtos(s, list(assessed))
                    if row.status == ContributionAssessmentStatus.CALCULATED
                    or (row.status == ContributionAssessmentStatus.RECOGNIZED and row.title_id is None)
                ),
                ZERO,
            )
            if uncharged:
                lines.append(f"{format_currency(uncharged)} de contribuição ainda não cobrada")
            return MemberOpenMattersDTO(tuple(lines))

    def get_member_account_statement(
        self,
        member_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        *,
        include_private: bool = False,
        session: Session | None = None,
    ) -> MemberAccountStatementDTO:
        """Apura a posição operacional individual do cooperado no período."""
        SessionContext.require_permission(Permission.MEMBER_READ)
        SessionContext.require_permission(Permission.FINANCE_READ)
        if include_private:
            SessionContext.require_permission(Permission.PRIVATE_MEMBER_READ)
        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            member = s.get(MemberModel, member_id)
            if member is None or member.deleted_at is not None:
                raise EntityNotFoundError("Cooperado não encontrado para consulta de conta operacional.")

            # 1. Entregas físicas em custódia aceitas
            rec_stmt = (
                select(ReceivingModel)
                .where(
                    ReceivingModel.member_id == member.id,
                    ReceivingModel.deleted_at.is_(None),
                    ReceivingModel.status.in_(
                        [ReceivingStatus.ACCEPTED.value, ReceivingStatus.PARTIALLY_ACCEPTED.value]
                    ),
                )
                .order_by(ReceivingModel.occurred_on.desc(), ReceivingModel.created_at.desc())
            )
            if start_date is not None:
                rec_stmt = rec_stmt.where(ReceivingModel.occurred_on >= start_date)
            if end_date is not None:
                rec_stmt = rec_stmt.where(ReceivingModel.occurred_on <= end_date)
            custody_deliveries = [
                MemberCustodyDeliveryItemDTO(
                    receipt_id=r.id,
                    occurred_on=r.occurred_on,
                    product_name=r.product_name,
                    origin_description=r.origin_description,
                    accepted_quantity=Decimal(str(r.accepted_quantity or Decimal("0.000"))).quantize(Decimal("0.001")),
                    unit=r.unit,
                )
                for r in s.execute(rec_stmt).scalars().all()
            ]

            # 2. Títulos financeiros do cooperado (excluindo cancelados nos totais abertos)
            title_stmt = (
                select(FinancialTitleModel)
                .where(
                    FinancialTitleModel.member_id == member.id,
                    FinancialTitleModel.deleted_at.is_(None),
                )
                .order_by(FinancialTitleModel.due_date.asc(), FinancialTitleModel.installment_number.asc())
            )
            if end_date is not None:
                title_stmt = title_stmt.where(FinancialTitleModel.issue_date <= end_date)
            # Inc 167: mesma regra das apurações particulares. C-01 (Inc 179): sem particulares, ficam
            # de fora para todos, como nas seções 3 e 4; antes só a falta de permissão tirava o título.
            hidden = hidden_private_title_ids(s) if include_private else private_title_ids(s)
            all_titles = [
                TitleService._to_title_dto(t)
                for t in s.execute(title_stmt).scalars().all()
                if t.id not in hidden
            ]

            all_titles, later_cancellations = self._position_at_period_end(s, all_titles, start_date, end_date)

            payable_titles = [t for t in all_titles if t.title_type == TitleType.PAYABLE]
            receivable_titles = [t for t in all_titles if t.title_type == TitleType.RECEIVABLE]

            active_pay = [t for t in payable_titles if t.status != TitleStatus.CANCELLED]
            active_rec = [t for t in receivable_titles if t.status != TitleStatus.CANCELLED]

            total_pay_orig = sum((t.original_amount for t in active_pay), ZERO).quantize(Decimal("0.01"))
            total_pay_set = sum((t.settled_amount for t in active_pay), ZERO).quantize(Decimal("0.01"))
            total_pay_open = sum((t.remaining_amount for t in active_pay), ZERO).quantize(Decimal("0.01"))

            total_rec_orig = sum((t.original_amount for t in active_rec), ZERO).quantize(Decimal("0.01"))
            total_rec_set = sum((t.settled_amount for t in active_rec), ZERO).quantize(Decimal("0.01"))
            total_rec_open = sum((t.remaining_amount for t in active_rec), ZERO).quantize(Decimal("0.01"))

            # 3. Apurações de contribuição do cooperado
            c_stmt = (
                select(ContributionAssessmentModel)
                .where(
                    ContributionAssessmentModel.member_id == member.id,
                    ContributionAssessmentModel.deleted_at.is_(None),
                )
                .order_by(ContributionAssessmentModel.operation_date.desc())
            )
            if not include_private:  # S01 (Inc 152): mesma regra da seção 4
                c_stmt = c_stmt.where(ContributionAssessmentModel.modality != "PRIVATE_MEMBER")
            if start_date is not None:
                c_stmt = c_stmt.where(ContributionAssessmentModel.operation_date >= start_date)
            if end_date is not None:
                c_stmt = c_stmt.where(ContributionAssessmentModel.operation_date <= end_date)
            assessed = list(s.execute(c_stmt).scalars())
            contributions = (
                ContributionService.assessment_dtos(s, assessed) if end_date is None
                else ContributionService().assessment_dtos_on(s, assessed, end_date)
            )
            total_contrib = sum(
                (c.computed_amount for c in contributions if c.status.value != "CANCELLED"),
                ZERO,
            ).quantize(Decimal("0.01"))

            # 4. Operações comerciais mediadas (particulares somente se include_private=True)
            op_stmt = select(CommercialOperationModel).where(
                CommercialOperationModel.member_id == member.id,
                CommercialOperationModel.deleted_at.is_(None),
            )
            if not include_private:
                op_stmt = op_stmt.where(CommercialOperationModel.modality != "PRIVATE_MEMBER")
            if start_date is not None:
                op_stmt = op_stmt.where(CommercialOperationModel.operation_date >= start_date)
            if end_date is not None:
                op_stmt = op_stmt.where(CommercialOperationModel.operation_date <= end_date)
            op_stmt = op_stmt.order_by(CommercialOperationModel.operation_date.desc())
            commercial_ops = [
                CommercialOperationService._to_dto(o) for o in s.execute(op_stmt).scalars().all()
            ]

            # 5. Fixações de preço do cooperado (A05 etapa 1, Inc 125)
            #    total_fixed_amount = soma de gross_amount das fixações CONFIRMED do período.
            fx_stmt = select(PriceFixationModel).where(
                PriceFixationModel.member_id == member.id,
                PriceFixationModel.deleted_at.is_(None),
            )
            if start_date is not None:
                fx_stmt = fx_stmt.where(PriceFixationModel.fixation_date >= start_date)
            if end_date is not None:
                fx_stmt = fx_stmt.where(PriceFixationModel.fixation_date <= end_date)
            fx_stmt = fx_stmt.order_by(PriceFixationModel.fixation_date.desc(), PriceFixationModel.created_at.desc())
            price_fixations = [PriceFixationService._to_dto(s, f) for f in s.execute(fx_stmt).scalars().all()]
            total_fixed = sum(
                (f.gross_amount for f in price_fixations if f.status == PriceFixationStatus.CONFIRMED.value),
                ZERO,
            ).quantize(Decimal("0.01"))

            net_payable = (total_pay_open - total_rec_open).quantize(Decimal("0.01"))
            return MemberAccountStatementDTO(
                member_id=member.id,
                member_name=member.name,
                start_date=start_date,
                end_date=end_date,
                custody_deliveries=custody_deliveries,
                payable_titles=payable_titles,
                receivable_titles=receivable_titles,
                contributions=contributions,
                commercial_operations=commercial_ops,
                total_payable_original=total_pay_orig,
                total_payable_settled=total_pay_set,
                total_payable_open=total_pay_open,
                total_receivable_original=total_rec_orig,
                total_receivable_settled=total_rec_set,
                total_receivable_open=total_rec_open,
                total_contributions_assessed=total_contrib,
                net_payable_balance=net_payable,
                price_fixations=price_fixations,
                total_fixed_amount=total_fixed,
                later_cancellations=later_cancellations,
            )
        finally:
            if not is_external:
                s.close()
