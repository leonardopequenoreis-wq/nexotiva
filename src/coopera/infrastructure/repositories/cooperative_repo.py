# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de dados institucionais da Cooperativa."""

from sqlalchemy import select

from coopera.domain.entities import Cooperative
from coopera.domain.value_objects import SyncStatus
from coopera.infrastructure.database.models import CooperativeModel
from coopera.infrastructure.repositories.base_repo import BaseRepository


def _stored_state(state: str | None) -> str | None:
    """UF como gravada: NULL quando não escolhida.

    DECISÃO (11/12/2026, responsável pelo produto: "C1-a"): desde a migração 020 a coluna é anulável
    e sem padrão (antes era ``NOT NULL`` com padrão 'PA', da migração 001, e o "sem UF" ia como '').
    A 020 converteu os '' em NULL; quem já tinha "PA" continua com "PA".
    """
    return state or None


class CooperativeRepository(BaseRepository):
    """Gerencia os dados institucionais da cooperativa."""

    def _to_domain(self, model: CooperativeModel) -> Cooperative:
        return Cooperative(
            id=model.id,
            created_at=model.created_at,
            updated_at=model.updated_at,
            deleted_at=model.deleted_at,
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            trade_name=model.trade_name,
            legal_name=model.legal_name,
            cnpj=model.cnpj,
            address=model.address,
            city=model.city,
            state=model.state or None,
            phone=model.phone,
            email=model.email,
            is_active=model.is_active,
            notes=model.notes,
        )

    def _to_model(self, entity: Cooperative) -> CooperativeModel:
        return CooperativeModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            trade_name=entity.trade_name,
            legal_name=entity.legal_name,
            cnpj=entity.cnpj,
            address=entity.address,
            city=entity.city,
            state=_stored_state(entity.state),
            phone=entity.phone,
            email=entity.email,
            is_active=entity.is_active,
            notes=entity.notes,
        )

    def get_current(self) -> Cooperative:
        """Obtém o cadastro atual da cooperativa, relido do banco, em modo estritamente somente leitura."""
        stmt = select(CooperativeModel).where(CooperativeModel.deleted_at.is_(None)).limit(1)
        model = self.session.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()
        if model:
            return self._to_domain(model)

        # Retorna representação padrão em memória sem mutação implícita no banco
        return Cooperative(
            trade_name="Minha Cooperativa",
            legal_name="Cooperativa de Produtores Rurais (Configurar)",
            city=None,
            state=None,
            notes="Cadastro inicial padrão — edite com os dados da sua cooperativa.",
        )

    def save(self, cooperative: Cooperative, *, commit: bool = True) -> Cooperative:
        """Salva ou atualiza a cooperativa (suporta participação em transação externa com commit=False)."""
        model = self.session.get(CooperativeModel, cooperative.id)
        if not model:
            model = self._to_model(cooperative)
            self.session.add(model)
        else:
            model.trade_name = cooperative.trade_name
            model.legal_name = cooperative.legal_name
            model.cnpj = cooperative.cnpj
            model.address = cooperative.address
            model.city = cooperative.city
            model.state = _stored_state(cooperative.state)
            model.phone = cooperative.phone
            model.email = cooperative.email
            model.notes = cooperative.notes
            model.updated_at = cooperative.updated_at
            model.version = cooperative.version

        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)
