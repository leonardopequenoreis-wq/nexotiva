# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Entregas Parciais e Devoluções de Venda (I3 — F24).

Suporta contratos com entregas fracionadas (`SaleService.create_sale(..., defer_stock_exit=True)`)
e devoluções parciais ou integrais de itens entregues, sempre com reconciliação
exata em `Decimal`, idempotência por `command_id` e baixa/retorno atômico no Kardex.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.automatic_contribution_service import (
    assess_sale_delivery_acceptance,
    cancel_sale_delivery_assessments,
    reduce_contribution_on_return,
)
from coopera.application.contract_fulfillment_service import (
    REJECTION_SOURCE_SALE_DELIVERY,
    active_link_for_sale_item,
    apply_acceptance_to_contract,
    destined_for_delivery,
    left_with_buyer,
    undo_acceptance_on_contract,
)
from coopera.application.deliveries_elsewhere import moved_by_other_stations
from coopera.application.dtos import (
    SaleDeliveryCreateDTO,
    SaleDeliveryDTO,
    SaleItemDeliverySummaryDTO,
)
from coopera.application.origin_rules import left_at_once
from coopera.application.session_context import SessionContext
from coopera.application.stock_on_date import refuse_exit_before_the_goods
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import InventoryMovement, sale_calendar_date, utc_now
from coopera.domain.exceptions import DeliveredElsewhereError, EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.reservations import current_status
from coopera.domain.stock_notes import (
    DELIVERY_NOTE,
    REJECTION_NOTE,
    RETURN_NOTE,
    lost_note,
)
from coopera.domain.value_objects import (
    AuditAction,
    MovementType,
    Permission,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    StockReservationStatus,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BuyerModel,
    DeliveryRejectionDestinationModel,
    ProductModel,
    SaleDeliveryModel,
    SaleItemModel,
    SaleModel,
    StockReservationModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.utils.formatting import format_date, format_quantity
from coopera.utils.validators import parse_quantity

ZERO_QTY = Decimal("0.000")


class SaleDeliveryService:
    """Controle de entregas parciais, devoluções e saldo pendente de contratos de venda."""

    def __init__(
        self,
        inventory_repo: InventoryRepository | None = None,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.inventory_repo = inventory_repo or InventoryRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.inventory_repo.session)
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_dto(row: SaleDeliveryModel) -> SaleDeliveryDTO:
        return SaleDeliveryDTO(
            id=row.id,
            command_id=row.command_id,
            sale_id=row.sale_id,
            sale_item_id=row.sale_item_id,
            product_id=row.product_id,
            delivery_type=SaleDeliveryType(row.delivery_type),
            quantity=Decimal(str(row.quantity)).quantize(Decimal("0.001")),
            unit=row.unit,
            delivery_date=row.delivery_date,
            document_reference=row.document_reference,
            notes=row.notes,
            inventory_movement_id=row.inventory_movement_id,
            recorded_by=row.recorded_by,
            accepted_quantity=(
                None if row.accepted_quantity is None else Decimal(str(row.accepted_quantity)).quantize(Decimal("0.001"))
            ),
            rejected_quantity=(
                None if row.rejected_quantity is None else Decimal(str(row.rejected_quantity)).quantize(Decimal("0.001"))
            ),
            rejection_destination=(
                None if row.rejection_destination is None else RejectionDestination(row.rejection_destination)
            ),
        )

    @staticmethod
    def _parse_accepted(value) -> Decimal:
        try:
            accepted = parse_quantity(value, exact=True)
        except ValueError as exc:
            raise ValidationError("Informe uma quantidade aceita válida.") from exc
        if accepted < ZERO_QTY:
            raise ValidationError("A quantidade aceita não pode ser negativa.")
        return accepted

    def _compute_item_summary(
        self, session: Session, sale_item: SaleItemModel
    ) -> SaleItemDeliverySummaryDTO:
        ordered = Decimal(str(sale_item.quantity)).quantize(Decimal("0.001"))
        rows = session.execute(
            select(SaleDeliveryModel).where(
                SaleDeliveryModel.sale_item_id == sale_item.id,
                SaleDeliveryModel.deleted_at.is_(None),
            )
        ).scalars().all()
        # A05 (R1): com aceite registrado, só o aceito conta como entregue; o recusado não cancela
        # o compromisso e volta a ficar pendente de entrega. Sem aceite registrado, vale a quantidade.
        delivered = sum(
            (
                left_with_buyer(session, r)
                for r in rows
                if r.delivery_type == SaleDeliveryType.DELIVERY.value
            ),
            ZERO_QTY,
        ).quantize(Decimal("0.001"))
        rejected = sum(
            (
                Decimal(str(r.quantity)) - left_with_buyer(session, r)
                for r in rows
                if r.delivery_type == SaleDeliveryType.DELIVERY.value
            ),
            ZERO_QTY,
        ).quantize(Decimal("0.001"))
        returned = sum(
            (Decimal(str(r.quantity)) for r in rows if r.delivery_type == SaleDeliveryType.RETURN.value),
            ZERO_QTY,
        ).quantize(Decimal("0.001"))

        if left_at_once(session, sale_item.sale_id, sale_item.product_id):
            delivered = (delivered + ordered).quantize(Decimal("0.001"))

        net_delivered = (delivered - returned).quantize(Decimal("0.001"))
        pending = (ordered - net_delivered).quantize(Decimal("0.001"))
        if pending < ZERO_QTY:
            pending = ZERO_QTY
        return SaleItemDeliverySummaryDTO(
            sale_id=sale_item.sale_id,
            sale_item_id=sale_item.id,
            product_id=sale_item.product_id,
            unit=sale_item.unit,
            ordered_quantity=ordered,
            delivered_quantity=delivered,
            returned_quantity=returned,
            net_delivered_quantity=net_delivered,
            pending_quantity=pending,
            rejected_quantity=rejected,
            returnable_quantity=net_delivered,
            pending_ignoring_others=pending,
            product_pending_quantity=pending,
        )

    def _summaries(self, session: Session, sale_id: str) -> list[SaleItemDeliverySummaryDTO]:
        """Resumo de cada item, já descontado o que outras estações entregaram ou receberam de volta.

        A entrega fica só na estação que a registrou, e daqui só se vê a saída de estoque, por produto. Com o
        produto em mais de um item, cada item mostra no máximo o que ainda falta do produto inteiro:
        pendente = min(pendente do item, soma dos pendentes do produto - entregue por outras estações);
        devolvível = min(líquido do item, soma dos líquidos do produto - devolvido em outras estações).
        """
        items = session.scalars(select(SaleItemModel).where(
            SaleItemModel.sale_id == sale_id, SaleItemModel.deleted_at.is_(None),
        )).all()
        found = [self._compute_item_summary(session, item) for item in items]
        for product_id, moved in moved_by_other_stations(session, sale_id).items():
            elsewhere = moved.with_buyer
            lines = [line for line in found if line.product_id == product_id]
            left = max(sum((line.pending_quantity for line in lines), ZERO_QTY) - max(elsewhere, ZERO_QTY), ZERO_QTY)
            kept = max(sum((line.net_delivered_quantity for line in lines), ZERO_QTY) + min(elsewhere, ZERO_QTY), ZERO_QTY)
            for line in lines:
                line.elsewhere_quantity = elsewhere
                line.pending_quantity = min(line.pending_quantity, left)
                line.product_pending_quantity = left
                line.returnable_quantity = min(line.net_delivered_quantity, kept)
        return found

    @staticmethod
    def _lost_so_far(session: Session, sale_id: str, product_id: str, unit: str, informed: Decimal = ZERO_QTY) -> str:
        """Fim da observação de estoque: o que se perdeu desta venda nesta estação, para as outras saberem.

        ``informed`` é o que um Gestor informa agora como perdido em outra, além do que já se sabia daqui.
        """
        lost = sum(session.scalars(
            select(DeliveryRejectionDestinationModel.quantity)
            .join(SaleDeliveryModel, SaleDeliveryModel.id == DeliveryRejectionDestinationModel.source_id)
            .where(
                SaleDeliveryModel.sale_id == sale_id, SaleDeliveryModel.product_id == product_id,
                DeliveryRejectionDestinationModel.destination == RejectionDestination.LOSS_OR_DISCARD.value,
                DeliveryRejectionDestinationModel.deleted_at.is_(None), SaleDeliveryModel.deleted_at.is_(None),
            )
        ), ZERO_QTY)
        return lost_note(lost, informed, unit)

    def record_event(self, dto: SaleDeliveryCreateDTO) -> SaleDeliveryDTO:
        """Registra entrega parcial (`DELIVERY`) ou devolução (`RETURN`) com baixa/retorno atômico.

        25/12/2026: o que outra estação já entregou não é entregue de novo (``DeliveredElsewhereError``). A perda
        de uma recusa só chega aqui no próximo movimento da venda lá, e aquela estação pode não existir mais; por
        isso um Gestor ou Administrador pode repor com ``replacement_reason``, que fica na auditoria.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        why = (dto.replacement_reason or "").strip()
        if dto.replacement_reason is not None:
            SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)  # Gestor ou Administrador
            if not why or dto.delivery_type != SaleDeliveryType.DELIVERY:
                raise ValidationError("Informe o motivo para entregar o que outra estação já entregou.")

        cmd_id = (dto.command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de entrega/devolução é obrigatório.")
        check_money_date(dto.delivery_date, date.today(), what="da entrega ou devolução")
        qty = parse_quantity(dto.quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade deve ser maior que zero.")
        accepted: Decimal | None = None
        if dto.accepted_quantity is not None:
            if dto.delivery_type != SaleDeliveryType.DELIVERY:
                raise ValidationError("A quantidade aceita só se informa em entregas, não em devoluções.")
            accepted = self._parse_accepted(dto.accepted_quantity)
            if accepted > qty:
                raise ValidationError(
                    f"A quantidade aceita ({format_quantity(accepted)}) não pode ser maior que a entregue ({format_quantity(qty)})."
                )

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                prior = s.execute(
                    select(SaleDeliveryModel).where(
                        SaleDeliveryModel.command_id == cmd_id,
                        SaleDeliveryModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if (
                        prior.sale_item_id != dto.sale_item_id
                        or prior.delivery_type != dto.delivery_type.value
                        or Decimal(str(prior.quantity)).quantize(Decimal("0.001")) != qty
                        or (
                            accepted is not None
                            and (
                                prior.accepted_quantity is None
                                or Decimal(str(prior.accepted_quantity)).quantize(Decimal("0.001")) != accepted
                            )
                        )
                    ):
                        raise ValidationError("O identificador do comando já foi usado com outros dados.")
                    return self._to_dto(prior)

                sale = s.get(SaleModel, dto.sale_id)
                if sale is None or sale.deleted_at is not None:
                    raise EntityNotFoundError("Venda não encontrada para entrega/devolução.")
                if sale.status == SaleStatus.CANCELLED.value:
                    raise ValidationError("Não é possível registrar entrega ou devolução em venda cancelada.")

                item = s.get(SaleItemModel, dto.sale_item_id)
                if item is None or item.deleted_at is not None or item.sale_id != sale.id:
                    raise EntityNotFoundError("Item de venda não encontrado para entrega/devolução.")

                sold_on = sale_calendar_date(sale.sale_date)
                if dto.delivery_date < sold_on:
                    raise ValidationError(
                        f"A data informada ({format_date(dto.delivery_date)}) é anterior à venda "
                        f"({format_date(sold_on)}). Confira a data."
                    )
                lines = [line for line in self._summaries(s, sale.id) if line.product_id == item.product_id]
                summary = next(line for line in lines if line.sale_item_id == item.id)
                informed = ZERO_QTY  # perda em outra estação que o motivo do Gestor informa
                there = format_quantity(abs(summary.elsewhere_quantity), item.unit)
                event_id = str(uuid4())
                now = utc_now()

                if dto.delivery_type == SaleDeliveryType.DELIVERY:
                    beyond = qty > summary.pending_quantity
                    if beyond and not (why and qty <= summary.pending_ignoring_others):
                        refusal = (
                            f"Quantidade de entrega ({format_quantity(qty, item.unit)}) excede o saldo pendente do item "
                            f"({format_quantity(summary.pending_quantity, item.unit)})."
                        )
                        if qty <= summary.pending_ignoring_others:
                            raise DeliveredElsewhereError(
                                f"{refusal} Outra estação já entregou {there} deste produto nesta venda. Se essa parte "
                                "se perdeu e precisa ser reposta, um Gestor ou Administrador pode entregar com motivo."
                            )
                        raise ValidationError(refusal)
                    if beyond:
                        left = lines[0].product_pending_quantity
                        known = moved_by_other_stations(s, sale.id)[item.product_id]
                        informed = known.lost + max(qty - left, ZERO_QTY)
                    # Se a entrega consome uma reserva específica, desconta essa reserva da validação
                    res_row = None
                    if dto.reservation_id is not None:
                        res_row = s.get(StockReservationModel, dto.reservation_id)
                        if (
                            res_row is None
                            or res_row.deleted_at is not None
                            or res_row.status != StockReservationStatus.ACTIVE.value
                            or res_row.product_id != item.product_id
                        ):
                            raise ValidationError("Reserva informada não está ativa para este produto.")
                        if res_row.buyer_id is not None and res_row.buyer_id != sale.buyer_id:
                            # L-03 e S-07 (24/12/2026): a entrega a um comprador gastava a reserva de outro.
                            owner = s.get(BuyerModel, res_row.buyer_id)
                            raise ValidationError(
                                f"Esta reserva é de {owner.name if owner else 'outro comprador'}, e a venda é de outro "
                                "comprador. Escolha uma reserva deste comprador ou libere a outra em Estoque → Reservas."
                            )
                        if current_status(res_row.status, res_row.expires_on, date.today()) == StockReservationStatus.EXPIRED:
                            raise ValidationError(
                                f"A reserva informada venceu em {format_date(res_row.expires_on)}. Entregue sem reserva "
                                "ou faça outra."
                            )
                        if Decimal(str(res_row.quantity)).quantize(Decimal("0.001")) < qty:
                            raise ValidationError("A quantidade da entrega excede a quantidade da reserva informada.")

                    own_bal = self.inventory_repo.get_balance_by_product(
                        item.product_id, session=s, unit=item.unit, custody_regime="OWN"
                    )
                    other_reserved = self.inventory_repo.get_active_reserved_by_product(
                        item.product_id,
                        session=s,
                        exclude_reservation_id=res_row.id if res_row is not None else None,
                    )
                    free_bal = (own_bal - other_reserved).quantize(Decimal("0.001"))
                    if free_bal < qty:
                        raise ValidationError(
                            f"Estoque próprio disponível insuficiente para entrega ({format_quantity(free_bal, item.unit)})."
                        )
                    product = s.get(ProductModel, item.product_id)
                    refuse_exit_before_the_goods(
                        self.inventory_repo, s, product_id=item.product_id,
                        product_name=product.name if product else "produto", unit=item.unit, quantity=qty,
                        day=dto.delivery_date,
                    )

                    mov = InventoryMovement(
                        product_id=item.product_id,
                        movement_type=MovementType.EXIT_SALE,
                        quantity=qty,
                        unit=item.unit,
                        movement_date=dto.delivery_date,
                        reference_type="SALE_DELIVERY",
                        reference_id=event_id,
                        notes=f"{DELIVERY_NOTE} {sale.id[:8]} ({dto.document_reference or 'sem doc.'})"
                        + self._lost_so_far(s, sale.id, item.product_id, item.unit, informed),
                        responsible_user=operator_name,
                        custody_regime="OWN",
                    )
                    mov.validate()
                    saved_mov = self.inventory_repo.add_movement(mov, commit=False, session=s)

                    if res_row is not None:
                        rem_res = (Decimal(str(res_row.quantity)) - qty).quantize(Decimal("0.001"))
                        if rem_res <= ZERO_QTY:
                            res_row.status = StockReservationStatus.CONSUMED.value
                        else:
                            res_row.quantity = rem_res
                        res_row.updated_at = now
                        res_row.version += 1

                else:  # RETURN
                    # E2 (22/12/2026): devolução e recusa são dois caminhos para a mesma mercadoria.
                    # Sem o aceite antes, a mesma quantidade voltava ao estoque pelos dois.
                    waiting = s.execute(
                        select(SaleDeliveryModel.quantity).where(
                            SaleDeliveryModel.sale_item_id == item.id,
                            SaleDeliveryModel.delivery_type == SaleDeliveryType.DELIVERY.value,
                            SaleDeliveryModel.accepted_quantity.is_(None),
                            SaleDeliveryModel.deleted_at.is_(None),
                        )
                    ).scalars().first()
                    if waiting is not None:
                        raise ValidationError(
                            f"Este item tem uma entrega de {format_quantity(Decimal(str(waiting)), item.unit)} sem o "
                            "aceite do comprador. Registre primeiro o aceite: a parte que ele não aceitou volta "
                            "ao estoque em \"Destino da Recusa\"."
                        )
                    if active_link_for_sale_item(s, item.id) is not None:
                        # DECISÃO (11/12/2026, responsável pelo produto: "Manter bloqueado"): devolução
                        # depois do aceite em item vinculado a contrato fica bloqueada, para não mexer no
                        # cumprimento do contrato. Recusas entram no aceite.
                        raise ValidationError(
                            "Este item de venda está vinculado a um contrato. Registre a recusa na própria "
                            "entrega (quantidade aceita menor) e a destinação da parte recusada."
                        )
                    if qty > summary.returnable_quantity:
                        raise ValidationError(
                            f"Quantidade devolvida ({format_quantity(qty, item.unit)}) excede o total líquido entregue "
                            f"({format_quantity(summary.returnable_quantity, item.unit)})."
                            + (f" Outra estação entregou {there} deste produto nesta venda: registre lá a devolução "
                               "dessa parte. Se aquela estação não existe mais, acerte o produto em Estoque → "
                               "Contagem Física." if summary.elsewhere_quantity > ZERO_QTY else "")
                            + (f" Outra estação já registrou a devolução de {there}."
                               if summary.elsewhere_quantity < ZERO_QTY else "")
                        )
                    self._refuse_return_before_delivery(s, item, summary, sold_on, qty, dto.delivery_date)
                    mov = InventoryMovement(
                        product_id=item.product_id,
                        movement_type=MovementType.ENTRY_SALE_RETURN,
                        quantity=qty,
                        unit=item.unit,
                        movement_date=dto.delivery_date,
                        reference_type="SALE_RETURN",
                        reference_id=event_id,
                        notes=f"{RETURN_NOTE} {sale.id[:8]} ({dto.document_reference or 'sem doc.'})"
                        + self._lost_so_far(s, sale.id, item.product_id, item.unit),
                        responsible_user=operator_name,
                        custody_regime="OWN",
                    )
                    mov.validate()
                    saved_mov = self.inventory_repo.add_movement(mov, commit=False, session=s)

                row = SaleDeliveryModel(
                    id=event_id,
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    sale_id=sale.id,
                    sale_item_id=item.id,
                    product_id=item.product_id,
                    delivery_type=dto.delivery_type.value,
                    quantity=qty,
                    unit=item.unit,
                    delivery_date=dto.delivery_date,
                    document_reference=(dto.document_reference or "").strip() or None,
                    notes=(dto.notes or "").strip() or None,
                    inventory_movement_id=saved_mov.id,
                    recorded_by=operator_name,
                    accepted_quantity=accepted,
                    rejected_quantity=None if accepted is None else (qty - accepted).quantize(Decimal("0.001")),
                    rejection_destination=(
                        RejectionDestination.PENDING.value if accepted is not None and accepted < qty else None
                    ),
                )
                s.add(row)
                if accepted is not None:
                    apply_acceptance_to_contract(
                        s,
                        sale_item_id=item.id,
                        accepted=accepted,
                        delivery_id=event_id,
                        audit_repo=self.audit_repo,
                        operator_name=operator_name,
                        operator_id=operator_id,
                    )
                    s.flush()
                    assess_sale_delivery_acceptance(
                        s,
                        delivery_id=event_id,
                        sale_item_id=item.id,
                        accepted=accepted,
                        delivery_date=dto.delivery_date,
                        device_id=coordinator.device_id,
                        audit_repo=self.audit_repo,
                        operator_name=operator_name,
                        operator_id=operator_id,
                    )
                elif dto.delivery_type == SaleDeliveryType.RETURN:
                    s.flush()
                    reduce_contribution_on_return(
                        s, item, audit_repo=self.audit_repo, operator_name=operator_name, operator_id=operator_id
                    )
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="SaleDelivery",
                    entity_id=event_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "sale_id": sale.id,
                        "sale_item_id": item.id,
                        "delivery_type": row.delivery_type,
                        "quantity": str(qty),
                        "accepted_quantity": None if accepted is None else str(accepted),
                        **({"replacement_reason": why, "lost_elsewhere": str(informed)} if informed else {}),
                    },
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    @staticmethod
    def _refuse_return_before_delivery(
        session: Session, item: SaleItemModel, summary: SaleItemDeliverySummaryDTO, sold_on: date, qty: Decimal, day: date
    ) -> None:
        """X-13 (27/12/2026): a mercadoria voltava ao estoque em data anterior à da própria entrega.

        Com o comprador em cada dia = entregas até o dia (o que ele aceitou) - devoluções até o dia. A devolução
        cabe se, da data dela em diante, esse saldo nunca for menor que ela. O que saiu com a própria venda, sem
        entrega registrada, está com o comprador desde a data da venda.
        """
        moved: dict[date, Decimal] = {}
        for row in session.scalars(select(SaleDeliveryModel).where(
            SaleDeliveryModel.sale_item_id == item.id, SaleDeliveryModel.deleted_at.is_(None)
        )):
            is_return = row.delivery_type == SaleDeliveryType.RETURN.value
            change = -Decimal(row.quantity) if is_return else left_with_buyer(session, row)
            moved[row.delivery_date] = moved.get(row.delivery_date, ZERO_QTY) + change
        left_with_sale = summary.net_delivered_quantity - sum(moved.values(), ZERO_QTY)
        moved[sold_on] = moved.get(sold_on, ZERO_QTY) + left_with_sale
        days = sorted({day, *moved})
        held, balance = ZERO_QTY, {}
        for current in days:
            held += moved.get(current, ZERO_QTY)
            balance[current] = held
        if min(balance[current] for current in days if current >= day) >= qty:
            return
        first = next(
            (start for start in days if start > day and min(balance[d] for d in days if d >= start) >= qty), None
        )
        raise ValidationError(
            f"Em {format_date(day)}, o comprador ainda não tinha {format_quantity(qty, item.unit)} deste item para "
            "devolver, pelas entregas e devoluções registradas."
            + (f" A devolução pode ter data a partir de {format_date(first)}." if first else "")
            + " Confira a data."
        )

    def register_acceptance(self, delivery_id: str, accepted_quantity: Decimal | str) -> SaleDeliveryDTO:
        """Registra o aceite do comprador numa entrega gravada sem aceite (uma vez só).

        Repetir com a mesma quantidade devolve a entrega sem abater de novo; outra quantidade é recusada.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        accepted = self._parse_accepted(accepted_quantity)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()
                row = s.get(SaleDeliveryModel, delivery_id)
                if row is None or row.deleted_at is not None:
                    raise EntityNotFoundError("Entrega não encontrada.")
                if row.delivery_type != SaleDeliveryType.DELIVERY.value:
                    raise ValidationError("Aceite só se registra em entregas, não em devoluções.")
                if row.accepted_quantity is not None:
                    if Decimal(str(row.accepted_quantity)).quantize(Decimal("0.001")) == accepted:
                        return self._to_dto(row)
                    raise ValidationError("O aceite desta entrega já foi registrado com outra quantidade.")
                sale = s.get(SaleModel, row.sale_id)
                if sale is None or sale.deleted_at is not None or sale.status == SaleStatus.CANCELLED.value:
                    raise ValidationError("Não é possível registrar aceite em venda cancelada.")
                qty = Decimal(str(row.quantity)).quantize(Decimal("0.001"))
                if accepted > qty:
                    raise ValidationError(
                        f"A quantidade aceita ({format_quantity(accepted)}) não pode ser maior que a entregue ({format_quantity(qty)})."
                    )
                destined = destined_for_delivery(s, row.id)
                if destined > qty - accepted:  # só depois de um aceite desfeito
                    raise ValidationError(
                        f"Desta entrega, {format_quantity(destined, row.unit)} recusados já voltaram ao estoque ou se "
                        f"perderam. O aceite pode ser de até {format_quantity(qty - destined, row.unit)}."
                    )
                self._refuse_more_than_sold(s, row, accepted)
                returned_later = s.execute(
                    select(SaleDeliveryModel.id).where(
                        SaleDeliveryModel.sale_item_id == row.sale_item_id,
                        SaleDeliveryModel.delivery_type == SaleDeliveryType.RETURN.value,
                        SaleDeliveryModel.created_at >= row.created_at,
                        SaleDeliveryModel.deleted_at.is_(None),
                    ).limit(1)
                ).scalar_one_or_none()
                if returned_later is not None and accepted < qty - destined:
                    # E2: registros antigos em que a devolução veio antes do aceite.
                    raise ValidationError(
                        "Este item já teve devolução registrada depois desta entrega, e ela já voltou ao "
                        f"estoque. Registre o aceite de tudo o que ficou com o comprador ({format_quantity(qty - destined, row.unit)}) para a "
                        "mesma mercadoria não voltar duas vezes."
                    )
                now = utc_now()
                row.accepted_quantity = accepted
                row.rejected_quantity = (qty - accepted).quantize(Decimal("0.001"))
                row.rejection_destination = (
                    None
                    if accepted == qty
                    else RejectionDestination.DESTINED.value
                    if destined == qty - accepted
                    else RejectionDestination.PENDING.value
                )
                row.updated_at = now
                row.version += 1
                apply_acceptance_to_contract(
                    s,
                    sale_item_id=row.sale_item_id,
                    accepted=accepted,
                    delivery_id=row.id,
                    audit_repo=self.audit_repo,
                    operator_name=operator_name,
                    operator_id=operator_id,
                )
                s.flush()
                assess_sale_delivery_acceptance(
                    s,
                    delivery_id=row.id,
                    sale_item_id=row.sale_item_id,
                    accepted=accepted,
                    delivery_date=row.delivery_date,
                    device_id=coordinator.device_id,
                    audit_repo=self.audit_repo,
                    operator_name=operator_name,
                    operator_id=operator_id,
                )
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="SaleDelivery",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"accepted_quantity": str(accepted), "rejected_quantity": str(row.rejected_quantity)},
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def _refuse_more_than_sold(self, session: Session, row: SaleDeliveryModel, accepted: Decimal) -> None:
        """X-06 (27/12/2026): com um aceite desfeito depois da reposição, o comprador aceitava mais do que comprou.

        Máximo = vendido no item - (o que ficou com o comprador nas outras entregas - devoluções). Entrega ainda
        sem aceite conta inteira: por isso o aceite zero passa sempre, e as entregas se acertam em qualquer ordem.
        """
        item = session.get(SaleItemModel, row.sale_item_id)
        if item is None:
            return
        summary = self._compute_item_summary(session, item)
        others = summary.net_delivered_quantity - left_with_buyer(session, row)
        limit = max(summary.ordered_quantity - others, ZERO_QTY)
        if accepted <= limit:
            return
        raise ValidationError(
            f"Este item vendeu {format_quantity(summary.ordered_quantity, item.unit)}, e as outras entregas dele já somam "
            f"{format_quantity(others, item.unit)} com o comprador. O aceite desta pode ser de até "
            f"{format_quantity(limit, item.unit)}. Se foi outra entrega que o comprador recusou, acerte primeiro o aceite "
            "dela. Se ele ficou mesmo com mais do que comprou, registre a diferença como outra venda."
        )

    def undo_acceptance(self, delivery_id: str, *, reason: str) -> SaleDeliveryDTO:
        """Desfaz o aceite de uma entrega: o contrato volta atrás e a contribuição ainda não cobrada é cancelada.

        DECISÃO (23/12/2026, responsável pelo produto): só Gestor ou Administrador, com motivo, enquanto a
        contribuição não tiver sido cobrada. A entrega e o estoque não mudam, e o destino já dado à parte
        recusada continua valendo. Depois, o aceite pode ser refeito ou a venda cancelada.
        """
        SessionContext.require_permission(Permission.SYNC_RESOLVE_CONFLICT)  # a mesma do estorno de baixas
        why = (reason or "").strip()
        if not why:
            raise ValidationError("Informe o motivo para desfazer o aceite.")
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()
                row = s.get(SaleDeliveryModel, delivery_id)
                if row is None or row.deleted_at is not None:
                    raise EntityNotFoundError("Entrega não encontrada.")
                if row.accepted_quantity is None:
                    raise ValidationError("Esta entrega não tem aceite para desfazer.")
                sale = s.get(SaleModel, row.sale_id)
                if sale is None or sale.deleted_at is not None or sale.status == SaleStatus.CANCELLED.value:
                    raise ValidationError("Não é possível desfazer o aceite de uma venda cancelada.")
                accepted = Decimal(str(row.accepted_quantity)).quantize(Decimal("0.001"))
                rejected = Decimal(str(row.rejected_quantity or 0)).quantize(Decimal("0.001"))
                if destined_for_delivery(s, row.id) < rejected and self._has_return(s, row.sale_item_id):
                    # Sem isto, só o aceite da entrega inteira poderia ser refeito (E2, 22/12/2026).
                    raise ValidationError(
                        "Este item teve devolução, e a parte recusada desta entrega ainda não tem destino. Registre-o "
                        "em \"Destino da Recusa\" e tente de novo."
                    )
                who = {"audit_repo": self.audit_repo, "operator_name": operator_name, "operator_id": operator_id}
                cancel_sale_delivery_assessments(s, row, **who)
                undo_acceptance_on_contract(
                    s, sale_item_id=row.sale_item_id, accepted=accepted, delivery_id=row.id, **who
                )
                row.accepted_quantity = None
                row.rejected_quantity = None
                row.rejection_destination = None
                row.updated_at = utc_now()
                row.version += 1
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="SaleDelivery",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "event": "acceptance_undone",
                        "sale_id": row.sale_id,
                        "accepted_quantity": str(accepted),
                        "rejected_quantity": str(rejected),
                        "reason": why,
                    },
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    @staticmethod
    def _has_return(session: Session, sale_item_id: str) -> bool:
        return (
            session.execute(
                select(SaleDeliveryModel.id).where(
                    SaleDeliveryModel.sale_item_id == sale_item_id,
                    SaleDeliveryModel.delivery_type == SaleDeliveryType.RETURN.value,
                    SaleDeliveryModel.deleted_at.is_(None),
                )
            ).first()
            is not None
        )

    def register_rejection_destination(
        self,
        *,
        command_id: str,
        delivery_id: str,
        destination: RejectionDestination,
        quantity: Decimal | str,
        destination_date: date,
        notes: str = "",
    ) -> SaleDeliveryDTO:
        """Registra o destino de parte da quantidade recusada (idempotente por ``command_id``).

        ``RETURNED_TO_STOCK`` gera entrada de devolução no estoque próprio; ``LOSS_OR_DISCARD`` não mexe
        no estoque. A soma das destinações nunca passa do recusado.
        DECISÃO (11/12/2026, responsável pelo produto: "Manter em dois passos"): reentrega da parte
        recusada ao mesmo comprador não é um destino aqui; ela é registrada como nova entrega depois de
        a parte voltar ao estoque.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        cmd_id = (command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de destinação é obrigatório.")
        if destination not in (RejectionDestination.RETURNED_TO_STOCK, RejectionDestination.LOSS_OR_DISCARD):
            raise ValidationError("Escolha um destino: devolvido ao estoque, ou perda ou descarte.")
        check_money_date(destination_date, date.today(), what="da destinação")
        try:
            qty = parse_quantity(quantity, exact=True)
        except ValueError as exc:
            raise ValidationError("Informe uma quantidade válida para a destinação.") from exc
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade da destinação deve ser maior que zero.")
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()
                prior = s.execute(
                    select(DeliveryRejectionDestinationModel).where(
                        DeliveryRejectionDestinationModel.command_id == cmd_id,
                        DeliveryRejectionDestinationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if (
                        prior.source_id != delivery_id
                        or prior.destination != destination.value
                        or Decimal(str(prior.quantity)).quantize(Decimal("0.001")) != qty
                    ):
                        raise ValidationError("O identificador do comando já foi usado com outros dados.")
                    return self._to_dto(s.get(SaleDeliveryModel, prior.source_id))

                row = s.get(SaleDeliveryModel, delivery_id)
                if row is None or row.deleted_at is not None:
                    raise EntityNotFoundError("Entrega não encontrada.")
                rejected = (
                    ZERO_QTY
                    if row.rejected_quantity is None
                    else Decimal(str(row.rejected_quantity)).quantize(Decimal("0.001"))
                )
                if destination_date < row.delivery_date:
                    raise ValidationError(
                        f"A data informada ({format_date(destination_date)}) é anterior à entrega "
                        f"({format_date(row.delivery_date)}). Confira a data."
                    )
                already = destined_for_delivery(s, row.id)
                if (already + qty) > rejected:
                    raise ValidationError(
                        f"A destinação ({format_quantity(qty, row.unit)}) excede o que falta destinar da recusa "
                        f"({format_quantity(rejected - already, row.unit)})."
                    )
                now = utc_now()
                dest_id = str(uuid4())
                movement_id = None
                if destination == RejectionDestination.RETURNED_TO_STOCK:
                    mov = InventoryMovement(
                        product_id=row.product_id,
                        movement_type=MovementType.ENTRY_SALE_RETURN,
                        quantity=qty,
                        unit=row.unit,
                        movement_date=destination_date,
                        reference_type="SALE_REJECTION",
                        reference_id=dest_id,
                        notes=f"{REJECTION_NOTE} {row.id[:8]}"
                        + self._lost_so_far(s, row.sale_id, row.product_id, row.unit),
                        responsible_user=operator_name,
                        custody_regime="OWN",
                    )
                    mov.validate()
                    movement_id = self.inventory_repo.add_movement(mov, commit=False, session=s).id
                s.add(
                    DeliveryRejectionDestinationModel(
                        id=dest_id,
                        created_at=now,
                        updated_at=now,
                        deleted_at=None,
                        version=1,
                        device_id=coordinator.device_id,
                        sync_status=SyncStatus.LOCAL_ONLY.value,
                        command_id=cmd_id,
                        source_type=REJECTION_SOURCE_SALE_DELIVERY,
                        source_id=row.id,
                        destination=destination.value,
                        quantity=qty,
                        unit=row.unit,
                        destination_date=destination_date,
                        inventory_movement_id=movement_id,
                        notes=(notes or "").strip() or None,
                        recorded_by=operator_name,
                    )
                )
                if (already + qty) == rejected:
                    row.rejection_destination = RejectionDestination.DESTINED.value
                    row.updated_at = now
                    row.version += 1
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="DeliveryRejectionDestination",
                    entity_id=dest_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "sale_delivery_id": row.id,
                        "destination": destination.value,
                        "quantity": str(qty),
                        "inventory_movement_id": movement_id,
                    },
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def get_delivery_summary(self, sale_id: str) -> list[SaleItemDeliverySummaryDTO]:
        """Retorna resumo conciliado de entrega/devolução/pendência para cada item da venda."""
        SessionContext.require_permission(Permission.SALES_READ)
        with self._create_session() as s:
            return self._summaries(s, sale_id)

    def list_deliveries(self, sale_id: str) -> list[SaleDeliveryDTO]:
        SessionContext.require_permission(Permission.SALES_READ)
        with self._create_session() as s:
            rows = s.execute(
                select(SaleDeliveryModel)
                .where(
                    SaleDeliveryModel.sale_id == sale_id,
                    SaleDeliveryModel.deleted_at.is_(None),
                )
                .order_by(SaleDeliveryModel.delivery_date.desc(), SaleDeliveryModel.created_at.desc())
            ).scalars().all()
            return [self._to_dto(r) for r in rows]
