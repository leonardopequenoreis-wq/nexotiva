# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Apuração automática da contribuição na entrega aceita (A05, etapa 5 — regra R2).

A entrega aceita é o evento de apuração; antes dela, o valor é só previsão (``preview_contribution``,
nada gravado). Base = quantidade aceita × preço confirmado (2 casas, meio para cima); a contribuição
usa a política vigente na data da entrega e grava a versão usada.

- **Operação mediada** (Q2): ``register_operation_delivery`` registra entregue/aceito/recusado; cada
  entrega com aceite apura a contribuição do cooperado da operação. Sem preço → pendente de preço,
  concluída depois por ``confirm_operation_delivery_price`` com a política gravada.
- **Venda da cooperativa** (Q1): só apura a parte aceita com **origem identificada** (autorização de
  custódia ou fixação do próprio cooperado), registrada antes da primeira entrega do item. O que
  passa das origens fica como "origem não identificada" e não é apurado.

Apuração ≠ exigibilidade ≠ pagamento: nada nasce reconhecido, retido, pago nem com título.
A apuração automática é efeito do aceite: não exige permissão financeira de quem registra a entrega.
Os identificadores das apurações derivam da entrega (e da origem), então repetir comandos não duplica.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal
from fractions import Fraction
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.contribution_service import (
    MANUAL_OPERATION_TYPE,
    assess_in_session,
    complete_pending_price_in_session,
    compute_contribution,
    copy_assessment_with_base,
    resolve_policy_in_session,
)
from coopera.application.dtos import (
    CommercialOperationDeliveryCreateDTO,
    CommercialOperationDeliveryDTO,
    ContributionPreviewDTO,
    MissingOriginDTO,
    OriginProofDTO,
    SaleAtOnceDTO,
    SaleCreateDTO,
    SaleItemOriginDTO,
    SaleItemOriginStatusDTO,
)
from coopera.application.origin_rules import (
    OriginBalance,
    accepted_shares,
    last_logged_at,
    left_at_once,
    origin_balance,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import sale_calendar_date, utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.value_objects import (
    AuditAction,
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    CustodyAuthorizationStatus,
    Permission,
    PriceFixationStatus,
    SaleDeliveryType,
    SaleStatus,
    SyncStatus,
    TitleStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CommercialOperationDeliveryModel,
    CommercialOperationModel,
    ContributionAssessmentModel,
    CustodyAuthorizationModel,
    FinancialTitleModel,
    MemberModel,
    PriceFixationModel,
    ProductModel,
    SaleDeliveryModel,
    SaleItemMemberOriginModel,
    SaleItemModel,
    SaleModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.formatting import format_currency, format_date, format_quantity
from coopera.utils.validators import parse_decimal, parse_quantity

ZERO_QTY = Decimal("0.000")
ZERO = Decimal("0.00")
SALE_DELIVERY_OPERATION_TYPE = "SaleDelivery"
OPERATION_DELIVERY_TYPE = "CommercialOperationDelivery"
SOLD_AT_ONCE = (
    "Esta venda já saiu inteira do estoque, sem entrega registrada. A contribuição só é apurada no aceite de uma "
    "entrega, por isso a origem não pode ser informada. Se o produto é de cooperado, cancele a venda e registre de novo "
    "com \"Entregar depois, em partes\" marcado."
)

NO_PRICE = (
    "Este item foi vendido por R$ 0,00, e a contribuição é um percentual do preço. Se foi doação, entregue sem informar "
    "a origem. Se faltou o preço, cancele a venda e registre de novo com o valor certo."
)


def _q3(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.001"))


def derived_command_id(label: str, *parts: str) -> str:
    """UUID v4 estável derivado da entrega (e da origem): a mesma entrega gera sempre a mesma apuração."""
    digest = sha256(":".join(("nexotiva", label, *parts)).encode()).digest()[:16]
    return str(UUID(bytes=digest, version=4))


def _base(quantity: Decimal | Fraction, unit_price: Decimal | None) -> Decimal | None:
    """Base = quantidade aceita × preço confirmado (2 casas, meio para cima); sem preço, None."""
    if unit_price is None or unit_price <= ZERO:
        return None
    exact = Fraction(quantity) * Fraction(unit_price)
    return (Decimal(exact.numerator) / Decimal(exact.denominator)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _kilos(quantity: Fraction, rounding: str = ROUND_HALF_UP) -> Decimal:
    return (Decimal(quantity.numerator) / Decimal(quantity.denominator)).quantize(Decimal("0.001"), rounding=rounding)


def _origins(s: Session, sale_item_id: str) -> list[SaleItemMemberOriginModel]:
    return list(
        s.execute(
            select(SaleItemMemberOriginModel)
            .where(
                SaleItemMemberOriginModel.sale_item_id == sale_item_id,
                SaleItemMemberOriginModel.deleted_at.is_(None),
            )
            .order_by(SaleItemMemberOriginModel.created_at, SaleItemMemberOriginModel.id)
        ).scalars()
    )


def _has_delivery(s: Session, sale_item_id: str) -> bool:
    """Depois da primeira entrega do item, a origem não pode mais ser informada."""
    return s.scalar(
        select(SaleDeliveryModel.id)
        .where(SaleDeliveryModel.sale_item_id == sale_item_id, SaleDeliveryModel.deleted_at.is_(None))
        .limit(1)
    ) is not None


def _live_assessments(s: Session, delivery_id: str) -> list[ContributionAssessmentModel]:
    return list(
        s.execute(
            select(ContributionAssessmentModel).where(
                ContributionAssessmentModel.operation_type == SALE_DELIVERY_OPERATION_TYPE,
                ContributionAssessmentModel.operation_id == delivery_id,
                ContributionAssessmentModel.status != ContributionAssessmentStatus.CANCELLED.value,
                ContributionAssessmentModel.deleted_at.is_(None),
            )
        ).scalars()
    )


def _origin_by_command(s: Session, delivery_id: str, origins: list[SaleItemMemberOriginModel]) -> dict[str, str]:
    """De qual origem veio cada apuração da entrega (o identificador dela deriva das duas)."""
    result = {}
    for origin in origins:
        attempt = 1
        command_id = derived_command_id("sale-delivery-origin", delivery_id, origin.id)
        while s.execute(
            select(ContributionAssessmentModel.id).where(ContributionAssessmentModel.command_id == command_id)
        ).first():
            result[command_id] = origin.id
            attempt += 1
            command_id = derived_command_id("sale-delivery-origin", delivery_id, origin.id, str(attempt))
    return result


def _assessment_command_id(s: Session, delivery_id: str, origin_id: str) -> str:
    """Identificador da apuração; aceite refeito depois de desfeito ganha outro, e a cancelada fica guardada."""
    command_id, attempt = derived_command_id("sale-delivery-origin", delivery_id, origin_id), 1
    while s.execute(
        select(ContributionAssessmentModel.id).where(
            ContributionAssessmentModel.command_id == command_id,
            ContributionAssessmentModel.status == ContributionAssessmentStatus.CANCELLED.value,
        )
    ).first():
        attempt += 1
        command_id = derived_command_id("sale-delivery-origin", delivery_id, origin_id, str(attempt))
    return command_id


def _cancel_uncharged(
    s: Session, row: ContributionAssessmentModel, *, before: str, audit_repo: AuditRepository,
    operator_name: str | None, operator_id: str | None,
) -> None:
    """Cancela a apuração; se ela já foi cobrada ou retida, recusa e diz o que fazer ``before`` de continuar."""
    which = (
        f"A contribuição de {format_currency(Decimal(str(row.computed_amount)))} da entrega de "
        f"{format_date(row.operation_date)}"
    )
    if row.status == ContributionAssessmentStatus.RETAINED.value:
        raise ValidationError(
            f"{which} já foi retida no acerto com o cooperado. Use \"Estornar Retenção\" em "
            f"Títulos antes de {before}."
        )
    title = s.get(FinancialTitleModel, row.title_id) if row.title_id else None
    if title is not None and title.status != TitleStatus.CANCELLED.value:
        raise ValidationError(
            f"{which} já foi cobrada do cooperado. Em Títulos, estorne o que ele já pagou e "
            f"cancele a cobrança antes de {before}."
        )
    previous = row.status
    row.status = ContributionAssessmentStatus.CANCELLED.value
    row.updated_at = utc_now()
    row.version += 1
    audit_repo.log(
        action=AuditAction.UPDATE,
        entity_name="ContributionAssessment",
        entity_id=row.id,
        user=operator_name,
        user_id=operator_id,
        details={"previous_status": previous, "status": row.status, "modality": row.modality,
                 "sale_delivery_id": row.operation_id},
        session=s,
    )


def cancel_sale_delivery_assessments(
    s: Session, delivery: SaleDeliveryModel, *, audit_repo: AuditRepository, operator_name: str | None, operator_id: str | None
) -> None:
    """Cancela a contribuição de um aceite desfeito; recusa se ela já foi cobrada ou retida.

    A origem é repartida na ordem dos aceites (``assess_sale_delivery_acceptance``). Por isso só o último
    aceite do item se desfaz: refazer um do meio cobraria duas vezes da mesma origem.
    """

    def when(row: SaleDeliveryModel) -> tuple:
        return last_logged_at(s, row), row.id

    if _origins(s, delivery.sale_item_id):
        later = [
            row
            for row in s.execute(
                select(SaleDeliveryModel).where(
                    SaleDeliveryModel.sale_item_id == delivery.sale_item_id,
                    SaleDeliveryModel.id != delivery.id,
                    SaleDeliveryModel.accepted_quantity > 0,
                    SaleDeliveryModel.deleted_at.is_(None),
                )
            ).scalars()
            if when(row) > when(delivery)
        ]
        if later:
            last = max(later, key=when)
            raise ValidationError(
                "A contribuição segue a ordem dos aceites. Desfaça primeiro o aceite mais recente deste item: a "
                f"entrega de {format_quantity(_q3(last.quantity), last.unit)} em {format_date(last.delivery_date)}."
            )
    for row in _live_assessments(s, delivery.id):
        _cancel_uncharged(
            s, row, before="desfazer o aceite",
            audit_repo=audit_repo, operator_name=operator_name, operator_id=operator_id,
        )


def reduce_contribution_on_return(
    s: Session, item: SaleItemModel, *, audit_repo: AuditRepository, operator_name: str | None, operator_id: str | None
) -> None:
    """Refaz, na transação da devolução, as contribuições do item sobre o que ficou com o comprador.

    DECISÃO D1 (23/12/2026, responsável pelo produto): a contribuição cai na proporção devolvida, e o valor
    da venda não muda. A apuração é um retrato: a antiga é cancelada e outra, menor, nasce com a mesma regra
    e o mesmo percentual. Fórmula: base = quilos restantes da origem na entrega × preço.
    """
    origins = _origins(s, item.id)
    if not origins:
        return
    who = {"audit_repo": audit_repo, "operator_name": operator_name, "operator_id": operator_id}
    shares = accepted_shares(s, item, origins)
    price = Decimal(str(item.unit_price)).quantize(Decimal("0.01"))
    for delivery_id in shares.left:
        origin_of = _origin_by_command(s, delivery_id, origins)
        for row in _live_assessments(s, delivery_id):
            share = shares.charged.get((delivery_id, origin_of.get(row.command_id, "")), Fraction(0))
            base = _base(share, price) or ZERO
            current = Decimal(str(row.base_amount)).quantize(Decimal("0.01"))
            if share > 0 and base >= current:  # a devolução nunca aumenta a contribuição
                continue
            _cancel_uncharged(s, row, before="registrar a devolução", **who)
            if share <= 0:
                continue
            s.flush()
            copy_assessment_with_base(
                s, row, base,
                command_id=_assessment_command_id(s, delivery_id, origin_of[row.command_id]),
                notes=f"Depois da devolução: {format_quantity(_kilos(share), item.unit)} com origem identificada.",
                **who,
            )


def assess_sale_delivery_acceptance(
    s: Session,
    *,
    delivery_id: str,
    sale_item_id: str,
    accepted: Decimal,
    delivery_date: date,
    device_id: str,
    audit_repo: AuditRepository,
    operator_name: str | None,
    operator_id: str | None,
) -> None:
    """Apura, na transação do aceite, a parte aceita coberta pelas origens identificadas do item.

    As origens são consumidas na ordem em que foram registradas (primeira a entrar, primeira a ser
    usada), depois do que as outras entregas já ocupam (``accepted_shares``).
    DECISÃO (11/12/2026, responsável pelo produto: "Manter ordem de registro"): com várias origens
    no mesmo item, a divisão segue a ordem de registro das origens.
    """
    if accepted <= ZERO_QTY:
        return
    origins = _origins(s, sale_item_id)
    if not origins:
        return
    item = s.get(SaleItemModel, sale_item_id)
    unit_price = Decimal(str(item.unit_price)).quantize(Decimal("0.01"))
    shares = accepted_shares(s, item, origins, accepting=delivery_id)
    for origin in origins:
        share = shares.charged.get((delivery_id, origin.id), Fraction(0))
        if share <= 0:
            continue
        assess_in_session(
            s,
            device_id=device_id,
            audit_repo=audit_repo,
            operator_name=operator_name,
            operator_id=operator_id,
            command_id=_assessment_command_id(s, delivery_id, origin.id),
            modality=CommercialModality.COOP_LED,
            operation_type=SALE_DELIVERY_OPERATION_TYPE,
            operation_id=delivery_id,
            member_id=origin.member_id,
            operation_date=delivery_date,
            # Preço zero numa venda é o preço dela, e não um preço por confirmar: a contribuição é de R$ 0,00.
            base_amount=_base(share, unit_price) or ZERO,
            notes=f"Entrega aceita: {_kilos(share)} {origin.unit} com origem identificada.",
        )


class AutomaticContributionService:
    """Origem identificada, entregas aceitas das operações mediadas e previsão de contribuição."""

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

    # ------------------------------------------------------------------ previsão
    def preview_contribution(
        self, modality: CommercialModality, operation_date: date, base_amount: Decimal | str
    ) -> ContributionPreviewDTO:
        """Previsão (não gravada) da contribuição; sem política, não há valor previsto."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        if type(operation_date) is not date:
            raise ValidationError("Informe uma data válida para a previsão.")
        base = parse_decimal(base_amount, exact=True)
        with self._create_session() as s:
            state, policy = resolve_policy_in_session(s, modality, operation_date)
        rate = policy.rate_percent if policy is not None else None
        return ContributionPreviewDTO(
            policy_state=state,
            applied_rate_percent=rate,
            estimated_amount=None if policy is None else compute_contribution(base, rate),
            policy_name=policy.name if policy is not None else None,
        )

    # ------------------------------------------------------------------ venda da cooperativa
    @staticmethod
    def _origin_dto(row: SaleItemMemberOriginModel) -> SaleItemOriginDTO:
        return SaleItemOriginDTO(
            id=row.id,
            command_id=row.command_id,
            sale_item_id=row.sale_item_id,
            member_id=row.member_id,
            quantity=_q3(row.quantity),
            unit=row.unit,
            custody_authorization_id=row.custody_authorization_id,
            price_fixation_id=row.price_fixation_id,
        )

    def register_sale_item_origin(
        self,
        *,
        command_id: str,
        sale_item_id: str,
        member_id: str,
        quantity: Decimal | str,
        custody_authorization_id: str | None = None,
        price_fixation_id: str | None = None,
        notes: str = "",
    ) -> SaleItemOriginDTO:
        """Registra de qual cooperado vem parte do item de venda (idempotente por ``command_id``).

        Exige prova: autorização de custódia ou fixação do próprio cooperado, do mesmo produto.
        Só antes da primeira entrega do item, para que a apuração nunca seja retroativa.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        cmd_id = (command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de origem é obrigatório.")
        try:
            qty = parse_quantity(quantity, exact=True)
        except ValueError as exc:
            raise ValidationError("Informe uma quantidade válida para a origem.") from exc
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade da origem deve ser maior que zero.")
        if not custody_authorization_id and not price_fixation_id:
            raise ValidationError(
                "Informe a autorização de custódia ou fixação de preço que mostra de qual cooperado veio o produto."
            )
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()
                prior = s.execute(
                    select(SaleItemMemberOriginModel).where(SaleItemMemberOriginModel.command_id == cmd_id)
                ).scalar_one_or_none()
                if prior is not None:
                    if (
                        prior.deleted_at is not None
                        or prior.sale_item_id != sale_item_id
                        or prior.member_id != member_id
                        or _q3(prior.quantity) != qty
                    ):
                        raise ValidationError("O identificador do comando já foi usado com outros dados.")
                    return self._origin_dto(prior)

                item = s.get(SaleItemModel, sale_item_id)
                if item is None or item.deleted_at is not None:
                    raise EntityNotFoundError("Item de venda não encontrado.")
                sale = s.get(SaleModel, item.sale_id)
                if sale is None or sale.deleted_at is not None or sale.status == SaleStatus.CANCELLED.value:
                    raise ValidationError("Não é possível registrar origem em venda cancelada.")
                if item.unit_price <= ZERO:
                    # X-18 (27/12/2026): a contribuição ficava "Pendente de preço", e a venda não tem como receber outro.
                    raise ValidationError(NO_PRICE)
                member = s.get(MemberModel, member_id)
                if member is None or member.deleted_at is not None:
                    raise EntityNotFoundError("Cooperado não encontrado.")
                if custody_authorization_id:
                    auth = s.get(CustodyAuthorizationModel, custody_authorization_id)
                    if auth is None or auth.deleted_at is not None:
                        raise EntityNotFoundError("Autorização de custódia não encontrada.")
                    if auth.member_id != member_id:
                        raise ValidationError("A autorização de custódia pertence a outro cooperado.")
                    if auth.product_id != item.product_id:
                        raise ValidationError("A autorização de custódia é de outro produto.")
                    if auth.status != CustodyAuthorizationStatus.ACTIVE.value:
                        raise ValidationError("A autorização de custódia não está ativa.")
                fix = None
                if price_fixation_id:
                    fix = s.get(PriceFixationModel, price_fixation_id)
                    if fix is None or fix.deleted_at is not None:
                        raise EntityNotFoundError("Fixação de preço não encontrada.")
                    if fix.member_id != member_id:
                        raise ValidationError("A fixação de preço pertence a outro cooperado.")
                    if fix.product_id != item.product_id:
                        raise ValidationError("A fixação de preço é de outro produto.")
                    if fix.status != PriceFixationStatus.CONFIRMED.value:
                        raise ValidationError("A fixação de preço não está confirmada.")
                if left_at_once(s, item.sale_id, item.product_id):
                    # X-10 (27/12/2026): sem entrega não há aceite, e a contribuição nunca nascia, sem aviso.
                    raise ValidationError(SOLD_AT_ONCE)
                if _has_delivery(s, item.id):
                    raise ValidationError(
                        "Registre a origem do produto antes da primeira entrega deste item de venda."
                    )
                used = sum((_q3(o.quantity) for o in _origins(s, item.id)), ZERO_QTY)
                item_qty = _q3(item.quantity)
                if used + qty > item_qty:
                    raise ValidationError(
                        f"A origem informada excede o item de venda: já há {format_quantity(used, item.unit)} "
                        f"de {format_quantity(item_qty, item.unit)} com origem registrada."
                    )
                self._ensure_proof_covers(s, item, member, qty, custody_authorization_id, fix)
                now = utc_now()
                row = SaleItemMemberOriginModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    sale_item_id=item.id,
                    member_id=member_id,
                    custody_authorization_id=custody_authorization_id or None,
                    price_fixation_id=price_fixation_id or None,
                    quantity=qty,
                    unit=item.unit,
                    notes=(notes or "").strip() or None,
                    recorded_by=operator_name,
                )
                s.add(row)
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="SaleItemMemberOrigin",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"sale_item_id": item.id, "member_id": member_id, "quantity": str(qty)},
                    session=s,
                )
                result = self._origin_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    @staticmethod
    def _left_in_fixation(balance: OriginBalance, fix: PriceFixationModel) -> Decimal:
        """Sobra do preço fixado: min(fixado - já informado, sobra da liberação dele)."""
        left = max(ZERO_QTY, _q3(fix.fixed_quantity) - balance.used_by_fixation.get(fix.id, ZERO_QTY))
        if fix.custody_authorization_id:
            left = min(left, balance.left_in_release(fix.custody_authorization_id))
        return left

    @classmethod
    def _ensure_proof_covers(
        cls,
        s: Session,
        item: SaleItemModel,
        member: MemberModel,
        qty: Decimal,
        authorization_id: str | None,
        fix: PriceFixationModel | None,
    ) -> None:
        """R1, R2 e R5 (23/12/2026): a mesma mercadoria não pode ser origem de mais quilos do que ela tem."""
        balance = origin_balance(s, member.id, item.product_id)

        def ensure(left: Decimal, total: Decimal, where: str) -> None:
            if qty > left:
                rest = " O restante já foi informado como origem." if left < total else ""
                raise ValidationError(
                    f"Não é possível informar {format_quantity(qty, item.unit)}: {where} sobram "
                    f"{format_quantity(left, item.unit)} de {format_quantity(total, item.unit)}.{rest}"
                )

        if fix is not None:
            if authorization_id and fix.custody_authorization_id != authorization_id:
                raise ValidationError("O preço fixado não é desta liberação. Escolha só uma das duas provas.")
            if fix.custody_authorization_id and s.get(CustodyAuthorizationModel, fix.custody_authorization_id) is None:
                raise ValidationError(
                    "Este preço é de uma liberação feita em outra estação. A origem deste produto só pode ser informada na "
                    "estação que liberou."
                )
            ensure(cls._left_in_fixation(balance, fix), _q3(fix.fixed_quantity), "neste preço fixado")
        elif authorization_id:
            total = balance.released.get(authorization_id, ZERO_QTY)
            ensure(balance.left_in_release(authorization_id), total, "nesta liberação")
        if qty > balance.free:
            raise ValidationError(
                f"Não é possível informar {format_quantity(qty, item.unit)}: {member.name} tem só o que foi "
                f"liberado para venda, e sobram {format_quantity(balance.free, item.unit)} liberados deste produto. "
                "Libere em Estoque → Custódia e tente de novo."
            )

    def list_origin_proofs(self, *, member_id: str, product_id: str) -> list[OriginProofDTO]:
        """Liberações e preços fixados do cooperado que ainda podem provar a origem, com o que sobra."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        with self._create_session() as s:
            balance = origin_balance(s, member_id, product_id)
            releases = s.execute(
                select(CustodyAuthorizationModel)
                .where(CustodyAuthorizationModel.id.in_(balance.released))
                .order_by(CustodyAuthorizationModel.authorization_date, CustodyAuthorizationModel.created_at)
            ).scalars()
            fixations = s.execute(
                select(PriceFixationModel)
                .where(
                    PriceFixationModel.member_id == member_id,
                    PriceFixationModel.product_id == product_id,
                    PriceFixationModel.status == PriceFixationStatus.CONFIRMED.value,
                    PriceFixationModel.deleted_at.is_(None),
                )
                .order_by(PriceFixationModel.fixation_date, PriceFixationModel.created_at)
            ).scalars()
            rows = [
                ("custody", r.id, r.authorization_date, balance.left_in_release(r.id), _q3(r.quantity), r.unit)
                for r in releases
            ] + [
                ("fixation", f.id, f.fixation_date, self._left_in_fixation(balance, f), _q3(f.fixed_quantity), f.unit)
                for f in fixations
            ]
            return [
                OriginProofDTO(kind, key, day, min(left, balance.free), total, unit)
                for kind, key, day, left, total, unit in rows
                if min(left, balance.free) > ZERO_QTY
            ]

    def withdraw_sale_item_origin(self, origin_id: str, *, reason: str) -> SaleItemOriginDTO:
        """Retira a origem informada por engano; a parte que o comprador já aceitou continua valendo.

        Sem aceite, a origem sai inteira. Com aceite parcial, fica só o que já foi aceito, e o resto da
        liberação volta a servir para outra venda. Antes da primeira entrega, basta poder vender. Depois
        dela, retirar deixa de cobrar contribuição: só Gestor ou Administrador, como em "Desfazer Aceite".
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        why = (reason or "").strip()
        if not why:
            raise ValidationError("Informe o motivo para retirar a origem.")
        with self._create_session() as s:
            try:
                LocalSyncMutationCoordinator(session=s).acquire_begin_immediate()
                row = s.get(SaleItemMemberOriginModel, origin_id)
                if row is None or row.deleted_at is not None:
                    raise EntityNotFoundError("Origem não encontrada.")
                delivered = s.execute(
                    select(SaleDeliveryModel.id)
                    .where(SaleDeliveryModel.sale_item_id == row.sale_item_id, SaleDeliveryModel.deleted_at.is_(None))
                    .limit(1)
                ).first()
                if delivered:
                    SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)
                total = _q3(row.quantity)
                shares = accepted_shares(s, s.get(SaleItemModel, row.sale_item_id), _origins(s, row.sale_item_id))
                # O máximo que ela já ocupou, e não o que sobrou das devoluções: a história não muda.
                kept = min(total, _kilos(shares.peak.get(row.id, Fraction(0)), ROUND_UP))
                if kept == total and any(
                    back.delivery_type == SaleDeliveryType.RETURN.value
                    for back in s.scalars(select(SaleDeliveryModel).where(
                        SaleDeliveryModel.sale_item_id == row.sale_item_id, SaleDeliveryModel.deleted_at.is_(None)
                    ))
                ):
                    raise ValidationError(
                        "Este item já teve devolução, e a origem dele não muda mais. Para desfazer tudo, cancele a "
                        "venda em Vendas e registre outra com o que ficou com o comprador."
                    )
                if kept == total:
                    raise ValidationError(
                        f"O comprador já aceitou os {format_quantity(total, row.unit)} desta origem. Use primeiro "
                        "\"Desfazer Aceite\" em \"Entregas\" e depois retire a origem."
                    )
                now = utc_now()
                if kept > ZERO_QTY:
                    row.quantity = kept
                else:
                    row.deleted_at = now
                row.updated_at = now
                row.version += 1
                self.audit_repo.log(
                    action=AuditAction.UPDATE if kept > ZERO_QTY else AuditAction.DELETE,
                    entity_name="SaleItemMemberOrigin",
                    entity_id=row.id,
                    user=SessionContext.get_current_username(),
                    user_id=SessionContext.get_current_user_id(),
                    details={
                        "sale_item_id": row.sale_item_id,
                        "member_id": row.member_id,
                        "previous_quantity": str(total),
                        "quantity": str(kept),
                        "reason": why,
                    },
                    session=s,
                )
                result = self._origin_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def list_sale_item_origins(self, sale_item_id: str) -> list[SaleItemOriginDTO]:
        """Origens registradas do item de venda, na ordem de registro (só leitura)."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        with self._create_session() as s:
            return [self._origin_dto(o) for o in _origins(s, sale_item_id)]

    def get_sale_item_origin_status(self, sale_item_id: str) -> SaleItemOriginStatusDTO:
        """Aceito e não devolvido: com origem identificada (apurado) e sem ela (não apurado)."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        with self._create_session() as s:
            shares = accepted_shares(s, s.get(SaleItemModel, sale_item_id), _origins(s, sale_item_id))
            accepted = _kilos(sum(shares.left.values(), Fraction(0)))
            identified = _kilos(sum(shares.charged.values(), Fraction(0)))
            return SaleItemOriginStatusDTO(
                sale_item_id=sale_item_id,
                accepted_quantity=accepted,
                identified_quantity=identified,
                unidentified_quantity=accepted - identified,
            )

    def was_sold_at_once(self, sale_item_id: str) -> bool:
        """O item já saiu inteiro do estoque com a venda: não há entrega nem aceite que gere contribuição."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        with self._create_session() as s:
            item = s.get(SaleItemModel, sale_item_id)
            return item is not None and left_at_once(s, item.sale_id, item.product_id)

    def contribution_skipped_at_once(self, dto: SaleCreateDTO) -> SaleAtOnceDTO | None:
        """O que a venda com baixa na hora deixará sem contribuição, ou ``None`` se não há o que avisar (X-10).

        Só avisa quando pode haver produto de cooperado: contribuição em vigor na data e liberação que ainda não é
        origem de outra venda. A venda continua permitida, porque o produto pode ser da própria cooperativa.
        """
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        with self._create_session() as s:
            sold_on = sale_calendar_date(dto.sale_date)
            state, policy = resolve_policy_in_session(s, CommercialModality.COOP_LED, sold_on)
            if state != ContributionPolicyState.CONFIGURED_RATE or policy is None:
                return None
            auth = CustodyAuthorizationModel
            wanted = {item.product_id for item in dto.items if parse_decimal(item.unit_price) > ZERO}
            owners = s.execute(select(auth.product_id, auth.member_id).distinct().where(
                auth.product_id.in_(wanted), auth.status == CustodyAuthorizationStatus.ACTIVE.value,
                auth.deleted_at.is_(None), auth.authorization_date <= sold_on,
            )).all()
            found = {row.product_id for row in owners if origin_balance(s, row.member_id, row.product_id).free > ZERO_QTY}
            names = s.scalars(select(ProductModel.name).where(ProductModel.id.in_(found)).order_by(ProductModel.name)).all()
            return SaleAtOnceDTO(tuple(names), policy.rate_percent) if names else None

    def missing_origin_on_first_delivery(self, sale_item_id: str, delivery_date: date) -> MissingOriginDTO | None:
        """O que ficará sem contribuição se o item for entregue agora, ou ``None`` se não há o que avisar.

        Achado 8 (25/12/2026): a origem só pode ser informada antes da primeira entrega, mesmo que o aceite venha
        depois. O aceite usa a política da data da entrega; sem política ou com taxa zero, nada deixa de ser apurado.
        A entrega continua permitida: o produto pode ser da própria cooperativa.
        """
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        with self._create_session() as s:
            item = s.get(SaleItemModel, sale_item_id)
            if item is None or item.deleted_at is not None or _has_delivery(s, item.id):
                return None
            state, policy = resolve_policy_in_session(s, CommercialModality.COOP_LED, delivery_date)
            ordered = _q3(item.quantity)
            if item.unit_price <= ZERO:  # sobre R$ 0,00 não há contribuição a perder
                return None
            missing = ordered - sum((_q3(o.quantity) for o in _origins(s, item.id)), ZERO_QTY)
            if state != ContributionPolicyState.CONFIGURED_RATE or policy is None or missing <= ZERO_QTY:
                return None
            return MissingOriginDTO(missing, ordered, item.unit or "", policy.rate_percent)

    # ------------------------------------------------------------------ operação mediada
    @staticmethod
    def _op_delivery_dto(row: CommercialOperationDeliveryModel) -> CommercialOperationDeliveryDTO:
        return CommercialOperationDeliveryDTO(
            id=row.id,
            command_id=row.command_id,
            operation_id=row.operation_id,
            delivery_date=row.delivery_date,
            delivered_quantity=_q3(row.delivered_quantity),
            accepted_quantity=_q3(row.accepted_quantity),
            rejected_quantity=_q3(row.rejected_quantity),
            unit=row.unit,
            unit_price=(
                None if row.unit_price is None else Decimal(str(row.unit_price)).quantize(Decimal("0.01"))
            ),
        )

    @staticmethod
    def _parse_price(value) -> Decimal | None:
        if value is None:
            return None
        try:
            price = parse_decimal(value, exact=True)
        except ValueError as exc:
            raise ValidationError("Informe um preço válido.") from exc
        if price <= ZERO:
            raise ValidationError("O preço confirmado deve ser maior que zero.")
        return price

    def register_operation_delivery(
        self, dto: CommercialOperationDeliveryCreateDTO
    ) -> CommercialOperationDeliveryDTO:
        """Registra a entrega aceita de uma operação mediada e apura a contribuição do cooperado.

        DECISÃO (11/12/2026, responsável pelo produto: "Manter sem registro"): a parte recusada numa
        operação mediada fica com o cooperado (não entra no estoque da cooperativa), então não tem
        destinação registrada aqui.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        cmd_id = (dto.command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando da entrega é obrigatório.")
        check_money_date(dto.delivery_date, date.today(), what="da entrega")
        try:
            delivered = parse_quantity(dto.delivered_quantity, exact=True)
            accepted = parse_quantity(dto.accepted_quantity, exact=True)
        except ValueError as exc:
            raise ValidationError("Informe quantidades válidas para a entrega.") from exc
        if delivered <= ZERO_QTY:
            raise ValidationError("A quantidade entregue deve ser maior que zero.")
        if accepted < ZERO_QTY or accepted > delivered:
            raise ValidationError("A quantidade aceita deve ficar entre zero e a quantidade entregue.")
        price = self._parse_price(dto.unit_price)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()
                prior = s.execute(
                    select(CommercialOperationDeliveryModel).where(
                        CommercialOperationDeliveryModel.command_id == cmd_id,
                        CommercialOperationDeliveryModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    prior_price = (
                        None if prior.unit_price is None else Decimal(str(prior.unit_price)).quantize(Decimal("0.01"))
                    )
                    if (
                        prior.operation_id != dto.operation_id
                        or _q3(prior.delivered_quantity) != delivered
                        or _q3(prior.accepted_quantity) != accepted
                        or prior_price != price
                    ):
                        raise ValidationError("O identificador do comando já foi usado com outros dados.")
                    return self._op_delivery_dto(prior)

                op = s.get(CommercialOperationModel, dto.operation_id)
                # S-13 (24/12/2026): a venda particular que o operador não pode ver responde como inexistente.
                hidden = (
                    op is not None and op.modality == CommercialModality.PRIVATE_MEMBER.value
                    and not SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ)
                )
                if op is None or op.deleted_at is not None or hidden:
                    raise EntityNotFoundError("Operação comercial não encontrada.")
                if op.modality != CommercialModality.MEDIATED_DIRECT.value:
                    raise ValidationError("Entrega aceita só se registra em operação mediada.")
                if dto.delivery_date < op.operation_date:
                    # R23 (23/12/2026): a regra de contribuição é a do dia da entrega, e antes podia não haver nenhuma.
                    raise ValidationError(
                        f"A data informada ({format_date(dto.delivery_date)}) é anterior à operação "
                        f"({format_date(op.operation_date)}). Confira a data da entrega."
                    )
                manual = s.execute(
                    select(ContributionAssessmentModel.id).where(
                        ContributionAssessmentModel.operation_type == MANUAL_OPERATION_TYPE,
                        ContributionAssessmentModel.operation_id == op.id,
                        ContributionAssessmentModel.status != ContributionAssessmentStatus.CANCELLED.value,
                        ContributionAssessmentModel.deleted_at.is_(None),
                    ).limit(1)
                ).scalar_one_or_none()
                if manual is not None:
                    raise ValidationError(
                        "Esta operação já tem contribuição apurada pelo valor total; as entregas aceitas "
                        "não podem apurar de novo."
                    )
                already = _q3(
                    s.execute(
                        select(func.coalesce(func.sum(CommercialOperationDeliveryModel.delivered_quantity), 0)).where(
                            CommercialOperationDeliveryModel.operation_id == op.id,
                            CommercialOperationDeliveryModel.deleted_at.is_(None),
                        )
                    ).scalar_one()
                )
                op_qty = _q3(op.quantity)
                if already + delivered > op_qty:
                    raise ValidationError(
                        f"As entregas ({already + delivered} {op.unit}) passariam da quantidade da operação "
                        f"({op_qty} {op.unit})."
                    )
                now = utc_now()
                row = CommercialOperationDeliveryModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    operation_id=op.id,
                    delivery_date=dto.delivery_date,
                    delivered_quantity=delivered,
                    accepted_quantity=accepted,
                    rejected_quantity=(delivered - accepted).quantize(Decimal("0.001")),
                    unit=op.unit,
                    unit_price=price,
                    rejection_destination=None,
                    document_reference=(dto.document_reference or "").strip() or None,
                    notes=(dto.notes or "").strip() or None,
                    recorded_by=operator_name,
                )
                s.add(row)
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="CommercialOperationDelivery",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "operation_id": op.id,
                        "delivered_quantity": str(delivered),
                        "accepted_quantity": str(accepted),
                        "unit_price": None if price is None else str(price),
                    },
                    session=s,
                )
                if accepted > ZERO_QTY:
                    assess_in_session(
                        s,
                        device_id=coordinator.device_id,
                        audit_repo=self.audit_repo,
                        operator_name=operator_name,
                        operator_id=operator_id,
                        command_id=derived_command_id("operation-delivery", row.id),
                        modality=CommercialModality.MEDIATED_DIRECT,
                        operation_type=OPERATION_DELIVERY_TYPE,
                        operation_id=row.id,
                        member_id=op.member_id,
                        operation_date=dto.delivery_date,
                        base_amount=_base(accepted, price),
                        notes=f"Entrega aceita: {accepted} {op.unit}.",
                    )
                result = self._op_delivery_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def list_operation_deliveries(self, operation_id: str) -> list[CommercialOperationDeliveryDTO]:
        """Entregas registradas de uma operação mediada, em ordem de data (só leitura)."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.FINANCE_READ)
        with self._create_session() as s:
            rows = s.execute(
                select(CommercialOperationDeliveryModel)
                .where(
                    CommercialOperationDeliveryModel.operation_id == operation_id,
                    CommercialOperationDeliveryModel.deleted_at.is_(None),
                )
                .order_by(CommercialOperationDeliveryModel.delivery_date, CommercialOperationDeliveryModel.created_at)
            ).scalars().all()
            return [self._op_delivery_dto(r) for r in rows]

    def confirm_operation_delivery_price(
        self, delivery_id: str, unit_price: Decimal | str
    ) -> CommercialOperationDeliveryDTO:
        """Confirma o preço de uma entrega aceita e conclui a apuração pendente (uma vez só)."""
        SessionContext.require_permission(Permission.SALES_WRITE)
        price = self._parse_price(unit_price)
        if price is None:  # S-22 (24/12/2026): sem valor, estourava erro de programa no meio da gravação
            raise ValidationError("Informe o preço a confirmar.")
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()
                row = s.get(CommercialOperationDeliveryModel, delivery_id)
                if row is None or row.deleted_at is not None:
                    raise EntityNotFoundError("Entrega da operação não encontrada.")
                if row.unit_price is not None:
                    if Decimal(str(row.unit_price)).quantize(Decimal("0.01")) != price:
                        raise ValidationError("O preço desta entrega já foi confirmado com outro valor.")
                    return self._op_delivery_dto(row)
                row.unit_price = price
                row.updated_at = utc_now()
                row.version += 1
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="CommercialOperationDelivery",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"unit_price": str(price)},
                    session=s,
                )
                accepted = _q3(row.accepted_quantity)
                if accepted > ZERO_QTY:
                    complete_pending_price_in_session(
                        s,
                        command_id=derived_command_id("operation-delivery", row.id),
                        base_amount=_base(accepted, price),
                        audit_repo=self.audit_repo,
                        operator_name=operator_name,
                        operator_id=operator_id,
                    )
                result = self._op_delivery_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise
