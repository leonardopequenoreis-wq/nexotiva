# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de persistência para apontamentos de produção e colheita."""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from coopera.domain.calculations import sum_production_by_unit, sum_production_total_value
from coopera.domain.entities import ProductionRecord, ensure_utc
from coopera.domain.exceptions import SyncHeadMismatchError
from coopera.domain.value_objects import SyncOperation, SyncStatus
from coopera.infrastructure.database.models import ProductionRecordModel
from coopera.infrastructure.repositories.base_repo import BaseRepository


class ProductionRepository(BaseRepository):
    """Repositório para registros de entrega de produção dos cooperados."""

    def _to_domain(self, model: ProductionRecordModel) -> ProductionRecord:
        return ProductionRecord(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            member_id=model.member_id,
            product_id=model.product_id,
            production_date=model.production_date,
            quantity=Decimal(str(model.quantity)),
            unit=model.unit,
            lot_or_location=model.lot_or_location,
            unit_price=Decimal(str(model.unit_price)) if model.unit_price is not None else None,
            total_value=Decimal(str(model.total_value)) if model.total_value is not None else None,
            notes=model.notes,
        )

    def _to_model(self, entity: ProductionRecord) -> ProductionRecordModel:
        return ProductionRecordModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            member_id=entity.member_id,
            product_id=entity.product_id,
            production_date=entity.production_date,
            quantity=entity.quantity,
            unit=entity.unit,
            lot_or_location=entity.lot_or_location,
            unit_price=entity.unit_price,
            total_value=entity.total_value,
            notes=entity.notes,
        )

    def add(self, record: ProductionRecord, commit: bool = True) -> ProductionRecord:
        """Salva um novo registro de produção no banco."""
        ctx = self.prepare_sync_mutation(
            entity_type="ProductionRecord",
            entity_id=record.id,
            operation=SyncOperation.CREATE,
        )
        model = self._to_model(record)
        self.session.add(model)
        self.complete_sync_mutation(ctx, new_data=model)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def update(self, record: ProductionRecord, commit: bool = True) -> ProductionRecord:
        """Atualiza um registro de produção existente."""
        model = self.session.get(ProductionRecordModel, record.id)
        if not model:
            raise ValueError(f"Registro de produção {record.id} não encontrado.")

        if record.version < model.version:
            raise SyncHeadMismatchError(
                f"Versão da entidade ({record.version}) é inferior à versão atual no banco ({model.version})."
            )

        base_ver = model.version
        new_ver = base_ver + 1

        op = SyncOperation.DELETE if record.deleted_at is not None else SyncOperation.UPDATE
        ctx = self.prepare_sync_mutation(
            entity_type="ProductionRecord",
            entity_id=record.id,
            operation=op,
            current_data=model,
            base_version=base_ver,
        )

        model.member_id = record.member_id
        model.product_id = record.product_id
        model.production_date = record.production_date
        model.quantity = record.quantity
        model.unit = record.unit
        model.lot_or_location = record.lot_or_location
        model.unit_price = record.unit_price
        model.total_value = record.total_value
        model.notes = record.notes
        model.updated_at = record.updated_at
        model.deleted_at = record.deleted_at
        model.version = new_ver
        record.version = new_ver

        self.complete_sync_mutation(ctx, new_data=model, new_version=new_ver)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def get_by_id(self, record_id: str) -> ProductionRecord | None:
        """Recupera registro de produção por UUID."""
        stmt = select(ProductionRecordModel).where(
            ProductionRecordModel.id == record_id,
            ProductionRecordModel.deleted_at.is_(None),
        )
        model = self.session.execute(stmt).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def list_records(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        member_id: str | None = None,
        product_id: str | None = None,
        lot_or_location: str | None = None,
    ) -> list[ProductionRecord]:
        """Lista registros de produção com múltiplos filtros combináveis."""
        stmt = select(ProductionRecordModel).where(ProductionRecordModel.deleted_at.is_(None))

        if start_date:
            stmt = stmt.where(ProductionRecordModel.production_date >= start_date)
        if end_date:
            stmt = stmt.where(ProductionRecordModel.production_date <= end_date)
        if member_id:
            stmt = stmt.where(ProductionRecordModel.member_id == member_id)
        if product_id:
            stmt = stmt.where(ProductionRecordModel.product_id == product_id)
        if lot_or_location:
            stmt = stmt.where(ProductionRecordModel.lot_or_location.ilike(f"%{lot_or_location}%"))

        stmt = stmt.order_by(
            ProductionRecordModel.production_date.desc(),
            ProductionRecordModel.created_at.desc(),
        )
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def get_recent(self, limit: int = 10) -> list[ProductionRecord]:
        """Retorna os lançamentos mais recentes de produção."""
        stmt = (
            select(ProductionRecordModel)
            .where(ProductionRecordModel.deleted_at.is_(None))
            .order_by(ProductionRecordModel.production_date.desc(), ProductionRecordModel.created_at.desc())
            .limit(limit)
        )
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def count_period(self, start_date: date, end_date: date) -> int:
        """Retorna a contagem de entregas no período."""
        stmt = select(func.count(ProductionRecordModel.id)).where(
            ProductionRecordModel.deleted_at.is_(None),
            ProductionRecordModel.production_date >= start_date,
            ProductionRecordModel.production_date <= end_date,
        )
        return self.session.execute(stmt).scalar_one() or 0

    def get_period_summary(
        self, start_date: date, end_date: date, product_id: str | None = None
    ) -> tuple[int, dict[str, Decimal], Decimal, int]:
        """Retorna (registros, volume por unidade, valor econômico, registros sem preço), em Decimal."""
        records = self.list_records(start_date=start_date, end_date=end_date, product_id=product_id)
        vol_by_unit = sum_production_by_unit(records)
        total_val = sum_production_total_value(records)
        return len(records), vol_by_unit, total_val, sum(1 for r in records if r.total_value is None)
