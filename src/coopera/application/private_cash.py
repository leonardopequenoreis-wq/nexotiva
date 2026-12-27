# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O caixa das vendas particulares do cooperado: o que é reservado e quem pode ver.

Decisão do responsável pelo produto (13/12/2026, "Esconder detalhe"; C-03, Inc 180): o lançamento de caixa da
baixa, ou do estorno, de um título de venda particular mantém valor, tipo e categoria, para o caixa fechar, mas
não mostra a descrição do título, o cooperado nem as observações a quem não tem PRIVATE_MEMBER_READ.

X-05 (27/12/2026): o lançamento viaja para as outras estações, e o título não. Escondido só na tela, o detalhe
aparecia inteiro no outro computador. Por isso ele não é mais gravado no caixa: fica no título e na baixa, que
não saem desta estação, e é montado a partir deles para quem pode ver. O caixa das demais contribuições diz o tipo
da venda ("sobre venda mediada"), para a outra estação saber que não era particular.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.domain.entities import FinancialTransaction, utc_now
from coopera.domain.value_objects import (
    AuditAction,
    CommercialModality,
    Permission,
    TitleOriginType,
)
from coopera.infrastructure.database.models import (
    ContributionAssessmentModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    FinancialTransactionModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import (
    PRIVATE_CASH_REVERSAL_LABEL,
    PRIVATE_CASH_SETTLEMENT_LABEL,
    SETTLEMENT_PREFIX,
    SETTLEMENT_REVERSAL_PREFIX,
    TITLE_ENTRY_PREFIXES,
    FinanceRepository,
)

CONTRIBUTION_TITLE_PREFIX = "Contribuição operacional ("
CONTRIBUTION_CASH_PREFIXES = (
    f"{SETTLEMENT_PREFIX}{CONTRIBUTION_TITLE_PREFIX}", f"{SETTLEMENT_REVERSAL_PREFIX}{CONTRIBUTION_TITLE_PREFIX}"
)
# As vendas que não são particulares. Uma modalidade nova fica reservada até entrar aqui.
_OPEN_SALES = {
    CommercialModality.COOP_LED.value: "venda da cooperativa",
    CommercialModality.MEDIATED_DIRECT.value: "venda mediada",
}


@dataclass(frozen=True)
class CashDetail:
    """O que um lançamento de caixa mostra: o detalhe do título ou só a descrição genérica."""

    description: str
    member_id: str | None = None
    notes: str | None = None


def settlement_cash_detail(title: FinancialTitleModel, reason: str | None) -> CashDetail:
    """O lançamento da baixa, com o detalhe do título."""
    note = (reason or "").strip() or f"Título {title.id[:8]}"
    return CashDetail(f"{SETTLEMENT_PREFIX}{title.description}", title.member_id, note)


def reversal_cash_detail(title: FinancialTitleModel, settlement_id: str | None, reason: str | None) -> CashDetail:
    """O lançamento do estorno de uma baixa, com o detalhe do título."""
    note = f"Estorno da baixa {(settlement_id or '')[:8]} — {reason or ''}"
    return CashDetail(f"{SETTLEMENT_REVERSAL_PREFIX}{title.description}", title.member_id, note)


def reserved_cash_detail(*, is_reversal: bool) -> CashDetail:
    """O mesmo lançamento sem nada do título: é assim que a baixa particular fica gravada no caixa."""
    return CashDetail(PRIVATE_CASH_REVERSAL_LABEL if is_reversal else PRIVATE_CASH_SETTLEMENT_LABEL)


def _with_sale_kind(text: str, modality: str | None) -> str:
    """A descrição do caixa dizendo de que venda é a contribuição; sem mudança quando não se sabe."""
    kind = _OPEN_SALES.get(modality or "")
    if kind is None or not text.startswith(CONTRIBUTION_CASH_PREFIXES):
        return text
    return text.replace(CONTRIBUTION_TITLE_PREFIX, f"Contribuição operacional sobre {kind} (", 1)


def cash_detail_to_store(
    s: Session, title: FinancialTitleModel, reason: str | None, *, reversal_of: str | None = None
) -> CashDetail:
    """O que gravar no caixa numa baixa ou, com ``reversal_of``, no estorno dela. É isto que sai do computador."""
    if is_private_title(s, title.origin_type, title.origin_id):
        return reserved_cash_detail(is_reversal=reversal_of is not None)
    detail = settlement_cash_detail(title, reason) if reversal_of is None else reversal_cash_detail(title, reversal_of, reason)
    if title.origin_type != TitleOriginType.CONTRIBUTION.value:
        return detail
    assessment = s.get(ContributionAssessmentModel, title.origin_id)
    return replace(detail, description=_with_sale_kind(detail.description, assessment and assessment.modality))


# Inc 167: o título nascido de apuração de venda particular é dado privado do cooperado, como a própria apuração
# (S01, Inc 152). Sem PRIVATE_MEMBER_READ ele fica fora das listas, da consulta por id e do extrato; seus
# registros na trilha levam a modalidade, para serem mascarados.
def hidden_private_title_ids(s: Session) -> frozenset[str]:
    """Ids dos títulos de venda particular que o operador atual não pode ver (vazio com a permissão)."""
    if SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
        return frozenset()
    return private_title_ids(s)


def private_title_ids(s: Session) -> frozenset[str]:
    """Ids de todos os títulos nascidos de apuração de venda particular, sem olhar a permissão.

    C-01 (Inc 179): o extrato pedido sem particulares usa esta lista também para quem tem a permissão; antes o
    filtro só olhava a permissão e o título particular entrava no PDF.
    """
    return frozenset(
        s.execute(
            select(FinancialTitleModel.id)
            .join(ContributionAssessmentModel, ContributionAssessmentModel.id == FinancialTitleModel.origin_id)
            .where(
                FinancialTitleModel.origin_type == TitleOriginType.CONTRIBUTION.value,
                ContributionAssessmentModel.modality == CommercialModality.PRIVATE_MEMBER.value,
            )
        ).scalars()
    )


def is_private_title(s: Session, origin_type: object, origin_id: str | None) -> bool:
    """Se o título nasceu de uma venda particular do cooperado."""
    if getattr(origin_type, "value", origin_type) != TitleOriginType.CONTRIBUTION.value or not origin_id:
        return False
    assessment = s.get(ContributionAssessmentModel, origin_id)
    return assessment is not None and assessment.modality == CommercialModality.PRIVATE_MEMBER.value


def _settled_here(s: Session) -> list[tuple[FinancialTitleSettlementModel, FinancialTitleModel]]:
    """Baixas e estornos de títulos particulares desta estação que passaram pelo caixa."""
    settlement, title = FinancialTitleSettlementModel, FinancialTitleModel
    rows = s.execute(
        select(settlement, title)
        .join(title, title.id == settlement.title_id)
        .join(ContributionAssessmentModel, ContributionAssessmentModel.id == title.origin_id)
        .where(
            title.origin_type == TitleOriginType.CONTRIBUTION.value,
            ContributionAssessmentModel.modality == CommercialModality.PRIVATE_MEMBER.value,
            settlement.financial_transaction_id.is_not(None),
        )
    )
    return [(row, owner) for row, owner in rows]


def _settled_elsewhere(s: Session) -> dict[str, CashDetail]:
    """Baixas de contribuição feitas em outro computador, com o detalhe escrito.

    Até 27/12/2026 o programa mandava o detalhe também das vendas particulares, com o mesmo texto das outras. Daqui
    não dá para separar umas das outras, porque a apuração ficou lá: na dúvida, o detalhe fica reservado até a outra
    estação, já atualizada, mandar um pacote (:func:`correct_contribution_cash`).
    """
    transaction = FinancialTransactionModel
    here = select(FinancialTitleSettlementModel.financial_transaction_id).where(
        FinancialTitleSettlementModel.financial_transaction_id.is_not(None)
    )
    rows = s.execute(
        select(transaction.id, transaction.description).where(
            or_(*(transaction.description.startswith(prefix, autoescape=True) for prefix in CONTRIBUTION_CASH_PREFIXES)),
            transaction.id.not_in(here),
        )
    )
    return {
        tx_id: reserved_cash_detail(is_reversal=text.startswith(SETTLEMENT_REVERSAL_PREFIX)) for tx_id, text in rows
    }


def _reveals(hide_all: bool) -> bool:
    return not hide_all and SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ)


def private_cash_details(
    s: Session, *, hide_all: bool = False, listed: Iterable[str] | None = None
) -> dict[str, CashDetail]:
    """O que mostrar nos lançamentos de caixa das vendas particulares, conforme quem está usando o programa.

    Com PRIVATE_MEMBER_READ, o detalhe vem do título, que só existe na estação que fez a baixa. Sem a permissão,
    ou com ``hide_all`` (o extrato do cooperado sem particulares), só a descrição genérica. ``listed``, com as
    descrições que a tela vai mostrar, poupa as consultas que não mudariam nenhuma delas.
    """
    reveal = _reveals(hide_all)
    texts = None if listed is None else list(listed)
    if reveal and texts is not None and not any(text.startswith(TITLE_ENTRY_PREFIXES) for text in texts):
        return {}
    elsewhere = not reveal and (texts is None or any(text.startswith(CONTRIBUTION_CASH_PREFIXES) for text in texts))
    details = _settled_elsewhere(s) if elsewhere else {}
    for settlement, title in _settled_here(s):
        if not reveal:
            detail = reserved_cash_detail(is_reversal=settlement.is_reversal)
        elif settlement.is_reversal:
            detail = reversal_cash_detail(title, settlement.reversed_settlement_id, settlement.reason)
        else:
            detail = settlement_cash_detail(title, settlement.reason)
        details[str(settlement.financial_transaction_id)] = detail
    return details


