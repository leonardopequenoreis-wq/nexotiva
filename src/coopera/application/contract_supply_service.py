# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Contratos Comerciais e Oferta dos Produtores (Trilha B — CND08 / F23 / F29).

Separa propostas/contratos (ex.: PAA/PNAE ou comprador privado) das vendas e
entregas parciais, comparando metas contratadas com a oferta prevista e o
volume efetivamente recebido/entregue por período.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.contract_fulfillment_service import (
    on_the_way_for_contract_item,
    promised_by_product,
)
from coopera.application.dtos import (
    CommercialContractCreateDTO,
    CommercialContractDTO,
    ContractItemDTO,
    MemberSupplyCommitmentCreateDTO,
    MemberSupplyCommitmentDTO,
    ProductSupplyBalanceDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.receiving import ReceivingStatus
from coopera.domain.value_objects import (
    AuditAction,
    CommercialModality,
    ContractStatus,
    Permission,
    SupplyCommitmentStatus,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BuyerModel,
    CommercialContractItemModel,
    CommercialContractModel,
    MemberModel,
    MemberSupplyCommitmentModel,
    ProductModel,
    ReceivingModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.utils.formatting import format_quantity
from coopera.utils.validators import parse_decimal, parse_quantity

ZERO_QTY = Decimal("0.000")
HUNDRED = Decimal("100.00")
LATE_SUPPLY_DAYS = 30


def _qty(value: Decimal) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.001"))


def _local_day(moment: datetime) -> date:
    """Dia local de um carimbo gravado em UTC (o SQLite devolve sem fuso)."""
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone().date()


def _supply_key(product_id: str, unit: str | None) -> tuple[str, str]:
    return product_id, (unit or "").strip().casefold()


def _spelled_as(product: ProductModel | None, unit: str) -> str:
    """A unidade escrita como no cadastro do produto, quando só mudam maiúsculas e espaços."""
    default = (product.default_unit or "").strip() if product is not None else ""
    return default if default and default.casefold() == unit.strip().casefold() else unit


def _require_active(product: ProductModel) -> None:
    if not product.is_active:
        raise ValidationError(f"O produto '{product.name}' está inativo. Reative-o em Produtos.")


class ContractSupplyService:
    """Gestão de contratos por comprador e compromissos de oferta dos cooperados."""

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self._session_factory = session_factory
        self.inventory_repo = InventoryRepository()

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _build_contract_dto(
        session: Session,
        contract: CommercialContractModel,
        items: list[CommercialContractItemModel],
    ) -> CommercialContractDTO:
        from coopera.application.contract_fulfillment_service import ContractFulfillmentService

        buyer = session.get(BuyerModel, contract.buyer_id)
        buyer_name = buyer.name if buyer else f"Comprador ({contract.buyer_id[:8]})"
        prod_cache: dict[str, str] = {}

        item_dtos: list[ContractItemDTO] = []
        total_committed = ZERO_QTY
        total_delivered = ZERO_QTY
        for it in items:
            if it.product_id not in prod_cache:
                p = session.get(ProductModel, it.product_id)
                prod_cache[it.product_id] = p.name if p else f"Produto ({it.product_id[:8]})"
            committed = Decimal(str(it.committed_quantity)).quantize(Decimal("0.001"))
            delivered = Decimal(str(it.delivered_quantity)).quantize(Decimal("0.001"))
            remaining = max(ZERO_QTY, (committed - delivered).quantize(Decimal("0.001")))
            pct = (
                (delivered / committed * HUNDRED).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if committed > ZERO_QTY
                else Decimal("0.00")
            )
            agreed = (
                Decimal(str(it.agreed_unit_price)).quantize(Decimal("0.01"))
                if it.agreed_unit_price is not None
                else None
            )
            by_sales = (
                ContractFulfillmentService._compute_balances(session, it).fulfilled_by_sales_quantity
                if delivered > ZERO_QTY
                else ZERO_QTY
            )
            total_committed += committed
            total_delivered += min(delivered, committed)
            item_dtos.append(
                ContractItemDTO(
                    id=it.id,
                    contract_id=it.contract_id,
                    product_id=it.product_id,
                    product_name=prod_cache[it.product_id],
                    committed_quantity=committed,
                    delivered_quantity=delivered,
                    remaining_quantity=remaining,
                    unit=it.unit,
                    agreed_unit_price=agreed,
                    fulfillment_pct=min(pct, HUNDRED),
                    notes=it.notes,
                    manual_quantity=max(ZERO_QTY, delivered - by_sales),
                )
            )

        if len({i.unit.strip().lower() for i in item_dtos}) > 1:
            # E11: quilos e sacas não se somam; cada item pesa igual.
            share = sum((i.fulfillment_pct for i in item_dtos), ZERO_QTY) / len(item_dtos)
        else:
            share = total_delivered / total_committed * HUNDRED if total_committed > ZERO_QTY else ZERO_QTY
        overall_pct = share.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return CommercialContractDTO(
            id=contract.id,
            buyer_id=contract.buyer_id,
            buyer_name=buyer_name,
            contract_code=contract.contract_code,
            title=contract.title,
            modality=contract.modality,
            status=contract.status,
            start_date=contract.start_date,
            end_date=contract.end_date,
            notes=contract.notes,
            items=item_dtos,
            overall_fulfillment_pct=min(overall_pct, HUNDRED),
        )

    def create_contract(self, dto: CommercialContractCreateDTO) -> CommercialContractDTO:
        """Cria contrato/compromisso comercial com seus itens de meta atomicamente."""
        SessionContext.require_permission(Permission.SALES_WRITE)
        title = (dto.title or "").strip()
        if not title:
            raise ValidationError("Informe o título do contrato ou compromisso comercial.")
        if not dto.items:
            raise ValidationError("Inclua ao menos um produto e meta de quantidade no contrato.")
        if dto.end_date and dto.end_date < dto.start_date:
            raise ValidationError("A data final do contrato não pode ser anterior à data inicial.")
        try:
            modality = CommercialModality(dto.modality)
            status = ContractStatus(dto.status)
        except ValueError as exc:
            raise ValidationError("Modalidade ou situação de contrato inválida.") from exc

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                buyer = s.get(BuyerModel, dto.buyer_id)
                if buyer is None or buyer.deleted_at is not None:
                    raise EntityNotFoundError("Comprador não encontrado para o contrato.")
                if not buyer.is_active:  # X-16 (27/12/2026): a venda dele seria recusada depois
                    raise ValidationError(f"O comprador '{buyer.name}' está inativo. Reative-o em Vendas → Compradores.")

                now = utc_now()
                contract = CommercialContractModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    buyer_id=buyer.id,
                    contract_code=(dto.contract_code or "").strip()[:80] or None,
                    title=title[:160],
                    modality=modality.value,
                    status=status.value,
                    start_date=dto.start_date,
                    end_date=dto.end_date,
                    notes=(dto.notes or "").strip() or None,
                    recorded_by=operator_name,
                )
                s.add(contract)

                item_models: list[CommercialContractItemModel] = []
                for it in dto.items:
                    prod = s.get(ProductModel, it.product_id)
                    if prod is None or prod.deleted_at is not None:
                        raise EntityNotFoundError("Produto não encontrado para item do contrato.")
                    _require_active(prod)
                    qty = parse_quantity(it.committed_quantity, exact=True)
                    if qty <= ZERO_QTY:
                        raise ValidationError("A quantidade contratada deve ser maior que zero.")
                    agreed = None
                    if it.agreed_unit_price is not None:
                        agreed = parse_decimal(it.agreed_unit_price, exact=True)
                        if agreed < Decimal("0.00"):
                            raise ValidationError("O preço unitário acordado não pode ser negativo.")
                    unit = (it.unit or prod.default_unit or "un.").strip()[:30]
                    if prod.default_unit and unit.lower() != prod.default_unit.strip().lower():
                        # E12: em outra unidade, nenhuma venda conseguia cumprir o contrato.
                        raise ValidationError(
                            f"A unidade do contrato ({unit}) deve ser a do produto {prod.name} ({prod.default_unit})."
                        )
                    unit = _spelled_as(prod, unit)
                    im = CommercialContractItemModel(
                        id=str(uuid4()),
                        created_at=now,
                        updated_at=now,
                        deleted_at=None,
                        version=1,
                        device_id=coordinator.device_id,
                        sync_status=SyncStatus.LOCAL_ONLY.value,
                        contract_id=contract.id,
                        product_id=prod.id,
                        committed_quantity=qty,
                        delivered_quantity=ZERO_QTY,
                        unit=unit,
                        agreed_unit_price=agreed,
                        notes=(it.notes or "").strip() or None,
                    )
                    s.add(im)
                    item_models.append(im)

                s.flush()
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="CommercialContract",
                    entity_id=contract.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "buyer_id": buyer.id,
                        "contract_code": contract.contract_code,
                        "title": contract.title,
                        "items_count": len(item_models),
                    },
                    session=s,
                )
                s.commit()
                return self._build_contract_dto(s, contract, item_models)
            except Exception:
                s.rollback()
                raise

    def record_item_delivery(
        self,
        contract_item_id: str,
        delivered_quantity: Decimal | str,
        *,
        notes: str = "",
    ) -> CommercialContractDTO:
        """Registra entrega parcial/total cumprida para um item de contrato (sem baixar estoque duas vezes)."""
        SessionContext.require_permission(Permission.SALES_WRITE)
        qty = parse_quantity(delivered_quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade entregue no contrato deve ser maior que zero.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                item = s.execute(
                    select(CommercialContractItemModel).where(
                        CommercialContractItemModel.id == contract_item_id,
                        CommercialContractItemModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if item is None:
                    raise EntityNotFoundError("Item de contrato não encontrado.")

                contract = s.get(CommercialContractModel, item.contract_id)
                if contract is None or contract.deleted_at is not None:
                    raise EntityNotFoundError("Contrato não encontrado.")
                if contract.status == ContractStatus.CANCELLED.value:
                    raise ValidationError("Não é possível registrar entrega em contrato cancelado.")
                if contract.status == ContractStatus.PROPOSAL.value:
                    raise ValidationError("Este contrato ainda é uma proposta. Só contrato ativo recebe entrega.")

                committed = Decimal(str(item.committed_quantity)).quantize(Decimal("0.001"))
                current_del = Decimal(str(item.delivered_quantity)).quantize(Decimal("0.001"))
                new_del = (current_del + qty).quantize(Decimal("0.001"))
                # A05 (R1): o cumprimento manual não pode ocupar o que já está comprometido com vendas
                # vinculadas (saldo P); só cabe no disponível D = C − F − P.
                from coopera.application.contract_fulfillment_service import (
                    ContractFulfillmentService,
                )

                bal = ContractFulfillmentService._compute_balances(s, item)
                if bal.pending_commitment_quantity > ZERO_QTY and qty > bal.available_quantity:
                    raise ValidationError(
                        f"A entrega manual ({format_quantity(qty, item.unit)}) excede o disponível do contrato "
                        f"({format_quantity(bal.available_quantity, item.unit)}); "
                        f"{format_quantity(bal.pending_commitment_quantity, item.unit)} "
                        "já estão comprometidos com vendas vinculadas e serão cumpridos pelo aceite das entregas."
                    )
                if new_del > committed:
                    raise ValidationError(
                        f"A entrega acumulada ({format_quantity(new_del, item.unit)}) excede a meta contratada "
                        f"({format_quantity(committed, item.unit)})."
                    )

                now = utc_now()
                item.delivered_quantity = new_del
                item.updated_at = now
                item.version += 1
                if notes.strip():
                    item.notes = notes.strip()

                all_items = s.execute(
                    select(CommercialContractItemModel).where(
                        CommercialContractItemModel.contract_id == contract.id,
                        CommercialContractItemModel.deleted_at.is_(None),
                    )
                ).scalars().all()
                if all(
                    Decimal(str(it.delivered_quantity)) >= Decimal(str(it.committed_quantity))
                    for it in all_items
                ):
                    contract.status = ContractStatus.FULFILLED.value
                    contract.updated_at = now
                    contract.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="CommercialContractItem",
                    entity_id=item.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "contract_id": contract.id,
                        "added_quantity": str(qty),
                        "new_delivered_quantity": str(new_del),
                        "contract_status": contract.status,
                    },
                    session=s,
                )
                s.commit()
                return self._build_contract_dto(s, contract, list(all_items))
            except Exception:
                s.rollback()
                raise

    def list_contracts(
        self,
        *,
        status: str | None = None,
        buyer_id: str | None = None,
    ) -> list[CommercialContractDTO]:
        """Lista contratos comerciais com progresso calculado."""
        SessionContext.require_any_permission(Permission.SALES_READ, Permission.REPORT_VIEW)
        with self._create_session() as s:
            stmt = select(CommercialContractModel).where(CommercialContractModel.deleted_at.is_(None))
            if status:
                stmt = stmt.where(CommercialContractModel.status == status)
            if buyer_id:
                stmt = stmt.where(CommercialContractModel.buyer_id == buyer_id)
            stmt = stmt.order_by(CommercialContractModel.start_date.desc())
            contracts = s.execute(stmt).scalars().all()
            out: list[CommercialContractDTO] = []
            for c in contracts:
                items = s.execute(
                    select(CommercialContractItemModel).where(
                        CommercialContractItemModel.contract_id == c.id,
                        CommercialContractItemModel.deleted_at.is_(None),
                    )
                ).scalars().all()
                out.append(self._build_contract_dto(s, c, list(items)))
            return out

    def create_member_commitment(
        self,
        dto: MemberSupplyCommitmentCreateDTO,
    ) -> MemberSupplyCommitmentDTO:
        """Registra oferta/previsão de entrega de um cooperado (F29)."""
        SessionContext.require_any_permission(Permission.SALES_WRITE, Permission.PRODUCTION_WRITE)
        qty = parse_quantity(dto.expected_quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade prevista pelo cooperado deve ser maior que zero.")
        try:
            status = SupplyCommitmentStatus(dto.status)
        except ValueError as exc:
            raise ValidationError("Situação de compromisso de oferta inválida.") from exc

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                member = s.get(MemberModel, dto.member_id)
                if member is None or member.deleted_at is not None:
                    raise EntityNotFoundError("Cooperado não encontrado.")
                prod = s.get(ProductModel, dto.product_id)
                if prod is None or prod.deleted_at is not None:
                    raise EntityNotFoundError("Produto não encontrado.")
                if not member.is_active:
                    raise ValidationError(f"O cooperado '{member.name}' está inativo. Reative-o em Cooperados.")
                _require_active(prod)
                contract_title = None
                if dto.contract_id:
                    c = s.get(CommercialContractModel, dto.contract_id)
                    if c is None or c.deleted_at is not None:
                        raise EntityNotFoundError("Contrato vinculado não encontrado.")
                    contract_title = c.title
                    if c.status == ContractStatus.CANCELLED.value:
                        raise ValidationError("Este contrato foi cancelado e não recebe ofertas.")
                    if c.status == ContractStatus.FULFILLED.value:
                        raise ValidationError("Este contrato já foi cumprido e não recebe mais ofertas.")
                    if s.scalar(
                        select(CommercialContractItemModel.id).where(
                            CommercialContractItemModel.contract_id == c.id,
                            CommercialContractItemModel.product_id == prod.id,
                            CommercialContractItemModel.deleted_at.is_(None),
                        ).limit(1)
                    ) is None:
                        raise ValidationError(f"O produto '{prod.name}' não está neste contrato.")

                unit = _spelled_as(prod, ((dto.unit or "").strip() or prod.default_unit or "un.")[:30])
                now = utc_now()
                row = MemberSupplyCommitmentModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    contract_id=dto.contract_id,
                    member_id=member.id,
                    product_id=prod.id,
                    expected_date=dto.expected_date,
                    expected_quantity=qty,
                    unit=unit,
                    status=status.value,
                    notes=(dto.notes or "").strip() or None,
                    recorded_by=operator_name,
                )
                s.add(row)
                s.flush()

                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="MemberSupplyCommitment",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "member_id": member.id,
                        "product_id": prod.id,
                        "expected_quantity": str(qty),
                        "unit": unit,
                        "contract_id": dto.contract_id,
                    },
                    session=s,
                )
                s.commit()
                return MemberSupplyCommitmentDTO(
                    id=row.id,
                    contract_id=row.contract_id,
                    contract_title=contract_title,
                    member_id=row.member_id,
                    member_name=member.name,
                    product_id=row.product_id,
                    product_name=prod.name,
                    expected_date=row.expected_date,
                    expected_quantity=qty,
                    unit=row.unit,
                    status=row.status,
                    notes=row.notes,
                )
            except Exception:
                s.rollback()
                raise

    def list_member_commitments(
        self,
        *,
        contract_id: str | None = None,
        product_id: str | None = None,
    ) -> list[MemberSupplyCommitmentDTO]:
        """Lista compromissos de oferta previstos pelos cooperados."""
        SessionContext.require_any_permission(
            Permission.SALES_READ, Permission.PRODUCTION_READ, Permission.REPORT_VIEW
        )
        with self._create_session() as s:
            stmt = select(MemberSupplyCommitmentModel).where(
                MemberSupplyCommitmentModel.deleted_at.is_(None)
            )
            if contract_id:
                stmt = stmt.where(MemberSupplyCommitmentModel.contract_id == contract_id)
            if product_id:
                stmt = stmt.where(MemberSupplyCommitmentModel.product_id == product_id)
            stmt = stmt.order_by(MemberSupplyCommitmentModel.expected_date.asc())
            rows = s.execute(stmt).scalars().all()
            out: list[MemberSupplyCommitmentDTO] = []
            for r in rows:
                m = s.get(MemberModel, r.member_id)
                p = s.get(ProductModel, r.product_id)
                c = s.get(CommercialContractModel, r.contract_id) if r.contract_id else None
                out.append(
                    MemberSupplyCommitmentDTO(
                        id=r.id,
                        contract_id=r.contract_id,
                        contract_title=c.title if c else None,
                        member_id=r.member_id,
                        member_name=m.name if m else r.member_id[:8],
                        product_id=r.product_id,
                        product_name=p.name if p else r.product_id[:8],
                        expected_date=r.expected_date,
                        expected_quantity=Decimal(str(r.expected_quantity)).quantize(Decimal("0.001")),
                        unit=r.unit,
                        status=r.status,
                        notes=r.notes,
                    )
                )
            return out

    def get_supply_overview(
        self,
        start_date: date,
        end_date: date,
    ) -> list[ProductSupplyBalanceDTO]:
        """Compara por produto o que falta entregar, o que há no armazém e o que ainda vai chegar (F29).

        Decisão do responsável pelo produto (23/12/2026):
            Saldo = no armazém + oferta prevista que ainda não chegou − falta entregar
        - Falta entregar: contratado − cumprido − o que já saiu em venda vinculada e espera o aceite, mais o que
          foi vendido fora de contrato para entregar em partes e ainda não saiu.
        - No armazém: estoque próprio + custódia de hoje. Reservas não são descontadas.
        - Oferta prevista: compromissos do período menos o que o mesmo cooperado já entregou deles.
        """
        SessionContext.require_any_permission(
            Permission.SALES_READ, Permission.PRODUCTION_READ, Permission.REPORT_VIEW
        )
        with self._create_session() as s:
            # X-16 (27/12/2026): "KG" e "kg" são a mesma unidade; em chaves separadas, o estoque contava duas vezes.
            remaining: dict[tuple[str, str], Decimal] = {}
            spelling: dict[tuple[str, str], str] = {}

            def same_unit(product_id: str, unit: str) -> tuple[str, str]:
                key = _supply_key(product_id, unit)
                spelling.setdefault(key, unit)
                return key

            c_items = s.execute(
                select(CommercialContractItemModel)
                .join(CommercialContractModel, CommercialContractModel.id == CommercialContractItemModel.contract_id)
                .where(
                    CommercialContractItemModel.deleted_at.is_(None),
                    CommercialContractModel.deleted_at.is_(None),
                    CommercialContractModel.status == ContractStatus.ACTIVE.value,
                )
            ).scalars().all()
            for it in c_items:
                missing = _qty(it.committed_quantity) - _qty(it.delivered_quantity) - on_the_way_for_contract_item(s, it.id)
                key = same_unit(it.product_id, it.unit)
                remaining[key] = remaining.get(key, ZERO_QTY) + max(ZERO_QTY, missing)
            for (product_id, unit), promised in promised_by_product(s, linked=False).items():
                key = same_unit(product_id, unit)
                remaining[key] = remaining.get(key, ZERO_QTY) + promised

            receivings = s.execute(
                select(ReceivingModel)
                .where(
                    ReceivingModel.deleted_at.is_(None),
                    ReceivingModel.status.in_(
                        [ReceivingStatus.ACCEPTED.value, ReceivingStatus.PARTIALLY_ACCEPTED.value]
                    ),
                    ReceivingModel.accepted_quantity.is_not(None),
                )
                .order_by(ReceivingModel.occurred_on, ReceivingModel.created_at)
            ).scalars().all()
            planned = self._planned_still_to_come(s, receivings, start_date, end_date)
            recent = {same_unit(r.product_id, r.unit) for r in receivings if start_date <= r.occurred_on <= end_date}

            result: list[ProductSupplyBalanceDTO] = []
            for key in {*remaining, *planned, *recent}:
                pid, folded = key
                p = s.get(ProductModel, pid)
                unit = _spelled_as(p, spelling.get(key, folded))
                rem = remaining.get(key, ZERO_QTY)
                coming = planned.get(key, ZERO_QTY)
                try:
                    in_stock = self.inventory_repo.get_balance_by_product(pid, session=s, unit=unit)
                except ValidationError:  # saída antiga sem unidade: o saldo não é conhecido
                    in_stock = None
                result.append(
                    ProductSupplyBalanceDTO(
                        product_id=pid,
                        product_name=p.name if p else pid[:8],
                        unit=unit,
                        contracted_remaining=rem,
                        member_planned_supply=coming,
                        in_stock=in_stock,
                        supply_gap=None if in_stock is None else in_stock + coming - rem,
                    )
                )
            result.sort(key=lambda x: (x.product_name.casefold(), x.unit))
            return result

    @staticmethod
    def _planned_still_to_come(
        s: Session, receivings: Sequence[ReceivingModel], start_date: date, end_date: date
    ) -> dict[tuple[str, str], Decimal]:
        """Compromissos previstos entre as datas, menos o que o cooperado já entregou deles.

        O compromisso não tem baixa própria, então cada entrega aceita abate o mais antigo do mesmo
        cooperado e produto, registrado até o dia dela e com atraso de no máximo ``LATE_SUPPLY_DAYS`` dias.
        """
        rows = s.execute(
            select(MemberSupplyCommitmentModel)
            .where(
                MemberSupplyCommitmentModel.deleted_at.is_(None),
                MemberSupplyCommitmentModel.status.in_(
                    [SupplyCommitmentStatus.PLANNED.value, SupplyCommitmentStatus.CONFIRMED.value]
                ),
            )
            .order_by(MemberSupplyCommitmentModel.expected_date, MemberSupplyCommitmentModel.created_at)
        ).scalars().all()
        left = {row.id: _qty(row.expected_quantity) for row in rows}
        registered = {row.id: _local_day(row.created_at) for row in rows}
        for receiving in receivings:
            arrived = _qty(receiving.accepted_quantity)
            for row in rows:
                if (
                    row.member_id == receiving.member_id
                    and _supply_key(row.product_id, row.unit) == _supply_key(receiving.product_id, receiving.unit)
                    and registered[row.id] <= receiving.occurred_on
                    and row.expected_date >= receiving.occurred_on - timedelta(days=LATE_SUPPLY_DAYS)
                ):
                    used = min(arrived, left[row.id])
                    left[row.id] -= used
                    arrived -= used
        planned: dict[tuple[str, str], Decimal] = {}
        for row in rows:
            if start_date <= row.expected_date <= end_date:
                key = _supply_key(row.product_id, row.unit)
                planned[key] = planned.get(key, ZERO_QTY) + left[row.id]
        return planned
