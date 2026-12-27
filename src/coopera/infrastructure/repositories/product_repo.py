# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de persistência para catálogo de produtos agroflorestais e extrativistas."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.domain.entities import Product, ensure_utc
from coopera.domain.exceptions import SyncHeadMismatchError
from coopera.domain.value_objects import SyncOperation, SyncStatus
from coopera.infrastructure.database.models import (
    CollectionScheduleModel,
    CommercialContractItemModel,
    CommercialOperationModel,
    InventoryMovementModel,
    MemberSupplyCommitmentModel,
    PriceFixationModel,
    ProductionCostModel,
    ProductionRecordModel,
    ProductModel,
    QualityInspectionModel,
    ReceivingModel,
    SaleItemModel,
)
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.utils.validators import fold_search_text


class ProductRepository(BaseRepository):
    """Repositório para consulta e gestão do catálogo de produtos."""

    def _to_domain(self, model: ProductModel) -> Product:
        return Product(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            code=model.code,
            name=model.name,
            category=model.category,
            default_unit=model.default_unit,
            is_active=model.is_active,
            notes=model.notes,
        )

    def _to_model(self, entity: Product) -> ProductModel:
        return ProductModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            code=entity.code,
            name=entity.name,
            category=entity.category,
            default_unit=entity.default_unit,
            is_active=entity.is_active,
            notes=entity.notes,
        )

    def add(self, product: Product, commit: bool = True) -> Product:
        """Adiciona um novo produto ao catálogo."""
        ctx = self.prepare_sync_mutation(
            entity_type="Product",
            entity_id=product.id,
            operation=SyncOperation.CREATE,
        )
        model = self._to_model(product)
        self.session.add(model)
        self.complete_sync_mutation(ctx, new_data=model)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def update(self, product: Product, commit: bool = True) -> Product:
        """Atualiza um produto existente."""
        model = self.session.get(ProductModel, product.id)
        if not model:
            raise ValueError(f"Produto {product.id} não encontrado.")

        if product.version < model.version:
            raise SyncHeadMismatchError(
                f"Versão da entidade ({product.version}) é inferior à versão atual no banco ({model.version})."
            )

        base_ver = model.version
        new_ver = base_ver + 1

        op = SyncOperation.DELETE if product.deleted_at is not None else SyncOperation.UPDATE
        ctx = self.prepare_sync_mutation(
            entity_type="Product",
            entity_id=product.id,
            operation=op,
            current_data=model,
            base_version=base_ver,
        )

        model.code = product.code
        model.name = product.name
        model.category = product.category
        model.default_unit = product.default_unit
        model.is_active = product.is_active
        model.notes = product.notes
        model.updated_at = product.updated_at
        model.deleted_at = product.deleted_at
        model.version = new_ver
        product.version = new_ver

        self.complete_sync_mutation(ctx, new_data=model, new_version=new_ver)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def get_by_id(
        self,
        product_id: str,
        session: Session | None = None,
        include_deleted: bool = False,
        *,
        fresh: bool = False,
    ) -> Product | None:
        """Recupera produto por ID (``fresh``: relê do banco, sem usar o que a sessão guardou).

        Preserva assinatura e compatibilidade posicional de get_by_id(product_id, session=None).
        """
        sess = self._get_session(session)
        stmt = select(ProductModel).where(ProductModel.id == product_id)
        if not include_deleted:
            stmt = stmt.where(ProductModel.deleted_at.is_(None))
        model = sess.execute(stmt.execution_options(populate_existing=fresh)).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def list_all_historical(
        self,
        include_deleted: bool = True,
        session: Session | None = None,
    ) -> list[Product]:
        """Consulta histórica estritamente somente leitura (A05).

        NUNCA insere registros (nem produtos de exemplo) e NUNCA executa commit.
        """
        sess = self._get_session(session)
        stmt = select(ProductModel)
        if not include_deleted:
            stmt = stmt.where(ProductModel.deleted_at.is_(None))
        stmt = stmt.order_by(ProductModel.name.asc())
        models = sess.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def get_by_name(self, name: str) -> Product | None:
        """Recupera produto por nome exato (insensível a maiúsculas/minúsculas)."""
        target = name.strip().lower()
        stmt = select(ProductModel).where(
            func.lower(ProductModel.name) == target,
            ProductModel.deleted_at.is_(None),
        )
        model = self.session.execute(stmt).scalar_one_or_none()
        if model:
            return self._to_domain(model)

        # Fallback de segurança para collations sem suporte nativo a Unicode
        stmt_all = select(ProductModel).where(ProductModel.deleted_at.is_(None))
        for m in self.session.execute(stmt_all).scalars().all():
            if m.name.strip().lower() == target:
                return self._to_domain(m)
        return None

    def get_by_code(self, code: str) -> Product | None:
        """Produto com este código, como o banco compara; inclui o excluído, que continua ocupando o código."""
        model = self.session.execute(select(ProductModel).where(ProductModel.code == code)).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def has_operational_history(self, product_id: str, session: Session | None = None) -> bool:
        """Indica se algum registro já usa o produto e, com ele, a unidade.

        S-15 (24/12/2026): contratos, compromissos, coletas, operações e custos também contam. Trocar a
        unidade deixava o contrato sem poder receber vendas.
        """
        sess = self._get_session(session)
        for model_cls in (
            InventoryMovementModel,
            ReceivingModel,
            ProductionRecordModel,
            SaleItemModel,
            CommercialContractItemModel,
            MemberSupplyCommitmentModel,
            CollectionScheduleModel,
            CommercialOperationModel,
            PriceFixationModel,
            QualityInspectionModel,
            ProductionCostModel,
        ):
            stmt = (
                select(model_cls.id)
                .where(model_cls.product_id == product_id, model_cls.deleted_at.is_(None))
                .limit(1)
            )
            if sess.execute(stmt).scalar_one_or_none() is not None:
                return True
        return False

    def list_all(self, include_inactive: bool = False) -> list[Product]:
        """Lista todos os produtos cadastrados sem injetar catálogo padrão automaticamente."""
        stmt = select(ProductModel).where(ProductModel.deleted_at.is_(None))
        if not include_inactive:
            stmt = stmt.where(ProductModel.is_active.is_(True))
        stmt = stmt.order_by(ProductModel.name.asc())
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def search(self, query: str, active_only: bool = True) -> list[Product]:
        """Pesquisa produtos por nome, código ou categoria ignorando acentos e caixa."""
        folded_q = fold_search_text(query)
        if not folded_q:
            return self.list_all(include_inactive=not active_only)

        stmt = select(ProductModel).where(ProductModel.deleted_at.is_(None))
        if active_only:
            stmt = stmt.where(ProductModel.is_active.is_(True))
        stmt = stmt.order_by(ProductModel.name.asc())
        models = self.session.execute(stmt).scalars().all()
        matched = [
            m
            for m in models
            if folded_q in fold_search_text(m.name)
            or folded_q in fold_search_text(m.code)
            or folded_q in fold_search_text(m.category)
        ]
        return [self._to_domain(m) for m in matched]
