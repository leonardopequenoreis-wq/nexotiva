# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conferência dos números gravados, somente leitura (etapa 6 da qualidade, 22/12/2026).

Refaz cada conta a partir dos registros de origem e compara com o que está gravado. Serve para achar
estrago de versão antiga ou de falha futura; nada é corrigido sozinho. As contas daqui não chamam as
funções que gravaram os valores, para um erro nelas não esconder o próprio erro.
"""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.contribution_service import resolve_policy_in_session
from coopera.application.deliveries_elsewhere import moved_elsewhere
from coopera.application.fixation_rules import released_and_priced
from coopera.application.numeric_integrity import scan_inexact_numeric_values
from coopera.application.private_cash import private_title_ids
from coopera.application.receiving_service import ReceivingService
from coopera.application.session_context import SessionContext
from coopera.domain.custody import CustodyKey
from coopera.domain.entities import sale_calendar_date
from coopera.domain.money_dates import FUTURE_TOLERANCE_DAYS
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.reservations import current_status
from coopera.domain.value_objects import (
    BankEntryDirection,
    BankReconciliationStatus,
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    CustodyAuthorizationStatus,
    MovementType,
    Permission,
    PriceFixationStatus,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    StockReservationStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
    TransactionType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BankStatementEntryModel,
    Base,
    CommercialOperationDeliveryModel,
    CommercialOperationModel,
    ContractItemSaleLinkModel,
    ContributionAssessmentModel,
    CustodyAuthorizationModel,
    DeliveryRejectionDestinationModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    FinancialTransactionModel,
    InventoryMovementModel,
    MemberModel,
    PriceFixationModel,
    ProductModel,
    ReceivingModel,
    SaleDeliveryModel,
    SaleItemMemberOriginModel,
    SaleItemModel,
    SaleModel,
    SalePaymentModel,
    SalePaymentReversalModel,
    StockReservationModel,
)
from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository
from coopera.utils.formatting import format_count, format_currency, format_quantity, plural

CENT = Decimal("0.01")
ZERO = Decimal(0)


@dataclass(frozen=True)
class BooksCheckItemDTO:
    """Uma conta conferida: quantos registros entraram e o que não fechou."""

    name: str
    checked: int
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class BooksCheckDTO:
    items: tuple[BooksCheckItemDTO, ...]

    @property
    def problems(self) -> int:
        return sum(len(item.problems) for item in self.items)

    def as_text(self) -> str:
        """Resultado em texto simples, para a tela e para copiar."""
        lines = []
        for item in self.items:
            state = "confere" if not item.problems else f"{format_count(len(item.problems))} para verificar"
            amount = f"{format_count(item.checked)} {'conferido' if item.checked == 1 else 'conferidos'}"
            lines.append(f"{item.name}: {state} ({amount})" if item.checked else f"{item.name}: sem registros")
            lines += [f"   • {problem}" for problem in item.problems]
        return "\n".join(lines)


def _alive(session: Session, model):
    return session.execute(select(model).where(model.deleted_at.is_(None))).scalars().all()


def _money(quantity: Decimal, price: Decimal) -> Decimal:
    # Conta própria, de propósito: se a do programa mudar por engano, a conferência acusa.
    return (quantity * price).quantize(CENT, rounding=ROUND_HALF_UP)


class BooksCheckService:
    """Confere vendas, caixa, títulos, entregas, origem, contribuições e estoque."""

    def __init__(self, receiving_service: ReceivingService | None = None) -> None:
        self.receiving_service = receiving_service or ReceivingService()

    def run(self) -> BooksCheckDTO:
        # As mensagens citam valores de títulos particulares: só quem pode vê-los faz a conferência.
        SessionContext.require_permission(Permission.AUDIT_READ)
        SessionContext.require_permission(Permission.PRIVATE_MEMBER_READ)
        checks: tuple[Callable[[Session], BooksCheckItemDTO], ...] = (
            self._sales, self._sale_cash, self._titles, self._title_cash, self._fixations,
            self._weighing, self._acceptances, self._origins, self._contributions,
            self._own_stock, self._cancelled_sales, self._accepted_then_cancelled, self._delivered_by_all,
            self._bank, self._stored_values,
            self._orphans,
        )
        with get_session_factory()() as session:
            session.connection().exec_driver_sql("BEGIN")  # todas as contas sobre a mesma fotografia
            items = [check(session) for check in checks]
            session.rollback()
        items.append(self._custody(session))
        return BooksCheckDTO(tuple(items))

    def _sales(self, session: Session) -> BooksCheckItemDTO:
        totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
        problems = []
        for item in _alive(session, SaleItemModel):
            totals[item.sale_id] += item.subtotal
            if _money(item.quantity, item.unit_price) != item.subtotal:
                problems.append(
                    f"Item da venda {item.sale_id[:8]}: quantidade × preço dá "
                    f"{format_currency(_money(item.quantity, item.unit_price))}, gravado {format_currency(item.subtotal)}."
                )
        sales = _alive(session, SaleModel)
        problems += [
            f"Venda {sale.id[:8]}, de {sale.sale_date:%d/%m/%Y}: os itens somam {format_currency(totals[sale.id])}, "
            f"o total gravado é {format_currency(sale.total_amount)}."
            for sale in sales
            if totals[sale.id] != sale.total_amount
        ]
        return BooksCheckItemDTO("Total das vendas", len(sales), tuple(problems))

    @staticmethod
    def _cash_problems(session: Session, rows: list[tuple[str, str | None, Decimal, str]]) -> tuple[int, list[str]]:
        """``rows``: (o que é, lançamento de caixa, valor, tipo esperado)."""
        cash = {tx.id: tx for tx in session.execute(select(FinancialTransactionModel)).scalars()}
        problems, used, checked = [], set(), 0
        for what, tx_id, amount, kind in rows:
            if tx_id is None:
                continue
            checked += 1
            tx = cash.get(tx_id)
            if tx is None or tx.deleted_at is not None:
                problems.append(f"{what}: {format_currency(amount)} sem o lançamento correspondente no caixa.")
            elif tx.amount != amount or tx.transaction_type != kind:
                problems.append(
                    f"{what}: {format_currency(amount)}, mas o caixa tem {format_currency(tx.amount)} "
                    f"em {tx.transaction_date:%d/%m/%Y}."
                )
            elif tx_id in used:
                problems.append(f"{what}: o mesmo lançamento de caixa já responde por outra baixa.")
            used.add(tx_id)
        return checked, problems

    def _sale_cash(self, session: Session) -> BooksCheckItemDTO:
        rows = [
            (f"Recebimento da venda {p.sale_id[:8]}", p.financial_transaction_id, p.amount, TransactionType.ENTRADA.value)
            for p in _alive(session, SalePaymentModel)
        ] + [
            (f"Estorno na venda {r.sale_id[:8]}", r.financial_transaction_id, r.amount, TransactionType.SAIDA.value)
            for r in _alive(session, SalePaymentReversalModel)
        ]
        checked, problems = self._cash_problems(session, rows)
        return BooksCheckItemDTO("Recebimentos de vendas no caixa", checked, tuple(problems))

    def _titles(self, session: Session) -> BooksCheckItemDTO:
        settled: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, FinancialTitleSettlementModel):
            settled[row.title_id] += -row.amount if row.is_reversal else row.amount
        titles, problems = _alive(session, FinancialTitleModel), []
        for title in titles:
            paid, name = settled[title.id], f"Título \"{title.description}\", vencimento {title.due_date:%d/%m/%Y}"
            if paid != title.settled_amount:
                problems.append(
                    f"{name}: as baixas somam {format_currency(paid)}, gravado {format_currency(title.settled_amount)}."
                )
            expected = (
                TitleStatus.OPEN if paid == ZERO
                else TitleStatus.SETTLED if paid == title.original_amount
                else TitleStatus.PARTIALLY_SETTLED
            )
            if not ZERO <= paid <= title.original_amount:
                problems.append(f"{name}: baixado {format_currency(paid)} de {format_currency(title.original_amount)}.")
            elif title.status == TitleStatus.CANCELLED.value:
                if paid != ZERO:
                    problems.append(f"{name}: está cancelado, mas tem {format_currency(paid)} baixados.")
            elif title.status != expected.value:
                problems.append(f"{name}: a situação gravada não corresponde ao valor já baixado.")
        return BooksCheckItemDTO("Títulos e suas baixas", len(titles), tuple(problems))

    def _title_cash(self, session: Session) -> BooksCheckItemDTO:
        titles = {title.id: title for title in session.execute(select(FinancialTitleModel)).scalars()}
        kinds = {key: title.title_type for key, title in titles.items()}
        private = private_title_ids(session)
        owners = {tx.id: tx.member_id for tx in _alive(session, FinancialTransactionModel)}
        rows, swapped = [], []
        for row in _alive(session, FinancialTitleSettlementModel):
            entry = (kinds.get(row.title_id) == TitleType.RECEIVABLE.value) != row.is_reversal
            what = "Estorno de título" if row.is_reversal else "Baixa de título"
            kind = TransactionType.ENTRADA if entry else TransactionType.SAIDA
            name = f"{what} em {row.settlement_date:%d/%m/%Y}"
            rows.append((name, row.financial_transaction_id, row.amount, kind.value))
            title, cash = titles.get(row.title_id), row.financial_transaction_id
            # Título sem cooperado (frete, por exemplo) pode ter o lançamento ligado a alguém à mão.
            if title is None or not title.member_id or cash not in owners or owners[cash] == title.member_id:
                continue
            if row.title_id in private:  # X-05: o caixa da venda particular não leva o cooperado
                if owners[cash]:
                    swapped.append(
                        f"{name}: {format_currency(row.amount)} de uma venda particular está no caixa em nome de "
                        "outro cooperado. Tire o nome em Vincular Cooperado, no Financeiro."
                    )
            else:
                whose = "em nome de outro cooperado" if owners[cash] else "sem cooperado"
                swapped.append(
                    f"{name}: {format_currency(row.amount)} no caixa {whose}, e o título \"{title.description}\" tem "
                    "cooperado. Use Vincular Cooperado no Financeiro."
                )
        checked, problems = self._cash_problems(session, rows)
        problems += swapped
        return BooksCheckItemDTO("Baixas de títulos no caixa", checked, tuple(problems))

    def _fixations(self, session: Session) -> BooksCheckItemDTO:
        titles = {title.id: title for title in _alive(session, FinancialTitleModel)}
        fixations, problems = _alive(session, PriceFixationModel), []
        problems += self._priced_without_release(session, fixations)
        for row in fixations:
            name = f"Preço fixado em {row.fixation_date:%d/%m/%Y}, {format_quantity(row.fixed_quantity, row.unit)}"
            if _money(row.fixed_quantity, row.unit_price) != row.gross_amount:
                problems.append(f"{name}: quantidade × preço não dá {format_currency(row.gross_amount)}.")
            title = titles.get(row.payable_title_id or "")
            if title is None:
                continue
            open_title = title.status != TitleStatus.CANCELLED.value
            if title.original_amount != row.gross_amount:
                problems.append(f"{name}: o título a pagar é de {format_currency(title.original_amount)}.")
            if open_title and row.status == PriceFixationStatus.CANCELLED.value:
                problems.append(f"{name}: foi cancelado, mas o título de {format_currency(title.original_amount)} continua.")
        return BooksCheckItemDTO("Preços fixados e valores a pagar", len(fixations), tuple(problems))

    def _priced_without_release(self, session: Session, fixations: Sequence[PriceFixationModel]) -> list[str]:
        """25/12/2026: o preço fica só nesta estação, e a liberação dele pode ter sido desfeita em outra.

        Compara por cooperado e produto: a liberação revogada e feita de novo tem outro identificador, e o preço
        continua certo.
        """
        here = set(session.scalars(select(CustodyAuthorizationModel.id)))
        members, products = self._names(session)
        problems = []
        for member, product in sorted({
            (row.member_id, row.product_id) for row in fixations
            if row.status == PriceFixationStatus.CONFIRMED.value
            and row.custody_authorization_id and row.custody_authorization_id not in here
        }):
            released, priced = released_and_priced(session, member, product, in_doubt=True)
            if priced > released and product in products:
                unit = products[product].default_unit
                problems.append(
                    f"{members.get(member)}: {format_quantity(priced, unit)} de {products[product].name} com preço, mas só "
                    f"{format_quantity(released, unit)} liberados. Uma liberação feita em outra estação foi revogada. Se o "
                    "preço vale, libere o produto de novo; se não vale, cancele o título dele em Financeiro, na aba Títulos."
                )
        return problems

    def _weighing(self, session: Session) -> BooksCheckItemDTO:
        """Bruto - tara = líquido; aceito até o líquido, conforme a situação; preço fixado até o aceito."""
        rows, problems = _alive(session, ReceivingModel), []
        accepted: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        for row in rows:
            name = f"Entrega de {row.member_name} em {row.occurred_on:%d/%m/%Y}, {row.product_name}"
            if row.gross_quantity is not None and row.gross_quantity - (row.tare_quantity or ZERO) != row.net_quantity:
                problems.append(
                    f"{name}: peso bruto menos tara dá "
                    f"{format_quantity(row.gross_quantity - (row.tare_quantity or ZERO), row.unit)}, o líquido gravado é "
                    f"{format_quantity(row.net_quantity, row.unit)}."
                )
            taken = row.accepted_quantity or ZERO
            fits = {
                ReceivingStatus.ACCEPTED.value: taken == row.net_quantity,
                ReceivingStatus.PARTIALLY_ACCEPTED.value: ZERO < taken < row.net_quantity,
                ReceivingStatus.REJECTED.value: taken == ZERO,
            }
            if not fits.get(row.status, ZERO <= taken <= row.net_quantity):
                problems.append(
                    f"{name}: aceitos {format_quantity(taken, row.unit)} de {format_quantity(row.net_quantity, row.unit)}, "
                    "e a situação gravada não corresponde."
                )
            if row.status in (ReceivingStatus.ACCEPTED.value, ReceivingStatus.PARTIALLY_ACCEPTED.value):
                accepted[row.member_id, row.product_id] += taken
        by_id = {row.id: row for row in rows}
        for branch in ReceivingRepository(session=session).correction_branches():
            # X-09 (27/12/2026): as correções são da mesma mercadoria, e só a maior pode ter chegado.
            repeated = [by_id[receipt].accepted_quantity or ZERO for receipt in sorted(branch)]
            row = by_id[min(branch)]
            accepted[row.member_id, row.product_id] -= sum(repeated, ZERO) - max(repeated)
            if sum(quantity > ZERO for quantity in repeated) > 1:
                problems.append(
                    f"Entrega de {row.member_name} em {row.occurred_on:%d/%m/%Y}, {row.product_name}: há "
                    f"{format_count(len(repeated))} correções valendo ao mesmo tempo para a mesma mercadoria. Em Recebimentos, "
                    "estorne a que está errada."
                )
        fixed: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, PriceFixationModel):
            if row.status == PriceFixationStatus.CONFIRMED.value:
                fixed[row.member_id, row.product_id] += row.fixed_quantity
        members, products = self._names(session)
        problems += [
            f"{members.get(member)}: {format_quantity(quantity, products[product].default_unit)} de "
            f"{products[product].name} com preço fixado, mas só {format_quantity(accepted[member, product], products[product].default_unit)} entregues."
            for (member, product), quantity in fixed.items()
            if quantity > accepted[member, product] and product in products
        ]
        return BooksCheckItemDTO("Pesagem e aceite das entregas dos cooperados", len(rows), tuple(problems))

    @staticmethod
    def _names(session: Session) -> tuple[dict[str, str], dict[str, ProductModel]]:
        """Nomes, inclusive de cadastros excluídos: o registro antigo continua citando os dois."""
        members = dict(session.execute(select(MemberModel.id, MemberModel.name)).all())
        return members, {row.id: row for row in session.execute(select(ProductModel)).scalars()}

    def _acceptances(self, session: Session) -> BooksCheckItemDTO:
        """Aceito + recusado = entregue; destino até o recusado; devolvido até o que ficou com o comprador."""
        destined: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, DeliveryRejectionDestinationModel):
            destined[row.source_id] += row.quantity
        rows, problems = _alive(session, SaleDeliveryModel), []
        kept: dict[str, Decimal] = defaultdict(lambda: ZERO)
        last: dict[str, SaleDeliveryModel] = {}
        for row in rows:
            if row.delivery_type == SaleDeliveryType.RETURN.value:
                kept[row.sale_item_id] -= row.quantity
                last[row.sale_item_id] = row
                continue
            name = f"Entrega da venda {row.sale_id[:8]} em {row.delivery_date:%d/%m/%Y}"
            kept[row.sale_item_id] += row.quantity - destined[row.id]
            if row.accepted_quantity is None:
                continue
            kept[row.sale_item_id] += row.accepted_quantity - (row.quantity - destined[row.id])
            refused = row.rejected_quantity or ZERO
            if row.accepted_quantity < ZERO or refused < ZERO or row.accepted_quantity + refused != row.quantity:
                problems.append(
                    f"{name}: aceitos {format_quantity(row.accepted_quantity, row.unit)} e recusados "
                    f"{format_quantity(refused, row.unit)} não somam os {format_quantity(row.quantity, row.unit)} entregues."
                )
            if destined[row.id] > refused:
                problems.append(
                    f"{name}: {format_quantity(destined[row.id], row.unit)} com destino de recusa, mas só "
                    f"{format_quantity(refused, row.unit)} recusados."
                )
        at_once = self._sold_at_once(session)
        problems += [
            f"Venda {row.sale_id[:8]}: o comprador devolveu {format_quantity(-kept[item_id], row.unit)} a mais do que recebeu."
            for item_id, row in last.items()
            if kept[item_id] < ZERO and (row.sale_id, row.product_id) not in at_once
        ]
        for item, sale in session.execute(
            select(SaleItemModel, SaleModel).join(SaleModel, SaleModel.id == SaleItemModel.sale_id).where(
                SaleItemModel.id.in_([key for key, quantity in kept.items() if quantity > ZERO]),
                SaleItemModel.deleted_at.is_(None), SaleModel.deleted_at.is_(None),
                SaleModel.status != SaleStatus.CANCELLED.value,
            )
        ):
            # A baixa na hora já entregou tudo: ali só cabe repor o que foi devolvido.
            total = kept[item.id] + (item.quantity if (sale.id, item.product_id) in at_once else ZERO)
            if total > item.quantity:
                problems.append(
                    f"Venda {sale.id[:8]}: foram vendidos {format_quantity(item.quantity, item.unit)}, mas as entregas "
                    f"deixam {format_quantity(total, item.unit)} com o comprador. Confira os aceites em Vendas → Entregas."
                )
        for row in _alive(session, CommercialOperationDeliveryModel):
            rows.append(row)
            if row.accepted_quantity + row.rejected_quantity != row.delivered_quantity or row.accepted_quantity < ZERO:
                problems.append(
                    f"Entrega intermediada de {row.delivery_date:%d/%m/%Y}: aceito e recusado não somam os "
                    f"{format_quantity(row.delivered_quantity, row.unit)} entregues."
                )
        return BooksCheckItemDTO("Aceites, recusas e devoluções das vendas", len(rows), tuple(problems))

    @staticmethod
    def _sold_at_once(session: Session) -> set[tuple[str, str]]:
        """Vendas em que o produto saiu na hora, sem entrega registrada."""
        return {
            (row.reference_id, row.product_id)
            for row in _alive(session, InventoryMovementModel)
            if row.reference_type == "SALE" and row.reference_id
        }

    def _claims(self, session: Session) -> tuple[list[SaleItemMemberOriginModel], dict[str, str], dict[str, SaleItemModel]]:
        """Origens das vendas não canceladas, a liberação que prova cada uma e os itens vendidos."""
        cancelled = {sale.id for sale in _alive(session, SaleModel) if sale.status == SaleStatus.CANCELLED.value}
        items = {row.id: row for row in _alive(session, SaleItemModel) if row.sale_id not in cancelled}
        release_of = dict(session.execute(select(PriceFixationModel.id, PriceFixationModel.custody_authorization_id)).all())
        origins = sorted(
            (row for row in _alive(session, SaleItemMemberOriginModel) if row.sale_item_id in items),
            key=lambda row: (row.created_at, row.id),
        )
        proof = {
            row.id: row.custody_authorization_id or release_of.get(row.price_fixation_id or "") or "" for row in origins
        }
        return origins, proof, items

    def _over_claimed(self, session: Session) -> tuple[list[str], set[str]]:
        """Origens que passam do liberado: mensagens e itens de venda atingidos."""
        origins, proof, items = self._claims(session)
        releases = {
            row.id: row
            for row in _alive(session, CustodyAuthorizationModel)
            if row.status == CustodyAuthorizationStatus.ACTIVE.value
        }
        members, products = self._names(session)
        used: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: ZERO)
        informed: dict[str, Decimal] = defaultdict(lambda: ZERO)
        where: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        for row in origins:
            product = items[row.sale_item_id].product_id
            informed[row.sale_item_id] += row.quantity
            for key in {(row.member_id, product, proof[row.id]), (row.member_id, product, "")}:
                used[key] += row.quantity
                where[key].add(row.sale_item_id)
        problems, touched = [], set()
        for (member, product, release_id), quantity in used.items():
            if release_id:
                released = releases[release_id].quantity if release_id in releases else ZERO
            else:
                released = sum(
                    (r.quantity for r in releases.values() if (r.member_id, r.product_id) == (member, product)), ZERO
                )
            if quantity <= released:
                continue
            unit = products[product].default_unit
            touched |= where[member, product, release_id]
            what = f"a liberação {release_id[:8]}" if release_id else "o total liberado"
            problems.append(
                f"{members.get(member)}, {products[product].name}: origem de {format_quantity(quantity, unit)} em vendas, "
                f"mas {what} é de {format_quantity(released, unit)}."
            )
        for item_id, quantity in informed.items():
            item = items[item_id]
            if quantity > item.quantity:
                touched.add(item_id)
                problems.append(
                    f"Venda {item.sale_id[:8]}: origem de {format_quantity(quantity, item.unit)} para "
                    f"{format_quantity(item.quantity, item.unit)} vendidos."
                )
        return problems, touched

    def _origins(self, session: Session) -> BooksCheckItemDTO:
        problems, _ = self._over_claimed(session)
        origins, _proof, items = self._claims(session)
        void = {
            row.id for row in _alive(session, PriceFixationModel) if row.status == PriceFixationStatus.CANCELLED.value
        }
        problems += [
            f"Venda {items[row.sale_item_id].sale_id[:8]}: {format_quantity(row.quantity, row.unit)} têm como origem um "
            "preço fixado que foi cancelado."
            for row in origins
            if row.price_fixation_id in void
        ]
        at_once = self._sold_at_once(session)
        dates = dict(session.execute(select(SaleModel.id, SaleModel.sale_date)).all())
        for row in origins:
            # X-10 (27/12/2026): até aqui a origem era aceita nestas vendas, e a contribuição nunca nascia.
            item = items[row.sale_item_id]
            if (item.sale_id, item.product_id) not in at_once:
                continue
            day = sale_calendar_date(dates[item.sale_id])
            state, _policy = resolve_policy_in_session(session, CommercialModality.COOP_LED, day)
            if state == ContributionPolicyState.CONFIGURED_RATE:
                problems.append(
                    f"Venda {item.sale_id[:8]} de {day:%d/%m/%Y}: {format_quantity(row.quantity, row.unit)} têm cooperado de "
                    "origem, mas a venda saiu do estoque na hora e não gerou contribuição. Se ela é devida, cancele a venda e "
                    "registre de novo com \"Entregar depois, em partes\"; se não é, retire a origem em Vendas → Entregas."
                )
        return BooksCheckItemDTO("Origem do produto vendido", len(origins), tuple(problems))

    def _expected_shares(self, session: Session, skip: set[str]) -> tuple[dict[tuple[str, str], Decimal], set[str]]:
        """Quilos de cada cooperado aceitos e não devolvidos, por item de venda, refeitos desde a primeira entrega.

        Entre duas devoluções, os aceites completam as origens na ordem de registro. Cada devolução reduz
        todas na mesma proporção. O item com aceite desfeito antes de uma devolução volta à parte, sem conta.
        """
        origins, _, _ = self._claims(session)
        by_item: dict[str, list[SaleItemMemberOriginModel]] = defaultdict(list)
        for row in origins:
            if row.sale_item_id not in skip:
                by_item[row.sale_item_id].append(row)
        events: dict[str, list[SaleDeliveryModel]] = defaultdict(list)
        for row in _alive(session, SaleDeliveryModel):
            events[row.sale_item_id].append(row)
        shares: dict[tuple[str, str], Fraction] = defaultdict(Fraction)
        unfinished: set[str] = set()
        for item_id, rows in by_item.items():
            held, loose, waiting = [Fraction(0)] * len(rows), Fraction(0), False
            for event in sorted(events[item_id], key=lambda row: (row.created_at, row.id)):
                if event.delivery_type != SaleDeliveryType.RETURN.value:
                    waiting = waiting or event.accepted_quantity is None
                    entering = Fraction(event.accepted_quantity or ZERO)
                    for index, row in enumerate(rows):
                        taken = min(entering, Fraction(row.quantity) - held[index])
                        held[index] += taken
                        entering -= taken
                    loose += entering
                    continue
                total = sum(held) + loose
                if waiting:
                    unfinished.add(item_id)
                    break
                factor = max(Fraction(0), 1 - Fraction(event.quantity) / total) if total else Fraction(0)
                held, loose = [value * factor for value in held], loose * factor
            else:
                for index, row in enumerate(rows):
                    shares[item_id, row.member_id] += held[index]
        exact = {key: Decimal(value.numerator) / Decimal(value.denominator) for key, value in shares.items()}
        return exact, unfinished

    def _contributions(self, session: Session) -> BooksCheckItemDTO:
        """Valor = base × percentual; base = o que o comprador aceitou e não devolveu × preço; título = valor."""
        deliveries = {row.id: row for row in _alive(session, SaleDeliveryModel)}
        mediated = {row.id: row for row in _alive(session, CommercialOperationDeliveryModel)}
        operations = {row.id: row for row in _alive(session, CommercialOperationModel)}
        titles = {row.id: row for row in _alive(session, FinancialTitleModel)}
        items = {row.id: row for row in _alive(session, SaleItemModel)}
        members, _ = self._names(session)
        assessments = {row.id: row for row in _alive(session, ContributionAssessmentModel)}
        rows = [row for row in assessments.values() if row.status != ContributionAssessmentStatus.CANCELLED.value]
        problems = [
            f"{members.get(title.member_id or '', 'Cooperado')}: a contribuição foi cancelada, mas o título de "
            f"{format_currency(title.original_amount)}, com vencimento {title.due_date:%d/%m/%Y}, continua em aberto."
            for title in titles.values()
            if title.origin_type == TitleOriginType.CONTRIBUTION.value and title.status != TitleStatus.CANCELLED.value
            and title.origin_id in assessments
            and assessments[title.origin_id].status == ContributionAssessmentStatus.CANCELLED.value
        ]
        recorded: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
        for row in rows:
            name = f"Contribuição de {members.get(row.member_id or '', 'cooperado')} em {row.operation_date:%d/%m/%Y}"
            expected = _money(row.base_amount, (row.applied_rate_percent or ZERO) / 100)
            if expected != row.computed_amount:
                problems.append(
                    f"{name}: base × percentual dá {format_currency(expected)}, gravado {format_currency(row.computed_amount)}."
                )
            title = titles.get(row.title_id or "")
            charged = title is not None and title.status != TitleStatus.CANCELLED.value
            if charged and title.original_amount != row.computed_amount:
                problems.append(
                    f"{name}: é de {format_currency(row.computed_amount)}, e o título de {format_currency(title.original_amount)}."
                )
            if charged and title.member_id != row.member_id:
                problems.append(f"{name}: o título de {format_currency(title.original_amount)} está em nome de outra pessoa.")
            if row.status == ContributionAssessmentStatus.PAID.value and (
                not charged or title.settled_amount < row.computed_amount
            ):
                problems.append(f"{name}: consta como paga, mas o título dela não foi baixado.")
            if row.status == ContributionAssessmentStatus.PENDING_PRICE.value:
                if row.operation_type == "SaleDelivery":  # X-18: gravada por versão anterior
                    problems.append(
                        f"{name}: está pendente de preço, mas a venda foi de R$ 0,00 e não recebe outro. Em Vendas → "
                        "Entregas, use Desfazer Aceite, do mais recente para o mais antigo. Se foi doação, registre o "
                        "aceite de novo. Se faltou o preço, cancele a venda e registre outra com o valor certo."
                    )
                continue
            delivery, direct = deliveries.get(row.operation_id), mediated.get(row.operation_id)
            if row.operation_type == "SaleDelivery" and delivery is not None:
                recorded[delivery.sale_item_id, row.member_id or ""].append(row.base_amount)
            base = _money(direct.accepted_quantity, direct.unit_price) if direct is not None and direct.unit_price else None
            if base is not None and base != row.base_amount:
                problems.append(
                    f"{name}: a base é {format_currency(row.base_amount)}, e a entrega aceita vale {format_currency(base)}."
                )
        problems += [
            f"Entrega intermediada de {row.delivery_date:%d/%m/%Y}: a data é anterior à operação, de "
            f"{operations[row.operation_id].operation_date:%d/%m/%Y}. Confira a contribuição dela."
            for row in mediated.values()
            if row.operation_id in operations and row.delivery_date < operations[row.operation_id].operation_date
        ]
        _, over_claimed = self._over_claimed(session)
        shares, unfinished = self._expected_shares(session, over_claimed)
        cancelled = {sale.id for sale in _alive(session, SaleModel) if sale.status == SaleStatus.CANCELLED.value}
        for item_id in unfinished & {key[0] for key in recorded}:
            problems.append(
                f"Venda {items[item_id].sale_id[:8]}: contribuição não conferida, porque um aceite foi desfeito e a venda "
                "tem devolução. Registre o aceite de novo e repita a conferência."
            )
        for item_id, member in {**shares, **recorded}:
            item = items.get(item_id)
            if item is None or item.sale_id in cancelled or item_id in over_claimed | unfinished:
                continue
            bases, value = recorded.get((item_id, member), []), shares.get((item_id, member), ZERO) * item.unit_price
            # Cada apuração arredonda o seu centavo: a soma pode diferir em até meio centavo por apuração.
            if abs(sum(bases, ZERO) - value) > Decimal("0.005") * max(1, len(bases)):
                problems.append(
                    f"Venda {item.sale_id[:8]}, {members.get(member)}: a contribuição foi calculada sobre "
                    f"{format_currency(sum(bases, ZERO))}, e o produto dele que ficou com o comprador vale "
                    f"{format_currency(value.quantize(CENT, rounding=ROUND_HALF_UP))}. Em Vendas → Entregas, desfaça "
                    "e registre de novo os aceites deste item, do mais recente para o mais antigo."
                )
        return BooksCheckItemDTO("Contribuições dos cooperados", len(rows), tuple(problems))

    def _own_stock(self, session: Session) -> BooksCheckItemDTO:
        own: dict[str, Decimal] = defaultdict(lambda: ZERO)
        later: dict[str, Decimal] = defaultdict(lambda: ZERO)  # com data de amanhã em diante
        far: dict[str, date] = {}  # além da folga de um dia: a data está errada
        today = date.today()
        for row in _alive(session, InventoryMovementModel):
            if row.custody_regime == "OWN":
                moved = -row.quantity if MovementType(row.movement_type).is_exit else row.quantity
                own[row.product_id] += moved
                if row.movement_date is not None and row.movement_date > today:
                    later[row.product_id] += moved
                    if row.movement_date > today + timedelta(days=FUTURE_TOLERANCE_DAYS):
                        far[row.product_id] = max(row.movement_date, far.get(row.product_id, today))
        reserved: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, StockReservationModel):
            if current_status(row.status, row.expires_on, date.today()) == StockReservationStatus.ACTIVE:
                reserved[row.product_id] += row.quantity
        products, problems = _alive(session, ProductModel), []
        for product in products:
            balance, held = own[product.id], reserved[product.id]
            if product.id in far:
                problems.append(
                    f"{product.name}: há movimentação com a data de {far[product.id]:%d/%m/%Y}, que ainda não chegou. Confira o "
                    "relógio do computador que a registrou."
                )
            if balance < ZERO:
                problems.append(f"{product.name}: estoque próprio negativo ({format_quantity(balance, product.default_unit)}).")
            elif balance < later[product.id]:
                # X-07 (27/12/2026): a saída de hoje usava a entrada com data de amanhã.
                problems.append(
                    f"{product.name}: estoque próprio negativo em {today:%d/%m/%Y} "
                    f"({format_quantity(balance - later[product.id], product.default_unit)}). Há saída com data anterior à da "
                    "entrada."
                )
            elif held > balance:
                problems.append(
                    f"{product.name}: reservado {format_quantity(held, product.default_unit)}, "
                    f"mas só há {format_quantity(balance, product.default_unit)}."
                )
        return BooksCheckItemDTO("Estoque próprio e reservas", len(products), tuple(problems))

    def _cancelled_sales(self, session: Session) -> BooksCheckItemDTO:
        """Venda cancelada: tudo o que saiu voltou, menos o que foi descartado. Nem mais, nem menos."""
        deliveries = {row.id: row for row in _alive(session, SaleDeliveryModel)}
        moved: dict[str, Decimal] = defaultdict(lambda: ZERO)  # movimento de cada entrega ou devolução
        sale_of = {row.id: row.sale_id for row in deliveries.values()}
        lost: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, DeliveryRejectionDestinationModel):
            delivery = deliveries.get(row.source_id)
            if delivery is None:
                continue
            sale_of[row.id] = delivery.sale_id
            if row.destination == RejectionDestination.LOSS_OR_DISCARD.value:
                lost[delivery.sale_id, delivery.product_id] += row.quantity
        out: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        unknown: set[str] = set()  # produto com entrega de outra estação, que não chega aqui
        for row in _alive(session, InventoryMovementModel):
            sale_id = (
                row.reference_id if row.reference_type in ("SALE", "SALE_REVERSAL") else sale_of.get(row.reference_id or "")
            )
            if sale_id is None:
                if row.reference_type in ("SALE_DELIVERY", "SALE_RETURN", "SALE_REJECTION"):
                    unknown.add(row.product_id)
                continue
            out[sale_id, row.product_id] += row.quantity if MovementType(row.movement_type).is_exit else -row.quantity
            moved[row.reference_id or ""] += row.quantity
        names = {product.id: product for product in session.execute(select(ProductModel)).scalars()}
        cancelled = {
            sale.id: sale for sale in _alive(session, SaleModel) if sale.status == SaleStatus.CANCELLED.value
        }
        problems = []
        for (sale_id, product_id), missing in out.items():
            extra = lost[sale_id, product_id] - missing
            if sale_id not in cancelled or product_id in unknown or extra == ZERO:
                continue
            product = names[product_id]
            problems.append(
                f"Venda cancelada {sale_id[:8]}, de {cancelled[sale_id].sale_date:%d/%m/%Y}: "
                f"{'voltaram ao estoque' if extra > 0 else 'faltou devolver'} "
                f"{format_quantity(abs(extra), product.default_unit)} de {product.name}{' a mais' if extra > 0 else ''}. "
                "Confira com uma Contagem Física."
            )
        for row in deliveries.values():
            if moved[row.id] != row.quantity:
                kind = "Devolução" if row.delivery_type == SaleDeliveryType.RETURN.value else "Entrega"
                problems.append(f"{kind} da venda {row.sale_id[:8]} em {row.delivery_date:%d/%m/%Y} sem o movimento de estoque.")
        return BooksCheckItemDTO("Estoque de vendas canceladas e entregas", len(cancelled) + len(deliveries), tuple(problems))

    def _delivered_by_all(self, session: Session) -> BooksCheckItemDTO:
        """Somadas as estações, não sai mais do que foi vendido nem volta mais do que saiu (25/12/2026).

        Duas estações podem entregar ou devolver antes de sincronizar; só depois a conta aparece, e nas duas.
        Fórmula por venda e produto: o que ficou com o comprador aqui + saída na hora da venda + entregas de
        outras estações - devoluções e recusas que voltaram lá - o que lá se perdeu e já se sabe aqui.
        """
        sales = {sale.id: sale for sale in _alive(session, SaleModel) if sale.status != SaleStatus.CANCELLED.value}
        by_note = {sale_id[:8]: sale_id for sale_id in sales}
        shared = {
            (by_note[sale], product): found
            for (sale, product), found in moved_elsewhere(session).items() if sale in by_note
        }
        sold: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        for item in _alive(session, SaleItemModel):
            sold[item.sale_id, item.product_id] += item.quantity
        destined: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, DeliveryRejectionDestinationModel):
            destined[row.source_id] += row.quantity
        here: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, SaleDeliveryModel):
            if row.delivery_type == SaleDeliveryType.RETURN.value:
                here[row.sale_id, row.product_id] -= row.quantity
            elif row.accepted_quantity is None:
                here[row.sale_id, row.product_id] += row.quantity - destined[row.id]
            else:
                here[row.sale_id, row.product_id] += row.accepted_quantity
        for row in _alive(session, InventoryMovementModel):
            if row.reference_type == "SALE":
                here[row.reference_id, row.product_id] += row.quantity
        names = self._names(session)[1]
        problems = []
        for key in sorted(shared):
            sale, product = sales[key[0]], names[key[1]]
            total = here[key] + shared[key].with_buyer
            what = f"Venda {sale.id[:8]}, de {sale.sale_date:%d/%m/%Y}, somadas as estações: "
            if total > sold[key]:
                problems.append(
                    f"{what}saíram {format_quantity(total, product.default_unit)} de {product.name}, e foram vendidos "
                    f"{format_quantity(sold[key], product.default_unit)}. Veja em cada estação se a mesma entrega foi "
                    "lançada duas vezes. Se a diferença for mercadoria recusada que se perdeu ou está sem destino, não há "
                    "entrega repetida."
                )
            elif total < ZERO:
                problems.append(
                    f"{what}voltaram {format_quantity(-total, product.default_unit)} de {product.name} a mais do que "
                    "saíram. Veja em cada estação se a mesma devolução foi lançada duas vezes."
                )
        return BooksCheckItemDTO("Entregas de venda em mais de uma estação", len(shared), tuple(problems))

    def _accepted_then_cancelled(self, session: Session) -> BooksCheckItemDTO:
        """Venda cancelada não pode seguir contando em contrato nem em contribuição."""
        cancelled = {
            sale.id: sale for sale in _alive(session, SaleModel) if sale.status == SaleStatus.CANCELLED.value
        }
        accepted = {
            row.id: row for row in _alive(session, SaleDeliveryModel) if row.sale_id in cancelled and row.accepted_quantity
        }
        linked = {link.sale_item_id for link in _alive(session, ContractItemSaleLinkModel) if link.status == "ACTIVE"}
        in_contract = sorted({row.sale_id for row in accepted.values() if row.sale_item_id in linked})
        problems = [
            f"Venda cancelada {sale_id[:8]}, de {cancelled[sale_id].sale_date:%d/%m/%Y}: as entregas dela ainda contam "
            "como cumpridas no contrato."
            for sale_id in in_contract
        ]
        for row in _alive(session, ContributionAssessmentModel):
            delivery = accepted.get(row.operation_id) if row.operation_type == "SaleDelivery" else None
            if delivery and row.status != ContributionAssessmentStatus.CANCELLED.value:
                problems.append(
                    f"Venda cancelada {delivery.sale_id[:8]}: a contribuição de {format_currency(row.computed_amount)} "
                    "calculada sobre ela continua valendo."
                )
        return BooksCheckItemDTO("Contratos e contribuições de vendas canceladas", len(cancelled), tuple(problems))

    def _bank(self, session: Session) -> BooksCheckItemDTO:
        """Item conciliado precisa apontar para dinheiro que ainda vale, no mesmo valor e no mesmo sentido."""
        cash = {
            row.id: (row.amount, row.transaction_type == TransactionType.ENTRADA.value)
            for row in _alive(session, FinancialTransactionModel)
        }
        receivable = {
            row.id for row in _alive(session, FinancialTitleModel) if row.title_type == TitleType.RECEIVABLE.value
        }
        settlements = {row.id: row for row in _alive(session, FinancialTitleSettlementModel)}
        payments = {row.id: row.financial_transaction_id for row in _alive(session, SalePaymentModel)}
        undone = {row.reversed_settlement_id for row in settlements.values() if row.is_reversal}
        undone |= {settlements[i].financial_transaction_id for i in undone if i in settlements}
        undone |= {row.financial_transaction_id for row in settlements.values() if row.is_reversal}
        for row in _alive(session, SalePaymentReversalModel):
            undone |= {payments.get(row.payment_id), row.financial_transaction_id}
        entries = [
            row for row in _alive(session, BankStatementEntryModel)
            if row.reconciliation_status == BankReconciliationStatus.MATCHED.value
        ]
        problems = []
        for row in entries:
            name = f"Extrato de {row.occurred_on:%d/%m/%Y}, {format_currency(row.amount)}"
            settlement = settlements.get(row.matched_title_settlement_id)
            settled = (settlement.amount, settlement.title_id in receivable) if settlement else None
            found = [settled] if row.matched_title_settlement_id else []
            found += [cash.get(row.matched_transaction_id)] if row.matched_transaction_id else []
            if not found or None in found or {row.matched_title_settlement_id, row.matched_transaction_id} & (undone - {None}):
                problems.append(f"{name}: está conciliado com dinheiro estornado ou anulado. Use Desvincular na Conciliação.")
            elif settlement is not None and settlement.financial_transaction_id is None:  # S-06 (24/12/2026)
                problems.append(
                    f"{name}: está conciliado com uma baixa que não passou pelo caixa. Use Desvincular na Conciliação, "
                    "registre o dinheiro no Fluxo de Caixa e concilie com ele."
                )
            elif any(amount != row.amount for amount, _income in found):
                problems.append(f"{name}: está conciliado com {format_currency(found[0][0])}. Use Desvincular na Conciliação.")
            elif any(income != (row.direction == BankEntryDirection.CREDIT.value) for _amount, income in found):
                # E8B-06: o sentido é conferido ao conciliar; aqui, acusa o que mudou depois.
                in_bank = "entrada" if row.direction == BankEntryDirection.CREDIT.value else "saída"
                problems.append(
                    f"{name}: no banco é uma {in_bank}, e no caixa é o contrário. Use Desvincular na Conciliação."
                )
        return BooksCheckItemDTO("Extrato do banco conciliado", len(entries), tuple(problems))

    @staticmethod
    def _stored_values(session: Session) -> BooksCheckItemDTO:
        scan = scan_inexact_numeric_values(session)
        problems = tuple(f"Valor gravado fora do padrão: {p.stored_value} ({p.table}, {p.column}). Avise o suporte." for p in scan.problems)
        return BooksCheckItemDTO("Casas decimais dos valores gravados", scan.values_checked, problems)

    @staticmethod
    def _orphans(session: Session) -> BooksCheckItemDTO:
        """Registros que apontam para outro que não existe mais no banco (ex.: item sem a venda)."""
        lost: dict[tuple[str, str], int] = defaultdict(int)
        for table, _row, parent, _key in session.connection().exec_driver_sql("PRAGMA foreign_key_check"):
            lost[(table, parent)] += 1
        checked = sum(
            session.scalar(select(func.count()).select_from(table)) or 0
            for table in Base.metadata.sorted_tables
            if table.foreign_key_constraints
        )
        problems = tuple(
            f"{format_count(count)} {plural(count, 'registro aponta', 'registros apontam')} para um registro que não existe "
            f"({table}, {parent}). Avise o suporte."
            for (table, parent), count in sorted(lost.items())
        )
        return BooksCheckItemDTO("Ligações entre registros", checked, problems)

    def _custody(self, session: Session) -> BooksCheckItemDTO:
        problems = tuple(
            f"{row.product_name}: os cooperados somam {format_quantity(row.members_quantity, row.unit)}, "
            f"o estoque em custódia tem {format_quantity(row.stock_quantity, row.unit)}."
            for row in self.receiving_service.custody_differences()
        )
        checked = len({row.product_id for row in self.receiving_service.custody_position()})
        return BooksCheckItemDTO("Custódia por cooperado", checked, problems + self._released_too_early(session))

    def _released_too_early(self, session: Session) -> tuple[str, ...]:
        """X-08 (27/12/2026): liberação com data em que o cooperado ainda não tinha o produto guardado.

        Fórmula, por cooperado e produto: aceito até o dia - liberado até o dia; aponta o primeiro dia negativo. Sem
        saldo nem no fim, a falta já aparece na comparação com o estoque.
        """
        repo = ReceivingRepository(session=session)
        moves: dict[CustodyKey, dict[date, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
        for lot in repo.accepted_lots():
            moves[lot.key][lot.occurred_on] += lot.accepted
        for release in repo.active_releases():
            if release.released_on is not None:
                moves[release.key][release.released_on] -= release.quantity
        members, products = self._names(session)
        problems = []
        for (member, product, _unit), by_day in moves.items():
            balance = ZERO
            for day in sorted(by_day):
                balance += by_day[day]
                if balance < ZERO <= sum(by_day.values(), ZERO) and product in products:
                    problems.append(
                        f"{members.get(member)}, {products[product].name}: em {day:%d/%m/%Y} havia "
                        f"{format_quantity(-balance, products[product].default_unit)} liberados a mais do que o "
                        "entregue. A liberação tem data anterior à entrega. Para acertar, revogue-a em Estoque → Custódia e "
                        "libere de novo com a data certa. Se o produto já foi vendido, cancele antes a venda e registre-a de "
                        "novo no fim."
                    )
                    break
        return tuple(problems)