def private_cash_labels(s: Session, *, listed: Iterable[str] | None = None) -> dict[str, str]:
    """Só a descrição de :func:`private_cash_details`, para as telas que não mostram o cooperado."""
    return {tx_id: detail.description for tx_id, detail in private_cash_details(s, listed=listed).items()}


def show_private_cash(
    s: Session, transactions: Iterable[FinancialTransaction], *, hide_all: bool = False
) -> list[FinancialTransaction]:
    """Os lançamentos como o operador atual pode vê-los (C-03, Inc 180; X-05)."""
    items = list(transactions)
    details = private_cash_details(s, hide_all=hide_all, listed=[t.description for t in items]) if items else {}
    if not details:
        return items
    return [
        replace(t, description=shown.description, member_id=shown.member_id, notes=shown.notes)
        if (shown := details.get(t.id)) else t
        for t in items
    ]


def contributions_in_doubt(s: Session) -> frozenset[str]:
    """Lançamentos de contribuição de outra estação que podem ser de venda particular (:func:`_settled_elsewhere`)."""
    return frozenset(_settled_elsewhere(s))


def _outdated_cash(s: Session) -> dict[str, CashDetail]:
    """Baixas de contribuição desta estação que uma versão anterior gravou, com o texto que devem ter."""
    cash, settlement, title = FinancialTransactionModel, FinancialTitleSettlementModel, FinancialTitleModel
    rows = s.execute(
        select(
            cash.id, cash.description, cash.member_id, cash.notes, settlement.is_reversal,
            ContributionAssessmentModel.modality,
        )
        .join(settlement, settlement.financial_transaction_id == cash.id)
        .join(title, title.id == settlement.title_id)
        .join(ContributionAssessmentModel, ContributionAssessmentModel.id == title.origin_id)
        .where(cash.deleted_at.is_(None), title.origin_type == TitleOriginType.CONTRIBUTION.value)
    )
    outdated = {}
    for tx_id, description, member_id, notes, is_reversal, modality in rows:
        stored = CashDetail(description, member_id, notes)
        if modality == CommercialModality.PRIVATE_MEMBER.value:
            wanted = reserved_cash_detail(is_reversal=is_reversal)
        else:
            wanted = replace(stored, description=_with_sale_kind(description, modality))
        if wanted != stored:
            outdated[tx_id] = wanted
    return outdated


def count_outdated_cash(s: Session) -> int:
    """Quantos lançamentos o próximo pacote vai corrigir. Sem isto, a tela diria que não há nada a enviar."""
    return len(_outdated_cash(s))


def correct_contribution_cash(s: Session) -> int:
    """Corrige, antes de preparar um pacote, as baixas de contribuição gravadas por uma versão anterior (X-05).

    Da venda particular sai todo o detalhe; as outras passam a dizer o tipo da venda. Cada correção é um evento
    comum: vai no pacote e acerta também as estações que já receberam o texto antigo. Valor, data, tipo e categoria
    não mudam. O histórico de sincronização não é reescrito. Devolve quantos lançamentos foram corrigidos.
    """
    repository, audit = FinanceRepository(session=s), AuditRepository(session=s)
    outdated = _outdated_cash(s)
    for tx_id, wanted in outdated.items():
        repository.update_transaction(
            replace(
                repository.get_transaction_by_id(tx_id), description=wanted.description, member_id=wanted.member_id,
                notes=wanted.notes, updated_at=utc_now(),
            ),
            commit=False,
        )
        private = wanted.description in (PRIVATE_CASH_SETTLEMENT_LABEL, PRIVATE_CASH_REVERSAL_LABEL)
        audit.log(
            action=AuditAction.UPDATE, entity_name="FinancialTransaction", entity_id=tx_id,
            user=SessionContext.get_current_username(), user_id=SessionContext.get_current_user_id(), session=s,
            details={
                "description": wanted.description,
                "reason": "Detalhe de venda particular retirado do caixa" if private else "Tipo da venda na descrição",
            },
        )
    return len(outdated)
