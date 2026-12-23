# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Conferência dos números gravados, somente leitura (etapa 6 da qualidade, 22/12/2026).

Refaz cada conta a partir dos registros de origem e compara com o que está gravado. Serve para achar
estrago de versão antiga ou de falha futura; nada é corrigido sozinho. As contas daqui não chamam as
funções que gravaram os valores, para um erro nelas não esconder o próprio erro.
"""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.numeric_integrity import scan_inexact_numeric_values
from coopera.application.receiving_service import ReceivingService
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import (
    BankReconciliationStatus,
    ContributionAssessmentStatus,
    MovementType,
    Permission,
    PriceFixationStatus,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    StockReservationStatus,
    TitleStatus,
    TitleType,
    TransactionType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BankStatementEntryModel,
    ContractItemSaleLinkModel,
    ContributionAssessmentModel,
    DeliveryRejectionDestinationModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    FinancialTransactionModel,
    InventoryMovementModel,
    PriceFixationModel,
    ProductModel,
    SaleDeliveryModel,
    SaleItemModel,
    SaleModel,
    SalePaymentModel,
    SalePaymentReversalModel,
    StockReservationModel,
)
from coopera.utils.formatting import format_currency, format_quantity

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
            state = "confere" if not item.problems else f"{len(item.problems)} para verificar"
            amount = f"{item.checked} {'conferido' if item.checked == 1 else 'conferidos'}"
            lines.append(f"{item.name}: {state} ({amount})" if item.checked else f"{item.name}: sem registros")
            lines += [f"   • {problem}" for problem in item.problems]
        return "\n".join(lines)


def _alive(session: Session, model):
    return session.execute(select(model).where(model.deleted_at.is_(None))).scalars().all()


def _money(quantity: Decimal, price: Decimal) -> Decimal:
    return (quantity * price).quantize(CENT, rounding=ROUND_HALF_UP)


class BooksCheckService:
    """Confere totais, caixa, títulos, preços fixados e estoque."""

    def __init__(self, receiving_service: ReceivingService | None = None) -> None:
        self.receiving_service = receiving_service or ReceivingService()

    def run(self) -> BooksCheckDTO:
        # As mensagens citam valores de títulos particulares: só quem pode vê-los faz a conferência.
        SessionContext.require_permission(Permission.AUDIT_READ)
        SessionContext.require_permission(Permission.PRIVATE_MEMBER_READ)
        checks: tuple[Callable[[Session], BooksCheckItemDTO], ...] = (
            self._sales, self._sale_cash, self._titles, self._title_cash, self._fixations,
            self._own_stock, self._cancelled_sales, self._accepted_then_cancelled, self._bank, self._stored_values,
        )
        with get_session_factory()() as session:
            session.connection().exec_driver_sql("BEGIN")  # todas as contas sobre a mesma fotografia
            items = [check(session) for check in checks]
            session.rollback()
        items.append(self._custody())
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
        kinds = dict(session.execute(select(FinancialTitleModel.id, FinancialTitleModel.title_type)).all())
        rows = []
        for row in _alive(session, FinancialTitleSettlementModel):
            entry = (kinds.get(row.title_id) == TitleType.RECEIVABLE.value) != row.is_reversal
            what = "Estorno de título" if row.is_reversal else "Baixa de título"
            kind = TransactionType.ENTRADA if entry else TransactionType.SAIDA
            rows.append((f"{what} em {row.settlement_date:%d/%m/%Y}", row.financial_transaction_id, row.amount, kind.value))
        checked, problems = self._cash_problems(session, rows)
        return BooksCheckItemDTO("Baixas de títulos no caixa", checked, tuple(problems))

    def _fixations(self, session: Session) -> BooksCheckItemDTO:
        titles = {title.id: title for title in _alive(session, FinancialTitleModel)}
        fixations, problems = _alive(session, PriceFixationModel), []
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

    def _own_stock(self, session: Session) -> BooksCheckItemDTO:
        own: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, InventoryMovementModel):
            if row.custody_regime == "OWN":
                own[row.product_id] += -row.quantity if MovementType(row.movement_type).is_exit else row.quantity
        reserved: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for row in _alive(session, StockReservationModel):
            if row.status == StockReservationStatus.ACTIVE.value:
                reserved[row.product_id] += row.quantity
        products, problems = _alive(session, ProductModel), []
        for product in products:
            balance, held = own[product.id], reserved[product.id]
            if balance < ZERO:
                problems.append(f"{product.name}: estoque próprio negativo ({format_quantity(balance, product.default_unit)}).")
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
        """Item conciliado precisa apontar para dinheiro que ainda vale, no mesmo valor."""
        cash = {row.id: row.amount for row in _alive(session, FinancialTransactionModel)}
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
            found = [settlement.amount if settlement else None] if row.matched_title_settlement_id else []
            found += [cash.get(row.matched_transaction_id)] if row.matched_transaction_id else []
            if not found or None in found or {row.matched_title_settlement_id, row.matched_transaction_id} & (undone - {None}):
                problems.append(f"{name}: está conciliado com dinheiro estornado ou anulado. Use Desvincular na Conciliação.")
            elif any(amount != row.amount for amount in found):
                problems.append(f"{name}: está conciliado com {format_currency(found[0])}. Use Desvincular na Conciliação.")
        return BooksCheckItemDTO("Extrato do banco conciliado", len(entries), tuple(problems))

    @staticmethod
    def _stored_values(session: Session) -> BooksCheckItemDTO:
        scan = scan_inexact_numeric_values(session)
        problems = tuple(f"Valor gravado fora do padrão: {p.stored_value} ({p.table}, {p.column}). Avise o suporte." for p in scan.problems)
        return BooksCheckItemDTO("Casas decimais dos valores gravados", scan.values_checked, problems)

    def _custody(self) -> BooksCheckItemDTO:
        problems = tuple(
            f"{row.product_name}: os cooperados somam {format_quantity(row.members_quantity, row.unit)}, "
            f"o estoque em custódia tem {format_quantity(row.stock_quantity, row.unit)}."
            for row in self.receiving_service.custody_differences()
        )
        checked = len({row.product_id for row in self.receiving_service.custody_position()})
        return BooksCheckItemDTO("Custódia por cooperado", checked, problems)
