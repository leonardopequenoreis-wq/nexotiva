# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para títulos financeiros a pagar/receber, baixas parciais, estornos e caixa projetado (I2.1)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.cash_rules import negative_cash_after
from coopera.application.corrections import check_description_length
from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleDTO,
    FinancialTitleSettlementCreateDTO,
    FinancialTitleSettlementDTO,
    NegativeCashDTO,
    ProjectedCashFlowDTO,
    SaleReceivableDTO,
)
from coopera.application.origin_rules import refuse_if_price_was_sold
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import FinancialCategory, FinancialTransaction, utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import add_months, check_money_date, check_sensible_year
from coopera.domain.value_objects import (
    AuditAction,
    CommercialModality,
    ContributionAssessmentStatus,
    PaymentMethod,
    PaymentStatus,
    Permission,
    PriceFixationStatus,
    SaleStatus,
    SyncStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
    TransactionType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BuyerModel,
    CommercialOperationModel,
    ContributionAssessmentModel,
    FinancialCategoryModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    PriceFixationModel,
    SaleModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import (
    SETTLEMENT_PREFIX,
    SETTLEMENT_REVERSAL_PREFIX,
    FinanceRepository,
    settlement_reversal_transaction_id,
)
from coopera.infrastructure.repositories.title_repo import TitleRepository
from coopera.utils.formatting import format_count, format_currency, plural
from coopera.utils.validators import parse_decimal

ZERO = Decimal("0.00")


# A05 (Inc 131): prefixo do motivo das baixas por compensação geradas pela retenção de contribuição.
_UNKNOWN_ORIGIN = "Origem do título não encontrada."  # a mesma para a origem escondida e a inexistente (S-13)
RETENTION_REASON_PREFIX = "Retenção de contribuição"


def is_retention(settlement: FinancialTitleSettlementModel | FinancialTitleSettlementDTO) -> bool:
    """Se a baixa é a contribuição retida no acerto: não passa pelo caixa e se desfaz por conta própria."""
    return settlement.financial_transaction_id is None and (settlement.reason or "").startswith(RETENTION_REASON_PREFIX)


def _split_installments_cent_exact(total_amount: Decimal, installments: int) -> list[Decimal]:
    """Divide ``total_amount`` em ``installments`` parcelas exatas em centavos.

    Os centavos de resto são distribuídos +0,01 às primeiras parcelas para que
    ``sum(parcelas) == total_amount`` sem perda nem arredondamento flutuante.
    """
    total_cents = int((total_amount * 100).to_integral_exact())
    if installments > total_cents:
        raise ValidationError(  # D11: uma parcela de R$ 0,00 nunca poderia ser baixada
            f"O valor de {format_currency(total_amount)} permite no máximo {format_count(total_cents)} "
            f"{plural(total_cents, 'parcela', 'parcelas')}, de R$ 0,01 cada. Diminua o número de parcelas."
        )
    base_cents, remainder = divmod(total_cents, installments)
    return [
        (Decimal(base_cents + (1 if idx < remainder else 0)) / Decimal(100)).quantize(Decimal("0.01"))
        for idx in range(installments)
    ]


# Inc 167: o título nascido de apuração de venda particular é dado privado do cooperado, como a
# própria apuração (S01, Inc 152). Sem PRIVATE_MEMBER_READ ele fica fora das listas, da consulta
# por id e do extrato; seus registros na trilha levam a modalidade, para serem mascarados.
def hidden_private_title_ids(s: Session) -> frozenset[str]:
    """Ids dos títulos de venda particular que o operador atual não pode ver (vazio com a permissão)."""
    if SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
        return frozenset()
    return private_title_ids(s)


def private_title_ids(s: Session) -> frozenset[str]:
    """Ids de todos os títulos nascidos de apuração de venda particular, sem olhar a permissão.

    C-01 (Inc 179): o extrato pedido sem particulares usa esta lista também para quem tem a
    permissão; antes o filtro só olhava a permissão e o título particular entrava no PDF.
    """
    return frozenset(
        s.execute(
            select(FinancialTitleModel.id)
            .join(
                ContributionAssessmentModel,
                ContributionAssessmentModel.id == FinancialTitleModel.origin_id,
            )
            .where(
                FinancialTitleModel.origin_type == TitleOriginType.CONTRIBUTION.value,
                ContributionAssessmentModel.modality == CommercialModality.PRIVATE_MEMBER.value,
            )
        ).scalars()
    )


# C-03 (Inc 180; decisão do responsável pelo produto em 13/12/2026, "Esconder detalhe"): o lançamento
# de caixa da baixa (ou do estorno) de um título de venda particular mantém valor, tipo e categoria,
# para o caixa fechar, mas perde a descrição do título, o cooperado e as observações.
PRIVATE_CASH_SETTLEMENT_LABEL = "Baixa de título (detalhe reservado)"
PRIVATE_CASH_REVERSAL_LABEL = "Estorno de baixa (detalhe reservado)"


def private_cash_labels(s: Session, *, hide_all: bool = False) -> dict[str, str]:
    """Lançamentos de caixa de baixas e estornos de títulos particulares → descrição genérica.

    Sem ``hide_all``, só os títulos que o operador atual não pode ver (vazio com PRIVATE_MEMBER_READ);
    com ``hide_all``, todos os títulos particulares, como no extrato do cooperado sem particulares.
    """
    hidden = private_title_ids(s) if hide_all else hidden_private_title_ids(s)
    if not hidden:
        return {}
    rows = s.execute(
        select(
            FinancialTitleSettlementModel.financial_transaction_id,
            FinancialTitleSettlementModel.is_reversal,
        ).where(
            FinancialTitleSettlementModel.title_id.in_(hidden),
            FinancialTitleSettlementModel.financial_transaction_id.is_not(None),
        )
    ).all()
    return {
        tx_id: PRIVATE_CASH_REVERSAL_LABEL if is_reversal else PRIVATE_CASH_SETTLEMENT_LABEL
        for tx_id, is_reversal in rows
    }


def mask_private_cash(
    s: Session, transactions: Iterable[FinancialTransaction], *, hide_all: bool = False
) -> list[FinancialTransaction]:
    """Devolve os lançamentos com o detalhe das baixas particulares escondido (C-03, Inc 180)."""
    items = list(transactions)
    labels = private_cash_labels(s, hide_all=hide_all) if items else {}
    if not labels:
        return items
    return [
        replace(t, description=labels[t.id], member_id=None, notes=None) if t.id in labels else t
        for t in items
    ]


def _private_origin_marker(s: Session, origin_type: object, origin_id: str | None) -> dict[str, str]:
    """Modalidade para a trilha de um título de venda particular; vazio para os demais títulos."""
    if getattr(origin_type, "value", origin_type) != TitleOriginType.CONTRIBUTION.value or not origin_id:
        return {}
    assessment = s.get(ContributionAssessmentModel, origin_id)
    if assessment is not None and assessment.modality == CommercialModality.PRIVATE_MEMBER.value:
        return {"modality": CommercialModality.PRIVATE_MEMBER.value}
    return {}


class TitleService:
    """Casos de uso de contas a pagar/receber (F01) e caixa projetado (F03)."""

    def __init__(
        self,
        title_repo: TitleRepository | None = None,
        finance_repo: FinanceRepository | None = None,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.title_repo = title_repo or TitleRepository()
        self.finance_repo = finance_repo or FinanceRepository(session=self.title_repo.session)
        self.audit_repo = audit_repo or AuditRepository(session=self.title_repo.session)
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_title_dto(row: FinancialTitleModel) -> FinancialTitleDTO:
        return FinancialTitleDTO(
            id=row.id,
            title_type=TitleType(row.title_type),
            status=TitleStatus(row.status),
            issue_date=row.issue_date,
            due_date=row.due_date,
            original_amount=Decimal(str(row.original_amount)).quantize(Decimal("0.01")),
            settled_amount=Decimal(str(row.settled_amount)).quantize(Decimal("0.01")),
            installment_number=row.installment_number,
            total_installments=row.total_installments,
            origin_type=TitleOriginType(row.origin_type),
            description=row.description,
            origin_id=row.origin_id,
            member_id=row.member_id,
            buyer_id=row.buyer_id,
            notes=row.notes,
        )

    @staticmethod
    def _to_settlement_dto(row: FinancialTitleSettlementModel) -> FinancialTitleSettlementDTO:
        return FinancialTitleSettlementDTO(
            id=row.id,
            title_id=row.title_id,
            settlement_date=row.settlement_date,
            amount=Decimal(str(row.amount)).quantize(Decimal("0.01")),
            payment_method=PaymentMethod(row.payment_method),
            command_id=row.command_id,
            financial_transaction_id=row.financial_transaction_id,
            is_reversal=bool(row.is_reversal),
            reversed_settlement_id=row.reversed_settlement_id,
            reason=row.reason,
            responsible_user=row.responsible_user,
        )

    def _default_category_id(
        self,
        session: Session,
        tx_type: TransactionType,
        origin_type: str | None = None,
    ) -> str | None:
        # Só roda dentro de baixa ou estorno de título (escritas): pode criar as categorias padrão.
        authenticated = SessionContext.is_authenticated()
        self.finance_repo.ensure_default_categories(
            session=session,
            user=SessionContext.get_current_username() if authenticated else "sistema",
            user_id=SessionContext.get_current_user_id() if authenticated else None,
        )
        cats = [c for c in self.finance_repo.list_categories(session=session) if c.category_type == tx_type]
        if not cats:
            return None
        suggested = self._category_by_origin(cats, tx_type, origin_type)
        if suggested is not None:
            return suggested.id
        if origin_type == TitleOriginType.MEMBER_SETTLEMENT.value and tx_type == TransactionType.SAIDA:
            created = FinanceRepository(session=session).add_category(
                FinancialCategory(
                    name="Repasse / Pagamento a Cooperados",
                    category_type=TransactionType.SAIDA,
                ),
                commit=False,
            )
            return created.id
        return self._other_category(cats).id

    @staticmethod
    def _category_by_origin(
        cats: list[FinancialCategory], tx_type: TransactionType, origin_type: str | None
    ) -> FinancialCategory | None:
        """Categoria que a origem do título indica pelo nome; None quando a origem não diz qual é."""
        keywords: tuple[str, ...] = ()
        if origin_type == TitleOriginType.MEMBER_SETTLEMENT.value and tx_type == TransactionType.SAIDA:
            keywords = ("repasse", "cooperad", "pagamento a produtor")
        elif origin_type == TitleOriginType.CONTRIBUTION.value and tx_type == TransactionType.ENTRADA:
            keywords = ("contrib", "taxa", "associat", "outras receitas")
        elif origin_type == TitleOriginType.SALE.value and tx_type == TransactionType.ENTRADA:
            keywords = ("venda", "comercial")
        for kw in keywords:
            for cat in cats:
                if kw in (cat.name or "").casefold():
                    return cat
        return None

    @staticmethod
    def _other_category(cats: list[FinancialCategory]) -> FinancialCategory:
        """"Outras Receitas" ou "Outras Despesas"; só sem ela, a primeira da lista.

        A3 (22/12/2026): a primeira em ordem alfabética transformava energia e frete em "Aquisição de
        Insumos" e aluguel recebido em "Fomento / Doação" na Prestação de Contas.
        """
        return next((c for c in cats if (c.name or "").casefold().startswith("outras")), cats[0])

    @staticmethod
    def _check_category(s: Session, category_id: str, tx_type: TransactionType) -> None:
        """Conta a pagar só aceita categoria de saída; conta a receber, só de entrada (D21)."""
        category = s.get(FinancialCategoryModel, category_id)
        if category is None or category.deleted_at is not None or category.category_type != tx_type.value:
            kind = "entrada" if tx_type == TransactionType.ENTRADA else "saída"
            raise ValidationError(f"Escolha uma categoria de {kind} para esta baixa.")

    def settlement_categories(self, title: FinancialTitleDTO) -> tuple[list[tuple[str, str]], str | None]:
        """Categorias do caixa para a baixa deste título e a sugerida; só leitura, não cria nenhuma."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        tx_type = (
            TransactionType.ENTRADA if title.title_type == TitleType.RECEIVABLE else TransactionType.SAIDA
        )
        with self._create_session() as s:
            cats = [c for c in self.finance_repo.list_categories(session=s) if c.category_type == tx_type]
        if not cats:
            return [], None
        suggested = self._category_by_origin(cats, tx_type, title.origin_type.value)
        if suggested is None and title.origin_type != TitleOriginType.MEMBER_SETTLEMENT:
            suggested = self._other_category(cats)
        return [(c.id, c.name) for c in cats], suggested.id if suggested else None

    def create_title(
        self,
        dto: FinancialTitleCreateDTO,
        *,
        session: Session | None = None,
    ) -> list[FinancialTitleDTO]:
        """Emite título único ou parcelado (F01) com soma exata em centavos."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        description = (dto.description or "").strip()
        if not description:
            raise ValidationError("A descrição do título financeiro é obrigatória.")
        if dto.origin_id is None:  # título avulso: a descrição foi digitada
            check_description_length(description)
        total = parse_decimal(dto.total_amount, exact=True)
        if total <= ZERO:
            raise ValidationError("O valor do título financeiro deve ser maior que zero.")
        if type(dto.installments) is not int or not 1 <= dto.installments <= 120:
            raise ValidationError("O número de parcelas deve estar entre 1 e 120.")
        if type(dto.installment_interval_days) is not int or not 0 <= dto.installment_interval_days <= 365:
            raise ValidationError("O intervalo entre parcelas deve estar entre 0 e 365 dias.")
        if type(dto.issue_date) is not date or type(dto.first_due_date) is not date:
            raise ValidationError("Informe datas válidas de emissão e vencimento.")
        check_money_date(dto.issue_date, date.today(), what="de emissão")
        check_sensible_year(dto.first_due_date, what="de vencimento")  # vencimento futuro é normal
        if dto.first_due_date < dto.issue_date:  # D14
            raise ValidationError(
                f"A data do vencimento ({dto.first_due_date.strftime('%d/%m/%Y')}) não pode ser anterior à data "
                f"da emissão ({dto.issue_date.strftime('%d/%m/%Y')}). Confira o ano."
            )

        amounts = _split_installments_cent_exact(total, dto.installments)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.title_repo._device_id)
            coordinator.acquire_begin_immediate()

            private_marker = _private_origin_marker(s, dto.origin_type, dto.origin_id)
            if private_marker and not SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
                # C-04 (Inc 179): emitir título de apuração particular exige ver a apuração.
                raise EntityNotFoundError(_UNKNOWN_ORIGIN)
            self._refuse_duplicate_receivable(s, dto)

            created: list[FinancialTitleDTO] = []
            now = utc_now()
            for idx, parcel_amount in enumerate(amounts, start=1):
                due = (
                    add_months(dto.first_due_date, idx - 1)
                    if dto.monthly_installments
                    else dto.first_due_date + timedelta(days=(idx - 1) * dto.installment_interval_days)
                )
                parcel_desc = (
                    f"{description} ({idx}/{dto.installments})"
                    if dto.installments > 1
                    else description
                )
                model = FinancialTitleModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=self.title_repo._device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    title_type=dto.title_type.value,
                    status=TitleStatus.OPEN.value,
                    issue_date=dto.issue_date,
                    due_date=due,
                    original_amount=parcel_amount,
                    settled_amount=ZERO,
                    installment_number=idx,
                    total_installments=dto.installments,
                    origin_type=dto.origin_type.value,
                    origin_id=dto.origin_id,
                    member_id=dto.member_id,
                    buyer_id=dto.buyer_id,
                    description=parcel_desc,
                    notes=dto.notes.strip() if dto.notes else None,
                )
                saved = self.title_repo.add_title(model, commit=False, session=s)
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="FinancialTitle",
                    entity_id=saved.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "title_type": saved.title_type,
                        "original_amount": str(saved.original_amount),
                        "due_date": saved.due_date.isoformat(),
                        "installment": f"{idx}/{dto.installments}",
                        "origin_type": saved.origin_type,
                        **private_marker,
                    },
                    session=s,
                )
                created.append(self._to_title_dto(saved))

            if not is_external:
                s.commit()
            else:
                s.flush()
            return created
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()

    @staticmethod
    def _refuse_duplicate_receivable(s: Session, dto: FinancialTitleCreateDTO) -> None:
        """A05 (R3): título a receber não pode duplicar o recebível da venda nem cobrar venda direta.

        - Venda da cooperativa: o recebível já é a própria venda (``payment_status``).
        - Operação mediada ou particular: o comprador paga direto ao cooperado; a cooperativa não
          tem o valor integral a receber (a contribuição é controlada à parte, com origem própria).
        """
        if dto.title_type != TitleType.RECEIVABLE or not dto.origin_id:
            return
        sale = s.get(SaleModel, dto.origin_id)
        if sale is not None and sale.deleted_at is None:
            raise ValidationError(
                "Esta venda já é acompanhada como valor a receber na própria venda; registre os "
                "recebimentos nela em vez de criar outro título."
            )
        op = s.get(CommercialOperationModel, dto.origin_id)
        if not SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ) and (
            op.modality == CommercialModality.PRIVATE_MEMBER.value if op is not None
            else s.get(ContributionAssessmentModel, dto.origin_id) is None
        ):
            # S-13 (24/12/2026): venda particular escondida e origem inexistente têm a mesma resposta.
            raise EntityNotFoundError(_UNKNOWN_ORIGIN)
        if (
            op is not None
            and op.deleted_at is None
            and op.modality in (CommercialModality.MEDIATED_DIRECT.value, CommercialModality.PRIVATE_MEMBER.value)
        ):
            raise ValidationError(
                "Nesta operação o comprador paga direto ao cooperado; a cooperativa não tem o valor "
                "integral a receber. A contribuição, se houver, é controlada à parte."
            )

    def list_sale_receivables(self) -> list[SaleReceivableDTO]:
        """Vendas da cooperativa ainda a receber, só leitura (não cria nem duplica títulos)."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        from coopera.application.sale_service import SaleService

        sale_service = SaleService()
        with self._create_session() as s:
            rows = s.execute(
                select(SaleModel)
                .where(
                    SaleModel.deleted_at.is_(None),
                    SaleModel.status != SaleStatus.CANCELLED.value,
                    SaleModel.payment_status.not_in([PaymentStatus.PAID.value, PaymentStatus.CANCELLED.value]),
                )
                .order_by(SaleModel.sale_date, SaleModel.id)
            ).scalars().all()
            conflicts = sale_service.sale_repo.conflicting_sale_ids(session=s)
            result: list[SaleReceivableDTO] = []
            # Inc 211: o livro de baixas é lido uma vez para a lista inteira, não venda a venda.
            sales = {sale.id: sale for sale in sale_service.sale_repo.to_domain_list(rows, session=s)}
            for row in rows:
                sale = sales[row.id]
                progress = None if row.id in conflicts else sale.payment_progress()
                received, remaining = progress[:2] if progress is not None else (None, None)
                if remaining is not None and remaining <= ZERO:
                    continue
                buyer = s.get(BuyerModel, row.buyer_id)
                sale_date = row.sale_date.date() if hasattr(row.sale_date, "date") else row.sale_date
                result.append(
                    SaleReceivableDTO(
                        sale_id=row.id,
                        buyer_id=row.buyer_id,
                        buyer_name=buyer.name if buyer else "Comprador",
                        sale_date=sale_date,
                        total_amount=Decimal(str(row.total_amount)).quantize(Decimal("0.01")),
                        received_amount=received,
                        remaining_amount=remaining,
                        payment_status=sale.effective_payment_status(),
                    )
                )
            return result

    def get_title(self, title_id: str) -> FinancialTitleDTO:
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            row = self.title_repo.get_title_by_id(title_id, session=s)
            if row is None or row.id in hidden_private_title_ids(s):
                raise EntityNotFoundError("Título financeiro não encontrado.")
            return self._to_title_dto(row)

    def list_titles(
        self,
        *,
        title_type: TitleType | None = None,
        status: TitleStatus | None = None,
        member_id: str | None = None,
        buyer_id: str | None = None,
        origin_type: TitleOriginType | None = None,
        origin_id: str | None = None,
        overdue_as_of: date | None = None,
        closed_since: date | None = None,
    ) -> list[FinancialTitleDTO]:
        """Lista os títulos. ``closed_since`` omite os encerrados de antes desse dia; os em aberto vêm sempre."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            rows = self.title_repo.list_titles(
                title_type=title_type,
                status=status,
                member_id=member_id,
                buyer_id=buyer_id,
                origin_type=origin_type,
                origin_id=origin_id,
                overdue_as_of=overdue_as_of,
                closed_since=closed_since,
                session=s,
            )
            hidden = hidden_private_title_ids(s)
            return [self._to_title_dto(r) for r in rows if r.id not in hidden]

    def list_settlements(self, title_id: str) -> list[FinancialTitleSettlementDTO]:
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            # C-04 (Inc 179): as baixas de um título escondido não são listadas pelo id dele.
            if title_id in hidden_private_title_ids(s):
                raise EntityNotFoundError("Título financeiro não encontrado.")
            rows = self.title_repo.list_settlements(title_id, session=s)
            return [self._to_settlement_dto(r) for r in rows]

    def negative_cash_after(self, amount: Decimal, paid_on: date) -> NegativeCashDTO | None:
        """Diz se pagar este valor deixa o caixa negativo. É aviso: a baixa não impede (``cash_rules``)."""
        with self._create_session() as s:
            return negative_cash_after(s, amount, paid_on)

    def settle_title(
        self,
        dto: FinancialTitleSettlementCreateDTO,
        *,
        session: Session | None = None,
    ) -> FinancialTitleSettlementDTO:
        """Registra baixa parcial ou integral de título com idempotência por command_id.

        Pagar mais do que há em caixa é permitido: a tela avisa antes (``negative_cash_after``).
        """
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        cmd_id = (dto.command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de baixa é obrigatório.")
        amount = parse_decimal(dto.amount, exact=True)
        if amount <= ZERO:
            raise ValidationError("O valor da baixa deve ser maior que zero.")
        if type(dto.settlement_date) is not date:
            raise ValidationError("Informe uma data válida para a baixa.")
        check_money_date(dto.settlement_date, date.today(), what="da baixa")  # R5-06

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.title_repo._device_id)
            coordinator.acquire_begin_immediate()

            # Idempotência por command_id (Invariante #5)
            prior = self.title_repo.get_settlement_by_command_id(cmd_id, session=s)
            if prior is not None:
                if (
                    prior.title_id != dto.title_id
                    or Decimal(str(prior.amount)).quantize(Decimal("0.01")) != amount
                    or prior.settlement_date != dto.settlement_date
                    or prior.is_reversal
                ):
                    raise ValidationError(
                        "O identificador do comando de baixa já foi utilizado com outros dados."
                    )
                return self._to_settlement_dto(prior)

            title = self.title_repo.get_title_by_id(dto.title_id, session=s)
            # C-04 (Inc 179): título escondido responde como inexistente, antes de qualquer regra.
            if title is None or title.id in hidden_private_title_ids(s):
                raise EntityNotFoundError("Título financeiro não encontrado.")
            if title.status == TitleStatus.CANCELLED.value:
                raise ValidationError("Não é possível baixar um título cancelado.")
            if title.status == TitleStatus.SETTLED.value:
                raise ValidationError("Este título já está integralmente liquidado.")

            check_money_date(  # D14
                dto.settlement_date, date.today(),
                # Título antigo com emissão futura (hoje recusada) ainda pode ser baixado hoje.
                what="da baixa", not_before=min(title.issue_date, date.today()), not_before_label="da emissão do título",
            )

            orig = Decimal(str(title.original_amount)).quantize(Decimal("0.01"))
            settled = Decimal(str(title.settled_amount)).quantize(Decimal("0.01"))
            remaining = (orig - settled).quantize(Decimal("0.01"))
            if amount > remaining:
                raise ValidationError(
                    f"O valor informado ({format_currency(amount)}) excede o saldo em aberto do título ({format_currency(remaining)})."
                )

            tx_id: str | None = None
            if dto.record_in_finance:
                tx_type = (
                    TransactionType.ENTRADA
                    if title.title_type == TitleType.RECEIVABLE.value
                    else TransactionType.SAIDA
                )
                if dto.category_id:
                    self._check_category(s, dto.category_id, tx_type)
                cat_id = dto.category_id or self._default_category_id(s, tx_type, title.origin_type)
                fin_tx = FinancialTransaction(
                    transaction_date=dto.settlement_date,
                    description=f"{SETTLEMENT_PREFIX}{title.description}",
                    amount=amount,
                    transaction_type=tx_type,
                    category_id=cat_id,
                    member_id=title.member_id,
                    payment_method=dto.payment_method,
                    notes=dto.reason.strip() if dto.reason else f"Título {title.id[:8]}",
                    responsible_user=operator_name,
                )
                fin_tx.validate()
                saved_tx = self.finance_repo.add_transaction(fin_tx, commit=False, session=s)
                tx_id = saved_tx.id

            now = utc_now()
            settlement = FinancialTitleSettlementModel(
                id=str(uuid4()),
                created_at=now,
                updated_at=now,
                deleted_at=None,
                version=1,
                device_id=self.title_repo._device_id,
                sync_status=SyncStatus.LOCAL_ONLY.value,
                title_id=title.id,
                settlement_date=dto.settlement_date,
                amount=amount,
                payment_method=dto.payment_method.value,
                financial_transaction_id=tx_id,
                command_id=cmd_id,
                is_reversal=False,
                reversed_settlement_id=None,
                reason=dto.reason.strip() if dto.reason else None,
                responsible_user=operator_name,
            )
            saved_settlement = self.title_repo.add_settlement(settlement, commit=False, session=s)

            new_settled = (settled + amount).quantize(Decimal("0.01"))
            title.settled_amount = new_settled
            title.status = (
                TitleStatus.SETTLED.value
                if new_settled >= orig
                else TitleStatus.PARTIALLY_SETTLED.value
            )
            title.updated_at = now
            title.version += 1

            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="FinancialTitle",
                entity_id=title.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "settlement_id": saved_settlement.id,
                    "amount": str(amount),
                    "new_settled": str(new_settled),
                    "status": title.status,
                    "financial_transaction_id": tx_id,
                    **_private_origin_marker(s, title.origin_type, title.origin_id),
                },
                session=s,
            )
            result = self._to_settlement_dto(saved_settlement)
            if not is_external:
                s.commit()
            else:
                s.flush()
            return result
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()

    def reverse_settlement(
        self,
        settlement_id: str,
        *,
        command_id: str,
        reason: str,
        reversal_date: date | None = None,
        session: Session | None = None,
        allow_retention_compensation: bool = False,
    ) -> FinancialTitleSettlementDTO:
        """Estorna uma baixa específica com lançamento compensatório atômico e idempotência.

        A baixa de uma retenção de contribuição só é estornada junto com a contribuição, por
        ``ContributionService.reverse_retention`` (que passa ``allow_retention_compensation=True``).
        """
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        cmd_id = (command_id or "").strip()
        clean_reason = (reason or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de estorno é obrigatório.")
        if not clean_reason:
            raise ValidationError("Informe o motivo do estorno da baixa.")
        rev_date = reversal_date or date.today()

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.title_repo._device_id)
            coordinator.acquire_begin_immediate()

            prior = self.title_repo.get_settlement_by_command_id(cmd_id, session=s)
            if prior is not None:
                if (
                    not prior.is_reversal
                    or prior.reversed_settlement_id != settlement_id
                    or (prior.reason or "") != clean_reason
                ):
                    raise ValidationError(
                        "O identificador do comando de estorno já foi utilizado com outros dados."
                    )
                return self._to_settlement_dto(prior)

            original = self.title_repo.get_settlement_by_id(settlement_id, session=s)
            # C-04 (Inc 179): baixa de título escondido responde como inexistente.
            if original is None or original.title_id in hidden_private_title_ids(s):
                raise EntityNotFoundError("Baixa financeira não encontrada para estorno.")
            if original.is_reversal:
                raise ValidationError("Não é possível estornar um registro que já é estorno.")
            check_money_date(  # R5-06
                rev_date, date.today(),
                what="do estorno", not_before=original.settlement_date, not_before_label="da baixa estornada",
            )
            if self.title_repo.has_reversal_for(original.id, session=s):
                raise ValidationError("Esta baixa financeira já foi estornada anteriormente.")
            if not allow_retention_compensation and is_retention(original):
                raise ValidationError(
                    "Esta baixa é uma retenção de contribuição no acerto e não pode ser estornada sozinha. "
                    "Use \"Estornar Retenção\": ele devolve o valor ao repasse e a contribuição volta a "
                    "ficar a cobrar."
                )

            title = self.title_repo.get_title_by_id(original.title_id, session=s)
            if title is None:
                raise EntityNotFoundError("Título financeiro vinculado à baixa não encontrado.")

            rev_amount = Decimal(str(original.amount)).quantize(Decimal("0.01"))
            tx_id: str | None = None
            if original.financial_transaction_id is not None:
                # Lançamento compensatório no sentido oposto
                comp_type = (
                    TransactionType.SAIDA
                    if title.title_type == TitleType.RECEIVABLE.value
                    else TransactionType.ENTRADA
                )
                cat_id = self._default_category_id(s, comp_type)
                comp_id = settlement_reversal_transaction_id(original.financial_transaction_id)
                comp_tx = FinancialTransaction(
                    id=comp_id,
                    transaction_date=rev_date,
                    description=f"{SETTLEMENT_REVERSAL_PREFIX}{title.description}",
                    amount=rev_amount,
                    transaction_type=comp_type,
                    category_id=cat_id,
                    member_id=title.member_id,
                    payment_method=PaymentMethod(original.payment_method),
                    notes=f"Estorno da baixa {original.id[:8]} — {clean_reason}",
                    responsible_user=operator_name,
                )
                comp_tx.validate()
                saved_comp = self.finance_repo.add_transaction(comp_tx, commit=False, session=s)
                tx_id = saved_comp.id

            now = utc_now()
            rev_model = FinancialTitleSettlementModel(
                id=str(uuid4()),
                created_at=now,
                updated_at=now,
                deleted_at=None,
                version=1,
                device_id=self.title_repo._device_id,
                sync_status=SyncStatus.LOCAL_ONLY.value,
                title_id=title.id,
                settlement_date=rev_date,
                amount=rev_amount,
                payment_method=original.payment_method,
                financial_transaction_id=tx_id,
                command_id=cmd_id,
                is_reversal=True,
                reversed_settlement_id=original.id,
                reason=clean_reason,
                responsible_user=operator_name,
            )
            saved_rev = self.title_repo.add_settlement(rev_model, commit=False, session=s)

            current_settled = Decimal(str(title.settled_amount)).quantize(Decimal("0.01"))
            new_settled = max(ZERO, (current_settled - rev_amount).quantize(Decimal("0.01")))
            title.settled_amount = new_settled
            title.status = (
                TitleStatus.OPEN.value
                if new_settled == ZERO
                else TitleStatus.PARTIALLY_SETTLED.value
            )
            title.updated_at = now
            title.version += 1

            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="FinancialTitle",
                entity_id=title.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "reversal_id": saved_rev.id,
                    "reversed_settlement_id": original.id,
                    "amount": str(rev_amount),
                    "reason": clean_reason,
                    "status": title.status,
                    **_private_origin_marker(s, title.origin_type, title.origin_id),
                },
                session=s,
            )
            result = self._to_settlement_dto(saved_rev)
            if not is_external:
                s.commit()
            else:
                s.flush()
            return result
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()

    def cancel_title(self, title_id: str, *, reason: str) -> FinancialTitleDTO:
        """Cancela um título em aberto que ainda não possui nenhuma baixa registrada."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValidationError("Informe o motivo do cancelamento do título.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.title_repo._device_id)
                coordinator.acquire_begin_immediate()

                title = self.title_repo.get_title_by_id(title_id, session=s)
                # C-04 (Inc 179): sem isso, "já possui baixa" revelaria o título escondido.
                if title is None or title.id in hidden_private_title_ids(s):
                    raise EntityNotFoundError("Título financeiro não encontrado.")
                if title.status == TitleStatus.CANCELLED.value:
                    return self._to_title_dto(title)
                if Decimal(str(title.settled_amount)) > ZERO:
                    raise ValidationError(
                        "Não é possível cancelar um título que já possui baixa registrada. Estorne as baixas primeiro."
                    )
                fixations = s.execute(
                    select(PriceFixationModel).where(
                        PriceFixationModel.payable_title_id == title.id,
                        PriceFixationModel.status == PriceFixationStatus.CONFIRMED.value,
                        PriceFixationModel.deleted_at.is_(None),
                    )
                ).scalars().all()
                refuse_if_price_was_sold(s, fixations, subject="Este título não pode ser cancelado")

                title.status = TitleStatus.CANCELLED.value
                title.notes = f"{title.notes} | Cancelado: {clean_reason}" if title.notes else f"Cancelado: {clean_reason}"
                title.updated_at = utc_now()
                title.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="FinancialTitle",
                    entity_id=title.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "status": title.status,
                        "reason": clean_reason,
                        **_private_origin_marker(s, title.origin_type, title.origin_id),
                    },
                    session=s,
                )
                self._release_contribution(s, title, clean_reason, operator_name, operator_id)
                # E3 (22/12/2026): sem a dívida, o preço fixado que a gerou também deixa de valer.
                for fixation in fixations:
                    fixation.status = PriceFixationStatus.CANCELLED.value
                    fixation.notes = f"Título cancelado: {clean_reason}"
                    fixation.updated_at = title.updated_at
                    fixation.version += 1
                    self.audit_repo.log(
                        action=AuditAction.UPDATE,
                        entity_name="PriceFixation",
                        entity_id=fixation.id,
                        user=operator_name,
                        user_id=operator_id,
                        details={"status": fixation.status, "reason": fixation.notes},
                        session=s,
                    )
                result = self._to_title_dto(title)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def _release_contribution(
        self, s: Session, title: FinancialTitleModel, reason: str, user: str, user_id: str | None
    ) -> None:
        """Sem o título, a contribuição volta a "Calculada": pode ser cobrada de novo ou retida (D13)."""
        if title.origin_type != TitleOriginType.CONTRIBUTION.value:
            return
        for row in s.execute(
            select(ContributionAssessmentModel).where(
                ContributionAssessmentModel.title_id == title.id,
                ContributionAssessmentModel.status == ContributionAssessmentStatus.RECOGNIZED.value,
                ContributionAssessmentModel.deleted_at.is_(None),
            )
        ).scalars():
            row.status = ContributionAssessmentStatus.CALCULATED.value
            row.title_id = None
            row.updated_at = title.updated_at
            row.version += 1
            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="ContributionAssessment",
                entity_id=row.id,
                user=user,
                user_id=user_id,
                details={"status": row.status, "modality": row.modality, "reason": f"Título cancelado: {reason}"},
                session=s,
            )

    def get_projected_cash_flow(
        self,
        *,
        as_of: date | None = None,
        horizon_days: int = 30,
    ) -> ProjectedCashFlowDTO:
        """Apura saldo realizado de caixa separado de recebíveis/pagáveis previstos e vencidos (F03).

        Realizado = entradas − saídas até a data de referência. O lançamento com data posterior, dentro
        do horizonte, é previsto: soma em a receber ou a pagar até o dia dele chegar (D15, 22/12/2026).
        Projetado = realizado + a receber − a pagar.
        """
        SessionContext.require_permission(Permission.FINANCE_READ)
        ref_date = as_of or date.today()
        if type(horizon_days) is not int or not 1 <= horizon_days <= 3650:
            raise ValidationError("Informe um horizonte entre 1 e 3.650 dias.")
        horizon_end = ref_date + timedelta(days=horizon_days)

        with self._create_session() as s:
            realized = ZERO
            overdue_rec = ZERO
            upcoming_rec = ZERO
            overdue_pay = ZERO
            upcoming_pay = ZERO
            for tx in FinanceRepository(session=s).list_transactions(end_date=horizon_end):
                is_income = tx.transaction_type == TransactionType.ENTRADA
                if tx.transaction_date <= ref_date:
                    realized += tx.amount if is_income else -tx.amount
                elif is_income:
                    upcoming_rec += tx.amount
                else:
                    upcoming_pay += tx.amount
            realized = realized.quantize(Decimal("0.01"))

            # Os cards somam também os títulos de venda particular, sem detalhe: mesma regra do
            # alerta de vencidos ("Manter o total", 13/12/2026) e da prestação de contas; o total
            # fecha com o caixa, que também mostra o valor das baixas (C-02, Inc 179).
            for row in self.title_repo.list_open_titles(session=s):
                remaining = (
                    Decimal(str(row.original_amount)) - Decimal(str(row.settled_amount))
                ).quantize(Decimal("0.01"))
                if remaining <= ZERO:
                    continue
                if row.due_date > horizon_end:
                    continue
                is_overdue = row.due_date < ref_date
                if row.title_type == TitleType.RECEIVABLE.value:
                    if is_overdue:
                        overdue_rec += remaining
                    else:
                        upcoming_rec += remaining
                else:
                    if is_overdue:
                        overdue_pay += remaining
                    else:
                        upcoming_pay += remaining

            projected = (
                realized + overdue_rec + upcoming_rec - overdue_pay - upcoming_pay
            ).quantize(Decimal("0.01"))

            return ProjectedCashFlowDTO(
                as_of=ref_date,
                horizon_days=horizon_days,
                realized_balance=realized,
                overdue_receivables=overdue_rec.quantize(Decimal("0.01")),
                upcoming_receivables=upcoming_rec.quantize(Decimal("0.01")),
                overdue_payables=overdue_pay.quantize(Decimal("0.01")),
                upcoming_payables=upcoming_pay.quantize(Decimal("0.01")),
                projected_balance=projected,
            )
