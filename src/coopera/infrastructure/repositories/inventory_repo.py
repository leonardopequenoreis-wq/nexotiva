# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de persistência para movimentações de estoque (Kardex) da cooperativa."""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from coopera.domain.entities import InventoryMovement, ensure_utc
from coopera.domain.exceptions import ValidationError
from coopera.domain.stock_notes import (
    DELIVERY_NOTE,
    REJECTION_NOTE,
    RELEASE_REFERENCE,
    RETURN_NOTE,
    REVOKE_REFERENCE,
)
from coopera.domain.value_objects import (
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    SaleStatus,
    SyncOperation,
    SyncStatus,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    DeliveryRejectionDestinationModel,
    InventoryMovementModel,
    ProductModel,
    SaleDeliveryModel,
    SaleItemModel,
    SaleModel,
    StockReservationModel,
)
from coopera.infrastructure.repositories.base_repo import BaseRepository

_ENTRY_TYPES = frozenset(t.value for t in MovementType if t.is_entry)
_EXIT_TYPES = frozenset(t.value for t in MovementType if t.is_exit)


def holding_stock(today: date) -> tuple[ColumnElement[bool], ...]:
    """Reservas que seguram estoque em ``today``: ativas e no prazo (a mesma regra de ``current_status``)."""
    return (
        StockReservationModel.status == "ACTIVE",
        StockReservationModel.deleted_at.is_(None),
        or_(StockReservationModel.expires_on.is_(None), StockReservationModel.expires_on >= today),
    )


def _shown_day() -> ColumnElement[date]:
    """O dia do movimento que a tela mostra: a data própria ou, no registro anterior à versão 010 do banco, o
    dia local em que foi gravado. Toda conta "até tal dia" usa esta regra (E8B-07)."""
    move = InventoryMovementModel
    return func.coalesce(move.movement_date, func.date(move.created_at, "localtime"))


def _as_date(value: object) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _cited(row, note: str) -> str:
    """O começo do código da venda ou da entrega, que a observação do movimento traz (stock_notes)."""
    text = row.notes or ""
    return text[len(note) + 1:][:8] if text.startswith(f"{note} ") else ""


def _sales_of_deliveries(rows) -> dict[str, str]:
    """De cada entrega em partes, o começo do código da venda. A recusa cita só a entrega."""
    return {row.reference_id[:8]: _cited(row, DELIVERY_NOTE) for row in rows if row.reference_type == "SALE_DELIVERY"}


def _sale_code(row, sale_of_delivery: dict[str, str]) -> str:
    """O começo do código da venda a que o movimento pertence; vazio se não for de venda."""
    if row.reference_type in ("SALE", "SALE_REVERSAL"):
        return row.reference_id[:8]
    if row.reference_type == "SALE_DELIVERY":
        return _cited(row, DELIVERY_NOTE)
    if row.reference_type == "SALE_RETURN":
        return _cited(row, RETURN_NOTE)
    if row.reference_type == "SALE_REJECTION":
        return sale_of_delivery.get(_cited(row, REJECTION_NOTE), "")
    return ""


@dataclass(frozen=True)
class _Undone:
    """Parte de um movimento que foi desfeita: em que dia, de que dia ela era e quanto (saída negativa)."""

    day: date
    original_day: date
    quantity: Decimal


