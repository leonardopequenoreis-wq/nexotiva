# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para registro e gestão de vendas e faturamento da cooperativa."""

import calendar
import json
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application import code_labels
from coopera.application.contract_fulfillment_service import (
    accepted_for_sale_item,
    active_link_for_sale_item,
    destined_for_delivery,
    has_loose_exit,
    loose_sale_exits,
    promised_by_product,
)
from coopera.application.dtos import (
    LegacyAttestationEvidenceDTO,
    LegacyCashEvidenceDTO,
    SaleCreateDTO,
    SaleDTO,
    SaleItemDTO,
    SalePaymentEntryDTO,
    SalePaymentLedgerDTO,
)
from coopera.application.receiving_contracts import receiving_text
from coopera.application.session_context import SessionContext
from coopera.application.stock_on_date import refuse_exit_before_the_goods
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.calculations import calculate_line_amount
from coopera.domain.entities import (
    FinancialTransaction,
    InventoryMovement,
    Product,
    Sale,
    SaleItem,
    sale_calendar_date,
)
from coopera.domain.exceptions import DeliveredElsewhereError, EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.stock_notes import DELIVERY_NOTE, REJECTION_NOTE, RETURN_NOTE
from coopera.domain.value_objects import (
    AuditAction,
    ContributionAssessmentStatus,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    Permission,
    SaleDeliveryType,
    SaleStatus,
    SyncStatus,
    TransactionType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    ContributionAssessmentModel,
    DeliveryRejectionDestinationModel,
    InventoryMovementModel,
    SaleDeliveryModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.sale_repo import (
    SALE_PAYMENT_ATTESTED,
    SaleRepository,
    duplicate_reversal_compensation_id,
)
from coopera.utils.formatting import (
    format_currency,
    format_date,
    format_local_datetime,
    format_quantity,
    plural,
)
from coopera.utils.validators import parse_decimal, parse_quantity


def _received_in(log) -> str | None:
    """Valor recebido registrado na auditoria de uma baixa antiga, quando houver."""
    try:
        details = json.loads(log.details_json or "{}")
    except ValueError:
        return None
    value = details.get("received_amount") if isinstance(details, dict) else None
    return value if isinstance(value, str) else None


def stock_already_back(session: Session, sale_id: str) -> dict[str, Decimal]:
    """Quanto da venda não está mais com o comprador, por produto (E1, 22/12/2026).

    Soma as devoluções e as recusas que voltaram ao estoque ou foram descartadas, e desconta as
    entregas feitas depois delas. O descarte conta porque a mercadoria se perdeu: ela não pode voltar
    ao estoque no cancelamento. Recusa sem destino impede a conta: ninguém disse onde ela está.
    """
    back: dict[str, Decimal] = {}
    rows = session.execute(
        select(SaleDeliveryModel).where(
            SaleDeliveryModel.sale_id == sale_id, SaleDeliveryModel.deleted_at.is_(None)
        )
    ).scalars().all()
    for row in rows:
        if row.delivery_type == SaleDeliveryType.RETURN.value:
            change = Decimal(str(row.quantity))
        else:
            destined = destined_for_delivery(session, row.id)
            if destined < Decimal(str(row.rejected_quantity or 0)):
                raise ValidationError(
                    "Esta venda tem quantidade recusada sem destino. Registre em \"Entregas\" se ela voltou "
                    "ao estoque ou se perdeu, e depois cancele a venda."
                )
            change = destined - Decimal(str(row.quantity))
        back[row.product_id] = back.get(row.product_id, Decimal("0.000")) + change
    return back


def moved_by_other_stations(session: Session, sale_id: str) -> dict[str, Decimal]:
    """Quanto desta venda saiu em entregas de outras estações, por produto (S-01, 24/12/2026).

    A entrega em partes não é sincronizada, mas a saída de estoque chega, com o início do código da venda
    na observação. Fórmula: entregas - devoluções - recusas que voltaram ao estoque. Negativo quando lá
    só houve devolução.
    """
    rows = session.execute(
        select(
            InventoryMovementModel.reference_type, InventoryMovementModel.reference_id,
            InventoryMovementModel.product_id, InventoryMovementModel.quantity, InventoryMovementModel.notes,
        ).where(
            InventoryMovementModel.deleted_at.is_(None),
            InventoryMovementModel.reference_type.in_(("SALE_DELIVERY", "SALE_RETURN", "SALE_REJECTION")),
            InventoryMovementModel.reference_id.is_not(None),
            InventoryMovementModel.reference_id.not_in(select(SaleDeliveryModel.id)),
            InventoryMovementModel.reference_id.not_in(select(DeliveryRejectionDestinationModel.id)),
        )
    ).all()
    out: dict[str, Decimal] = {}
    deliveries: set[tuple[str, str]] = set()
    for row in rows:
        notes = row.notes or ""
        if row.reference_type == "SALE_DELIVERY" and notes.startswith(f"{DELIVERY_NOTE} {sale_id[:8]} "):
            deliveries.add((row.reference_id[:8], row.product_id))
            out[row.product_id] = out.get(row.product_id, Decimal("0.000")) + row.quantity
        elif row.reference_type == "SALE_RETURN" and notes.startswith(f"{RETURN_NOTE} {sale_id[:8]} "):
            out[row.product_id] = out.get(row.product_id, Decimal("0.000")) - row.quantity
    for row in rows:
        if row.reference_type == "SALE_REJECTION" and any(
            row.product_id == product and (row.notes or "").startswith(f"{REJECTION_NOTE} {delivery}")
            for delivery, product in deliveries
        ):
            out[row.product_id] -= row.quantity
    return out


UNDO_FIRST = "Peça a um Gestor ou Administrador para usar \"Desfazer Aceite\" em \"Entregas\" e depois cancele a venda."


def _refuse_when_acceptance_counts(session: Session, sale_id: str, items: list[SaleItem]) -> None:
    """O aceite já cumpriu contrato ou gerou contribuição: cancelar deixaria os dois sem a venda.

    O aceite se desfaz em ``SaleDeliveryService.undo_acceptance`` (decisão de 23/12/2026); depois disso a
    venda pode ser cancelada.
    """
    if any(active_link_for_sale_item(session, item.id) and accepted_for_sale_item(session, item.id) > 0 for item in items):
        raise ValidationError(
            "Esta venda não pode ser cancelada: o comprador já aceitou entregas, e elas contam no contrato vinculado. "
            + UNDO_FIRST
        )
    charged = session.execute(
        select(ContributionAssessmentModel.id).where(
            ContributionAssessmentModel.operation_type == "SaleDelivery",
            ContributionAssessmentModel.operation_id.in_(
                select(SaleDeliveryModel.id).where(SaleDeliveryModel.sale_id == sale_id)
            ),
            ContributionAssessmentModel.status != ContributionAssessmentStatus.CANCELLED.value,
            ContributionAssessmentModel.deleted_at.is_(None),
        )
    ).first()
    if charged:
        raise ValidationError(
            "Esta venda não pode ser cancelada: o comprador já aceitou entregas, e delas nasceu a contribuição do "
            "cooperado. " + UNDO_FIRST
        )


class SaleService:
    """Casos de uso para vendas, faturamento e integração automática com estoque."""

    def __init__(
        self,
        sale_repo: SaleRepository | None = None,
        buyer_repo: BuyerRepository | None = None,
        product_repo: ProductRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        audit_repo: AuditRepository | None = None,
        finance_repo: FinanceRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.sale_repo = sale_repo or SaleRepository()
        self.buyer_repo = buyer_repo or BuyerRepository(session=self.sale_repo.session)
        self.product_repo = product_repo or ProductRepository(session=self.sale_repo.session)
        self.inventory_repo = inventory_repo or InventoryRepository(session=self.sale_repo.session)
        self.audit_repo = audit_repo or AuditRepository(session=self.sale_repo.session)
        self.finance_repo = finance_repo or FinanceRepository(session=self.sale_repo.session)
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        """Instancia uma sessão transacional dedicada da fábrica oficial."""
        factory = self._session_factory or get_session_factory()
        return factory()

    def _to_item_dto(self, item: SaleItem, product_name: str) -> SaleItemDTO:
        return SaleItemDTO(
            id=item.id,
            sale_id=item.sale_id,
            product_id=item.product_id,
            product_name=product_name,
            quantity=item.quantity,
            unit=item.unit,
            unit_price=item.unit_price,
            subtotal=item.subtotal,
            notes=item.notes,
        )

    def _to_dto(
        self,
        sale: Sale,
        buyer_name: str | None = None,
        items: list[SaleItem] | None = None,
        session: Session | None = None,
    ) -> SaleDTO:
        if buyer_name is None:
            buyer = self.buyer_repo.get_by_id(sale.buyer_id, session=session)
            buyer_name = buyer.name if buyer else "Comprador Desconhecido"

        if items is None:
            items = self.sale_repo.get_items_by_sale_id(sale.id, session=session)

        item_dtos: list[SaleItemDTO] = []
        for it in items:
            product = self.product_repo.get_by_id(it.product_id, session=session)
            p_name = product.name if product else "Produto Desconhecido"
            item_dtos.append(self._to_item_dto(it, p_name))

        return SaleDTO(
            id=sale.id,
            buyer_id=sale.buyer_id,
            buyer_name=buyer_name,
            sale_date=sale.sale_date,
            status=sale.status,
            payment_status=sale.effective_payment_status(),
            total_amount=sale.total_amount,
            items=item_dtos,
            notes=sale.notes,
            review_flags=sale.payment_review_flags(),
            overpaid_amount=sale.overpaid_amount(),
        )

    def create_sale(
        self,
        dto: SaleCreateDTO,
        allow_negative_stock: bool = False,
        session: Session | None = None,
        *,
        defer_stock_exit: bool = False,
    ) -> SaleDTO:
        """Registra e confirma uma venda, gerando baixa automática no estoque."""
        SessionContext.require_permission(Permission.SALES_WRITE)
        if allow_negative_stock:
            SessionContext.require_permission(Permission.USER_MANAGE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        if dto.payment_status == PaymentStatus.PARTIALLY_PAID:
            raise ValidationError("Crie a venda aguardando pagamento e registre o valor da primeira parcela.")
        if not dto.items or len(dto.items) == 0:
            raise ValidationError("A venda deve conter pelo menos um item.")

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            # 1. Obter bloqueio de escrita SQLite (BEGIN IMMEDIATE) antes de qualquer SELECT
            coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.sale_repo._device_id)
            coordinator.acquire_begin_immediate()

            # 2. Consultar comprador na sessão protegida
            buyer = self.buyer_repo.get_by_id(dto.buyer_id, session=s)
            if not buyer:
                raise EntityNotFoundError(f"Comprador com ID '{dto.buyer_id}' não encontrado.")
            if not buyer.is_active:
                raise ValidationError(
                    f"O comprador '{buyer.name}' está inativo e não pode participar de novas vendas."
                )

            # 3. Validar itens e agregar quantidades por produto (VEN-02)
            domain_items: list[SaleItem] = []
            product_map: dict[str, Product] = {}
            aggregated_quantities: dict[str, Decimal] = {}

            for item_dto in dto.items:
                if item_dto.product_id not in product_map:
                    product = self.product_repo.get_by_id(item_dto.product_id, session=s)
                    if not product:
                        raise EntityNotFoundError(f"Produto com ID '{item_dto.product_id}' não encontrado.")
                    if not product.is_active:
                        raise ValidationError(
                            f"O produto '{product.name}' está inativo e não pode ser comercializado em novas vendas."
                        )
                    product_map[item_dto.product_id] = product
                else:
                    product = product_map[item_dto.product_id]

                raw_unit = item_dto.unit.strip() if item_dto.unit else ""
                if raw_unit and raw_unit.lower() != product.default_unit.strip().lower():
                    raise ValidationError(
                        f"A unidade '{raw_unit}' não corresponde à unidade padrão do produto "
                        f"'{product.name}' ({product.default_unit})."
                    )

                qty = parse_quantity(item_dto.quantity, exact=True)
                if qty <= Decimal("0.000"):
                    raise ValidationError(f"A quantidade do produto '{product.name}' deve ser estritamente maior que zero.")

                unit_price = parse_decimal(item_dto.unit_price, exact=True)
                if unit_price < Decimal("0.00"):
                    raise ValidationError(f"O preço unitário do produto '{product.name}' não pode ser negativo.")

                subtotal = calculate_line_amount(qty, unit_price)
                if subtotal > Decimal("9999999999.99"):
                    raise ValidationError(
                        f"O subtotal do produto '{product.name}' excede o limite máximo suportado "
                        "(R$ 9.999.999.999,99)."
                    )
                domain_item = SaleItem(
                    product_id=product.id,
                    quantity=qty,
                    unit=item_dto.unit.strip() if item_dto.unit else product.default_unit,
                    unit_price=unit_price,
                    subtotal=subtotal,
                    notes=item_dto.notes.strip() if item_dto.notes else None,
                )
                domain_items.append(domain_item)
                aggregated_quantities[product.id] = aggregated_quantities.get(product.id, Decimal("0.000")) + qty

            # 4. Validar disponibilidade física própria livre (descontando reservas ativas — F14 / I1)
            # Saldo em custódia permanece bloqueado para venda até autorização comercial explícita (§5.3).
            if not allow_negative_stock and not defer_stock_exit:
                for prod_id, total_needed in aggregated_quantities.items():
                    prod = product_map[prod_id]
                    current_balance = self.inventory_repo.get_balance_by_product(
                        prod_id, session=s, unit=prod.default_unit, custody_regime="OWN"
                    )
                    reserved_balance = self.inventory_repo.get_active_reserved_by_product(
                        prod_id, session=s
                    )
                    free_balance = (current_balance - reserved_balance).quantize(Decimal("0.001"))
                    if free_balance < total_needed:
                        avail_ptbr = f"{free_balance:,.3f}".replace(",", "_").replace(".", ",").replace("_", ".")
                        req_ptbr = f"{total_needed:,.3f}".replace(",", "_").replace(".", ",").replace("_", ".")
                        extra_notes = ""
                        if reserved_balance > Decimal("0.000"):
                            res_ptbr = f"{reserved_balance:,.3f}".replace(",", "_").replace(".", ",").replace("_", ".")
                            extra_notes += f" Há {res_ptbr} {prod.default_unit} comprometidos em reserva ativa."
                        custody_balance = self.inventory_repo.get_balance_by_product(
                            prod_id, session=s, unit=prod.default_unit, custody_regime="CUSTODY"
                        )
                        # U1 (Inc 222): a mensagem diz onde resolver, em vez de só informar o saldo.
                        if custody_balance > Decimal("0.000"):
                            cust_ptbr = f"{custody_balance:,.3f}".replace(",", "_").replace(".", ",").replace("_", ".")
                            extra_notes += (
                                f" Há {cust_ptbr} {prod.default_unit} em custódia (guardado em nome do cooperado). "
                                "Para vender, libere em Estoque → Custódia → Autorizar Liberação."
                            )
                        else:
                            extra_notes += (
                                " Para ter saldo de venda, registre a entrega em Recebimentos e confira; "
                                "depois libere em Estoque → Custódia → Autorizar Liberação. "
                                "O apontamento em Produção não entra no estoque."
                            )
                        raise ValidationError(
                            f"Estoque insuficiente para o produto '{prod.name}'. "
                            f"Disponível: {avail_ptbr} {prod.default_unit}, solicitado: {req_ptbr} {prod.default_unit}."
                            f"{extra_notes}"
                        )
                    refuse_exit_before_the_goods(
                        self.inventory_repo, s, product_id=prod_id, product_name=prod.name, unit=prod.default_unit,
                        quantity=total_needed, day=sale_calendar_date(dto.sale_date),
                    )

            # 5. Montar entidade Sale
            # Inc 219 (decisão de 20/12/2026, "Criar a baixa junto"): venda nova paga é gravada como
            # aguardando e recebe, na mesma transação, uma baixa do total no livro. Assim o recebido é
            # sempre a soma das baixas e o pagamento pode ser estornado como qualquer outro.
            paid_on_creation = dto.payment_status == PaymentStatus.PAID
            sale = Sale(
                buyer_id=buyer.id,
                sale_date=dto.sale_date,
                status=SaleStatus.CONFIRMED,
                payment_status=PaymentStatus.PENDING if paid_on_creation else dto.payment_status,
                items=domain_items,
                notes=dto.notes.strip() if dto.notes else None,
            )
            sale.calculate_total()
            if sale.total_amount > Decimal("9999999999.99"):
                raise ValidationError(
                    "O valor total da venda excede o limite máximo suportado (R$ 9.999.999.999,99)."
                )
            sale.validate()
            check_money_date(sale_calendar_date(sale.sale_date), date.today(), what="da venda")
            if paid_on_creation and sale.total_amount <= Decimal("0.00"):
                # Venda de valor zero não tem baixa (o livro só aceita valor positivo): fica paga.
                sale.payment_status = PaymentStatus.PAID
                paid_on_creation = False
            ledger_operator = self._ledger_operator() if paid_on_creation else None

            # 6. Persistir venda e itens na mesma sessão atômica
            saved_sale = self.sale_repo.add_with_items(sale, domain_items, commit=False, session=s)
            if paid_on_creation:
                payment_id = str(uuid.uuid4())
                # Sem lançamento de caixa, como antes: a venda criada paga nunca gerou entrada no
                # Financeiro, e quem recebe em dinheiro continua lançando o caixa como hoje.
                self.sale_repo.add_payment(
                    payment_id=payment_id,
                    sale_id=saved_sale.id,
                    amount=saved_sale.total_amount,
                    payment_date=sale_calendar_date(sale.sale_date),
                    payment_method=PaymentMethod.OUTRO.value,
                    financial_transaction_id=None,
                    recorded_by=ledger_operator,
                    notes="Venda registrada como paga integralmente",
                    session=s,
                )
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="SalePayment",
                    entity_id=payment_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "sale_id": saved_sale.id,
                        "previous_payment_status": PaymentStatus.PENDING.value,
                        "new_payment_status": PaymentStatus.PAID.value,
                        "received_amount": str(saved_sale.total_amount),
                        "paid_amount": str(saved_sale.total_amount),
                        "installment_count": 1,
                        "recorded_in_finance": False,
                        "transaction_id": None,
                        "paid_on_creation": True,
                    },
                    session=s,
                )
                saved_sale = self.sale_repo.get_by_id(saved_sale.id, session=s)

            # 7. Gerar movimentações de saída de estoque (Kardex: EXIT_SALE), exceto em entrega fracionada (F24)
            if not defer_stock_exit:
                for item in domain_items:
                    movement = InventoryMovement(
                        product_id=item.product_id,
                        movement_type=MovementType.EXIT_SALE,
                        quantity=item.quantity,
                        unit=item.unit,
                        movement_date=sale_calendar_date(sale.sale_date),
                        reference_type="SALE",
                        reference_id=saved_sale.id,
                        notes=f"Venda confirmada para {buyer.name}",
                        responsible_user=operator_name,
                    )
                    movement.validate()
                    self.inventory_repo.add_movement(movement, commit=False, session=s)

            # 8. Registrar na trilha de auditoria
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="Sale",
                entity_id=saved_sale.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "buyer": buyer.name,
                    "total_amount": str(saved_sale.total_amount),
                    "items_count": len(domain_items),
                },
                session=s,
            )

            # Construir a resposta ainda sob a mesma transação. Um erro aqui
            # deve causar rollback, nunca mascarar uma venda já confirmada.
            result_dto = self._to_dto(
                saved_sale, buyer_name=buyer.name, items=domain_items, session=s
            )

            # 9. Confirmação transacional
            if not is_external:
                s.commit()
            else:
                s.flush()
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()

        return result_dto

    def _compute_payment_progress(
        self,
        sale: Sale,
        session: Session | None = None,
    ) -> tuple[Decimal, Decimal, int]:
        """Saldo = total da venda menos o acumulado sincronizado, inclusive sem entrada no caixa."""
        if sale.id in self.sale_repo.conflicting_sale_ids(session=session):
            raise ValidationError("Há um conflito nesta venda. Confira a sincronização antes de receber.")
        progress = sale.payment_progress()
        if progress is None:
            if sale.attested_count > 1:
                raise ValidationError(
                    "O saldo desta venda foi atestado mais de uma vez. Estorne um dos atestados em "
                    "\"Baixas\" antes de registrar outro pagamento."
                )
            raise ValidationError(
                "Venda parcial antiga sem saldo confirmado. Faça a conferência em \"Baixas\": um "
                "Gestor ou Administrador atesta o total já recebido antes de outro pagamento."
            )
        return progress

    def get_sale_payment_progress(
        self,
        sale_id: str,
        session: Session | None = None,
    ) -> tuple[Decimal, Decimal, int]:
        """Retorna (já recebido, saldo restante, parcelas) de uma venda."""
        SessionContext.require_permission(Permission.SALES_READ)
        sale = self.sale_repo.get_by_id(sale_id, session=session)
        if not sale:
            raise EntityNotFoundError(f"Venda com ID '{sale_id}' não encontrada.")
        return self._compute_payment_progress(sale, session=session)

    def register_sale_payment(
        self,
        sale_id: str,
        *,
        payment_date: date | None = None,
        payment_method: PaymentMethod = PaymentMethod.TRANSFERENCIA,
        record_in_finance: bool = True,
        received_amount: Decimal | str | None = None,
        mark_as_paid: bool | None = None,
        notes: str | None = None,
        session: Session | None = None,
    ) -> SaleDTO:
        """Registra quitação ou recebimento parcial de uma venda, opcionalmente lançando entrada no Financeiro."""
        SessionContext.require_permission(Permission.SALES_WRITE)
        if record_in_finance:
            SessionContext.require_permission(Permission.FINANCE_WRITE)

        operator_name = self._ledger_operator()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        try:
            resolved_method = (
                payment_method
                if isinstance(payment_method, PaymentMethod)
                else PaymentMethod(payment_method)
            )
        except ValueError as exc:
            raise ValidationError("Forma de pagamento inválida.") from exc

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.sale_repo._device_id)
            coordinator.acquire_begin_immediate()

            sale = self.sale_repo.get_by_id(sale_id, session=s)
            if not sale:
                raise EntityNotFoundError(f"Venda com ID '{sale_id}' não encontrada.")

            if sale.status == SaleStatus.CANCELLED:
                raise ValidationError("Não é possível registrar pagamento de uma venda cancelada.")

            overpaid = sale.overpaid_amount()
            if overpaid > Decimal("0.00"):
                raise ValidationError(
                    f"Recebido a mais nesta venda: {format_currency(overpaid)}. Estorne a baixa "
                    "excedente em \"Baixas\" antes de registrar outro pagamento."
                )
            if sale.effective_payment_status() == PaymentStatus.PAID:
                raise ValidationError("Esta venda já está marcada como paga.")

            already_paid, remaining, installments = self._compute_payment_progress(sale, session=s)

            if received_amount is None:
                amount = remaining
            else:
                amount = parse_decimal(received_amount, exact=True)

            if amount <= Decimal("0.00"):
                raise ValidationError("O valor recebido deve ser maior que zero.")
            if amount > remaining:
                raise ValidationError(
                    f"O valor recebido excede o saldo restante da venda ({format_currency(remaining)})."
                )

            # mark_as_paid permanece por compatibilidade. Apenas o saldo determina a quitação.
            paid = already_paid + amount
            new_payment_status = (
                PaymentStatus.PAID if paid == sale.total_amount else PaymentStatus.PARTIALLY_PAID
            )
            # R5-06: nem no futuro nem antes da venda (um clique errado no calendário).
            payment_date = check_money_date(
                payment_date or date.today(), date.today(),
                what="do recebimento", not_before=sale.sale_date, not_before_label="da venda",
            )
            payment_id = str(uuid.uuid4())
            # Inc 208 (livro de baixas): a baixa é um registro próprio e a linha da venda não muda.
            # O lançamento de caixa, quando houver, usa o mesmo identificador da baixa.
            self.sale_repo.add_payment(
                payment_id=payment_id,
                sale_id=sale.id,
                amount=amount,
                payment_date=payment_date,
                payment_method=resolved_method.value,
                financial_transaction_id=payment_id if record_in_finance else None,
                recorded_by=operator_name,
                notes=notes.strip() if notes and notes.strip() else None,
                session=s,
            )
            updated_sale = self.sale_repo.get_by_id(sale.id, session=s)

            buyer = self.buyer_repo.get_by_id(sale.buyer_id, session=s)
            buyer_name = buyer.name if buyer else "Comprador"

            saved_tx_id: str | None = None
            if record_in_finance:
                self.finance_repo.ensure_default_categories(session=s, user=operator_name, user_id=operator_id)
                income_cats = self.finance_repo.list_categories(
                    category_type=TransactionType.ENTRADA,
                    session=s,
                )
                sales_cat = next(
                    (c for c in income_cats if "venda" in c.name.lower()),
                    income_cats[0] if income_cats else None,
                )
                kind_label = "Quitação" if new_payment_status == PaymentStatus.PAID else "Parcela"
                tx_notes = (
                    f"Venda {sale.id[:8]} | {notes.strip()}"
                    if notes and notes.strip()
                    else f"Recebimento vinculado à venda {sale.id[:8]}"
                )
                tx = FinancialTransaction(
                    id=payment_id,
                    transaction_date=payment_date,
                    description=f"Recebimento de venda — {buyer_name} ({kind_label})",
                    amount=amount,
                    transaction_type=TransactionType.ENTRADA,
                    category_id=sales_cat.id if sales_cat else None,
                    member_id=None,
                    payment_method=resolved_method,
                    notes=tx_notes,
                    responsible_user=operator_name,
                )
                tx.validate()
                saved_tx = self.finance_repo.add_transaction(tx, commit=False, session=s)
                saved_tx_id = saved_tx.id
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="FinancialTransaction",
                    entity_id=saved_tx.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "type": saved_tx.transaction_type.value,
                        "amount": str(saved_tx.amount),
                        "description": saved_tx.description,
                        "sale_id": sale.id,
                    },
                    session=s,
                )

            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="SalePayment",
                entity_id=payment_id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "sale_id": sale.id,
                    "previous_payment_status": sale.effective_payment_status().value,
                    "new_payment_status": new_payment_status.value,
                    "received_amount": str(amount),
                    "paid_amount": str(paid),
                    "installment_count": installments + 1,
                    "recorded_in_finance": record_in_finance,
                    "transaction_id": saved_tx_id,
                },
                session=s,
            )

            result_dto = self._to_dto(updated_sale, buyer_name=buyer_name, session=s)

            if not is_external:
                s.commit()
            else:
                s.flush()
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()

        return result_dto

    # ------------------------------------------------------------------
    # Inc 209: conferência do livro de baixas (decisões D3 e D4 de 16/12/2026)
    # ------------------------------------------------------------------

    @staticmethod
    def _required_reason(reason: str | None, what: str) -> str:
        """Motivo obrigatório numa linha só (quebras viram espaço, como a sincronização exige)."""
        text = " ".join((reason or "").split())
        if not text:
            raise ValidationError(f"Informe o motivo {what}.")
        if len(text) > 500:
            raise ValidationError("O motivo pode ter no máximo 500 caracteres.")
        if any(ord(c) < 32 for c in text):
            # Inc 216 (revisão dos PRs #14/#15): a outra estação recusa esses caracteres.
            raise ValidationError(f"O motivo {what} não pode ter caracteres de controle.")
        return text

    @staticmethod
    def _ledger_operator() -> str:
        """Responsável gravado em baixas, estornos e conferências (Inc 211, revisão do PR #13).

        As outras estações só aceitam até 100 caracteres, sem caracteres de controle. Sem esta
        conferência, a baixa valeria aqui e seria recusada para sempre na outra estação, enquanto o
        lançamento de caixa dela seria aceito.
        """
        name = SessionContext.get_current_username()
        try:
            return receiving_text(name, "Responsável", 100, required=True)
        except ValidationError as exc:
            raise ValidationError(
                "O login deste operador não pode ser enviado às outras estações: ele passa de 100 "
                "caracteres ou tem caracteres de controle. Peça ao Administrador um novo login (até 100 "
                "caracteres) para registrar baixas; o login atual pode ser inativado depois."
            ) from exc

    @staticmethod
    def _require_review_permissions() -> None:
        """Estorno e conferência: só GESTOR ou ADMINISTRADOR (decisão D4).

        Reaproveita a permissão de resolver conflitos, que só esses dois perfis têm. O FINANCEIRO
        registra baixas, mas não as desfaz.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)

    def _build_ledger_dto(self, sale: Sale, session: Session) -> SalePaymentLedgerDTO:
        payments = self.sale_repo.list_ledger(sale.id, session=session)
        open_pairs = SaleRepository.duplicate_pairs(payments) - self.sale_repo.reviewed_pairs(
            sale.id, session=session
        )
        buyer = self.buyer_repo.get_by_id(sale.buyer_id, session=session)
        entries = []
        for p in payments:
            reversal = p.reversals[0] if p.reversals else None
            entries.append(
                SalePaymentEntryDTO(
                    id=p.id,
                    payment_date=p.payment_date,
                    amount=p.amount,
                    payment_method=p.payment_method,
                    recorded_by=p.recorded_by,
                    station=p.device_id,
                    reversed=p.reversed,
                    reversal_reason=reversal.reason if reversal else None,
                    reversed_by=reversal.recorded_by if reversal else None,
                    reversal_receipt=reversal.receipt_reference if reversal else None,
                    duplicate_of=tuple(
                        sorted(other for pair in open_pairs if p.id in pair for other in pair if other != p.id)
                    ),
                    recorded_in_finance=p.financial_transaction_id is not None,
                    kind=p.kind,
                    notes=p.notes,
                    pending_duplicate_reversals=len(self.sale_repo.pending_duplicate_reversals(p, session=session)),
                )
            )
        progress = sale.payment_progress()
        # Inc 216: parcela antiga sem saldo confirmado: o recebido é desconhecido, não zero.
        received = progress[0] if progress is not None else sale.ledger_paid
        return SalePaymentLedgerDTO(
            sale_id=sale.id,
            buyer_name=buyer.name if buyer else "Comprador",
            total_amount=sale.total_amount,
            received_amount=received,
            remaining_amount=sale.total_amount - received,
            overpaid_amount=sale.overpaid_amount(),
            review_flags=sale.payment_review_flags(),
            entries=entries,
            legacy_base=received - sale.ledger_paid,
            received_unknown=progress is None,
        )

    def get_payment_ledger(self, sale_id: str, session: Session | None = None) -> SalePaymentLedgerDTO:
        """Baixas da venda com estornos, possíveis duplicidades e recebido a mais (Inc 209)."""
        SessionContext.require_permission(Permission.SALES_READ)
        s: Session = session if session is not None else self._create_session()
        try:
            sale = self.sale_repo.get_by_id(sale_id, session=s)
            if not sale:
                raise EntityNotFoundError(f"Venda com ID '{sale_id}' não encontrada.")
            return self._build_ledger_dto(sale, s)
        finally:
            if session is None:
                s.close()

    # ------------------------------------------------------------------
    # Inc 210: parcelas antigas sem saldo confirmado (decisão D5 de 16/12/2026)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_legacy_partial(sale: Sale) -> bool:
        return sale.paid_amount is None and sale.payment_status == PaymentStatus.PARTIALLY_PAID

    def get_legacy_attestation_evidence(
        self, sale_id: str, session: Session | None = None
    ) -> LegacyAttestationEvidenceDTO:
        """Evidências para atestar o saldo antigo: total, entradas de caixa e auditoria da venda."""
        self._require_review_permissions()
        s: Session = session if session is not None else self._create_session()
        try:
            sale = self.sale_repo.get_by_id(sale_id, session=s)
            if not sale:
                raise EntityNotFoundError(f"Venda com ID '{sale_id}' não encontrada.")
            buyer = self.buyer_repo.get_by_id(sale.buyer_id, session=s)
            cash = [
                LegacyCashEvidenceDTO(tx.transaction_date, tx.description, tx.amount)
                for tx in self.sale_repo.list_cash_evidence(sale, session=s)
            ]
            audit_lines = [
                f"{format_local_datetime(log.timestamp, '%d/%m/%Y %H:%M')} — {log.user}"
                + (f" — recebido {format_currency(Decimal(amount))}" if (amount := _received_in(log)) else "")
                for log in self.audit_repo.list_for_entity("Sale", sale.id, action=AuditAction.UPDATE, session=s)
            ]
            return LegacyAttestationEvidenceDTO(
                sale_id=sale.id,
                buyer_name=buyer.name if buyer else "Comprador",
                total_amount=sale.total_amount,
                cash_entries=cash,
                audit_lines=audit_lines,
                ledger_paid=sale.ledger_paid,
            )
        finally:
            if session is None:
                s.close()

    def attest_legacy_balance(
        self,
        sale_id: str,
        *,
        amount: Decimal | str,
        origin: str,
        reason: str,
        session: Session | None = None,
    ) -> SalePaymentLedgerDTO:
        """Atesta o total já recebido de uma venda parcial antiga (D5): vira a baixa "Saldo atestado".

        Fórmula: depois do atestado, recebido = baixas ativas do livro (a base antiga passa a ser
        zero). O operador informa o total recebido até hoje (T). Se o livro já tem baixas ativas (B),
        por exemplo depois de estornar um atestado errado, elas fazem parte de T: grava-se só
        A = T - B, e o recebido volta a ser B + A = T (Inc 212, revisão do PR #15). T deve ser maior
        que B e não pode passar do total da venda. A baixa não entra no caixa: o dinheiro já foi
        recebido no passado. Um atestado errado se desfaz por estorno (Inc 209). Venda com conflito
        de sincronização aberto, ou com possível baixa em duplicidade ainda não conferida, não pode
        ser atestada: a duplicata entraria em B e reduziria o atestado (Inc 216, revisão do PR #17).

        DECISÃO PENDENTE: o atestado líquido (A = T - B) pode chegar a outra estação antes das baixas
        descontadas em B, se elas vieram de outra origem; até chegarem, a outra estação mostra T - B.
        Registrar B como dependência sincronizada exige mudar o formato da baixa (revisão do PR #17).
        Decisão D5 (21/12/2026): manter assim até haver várias estações em uso.
        """
        self._require_review_permissions()
        reason_text = self._required_reason(reason, "do atestado")
        if origin not in code_labels.ATTESTATION_ORIGIN_LABELS:
            raise ValidationError("Informe a origem do valor atestado.")
        attested = parse_decimal(amount, exact=True)
        operator_name = self._ledger_operator()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            LocalSyncMutationCoordinator(session=s, device_id=self.sale_repo._device_id).acquire_begin_immediate()
            sale = self.sale_repo.get_by_id(sale_id, session=s)
            if not sale:
                raise EntityNotFoundError(f"Venda com ID '{sale_id}' não encontrada.")
            if sale.status == SaleStatus.CANCELLED:
                raise ValidationError("Não é possível atestar o saldo de uma venda cancelada.")
            if sale.id in self.sale_repo.conflicting_sale_ids(session=s):
                raise ValidationError(
                    "Há um conflito nesta venda. Confira a sincronização antes de atestar o saldo."
                )
            if sale.possible_duplicate:
                raise ValidationError(
                    "Há uma possível baixa em duplicidade nesta venda. Estorne a duplicata ou confirme "
                    "que são pagamentos diferentes antes de atestar o saldo."
                )
            if not self._is_legacy_partial(sale):
                raise ValidationError("Esta venda não tem parcelas antigas sem saldo confirmado.")
            if sale.attested_count:
                raise ValidationError("O saldo desta venda já foi atestado.")
            if attested <= Decimal("0.00"):
                raise ValidationError("O valor atestado deve ser maior que zero.")
            if attested > sale.total_amount:
                raise ValidationError(
                    f"O valor atestado não pode passar do total da venda ({format_currency(sale.total_amount)})."
                )
            # Sem atestado ativo, ledger_paid soma só as baixas comuns ainda válidas (B).
            already = sale.ledger_paid
            if attested <= already:
                raise ValidationError(
                    "O total recebido até hoje deve ser maior que as baixas já registradas no livro "
                    f"({format_currency(already)}): ele inclui essas baixas e as parcelas antigas."
                )
            recorded = attested - already
            origin_label = code_labels.ATTESTATION_ORIGIN_LABELS[origin]
            notes_text = f"Origem: {origin_label}. Motivo: {reason_text}"
            if len(notes_text) > 500:
                raise ValidationError(
                    f"O motivo do atestado pode ter no máximo {500 - len(notes_text) + len(reason_text)} "
                    "caracteres com esta origem."
                )
            payment_id = str(uuid.uuid4())
            self.sale_repo.add_payment(
                payment_id=payment_id,
                sale_id=sale.id,
                amount=recorded,
                payment_date=date.today(),
                payment_method=PaymentMethod.OUTRO.value,
                financial_transaction_id=None,
                recorded_by=operator_name,
                notes=notes_text,
                kind=SALE_PAYMENT_ATTESTED,
                session=s,
            )
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="SalePayment",
                entity_id=payment_id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "sale_id": sale.id,
                    "kind": SALE_PAYMENT_ATTESTED,
                    "attested_amount": str(recorded),
                    "informed_total": str(attested),
                    "ledger_already": str(already),
                    "total_amount": str(sale.total_amount),
                    "origin": origin,
                    "reason": reason_text,
                },
                session=s,
            )
            result = self._build_ledger_dto(self.sale_repo.get_by_id(sale.id, session=s), s)
            if not is_external:
                s.commit()
            else:
                s.flush()
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()
        return result

    def reverse_sale_payment(
        self,
        payment_id: str,
        *,
        reason: str,
        receipt_reference: str | None = None,
        reversal_date: date | None = None,
        session: Session | None = None,
    ) -> SalePaymentLedgerDTO:
        """Estorna uma baixa (decisão D4): novo registro ligado à original; nada é apagado.

        A baixa estornada deixa de contar no recebido. Se ela entrou no caixa, entra junto, na
        mesma transação, uma saída "Estorno de recebimento" de mesmo valor; falha no caixa desfaz
        o estorno.
        """
        self._require_review_permissions()
        reason_text = self._required_reason(reason, "do estorno")
        receipt = " ".join((receipt_reference or "").split()) or None
        if receipt is not None and len(receipt) > 100:
            raise ValidationError("A referência do comprovante pode ter no máximo 100 caracteres.")
        if receipt is not None and any(ord(c) < 32 for c in receipt):
            raise ValidationError("A referência do comprovante não pode ter caracteres de controle.")
        operator_name = self._ledger_operator()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            LocalSyncMutationCoordinator(session=s, device_id=self.sale_repo._device_id).acquire_begin_immediate()
            payment = self.sale_repo.get_payment(payment_id, session=s)
            if payment is None:
                raise EntityNotFoundError("Baixa de venda não encontrada.")
            ledger = {p.id: p for p in self.sale_repo.list_ledger(payment.sale_id, session=s)}
            if ledger[payment.id].reversed:
                raise ValidationError("Esta baixa já foi estornada.")
            sale = self.sale_repo.get_by_id(payment.sale_id, session=s)
            buyer = self.buyer_repo.get_by_id(sale.buyer_id, session=s)
            buyer_name = buyer.name if buyer else "Comprador"
            reversal_id = str(uuid.uuid4())
            when = check_money_date(
                reversal_date or date.today(), date.today(),
                what="do estorno", not_before=payment.payment_date, not_before_label="da baixa estornada",
            )

            tx_id: str | None = None
            if payment.financial_transaction_id is not None:
                SessionContext.require_permission(Permission.FINANCE_WRITE)
                self.finance_repo.ensure_default_categories(session=s, user=operator_name, user_id=operator_id)
                expense_cats = self.finance_repo.list_categories(category_type=TransactionType.SAIDA, session=s)
                # Decidido em 20/12/2026 ("Manter Outras despesas"): sem categoria própria; usa
                # "Outras despesas" (ou a primeira de saída), e a descrição diz "Estorno de recebimento".
                category = next(
                    (c for c in expense_cats if "outras" in c.name.lower()),
                    expense_cats[0] if expense_cats else None,
                )
                tx = FinancialTransaction(
                    id=reversal_id,
                    transaction_date=when,
                    description=f"Estorno de recebimento — {buyer_name}",
                    amount=payment.amount,
                    transaction_type=TransactionType.SAIDA,
                    category_id=category.id if category else None,
                    member_id=None,
                    payment_method=PaymentMethod(payment.payment_method),
                    notes=f"Estorno da baixa {payment.id[:8]} da venda {sale.id[:8]} | {reason_text}"[:500],
                    responsible_user=operator_name,
                )
                tx.validate()
                tx_id = self.finance_repo.add_transaction(tx, commit=False, session=s).id
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="FinancialTransaction",
                    entity_id=tx_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "type": TransactionType.SAIDA.value,
                        "amount": str(payment.amount),
                        "description": tx.description,
                        "sale_id": sale.id,
                        "reversed_payment_id": payment.id,
                    },
                    session=s,
                )

            self.sale_repo.add_reversal(
                id=reversal_id,
                sale_id=sale.id,
                payment_id=payment.id,
                amount=payment.amount,
                reversal_date=when,
                reason=reason_text,
                receipt_reference=receipt,
                financial_transaction_id=tx_id,
                recorded_by=operator_name,
                session=s,
            )
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="SalePaymentReversal",
                entity_id=reversal_id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "sale_id": sale.id,
                    "payment_id": payment.id,
                    "amount": str(payment.amount),
                    "reason": reason_text,
                    "receipt_reference": receipt,
                    "payment_recorded_by": payment.recorded_by,
                    "transaction_id": tx_id,
                },
                session=s,
            )
            result = self._build_ledger_dto(self.sale_repo.get_by_id(sale.id, session=s), s)
            if not is_external:
                s.commit()
            else:
                s.flush()
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()
        return result

    def compensate_duplicate_reversal(
        self,
        payment_id: str,
        *,
        reason: str,
        session: Session | None = None,
    ) -> SalePaymentLedgerDTO:
        """Compensa no caixa o estorno duplicado de uma baixa (decisão D3, 21/12/2026; R5-02).

        Quando a mesma baixa é estornada em duas estações antes da troca de pacotes, cada uma lança a
        sua saída "Estorno de recebimento" e o caixa fica menor que o real. Esta conferência lança,
        para cada estorno duplicado com saída de caixa, uma entrada "Compensação de estorno
        duplicado" de mesmo valor. Fórmula: saldo do caixa da baixa = entrada da baixa − Σ saídas
        dos estornos + Σ compensações = entrada − 1 × valor, como num estorno único. O estorno que
        vale é o de menor identificador (``SaleRepository._uncompensated_duplicate_reversals``).

        Só Gestor ou Administrador, com permissão de lançar no caixa; motivo obrigatório; tudo na
        mesma transação e na auditoria. O identificador de cada compensação é derivado do estorno:
        a mesma conferência feita em duas estações aparece como encontro na sincronização, não como
        duas entradas.
        """
        self._require_review_permissions()
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        reason_text = self._required_reason(reason, "da compensação")
        operator_name = self._ledger_operator()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            LocalSyncMutationCoordinator(session=s, device_id=self.sale_repo._device_id).acquire_begin_immediate()
            payment = self.sale_repo.get_payment(payment_id, session=s)
            if payment is None:
                raise EntityNotFoundError("Baixa de venda não encontrada.")
            ledger = {p.id: p for p in self.sale_repo.list_ledger(payment.sale_id, session=s)}
            pending = self.sale_repo.pending_duplicate_reversals(ledger[payment.id], session=s)
            if not pending:
                raise ValidationError("Esta baixa não tem estorno duplicado com saída de caixa a compensar.")
            sale = self.sale_repo.get_by_id(payment.sale_id, session=s)
            buyer = self.buyer_repo.get_by_id(sale.buyer_id, session=s)
            buyer_name = buyer.name if buyer else "Comprador"
            self.finance_repo.ensure_default_categories(session=s, user=operator_name, user_id=operator_id)
            income_cats = self.finance_repo.list_categories(category_type=TransactionType.ENTRADA, session=s)
            category = next(
                (c for c in income_cats if "outras" in c.name.lower()),
                income_cats[0] if income_cats else None,
            )
            when = check_money_date(date.today(), date.today(), what="da compensação")
            for reversal in pending:
                tx = FinancialTransaction(
                    id=duplicate_reversal_compensation_id(reversal.id),
                    transaction_date=when,
                    description=f"Compensação de estorno duplicado — {buyer_name}",
                    amount=reversal.amount,
                    transaction_type=TransactionType.ENTRADA,
                    category_id=category.id if category else None,
                    member_id=None,
                    payment_method=PaymentMethod(payment.payment_method),
                    notes=(
                        f"Compensa o estorno {reversal.id[:8]} (duplicado) da baixa {payment.id[:8]} "
                        f"da venda {sale.id[:8]} | {reason_text}"
                    )[:500],
                    responsible_user=operator_name,
                )
                tx.validate()
                tx_id = self.finance_repo.add_transaction(tx, commit=False, session=s).id
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="FinancialTransaction",
                    entity_id=tx_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "event": "duplicate_reversal_compensation",
                        "type": TransactionType.ENTRADA.value,
                        "amount": str(reversal.amount),
                        "sale_id": sale.id,
                        "payment_id": payment.id,
                        "reversal_id": reversal.id,
                        "reason": reason_text,
                    },
                    session=s,
                )
            result = self._build_ledger_dto(self.sale_repo.get_by_id(sale.id, session=s), s)
            if not is_external:
                s.commit()
            else:
                s.flush()
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()
        return result

    def confirm_distinct_payments(
        self,
        first_payment_id: str,
        second_payment_id: str,
        *,
        reason: str,
        session: Session | None = None,
    ) -> SalePaymentLedgerDTO:
        """Marca um par em possível duplicidade como "Conferido: são pagamentos diferentes" (D3)."""
        self._require_review_permissions()
        reason_text = self._required_reason(reason, "da conferência")
        operator_name = self._ledger_operator()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            LocalSyncMutationCoordinator(session=s, device_id=self.sale_repo._device_id).acquire_begin_immediate()
            first = self.sale_repo.get_payment(first_payment_id, session=s)
            second = self.sale_repo.get_payment(second_payment_id, session=s)
            if first is None or second is None:
                raise EntityNotFoundError("Baixa de venda não encontrada.")
            pair = frozenset((first.id, second.id))
            payments = self.sale_repo.list_ledger(first.sale_id, session=s)
            open_pairs = SaleRepository.duplicate_pairs(payments) - self.sale_repo.reviewed_pairs(
                first.sale_id, session=s
            )
            if first.sale_id != second.sale_id or pair not in open_pairs:
                raise ValidationError("Estas baixas não estão marcadas como possível duplicidade.")
            review_id = str(uuid.uuid4())
            low, high = sorted(pair)
            self.sale_repo.add_review(
                id=review_id,
                sale_id=first.sale_id,
                first_payment_id=low,
                second_payment_id=high,
                decision="DISTINCT",
                reason=reason_text,
                reviewed_by=operator_name,
                session=s,
            )
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="SalePaymentReview",
                entity_id=review_id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "sale_id": first.sale_id,
                    "payment_ids": [low, high],
                    "decision": "DISTINCT",
                    "reason": reason_text,
                },
                session=s,
            )
            result = self._build_ledger_dto(self.sale_repo.get_by_id(first.sale_id, session=s), s)
            if not is_external:
                s.commit()
            else:
                s.flush()
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()
        return result

    def promise_warnings(self, dto: SaleCreateDTO) -> list[str]:
        """Produtos em que esta venda, somada ao que já foi vendido em partes e não saiu, passa do estoque próprio.

        É só aviso: vender antes de o produto chegar é normal na venda entregue em partes.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        needed: dict[str, Decimal] = {}
        for item in dto.items:
            needed[item.product_id] = needed.get(item.product_id, Decimal("0.000")) + item.quantity
        warnings = []
        s = self._create_session()
        try:
            promised: dict[str, Decimal] = {}
            for (product_id, _unit), quantity in promised_by_product(s).items():
                promised[product_id] = promised.get(product_id, Decimal("0.000")) + quantity
            for product_id, quantity in needed.items():
                product = self.product_repo.get_by_id(product_id, session=s)
                if product is None:
                    continue
                unit = product.default_unit
                own = self.inventory_repo.get_balance_by_product(product_id, session=s, unit=unit, custody_regime="OWN")
                already = promised.get(product_id, Decimal("0.000"))
                if quantity + already > own:
                    warnings.append(
                        f"{product.name}: há {format_quantity(own, unit)} da cooperativa no estoque, "
                        + (f"{format_quantity(already, unit)} já vendidos e não entregues, " if already else "")
                        + f"e esta venda é de {format_quantity(quantity, unit)}."
                    )
        finally:
            s.close()
        return warnings

    def recount_warnings(self, sale_id: str) -> list[str]:
        """Produtos que o cancelamento devolve ao livro e que já foram contados depois da saída (24/12/2026).

        Exemplo: há 100 kg, uma venda de 100 kg é lançada por engano e a contagem acha os 100 kg no armazém. A
        contagem os soma ao livro, e o cancelamento os soma de novo. É só aviso: o programa não sabe se o
        produto voltou do comprador agora ou se nunca saiu.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        warnings = []
        s = self._create_session()
        try:
            back = stock_already_back(s, sale_id)
            elsewhere = moved_by_other_stations(s, sale_id)
            in_parts = not self.inventory_repo.get_movements_for_reference("SALE", sale_id, session=s)
            coming: dict[str, Decimal] = {}  # o que ainda está fora, como em cancel_sale
            units: dict[str, str] = {}
            for item in self.sale_repo.get_items_by_sale_id(sale_id, session=s):
                units[item.product_id] = item.unit
                sold = Decimal("0.000") if in_parts else item.quantity
                coming[item.product_id] = coming.get(item.product_id, Decimal("0.000")) + sold
            for product_id, sold in coming.items():
                returned_there = -min(elsewhere.get(product_id, Decimal("0.000")), Decimal("0.000"))
                quantity = sold - back.get(product_id, Decimal("0.000")) - returned_there
                counted = self.inventory_repo.counted_while_out(sale_id, product_id, session=s) if quantity > 0 else None
                if counted is None:
                    continue
                product = self.product_repo.get_by_id(product_id, session=s)
                warnings.append(
                    f"• {product.name if product else 'Produto'}: contado em {format_date(counted)}; "
                    f"{format_quantity(quantity, units[product_id])} deste cancelamento voltam ao saldo."
                )
        finally:
            s.close()
        return warnings

    def cancel_sale(
        self,
        sale_id: str,
        session: Session | None = None,
        *,
        not_returned_reason: str | None = None,
    ) -> SaleDTO:
        """Cancela uma venda confirmada e estorna o estoque através de movimentações compensatórias.

        S-01 (24/12/2026): o que outra estação entregou e não voltou impede o cancelamento
        (``DeliveredElsewhereError``). O descarte de uma recusa não chega aqui, e a estação que entregou
        pode não existir mais; por isso um Gestor ou Administrador pode cancelar com
        ``not_returned_reason``: essa parte não volta ao estoque, e o motivo fica na auditoria.

        Decisão D1 (21/12/2026, rodada 5, R5-03): enquanto a venda tiver baixa ativa (sem estorno)
        nesta estação, o cancelamento é recusado e pede o estorno antes. Assim o caixa nunca guarda a
        entrada de uma venda cancelada aqui. Só Gestor ou Administrador estornam baixas. A decisão A2
        (Inc 219, "Alertar Conferir") continua valendo para a baixa que chega de outra estação depois
        do cancelamento. Vendas antigas com recebido sem baixa no livro não são bloqueadas: não há o
        que estornar.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        why = (not_returned_reason or "").strip()
        if not_returned_reason is not None:
            SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)  # Gestor ou Administrador
            if not why:
                raise ValidationError("Informe o motivo para cancelar sem a devolução.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.sale_repo._device_id)
            coordinator.acquire_begin_immediate()

            sale = self.sale_repo.get_by_id(sale_id, session=s)
            if not sale:
                raise EntityNotFoundError(f"Venda com ID '{sale_id}' não encontrada.")

            if sale.status == SaleStatus.CANCELLED:
                raise ValidationError(f"A venda '{sale_id}' já se encontra cancelada.")

            items = self.sale_repo.get_items_by_sale_id(sale.id, session=s)
            exits = self.inventory_repo.get_movements_for_reference("SALE", sale.id, session=s)
            came_back = stock_already_back(s, sale.id)
            if sale.sync_status == SyncStatus.SYNCED:
                raise ValidationError("Cancele a venda na estação que registrou a operação original.")
            active = [p for p in self.sale_repo.list_ledger(sale.id, session=s) if not p.reversed]
            if active:
                received = sum((p.amount for p in active), Decimal("0.00"))
                raise ValidationError(
                    f"Esta venda tem {format_currency(received)} recebidos em {len(active)} "
                    f"{plural(len(active), 'baixa', 'baixas')}. "
                    "Peça a um Gestor ou Administrador para estornar as baixas em \"Baixas\" e depois "
                    "cancele a venda."
                )
            expected = Counter((item.product_id, item.quantity) for item in items)
            recorded = Counter((move.product_id, move.quantity) for move in exits
                               if move.movement_type == MovementType.EXIT_SALE)
            loose = loose_sale_exits(s)
            # Sem saída na venda, ela é entregue em partes: o que voltará é o que as entregas levaram.
            in_parts = not exits and not any(
                has_loose_exit(loose, item.product_id, item.quantity, sale.sale_date) for item in items
            )
            if (not items or (not in_parts and (len(exits) != len(items) or recorded != expected))
                    or sum(item.subtotal for item in items) != sale.total_amount):
                raise ValidationError("Concilie as saídas de estoque da venda antes de cancelar.")
            _refuse_when_acceptance_counts(s, sale.id, items)
            not_returned: dict[str, str] = {}
            for product_id, quantity in moved_by_other_stations(s, sale.id).items():
                if quantity > 0 and why:
                    not_returned[product_id] = str(quantity)
                    continue
                if quantity > 0:
                    item = next((i for i in items if i.product_id == product_id), None)
                    raise DeliveredElsewhereError(
                        f"Esta venda não pode ser cancelada aqui: outra estação entregou "
                        f"{format_quantity(quantity, item.unit if item else '')} dela. Registre a devolução em "
                        "\"Entregas\" na estação que entregou, sincronize e depois cancele a venda. Se essa parte se "
                        "perdeu ou não vai voltar, um Gestor ou Administrador pode cancelar com motivo."
                    )
                came_back[product_id] = came_back.get(product_id, Decimal("0.000")) - quantity

            # Atualizar status da venda para CANCELLED
            updated_sale = self.sale_repo.update_status(
                sale_id=sale.id,
                status=SaleStatus.CANCELLED,
                payment_status=PaymentStatus.CANCELLED,
                commit=False,
                session=s,
            )

            # Entradas compensatórias (ENTRY_SALE_REVERSAL) só do que ainda está com o comprador.
            # E1 (22/12/2026): o que já voltou por devolução ou recusa entrava uma segunda vez.
            outgoing = [
                InventoryMovement(
                    product_id=item.product_id, movement_type=MovementType.EXIT_SALE, quantity=item.quantity, unit=item.unit
                )
                for item in items
            ] if in_parts else exits
            if in_parts:  # o que nunca saiu do armazém conta como "já está aqui"
                for item in items:
                    came_back[item.product_id] = came_back.get(item.product_id, Decimal("0.000")) + item.quantity
            for original in outgoing:
                discount = min(original.quantity, came_back.get(original.product_id, Decimal("0.000")))
                if discount:
                    came_back[original.product_id] -= discount
                if original.quantity == discount:
                    continue
                reversal = InventoryMovement(
                    product_id=original.product_id,
                    movement_type=MovementType.ENTRY_SALE_REVERSAL,
                    quantity=original.quantity - discount,
                    unit=original.unit,
                    batch_or_lot=original.batch_or_lot,
                    reference_type="SALE_REVERSAL",
                    reference_id=sale.id,
                    notes=f"Estorno por cancelamento da venda {sale.id}",
                    responsible_user=operator_name,
                )
                if reversal.unit is not None:
                    reversal.validate()
                self.inventory_repo.add_movement(reversal, commit=False, session=s)

            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="Sale",
                entity_id=sale.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "action": "CANCEL_SALE", "sale_id": sale.id,
                    **({"not_returned": not_returned, "reason": why} if not_returned else {}),
                },
                session=s,
            )

            # Preparar o resultado antes de confirmar os estornos e a mudança
            # de status, para que falhas de projeção ainda sejam reversíveis.
            result_dto = self._to_dto(updated_sale, items=items, session=s)

            if not is_external:
                s.commit()
            else:
                s.flush()
        except Exception:
            if not is_external:
                s.rollback()
            raise
        finally:
            if not is_external:
                s.close()

        return result_dto

    def get_sale(self, sale_id: str) -> SaleDTO | None:
        """Recupera venda por ID com todos os itens."""
        SessionContext.require_permission(Permission.SALES_READ)
        sale = self.sale_repo.get_by_id(sale_id)
        return self._to_dto(sale) if sale else None

    def _to_dtos_batch(self, sales: list[Sale], *, with_items: bool = True) -> list[SaleDTO]:
        if not sales:
            return []
        buyers_by_id = {b.id: b.name for b in self.buyer_repo.list_all(include_inactive=True)}
        products_by_id = {p.id: p.name for p in self.product_repo.list_all(include_inactive=True)}
        items_by_sale = self.sale_repo.get_items_by_sale_ids([s.id for s in sales]) if with_items else {}
        dtos: list[SaleDTO] = []
        for sale in sales:
            buyer_name = buyers_by_id.get(sale.buyer_id, "Comprador Desconhecido")
            item_dtos: list[SaleItemDTO] = []
            for it in items_by_sale.get(sale.id, []):
                p_name = products_by_id.get(it.product_id, "Produto Desconhecido")
                item_dtos.append(self._to_item_dto(it, p_name))
            dtos.append(
                SaleDTO(
                    id=sale.id,
                    buyer_id=sale.buyer_id,
                    buyer_name=buyer_name,
                    sale_date=sale.sale_date,
                    total_amount=sale.total_amount,
                    status=sale.status,
                    payment_status=sale.effective_payment_status(),
                    notes=sale.notes,
                    items=item_dtos,
                    review_flags=sale.payment_review_flags(),
                    overpaid_amount=sale.overpaid_amount(),
                )
            )
        return dtos

    def list_sales(self, include_cancelled: bool = False, *, since: date | None = None) -> list[SaleDTO]:
        """Lista as vendas; ``since`` limita às feitas desse dia em diante."""
        SessionContext.require_permission(Permission.SALES_READ)
        sales = self.sale_repo.list_all(include_cancelled=include_cancelled, since=since)
        return self._to_dtos_batch(sales)

    def list_sales_by_buyer(self, buyer_id: str, *, since: date | None = None) -> list[SaleDTO]:
        """Lista vendas de um comprador específico; ``since`` limita às feitas desse dia em diante."""
        SessionContext.require_permission(Permission.SALES_READ)
        sales = self.sale_repo.list_by_buyer(buyer_id, since=since)
        return self._to_dtos_batch(sales)

    def list_sales_before(self, before: date, buyer_id: str | None = None) -> list[SaleDTO]:
        """Vendas anteriores a ``before``, sem os itens: servem para a tela contar o que ficou fora da lista."""
        SessionContext.require_permission(Permission.SALES_READ)
        return self._to_dtos_batch(self.sale_repo.list_before(before, buyer_id), with_items=False)

    def list_sales_by_date_range(self, start_date: date, end_date: date) -> list[SaleDTO]:
        """Lista vendas dentro de um intervalo de datas."""
        SessionContext.require_permission(Permission.SALES_READ)
        sales = self.sale_repo.list_by_date_range(start_date, end_date)
        return self._to_dtos_batch(sales)

    def get_monthly_total(self, year: int, month: int) -> Decimal:
        """Calcula o faturamento total com vendas de um mês específico."""
        SessionContext.require_permission(Permission.SALES_READ)
        _, last_day = calendar.monthrange(year, month)
        start_date = date(year, month, 1)
        end_date = date(year, month, last_day)
        return self.sale_repo.get_total_sold_in_period(start_date, end_date)
