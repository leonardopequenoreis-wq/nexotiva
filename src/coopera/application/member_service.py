# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para o módulo de Cooperados rurais."""

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coopera.application.corrections import changed_fields, snapshot
from coopera.application.dtos import MemberCreateDTO, MemberDTO, MemberUpdateDTO
from coopera.application.member_privacy import can_read_cpf, one_cpf_check, visible_cpf
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.writing_turn import refuse_if_changed, writing_turn
from coopera.domain.entities import Member
from coopera.domain.exceptions import DuplicateEntityError, EntityNotFoundError, ValidationError
from coopera.domain.money_dates import FUTURE_TOLERANCE_DAYS
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.database.models import MemberModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.utils.formatting import format_cpf, member_labels
from coopera.utils.validators import fold_search_text, normalize_cpf_digits


def _normalize_community(value: str | None) -> str | None:
    """Reduz espaços internos repetidos a um só, preservando acentos e maiúsculas."""
    if not value:
        return None
    collapsed = " ".join(value.split())
    return collapsed or None

_AUDITED = {
    "name": "name",
    "internal_code": "internal_code",
    "cpf": "cpf",
    "phone": "phone",
    "address": "address",
    "community": "community",
    "admission_date": "admission_date",
    "is_active": "is_active",
    "notes": "personal_notes",
}


def _refuse_future_admission(admission_date: date | None) -> None:
    if admission_date is not None and admission_date > date.today() + timedelta(days=FUTURE_TOLERANCE_DAYS):
        raise ValidationError("A data de ingresso não pode estar no futuro. Confira o ano.")


def registered_member_labels(session: Session) -> dict[str, str]:
    """O mesmo rótulo de ``MemberService.member_labels`` para quem já tem uma leitura aberta."""
    with one_cpf_check():
        return member_labels(
            MemberDTO(id=m.id, name=m.name, internal_code=m.internal_code, cpf=visible_cpf(m.cpf), community=m.community)
            for m in session.execute(
                select(MemberModel.id, MemberModel.name, MemberModel.internal_code, MemberModel.cpf, MemberModel.community)
                .where(MemberModel.deleted_at.is_(None))
            )
        )


class MemberService:
    """Casos de uso do módulo de cooperados."""

    def __init__(
        self,
        member_repo: MemberRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.member_repo = member_repo or MemberRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.member_repo.session)

    def _to_dto(self, entity: Member) -> MemberDTO:
        return MemberDTO(
            id=entity.id,
            name=entity.name,
            internal_code=entity.internal_code,
            cpf=visible_cpf(entity.cpf),
            phone=entity.phone,
            address=entity.address,
            community=entity.community,
            admission_date=entity.admission_date,
            is_active=entity.is_active,
            notes=entity.notes,
            version=entity.version,
        )

    def _refuse_repeated_code(self, member: Member) -> None:
        """R27: o código interno identifica a pessoa nas listas e nos papéis; dois donos trocariam as contas."""
        if not member.internal_code:
            return
        owner = self.member_repo.get_by_internal_code(member.internal_code, exclude_id=member.id)
        if owner is not None:
            state = "" if owner.is_active else ", que está inativo"
            raise DuplicateEntityError(
                f"O código interno '{member.internal_code}' já é de {owner.name}{state}. Escolha outro."
            )

    def create_member(self, dto: MemberCreateDTO) -> MemberDTO:
        """Cadastra um novo cooperado com validação e registro de auditoria."""
        SessionContext.require_permission(Permission.MEMBER_WRITE)

        # S13 (Inc 156): com sessão autenticada, o nome vem sempre da sessão.
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        _refuse_future_admission(dto.admission_date)
        member = Member(
            name=dto.name.strip(),
            internal_code=dto.internal_code.strip() if dto.internal_code else None,
            cpf=dto.cpf.strip() if dto.cpf else None,
            phone=dto.phone.strip() if dto.phone else None,
            address=dto.address.strip() if dto.address else None,
            community=_normalize_community(dto.community),
            admission_date=dto.admission_date,
            notes=dto.notes.strip() if dto.notes else None,
        )
        member.validate()
        if member.cpf:
            member.cpf = normalize_cpf_digits(member.cpf)

        session = self.member_repo.session
        try:
            coordinator = LocalSyncMutationCoordinator(session=session, device_id=self.member_repo._device_id)
            coordinator.acquire_begin_immediate()

            # Validação de unicidade de CPF sob lock de escrita BEGIN IMMEDIATE
            if member.cpf:
                existing = self.member_repo.get_by_cpf(member.cpf)
                if existing:
                    raise DuplicateEntityError(
                        f"Já existe um cooperado cadastrado com o CPF '{format_cpf(member.cpf)}'."
                    )

            self._refuse_repeated_code(member)
            saved = self.member_repo.add(member, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="Member",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={"name": saved.name, "community": saved.community},
                session=session,
            )
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            if member.cpf and "cpf" in str(exc).lower():
                raise DuplicateEntityError(
                    f"Já existe um cooperado cadastrado com o CPF '{format_cpf(member.cpf)}'."
                ) from exc
            raise
        except Exception:
            session.rollback()
            raise
        return self._to_dto(saved)

    def update_member(self, dto: MemberUpdateDTO, *, expected_version: int | None = None) -> MemberDTO:
        """Atualiza dados de um cooperado existente."""
        SessionContext.require_permission(Permission.MEMBER_WRITE)

        # S13 (Inc 156): com sessão autenticada, o nome vem sempre da sessão.
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        try:
            with writing_turn(self.member_repo) as session:
                member = self.member_repo.get_by_id(dto.id, fresh=True)
                refuse_if_changed(expected_version, member.version if member else None)
                if not member:
                    raise EntityNotFoundError(f"Cooperado com ID {dto.id} não foi encontrado.")

                if dto.admission_date != member.admission_date:  # data antiga errada não impede corrigir o telefone
                    _refuse_future_admission(dto.admission_date)
                before, previous_code = snapshot(member, _AUDITED), member.internal_code
                member.name = dto.name.strip()
                member.internal_code = dto.internal_code.strip() if dto.internal_code else None
                member.cpf = dto.cpf.strip() if dto.cpf else None
                member.phone = dto.phone.strip() if dto.phone else None
                member.address = dto.address.strip() if dto.address else None
                member.community = _normalize_community(dto.community)
                member.admission_date = dto.admission_date
                member.notes = dto.notes.strip() if dto.notes else None
                member.is_active = dto.is_active
                member.mark_updated()
                member.validate()
                if member.cpf:
                    member.cpf = normalize_cpf_digits(member.cpf)

                if member.cpf:
                    existing = self.member_repo.get_by_cpf(member.cpf)
                    if existing and existing.id != member.id:
                        raise DuplicateEntityError(
                            f"Já existe outro cooperado cadastrado com o CPF '{format_cpf(member.cpf)}'."
                        )

                # Repetição que já existia não impede corrigir os outros dados.
                if (member.internal_code or "").casefold() != (previous_code or "").strip().casefold():
                    self._refuse_repeated_code(member)
                updated = self.member_repo.update(member, commit=False)
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="Member",
                    entity_id=updated.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "name": updated.name,
                        "is_active": updated.is_active,
                        "changes": changed_fields(before, snapshot(updated, _AUDITED)),
                    },
                    session=session,
                )
        except IntegrityError as exc:
            if dto.cpf and "cpf" in str(exc).lower():
                raise DuplicateEntityError(
                    f"Já existe outro cooperado cadastrado com o CPF '{format_cpf(dto.cpf)}'."
                ) from exc
            raise
        return self._to_dto(updated)

    def deactivate_member(self, member_id: str, *, expected_version: int | None = None) -> MemberDTO:
        """Inativa um cooperado sem exclusão física."""
        SessionContext.require_permission(Permission.MEMBER_WRITE)

        # S13 (Inc 156): com sessão autenticada, o nome vem sempre da sessão.
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.member_repo) as session:
            member = self.member_repo.get_by_id(member_id, fresh=True)
            refuse_if_changed(expected_version, member.version if member else None)
            if not member:
                raise EntityNotFoundError(f"Cooperado com ID {member_id} não encontrado.")
            member.deactivate()

            updated = self.member_repo.update(member, commit=False)
            self.audit_repo.log(
                action=AuditAction.DEACTIVATE,
                entity_name="Member",
                entity_id=updated.id,
                user=operator_name,
                user_id=operator_id,
                session=session,
            )
        return self._to_dto(updated)

    def activate_member(self, member_id: str, *, expected_version: int | None = None) -> MemberDTO:
        """Reativa um cooperado."""
        SessionContext.require_permission(Permission.MEMBER_WRITE)

        # S13 (Inc 156): com sessão autenticada, o nome vem sempre da sessão.
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.member_repo) as session:
            member = self.member_repo.get_by_id(member_id, fresh=True)
            refuse_if_changed(expected_version, member.version if member else None)
            if not member:
                raise EntityNotFoundError(f"Cooperado com ID {member_id} não encontrado.")
            member.activate()

            updated = self.member_repo.update(member, commit=False)
            self.audit_repo.log(
                action=AuditAction.ACTIVATE,
                entity_name="Member",
                entity_id=updated.id,
                user=operator_name,
                user_id=operator_id,
                session=session,
            )
        return self._to_dto(updated)

    def get_member(self, member_id: str) -> MemberDTO | None:
        """Obtém um cooperado pelo ID."""
        SessionContext.require_permission(Permission.MEMBER_READ)
        member = self.member_repo.get_by_id(member_id)
        return self._to_dto(member) if member else None

    @one_cpf_check()
    def list_members(self, include_inactive: bool = True) -> list[MemberDTO]:
        """Lista os cooperados, cada um com o rótulo que o separa de quem tem o mesmo nome."""
        SessionContext.require_permission(Permission.MEMBER_READ)
        everyone = [self._to_dto(m) for m in self.member_repo.list_all()]
        labels = member_labels(everyone, with_community=True)
        for member in everyone:
            member.label = labels[member.id]
        # O inativo sai só depois: ele também conta como homônimo.
        return [member for member in everyone if include_inactive or member.is_active]

    def member_labels(self) -> dict[str, str]:
        """O nome de cada cooperado, ativo ou não, para as tabelas: a comunidade só entre homônimos."""
        return member_labels(self.list_members())

    def list_namesakes(self, name: str, *, exclude_id: str | None = None) -> list[MemberDTO]:
        """Cadastros com o mesmo nome, ativos ou não, sem diferenciar acento, maiúscula nem espaço a mais."""
        wanted = fold_search_text(name)
        return [m for m in self.list_members() if m.id != exclude_id and fold_search_text(m.name) == wanted]

    @one_cpf_check()
    def list_recent_members(self, limit: int = 5) -> list[MemberDTO]:
        """Lista apenas os cooperados mais recentes via LIMIT no SQL."""
        SessionContext.require_permission(Permission.MEMBER_READ)
        members = self.member_repo.list_recent(limit=limit)
        return [self._to_dto(m) for m in members]

    @one_cpf_check()
    def search_members(self, query: str, active_only: bool = False) -> list[MemberDTO]:
        """Pesquisa cooperados com filtro textual."""
        SessionContext.require_permission(Permission.MEMBER_READ)
        members = self.member_repo.search(query, active_only=active_only, partial_cpf=can_read_cpf())
        return [self._to_dto(m) for m in members]

    def list_communities(self) -> list[str]:
        """Lista comunidades distintas já cadastradas para sugestão no formulário."""
        SessionContext.require_permission(Permission.MEMBER_READ)
        return self.member_repo.list_communities()
