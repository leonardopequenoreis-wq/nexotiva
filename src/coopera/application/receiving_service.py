# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Casos de uso de recebimento físico em custódia."""

from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from html import escape
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.export_service import ExportService, validate_safe_export_path
from coopera.application.fixation_rules import (
    end_fixations,
    fixations_of_receiving,
    fixed_quantity_of_member,
)
from coopera.application.ports.pdf_renderer import PdfRendererProtocol
from coopera.application.receiving_contracts import (
    CustodyDifferenceDTO,
    CustodyPositionDTO,
    CustodyProductTotalDTO,
    OriginDTO,
    ReceivingDecisionDTO,
    ReceivingDTO,
    ReceivingProposalDTO,
    receiving_text,
    receiving_uuid,
)
from coopera.application.receiving_stock import (
    align_receiving_stock,
    movement_of_receiving,
    receiving_movement_id,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.domain.custody import (
    allocate_releases,
    release_blocking_reversal,
    reversal_blocked_since,
)
from coopera.domain.entities import InventoryMovement
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.receiving import (
    LATE_ENTRY_DAYS,
    ReceivingStatus,
    decision_status,
    net_quantity,
    receiving_quantity,
    requires_late_reason,
)
from coopera.domain.value_objects import AuditAction, MovementType, Permission
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    MemberModel,
    ProductionOriginModel,
    ProductModel,
    ReceivingModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.receiving_repo import ReceivingRepository
from coopera.utils.formatting import format_date, format_quantity


def _today() -> date:
    """Dia do lançamento nesta estação (ponto único, para os testes fixarem o relógio)."""
    return date.today()


class ReceivingService:
    def __init__(self, pdf_renderer: PdfRendererProtocol | None = None):
        self.pdf_renderer = pdf_renderer

    @staticmethod
    def _dto(
        row: ReceivingModel,
        *,
        has_conflict: bool = False,
        has_correction_conflict: bool = False,
        released: Decimal = Decimal("0.000"),
    ) -> ReceivingDTO:
        return ReceivingDTO(
            id=row.id,
            status=ReceivingStatus(row.status),
            version=row.version,
            occurred_on=row.occurred_on,
            member_id=row.member_id,
            member_name=row.member_name,
            origin_description=row.origin_description,
            product_name=row.product_name,
            unit=row.unit,
            net_quantity=row.net_quantity,
            accepted_quantity=row.accepted_quantity,
            decision_by=row.decision_by,
            decision_at=row.decision_at,
            decision_reason=row.decision_reason,
            reversed_by=row.reversed_by,
            reversed_at=row.reversed_at,
            reversal_reason=row.reversal_reason,
            gross_quantity=row.gross_quantity,
            tare_quantity=row.tare_quantity,
            notes=row.notes,
            has_conflict=has_conflict,
            has_correction_conflict=has_correction_conflict,
            previous_receipt_id=row.previous_receipt_id,
            recorded_at=row.created_at,
            collected_by_id=row.collected_by_id,
            released_quantity=released,
            product_id=row.product_id,
        )

    @staticmethod
    def _released_by_lot(
        repo: ReceivingRepository,
        suspended: set[str],
        *,
        member_id: str | None = None,
        product_id: str | None = None,
    ) -> dict[str, Decimal]:
        """Quanto de cada entrega já foi liberado, no cooperado e produto pedidos (ou em todos)."""
        scope = {"member_id": member_id, "product_id": product_id}
        releases = repo.active_releases(**scope)
        if not releases:
            return {}
        return allocate_releases(repo.accepted_lots(suspended=suspended, **scope), releases).by_lot

    @staticmethod
    def _audit(
        repo: ReceivingRepository,
        entity: str,
        entity_id: str,
        action: AuditAction,
        details: dict[str, str],
    ) -> None:
        AuditRepository(session=repo.session).log(
            action=action,
            entity_name=entity,
            entity_id=entity_id,
            user=SessionContext.get_current_username(),
            user_id=SessionContext.get_current_user_id(),
            details=details,
            session=repo.session,
        )

    @staticmethod
    def _active_member(repo: ReceivingRepository, member_id: str, *, already_brought: bool = False) -> MemberModel:
        """``already_brought``: o produto já chegou, então quem foi inativado depois ainda conta (R26)."""
        member = repo.session.get(MemberModel, member_id)
        if member is None or member.deleted_at is not None or not (member.is_active or already_brought):
            raise ValidationError("Selecione um cooperado ativo.")
        return member

    @staticmethod
    def _get_row(repo: ReceivingRepository, receipt_id: str) -> ReceivingModel:
        row = repo.session.get(ReceivingModel, receiving_uuid(receipt_id))
        if row is None or row.deleted_at is not None:
            raise EntityNotFoundError("Recebimento não encontrado.")
        return row

    def create_origin(self, member_id: str, description: str) -> OriginDTO:
        SessionContext.require_permission(Permission.RECEIVING_SUBMIT)
        member_id = receiving_uuid(member_id)
        description = receiving_text(description, "Origem", 150, required=True)
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.mutation_coordinator.acquire_begin_immediate()
            self._active_member(repo, member_id)
            for existing in repo.list_origins(member_id):
                if existing.description.casefold() == description.casefold():
                    return OriginDTO(existing.id, member_id, existing.description)
            origin = ProductionOriginModel(
                id=str(uuid4()), member_id=member_id, description=description
            )
            repo.add_origin(origin)
            self._audit(
                repo, "ProductionOrigin", origin.id, AuditAction.CREATE, {"member_id": member_id}
            )
            result = OriginDTO(origin.id, member_id, description)
            session.commit()
            return result

    def list_origins(self, member_id: str) -> list[OriginDTO]:
        SessionContext.require_permission(Permission.RECEIVING_SUBMIT)
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            return [
                OriginDTO(row.id, row.member_id, row.description)
                for row in repo.list_origins(receiving_uuid(member_id))
            ]

    def submit_proposal(self, dto: ReceivingProposalDTO) -> ReceivingDTO:
        SessionContext.require_permission(Permission.RECEIVING_SUBMIT)
        for identifier in (
            dto.command_id,
            dto.receipt_id,
            dto.member_id,
            dto.origin_id,
            dto.product_id,
        ):
            receiving_uuid(identifier)
        unit = receiving_text(dto.unit, "Unidade", 30, required=True)
        notes = receiving_text(dto.notes, "Observação", 500)
        if type(dto.occurred_on) is not date:
            raise ValidationError("Informe a data da entrega.")
        today = _today()
        # Tolera um dia por diferença de fuso entre a coleta e esta estação.
        if dto.occurred_on > today + timedelta(days=1):
            raise ValidationError("A data da entrega não pode estar no futuro. Confira o ano.")
        net = net_quantity(
            dto.measurement_mode, dto.gross_quantity, dto.tare_quantity, dto.measured_quantity
        )
        data = asdict(replace(dto, unit=unit, notes=notes))
        for name in ("gross_quantity", "tare_quantity", "measured_quantity"):
            if data[name] is not None:
                data[name] = f"{data[name]:.3f}"
        digest = sha256(jcs_canonical_bytes(data)).hexdigest()
        actor = SessionContext.get_current_user_id() or ""
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.mutation_coordinator.acquire_begin_immediate()
            prior = session.scalar(
                select(ReceivingModel).where(ReceivingModel.proposal_command_id == dto.command_id)
            )
            if prior is not None:
                if (
                    prior.collected_by_id != actor
                    or prior.proposal_digest != digest
                    or prior.deleted_at is not None
                ):
                    raise ValidationError("O identificador da proposta já foi utilizado.")
                return self._dto(prior, has_conflict=bool(repo.open_conflicts(prior.id)),
                                 has_correction_conflict=prior.id in repo.correction_conflicts())
            # D-07 ("Exigir observação"): só para registro novo. O reenvio idêntico acima continua
            # devolvendo o que já foi gravado, mesmo que o prazo tenha vencido depois.
            late = requires_late_reason(dto.occurred_on, today)
            if late and not notes:
                raise ValidationError(
                    f"A entrega é de {dto.occurred_on.strftime('%d/%m/%Y')}, mais de "
                    f"{LATE_ENTRY_DAYS} dias atrás. Para registrar, escreva na Observação o motivo "
                    "do atraso."
                )
            if session.get(ReceivingModel, dto.receipt_id) is not None:
                raise ValidationError("Já existe um recebimento com esse identificador.")
            if dto.previous_receipt_id is not None:
                previous = self._get_row(repo, dto.previous_receipt_id)
                if (
                    previous.member_id != dto.member_id
                    or repo.open_conflicts(previous.id)
                    or previous.status not in (ReceivingStatus.REJECTED, ReceivingStatus.REVERSED)
                ):
                    raise ValidationError(
                        "A correção exige entrega recusada ou estornada do mesmo cooperado."
                    )
                if (
                    not SessionContext.has_permission(Permission.RECEIVING_DECIDE)
                    and previous.collected_by_id != actor
                ):
                    raise EntityNotFoundError("Recebimento anterior não encontrado.")
                if existing := repo.correction_of(previous.id):
                    raise ValidationError(
                        f"Esta entrega já foi corrigida pelo recebimento {existing[:8]}. "
                        "Para nova correção, use esse recebimento."
                    )
                if repo.has_active_lineage(previous.id):
                    raise ValidationError("A linhagem desta entrega já possui outro recebimento ativo. Confira as correções antes de criar um novo ramo.")
            member = self._active_member(
                repo, dto.member_id, already_brought=dto.previous_receipt_id is not None
            )
            origin = session.get(ProductionOriginModel, dto.origin_id)
            if origin is None or origin.member_id != member.id or origin.deleted_at is not None:
                raise ValidationError("Selecione uma origem cadastrada para esse cooperado.")
            product = session.get(ProductModel, dto.product_id)
            if product is None or product.deleted_at is not None or not product.is_active:
                raise ValidationError("Selecione um produto ativo.")
            if unit.casefold() != product.default_unit.strip().casefold():
                raise ValidationError(
                    "A unidade da entrega deve corresponder à unidade do produto."
                )
            row = ReceivingModel(
                id=dto.receipt_id,
                member_id=member.id,
                origin_id=origin.id,
                product_id=product.id,
                member_name=member.name,
                origin_description=origin.description,
                product_name=product.name,
                unit=product.default_unit.strip(),
                occurred_on=dto.occurred_on,
                measurement_mode=dto.measurement_mode,
                gross_quantity=dto.gross_quantity,
                tare_quantity=dto.tare_quantity,
                net_quantity=net,
                notes=notes,
                status=ReceivingStatus.PENDING.value,
                proposal_command_id=dto.command_id,
                proposal_digest=digest,
                collected_by_id=actor,
                previous_receipt_id=dto.previous_receipt_id,
            )
            repo.add_receipt(row)
            details = {"status": row.status}
            if late:
                details["registro_atrasado_dias"] = str((today - dto.occurred_on).days)
            self._audit(repo, "Receiving", row.id, AuditAction.CREATE, details)
            result = self._dto(row)
            session.commit()
            return result

    def confirm(self, dto: ReceivingDecisionDTO) -> ReceivingDTO:
        SessionContext.require_permission(Permission.RECEIVING_DECIDE)
        receiving_uuid(dto.command_id)
        reason = receiving_text(dto.reason, "Motivo", 500)
        if type(dto.expected_version) is not int or dto.expected_version < 1:
            raise ValidationError("A versão para conferência é inválida.")
        quantity = receiving_quantity(dto.accepted_quantity)
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.mutation_coordinator.acquire_begin_immediate()
            row = self._get_row(repo, dto.receipt_id)
            if repo.open_conflicts(row.id):
                raise ValidationError(
                    "Resolva o conflito de sincronização antes de conferir a entrega."
                )
            status = decision_status(row.net_quantity, quantity, reason)
            if row.decision_command_id == dto.command_id:
                if (
                    row.accepted_quantity != quantity
                    or (row.decision_reason or "") != reason
                    or row.decision_base_version != dto.expected_version
                ):
                    raise ValidationError(
                        "O identificador da decisão já foi utilizado com outros dados."
                    )
                corrections = repo.correction_conflicts()
                released = self._released_by_lot(
                    repo, corrections, member_id=row.member_id, product_id=row.product_id
                )
                return self._dto(
                    row,
                    has_correction_conflict=row.id in corrections,
                    released=released.get(row.id, Decimal("0.000")),
                )
            if quantity and row.id in repo.correction_conflicts():
                raise ValidationError("Há correções concorrentes da mesma entrega. Recuse ou estorne o registro duplicado antes da conferência.")
            if row.version != dto.expected_version or row.status != ReceivingStatus.PENDING:
                raise ValidationError("A entrega já foi conferida. Atualize a fila.")
            if session.scalar(
                select(ReceivingModel.id).where(
                    ReceivingModel.decision_command_id == dto.command_id
                )
            ):
                raise ValidationError("O identificador já pertence a outra decisão.")
            if quantity:
                self._active_member(repo, row.member_id, already_brought=True)
            repo.change_receipt(
                row,
                status=status.value,
                accepted_quantity=quantity,
                decision_command_id=dto.command_id,
                decision_base_version=dto.expected_version,
                decision_at=datetime.now(UTC),
                decision_by=SessionContext.get_current_username(),
                decision_reason=reason,
            )
            result = self._dto(row)
            if quantity > Decimal("0.000"):
                movement = InventoryMovement(
                    id=receiving_movement_id(row.id, MovementType.ENTRY_RECEIVING_CUSTODY),
                    product_id=row.product_id,
                    movement_type=MovementType.ENTRY_RECEIVING_CUSTODY,
                    quantity=quantity,
                    unit=row.unit,
                    movement_date=row.occurred_on,
                    reference_type="RECEIVING",
                    reference_id=row.id,
                    batch_or_lot=result.lot_id,
                    notes=f"Recebimento em custódia — {row.member_name} ({row.origin_description})",
                    responsible_user=row.decision_by,
                    custody_regime="CUSTODY",
                    receiving_id=row.id,
                )
                movement.validate()
                self._add_stock(session, row, movement)
            self._audit(
                repo,
                "Receiving",
                row.id,
                AuditAction.UPDATE,
                {"status": row.status, "accepted_quantity": f"{quantity:.3f}"},
            )
            session.commit()
            return result

    def reject(
        self, receipt_id: str, command_id: str, expected_version: int, reason: str
    ) -> ReceivingDTO:
        return self.confirm(
            ReceivingDecisionDTO(receipt_id, command_id, expected_version, Decimal("0.000"), reason)
        )

    @classmethod
    def decided_lots_of_member(cls, session: Session, member_id: str) -> list[ReceivingDTO]:
        """Entregas conferidas do cooperado, da mais nova para a mais antiga, com liberado e saldo.

        R9 (23/12/2026): inclui as recusadas por inteiro, para o cooperado ver tudo o que trouxe.

        Para outros serviços (extrato individual); a permissão é a de quem chama.
        """
        repo = ReceivingRepository(session=session)
        conflicts, corrections = repo.open_conflicts(), repo.correction_conflicts()
        released = cls._released_by_lot(repo, conflicts | corrections, member_id=member_id)
        rows = session.scalars(
            select(ReceivingModel)
            .where(
                ReceivingModel.member_id == member_id,
                ReceivingModel.deleted_at.is_(None),
                ReceivingModel.status.in_(("ACCEPTED", "PARTIALLY_ACCEPTED", "REJECTED")),
            )
            .order_by(ReceivingModel.occurred_on.desc(), ReceivingModel.created_at.desc(), ReceivingModel.id)
        )
        return [
            cls._dto(
                row,
                has_conflict=row.id in conflicts,
                has_correction_conflict=row.id in corrections,
                released=released.get(row.id, Decimal("0.000")),
            )
            for row in rows
        ]

    def reverse(
        self, receipt_id: str, command_id: str, expected_version: int, reason: str
    ) -> ReceivingDTO:
        SessionContext.require_permission(Permission.RECEIVING_DECIDE)
        receiving_uuid(command_id)
        reason = receiving_text(reason, "Motivo", 500, required=True)
        if type(expected_version) is not int or expected_version < 1:
            raise ValidationError("A versão para estorno é inválida.")
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.mutation_coordinator.acquire_begin_immediate()
            row = self._get_row(repo, receipt_id)
            if repo.open_conflicts(row.id):
                raise ValidationError(
                    "Resolva o conflito de sincronização antes de estornar a entrega."
                )
            if row.reverse_command_id == command_id:
                if row.reversal_reason != reason or row.reversal_base_version != expected_version:
                    raise ValidationError(
                        "O identificador do estorno já foi utilizado com outro motivo."
                    )
                return self._dto(row)
            # O estorno devolve a entrega inteira; o que já foi liberado precisa voltar à custódia antes.
            if row.version != expected_version or not self._dto(row).custody_balance:
                raise ValidationError("A entrega não tem saldo integral disponível para estorno.")
            if session.scalar(
                select(ReceivingModel.id).where(ReceivingModel.reverse_command_id == command_id)
            ):
                raise ValidationError("O identificador já pertence a outro estorno.")
            accepted_to_reverse = row.accepted_quantity or Decimal("0.000")
            self._ensure_reversible(repo, row, accepted_to_reverse)
            # R33 (23/12/2026): a dívida do preço fixado ficava de pé depois de estornada a entrega.
            end_fixations(
                session,
                fixations_of_receiving(session, row.id),
                subject="Esta entrega",
                then="estorne",
                note=f"Entrega estornada: {reason}",
                audit_repo=AuditRepository(session=session),
                user=SessionContext.get_current_username(),
                user_id=SessionContext.get_current_user_id(),
            )
            self._ensure_prices_still_covered(repo, row, accepted_to_reverse)
            lot_id = self._dto(row).lot_id
            repo.change_receipt(
                row,
                status=ReceivingStatus.REVERSED.value,
                reverse_command_id=command_id,
                reversal_base_version=expected_version,
                reversed_at=datetime.now(UTC),
                reversed_by=SessionContext.get_current_username(),
                reversal_reason=reason,
            )
            if accepted_to_reverse > Decimal("0.000"):
                rev_movement = InventoryMovement(
                    id=receiving_movement_id(row.id, MovementType.EXIT_RECEIVING_REVERSAL),
                    product_id=row.product_id,
                    movement_type=MovementType.EXIT_RECEIVING_REVERSAL,
                    quantity=accepted_to_reverse,
                    unit=row.unit,
                    movement_date=row.occurred_on,
                    reference_type="RECEIVING_REVERSAL",
                    reference_id=row.id,
                    batch_or_lot=lot_id,
                    notes=f"Estorno de recebimento em custódia — {reason}",
                    responsible_user=row.reversed_by,
                    custody_regime="CUSTODY",
                    receiving_id=row.id,
                )
                rev_movement.validate()
                self._add_stock(session, row, rev_movement)
            self._audit(
                repo,
                "Receiving",
                row.id,
                AuditAction.UPDATE,
                {"status": row.status, "reason": reason},
            )
            result = self._dto(row)
            session.commit()
            return result

    @staticmethod
    def _add_stock(session: Session, row: ReceivingModel, movement: InventoryMovement) -> None:
        """Grava a movimentação da entrega; se outra estação já a tinha trazido, acerta a que existe."""
        if movement_of_receiving(session, row.id, movement.movement_type) is None:
            InventoryRepository(session=session).add_movement(movement, commit=False, session=session)
            return
        session.flush()
        align_receiving_stock(session, [row.id])

    @staticmethod
    def _ensure_reversible(repo: ReceivingRepository, row: ReceivingModel, accepted: Decimal) -> None:
        """C2 (22/12/2026): estornar entrega já liberada deixava a custódia negativa e o produto à venda."""
        scope = {"member_id": row.member_id, "product_id": row.product_id}
        # S-01 (24/12/2026): a liberação de outra estação conta igual. Quando não dá para saber de quem
        # ela é, vale o pior caso: pode ser deste cooperado.
        elsewhere = repo.releases_from_other_stations(**scope)
        in_doubt = repo.releases_from_other_stations(**scope, in_doubt=True)
        lots, releases = repo.accepted_lots(**scope), [*repo.active_releases(**scope), *in_doubt]
        blocked = release_blocking_reversal(lots, releases, row.id)
        if blocked > 0:
            where = (
                "Uma das liberações só está registrada em outra estação: revogue a liberação na estação que a "
                "registrou, em Estoque → Custódia, sincronize e tente de novo. Se essa estação não existe mais ou "
                "foi restaurada de uma cópia antiga, procure o responsável técnico."
                if elsewhere or in_doubt
                else "Revogue a liberação em Estoque → Custódia e tente de novo."
            )
            may = "podem depender" if in_doubt else "dependem"
            doubt = " O nome na liberação não identifica um só cooperado." if in_doubt else ""
            raise ValidationError(
                f"Esta entrega não pode ser estornada: {format_quantity(blocked, row.unit)} já liberados para "
                f"venda {may} dela.{doubt} {where}"
            )
        # X-08 (27/12/2026): outra entrega dele, mais nova, pode cobrir a liberação hoje, mas não no dia em que ela
        # foi feita. O saldo do produto não mostra isso, porque inclui o que é dos outros cooperados.
        earlier = reversal_blocked_since(lots, releases, row.id)
        if earlier is not None:
            short, when = earlier
            raise ValidationError(
                f"Esta entrega não pode ser estornada: em {format_date(when)}, {format_quantity(short, row.unit)} já "
                "liberados para venda dependiam dela. Revogue a liberação em Estoque → Custódia, estorne a entrega e "
                "libere de novo com a data certa. Se esse produto já foi vendido, cancele antes a venda e registre-a de "
                "novo no fim."
            )
        # Segunda trava: a custódia do produto nunca fica negativa, seja qual for o motivo.
        in_stock = InventoryRepository(session=repo.session).get_balance_by_product(
            row.product_id, session=repo.session, unit=row.unit, custody_regime="CUSTODY"
        )
        if in_stock < accepted:
            raise ValidationError(
                f"Esta entrega não pode ser estornada: o estoque em custódia deste produto "
                f"({format_quantity(in_stock, row.unit)}) é menor que a entrega "
                f"({format_quantity(accepted, row.unit)}). Confira as liberações em Estoque → Custódia."
            )
        # Etapa 2 do exame (24/12/2026): nem em algum dia passado. A base que já era negativa não piora por isso.
        lowest, when = InventoryRepository(session=repo.session).lowest_balance_since(
            row.product_id, row.occurred_on, unit=row.unit, custody_regime="CUSTODY", session=repo.session
        )
        if 0 <= lowest < accepted:
            raise ValidationError(
                f"Esta entrega não pode ser estornada: em {format_date(when)} só havia "
                f"{format_quantity(lowest, row.unit)} em custódia, e ela é de {format_quantity(accepted, row.unit)}. "
                "Uma liberação daquela época depende dela. Revogue a liberação em Estoque → Custódia, estorne a "
                "entrega e libere de novo com a data certa."
            )

    @staticmethod
    def _ensure_prices_still_covered(repo: ReceivingRepository, row: ReceivingModel, accepted: Decimal) -> None:
        """R33 (23/12/2026): o preço pode ter sido fixado sobre outra entrega ou liberação do mesmo produto.

        Fórmula: falta = fixado - (entregue - esta entrega). Base antiga que já tinha falta não piora por isso.
        """
        repo.session.flush()  # os preços sem dívida desta entrega acabaram de cair
        zero = Decimal("0.000")
        lots = repo.accepted_lots(member_id=row.member_id, product_id=row.product_id)
        delivered = sum((Decimal(str(lot.accepted)) for lot in lots), zero)
        fixed = fixed_quantity_of_member(repo.session, row.member_id, row.product_id)
        missing = max(zero, fixed - (delivered - accepted))
        if missing > max(zero, fixed - delivered):
            raise ValidationError(
                f"Esta entrega não pode ser estornada: o cooperado tem {format_quantity(fixed, row.unit)} deste "
                f"produto com preço fixado, e sem ela ficariam só {format_quantity(delivered - accepted, row.unit)} "
                "entregues. Cancele antes o título do preço fixado em Financeiro, na aba Títulos, ou revogue a "
                "liberação dele em Estoque → Custódia."
            )

    def same_day_deliveries(
        self, member_id: str, product_id: str, occurred_on: date
    ) -> list[Decimal]:
        """Quantidades já entregues pelo cooperado, deste produto, neste dia (sem recusadas e estornadas).

        Serve para perguntar antes de gravar: registrar duas vezes a mesma entrega cria produto que não existe.
        Vale também para o que outra pessoa registrou, por isso devolve só as quantidades.
        """
        SessionContext.require_permission(Permission.RECEIVING_SUBMIT)
        with get_session_factory()() as session:
            quantities = session.scalars(
                select(ReceivingModel.net_quantity).where(
                    ReceivingModel.member_id == member_id,
                    ReceivingModel.product_id == product_id,
                    ReceivingModel.occurred_on == occurred_on,
                    ReceivingModel.deleted_at.is_(None),
                    ReceivingModel.status.not_in([ReceivingStatus.REJECTED.value, ReceivingStatus.REVERSED.value]),
                )
            ).all()
        return [Decimal(str(quantity)) for quantity in quantities]

    def list_receipts(self, *, pending: bool = False) -> list[ReceivingDTO]:
        SessionContext.require_permission(Permission.RECEIVING_READ)
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.begin_snapshot()
            collector = (
                None
                if SessionContext.has_permission(Permission.RECEIVING_DECIDE)
                else (SessionContext.get_current_user_id() or "")
            )
            conflicts = repo.open_conflicts()
            corrections = repo.correction_conflicts()
            released = {} if pending else self._released_by_lot(repo, conflicts | corrections)
            return [
                self._dto(
                    row,
                    has_conflict=row.id in conflicts,
                    has_correction_conflict=row.id in corrections,
                    released=released.get(row.id, Decimal("0.000")),
                )
                for row in repo.list_receipts(collector=collector, pending=pending)
            ]

    @staticmethod
    def _local_time(value: datetime | None) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone().strftime("%d/%m/%Y %H:%M")

    def export_receipt(self, receipt_id: str, output_path: str | Path) -> Path:
        """Gera o comprovante interno de custódia. Reimprimir não cria operação nem número."""
        row = self.get(receipt_id)
        if row.has_correction_conflict:
            raise ValidationError("Resolva as correções concorrentes antes de emitir o comprovante.")
        if row.has_conflict:
            raise ValidationError("Resolva o conflito antes de emitir o comprovante.")
        if self.pdf_renderer is None:
            raise ValidationError("O renderizador PDF não está disponível.")
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            names = repo.user_names({row.collected_by_id} - {""})
            full_names = repo.full_names_by_username({row.decision_by, row.reversed_by} - {None, ""})
            cooperative = repo.cooperative_identity()
        status = {
            ReceivingStatus.PENDING: "Provisório — aguardando conferência",
            ReceivingStatus.ACCEPTED: "Definitivo — aceito",
            ReceivingStatus.PARTIALLY_ACCEPTED: "Definitivo — aceito em parte",
            ReceivingStatus.REJECTED: "Definitivo — recusado",
            ReceivingStatus.REVERSED: "Estornado",
        }[row.status]
        fields = [
            ("Comprovante", row.id[:8].upper()),
            ("Situação", status),
            ("Cooperado titular", row.member_name),
            ("Origem", row.origin_description),
            ("Produto", row.product_name),
            ("Data da entrega", row.occurred_on.strftime("%d/%m/%Y")),
            ("Registrado em", self._local_time(row.recorded_at)),
            ("Registrado por", names.get(row.collected_by_id)),
            ("Regime", "Custódia — o produto continua sendo do cooperado"),
        ]
        if row.previous_receipt_id:
            fields.append(("Corrige o comprovante", row.previous_receipt_id[:8].upper()))
        liquid = row.unit.strip().lower() in {"l", "ml", "litro", "litros"}
        for label, quantity in (
            ("Quantidade bruta" if liquid else "Peso bruto", row.gross_quantity),
            ("Tara", row.tare_quantity),
            ("Quantidade líquida", row.net_quantity),
            ("Quantidade aceita", row.accepted_quantity),
            ("Quantidade recusada", row.rejected_quantity),
            ("Liberado para venda", row.released_quantity or None),
            # Com data: o saldo muda depois da entrega, e o papel fica com o cooperado.
            (f"Saldo em custódia em {_today():%d/%m/%Y}", row.custody_balance),
        ):
            if quantity is not None:
                fields.append((label, format_quantity(quantity, row.unit)))
        for label, value in (
            ("Conferente", full_names.get(row.decision_by, row.decision_by)),
            ("Conferido em", self._local_time(row.decision_at)),
            ("Motivo da conferência", row.decision_reason),
            ("Responsável pelo estorno", full_names.get(row.reversed_by, row.reversed_by)),
            ("Estornado em", self._local_time(row.reversed_at)),
            ("Motivo do estorno", row.reversal_reason),
            ("Observação", row.notes),
            ("Emitido em", self._local_time(datetime.now(UTC))),
        ):
            if value:
                fields.append((label, value))
        cells = "".join(
            f"<tr><td><b>{escape(label)}</b></td><td>{escape(value)}</td></tr>"
            for label, value in fields
            if value
        )
        issuer = ""
        if cooperative is not None:
            name, cnpj = cooperative
            issuer = f"<p>{escape(name)}" + (f" · CNPJ {escape(cnpj)}" if cnpj else "") + "</p>"
        signatures = (
            "<table width='100%' cellspacing='24' style='margin-top:36px'><tr>"
            "<td width='50%' style='border-top:1px solid #1E293B'>Cooperado(a) titular</td>"
            "<td width='50%' style='border-top:1px solid #1E293B'>Conferente</td>"
            "</tr></table>"
        )
        html = (
            "<html><head><title>Nexotiva — Comprovante de recebimento</title></head>"
            "<body style='font-family:Segoe UI;color:#1E293B;font-size:11pt'>"
            "<!-- NEXOTIVA_LOGO --><h1>Comprovante de recebimento</h1>"
            f"{issuer}<table cellspacing='8'>{cells}</table>{signatures}"
            "<p style='font-size:9pt'>Comprovante interno de recebimento em custódia. "
            "Não substitui nota fiscal nem documento oficial.</p>"
            f"<p style='font-size:7pt;color:#64748B'>Código completo para conferência: {escape(row.id)}"
            f" · Cooperado {escape(row.member_id[:8].upper())}</p>"
            "</body></html>"
        )
        return self.pdf_renderer.render_html_to_pdf(html, validate_safe_export_path(output_path))

    @staticmethod
    def _period(start: date | None, end: date | None) -> None:
        for value in (start, end):
            if value is not None and type(value) is not date:
                raise ValidationError("Informe datas válidas para o período.")
        if start is not None and end is not None and start > end:
            raise ValidationError("A data inicial deve ser anterior ou igual à final.")

    def _custody(
        self, start: date | None, end: date | None
    ) -> tuple[list[CustodyPositionDTO], list[ReceivingDTO]]:
        SessionContext.require_permission(Permission.RECEIVING_READ)
        self._period(start, end)
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.begin_snapshot()
            collector = (
                None
                if SessionContext.has_permission(Permission.RECEIVING_DECIDE)
                else (SessionContext.get_current_user_id() or "")
            )
            conflicts = repo.open_conflicts()
            corrections = repo.correction_conflicts()
            rows = repo.custody_rows(collector=collector, start=start, end=end)
            released = self._released_by_lot(repo, conflicts | corrections)
            lots = [
                self._dto(
                    row,
                    has_conflict=row.id in conflicts,
                    has_correction_conflict=row.id in corrections,
                    released=released.get(row.id, Decimal("0.000")),
                )
                for row in rows
            ]
            keys = {row.id: (row.product_id, row.member_id, row.origin_id) for row in rows}
            product_names = dict(session.execute(
                select(ProductModel.id, ProductModel.name).where(
                    ProductModel.id.in_({row.product_id for row in rows})
                )
            ).all())
        groups: dict[tuple[str, str, str, str], dict] = {}
        for lot in lots:
            product_id, member_id, origin_id = keys[lot.id]
            key = (product_id, lot.unit.strip().casefold(), member_id, origin_id)
            group = groups.setdefault(
                key,
                {
                    "product_id": product_id,
                    "product_name": product_names.get(product_id, lot.product_name),
                    "unit": lot.unit.strip(),
                    "member_id": member_id,
                    "member_name": lot.member_name,
                    "origin_id": origin_id,
                    "origin_description": lot.origin_description,
                    "deliveries": 0,
                    "quantity": Decimal("0.000"),
                    "accepted": Decimal("0.000"),
                    "released": Decimal("0.000"),
                    "first_on": lot.occurred_on,
                    "last_on": lot.occurred_on,
                    "conflicts": 0,
                },
            )
            group["deliveries"] += 1
            group["quantity"] += lot.custody_balance
            if not lot.requires_review:
                group["accepted"] += lot.accepted_quantity or Decimal("0.000")
                group["released"] += lot.released_quantity
            group["conflicts"] += int(lot.requires_review)
            group["first_on"] = min(group["first_on"], lot.occurred_on)
            group["last_on"] = max(group["last_on"], lot.occurred_on)
        positions = sorted(
            (CustodyPositionDTO(**group) for group in groups.values()),
            key=lambda p: (p.product_name.casefold(), p.unit, p.member_name.casefold(),
                           p.origin_description.casefold(), p.member_id, p.origin_id),
        )
        return positions, lots

    def custody_position(
        self, *, start: date | None = None, end: date | None = None
    ) -> list[CustodyPositionDTO]:
        """Saldo em custódia por produto e unidade, cooperado e origem: aceito menos liberado."""
        return self._custody(start, end)[0]

    def custody_differences(self) -> list[CustodyDifferenceDTO]:
        """Produtos cuja custódia no estoque não bate com a soma dos cooperados.

        Acontece em base anterior a 22/12/2026 (liberação sem entrega que a cubra) ou quando outra
        estação liberou e não dá para saber, pelo movimento, de qual cooperado. Entregas em
        conciliação contam, pois o produto está no armazém. Quem só vê as próprias entregas não compara.
        """
        SessionContext.require_permission(Permission.RECEIVING_READ)
        if not SessionContext.has_permission(Permission.RECEIVING_DECIDE):
            return []
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.begin_snapshot()
            lots = repo.accepted_lots()
            released = allocate_releases(lots, repo.active_releases()).by_lot
            stock = InventoryRepository(session=session).get_entries_and_exits_by_regime(
                session=session, match_catalog_unit=True
            )
            products = session.execute(
                select(ProductModel.id, ProductModel.name, ProductModel.default_unit)
                .where(ProductModel.deleted_at.is_(None))
                .order_by(ProductModel.name, ProductModel.id)
            ).all()
        members: dict[tuple[str, str], Decimal] = {}
        for lot in lots:
            _member, product_id, unit = lot.key
            members[product_id, unit] = (
                members.get((product_id, unit), Decimal("0.000")) + lot.accepted - released[lot.id]
            )
        differences = []
        for product in products:
            entries, exits = stock.get(product.id, {}).get("CUSTODY", (Decimal("0.000"), Decimal("0.000")))
            unit = product.default_unit.strip()
            expected = members.get((product.id, unit.casefold()), Decimal("0.000"))
            if entries - exits != expected:
                differences.append(CustodyDifferenceDTO(product.name, unit, expected, entries - exits))
        return differences

    def export_custody_position(
        self, output_path: str | Path, *, start: date | None = None, end: date | None = None
    ) -> Path:
        SessionContext.require_permission(Permission.REPORT_EXPORT)
        positions, lots = self._custody(start, end)
        totals = self.summarize_custody(positions)
        period = (
            f"Entregas de {start:%d/%m/%Y} a {end:%d/%m/%Y}" if start and end
            else f"Entregas a partir de {start:%d/%m/%Y}" if start
            else f"Entregas até {end:%d/%m/%Y}" if end
            else "Todas as entregas aceitas"
        )
        return ExportService.export_multisheet_xlsx(
            {
                "Por produto": (
                    ["Produto", "Unidade", "Entregas", "Aceito", "Liberado", "Saldo em custódia",
                     "Identificador do produto"],
                    [
                        [p.product_name, p.unit, p.deliveries, p.accepted, p.released, p.quantity, p.product_id]
                        for p in totals
                    ],
                ),
                "Por cooperado e origem": (
                    ["Produto", "Unidade", "Cooperado", "Identificador", "Origem", "Entregas",
                     "Aceito", "Liberado", "Saldo em custódia", "Primeira entrega", "Última entrega", "Em conciliação"],
                    [
                        [p.product_name, p.unit, p.member_name, p.member_id[:8],
                         p.origin_description, p.deliveries, p.accepted, p.released, p.quantity,
                         p.first_on, p.last_on, p.conflicts]
                        for p in positions
                    ],
                ),
                "Lotes": (
                    ["Recebimento", "Data", "Cooperado", "Origem", "Produto", "Unidade",
                     "Aceito", "Liberado", "Saldo em custódia", "Em conciliação"],
                    [
                        [lot.id, lot.occurred_on, lot.member_name,
                         lot.origin_description, lot.product_name, lot.unit,
                         lot.accepted_quantity, lot.released_quantity, lot.custody_balance,
                         "Sim" if lot.requires_review else "Não"]
                        for lot in lots
                    ],
                ),
            },
            output_path,
            title="Posição em custódia Nexotiva",
            institutional_header=period,
        )

    @staticmethod
    def summarize_custody(positions: list[CustodyPositionDTO]) -> list[CustodyProductTotalDTO]:
        """Mesma consolidação dimensional para tela e planilha, independente de nomes."""
        totals: dict[tuple[str, str], CustodyProductTotalDTO] = {}
        for p in positions:
            key = (p.product_id, p.unit.strip().casefold())
            previous = totals.get(key)
            totals[key] = CustodyProductTotalDTO(
                product_id=p.product_id, product_name=p.product_name, unit=p.unit.strip(),
                deliveries=p.deliveries + (previous.deliveries if previous else 0),
                quantity=p.quantity + (previous.quantity if previous else Decimal("0.000")),
                accepted=p.accepted + (previous.accepted if previous else Decimal("0.000")),
                released=p.released + (previous.released if previous else Decimal("0.000")),
            )
        return sorted(totals.values(), key=lambda p: (p.product_name.casefold(), p.unit, p.product_id))

    def get(self, receipt_id: str) -> ReceivingDTO:
        SessionContext.require_permission(Permission.RECEIVING_READ)
        with get_session_factory()() as session:
            repo = ReceivingRepository(session=session)
            repo.begin_snapshot()
            row = self._get_row(repo, receipt_id)
            if (
                not SessionContext.has_permission(Permission.RECEIVING_DECIDE)
                and row.collected_by_id != SessionContext.get_current_user_id()
            ):
                raise EntityNotFoundError("Recebimento não encontrado.")
            conflicts, corrections = repo.open_conflicts(), repo.correction_conflicts()
            released = self._released_by_lot(
                repo, conflicts | corrections, member_id=row.member_id, product_id=row.product_id
            )
            return self._dto(
                row,
                has_conflict=row.id in conflicts,
                has_correction_conflict=row.id in corrections,
                released=released.get(row.id, Decimal("0.000")),
            )
