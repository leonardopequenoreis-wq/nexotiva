# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cumprimento de contratos pela entrega aceita (A05, etapa 3 — regra R1).

A venda vinculada a um item de contrato registra o **compromisso**; o contrato só é **cumprido**
pela quantidade **aceita** pelo comprador numa entrega. Faturamento e pagamento não abatem o
contrato. Saldos (comerciais, distintos do estoque físico), por item de contrato:

    C = quantidade contratada
    F = cumprido = ``delivered_quantity`` do item (aceito nas entregas vinculadas + cumprimentos manuais)
    V = Σ compromissos ativos das vendas vinculadas (vendas canceladas não contam)
    P = Σ max(0, compromisso da venda − aceito nas entregas dessa venda)   (pendente de entrega)
    N = max(0, C − F)                                                        (não cumprido)
    D = max(0, C − F − P)                                                    (disponível)

Exemplo das regras: C = 1.000; venda de 300; 200 aceitos → F = 200, P = 100, N = 800, D = 700.

O abatimento acontece na mesma transação que grava o aceite da entrega; como a entrega é
idempotente por ``command_id`` e o aceite só pode ser registrado uma vez, repetir comandos não
abate de novo.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from coopera.application.deliveries_elsewhere import moved_elsewhere
from coopera.application.dtos import ContractItemBalanceDTO, ContractItemSaleLinkDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import sale_calendar_date, utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    ContractStatus,
    MovementType,
    Permission,
    SaleDeliveryType,
    SaleStatus,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CommercialContractItemModel,
    CommercialContractModel,
    ContractItemSaleLinkModel,
    DeliveryRejectionDestinationModel,
    InventoryMovementModel,
    SaleDeliveryModel,
    SaleItemModel,
    SaleModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.formatting import format_quantity

ZERO_QTY = Decimal("0.000")
LINK_ACTIVE = "ACTIVE"
REJECTION_SOURCE_SALE_DELIVERY = "SALE_DELIVERY"


