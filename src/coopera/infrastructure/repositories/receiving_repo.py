# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Persistência da origem e do recebimento com seus fatos de custódia."""

from collections.abc import Set as AbstractSet
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select

from coopera.domain.custody import CustodyLot, CustodyRelease, ReleaseElsewhere, custody_key
from coopera.domain.stock_notes import (
    OWNER_SEPARATOR,
    RELEASE_REFERENCE,
    REVOKE_REFERENCE,
    release_owner_id,
)
from coopera.domain.value_objects import PriceFixationStatus, SyncConflictStatus, SyncOperation
from coopera.infrastructure.database.models import (
    CooperativeModel,
    CustodyAuthorizationModel,
    InventoryMovementModel,
    MemberModel,
    PriceFixationModel,
    ProductionOriginModel,
    ReceivingModel,
    SyncConflictModel,
    SyncDatasetMetadataModel,
    UserModel,
)
from coopera.infrastructure.repositories.base_repo import BaseRepository


class ReceivingRepository(BaseRepository):
    def begin_snapshot(self) -> None:
        """SQLite legacy não inicia fotografia consistente apenas com SELECT."""
        self.session.connection().exec_driver_sql("BEGIN")

    def list_origins(self, member_id: str) -> list[ProductionOriginModel]:
        stmt = (
            select(ProductionOriginModel)
            .where(
                ProductionOriginModel.member_id == member_id,
                ProductionOriginModel.deleted_at.is_(None),
            )
            .order_by(ProductionOriginModel.description, ProductionOriginModel.id)
        )
        return list(self.session.scalars(stmt))

    def list_receipts(
        self, *, collector: str | None = None, pending: bool = False
    ) -> list[ReceivingModel]:
        stmt = select(ReceivingModel).where(ReceivingModel.deleted_at.is_(None))
        if collector is not None:
            stmt = stmt.where(ReceivingModel.collected_by_id == collector)
        if pending:
            stmt = stmt.where(ReceivingModel.status == "PENDING")
        return list(
            self.session.scalars(
                stmt.order_by(ReceivingModel.occurred_on.desc(), ReceivingModel.id)
            )
        )

    def custody_rows(
        self,
        *,
        collector: str | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> list[ReceivingModel]:
        """Entregas com saldo em custódia (aceitas integral ou parcialmente), sem soma no SQL.

        A soma é feita em Decimal pela aplicação para não depender da afinidade numérica do
        SQLite.
        """
        stmt = select(ReceivingModel).where(
            ReceivingModel.deleted_at.is_(None),
            ReceivingModel.status.in_(("ACCEPTED", "PARTIALLY_ACCEPTED")),
        )
        if collector is not None:
            stmt = stmt.where(ReceivingModel.collected_by_id == collector)
        if start is not None:
            stmt = stmt.where(ReceivingModel.occurred_on >= start)
        if end is not None:
            stmt = stmt.where(ReceivingModel.occurred_on <= end)
        return list(
            self.session.scalars(
                stmt.order_by(
                    ReceivingModel.product_name,
                    ReceivingModel.member_name,
                    ReceivingModel.occurred_on,
                    ReceivingModel.id,
                )
            )
        )

    def active_releases(
        self, *, member_id: str | None = None, product_id: str | None = None
    ) -> list[CustodyRelease]:
        """Liberações de custódia ativas (as revogadas não contam), daqui e das outras estações."""
        auth = CustodyAuthorizationModel
        stmt = select(
            auth.member_id, auth.product_id, auth.unit, auth.quantity, auth.receiving_id, auth.authorization_date
        ).where(auth.deleted_at.is_(None), auth.status == "ACTIVE")
        if member_id is not None:
            stmt = stmt.where(auth.member_id == member_id)
        if product_id is not None:
            stmt = stmt.where(auth.product_id == product_id)
        own = [
            CustodyRelease(
                custody_key(row.member_id, row.product_id, row.unit), row.quantity, row.receiving_id,
                row.authorization_date,
            )
            for row in self.session.execute(stmt)
        ]
        return own + self.releases_from_other_stations(member_id=member_id, product_id=product_id)

    def releases_from_other_stations(
        self, *, member_id: str | None = None, product_id: str | None = None, in_doubt: bool = False
    ) -> list[CustodyRelease]:
        """Liberações que outra estação registrou, lidas das saídas de estoque dela (S-01, 24/12/2026).

        A autorização não é sincronizada, mas a saída da custódia chega, com o id e o nome do cooperado na
        observação. Fórmula, por autorização desconhecida aqui: saídas - retornos por revogação.

        Antes de 25/12/2026 ia só o nome, que serve quando um só cooperado o usa (hoje ou em alguma entrega).
        ``in_doubt`` devolve as outras, em nome de ``member_id``: as que podem ser dele, porque o nome é de mais
        de um ou de ninguém.
        """
        result = []
        for release in self.releases_elsewhere(product_id=product_id):
            owners = release.owners
            if in_doubt:
                if member_id is not None and len(owners) != 1 and (not owners or member_id in owners):
                    key = custody_key(member_id, release.product_id, release.unit)
                    result.append(CustodyRelease(key, release.quantity, released_on=release.released_on))
            elif len(owners) == 1 and (member_id is None or member_id in owners):
                key = custody_key(next(iter(owners)), release.product_id, release.unit)
                result.append(CustodyRelease(key, release.quantity, released_on=release.released_on))
        return result

    def releases_elsewhere(self, *, product_id: str | None = None) -> list[ReleaseElsewhere]:
        """Liberações de outras estações que ainda têm quantidade liberada, na ordem em que chegaram.

        O dono é o id escrito na observação. As anteriores a 25/12/2026 só têm o nome: nelas, o preço fixado aqui
        diz de quem é, porque a pessoa já respondeu, mesmo que o nome se repita.
        """
        movement, auth = InventoryMovementModel, CustodyAuthorizationModel
        stmt = select(
            movement.reference_id, movement.product_id, movement.unit, movement.quantity,
            movement.reference_type, movement.notes, movement.movement_date, movement.created_at,
        ).where(
            movement.deleted_at.is_(None),
            movement.custody_regime == "CUSTODY",
            movement.reference_type.in_((RELEASE_REFERENCE, REVOKE_REFERENCE)),
            movement.reference_id.is_not(None),
            movement.reference_id.not_in(select(auth.id)),
        )
        if product_id is not None:
            stmt = stmt.where(movement.product_id == product_id)
        rows = self.session.execute(stmt).all()
        if not rows:
            return []
        quantities: dict[tuple[str, str, str], Decimal] = {}
        written: dict[str, tuple[str, date]] = {}
        for row in rows:
            released = row.reference_type == RELEASE_REFERENCE
            key = (row.reference_id, row.product_id, row.unit or "")
            quantities[key] = quantities.get(key, Decimal("0.000")) + (row.quantity if released else -row.quantity)
            if released:
                written[row.reference_id] = ((row.notes or "").strip(), row.movement_date or row.created_at.date())
        people: dict[str, set[str]] = {}
        for source in (
            select(MemberModel.id, MemberModel.name),
            select(ReceivingModel.member_id, ReceivingModel.member_name).distinct(),
        ):
            for person, name in self.session.execute(source):
                if name and name.strip():
                    people.setdefault(OWNER_SEPARATOR + name.strip().casefold(), set()).add(person)
        price = PriceFixationModel
        confirmed: dict[str, set[str]] = {}
        for reference, person in self.session.execute(
            select(price.custody_authorization_id, price.member_id).where(
                price.custody_authorization_id.is_not(None), price.deleted_at.is_(None),
                price.status == PriceFixationStatus.CONFIRMED.value,
            )
        ):
            confirmed.setdefault(reference, set()).add(person)
        result = []
        for (reference, product, unit), quantity in quantities.items():
            if quantity <= 0:
                continue
            notes, day = written[reference]
            written_id = release_owner_id(notes)
            if written_id is not None:
                owners = frozenset((written_id,))
            else:
                endings = [ending for ending in people if notes.casefold().endswith(ending)]
                owners = frozenset(confirmed.get(reference) or (people[max(endings, key=len)] if endings else ()))
            result.append(ReleaseElsewhere(reference, product, unit, quantity, day, notes, owners))
        return result

    def accepted_lots(
        self,
        *,
        member_id: str | None = None,
        product_id: str | None = None,
        suspended: AbstractSet[str] = frozenset(),
    ) -> list[CustodyLot]:
        """Entregas aceitas de todos os coletores e datas: o saldo do cooperado não depende de filtros."""
        receiving = ReceivingModel
        stmt = select(
            receiving.id, receiving.member_id, receiving.product_id, receiving.unit,
            receiving.accepted_quantity, receiving.occurred_on,
        ).where(
            receiving.deleted_at.is_(None), receiving.status.in_(("ACCEPTED", "PARTIALLY_ACCEPTED"))
        )
        if member_id is not None:
            stmt = stmt.where(receiving.member_id == member_id)
        if product_id is not None:
            stmt = stmt.where(receiving.product_id == product_id)
        return [
            CustodyLot(
                row.id, custody_key(row.member_id, row.product_id, row.unit),
                row.accepted_quantity or Decimal("0.000"), row.occurred_on, row.id in suspended,
            )
            for row in self.session.execute(stmt)
        ]

    def correction_of(self, previous_receipt_id: str) -> str | None:
        return self.session.scalar(
            select(ReceivingModel.id).where(
                ReceivingModel.previous_receipt_id == previous_receipt_id,
                ReceivingModel.deleted_at.is_(None),
            ).limit(1)
        )

    def _lineage_state(self) -> tuple[dict[str, str], dict[str, list[str]], set[str]]:
        """Identifica raízes em lote; ramos e ciclos não dependem da ordem de chegada."""
        rows = self.session.execute(select(
            ReceivingModel.id, ReceivingModel.previous_receipt_id, ReceivingModel.status,
        ).where(ReceivingModel.deleted_at.is_(None))).all()
        parents = {row.id: row.previous_receipt_id for row in rows}
        roots: dict[str, str] = {}
        invalid: set[str] = set()
        for receipt_id in parents:
            path: list[str] = []
            visited: dict[str, int] = {}
            current = receipt_id
            while current not in roots and current not in visited and current in parents:
                visited[current] = len(path)
                path.append(current)
                if parents[current] is None:
                    break
                current = parents[current]
            if current in roots:
                root = roots[current]
            elif current in visited and parents.get(current) is not None:
                root = min(path[visited[current]:])
                invalid.add(root)
            else:
                root = current
                if current not in parents:
                    invalid.add(root)
            for node in path:
                roots[node] = root
        active: dict[str, list[str]] = {}
        for row in rows:
            if row.status in {"PENDING", "ACCEPTED", "PARTIALLY_ACCEPTED"}:
                active.setdefault(roots[row.id], []).append(row.id)
        return roots, active, invalid

    def correction_conflicts(self) -> set[str]:
        """Uma única ramificação viva por entrega original; saldo ambíguo fica suspenso."""
        _, active, invalid = self._lineage_state()
        return {receipt_id for root, ids in active.items() if len(ids) > 1 or root in invalid for receipt_id in ids}

    def under_review(self) -> set[str]:
        """Entregas com conflito em aberto ou com mais de uma correção valendo: o saldo delas não pode ser usado."""
        return self.open_conflicts() | self.correction_conflicts()

    def correction_branches(self) -> list[set[str]]:
        """Entregas repetidas: as correções que valem ao mesmo tempo para a mesma mercadoria."""
        return [set(ids) for ids in self._lineage_state()[1].values() if len(ids) > 1]

    def has_active_lineage(self, receipt_id: str) -> bool:
        roots, active, invalid = self._lineage_state()
        root = roots.get(receipt_id, receipt_id)
        return root in invalid or bool(active.get(root))

    def user_names(self, user_ids: set[str]) -> dict[str, str]:
        if not user_ids:
            return {}
        rows = self.session.execute(
            select(UserModel.id, UserModel.full_name, UserModel.username).where(
                UserModel.id.in_(user_ids)
            )
        )
        return {row[0]: row[1] or row[2] for row in rows}

    def full_names_by_username(self, usernames: set[str]) -> dict[str, str]:
        if not usernames:
            return {}
        rows = self.session.execute(
            select(UserModel.username, UserModel.full_name).where(UserModel.username.in_(usernames))
        )
        return {row[0]: row[1] or row[0] for row in rows}

    def cooperative_identity(self) -> tuple[str, str | None] | None:
        row = self.session.execute(
            select(CooperativeModel.trade_name, CooperativeModel.cnpj)
            .where(CooperativeModel.deleted_at.is_(None))
            .order_by(CooperativeModel.created_at)
            .limit(1)
        ).first()
        return None if row is None else (row[0], row[1])

    def open_conflicts(self, receipt_id: str | None = None) -> set[str]:
        stmt = select(SyncConflictModel.entity_id).where(
            SyncConflictModel.entity_type == "Receiving",
            SyncConflictModel.sync_generation_id
            == select(SyncDatasetMetadataModel.current_generation_id)
            .where(SyncDatasetMetadataModel.id == 1)
            .scalar_subquery(),
            SyncConflictModel.status == SyncConflictStatus.OPEN.value,
        )
        if receipt_id is not None:
            stmt = stmt.where(SyncConflictModel.entity_id == receipt_id)
        return set(self.session.scalars(stmt))

    def add_origin(self, origin: ProductionOriginModel) -> None:
        self._add("ProductionOrigin", origin)

    def add_receipt(self, receipt: ReceivingModel) -> None:
        self._add("Receiving", receipt)

    def _add(self, entity: str, model: ProductionOriginModel | ReceivingModel) -> None:
        ctx = self.prepare_sync_mutation(entity, model.id, SyncOperation.CREATE)
        self.session.add(model)
        self.session.flush()
        self.complete_sync_mutation(ctx, model)

    def change_receipt(self, receipt: ReceivingModel, **fields: object) -> None:
        ctx = self.prepare_sync_mutation(
            "Receiving",
            receipt.id,
            SyncOperation.UPDATE,
            receipt,
            receipt.version,
        )
        for name, value in fields.items():
            setattr(receipt, name, value)
        receipt.version += 1
        receipt.updated_at = datetime.now(UTC)
        self.session.flush()
        self.complete_sync_mutation(ctx, receipt)
