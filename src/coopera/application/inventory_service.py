# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy.orm import Session

from coopera.application.dtos import (
    InventoryMovementCreateDTO,
    InventoryMovementDTO,
    LegacyUnitPendingDTO,
    PhysicalCountAdjustmentDTO,
    PhysicalCountItemDTO,
    PhysicalCountResultDTO,
    StockBalanceDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.stock_on_date import refuse_exit_before_the_goods
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import InventoryMovement, Product
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import FUTURE_TOLERANCE_DAYS, check_money_date
from coopera.domain.value_objects import AuditAction, MovementType, Permission
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import AuditLogModel, InventoryMovementModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.utils.formatting import format_date, format_quantity
from coopera.utils.validators import parse_decimal, parse_quantity

# Tipos do lançamento avulso; os outros nascem da venda, do recebimento ou da liberação (E18).
_MANUAL_TYPES = frozenset({
    MovementType.ENTRY_PRODUCTION,
    MovementType.ENTRY_INVENTORY_ADJUSTMENT,
    MovementType.EXIT_LOSS,
    MovementType.EXIT_INVENTORY_ADJUSTMENT,
})


class InventoryService:
    """Casos de uso para apontamentos de perdas, quebras, ajustes físicos e saldos de estoque."""

    def __init__(
        self,
        inventory_repo: InventoryRepository | None = None,
        product_repo: ProductRepository | None = None,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.inventory_repo = inventory_repo or InventoryRepository()
        self.product_repo = product_repo or ProductRepository(session=self.inventory_repo.session)
        self.audit_repo = audit_repo or AuditRepository(session=self.inventory_repo.session)
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        """Instancia uma sessão transacional dedicada da fábrica oficial."""
        factory = self._session_factory or get_session_factory()
        return factory()

    def _to_dto(self, movement: InventoryMovement, product_name: str) -> InventoryMovementDTO:
        return InventoryMovementDTO(
            id=movement.id,
            product_id=movement.product_id,
            product_name=product_name,
            movement_type=movement.movement_type,
            quantity=movement.quantity,
            unit=movement.unit,
            unit_cost=movement.unit_cost,
            total_cost=movement.total_cost,
            reference_type=movement.reference_type,
            reference_id=movement.reference_id,
            notes=movement.notes,
            created_at=movement.created_at,
            movement_date=movement.movement_date,
            batch_or_lot=movement.batch_or_lot,
            responsible_user=movement.responsible_user,
            custody_regime=movement.custody_regime,
            receiving_id=movement.receiving_id,
        )

    def register_movement(
        self,
        dto: InventoryMovementCreateDTO,
        allow_negative_stock: bool = False,
        session: Session | None = None,
    ) -> InventoryMovementDTO:
        """Registra uma movimentação avulsa de estoque (perda, quebra, ajuste de inventário)."""
        SessionContext.require_permission(Permission.INVENTORY_WRITE)
        if allow_negative_stock:
            SessionContext.require_permission(Permission.USER_MANAGE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        qty = parse_quantity(dto.quantity, exact=True)
        if qty <= Decimal("0.000"):
            raise ValidationError("A quantidade movimentada deve ser estritamente maior que zero.")

        check_money_date(dto.movement_date or date.today(), date.today(), what="da movimentação")
        # Verificar se é uma saída que excede o saldo
        if dto.movement_type not in _MANUAL_TYPES:
            raise ValidationError(
                "Este tipo de movimentação nasce da própria operação (venda, recebimento ou liberação de "
                "custódia). No lançamento avulso, use produção, perda ou ajuste de inventário."
            )
        _EXIT_TYPES = {
            MovementType.EXIT_LOSS,
            MovementType.EXIT_INVENTORY_ADJUSTMENT,
        }

        is_external = session is not None
        s: Session = session if session is not None else self._create_session()
        try:
            # 1. Adquirir writer lock SQLite (BEGIN IMMEDIATE) antes de qualquer leitura/escrita
            coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.inventory_repo._device_id)
            coordinator.acquire_begin_immediate()

            # 2. Consultar produto na sessão protegida
            product = self.product_repo.get_by_id(dto.product_id, session=s)
            if not product:
                raise EntityNotFoundError(f"Produto com ID '{dto.product_id}' não encontrado.")
            if not product.is_active:
                raise ValidationError(
                    f"O produto '{product.name}' está inativo e não pode receber novas movimentações de estoque."
                )

            unit = dto.unit.strip() if dto.unit else product.default_unit
            if unit.lower() != product.default_unit.strip().lower():
                raise ValidationError("A unidade da movimentação deve corresponder à unidade do produto.")

            # 3. Validar saldo próprio livre (descontando reservas ativas) sob o lock de escrita
            if dto.movement_type in _EXIT_TYPES and not allow_negative_stock:
                current_balance = self.inventory_repo.get_balance_by_product(
                    product.id, session=s, unit=unit, custody_regime="OWN"
                )
                reserved = self.inventory_repo.get_active_reserved_by_product(product.id, session=s)
                free_balance = (current_balance - reserved).quantize(Decimal("0.001"))
                if free_balance < qty:
                    avail_ptbr = format_quantity(free_balance)
                    req_ptbr = format_quantity(qty)
                    raise ValidationError(
                        f"Estoque insuficiente para registrar a saída de '{product.name}'. "
                        f"Saldo disponível: {avail_ptbr} {product.default_unit}, solicitado: {req_ptbr} {product.default_unit}."
                    )
                refuse_exit_before_the_goods(
                    self.inventory_repo, s, product_id=product.id, product_name=product.name, unit=unit,
                    quantity=qty, day=dto.movement_date or date.today(),
                )

            u_cost = None
            if dto.unit_cost is not None and str(dto.unit_cost).strip() != "":
                u_cost = parse_decimal(dto.unit_cost, exact=True)

            t_cost = None
            if u_cost is not None:
                try:
                    t_cost = parse_decimal(qty * u_cost)
                except ValueError as exc:
                    raise ValidationError(
                        "Quantidade × custo por unidade passa do limite de R$ 9.999.999.999,99. "
                        "Confira se o custo informado é o de uma unidade, e não o total."
                    ) from exc

            movement = InventoryMovement(
                product_id=product.id,
                movement_date=dto.movement_date or date.today(),
                batch_or_lot=dto.batch_or_lot,
                movement_type=dto.movement_type,
                quantity=qty,
                unit=unit,
                unit_cost=u_cost,
                total_cost=t_cost,
                reference_type="MANUAL_ADJUSTMENT",
                notes=dto.notes.strip() if dto.notes else None,
                responsible_user=operator_name,
            )
            movement.validate()

            saved = self.inventory_repo.add_movement(movement, commit=False, session=s)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="InventoryMovement",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "product": product.name,
                    "movement_type": saved.movement_type.value,
                    "quantity": str(saved.quantity),
                    "unit": saved.unit,
                },
                session=s,
            )
            result_dto = self._to_dto(saved, product.name)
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

    def list_movements(
        self,
        product_id: str | None = None,
        movement_type: MovementType | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[InventoryMovementDTO]:
        """Lista histórico de movimentações (Kardex) com filtros opcionais."""
        SessionContext.require_permission(Permission.INVENTORY_READ)
        movements = self.inventory_repo.list_movements(
            product_id=product_id,
            movement_type=movement_type,
            start_date=start_date,
            end_date=end_date,
            operational_dates=True,
        )
        if not movements:
            return []
        products_by_id = {p.id: p.name for p in self.product_repo.list_all(include_inactive=True)}
        return [
            self._to_dto(m, products_by_id.get(m.product_id, "Produto Desconhecido"))
            for m in movements
        ]

    @staticmethod
    def _regularization_inputs(unit: object, reason: object) -> tuple[str, str]:
        if not isinstance(unit, str) or not isinstance(reason, str):
            raise ValidationError("Informe a unidade conferida e a sua evidência.")
        unit, reason = unit.strip(), reason.strip()
        if not unit or len(unit) > 30 or not reason or len(reason) > 500:
            raise ValidationError("Informe a unidade conferida e a sua evidência em até 500 caracteres.")
        return unit, reason

    @staticmethod
    def _accepted_units(repo: InventoryRepository, product_unit: str, product_id: str) -> tuple[str, ...]:
        """Unidade do cadastro primeiro, seguida das unidades já registradas no histórico."""
        current = product_unit.strip()
        others = sorted(
            {u for u in repo.known_units(product_id) if u.casefold() != current.casefold()},
            key=str.casefold,
        )
        return (current, *others)

    def _match_unit(self, repo: InventoryRepository, product, unit: str) -> str:
        """Evita grafias novas ("quilo", "Kg.") que deixariam o registro fora de qualquer saldo."""
        accepted = self._accepted_units(repo, product.default_unit, product.id)
        for candidate in accepted:
            if candidate.casefold() == unit.casefold():
                return candidate
        raise ValidationError(
            f"Use a unidade do cadastro de '{product.name}' ou uma já registrada no histórico: "
            + ", ".join(accepted) + "."
        )

    def _log_regularization(
        self, session: Session, movement_id: str, unit: str, reason: str, batch_id: str | None
    ) -> None:
        details = {"unit": unit, "reason": reason, "previous_unit": None}
        if batch_id is not None:
            details["regularization_batch"] = batch_id
        self.audit_repo.log(
            action=AuditAction.UPDATE, entity_name="InventoryMovement", entity_id=movement_id,
            user=SessionContext.get_current_username(), user_id=SessionContext.get_current_user_id(),
            details=details,
            session=session,
        )

    def regularize_legacy_unit(self, movement_id: str, unit: str, reason: str) -> InventoryMovementDTO:
        """Registra unidade confirmada em documento ou conferência do estoque."""
        SessionContext.require_permission(Permission.USER_MANAGE)
        unit, reason = self._regularization_inputs(unit, reason)
        with self._create_session() as session:
            repo = InventoryRepository(session=session)
            repo.mutation_coordinator.acquire_begin_immediate()
            product_id = repo.movement_product_id(movement_id)
            product = (
                self.product_repo.get_by_id(product_id, session=session) if product_id else None
            )
            if product is None:
                raise ValidationError("Selecione uma movimentação legada sem unidade informada.")
            unit = self._match_unit(repo, product, unit)
            movement = repo.assign_legacy_unit(movement_id, unit)
            self._log_regularization(session, movement.id, unit, reason, None)
            result = self._to_dto(movement, product.name)
            session.commit()
            return result

    def legacy_unit_report(self) -> list[LegacyUnitPendingDTO]:
        """Produtos com histórico sem unidade, para conferência antes de liberar novas saídas."""
        SessionContext.require_permission(Permission.USER_MANAGE)
        with self._create_session() as session:
            repo = InventoryRepository(session=session)
            return [
                LegacyUnitPendingDTO(
                    product_id=product_id,
                    product_name=name,
                    product_unit=unit,
                    movement_count=count,
                    first_recorded_at=first,
                    last_recorded_at=last,
                    accepted_units=self._accepted_units(repo, unit, product_id),
                )
                for product_id, name, unit, count, first, last in repo.legacy_unit_summary()
            ]

    def regularize_legacy_units_for_product(
        self, product_id: str, unit: str, reason: str, *, expected_count: int
    ) -> int:
        """Confirma de uma vez a unidade de todos os movimentos sem unidade de um produto.

        Cada movimento recebe sua própria revisão de sync e seu registro de auditoria, com o
        mesmo identificador de lote e a mesma evidência. A operação é integral: se a contagem
        mudou desde a conferência (expected_count), nada é gravado.
        """
        SessionContext.require_permission(Permission.USER_MANAGE)
        unit, reason = self._regularization_inputs(unit, reason)
        if type(expected_count) is not int or expected_count < 1:
            raise ValidationError("Confira a quantidade de registros antes de regularizar.")
        with self._create_session() as session:
            repo = InventoryRepository(session=session)
            repo.mutation_coordinator.acquire_begin_immediate()
            product = self.product_repo.get_by_id(product_id, session=session)
            if product is None:
                raise EntityNotFoundError(f"Produto com ID '{product_id}' não encontrado.")
            unit = self._match_unit(repo, product, unit)
            movement_ids = repo.legacy_movement_ids(product.id)
            if len(movement_ids) != expected_count:
                raise ValidationError(
                    "A quantidade de registros sem unidade mudou. Atualize a lista e confira novamente."
                )
            batch_id = str(uuid4())
            for movement_id in movement_ids:
                repo.assign_legacy_unit(movement_id, unit)
                self._log_regularization(session, movement_id, unit, reason, batch_id)
            session.commit()
            return len(movement_ids)

    @staticmethod
    def _movement_totals(
        own_e: Decimal,
        own_x: Decimal,
        cust_e: Decimal,
        cust_x: Decimal,
        release: tuple[Decimal, Decimal] | None,
    ) -> tuple[Decimal, Decimal]:
        """Entradas e saídas que de fato chegaram ou deixaram a cooperativa (U5, Inc 225).

        Fórmula:
            entradas = (entradas próprias + entradas em custódia) - internas e desfeitas
            saídas   = (saídas próprias + saídas em custódia) - internas e desfeitas
        "Internas" são as baixas de custódia; "desfeitas", a venda cancelada e a entrega estornada.

        A baixa de custódia só troca o regime do produto que já estava no armazém; contada como
        entrada e saída, ela inflava os dois números (ex.: 128 kg recebidos apareciam como 228).
        O saldo não muda: ele continua sendo entradas - saídas de cada regime.
        """
        rel_e, rel_x = release or (Decimal("0.000"), Decimal("0.000"))
        entries = (own_e + cust_e - rel_e).quantize(Decimal("0.001"))
        exits = (own_x + cust_x - rel_x).quantize(Decimal("0.001"))
        return entries, exits

    def get_stock_position(self) -> list[StockBalanceDTO]:
        """Posição de estoque dos produtos ativos e dos inativos que ainda têm saldo.

        A5 (22/12/2026): o produto inativado sumia da tela com o saldo dentro do armazém.
        """
        SessionContext.require_permission(Permission.INVENTORY_READ)
        products = self.product_repo.list_all(include_inactive=True)
        by_regime, releases = self.inventory_repo.get_regime_totals_and_custody_releases(
            match_catalog_unit=True
        )
        reserved_totals = self.inventory_repo.get_active_reserved_totals()
        unallocated = self.inventory_repo.products_with_unallocated_stock()

        stock_dtos: list[StockBalanceDTO] = []
        for p in products:
            reg = by_regime.get(p.id)
            own_e, own_x = reg["OWN"] if reg else (Decimal("0.000"), Decimal("0.000"))
            cust_e, cust_x = reg["CUSTODY"] if reg else (Decimal("0.000"), Decimal("0.000"))
            total_entries, total_exits = self._movement_totals(
                own_e, own_x, cust_e, cust_x, releases.get(p.id)
            )
            own_bal = (own_e - own_x).quantize(Decimal("0.001"))
            cust_bal = (cust_e - cust_x).quantize(Decimal("0.001"))
            bal = (own_bal + cust_bal).quantize(Decimal("0.001"))
            res_bal = reserved_totals.get(p.id, Decimal("0.000"))
            if not p.is_active and not (own_bal or cust_bal or res_bal):
                continue

            stock_dtos.append(
                StockBalanceDTO(
                    product_id=p.id,
                    product_name=p.name,
                    product_unit=p.default_unit,
                    balance=bal,
                    total_entries=total_entries,
                    total_exits=total_exits,
                    pending_unit_review=p.id in unallocated,
                    own_balance=own_bal,
                    custody_balance=cust_bal,
                    reserved_balance=res_bal,
                    is_active=p.is_active,
                )
            )
        return stock_dtos

    def get_product_balance(self, product_id: str) -> StockBalanceDTO:
        """Retorna o saldo de um produto específico."""
        SessionContext.require_permission(Permission.INVENTORY_READ)
        product = self.product_repo.get_by_id(product_id)
        if not product:
            raise EntityNotFoundError(f"Produto com ID '{product_id}' não encontrado.")

        by_regime, releases = self.inventory_repo.get_regime_totals_and_custody_releases(
            product_id=product_id, match_catalog_unit=True
        )
        reg = by_regime.get(product.id)
        own_e, own_x = reg["OWN"] if reg else (Decimal("0.000"), Decimal("0.000"))
        cust_e, cust_x = reg["CUSTODY"] if reg else (Decimal("0.000"), Decimal("0.000"))
        total_entries, total_exits = self._movement_totals(
            own_e, own_x, cust_e, cust_x, releases.get(product.id)
        )
        own_bal = (own_e - own_x).quantize(Decimal("0.001"))
        cust_bal = (cust_e - cust_x).quantize(Decimal("0.001"))
        bal = (own_bal + cust_bal).quantize(Decimal("0.001"))
        res_bal = self.inventory_repo.get_active_reserved_by_product(product.id)

        return StockBalanceDTO(
            product_id=product.id,
            product_name=product.name,
            product_unit=product.default_unit,
            balance=bal,
            total_entries=total_entries,
            total_exits=total_exits,
            pending_unit_review=bool(self.inventory_repo.products_with_unallocated_stock(product_id)),
            own_balance=own_bal,
            custody_balance=cust_bal,
            reserved_balance=res_bal,
            is_active=product.is_active,
        )

    def own_balances_on(self, day: date) -> dict[str, Decimal]:
        """Saldo próprio de cada produto ativo no fim do dia, para conferir uma contagem daquela data."""
        SessionContext.require_permission(Permission.INVENTORY_READ)
        balances = self.inventory_repo.own_balances(day)
        return {
            p.id: balances.get(p.id, Decimal("0.000")) for p in self.product_repo.list_all(include_inactive=False)
        }

    def last_count_day(self) -> date:
        """A data mais nova que uma contagem pode ter: hoje, ou a da movimentação própria com data de amanhã (X-07)."""
        SessionContext.require_permission(Permission.INVENTORY_READ)
        last = self.inventory_repo.last_movement_day(None, custody_regime="OWN")
        return min(max(last or date.today(), date.today()), date.today() + timedelta(days=FUTURE_TOLERANCE_DAYS))

    @staticmethod
    def _count_digest(day: date, reason: str, items: list[PhysicalCountItemDTO]) -> str:
        """Resumo do que foi pedido numa contagem, para reconhecer o mesmo envio (a ordem não importa)."""
        counted = sorted((item.product_id, str(parse_quantity(item.counted_quantity, exact=True))) for item in items)
        return hashlib.sha256(json.dumps([day.isoformat(), reason, counted]).encode()).hexdigest()

    def _repeated_count(
        self,
        command_id: str,
        day: date,
        reason: str,
        items: list[PhysicalCountItemDTO],
        movements: Sequence[InventoryMovementModel],
        *,
        session: Session,
    ) -> PhysicalCountResultDTO:
        """A resposta da contagem já gravada: a diferença vem do movimento, e o esperado é o contado menos ela."""
        by_product = {m.product_id: m for m in movements}
        adjustments = []
        for item in items:
            product = self.product_repo.get_by_id(item.product_id, session=session)
            move = by_product.get(item.product_id)
            counted = parse_quantity(item.counted_quantity, exact=True)
            variance = Decimal("0.000")
            if move is not None:
                sign = 1 if move.movement_type == MovementType.ENTRY_INVENTORY_ADJUSTMENT.value else -1
                variance = (sign * Decimal(str(move.quantity))).quantize(Decimal("0.001"))
            adjustments.append(
                PhysicalCountAdjustmentDTO(
                    product_id=item.product_id,
                    product_name=product.name if product else item.product_id,
                    unit=(move.unit if move else None) or (product.default_unit if product else ""),
                    expected_quantity=counted - variance,
                    counted_quantity=counted,
                    variance=variance,
                    movement_id=move.id if move else None,
                )
            )
        return PhysicalCountResultDTO(
            command_id=command_id,
            count_date=day,
            reason=reason,
            adjustments=adjustments,
            movements_created=len(movements),
        )

    def _refuse_outdated_count(self, s: Session, product: Product, expected: Decimal, day: date) -> None:
        """A contagem antiga que mudaria um saldo já conferido, ou que cobriria um furo de datas, não entra."""
        last = self.inventory_repo.last_movement_day(product.id, custody_regime="OWN", session=s)
        if last is not None and last > date.today() and last > day:
            # X-07 (27/12/2026): o produto contado hoje pode ser o que tem entrada com data de amanhã.
            if last > self.last_count_day():
                raise ValidationError(
                    f"'{product.name}' tem movimentação com a data de {format_date(last)}, que ainda está longe. A data deve "
                    "estar errada, talvez pelo relógio do computador. Deixe este produto com o saldo do livro na contagem e "
                    "acerte a diferença com uma movimentação de ajuste."
                )
            raise ValidationError(
                f"'{product.name}' tem movimentação com a data de {format_date(last)}, depois desta contagem. Acertar o "
                "estoque antes dela somaria ou descontaria o mesmo produto duas vezes. Se ela já aconteceu e está no que "
                f"foi contado, lance a contagem com a data de {format_date(last)}. Se ainda vai acontecer, conte este produto "
                "de novo nesse dia. Para gravar já os outros produtos, deixe este com o saldo do livro."
            )
        later = self.inventory_repo.later_count(product.id, day, session=s)
        if later is not None:
            raise ValidationError(
                f"'{product.name}' já tem uma contagem de {format_date(later)}, mais nova que esta. Lançar a antiga "
                "agora descontaria ou somaria a mesma diferença duas vezes. Deixe este produto com o saldo da data, "
                "ou conte de novo e lance com a data de hoje."
            )
        undone = self.inventory_repo.undone_after(product.id, day, unit=product.default_unit, session=s)
        if undone is not None:
            raise ValidationError(
                f"Em {format_date(undone)} foi desfeita uma saída ou liberação de '{product.name}' que ainda valia em "
                f"{format_date(day)}, por venda cancelada ou liberação revogada. O saldo do livro naquele dia não serve para comparar. "
                "Conte de novo e lance com a data de hoje."
            )
        if expected < 0 and day < date.today():
            raise ValidationError(
                f"Em {format_date(day)} o livro de '{product.name}' estava negativo "
                f"({format_quantity(expected, product.default_unit)}): há uma saída com data anterior à da entrada. "
                "Conte de novo e lance com a data de hoje."
            )

    def apply_physical_count(
        self,
        *,
        command_id: str,
        items: list[PhysicalCountItemDTO],
        count_date: date | None = None,
        reason: str = "",
    ) -> PhysicalCountResultDTO:
        """Executa inventário físico guiado (F16) reconciliando saldo próprio (`OWN`) sem tocar custódia.

        E4 (22/12/2026): a contagem é comparada com o saldo do fim do dia em que foi feita, não com o de
        hoje. Diferença = contado − saldo naquela data; ela entra no saldo de hoje.

        L-02 (decisão de 24/12/2026): a contagem antiga com diferença é recusada quando já há outra, mais
        nova, do mesmo produto. As duas mediram a mesma falta, e ela seria descontada duas vezes.
        """
        SessionContext.require_permission(Permission.INVENTORY_WRITE)

        cmd_id = (command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de contagem física é obrigatório.")
        if not items:
            raise ValidationError("Informe ao menos um produto na contagem física.")
        ref_date = check_money_date(count_date or date.today(), date.today(), what="da contagem")
        clean_reason = (reason or "").strip()
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s, device_id=self.inventory_repo._device_id)
                coordinator.acquire_begin_immediate()

                # Idempotência por command_id: se já há movimentos PHYSICAL_COUNT com este command_id
                from sqlalchemy import select as sa_select

                prior_movs = s.execute(
                    sa_select(InventoryMovementModel).where(
                        InventoryMovementModel.reference_type == "PHYSICAL_COUNT",
                        InventoryMovementModel.reference_id == cmd_id,
                        InventoryMovementModel.deleted_at.is_(None),
                    )
                ).scalars().all()
                already_applied = s.execute(
                    sa_select(AuditLogModel.details_json).where(
                        AuditLogModel.entity_name == "InventoryMovement", AuditLogModel.entity_id == cmd_id
                    ).limit(1)
                ).first()
                digest = self._count_digest(ref_date, clean_reason, items)
                if prior_movs or already_applied is not None:  # E17: também a contagem sem diferença
                    # E8B-05: repetir o envio devolve a mesma resposta; outro conteúdo com o mesmo código é recusado.
                    details = json.loads((already_applied.details_json if already_applied else None) or "{}")
                    if details.get("request_digest", digest) != digest:
                        raise ValidationError("O identificador desta contagem já foi usado com outros dados.")
                    return self._repeated_count(cmd_id, ref_date, clean_reason, items, prior_movs, session=s)

                seen_products: set[str] = set()
                adjustments: list[PhysicalCountAdjustmentDTO] = []
                movements_created = 0

                for item in items:
                    if item.product_id in seen_products:
                        raise ValidationError("Não repita o mesmo produto na mesma contagem física.")
                    seen_products.add(item.product_id)

                    product = self.product_repo.get_by_id(item.product_id, session=s)
                    if product is None:
                        raise EntityNotFoundError(f"Produto com ID '{item.product_id}' não encontrado.")
                    if not product.is_active:
                        raise ValidationError(
                            f"O produto '{product.name}' está inativo e não pode participar da contagem física."
                        )

                    counted = parse_quantity(item.counted_quantity, exact=True)
                    if counted < Decimal("0.000"):
                        raise ValidationError(
                            f"A quantidade contada de '{product.name}' não pode ser negativa."
                        )

                    expected = self.inventory_repo.get_balance_by_product(
                        product.id, session=s, unit=product.default_unit, custody_regime="OWN", until=ref_date
                    )
                    variance = (counted - expected).quantize(Decimal("0.001"))

                    mov_id: str | None = None
                    if variance != Decimal("0.000"):
                        if not clean_reason:
                            raise ValidationError(
                                "Informe o motivo ou observação da contagem física quando houver divergência."
                            )
                        self._refuse_outdated_count(s, product, expected, ref_date)
                        if variance < Decimal("0.000"):
                            reserved = self.inventory_repo.get_active_reserved_by_product(product.id, session=s)
                            today_balance = self.inventory_repo.get_balance_by_product(
                                product.id, session=s, unit=product.default_unit, custody_regime="OWN"
                            )
                            if today_balance + variance < 0:
                                raise ValidationError(
                                    f"A diferença de '{product.name}' ({format_quantity(-variance, product.default_unit)}) é "
                                    f"maior que o saldo de hoje ({format_quantity(today_balance, product.default_unit)}). "
                                    "Conte de novo e lance com a data de hoje."
                                )
                            if today_balance + variance < reserved:
                                raise ValidationError(
                                    f"A contagem de '{product.name}' ({format_quantity(counted, product.default_unit)}) "
                                    f"é menor que o saldo em reserva ativa ({format_quantity(reserved, product.default_unit)}). "
                                    "Libere a reserva antes de registrar a baixa de inventário."
                                )
                            lowest, when = self.inventory_repo.lowest_balance_since(
                                product.id, ref_date, unit=product.default_unit, custody_regime="OWN", session=s
                            )
                            if ref_date < date.today() and lowest + variance < 0:
                                raise ValidationError(
                                    f"A diferença de '{product.name}' ({format_quantity(-variance, product.default_unit)}) é "
                                    f"maior que o saldo de {format_date(when)} "
                                    f"({format_quantity(lowest, product.default_unit)}). "
                                    "Conte de novo e lance com a data de hoje."
                                )
                            mov_type = MovementType.EXIT_INVENTORY_ADJUSTMENT
                            qty_abs = (-variance).quantize(Decimal("0.001"))
                        else:
                            mov_type = MovementType.ENTRY_INVENTORY_ADJUSTMENT
                            qty_abs = variance

                        mov = InventoryMovement(
                            product_id=product.id,
                            movement_type=mov_type,
                            quantity=qty_abs,
                            unit=product.default_unit,
                            movement_date=ref_date,
                            reference_type="PHYSICAL_COUNT",
                            reference_id=cmd_id,
                            notes=f"Contagem física guiada: {clean_reason}",
                            responsible_user=operator_name,
                            custody_regime="OWN",
                        )
                        mov.validate()
                        saved = self.inventory_repo.add_movement(mov, commit=False, session=s)
                        mov_id = saved.id
                        movements_created += 1

                    adjustments.append(
                        PhysicalCountAdjustmentDTO(
                            product_id=product.id,
                            product_name=product.name,
                            unit=product.default_unit,
                            expected_quantity=expected,
                            counted_quantity=counted,
                            variance=variance,
                            movement_id=mov_id,
                        )
                    )

                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="InventoryMovement",
                    entity_id=cmd_id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "type": "PHYSICAL_COUNT",
                        "count_date": ref_date.isoformat(),
                        "reason": clean_reason,
                        "items_checked": len(adjustments),
                        "movements_created": movements_created,
                        "counted_product_ids": sorted(seen_products),
                        "request_digest": digest,
                    },
                    session=s,
                )
                s.commit()
                return PhysicalCountResultDTO(
                    command_id=cmd_id,
                    count_date=ref_date,
                    reason=clean_reason,
                    adjustments=adjustments,
                    movements_created=movements_created,
                )
            except Exception:
                s.rollback()
                raise
