# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Autorização Comercial de Custódia (I3 — §5.3 / CND02).

Permite liberar explicitamente uma quantidade de estoque em custódia (`CUSTODY`)
para o regime comercializável (`OWN`), gerando atomicamente na mesma transação
`BEGIN IMMEDIATE` dois movimentos pareados (`EXIT_CUSTODY_RELEASE` em `CUSTODY`
e `ENTRY_CUSTODY_RELEASE` em `OWN`), preservando o saldo físico total invariante.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.dtos import (
    CustodyAuthorizationCreateDTO,
    CustodyAuthorizationDTO,
    ReleaseElsewhereDTO,
)
from coopera.application.fixation_rules import end_fixations, fixations_of_authorization
from coopera.application.lot_quality import reports_by_lot
from coopera.application.origin_rules import origin_balance, sales_using_release
from coopera.application.session_context import SessionContext
from coopera.application.stock_on_date import refuse_exit_before_the_goods
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.custody import custody_key, releasable, releasable_since
from coopera.domain.entities import InventoryMovement, utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.stock_notes import release_document_and_owner, release_note
from coopera.domain.value_objects import (
    AuditAction,
    CustodyAuthorizationStatus,
    MovementType,
    Permission,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CustodyAuthorizationModel,
    MemberModel,
    ProductModel,
    ReceivingModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository
from coopera.utils.formatting import format_count, format_date, format_quantity, plural
from coopera.utils.validators import parse_quantity

ZERO_QTY = Decimal("0.000")


class CustodyAuthorizationService:
    """Liberação e revogação rastreável de saldo em custódia para comercialização."""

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
    def _to_dto(row: CustodyAuthorizationModel) -> CustodyAuthorizationDTO:
        return CustodyAuthorizationDTO(
            id=row.id,
            command_id=row.command_id,
            member_id=row.member_id,
            product_id=row.product_id,
            receiving_id=row.receiving_id,
            quantity=Decimal(str(row.quantity)).quantize(Decimal("0.001")),
            unit=row.unit,
            authorization_date=row.authorization_date,
            status=CustodyAuthorizationStatus(row.status),
            document_reference=row.document_reference,
            notes=row.notes,
            authorized_by=row.authorized_by,
            revoked_reason=row.revoked_reason,
            exit_movement_id=row.exit_movement_id,
            entry_movement_id=row.entry_movement_id,
        )

    @staticmethod
    def ensure_lot_quality_not_rejected(
        s: Session,
        *,
        member_id: str,
        product_id: str,
        receiving_id: str | None,
        blocked: str = "a liberação da custódia para venda está bloqueada",
    ) -> None:
        """A06 (Inc 122): lote com laudo reprovado não sai da custódia para venda.

        Inc 171: a fixação de preço usa a mesma regra (``blocked`` diz o que ficou bloqueado).

        Cada lote é um recebimento do cooperado/produto; laudos sem recebimento, mas com o
        cooperado, formam um lote "geral". Vale o laudo mais recente de cada lote
        (:func:`reports_by_lot`), de modo que revisar o veredito no laudo (auditado) ou
        registrar nova inspeção libera o lote.
        Com recebimento informado, só aquele lote conta; sem recebimento, qualquer lote do
        cooperado/produto cujo laudo mais recente seja REPROVADO bloqueia a autorização.
        DECISÃO (11/12/2026, responsável pelo produto: "Só Reprovado bloqueia"): CONDITIONAL e
        PENDING não bloqueiam. DECISÃO (11/12/2026, responsável pelo produto: "Manter sem bloqueio"):
        venda de estoque próprio (OWN) com laudo reprovado não é bloqueada.
        """
        reports = reports_by_lot(s, member_id, product_id)
        for lot in reports.rejected(receiving_id):
            which = ""
            if lot is not None:
                row = reports.deliveries[lot]
                quantity = row.net_quantity if row.accepted_quantity is None else row.accepted_quantity
                which = f" (entrega de {format_date(row.occurred_on)}, {format_quantity(quantity, row.unit)})"
            raise ValidationError(
                f"Lote com laudo de qualidade reprovado{which}: {blocked}. Se o produto voltou para o cooperado, estorne a "
                "entrega. Se ele foi aprovado depois, mude o veredito do laudo (fica registrado na auditoria) ou registre "
                "outro laudo da mesma entrega."
            )

    @staticmethod
    def _ensure_member_balance(
        s: Session, member: MemberModel, product: ProductModel, unit: str, qty: Decimal, receiving_id: str | None,
        day: date,
    ) -> None:
        """C1 (22/12/2026): só sai da custódia o que está guardado em nome do próprio cooperado.

        X-08 (27/12/2026): e o que já estava lá na data da liberação. O saldo do produto naquele dia não basta: ele
        inclui o que é dos outros cooperados.
        """
        repo = ReceivingRepository(session=s)
        scope = {"member_id": member.id, "product_id": product.id}
        # S-01 (24/12/2026): a liberação de outra estação que pode ser deste cooperado conta contra ele.
        in_doubt = repo.releases_from_other_stations(**scope, in_doubt=True)
        lots = repo.accepted_lots(suspended=repo.under_review(), **scope)
        releases = [*repo.active_releases(**scope), *in_doubt]
        key = custody_key(member.id, product.id, unit)
        free = releasable(lots, releases, key, receiving_id)
        if qty > free:
            where = " nesta entrega" if receiving_id is not None else ""
            raise ValidationError(
                f"Saldo em custódia insuficiente para liberar {format_quantity(qty, unit)}: {member.name} "
                f"tem {format_quantity(free, unit)} de {product.name} em custódia{where}."
                + (
                    " Outra estação liberou este produto, e o nome na liberação não identifica um só cooperado. "
                    "Libere na estação que registrou essa liberação."
                    if in_doubt else ""
                )
            )
        at_the_time, when = releasable_since(lots, releases, key, day)
        if qty > at_the_time:
            raise ValidationError(
                f"Não é possível liberar {format_quantity(qty, unit)} com a data de {format_date(day)}: em "
                f"{format_date(when)} {member.name} tinha {format_quantity(at_the_time, unit)} de {product.name} em "
                "custódia. O produto de outro cooperado não conta. Confira a data: a liberação só vale a partir da entrega."
            )

    def authorize_release(self, dto: CustodyAuthorizationCreateDTO) -> CustodyAuthorizationDTO:
        """Libera quantidade explícita de `CUSTODY` → `OWN` com idempotência e atomicidade."""
        SessionContext.require_permission(Permission.INVENTORY_WRITE)
        SessionContext.require_permission(Permission.SALES_WRITE)

        cmd_id = (dto.command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de autorização é obrigatório.")
        doc_ref = (dto.document_reference or "").strip()
        if not doc_ref:
            raise ValidationError("Informe o documento de referência da autorização comercial de custódia.")
        check_money_date(dto.authorization_date, date.today(), what="da liberação")
        qty = parse_quantity(dto.quantity, exact=True)
        if qty <= ZERO_QTY:
            raise ValidationError("A quantidade autorizada deve ser maior que zero.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                prior = s.execute(
                    select(CustodyAuthorizationModel).where(
                        CustodyAuthorizationModel.command_id == cmd_id,
                        CustodyAuthorizationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if (
                        prior.product_id != dto.product_id
                        or prior.member_id != dto.member_id
                        or Decimal(str(prior.quantity)).quantize(Decimal("0.001")) != qty
                    ):
                        raise ValidationError("O identificador da autorização já foi usado com outros dados.")
                    return self._to_dto(prior)

                member = s.get(MemberModel, dto.member_id)
                if member is None or member.deleted_at is not None:
                    raise EntityNotFoundError("Cooperado não encontrado para autorização de custódia.")

                product = s.get(ProductModel, dto.product_id)
                if product is None or product.deleted_at is not None:
                    raise EntityNotFoundError("Produto não encontrado para autorização de custódia.")

                unit = (dto.unit or product.default_unit).strip()
                if unit.lower() != product.default_unit.strip().lower():
                    raise ValidationError("A unidade da autorização deve corresponder à unidade padrão do produto.")

                if dto.receiving_id is not None:
                    rec = s.get(ReceivingModel, dto.receiving_id)
                    if rec is None or rec.deleted_at is not None or rec.member_id != member.id or rec.product_id != product.id:
                        raise ValidationError("Recebimento informado não pertence ao cooperado/produto da autorização.")
                    # A entrega pode vir datada de amanhã (folga de relógio entre estações); a liberação dela
                    # leva a mesma data (X-07, 27/12/2026), senão a custódia fica negativa hoje.
                    check_money_date(
                        dto.authorization_date, date.today(), what="da liberação",
                        not_before=rec.occurred_on, not_before_label="da entrega",
                    )

                self.ensure_lot_quality_not_rejected(
                    s, member_id=member.id, product_id=product.id, receiving_id=dto.receiving_id
                )

                self._ensure_member_balance(s, member, product, unit, qty, dto.receiving_id, dto.authorization_date)

                # Segunda trava: liberação feita em outra estação só aparece aqui nos movimentos.
                custody_bal = self.inventory_repo.get_balance_by_product(
                    product.id, session=s, unit=unit, custody_regime="CUSTODY"
                )
                if custody_bal < qty:
                    raise ValidationError(
                        f"Saldo em custódia insuficiente para liberar {format_quantity(qty, unit)} "
                        f"(disponível em custódia: {format_quantity(custody_bal, unit)})."
                    )
                refuse_exit_before_the_goods(
                    self.inventory_repo, s, product_id=product.id, product_name=product.name, unit=unit,
                    quantity=qty, day=dto.authorization_date, custody_regime="CUSTODY",
                )

                now = utc_now()
                auth_id = str(uuid4())

                exit_mov = InventoryMovement(
                    product_id=product.id,
                    movement_type=MovementType.EXIT_CUSTODY_RELEASE,
                    quantity=qty,
                    unit=unit,
                    movement_date=dto.authorization_date,
                    reference_type="CUSTODY_AUTHORIZATION",
                    reference_id=auth_id,
                    notes=release_note(doc_ref, member.name, member.id),
                    responsible_user=operator_name,
                    custody_regime="CUSTODY",
                )
                exit_mov.validate()
                saved_exit = self.inventory_repo.add_movement(exit_mov, commit=False, session=s)

                entry_mov = InventoryMovement(
                    product_id=product.id,
                    movement_type=MovementType.ENTRY_CUSTODY_RELEASE,
                    quantity=qty,
                    unit=unit,
                    movement_date=dto.authorization_date,
                    reference_type="CUSTODY_AUTHORIZATION",
                    reference_id=auth_id,
                    notes=f"Entrada comercializável por autorização de custódia ({doc_ref}) — {member.name}",
                    responsible_user=operator_name,
                    custody_regime="OWN",
                )
                entry_mov.validate()
                saved_entry = self.inventory_repo.add_movement(entry_mov, commit=False, session=s)

                row = CustodyAuthorizationModel(
                    id=auth_id,
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    command_id=cmd_id,
                    member_id=member.id,
                    product_id=product.id,
                    receiving_id=dto.receiving_id,
                    quantity=qty,
                    unit=unit,
                    authorization_date=dto.authorization_date,
                    status=CustodyAuthorizationStatus.ACTIVE.value,
                    document_reference=doc_ref,
                    notes=(dto.notes or "").strip() or None,
                    authorized_by=operator_name,
                    exit_movement_id=saved_exit.id,
                    entry_movement_id=saved_entry.id,
                )
                s.add(row)
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="CustodyAuthorization",
                    entity_id=auth_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "member_id": member.id,
                        "product_id": product.id,
                        "quantity": str(qty),
                        "document_reference": doc_ref,
                    },
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def revoke_authorization(
        self,
        authorization_id: str,
        *,
        reason: str,
        revocation_date: date | None = None,
    ) -> CustodyAuthorizationDTO:
        """Revoga uma autorização ativa devolvendo o saldo livre `OWN` → `CUSTODY`."""
        SessionContext.require_permission(Permission.INVENTORY_WRITE)
        SessionContext.require_permission(Permission.SALES_WRITE)

        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValidationError("Informe o motivo da revogação da autorização de custódia.")
        if revocation_date is not None:
            check_money_date(revocation_date, date.today(), what="da revogação")
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    select(CustodyAuthorizationModel).where(
                        CustodyAuthorizationModel.id == authorization_id,
                        CustodyAuthorizationModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Autorização comercial de custódia não encontrada.")
                if row.status != CustodyAuthorizationStatus.ACTIVE.value:
                    raise ValidationError("Esta autorização comercial de custódia já foi revogada.")
                # Sem data informada, a liberação com data de amanhã é revogada nessa mesma data.
                rev_date = revocation_date or max(date.today(), row.authorization_date)
                if rev_date < row.authorization_date:
                    raise ValidationError(
                        f"A revogação não pode ser anterior à liberação, que é de {format_date(row.authorization_date)}."
                    )
                self._ensure_not_an_origin(s, row)
                end_fixations(
                    s,
                    fixations_of_authorization(s, row.id),
                    subject="Esta liberação",
                    then="revogue",
                    note=f"Liberação revogada: {clean_reason}",
                    audit_repo=self.audit_repo,
                    user=operator_name,
                    user_id=operator_id,
                )

                qty = Decimal(str(row.quantity)).quantize(Decimal("0.001"))
                own_bal = self.inventory_repo.get_balance_by_product(
                    row.product_id, session=s, unit=row.unit, custody_regime="OWN"
                )
                reserved = self.inventory_repo.get_active_reserved_by_product(row.product_id, session=s)
                free_own = (own_bal - reserved).quantize(Decimal("0.001"))
                if free_own < qty:
                    raise ValidationError(
                        "Não é possível revogar a autorização: parte do saldo liberado já foi vendida ou reservada."
                    )
                product = s.get(ProductModel, row.product_id)
                refuse_exit_before_the_goods(
                    self.inventory_repo, s, product_id=row.product_id,
                    product_name=product.name if product else "produto", unit=row.unit, quantity=qty, day=rev_date,
                )

                exit_own = InventoryMovement(
                    product_id=row.product_id,
                    movement_type=MovementType.EXIT_CUSTODY_RELEASE,
                    quantity=qty,
                    unit=row.unit,
                    movement_date=rev_date,
                    reference_type="CUSTODY_AUTHORIZATION_REVOKE",
                    reference_id=row.id,
                    notes=f"Revogação de autorização de custódia: {clean_reason}",
                    responsible_user=operator_name,
                    custody_regime="OWN",
                )
                exit_own.validate()
                self.inventory_repo.add_movement(exit_own, commit=False, session=s)

                entry_cust = InventoryMovement(
                    product_id=row.product_id,
                    movement_type=MovementType.ENTRY_CUSTODY_RELEASE,
                    quantity=qty,
                    unit=row.unit,
                    movement_date=rev_date,
                    reference_type="CUSTODY_AUTHORIZATION_REVOKE",
                    reference_id=row.id,
                    notes=f"Retorno à custódia por revogação de autorização: {clean_reason}",
                    responsible_user=operator_name,
                    custody_regime="CUSTODY",
                )
                entry_cust.validate()
                self.inventory_repo.add_movement(entry_cust, commit=False, session=s)

                row.status = CustodyAuthorizationStatus.REVOKED.value
                row.revoked_reason = clean_reason
                row.updated_at = utc_now()
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="CustodyAuthorization",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"status": row.status, "reason": clean_reason},
                    session=s,
                )
                result = self._to_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    @staticmethod
    def _ensure_not_an_origin(s: Session, row: CustodyAuthorizationModel) -> None:
        """R3 e R4 (23/12/2026): revogar o que já foi vendido criava produto guardado que não existe mais."""
        balance = origin_balance(s, row.member_id, row.product_id)
        used = balance.used.get(row.id, ZERO_QTY)
        way_out = (
            "Se foi engano, abra a venda em Vendas → Entregas → Origem do Produto, use \"Retirar Origem\" e depois "
            "revogue."
        )
        if used > ZERO_QTY:
            sales = sales_using_release(s, row.id)
            shown = "; ".join(f"{format_date(day)}, {buyer}" for day, buyer in sales[:3])
            more = f" e mais {format_count(len(sales) - 3)}" if len(sales) > 3 else ""
            raise ValidationError(
                f"Esta liberação não pode ser revogada: {format_quantity(used, row.unit)} dela já são origem de "
                f"{format_count(len(sales))} {plural(len(sales), 'venda', 'vendas')} ({shown}{more}). {way_out}"
            )
        if balance.used_without_release > ZERO_QTY and balance.left_without(row.id) < ZERO_QTY:
            raise ValidationError(
                f"Esta liberação não pode ser revogada: {format_quantity(balance.used_without_release, row.unit)} do "
                f"cooperado já são origem de venda pelo preço fixado na entrega e dependem dela. {way_out}"
            )

    def list_releases_elsewhere(self) -> list[ReleaseElsewhereDTO]:
        """Liberações feitas em outra estação, da mais nova para a mais antiga.

        A autorização fica só na estação que a registrou. O que aparece aqui é refeito pelas movimentações de
        estoque, e serve para fixar o preço na Sede (25/12/2026).
        """
        SessionContext.require_any_permission(Permission.INVENTORY_READ, Permission.SALES_READ)
        with self._create_session() as s:
            result = []
            for release in ReceivingRepository(session=s).releases_elsewhere():
                document, owner = release_document_and_owner(release.notes)
                result.append(ReleaseElsewhereDTO(
                    id=release.id, product_id=release.product_id, quantity=release.quantity, unit=release.unit,
                    authorization_date=release.released_on, document_reference=document, owner_name=owner,
                    member_ids=tuple(sorted(release.owners)),
                ))
            return sorted(result, key=lambda row: (row.authorization_date, row.id), reverse=True)

    def list_authorizations(
        self,
        *,
        product_id: str | None = None,
        member_id: str | None = None,
        status: CustodyAuthorizationStatus | None = None,
    ) -> list[CustodyAuthorizationDTO]:
        SessionContext.require_any_permission(Permission.INVENTORY_READ, Permission.SALES_READ)
        with self._create_session() as s:
            stmt = select(CustodyAuthorizationModel).where(
                CustodyAuthorizationModel.deleted_at.is_(None)
            )
            if product_id is not None:
                stmt = stmt.where(CustodyAuthorizationModel.product_id == product_id)
            if member_id is not None:
                stmt = stmt.where(CustodyAuthorizationModel.member_id == member_id)
            if status is not None:
                stmt = stmt.where(CustodyAuthorizationModel.status == status.value)
            stmt = stmt.order_by(
                CustodyAuthorizationModel.authorization_date.desc(),
                CustodyAuthorizationModel.created_at.desc(),
            )
            return [self._to_dto(r) for r in s.execute(stmt).scalars().all()]
