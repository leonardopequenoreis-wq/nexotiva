# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Fixação Posterior de Preço sobre Custódia / Recebimento (Trilha C — F08 / §5.3).

Permite fixação total ou parcial de preço posterior à entrega/autorização de
custódia (alinhado à ITG 2004, sem exigir preço inventado antes da fixação),
preservando memória de cálculo e gerando opcionalmente o título a pagar
`MEMBER_SETTLEMENT` na mesma transação atômica.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.custody_authorization_service import CustodyAuthorizationService
from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    PriceFixationCreateDTO,
    PriceFixationDTO,
)
from coopera.application.fixation_rules import (
    PriceBalance,
    PriceBook,
    fixations_of_authorization,
    fixed_quantity_of_member,
    fixed_quantity_of_receiving,
    released_and_priced,
)
from coopera.application.origin_rules import refuse_if_price_was_sold
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.sync.principal_station import principal_station_name
from coopera.application.title_service import TitleService
from coopera.domain.calculations import calculate_line_amount
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import (
    AuditAction,
    Permission,
    PriceFixationStatus,
    SyncStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CustodyAuthorizationModel,
    FinancialTitleModel,
    MemberModel,
    PriceFixationModel,
    ProductModel,
    ReceivingModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository
from coopera.utils.formatting import format_currency, format_date, format_quantity
from coopera.utils.validators import parse_decimal, parse_quantity

ZERO_QTY = Decimal("0.000")
ZERO_MONEY = Decimal("0.00")
_REVIEW_FIRST = (
    "Se há mais de uma correção da mesma entrega, estorne em Recebimentos a que está errada. Se há conflito em "
    "Sincronização, resolva-o. Depois fixe o preço."
)


@dataclass(frozen=True)
class _Release:
    """Liberação de custódia que terá o preço fixado, daqui ou de outra estação (que não informa a entrega)."""

    id: str
    product_id: str
    quantity: Decimal
    unit: str
    released_on: date
    receiving_id: str | None


class PriceFixationService:
    """Fixação total/parcial de preço posterior com geração opcional de título a pagar."""

    def __init__(
        self,
        title_service: TitleService | None = None,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.title_service = title_service or TitleService()
        self.audit_repo = audit_repo or AuditRepository()
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_dto(session: Session, row: PriceFixationModel) -> PriceFixationDTO:
        m = session.get(MemberModel, row.member_id)
        p = session.get(ProductModel, row.product_id)
        return PriceFixationDTO(
            id=row.id,
            command_id=row.command_id,
            member_id=row.member_id,
            member_name=m.name if m else row.member_id[:8],
            product_id=row.product_id,
            product_name=p.name if p else row.product_id[:8],
            custody_authorization_id=row.custody_authorization_id,
            receiving_id=row.receiving_id,
            fixation_date=row.fixation_date,
            fixed_quantity=Decimal(str(row.fixed_quantity)).quantize(Decimal("0.001")),
            unit=row.unit,
            unit_price=Decimal(str(row.unit_price)).quantize(Decimal("0.01")),
            gross_amount=Decimal(str(row.gross_amount)).quantize(Decimal("0.01")),
            status=row.status,
            payable_title_id=row.payable_title_id,
            reference_document=row.reference_document,
            notes=row.notes,
            recorded_by=row.recorded_by,
        )

    @staticmethod
    def _refuse_date_before(fixation: date, base: date, what: str) -> None:
        """O preço é fixado depois que o produto chegou: data anterior trocaria o mês da conta e o vencimento."""
        if fixation < base:
            raise ValidationError(f"A data da fixação não pode ser anterior à data d{what} ({format_date(base)}).")

    @staticmethod
    def _release_to_price(s: Session, authorization_id: str, member_id: str, product_id: str) -> _Release:
        """A liberação que terá o preço: a registrada aqui ou a de outra estação."""
        auth = s.get(CustodyAuthorizationModel, authorization_id)
        if auth is not None and auth.deleted_at is None:
            if auth.status != "ACTIVE":
                raise ValidationError("A autorização de custódia não está ativa.")
            owners = {auth.member_id}
            release = _Release(
                auth.id, auth.product_id, auth.quantity, auth.unit, auth.authorization_date, auth.receiving_id
            )
        else:
            found = next(
                (r for r in ReceivingRepository(session=s).releases_elsewhere() if r.id == authorization_id), None
            )
            if found is None:
                raise EntityNotFoundError(
                    "Autorização de custódia não encontrada. Se ela foi feita em outra estação, pode ter sido revogada lá."
                )
            owners = found.owners or {member_id}
            release = _Release(found.id, found.product_id, found.quantity, found.unit, found.released_on, None)
        if member_id not in owners or release.product_id != product_id:
            raise ValidationError("A autorização de custódia não pertence ao cooperado/produto da fixação.")
        return release

    def fixed_only_at(self) -> str | None:
        """Nome da Sede, quando esta estação é um posto e por isso não fixa preço. ``None`` quando fixa."""
        SessionContext.require_any_permission(
            Permission.FINANCE_READ, Permission.SALES_READ, Permission.INVENTORY_READ
        )
        with self._create_session() as s:
            return principal_station_name(s)

    def list_price_balances(self) -> dict[str, PriceBalance]:
        """Liberado, já fixado e a fixar de cada liberação, daqui e das outras estações, pelo identificador dela."""
        SessionContext.require_any_permission(
            Permission.FINANCE_READ, Permission.SALES_READ, Permission.INVENTORY_READ
        )
        with self._create_session() as s:
            return PriceBook(s).balances()

    def get_price_balance(self, release_id: str, member_id: str) -> PriceBalance | None:
        """O mesmo para uma liberação, com o cooperado que a pessoa escolheu quando ela não diz de quem é."""
        SessionContext.require_any_permission(
            Permission.FINANCE_READ, Permission.SALES_READ, Permission.INVENTORY_READ
        )
        with self._create_session() as s:
            return PriceBook(s).balance(release_id, member_id)

    def create_fixation(self, dto: PriceFixationCreateDTO) -> PriceFixationDTO:
        """Registra fixação posterior de preço (idempotente por command_id).

        DECISÃO (25/12/2026, responsável pelo produto: "Só na Sede"): o preço fixado não é sincronizado, e duas
        estações podiam fixar e pagar a mesma mercadoria. Com mais de uma estação, só a Sede fixa, inclusive nas
        liberações feitas em outra estação, que ela reconhece pelas movimentações de estoque.
        """
        SessionContext.require_any_permission(Permission.FINANCE_WRITE, Permission.SALES_WRITE)
        cmd_id = (dto.command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de fixação é obrigatório.")
        check_money_date(dto.fixation_date, date.today(), what="da fixação")
        qty = parse_quantity(dto.fixed_quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade fixada deve ser maior que zero.")
        price = parse_decimal(dto.unit_price, exact=True)
        if price <= ZERO_MONEY:
            raise ValidationError("O preço unitário fixado deve ser maior que zero.")

        gross = calculate_line_amount(qty, price)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                prior = s.execute(
                    select(PriceFixationModel).where(
                        PriceFixationModel.command_id == cmd_id,
                        PriceFixationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if (
                        prior.member_id != dto.member_id
                        or prior.product_id != dto.product_id
                        or prior.fixation_date != dto.fixation_date
                        or prior.fixed_quantity != qty
                        or prior.unit_price != price
                        or (dto.custody_authorization_id or prior.custody_authorization_id) != prior.custody_authorization_id
                        or (dto.receiving_id or prior.receiving_id) != prior.receiving_id
                    ):
                        raise ValidationError("O identificador da fixação já foi usado com outros dados.")
                    return self._to_dto(s, prior)

                principal = principal_station_name(s)
                if principal is not None:
                    raise ValidationError(
                        f"O preço é fixado em «{principal}», a estação principal. O preço fixado não é enviado às outras "
                        "estações, e o mesmo produto poderia ser pago duas vezes. A liberação feita aqui aparece lá, em "
                        f"Estoque → Custódia, depois da sincronização. Se «{principal}» se perdeu, um Administrador "
                        "revoga o dispositivo dela em Sincronização."
                    )

                member = s.get(MemberModel, dto.member_id)
                if member is None or member.deleted_at is not None:
                    raise EntityNotFoundError("Cooperado não encontrado para fixação de preço.")
                prod = s.get(ProductModel, dto.product_id)
                if prod is None or prod.deleted_at is not None:
                    raise EntityNotFoundError("Produto não encontrado para fixação de preço.")

                unit = (dto.unit or prod.default_unit or "un.").strip()[:30]
                lots = ReceivingRepository(session=s)
                lots = lots.accepted_lots(member_id=member.id, product_id=prod.id, suspended=lots.under_review())
                # R33 (23/12/2026): sem prova de produto entregue, nascia dívida de mercadoria que não existe.
                if not dto.receiving_id and not dto.custody_authorization_id:
                    raise ValidationError("Informe a liberação de custódia ou a entrega que terá o preço fixado.")

                if dto.receiving_id is not None:
                    rec = s.get(ReceivingModel, dto.receiving_id)
                    if (
                        rec is None
                        or rec.deleted_at is not None
                        or rec.member_id != member.id
                        or rec.product_id != prod.id
                    ):
                        raise ValidationError(
                            "Recebimento informado não pertence ao cooperado/produto da fixação."
                        )
                    if rec.status not in (ReceivingStatus.ACCEPTED.value, ReceivingStatus.PARTIALLY_ACCEPTED.value):
                        raise ValidationError(
                            "Esta entrega não está aceita (foi recusada, estornada ou ainda não foi conferida). Só a "
                            "entrega aceita pode ter o preço fixado."
                        )
                    if any(lot.suspended for lot in lots if lot.id == rec.id):
                        # X-09 (27/12/2026): duas correções da mesma entrega viravam duas dívidas.
                        raise ValidationError(
                            f"Não é possível fixar o preço desta entrega: ela está em conciliação. {_REVIEW_FIRST}"
                        )
                    unit = rec.unit  # S-22 (24/12/2026): a quantidade é a da entrega; não há conversão
                    self._refuse_date_before(dto.fixation_date, rec.occurred_on, "a entrega")
                    left = Decimal(str(rec.accepted_quantity or 0)) - fixed_quantity_of_receiving(s, rec.id)
                    if qty > left:
                        raise ValidationError(
                            f"A quantidade fixada ({format_quantity(qty, rec.unit)}) passa do que falta fixar "
                            f"nesta entrega ({format_quantity(max(ZERO_QTY, left), rec.unit)})."
                        )

                # Se vinculado a uma autorização de custódia, impede fixar além da quantidade autorizada
                auth = None
                if dto.custody_authorization_id:
                    auth = self._release_to_price(s, dto.custody_authorization_id, member.id, prod.id)
                    self._refuse_date_before(dto.fixation_date, auth.released_on, "a liberação")
                    existing_fixed = sum(
                        (
                            Decimal(str(r.fixed_quantity)) for r in fixations_of_authorization(s, auth.id)
                        ),
                        ZERO_QTY,
                    )
                    auth_qty = Decimal(str(auth.quantity)).quantize(Decimal("0.001"))
                    if (existing_fixed + qty) > auth_qty:
                        rem = max(ZERO_QTY, (auth_qty - existing_fixed).quantize(Decimal("0.001")))
                        raise ValidationError(
                            f"A quantidade fixada ({format_quantity(qty, auth.unit)}) excede o saldo disponível da "
                            f"autorização ({format_quantity(rem, auth.unit)})."
                        )
                    unit = auth.unit
                    released, priced = released_and_priced(s, member.id, prod.id, auth.id)
                    if qty > released - priced:
                        possible, _ = released_and_priced(s, member.id, prod.id, auth.id, in_doubt=True)
                        raise ValidationError(
                            f"Não é possível fixar {format_quantity(qty, unit)}: {member.name} tem "
                            f"{format_quantity(released, unit)} de {prod.name} liberados, e "
                            f"{format_quantity(priced, unit)} já têm preço. O preço de uma liberação que foi revogada e "
                            "feita de novo continua valendo. Se ele está errado, cancele o título dele em Financeiro, na "
                            "aba Títulos."
                            + (
                                " Outra estação liberou este produto para um nome que mais de um cooperado usa. Se essa "
                                "liberação é dele, fixe o preço por ela."
                                if possible > released else ""
                            )
                        )

                # A liberação pode não citar a entrega: só o total do cooperado mostra que é a mesma mercadoria.
                delivered = sum((Decimal(str(lot.accepted)) for lot in lots if not lot.suspended), ZERO_QTY)
                without_price = max(ZERO_QTY, delivered - fixed_quantity_of_member(s, member.id, prod.id))
                if qty > without_price and any(lot.suspended for lot in lots):
                    raise ValidationError(
                        f"Não é possível fixar {format_quantity(qty, unit)}: {member.name} tem entrega de {prod.name} em "
                        f"conciliação, que não conta. Fora ela, faltam {format_quantity(without_price, unit)} sem preço "
                        f"fixado. {_REVIEW_FIRST}"
                    )
                if qty > without_price:
                    raise ValidationError(
                        f"Não é possível fixar {format_quantity(qty, unit)}: {member.name} entregou "
                        f"{format_quantity(delivered, unit)} deste produto e só faltam "
                        f"{format_quantity(without_price, unit)} sem preço fixado. Se algum preço foi fixado por engano, "
                        "cancele o título dele em Financeiro, na aba Títulos."
                    )

                # Inc 171 (N12b). DECISÃO (13/12/2026, responsável pelo produto:
                # "Bloquear como custódia"): a fixação segue a regra do laudo da liberação da
                # custódia (Inc 122), conferida de novo agora, para pegar um laudo revisto depois da
                # autorização. Vale o recebimento informado ou o da autorização; autorização geral
                # confere todos os lotes do cooperado/produto.
                # C-05 (Inc 181): com autorização, vale o lote dela, e o recebimento informado precisa
                # ser esse lote; antes, o laudo de outro lote do mesmo cooperado/produto liberava a
                # fixação. Autorização geral confere todos os lotes, mesmo com recebimento informado.
                if (
                    auth is not None
                    and auth.receiving_id is not None
                    and dto.receiving_id is not None
                    and dto.receiving_id != auth.receiving_id
                ):
                    raise ValidationError(
                        "O recebimento informado não é o lote da autorização de custódia. "
                        "Escolha o lote autorizado ou deixe o recebimento em branco."
                    )
                CustodyAuthorizationService.ensure_lot_quality_not_rejected(
                    s,
                    member_id=member.id,
                    product_id=prod.id,
                    receiving_id=auth.receiving_id if auth is not None else dto.receiving_id,
                    blocked="a fixação de preço está bloqueada",
                )

                now = utc_now()
                fixation_id = str(uuid4())
                title_id = None
                if dto.create_payable_title:
                    due = dto.title_due_date or dto.fixation_date
                    titles = self.title_service.create_title(
                        FinancialTitleCreateDTO(
                            title_type=TitleType.PAYABLE,
                            issue_date=dto.fixation_date,
                            first_due_date=due,
                            total_amount=gross,
                            origin_type=TitleOriginType.MEMBER_SETTLEMENT,
                            origin_id=fixation_id,
                            member_id=member.id,
                            description=(
                                f"Fixação de preço: {prod.name} "
                                f"({format_quantity(qty, unit)} × {format_currency(price)})"
                            ),
                            notes=dto.reference_document or dto.notes or None,
                        ),
                        session=s,
                    )
                    title_id = titles[0].id

                row = PriceFixationModel(
                    id=fixation_id,
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    member_id=member.id,
                    product_id=prod.id,
                    custody_authorization_id=dto.custody_authorization_id,
                    receiving_id=dto.receiving_id,
                    fixation_date=dto.fixation_date,
                    fixed_quantity=qty,
                    unit=unit,
                    unit_price=price,
                    gross_amount=gross,
                    status=PriceFixationStatus.CONFIRMED.value,
                    payable_title_id=title_id,
                    reference_document=(dto.reference_document or "").strip()[:255] or None,
                    notes=(dto.notes or "").strip() or None,
                    recorded_by=operator_name,
                )
                s.add(row)
                s.flush()

                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="PriceFixation",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "member_id": member.id,
                        "product_id": prod.id,
                        "fixed_quantity": str(qty),
                        "unit_price": str(price),
                        "gross_amount": str(gross),
                        "payable_title_id": title_id,
                    },
                    session=s,
                )
                s.commit()
                return self._to_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def cancel_fixation(self, fixation_id: str, reason: str) -> PriceFixationDTO:
        """Cancela uma fixação de preço com motivo obrigatório (preservando trilha)."""
        SessionContext.require_any_permission(Permission.FINANCE_WRITE, Permission.SALES_WRITE)
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 3:
            raise ValidationError("Informe um motivo com pelo menos 3 caracteres para cancelar a fixação.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    select(PriceFixationModel).where(
                        PriceFixationModel.id == fixation_id,
                        PriceFixationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Fixação de preço não encontrada.")
                title = s.get(FinancialTitleModel, row.payable_title_id) if row.payable_title_id else None
                if title is not None and title.status != TitleStatus.CANCELLED.value:
                    # E3: sem isto a dívida continuava de pé depois de cancelado o preço.
                    raise ValidationError(
                        f"Esta fixação gerou {format_currency(Decimal(str(title.original_amount)))} a pagar ao cooperado. "
                        "Cancele o título em Financeiro, na aba Títulos: a fixação é cancelada junto."
                    )
                refuse_if_price_was_sold(s, [row], subject="Esta fixação não pode ser cancelada")

                now = utc_now()
                row.status = PriceFixationStatus.CANCELLED.value
                row.notes = clean_reason
                row.updated_at = now
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="PriceFixation",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"status": row.status, "reason": clean_reason},
                    session=s,
                )
                s.commit()
                return self._to_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def list_fixations(
        self,
        *,
        member_id: str | None = None,
        product_id: str | None = None,
        status: str | None = None,
    ) -> list[PriceFixationDTO]:
        """Lista fixações de preço registradas."""
        SessionContext.require_any_permission(
            Permission.FINANCE_READ, Permission.SALES_READ, Permission.INVENTORY_READ
        )
        with self._create_session() as s:
            stmt = select(PriceFixationModel).where(PriceFixationModel.deleted_at.is_(None))
            if member_id:
                stmt = stmt.where(PriceFixationModel.member_id == member_id)
            if product_id:
                stmt = stmt.where(PriceFixationModel.product_id == product_id)
            if status:
                stmt = stmt.where(PriceFixationModel.status == status)
            stmt = stmt.order_by(PriceFixationModel.fixation_date.desc())
            return [self._to_dto(s, r) for r in s.execute(stmt).scalars().all()]
