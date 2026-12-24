# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de persistência para compradores da cooperativa."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.domain.entities import Buyer, ensure_utc
from coopera.domain.exceptions import SyncHeadMismatchError
from coopera.domain.value_objects import BuyerType, SyncOperation, SyncStatus
from coopera.infrastructure.database.models import BuyerModel
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.utils.formatting import clean_document
from coopera.utils.validators import fold_search_text


class BuyerRepository(BaseRepository):
    """Repositório para consulta e gestão de compradores (clientes da cooperativa)."""

    def _to_domain(self, model: BuyerModel) -> Buyer:
        return Buyer(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            name=model.name,
            buyer_type=BuyerType(model.buyer_type) if model.buyer_type in BuyerType._value2member_map_ else BuyerType.OUTRO_PRIVADO,
            document=model.document,
            phone=model.phone,
            email=model.email,
            address=model.address,
            is_active=model.is_active,
            # Campos sem coluna no BuyerModel – preenchidos com padrão seguro
            trade_name=None,
            contact_person=None,
            city=None,
            state=None,
            default_commercial_terms=None,
            notes=None,
        )

    def _to_model(self, entity: Buyer) -> BuyerModel:
        return BuyerModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            name=entity.name,
            buyer_type=entity.buyer_type.value,
            document=entity.document,
            phone=entity.phone,
            email=entity.email,
            address=entity.address,
            is_active=entity.is_active,
            # Campos city, state, contact_person, trade_name, default_commercial_terms,
            # notes não existem em BuyerModel e são ignorados intencionalmente.
        )

    def add(self, buyer: Buyer, commit: bool = True) -> Buyer:
        """Cadastra um novo comprador."""
        ctx = self.prepare_sync_mutation(
            entity_type="Buyer",
            entity_id=buyer.id,
            operation=SyncOperation.CREATE,
        )
        model = self._to_model(buyer)
        self.session.add(model)
        self.complete_sync_mutation(ctx, new_data=model)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def update(self, buyer: Buyer, commit: bool = True) -> Buyer:
        """Atualiza dados cadastrais de um comprador existente."""
        model = self.session.get(BuyerModel, buyer.id)
        if not model:
            raise ValueError(f"Comprador {buyer.id} não encontrado.")

        if buyer.version < model.version:
            raise SyncHeadMismatchError(
                f"Versão da entidade ({buyer.version}) é inferior à versão atual no banco ({model.version})."
            )

        base_ver = model.version
        new_ver = base_ver + 1

        op = SyncOperation.DELETE if buyer.deleted_at is not None else SyncOperation.UPDATE
        ctx = self.prepare_sync_mutation(
            entity_type="Buyer",
            entity_id=buyer.id,
            operation=op,
            current_data=model,
            base_version=base_ver,
        )

        model.name = buyer.name
        model.buyer_type = buyer.buyer_type.value
        model.document = buyer.document
        model.phone = buyer.phone
        model.email = buyer.email
        model.address = buyer.address
        model.is_active = buyer.is_active
        model.updated_at = buyer.updated_at
        model.deleted_at = buyer.deleted_at
        model.version = new_ver
        buyer.version = new_ver

        self.complete_sync_mutation(ctx, new_data=model, new_version=new_ver)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def get_by_id(self, buyer_id: str, session: Session | None = None, *, fresh: bool = False) -> Buyer | None:
        """Recupera comprador por ID (``fresh``: relê do banco, sem usar o que a sessão guardou)."""
        sess = self._get_session(session)
        stmt = select(BuyerModel).where(
            BuyerModel.id == buyer_id,
            BuyerModel.deleted_at.is_(None),
        )
        model = sess.execute(stmt.execution_options(populate_existing=fresh)).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def get_by_document(self, document: str, *, exclude_id: str | None = None) -> Buyer | None:
        """Recupera comprador por CPF ou CNPJ (equivalente com ou sem máscara)."""
        target_digits = clean_document(document)
        if not target_digits:
            return None
        stmt = select(BuyerModel).where(
            BuyerModel.deleted_at.is_(None),
            BuyerModel.document.is_not(None),
        )
        if exclude_id is not None:
            stmt = stmt.where(BuyerModel.id != exclude_id)
        for model in self.session.execute(stmt).scalars().all():
            if clean_document(model.document) == target_digits:
                return self._to_domain(model)
        return None

    def list_all(self, include_inactive: bool = False) -> list[Buyer]:
        """Lista todos os compradores cadastrados."""
        stmt = select(BuyerModel).where(BuyerModel.deleted_at.is_(None))
        if not include_inactive:
            stmt = stmt.where(BuyerModel.is_active.is_(True))
        stmt = stmt.order_by(BuyerModel.name.asc())
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def search(self, query: str, active_only: bool = True, *, partial_cpf: bool = True) -> list[Buyer]:
        """Pesquisa compradores por nome, documento, e-mail ou telefone ignorando acentos e caixa.

        ``partial_cpf=False``: comprador pessoa física só é achado pelo CPF completo (ver ``MemberRepository``).
        """
        folded_q = fold_search_text(query)
        if not folded_q:
            return self.list_all(include_inactive=not active_only)
        query_digits = clean_document(query)

        def searchable(document: str | None) -> bool:
            digits = clean_document(document)
            return partial_cpf or len(digits) == 14 or query_digits == digits

        stmt = select(BuyerModel).where(BuyerModel.deleted_at.is_(None))
        if active_only:
            stmt = stmt.where(BuyerModel.is_active.is_(True))
        stmt = stmt.order_by(BuyerModel.name.asc())
        models = self.session.execute(stmt).scalars().all()
        matched = [
            m
            for m in models
            if folded_q in fold_search_text(m.name)
            or folded_q in fold_search_text(m.email)
            or (searchable(m.document) and folded_q in fold_search_text(m.document))
            or folded_q in fold_search_text(m.phone)
            or (
                bool(query_digits)
                and (
                    (searchable(m.document) and query_digits in clean_document(m.document))
                    or query_digits in clean_document(m.phone)
                )
            )
        ]
        return [self._to_domain(m) for m in matched]