class InventoryRepository(BaseRepository):
    """Repositório para registro e consulta do livro razão Kardex de estoque físico."""

    # ------------------------------------------------------------------
    # Conversões modelo ↔ domínio
    # ------------------------------------------------------------------

    def _to_domain(self, model: InventoryMovementModel) -> InventoryMovement:
        return InventoryMovement(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            product_id=model.product_id,
            movement_type=MovementType(model.movement_type) if model.movement_type in MovementType._value2member_map_ else MovementType.ENTRY_PRODUCTION,
            quantity=Decimal(str(model.quantity)),
            unit_cost=Decimal(str(model.unit_cost)) if model.unit_cost is not None else None,
            total_cost=Decimal(str(model.total_cost)) if model.total_cost is not None else None,
            reference_type=model.reference_type,
            reference_id=model.reference_id,
            notes=model.notes,
            movement_date=model.movement_date,
            unit=model.unit,
            batch_or_lot=model.batch_or_lot,
            responsible_user=model.responsible_user,
            custody_regime=model.custody_regime or "OWN",
            receiving_id=model.receiving_id,
        )

    def _to_model(self, entity: InventoryMovement) -> InventoryMovementModel:
        return InventoryMovementModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            product_id=entity.product_id,
            movement_type=entity.movement_type.value,
            quantity=entity.quantity,
            unit_cost=entity.unit_cost,
            total_cost=entity.total_cost,
            reference_type=entity.reference_type,
            reference_id=entity.reference_id,
            notes=entity.notes,
            movement_date=entity.movement_date,
            unit=entity.unit,
            batch_or_lot=entity.batch_or_lot,
            responsible_user=entity.responsible_user,
            custody_regime=entity.custody_regime or "OWN",
            receiving_id=entity.receiving_id,
        )

    # ------------------------------------------------------------------
    # Escrita
    # ------------------------------------------------------------------

    def add_movement(
        self,
        movement: InventoryMovement,
        commit: bool = True,
        session: Session | None = None,
    ) -> InventoryMovement:
        """Registra uma nova movimentação de estoque (entrada ou saída)."""
        sess = self._get_session(session)
        is_external = session is not None
        ctx = self.prepare_sync_mutation(
            entity_type="InventoryMovement",
            entity_id=movement.id,
            operation=SyncOperation.CREATE,
            session=sess,
        )
        model = self._to_model(movement)
        sess.add(model)
        self.complete_sync_mutation(ctx, new_data=model, session=sess)
        if commit and not is_external:
            sess.commit()
            sess.refresh(model)
        else:
            sess.flush()
        return self._to_domain(model)

    # ------------------------------------------------------------------
    # Leitura
    # ------------------------------------------------------------------

    def list_movements(
        self,
        product_id: str | None = None,
        movement_type: MovementType | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        session: Session | None = None,
        *,
        operational_dates: bool = False,
    ) -> list[InventoryMovement]:
        """Lista movimentações com filtros opcionais por produto, tipo, e intervalo de datas."""
        sess = self._get_session(session)
        stmt = select(InventoryMovementModel).where(
            InventoryMovementModel.deleted_at.is_(None)
        )

        if product_id is not None:
            stmt = stmt.where(InventoryMovementModel.product_id == product_id)

        if movement_type is not None:
            stmt = stmt.where(InventoryMovementModel.movement_type == movement_type.value)

        local_tz = datetime.now().astimezone().tzinfo or UTC

        if start_date is not None:
            start_dt = (
                ensure_utc(start_date)
                if isinstance(start_date, datetime)
                else datetime.combine(start_date, time.min, tzinfo=local_tz).astimezone(UTC)
            )
            physical_start = start_date.date() if isinstance(start_date, datetime) else start_date
            creation_test = InventoryMovementModel.created_at >= start_dt
            if operational_dates:
                stmt = stmt.where(or_(
                    InventoryMovementModel.movement_date >= physical_start,
                    and_(InventoryMovementModel.movement_date.is_(None), creation_test),
                ))
            else:
                stmt = stmt.where(creation_test)

        if end_date is not None:
            end_exclusive = (
                ensure_utc(end_date) + timedelta(microseconds=1)
                if isinstance(end_date, datetime)
                else datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=local_tz).astimezone(UTC)
            )
            physical_end = end_date.date() if isinstance(end_date, datetime) else end_date
            creation_test = InventoryMovementModel.created_at < end_exclusive
            if operational_dates:
                stmt = stmt.where(or_(
                    InventoryMovementModel.movement_date <= physical_end,
                    and_(InventoryMovementModel.movement_date.is_(None), creation_test),
                ))
            else:
                stmt = stmt.where(creation_test)

        # Pela data que a tela mostra; a hora do registro só desempata movimentos do mesmo dia.
        stmt = stmt.order_by(_shown_day().desc(), InventoryMovementModel.created_at.desc())
        models = sess.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def _assert_scalar_units(self, session: Session, product_id: str | None) -> None:
        """Recusa totais sem dimensão quando o histórico é ambíguo."""
        move = InventoryMovementModel
        units = func.nullif(func.lower(func.trim(move.unit)), "")
        stmt = select(move.product_id).where(move.deleted_at.is_(None))
        if product_id is not None:
            stmt = stmt.where(move.product_id == product_id)
        stmt = stmt.group_by(move.product_id).having(or_(
            func.count(func.distinct(units)) > 1,
            func.count(units) != func.count(move.id),
        ))
        if session.scalar(stmt.limit(1)) is not None:
            raise ValidationError("Confira a unidade do histórico antes de consultar um saldo agregado.")

    def get_balance_by_product(
        self,
        product_id: str,
        session: Session | None = None,
        *,
        unit: str | None = None,
        custody_regime: str | None = None,
        until: date | None = None,
    ) -> Decimal:
        """Calcula o saldo de estoque de um produto (entradas – saídas), hoje ou no fim do dia ``until``."""
        sess = self._get_session(session)
        if unit is None:
            self._assert_scalar_units(sess, product_id)

        stmt_entries = select(func.sum(InventoryMovementModel.quantity)).where(
            and_(
                InventoryMovementModel.product_id == product_id,
                InventoryMovementModel.movement_type.in_(_ENTRY_TYPES),
                InventoryMovementModel.deleted_at.is_(None),
            )
        )
        stmt_exits = select(func.sum(InventoryMovementModel.quantity)).where(
            and_(
                InventoryMovementModel.product_id == product_id,
                InventoryMovementModel.movement_type.in_(_EXIT_TYPES),
                InventoryMovementModel.deleted_at.is_(None),
            )
        )
        if custody_regime is not None:
            stmt_entries = stmt_entries.where(InventoryMovementModel.custody_regime == custody_regime)
            stmt_exits = stmt_exits.where(InventoryMovementModel.custody_regime == custody_regime)
        if until is not None:
            stmt_entries = stmt_entries.where(_shown_day() <= until)
            stmt_exits = stmt_exits.where(_shown_day() <= until)

        if unit is not None:
            unknown_stmt = select(InventoryMovementModel.id).where(
                InventoryMovementModel.product_id == product_id,
                InventoryMovementModel.movement_type.in_(_EXIT_TYPES),
                InventoryMovementModel.unit.is_(None),
                InventoryMovementModel.deleted_at.is_(None),
            )
            if custody_regime is not None:  # saída antiga do estoque próprio não impede a conta da custódia
                unknown_stmt = unknown_stmt.where(InventoryMovementModel.custody_regime == custody_regime)
            unknown_exit = sess.scalar(unknown_stmt.limit(1))
            if unknown_exit is not None:
                raise ValidationError("Confirme a unidade das saídas legadas antes de movimentar o saldo deste produto.")
            unit_filter = func.lower(func.trim(InventoryMovementModel.unit)) == unit.strip().lower()
            stmt_entries = stmt_entries.where(unit_filter)
            stmt_exits = stmt_exits.where(unit_filter)
        total_entries = sess.execute(stmt_entries).scalar_one_or_none()
        total_exits = sess.execute(stmt_exits).scalar_one_or_none()

        entries = Decimal(str(total_entries)) if total_entries is not None else Decimal("0.000")
        exits = Decimal(str(total_exits)) if total_exits is not None else Decimal("0.000")
        return (entries - exits).quantize(Decimal("0.001"))

    def lowest_balance_since(
        self, product_id: str, since: date, *, unit: str, custody_regime: str, session: Session | None = None
    ) -> tuple[Decimal, date]:
        """O menor saldo de fim de dia entre ``since`` e hoje, e o primeiro dia em que ele aconteceu (L-05).

        Uma saída com data antiga diminui o saldo de todos os dias seguintes: ela só cabe se couber no menor.
        O que voltou por venda cancelada ou liberação revogada conta desde o dia da saída desfeita: aquela
        saída não valeu. Sem isso, corrigir uma venda de ontem era impossível.
        """
        sess = self._get_session(session)
        balance = self.get_balance_by_product(
            product_id, session=sess, unit=unit, custody_regime=custody_regime, until=since
        )
        move, day = InventoryMovementModel, _shown_day()
        changes: dict[date, Decimal] = {}
        for when, kind, quantity in sess.execute(
            select(day, move.movement_type, move.quantity).where(
                move.product_id == product_id, move.deleted_at.is_(None), move.custody_regime == custody_regime,
                func.lower(func.trim(move.unit)) == unit.strip().lower(), day > since,
            )
        ):
            key = _as_date(when)
            changes[key] = changes.get(key, Decimal("0.000")) + (quantity if kind in _ENTRY_TYPES else -quantity)
        for undo in self._undone(sess, product_id, custody_regime, unit):
            if undo.day > since and undo.original_day < undo.day:
                changes[undo.day] -= undo.quantity
                if undo.original_day <= since:
                    balance += undo.quantity
                else:
                    changes[undo.original_day] = changes.get(undo.original_day, Decimal("0.000")) + undo.quantity
        lowest = (balance, since)
        for when in sorted(changes):
            balance += changes[when]
            if balance < lowest[0]:
                lowest = (balance, when)
        return lowest

    def _undone(self, sess: Session, product_id: str, custody_regime: str, unit: str) -> list[_Undone]:
        """Vendas canceladas e liberações revogadas: o dia em que foram desfeitas e o do movimento original.

        Da venda cancelada, contam também a devolução e a recusa que já tinham voltado ao estoque. Cada volta
        desfaz as saídas mais novas feitas até aquele dia, e cada saída é desfeita uma vez só.
        """
        move = InventoryMovementModel
        rows = sess.execute(
            select(
                move.reference_type, move.reference_id, move.movement_type, move.quantity, move.notes,
                _shown_day().label("day"),
            ).where(
                move.product_id == product_id, move.deleted_at.is_(None), move.custody_regime == custody_regime,
                func.lower(func.trim(move.unit)) == unit.strip().lower(), move.reference_id.is_not(None),
                move.reference_type.in_((
                    "SALE_REVERSAL", "SALE", "SALE_DELIVERY", "SALE_RETURN", "SALE_REJECTION",
                    RELEASE_REFERENCE, REVOKE_REFERENCE,
                )),
            )
        ).all()
        cancelled = {
            sale_id[:8] for sale_id in sess.scalars(
                select(SaleModel.id).join(SaleItemModel, SaleItemModel.sale_id == SaleModel.id).where(
                    SaleModel.status == SaleStatus.CANCELLED.value, SaleItemModel.product_id == product_id
                )
            )
        }

        sale_of_delivery = _sales_of_deliveries(rows)
        exits: dict[str, list[list]] = {}  # venda ou liberação -> [dia, quanto falta desfazer]
        for row in rows:
            if row.reference_type in ("SALE", "SALE_DELIVERY"):
                key = _sale_code(row, sale_of_delivery)
            elif row.reference_type == RELEASE_REFERENCE:
                key = row.reference_id
            else:
                continue
            exits.setdefault(key, []).append([_as_date(row.day), row.quantity])
        for pending in exits.values():
            pending.sort(key=lambda pair: pair[0], reverse=True)
        found = []
        for row in sorted(rows, key=lambda row: _as_date(row.day)):
            if row.reference_type in ("SALE_REVERSAL", "SALE_RETURN", "SALE_REJECTION"):
                key = _sale_code(row, sale_of_delivery)
            elif row.reference_type == REVOKE_REFERENCE:
                key = row.reference_id
            else:
                continue
            if row.reference_type != REVOKE_REFERENCE and key not in cancelled:
                continue
            day, left = _as_date(row.day), row.quantity
            sign = 1 if row.movement_type in _ENTRY_TYPES else -1
            for original in exits.get(key, ()):
                part = min(left, original[1])
                if part > 0 and original[0] <= day:
                    found.append(_Undone(day, original[0], sign * part))
                    original[1] -= part
                    left -= part
        return found

    def undone_after(self, product_id: str, day: date, *, unit: str, session: Session | None = None) -> date | None:
        """Dia em que se desfez, depois de ``day``, um movimento do estoque próprio feito até ``day``."""
        found = self._undone(self._get_session(session), product_id, "OWN", unit)
        return max((undo.day for undo in found if undo.original_day <= day < undo.day), default=None)

    def later_count(self, product_id: str, after: date, session: Session | None = None) -> date | None:
        """Data da contagem física mais nova deste produto depois de ``after``, se houver (L-02).

        A contagem com diferença está nos movimentos, inclusive os de outra estação. A que bateu com o livro
        só fica na auditoria desta estação.
        """
        counts = self._counts(self._get_session(session), product_id)
        return max((day for day, _recorded in counts if day > after), default=None)

    def last_movement_day(self, product_id: str | None, *, custody_regime: str, session: Session | None = None) -> date | None:
        """O dia da movimentação mais nova do produto, ou de todos; pode ser amanhã (X-07)."""
        move = InventoryMovementModel
        day = self._get_session(session).scalar(select(func.max(_shown_day())).where(
            or_(product_id is None, move.product_id == product_id), move.deleted_at.is_(None),
            move.custody_regime == custody_regime,
        ))
        return None if day is None else _as_date(day)

    def _counts(self, sess: Session, product_id: str) -> list[tuple[date, datetime]]:
        """Contagens físicas do produto: o dia contado e quando foi gravada."""
        move, log = InventoryMovementModel, AuditLogModel
        found = [
            (_as_date(day), ensure_utc(recorded))
            for day, recorded in sess.execute(select(_shown_day(), move.created_at).where(
                move.product_id == product_id, move.reference_type == "PHYSICAL_COUNT", move.deleted_at.is_(None),
            ))
        ]
        for text, recorded in sess.execute(select(log.details_json, log.timestamp).where(
            log.entity_name == "InventoryMovement", log.details_json.contains("counted_product_ids"),
            log.details_json.contains(product_id),
        )):
            details = json.loads(text)
            if product_id in details.get("counted_product_ids", ()):
                found.append((date.fromisoformat(details["count_date"]), ensure_utc(recorded)))
        return found

    def counted_while_out(self, sale_id: str, product_id: str, session: Session | None = None) -> date | None:
        """Dia da contagem mais nova feita com o produto desta venda já descontado do livro, se houver.

        Fórmula: em cada contagem, saídas da venda - voltas, só do que tinha data até o dia contado e já
        estava gravado. Acima de zero, a contagem já conferiu o estoque sem esse produto.
        """
        sess = self._get_session(session)
        move = InventoryMovementModel
        rows = sess.execute(
            select(
                move.reference_type, move.reference_id, move.movement_type, move.quantity, move.notes, move.created_at,
                _shown_day().label("day"),
            ).where(
                move.product_id == product_id, move.deleted_at.is_(None), move.reference_id.is_not(None),
                move.reference_type.in_(("SALE", "SALE_DELIVERY", "SALE_RETURN", "SALE_REJECTION")),
            )
        ).all()
        sale_of_delivery = _sales_of_deliveries(rows)
        own = [row for row in rows if _sale_code(row, sale_of_delivery) == sale_id[:8]]

        def out(day: date, recorded: datetime) -> Decimal:
            return sum(
                (
                    row.quantity if row.movement_type in _EXIT_TYPES else -row.quantity
                    for row in own if _as_date(row.day) <= day and ensure_utc(row.created_at) <= recorded
                ),
                Decimal("0.000"),
            )

        return max((day for day, recorded in self._counts(sess, product_id) if out(day, recorded) > 0), default=None)

    def own_balances(self, until: date) -> dict[str, Decimal]:
        """Saldo próprio no fim do dia ``until`` de cada produto com movimento, na unidade do cadastro."""
        move = InventoryMovementModel
        unknown_exit = (
            select(move.id)
            .join(ProductModel, ProductModel.id == move.product_id)
            .where(
                ProductModel.is_active.is_(True), ProductModel.deleted_at.is_(None), move.deleted_at.is_(None),
                move.movement_type.in_(_EXIT_TYPES), move.unit.is_(None), move.custody_regime == "OWN",
            )
        )
        if self.session.scalar(unknown_exit.limit(1)) is not None:
            raise ValidationError("Confirme a unidade das saídas legadas antes de movimentar o saldo deste produto.")
        totals = self.get_entries_and_exits_by_product(match_catalog_unit=True, custody_regime="OWN", until=until)
        return {product_id: entries - exits for product_id, (entries, exits) in totals.items()}

    def get_entries_and_exits_by_product(
        self,
        product_id: str | None = None,
        session: Session | None = None,
        *,
        match_catalog_unit: bool = False,
        custody_regime: str | None = None,
        until: date | None = None,
    ) -> dict[str, tuple[Decimal, Decimal]]:
        """Retorna {product_id: (total_entradas, total_saidas)}, hoje ou no fim do dia ``until``, numa só consulta."""
        sess = self._get_session(session)
        if not match_catalog_unit:
            self._assert_scalar_units(sess, product_id)

        stmt = (
            select(
                InventoryMovementModel.product_id,
                InventoryMovementModel.movement_type,
                func.sum(InventoryMovementModel.quantity).label("total"),
            )
            .where(InventoryMovementModel.deleted_at.is_(None))
        )
        if product_id is not None:
            stmt = stmt.where(InventoryMovementModel.product_id == product_id)
        if custody_regime is not None:
            stmt = stmt.where(InventoryMovementModel.custody_regime == custody_regime)
        if until is not None:
            stmt = stmt.where(_shown_day() <= until)
        if match_catalog_unit:
            stmt = stmt.join(ProductModel, ProductModel.id == InventoryMovementModel.product_id).where(
                func.lower(func.trim(InventoryMovementModel.unit))
                == func.lower(func.trim(ProductModel.default_unit)),
            )
        stmt = stmt.group_by(
            InventoryMovementModel.product_id,
            InventoryMovementModel.movement_type,
        )

        entries: dict[str, Decimal] = {}
        exits: dict[str, Decimal] = {}
        for row in sess.execute(stmt).all():
            if row.total is None:
                continue
            qty = Decimal(str(row.total))
            if row.movement_type in _ENTRY_TYPES:
                entries[row.product_id] = entries.get(row.product_id, Decimal("0.000")) + qty
            else:
                exits[row.product_id] = exits.get(row.product_id, Decimal("0.000")) + qty

        all_ids = set(entries.keys()) | set(exits.keys())
        return {
            pid: (
                entries.get(pid, Decimal("0.000")).quantize(Decimal("0.001")),
                exits.get(pid, Decimal("0.000")).quantize(Decimal("0.001")),
            )
            for pid in all_ids
        }

    def get_entries_and_exits_by_regime(
        self,
        product_id: str | None = None,
        session: Session | None = None,
        *,
        match_catalog_unit: bool = False,
    ) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
        """Retorna {product_id: {'OWN': (ent, sai), 'CUSTODY': (ent, sai)}} em consulta SQL única."""
        return self.get_regime_totals_and_custody_releases(
            product_id, session, match_catalog_unit=match_catalog_unit
        )[0]

    def get_regime_totals_and_custody_releases(
        self,
        product_id: str | None = None,
        session: Session | None = None,
        *,
        match_catalog_unit: bool = False,
    ) -> tuple[
        dict[str, dict[str, tuple[Decimal, Decimal]]],
        dict[str, tuple[Decimal, Decimal]],
    ]:
        """Totais por regime e baixas de custódia, numa única consulta SQL (sem N+1).

        Primeiro item: {product_id: {'OWN': (ent, sai), 'CUSTODY': (ent, sai)}}, como sempre.
        Segundo item: {product_id: (entrada, saída)} do que não é chegada nem saída de produto:
        baixas de custódia para próprio e movimentos desfeitos (venda cancelada, entrega estornada).

        U5 (Inc 225): a baixa de custódia é uma troca interna de regime (sai da custódia e entra
        no próprio), não um produto que chegou ou saiu da cooperativa. A tela desconta estes
        valores de Entradas/Saídas; os saldos por regime continuam usando os dois lados. As duas
        contas saem da mesma consulta, com os mesmos filtros de unidade e exclusão lógica (o teste
        A-02 limita a posição de estoque a poucas consultas constantes).
        """
        sess = self._get_session(session)
        if not match_catalog_unit:
            self._assert_scalar_units(sess, product_id)
        # O que descontar de (entradas, saídas) para cada tipo de movimento interno.
        _RELEASE_TYPES = {
            MovementType.ENTRY_CUSTODY_RELEASE.value: (0,),
            MovementType.EXIT_CUSTODY_RELEASE.value: (1,),
            # C10 (22/12/2026): cancelar a venda ou estornar a entrega desfaz o movimento original.
            # O par sai das duas somas, como se nada tivesse chegado ou saído.
            MovementType.ENTRY_SALE_REVERSAL.value: (0, 1),
            MovementType.EXIT_RECEIVING_REVERSAL.value: (0, 1),
        }
        stmt = (
            select(
                InventoryMovementModel.product_id,
                InventoryMovementModel.custody_regime,
                InventoryMovementModel.movement_type,
                func.sum(InventoryMovementModel.quantity).label("total"),
            )
            .where(InventoryMovementModel.deleted_at.is_(None))
        )
        if product_id is not None:
            stmt = stmt.where(InventoryMovementModel.product_id == product_id)
        if match_catalog_unit:
            stmt = stmt.join(ProductModel, ProductModel.id == InventoryMovementModel.product_id).where(
                func.lower(func.trim(InventoryMovementModel.unit))
                == func.lower(func.trim(ProductModel.default_unit)),
            )
        stmt = stmt.group_by(
            InventoryMovementModel.product_id,
            InventoryMovementModel.custody_regime,
            InventoryMovementModel.movement_type,
        )
        acc: dict[str, dict[str, list[Decimal]]] = {}
        releases: dict[str, list[Decimal]] = {}
        for row in sess.execute(stmt).all():
            if row.total is None:
                continue
            regime = "CUSTODY" if row.custody_regime == "CUSTODY" else "OWN"
            qty = Decimal(str(row.total))
            bucket = acc.setdefault(
                row.product_id,
                {
                    "OWN": [Decimal("0.000"), Decimal("0.000")],
                    "CUSTODY": [Decimal("0.000"), Decimal("0.000")],
                },
            )
            if row.movement_type in _ENTRY_TYPES:
                bucket[regime][0] += qty
            else:
                bucket[regime][1] += qty
            for side in _RELEASE_TYPES.get(row.movement_type, ()):
                releases.setdefault(row.product_id, [Decimal("0.000"), Decimal("0.000")])[side] += qty
        by_regime = {
            pid: {
                "OWN": (
                    reg["OWN"][0].quantize(Decimal("0.001")),
                    reg["OWN"][1].quantize(Decimal("0.001")),
                ),
                "CUSTODY": (
                    reg["CUSTODY"][0].quantize(Decimal("0.001")),
                    reg["CUSTODY"][1].quantize(Decimal("0.001")),
                ),
            }
            for pid, reg in acc.items()
        }
        release_totals = {
            pid: (vals[0].quantize(Decimal("0.001")), vals[1].quantize(Decimal("0.001")))
            for pid, vals in releases.items()
        }
        return by_regime, release_totals

    def get_active_reserved_by_product(
        self,
        product_id: str,
        session: Session | None = None,
        *,
        exclude_reservation_id: str | None = None,
    ) -> Decimal:
        """Retorna o total reservado e ainda no prazo para o produto (F14)."""
        sess = self._get_session(session)
        stmt = select(func.sum(StockReservationModel.quantity)).where(
            StockReservationModel.product_id == product_id, *holding_stock(date.today())
        )
        if exclude_reservation_id is not None:
            stmt = stmt.where(StockReservationModel.id != exclude_reservation_id)
        total = sess.execute(stmt).scalar_one_or_none()
        return Decimal(str(total)).quantize(Decimal("0.001")) if total is not None else Decimal("0.000")

    def get_active_reserved_totals(
        self,
        product_id: str | None = None,
        session: Session | None = None,
    ) -> dict[str, Decimal]:
        """Retorna {product_id: total_reservado_ativo} em consulta agregada única."""
        sess = self._get_session(session)
        stmt = (
            select(
                StockReservationModel.product_id,
                func.sum(StockReservationModel.quantity).label("total"),
            )
            .where(*holding_stock(date.today()))
            .group_by(StockReservationModel.product_id)
        )
        if product_id is not None:
            stmt = stmt.where(StockReservationModel.product_id == product_id)
        return {
            row.product_id: Decimal(str(row.total)).quantize(Decimal("0.001"))
            for row in sess.execute(stmt).all()
            if row.total is not None
        }

    def products_with_unallocated_stock(self, product_id: str | None = None) -> set[str]:
        """Identifica histórico com unidade ausente ou diferente do cadastro atual."""
        move = InventoryMovementModel
        stmt = (
            select(move.product_id).distinct()
            .join(ProductModel, ProductModel.id == move.product_id)
            .where(move.deleted_at.is_(None), or_(
                move.unit.is_(None),
                func.lower(func.trim(move.unit)) != func.lower(func.trim(ProductModel.default_unit)),
            ))
        )
        if product_id is not None:
            stmt = stmt.where(move.product_id == product_id)
        return set(self.session.scalars(stmt))

    def legacy_unit_summary(self) -> list[tuple[str, str, str, int, datetime, datetime]]:
        """Agrupa por produto os movimentos sem unidade: nome, unidade atual, total e período."""
        move = InventoryMovementModel
        stmt = (
            select(
                move.product_id,
                ProductModel.name,
                ProductModel.default_unit,
                func.count(move.id),
                func.min(move.created_at),
                func.max(move.created_at),
            )
            .join(ProductModel, ProductModel.id == move.product_id)
            .where(move.deleted_at.is_(None), move.unit.is_(None))
            .group_by(move.product_id, ProductModel.name, ProductModel.default_unit)
            .order_by(ProductModel.name, move.product_id)
        )
        return [tuple(row) for row in self.session.execute(stmt)]

    def legacy_movement_ids(self, product_id: str) -> list[str]:
        """Lista os movimentos sem unidade de um produto, do mais antigo ao mais recente."""
        move = InventoryMovementModel
        stmt = (
            select(move.id)
            .where(move.product_id == product_id, move.deleted_at.is_(None), move.unit.is_(None))
            .order_by(move.created_at, move.id)
        )
        return list(self.session.scalars(stmt))

    def known_units(self, product_id: str) -> set[str]:
        """Unidades já registradas no histórico do produto, como gravadas."""
        move = InventoryMovementModel
        stmt = select(move.unit).distinct().where(
            move.product_id == product_id, move.deleted_at.is_(None), move.unit.is_not(None),
        )
        return {unit.strip() for unit in self.session.scalars(stmt) if unit and unit.strip()}

    def movement_product_id(self, movement_id: str) -> str | None:
        model = self.session.get(InventoryMovementModel, movement_id)
        return None if model is None or model.deleted_at is not None else model.product_id

    def assign_legacy_unit(self, movement_id: str, unit: str) -> InventoryMovement:
        """Complementa unidade ausente sob a transação do chamador."""
        model = self.session.get(InventoryMovementModel, movement_id)
        if model is None or model.deleted_at is not None or model.unit is not None:
            raise ValidationError("Selecione uma movimentação legada sem unidade informada.")
        context = self.prepare_sync_mutation(
            "InventoryMovement", model.id, SyncOperation.UPDATE, model, model.version,
        )
        model.unit = unit
        model.version += 1
        model.updated_at = datetime.now(UTC)
        self.session.flush()
        self.complete_sync_mutation(context, model)
        return self._to_domain(model)

    def get_all_balances(self, session: Session | None = None) -> dict[str, Decimal]:
        """Retorna um dicionário {product_id: saldo} para todos os produtos com movimentação."""
        totals = self.get_entries_and_exits_by_product(session=session)
        return {
            pid: (entries - exits).quantize(Decimal("0.001"))
            for pid, (entries, exits) in totals.items()
        }

    def get_movements_for_reference(
        self,
        reference_type: str,
        reference_id: str,
        session: Session | None = None,
    ) -> list[InventoryMovement]:
        """Retorna todas as movimentações vinculadas a um documento de origem (ex.: venda, entrega)."""
        sess = self._get_session(session)
        stmt = (
            select(InventoryMovementModel)
            .where(
                and_(
                    InventoryMovementModel.reference_type == reference_type,
                    InventoryMovementModel.reference_id == reference_id,
                    InventoryMovementModel.deleted_at.is_(None),
                )
            )
            .order_by(InventoryMovementModel.created_at.asc())
        )
        models = sess.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def list_arrivals(self, until: date | None = None) -> list[tuple[str, str | None, date, Decimal]]:
        """O que chegou ao armazém até ``until`` (produto, unidade, dia, quantidade): recebimentos, entradas
        avulsas de produção e ajustes de inventário (é assim que entra o estoque inicial). Estorno e ajuste de
        saída vêm negativos. Perda, devolução, cancelamento e liberação não são mercadoria nova nem correção."""
        return self._dated_quantities(
            {
                MovementType.ENTRY_RECEIVING_CUSTODY: 1,
                MovementType.ENTRY_PRODUCTION: 1,
                MovementType.ENTRY_INVENTORY_ADJUSTMENT: 1,
                MovementType.EXIT_RECEIVING_REVERSAL: -1,
                MovementType.EXIT_INVENTORY_ADJUSTMENT: -1,
            },
            until,
        )

    def list_sale_returns(self, until: date | None = None) -> list[tuple[str, str | None, date, Decimal]]:
        """O que voltou do comprador e pode ser vendido de novo. Venda cancelada fica de fora: ela inteira já
        sai da conta das vendas, e somar a devolução dela contaria a mercadoria duas vezes."""
        cancelled = (
            select(SaleDeliveryModel.id)
            .join(SaleModel, SaleModel.id == SaleDeliveryModel.sale_id)
            .where(SaleModel.status == SaleStatus.CANCELLED.value)
        )
        rejected = select(DeliveryRejectionDestinationModel.id).where(
            DeliveryRejectionDestinationModel.source_id.in_(cancelled)
        )
        reference = func.coalesce(InventoryMovementModel.reference_id, "")
        returned = self._dated_quantities(
            {MovementType.ENTRY_SALE_RETURN: 1}, until, reference.not_in(cancelled), reference.not_in(rejected)
        )
        return returned + self._redelivered(until) if returned else []  # sem devolução não há reentrega a procurar

    def _redelivered(self, until: date | None) -> list[tuple[str, str | None, date, Decimal]]:
        """O que foi devolvido e saiu de novo para o mesmo comprador, em negativo.

        Sem isto, os mesmos 40 kg devolvidos e reentregues contavam como 40 kg a mais para vender e baixavam
        o custo do vendido. Reentrega é o que passa da quantidade vendida: a venda comum nasce toda entregue,
        e a venda entregue em partes só começa a reentregar depois de completar o que foi vendido. Repor o que
        se perdeu na recusa não conta aqui, porque aquela quantidade não tinha voltado ao estoque.
        """
        came_back: dict[str, Decimal] = {}
        returned = select(
            SaleDeliveryModel.sale_item_id, SaleDeliveryModel.delivery_date, SaleDeliveryModel.quantity
        ).where(
            SaleDeliveryModel.delivery_type == SaleDeliveryType.RETURN.value, SaleDeliveryModel.deleted_at.is_(None)
        )
        refused = (
            select(
                SaleDeliveryModel.sale_item_id,
                DeliveryRejectionDestinationModel.destination_date,
                DeliveryRejectionDestinationModel.quantity,
            )
            .join(SaleDeliveryModel, SaleDeliveryModel.id == DeliveryRejectionDestinationModel.source_id)
            .where(
                DeliveryRejectionDestinationModel.destination == RejectionDestination.RETURNED_TO_STOCK.value,
                DeliveryRejectionDestinationModel.deleted_at.is_(None),
                SaleDeliveryModel.deleted_at.is_(None),
            )
        )
        for source in (returned, refused):
            for item_id, day, quantity in self.session.execute(source):
                if until is None or day <= until:
                    came_back[item_id] = came_back.get(item_id, Decimal(0)) + Decimal(str(quantity))
        delivered_at_sale = (
            select(InventoryMovementModel.id)
            .where(
                InventoryMovementModel.reference_type == "SALE",
                InventoryMovementModel.reference_id == SaleModel.id,
                InventoryMovementModel.product_id == SaleItemModel.product_id,
                InventoryMovementModel.movement_type == MovementType.EXIT_SALE.value,
                InventoryMovementModel.deleted_at.is_(None),
            )
            .exists()
        )
        stmt = (
            select(
                SaleItemModel.id,
                SaleItemModel.product_id,
                SaleItemModel.unit,
                SaleItemModel.quantity,
                delivered_at_sale,
                SaleDeliveryModel.delivery_date,
                SaleDeliveryModel.quantity,
            )
            .join(SaleItemModel, SaleItemModel.id == SaleDeliveryModel.sale_item_id)
            .join(SaleModel, SaleModel.id == SaleDeliveryModel.sale_id)
            .where(
                SaleDeliveryModel.delivery_type == SaleDeliveryType.DELIVERY.value,
                SaleDeliveryModel.deleted_at.is_(None),
                SaleModel.deleted_at.is_(None),
                SaleModel.status != SaleStatus.CANCELLED.value,
            )
            .order_by(SaleDeliveryModel.delivery_date, SaleDeliveryModel.created_at)
        )
        still_owed: dict[str, Decimal] = {}
        rows = []
        for item_id, product_id, unit, sold, at_sale, day, raw_quantity in self.session.execute(stmt):
            quantity = Decimal(str(raw_quantity))
            owed = still_owed.setdefault(item_id, Decimal(0) if at_sale else Decimal(str(sold)))
            first_time = min(owed, quantity)
            still_owed[item_id] = owed - first_time
            again = min(quantity - first_time, came_back.get(item_id, Decimal(0)))
            if again > 0 and (until is None or day <= until):
                came_back[item_id] -= again
                rows.append((product_id, unit, day, -again))
        return rows

    def _dated_quantities(
        self, signs: dict[MovementType, int], until: date | None, *conditions
    ) -> list[tuple[str, str | None, date, Decimal]]:
        stmt = select(
            InventoryMovementModel.product_id,
            InventoryMovementModel.unit,
            InventoryMovementModel.movement_date,
            InventoryMovementModel.created_at,
            InventoryMovementModel.movement_type,
            InventoryMovementModel.quantity,
        ).where(
            InventoryMovementModel.deleted_at.is_(None),
            InventoryMovementModel.movement_type.in_(list(signs)),
            *conditions,
        )
        rows = []
        for product_id, unit, movement_date, created_at, kind, quantity in self.session.execute(stmt):
            # Movimento anterior à versão 010 não tem data própria: vale o dia em que foi gravado.
            day = movement_date or ensure_utc(created_at).astimezone().date()
            if until is None or day <= until:
                rows.append((product_id, unit, day, signs[MovementType(kind)] * Decimal(str(quantity))))
        return rows
