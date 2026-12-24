# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de persistência para Cooperados rurais."""

import re

from sqlalchemy import func, select

from coopera.domain.entities import Member, ensure_utc
from coopera.domain.exceptions import SyncHeadMismatchError
from coopera.domain.value_objects import SyncOperation, SyncStatus
from coopera.infrastructure.database.models import MemberModel
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.utils.validators import (
    extract_cpf_query_digits,
    fold_search_text,
    normalize_cpf_digits,
)


def _fold_search_text(value: str | None) -> str:
    """Remove acentos, aplica casefold e normaliza espaços para busca tolerante em pt-BR."""
    return fold_search_text(value)


class MemberRepository(BaseRepository):
    """Repositório responsável pela persistência e consulta de cooperados."""

    def _to_domain(self, model: MemberModel) -> Member:
        """Converte o modelo ORM para a entidade pura de domínio."""
        return Member(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            internal_code=model.internal_code,
            name=model.name,
            cpf=model.cpf,
            phone=model.phone,
            address=model.address,
            community=model.community,
            admission_date=model.admission_date,
            is_active=model.is_active,
            notes=model.notes,
        )

    def _to_model(self, entity: Member) -> MemberModel:
        """Converte a entidade de domínio para o modelo ORM."""
        return MemberModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            internal_code=entity.internal_code,
            name=entity.name,
            cpf=entity.cpf,
            phone=entity.phone,
            address=entity.address,
            community=entity.community,
            admission_date=entity.admission_date,
            is_active=entity.is_active,
            notes=entity.notes,
        )

    def add(self, member: Member, commit: bool = True) -> Member:
        """Salva um novo cooperado no banco."""
        ctx = self.prepare_sync_mutation(
            entity_type="Member",
            entity_id=member.id,
            operation=SyncOperation.CREATE,
        )
        model = self._to_model(member)
        self.session.add(model)
        self.complete_sync_mutation(ctx, new_data=model)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def update(self, member: Member, commit: bool = True) -> Member:
        """Atualiza os dados de um cooperado existente."""
        model = self.session.get(MemberModel, member.id)
        if not model:
            raise ValueError(f"Cooperado com id {member.id} não encontrado.")

        if member.version < model.version:
            raise SyncHeadMismatchError(
                f"Versão da entidade ({member.version}) é inferior à versão atual no banco ({model.version})."
            )

        base_ver = model.version
        new_ver = base_ver + 1

        op = SyncOperation.DELETE if member.deleted_at is not None else SyncOperation.UPDATE
        ctx = self.prepare_sync_mutation(
            entity_type="Member",
            entity_id=member.id,
            operation=op,
            current_data=model,
            base_version=base_ver,
        )

        model.internal_code = member.internal_code
        model.name = member.name
        model.cpf = member.cpf
        model.phone = member.phone
        model.address = member.address
        model.community = member.community
        model.admission_date = member.admission_date
        model.is_active = member.is_active
        model.notes = member.notes
        model.updated_at = member.updated_at
        model.deleted_at = member.deleted_at
        model.version = new_ver
        model.sync_status = member.sync_status.value
        member.version = new_ver

        self.complete_sync_mutation(ctx, new_data=model, new_version=new_ver)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def get_by_id(self, member_id: str, *, fresh: bool = False) -> Member | None:
        """Recupera um cooperado pelo UUID (``fresh``: relê do banco, sem usar o que a sessão guardou)."""
        stmt = select(MemberModel).where(
            MemberModel.id == member_id,
            MemberModel.deleted_at.is_(None),
        )
        model = self.session.execute(stmt.execution_options(populate_existing=fresh)).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def get_by_internal_code(self, code: str, *, exclude_id: str | None = None) -> Member | None:
        """Cooperado, ativo ou não, que já usa o código interno (sem diferenciar maiúsculas)."""
        wanted = code.strip().casefold()
        stmt = select(MemberModel).where(MemberModel.deleted_at.is_(None), MemberModel.internal_code.is_not(None))
        if exclude_id is not None:
            stmt = stmt.where(MemberModel.id != exclude_id)
        for model in self.session.execute(stmt).scalars():
            if model.internal_code.strip().casefold() == wanted:
                return self._to_domain(model)
        return None

    def get_by_cpf(self, cpf: str) -> Member | None:
        """Recupera um cooperado pelo CPF normalizado (ignorando pontuação e prefixo 'CPF:')."""
        if not cpf:
            return None
        digits = normalize_cpf_digits(cpf) or re.sub(r"[^0-9]", "", cpf)
        if not digits:
            return None
        normalized_cpf = func.replace(
            func.replace(
                func.replace(
                    func.replace(func.trim(MemberModel.cpf), ".", ""),
                    "-",
                    "",
                ),
                " ",
                "",
            ),
            "/",
            "",
        )
        stmt = select(MemberModel).where(
            normalized_cpf == digits,
            MemberModel.deleted_at.is_(None),
        )
        model = self.session.execute(stmt).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def list_all(self, include_inactive: bool = True) -> list[Member]:
        """Lista cooperados ordenados por nome."""
        stmt = select(MemberModel).where(MemberModel.deleted_at.is_(None))
        if not include_inactive:
            stmt = stmt.where(MemberModel.is_active.is_(True))
        stmt = stmt.order_by(MemberModel.name.asc())

        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def search(self, query: str, active_only: bool = False, *, partial_cpf: bool = True) -> list[Member]:
        """Pesquisa cooperados ignorando acentos/caixa e normalizando CPF (inclusive legado).

        ``partial_cpf=False``: só o CPF completo acha alguém. Quem não pode ver o CPF não o descobre
        testando pedaços dele na pesquisa.
        """
        clean_q = query.strip()
        candidates = self.list_all(include_inactive=not active_only)
        if not clean_q:
            return candidates

        folded_q = _fold_search_text(clean_q)
        cpf_q_digits = extract_cpf_query_digits(clean_q)

        matches: list[Member] = []
        for member in candidates:
            text_match = bool(folded_q) and (
                folded_q in _fold_search_text(member.name)
                or folded_q in _fold_search_text(member.community)
                or folded_q in _fold_search_text(member.internal_code)
                or (partial_cpf and folded_q in _fold_search_text(member.cpf))
            )
            cpf_match = bool(cpf_q_digits and member.cpf) and (
                cpf_q_digits in re.sub(r"[^0-9]", "", member.cpf or "")
                if partial_cpf
                else cpf_q_digits == re.sub(r"[^0-9]", "", member.cpf or "")
            )
            if text_match or cpf_match:
                matches.append(member)
        return matches

    def list_communities(self) -> list[str]:
        """Lista comunidades distintas já cadastradas, preservando a grafia original."""
        stmt = (
            select(MemberModel.community)
            .where(
                MemberModel.deleted_at.is_(None),
                MemberModel.community.is_not(None),
            )
            .distinct()
        )
        raw_values = self.session.execute(stmt).scalars().all()
        unique: dict[str, str] = {}
        for value in raw_values:
            cleaned = (value or "").strip()
            if cleaned and cleaned not in unique:
                unique[cleaned] = cleaned
        return sorted(unique.values(), key=_fold_search_text)

    def count_active(self) -> int:
        """Retorna o número total de cooperados ativos."""
        stmt = select(func.count(MemberModel.id)).where(
            MemberModel.deleted_at.is_(None),
            MemberModel.is_active.is_(True),
        )
        return self.session.execute(stmt).scalar_one() or 0

    def count_total(self) -> int:
        """Retorna o número total de cooperados cadastrados (não deletados)."""
        stmt = select(func.count(MemberModel.id)).where(
            MemberModel.deleted_at.is_(None)
        )
        return self.session.execute(stmt).scalar_one() or 0

    def list_recent(self, limit: int = 5) -> list[Member]:
        """Retorna os cooperados mais recentes com LIMIT direto no SQL."""
        stmt = (
            select(MemberModel)
            .where(MemberModel.deleted_at.is_(None))
            .order_by(MemberModel.created_at.desc(), MemberModel.name.asc())
            .limit(max(1, int(limit)))
        )
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]