def _q(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.001"))


def active_link_for_sale_item(session: Session, sale_item_id: str) -> ContractItemSaleLinkModel | None:
    """Vínculo ativo do item de venda com um item de contrato, se houver."""
    return session.execute(
        select(ContractItemSaleLinkModel).where(
            ContractItemSaleLinkModel.sale_item_id == sale_item_id,
            ContractItemSaleLinkModel.status == LINK_ACTIVE,
            ContractItemSaleLinkModel.deleted_at.is_(None),
        )
    ).scalar_one_or_none()


def accepted_for_sale_item(session: Session, sale_item_id: str) -> Decimal:
    """Σ quantidades aceitas nas entregas do item de venda (aceites não registrados não contam)."""
    total = session.execute(
        select(func.coalesce(func.sum(SaleDeliveryModel.accepted_quantity), 0)).where(
            SaleDeliveryModel.sale_item_id == sale_item_id,
            SaleDeliveryModel.delivery_type == SaleDeliveryType.DELIVERY.value,
            SaleDeliveryModel.accepted_quantity.is_not(None),
            SaleDeliveryModel.deleted_at.is_(None),
        )
    ).scalar_one()
    return _q(total)


def loose_sale_exits(session: Session) -> list[tuple[str, Decimal, date | None]]:
    """Saídas de venda gravadas sem dizer de qual venda: (produto, quantidade, dia). Não deveriam existir."""
    rows = session.execute(
        select(
            InventoryMovementModel.product_id, InventoryMovementModel.quantity, InventoryMovementModel.movement_date
        ).where(
            InventoryMovementModel.movement_type == MovementType.EXIT_SALE.value,
            InventoryMovementModel.reference_id.is_(None),
            InventoryMovementModel.deleted_at.is_(None),
        )
    )
    return [(product_id, _q(quantity), day) for product_id, quantity, day in rows]


def has_loose_exit(loose: list[tuple[str, Decimal, date | None]], product_id: str, quantity, sale_day) -> bool:
    """Uma dessas saídas é igual ao item? Então a venda já baixou o estoque e não é entregue em partes."""
    return any(
        (product, out) == (product_id, _q(quantity)) and day in (None, sale_calendar_date(sale_day))
        for product, out, day in loose
    )


def promised_by_product(session: Session, *, linked: bool = True) -> dict[tuple[str, str], Decimal]:
    """Σ do que foi vendido para entregar em partes e ainda não saiu, por produto e unidade.

    Fórmula, por item, a mesma do pendente da janela Entregas: vendido − entregue + devolvido. Com aceite
    registrado, só o aceito conta como entregue; sem ele, vale ``left_with_buyer``.
    Venda que baixou o estoque ao ser criada não deve nada. ``linked=False`` deixa de fora a venda vinculada a
    contrato, que já aparece no que falta cumprir dele. Venda de outra estação também fica de fora: as entregas
    dela não chegam aqui. O que outra estação entregou de uma venda daqui é descontado, por produto.
    """
    left_at_sale = select(InventoryMovementModel.reference_id).where(
        InventoryMovementModel.reference_type == "SALE",
        InventoryMovementModel.reference_id.is_not(None),
        InventoryMovementModel.deleted_at.is_(None),
    )
    destined = (
        select(func.coalesce(func.sum(DeliveryRejectionDestinationModel.quantity), 0))
        .where(
            DeliveryRejectionDestinationModel.source_type == REJECTION_SOURCE_SALE_DELIVERY,
            DeliveryRejectionDestinationModel.source_id == SaleDeliveryModel.id,
            DeliveryRejectionDestinationModel.deleted_at.is_(None),
        )
        .correlate(SaleDeliveryModel)
        .scalar_subquery()
    )
    delivered = (
        select(
            func.coalesce(
                func.sum(
                    case(
                        (SaleDeliveryModel.delivery_type == SaleDeliveryType.RETURN.value, -SaleDeliveryModel.quantity),
                        else_=func.coalesce(
                            SaleDeliveryModel.accepted_quantity, SaleDeliveryModel.quantity - destined
                        ),
                    )
                ),
                0,
            )
        )
        .where(
            SaleDeliveryModel.sale_item_id == SaleItemModel.id,
            SaleDeliveryModel.deleted_at.is_(None),
        )
        .scalar_subquery()
    )
    stmt = (
        select(
            SaleItemModel.product_id, SaleItemModel.unit, SaleItemModel.quantity, SaleModel.sale_date, delivered,
            SaleItemModel.sale_id,
        )
        .join(SaleModel, SaleModel.id == SaleItemModel.sale_id)
        .where(
            SaleModel.deleted_at.is_(None),
            SaleItemModel.deleted_at.is_(None),
            SaleModel.status != SaleStatus.CANCELLED.value,
            SaleModel.sync_status != SyncStatus.SYNCED.value,
            SaleModel.id.not_in(left_at_sale),
        )
    )
    if not linked:
        stmt = stmt.where(
            SaleItemModel.id.not_in(
                select(ContractItemSaleLinkModel.sale_item_id).where(
                    ContractItemSaleLinkModel.status == LINK_ACTIVE, ContractItemSaleLinkModel.deleted_at.is_(None)
                )
            )
        )
    promised: dict[tuple[str, str], Decimal] = {}
    loose = loose_sale_exits(session)
    elsewhere = {key: max(found.with_buyer, ZERO_QTY) for key, found in moved_elsewhere(session).items()}
    for product_id, unit, sold, day, sent, sale_id in session.execute(stmt):
        missing = max(ZERO_QTY, _q(sold) - _q(sent))
        there = min(missing, elsewhere.get((sale_id[:8], product_id), ZERO_QTY))
        if there:
            missing -= there
            elsewhere[sale_id[:8], product_id] -= there
        if missing and not has_loose_exit(loose, product_id, sold, day):
            promised[product_id, unit] = promised.get((product_id, unit), ZERO_QTY) + missing
    return promised


def destined_for_delivery(session: Session, delivery_id: str) -> Decimal:
    """Σ quantidades recusadas desta entrega que já têm destinação registrada."""
    total = session.execute(
        select(func.coalesce(func.sum(DeliveryRejectionDestinationModel.quantity), 0)).where(
            DeliveryRejectionDestinationModel.source_type == REJECTION_SOURCE_SALE_DELIVERY,
            DeliveryRejectionDestinationModel.source_id == delivery_id,
            DeliveryRejectionDestinationModel.deleted_at.is_(None),
        )
    ).scalar_one()
    return _q(total)


def same_unit(one: str | None, other: str | None) -> bool:
    """X-16 (27/12/2026): há contrato antigo em "KG" de produto em "kg". A janela do vínculo usa esta mesma regra."""
    return (one or "").strip().casefold() == (other or "").strip().casefold()


def left_with_buyer(session: Session, delivery: SaleDeliveryModel) -> Decimal:
    """Quanto da entrega conta como entregue: o aceito; sem aceite, tudo menos o que já teve destino.

    Uma entrega sem aceite só tem destino registrado quando o aceite dela foi desfeito: a parte recusada já
    voltou ao estoque ou se perdeu, e isso não se desfaz junto.
    """
    if delivery.accepted_quantity is not None:
        return _q(delivery.accepted_quantity)
    return _q(delivery.quantity) - destined_for_delivery(session, delivery.id)


def on_the_way_for_contract_item(session: Session, contract_item_id: str) -> Decimal:
    """Σ do que já saiu do armazém em vendas vinculadas e o comprador ainda não aceitou nem recusou.

    Fórmula, por item de venda: saídas − devoluções − recusas que voltaram ao estoque − aceito − recusado que
    não voltou. Essa mercadoria não está mais no estoque, mas também não falta: só espera o aceite.
    """
    links = session.execute(
        select(ContractItemSaleLinkModel).where(
            ContractItemSaleLinkModel.contract_item_id == contract_item_id,
            ContractItemSaleLinkModel.status == LINK_ACTIVE,
            ContractItemSaleLinkModel.deleted_at.is_(None),
        )
    ).scalars().all()
    total = ZERO_QTY
    for link in links:
        sale = session.get(SaleModel, link.sale_id)
        sale_item = session.get(SaleItemModel, link.sale_item_id)
        if sale is None or sale.deleted_at is not None or sale.status == SaleStatus.CANCELLED.value or sale_item is None:
            continue
        waiting = ZERO_QTY  # só se vincula venda com entregas registradas uma a uma
        for row in session.execute(
            select(SaleDeliveryModel).where(
                SaleDeliveryModel.sale_item_id == sale_item.id, SaleDeliveryModel.deleted_at.is_(None)
            )
        ).scalars():
            if row.delivery_type == SaleDeliveryType.RETURN.value:
                waiting -= _q(row.quantity)
            else:  # o recusado sai da conta de uma vez: ou voltou ao estoque, ou se perdeu
                waiting += left_with_buyer(session, row) if row.accepted_quantity is None else ZERO_QTY
        total += max(ZERO_QTY, waiting)
    return total


def apply_acceptance_to_contract(
    session: Session,
    *,
    sale_item_id: str,
    accepted: Decimal,
    delivery_id: str,
    audit_repo: AuditRepository,
    operator_name: str | None,
    operator_id: str | None,
) -> None:
    """Abate o item de contrato vinculado pela quantidade aceita (chamado na transação do aceite).

    Sem vínculo, ou com aceite zero, nada muda. ``F`` nunca passa de ``C``.
    """
    if accepted <= ZERO_QTY:
        return
    link = active_link_for_sale_item(session, sale_item_id)
    if link is None:
        return
    item = session.get(CommercialContractItemModel, link.contract_item_id)
    if item is None or item.deleted_at is not None:
        raise EntityNotFoundError("Item de contrato vinculado à venda não encontrado.")
    contract = session.get(CommercialContractModel, item.contract_id)
    if contract is None or contract.deleted_at is not None:
        raise EntityNotFoundError("Contrato vinculado à venda não encontrado.")

    committed = _q(item.committed_quantity)
    new_fulfilled = (_q(item.delivered_quantity) + accepted).quantize(Decimal("0.001"))
    if new_fulfilled > committed:
        raise ValidationError(
            f"A quantidade aceita levaria o cumprimento do contrato ({format_quantity(new_fulfilled, item.unit)}) "
            f"acima da quantidade contratada ({format_quantity(committed, item.unit)})."
        )
    now = utc_now()
    item.delivered_quantity = new_fulfilled
    item.updated_at = now
    item.version += 1

    all_items = session.execute(
        select(CommercialContractItemModel).where(
            CommercialContractItemModel.contract_id == contract.id,
            CommercialContractItemModel.deleted_at.is_(None),
        )
    ).scalars().all()
    if contract.status == ContractStatus.ACTIVE.value and all(
        _q(it.delivered_quantity) >= _q(it.committed_quantity) for it in all_items
    ):
        contract.status = ContractStatus.FULFILLED.value
        contract.updated_at = now
        contract.version += 1

    audit_repo.log(
        action=AuditAction.UPDATE,
        entity_name="CommercialContractItem",
        entity_id=item.id,
        user=operator_name,
        user_id=operator_id,
        details={
            "contract_id": contract.id,
            "origin": "accepted_delivery",
            "sale_delivery_id": delivery_id,
            "accepted_quantity": str(accepted),
            "new_fulfilled_quantity": str(new_fulfilled),
            "contract_status": contract.status,
        },
        session=session,
    )


def undo_acceptance_on_contract(
    session: Session,
    *,
    sale_item_id: str,
    accepted: Decimal,
    delivery_id: str,
    audit_repo: AuditRepository,
    operator_name: str | None,
    operator_id: str | None,
) -> None:
    """Devolve ao contrato o que o aceite desfeito tinha cumprido (o inverso de ``apply_acceptance_to_contract``)."""
    link = active_link_for_sale_item(session, sale_item_id)
    if accepted <= ZERO_QTY or link is None:
        return
    item = session.get(CommercialContractItemModel, link.contract_item_id)
    contract = session.get(CommercialContractModel, item.contract_id) if item is not None else None
    if item is None or item.deleted_at is not None or contract is None or contract.deleted_at is not None:
        raise EntityNotFoundError("Contrato vinculado à venda não encontrado.")
    left = _q(item.delivered_quantity) - accepted
    if left < ZERO_QTY:
        raise ValidationError(
            f"O contrato mostra só {format_quantity(_q(item.delivered_quantity), item.unit)} cumpridos, menos do que "
            f"este aceite ({format_quantity(accepted, item.unit)}). Confira o cumprimento do contrato antes."
        )
    now = utc_now()
    item.delivered_quantity = left
    item.updated_at = now
    item.version += 1
    if contract.status == ContractStatus.FULFILLED.value and left < _q(item.committed_quantity):
        contract.status = ContractStatus.ACTIVE.value
        contract.updated_at = now
        contract.version += 1
    audit_repo.log(
        action=AuditAction.UPDATE,
        entity_name="CommercialContractItem",
        entity_id=item.id,
        user=operator_name,
        user_id=operator_id,
        details={
            "contract_id": contract.id,
            "origin": "undone_acceptance",
            "sale_delivery_id": delivery_id,
            "accepted_quantity": str(accepted),
            "new_fulfilled_quantity": str(left),
            "contract_status": contract.status,
        },
        session=session,
    )


class ContractFulfillmentService:
    """Compromisso de vendas com contratos e saldos de cumprimento pela entrega aceita."""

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

    @staticmethod
    def _link_dto(row: ContractItemSaleLinkModel) -> ContractItemSaleLinkDTO:
        return ContractItemSaleLinkDTO(
            id=row.id,
            command_id=row.command_id,
            contract_item_id=row.contract_item_id,
            sale_id=row.sale_id,
            sale_item_id=row.sale_item_id,
            committed_quantity=_q(row.committed_quantity),
            unit=row.unit,
            status=row.status,
        )

    @staticmethod
    def _compute_balances(session: Session, item: CommercialContractItemModel) -> ContractItemBalanceDTO:
        contracted = _q(item.committed_quantity)
        fulfilled = _q(item.delivered_quantity)
        links = session.execute(
            select(ContractItemSaleLinkModel).where(
                ContractItemSaleLinkModel.contract_item_id == item.id,
                ContractItemSaleLinkModel.status == LINK_ACTIVE,
                ContractItemSaleLinkModel.deleted_at.is_(None),
            )
        ).scalars().all()
        committed_total = ZERO_QTY
        accepted_total = ZERO_QTY
        pending = ZERO_QTY
        awaiting = ZERO_QTY
        for link in links:
            sale = session.get(SaleModel, link.sale_id)
            if sale is None or sale.deleted_at is not None or sale.status == SaleStatus.CANCELLED.value:
                continue
            committed = _q(link.committed_quantity)
            accepted = accepted_for_sale_item(session, link.sale_item_id)
            committed_total += committed
            accepted_total += accepted
            pending += max(ZERO_QTY, committed - accepted)
            deliveries = session.execute(
                select(SaleDeliveryModel).where(
                    SaleDeliveryModel.sale_item_id == link.sale_item_id,
                    SaleDeliveryModel.rejected_quantity.is_not(None),
                    SaleDeliveryModel.deleted_at.is_(None),
                )
            ).scalars().all()
            for d in deliveries:
                awaiting += max(ZERO_QTY, _q(d.rejected_quantity) - destined_for_delivery(session, d.id))
        unfulfilled = max(ZERO_QTY, contracted - fulfilled)
        available = max(ZERO_QTY, contracted - fulfilled - pending)
        return ContractItemBalanceDTO(
            contract_item_id=item.id,
            unit=item.unit,
            contracted_quantity=contracted,
            fulfilled_quantity=fulfilled,
            fulfilled_by_sales_quantity=_q(accepted_total),
            committed_by_sales_quantity=_q(committed_total),
            pending_commitment_quantity=_q(pending),
            unfulfilled_quantity=_q(unfulfilled),
            available_quantity=_q(available),
            rejected_awaiting_destination_quantity=_q(awaiting),
        )

    def list_linked_sale_item_ids(self) -> set[str]:
        """Itens de venda que já têm vínculo ativo com algum item de contrato (só leitura)."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.REPORT_VIEW)
        with self._create_session() as s:
            return set(
                s.execute(
                    select(ContractItemSaleLinkModel.sale_item_id).where(
                        ContractItemSaleLinkModel.status == LINK_ACTIVE,
                        ContractItemSaleLinkModel.deleted_at.is_(None),
                    )
                ).scalars().all()
            )

    def get_item_balances(self, contract_item_id: str) -> ContractItemBalanceDTO:
        """Saldos C, F, V, P, N e D do item de contrato."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.REPORT_VIEW)
        with self._create_session() as s:
            item = s.get(CommercialContractItemModel, contract_item_id)
            if item is None or item.deleted_at is not None:
                raise EntityNotFoundError("Item de contrato não encontrado.")
            return self._compute_balances(s, item)

    def link_sale_item(
        self,
        *,
        command_id: str,
        contract_item_id: str,
        sale_item_id: str,
    ) -> ContractItemSaleLinkDTO:
        """Compromete um item de venda com um item de contrato (idempotente por ``command_id``).

        O compromisso é a quantidade inteira do item de venda e precisa caber no disponível (D).
        DECISÃO (11/12/2026, responsável pelo produto: "Manter saldo do contrato"): a "reserva" da
        venda vinculada é o saldo comercial do contrato (D cai na hora do vínculo); a reserva física de
        estoque continua sendo a da tela de reservas, à parte.
        """
        SessionContext.require_permission(Permission.SALES_WRITE)
        cmd_id = (command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de vínculo é obrigatório.")
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                prior = s.execute(
                    select(ContractItemSaleLinkModel).where(
                        ContractItemSaleLinkModel.command_id == cmd_id,
                        ContractItemSaleLinkModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if prior.contract_item_id != contract_item_id or prior.sale_item_id != sale_item_id:
                        raise ValidationError("O identificador do comando já foi usado com outros dados.")
                    return self._link_dto(prior)

                item = s.get(CommercialContractItemModel, contract_item_id)
                if item is None or item.deleted_at is not None:
                    raise EntityNotFoundError("Item de contrato não encontrado.")
                contract = s.get(CommercialContractModel, item.contract_id)
                if contract is None or contract.deleted_at is not None:
                    raise EntityNotFoundError("Contrato não encontrado.")
                if contract.status != ContractStatus.ACTIVE.value:
                    raise ValidationError("Só é possível vincular vendas a contratos ativos.")

                sale_item = s.get(SaleItemModel, sale_item_id)
                if sale_item is None or sale_item.deleted_at is not None:
                    raise EntityNotFoundError("Item de venda não encontrado.")
                sale = s.get(SaleModel, sale_item.sale_id)
                if sale is None or sale.deleted_at is not None:
                    raise EntityNotFoundError("Venda não encontrada.")
                if sale.status == SaleStatus.CANCELLED.value:
                    raise ValidationError("Não é possível vincular uma venda cancelada ao contrato.")
                if sale.buyer_id != contract.buyer_id:
                    raise ValidationError("A venda é de outro comprador; vincule-a ao contrato desse comprador.")
                if sale_item.product_id != item.product_id:
                    raise ValidationError("O produto da venda é diferente do produto do item de contrato.")
                if not same_unit(sale_item.unit, item.unit):
                    raise ValidationError(
                        f"A unidade da venda ({sale_item.unit}) é diferente da unidade do contrato ({item.unit})."
                    )
                immediate_exit = s.execute(
                    select(InventoryMovementModel.id).where(
                        InventoryMovementModel.reference_type == "SALE",
                        InventoryMovementModel.reference_id == sale.id,
                        InventoryMovementModel.movement_type == MovementType.EXIT_SALE.value,
                        InventoryMovementModel.deleted_at.is_(None),
                    ).limit(1)
                ).scalar_one_or_none()
                if immediate_exit is not None:
                    raise ValidationError(
                        "Esta venda já saiu inteira do estoque, por isso não pode ser vinculada. Registre o que "
                        "foi entregue em \"Entrega Manual\". Da próxima vez, marque \"Entregar depois, em partes\" "
                        "ao criar a venda."
                    )
                if active_link_for_sale_item(s, sale_item.id) is not None:
                    raise ValidationError("Este item de venda já está vinculado a um contrato.")
                has_deliveries = s.execute(
                    select(SaleDeliveryModel.id).where(
                        SaleDeliveryModel.sale_item_id == sale_item.id,
                        SaleDeliveryModel.deleted_at.is_(None),
                    ).limit(1)
                ).scalar_one_or_none()
                if has_deliveries is not None:
                    raise ValidationError(
                        "Este item de venda já tem entregas registradas; vincule a venda ao contrato antes da "
                        "primeira entrega."
                    )

                committed = _q(sale_item.quantity)
                balances = self._compute_balances(s, item)
                if committed > balances.available_quantity:
                    raise ValidationError(
                        f"A venda compromete {format_quantity(committed, item.unit)}, mas o contrato só tem "
                        f"{format_quantity(balances.available_quantity, item.unit)} disponíveis para novos compromissos."
                    )

                now = utc_now()
                row = ContractItemSaleLinkModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    contract_item_id=item.id,
                    sale_id=sale.id,
                    sale_item_id=sale_item.id,
                    committed_quantity=committed,
                    unit=item.unit,
                    status=LINK_ACTIVE,
                    recorded_by=operator_name,
                )
                s.add(row)
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="ContractItemSaleLink",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "contract_id": contract.id,
                        "contract_item_id": item.id,
                        "sale_id": sale.id,
                        "sale_item_id": sale_item.id,
                        "committed_quantity": str(committed),
                    },
                    session=s,
                )
                result = self._link_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise
