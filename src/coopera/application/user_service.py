# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para gestão de operadores e perfis de acesso."""

from coopera.application.corrections import changed_fields, snapshot
from coopera.application.dtos import UserCreateDTO, UserDTO, UserUpdateDTO
from coopera.application.session_context import SessionContext
from coopera.application.writing_turn import refuse_if_changed
from coopera.domain.entities import User
from coopera.domain.exceptions import (
    CannotDeactivateLastAdminError,
    CannotDemoteLastAdminError,
    DuplicateEntityError,
    EntityNotFoundError,
)
from coopera.domain.value_objects import AuditAction, Permission, UserRole
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.user_repo import UserRepository
from coopera.infrastructure.security.password_hasher import PasswordHasher

_AUDITED = {
    "full_name": "full_name",
    "role": "role",
    "is_active": "is_active",
}


def _refuse_if_changed_since(seen: UserDTO | None, user: User | None) -> None:
    """Compara o que a tela mostrou, e não a versão: o simples login do operador já aumenta a versão."""
    if seen is not None:
        now = (user.full_name, user.role, user.is_active) if user else None
        refuse_if_changed((seen.full_name, seen.role, seen.is_active), now)


class UserService:
    """Orquestra operações de cadastro, alteração e salvaguarda das invariantes de usuários."""

    def __init__(
        self,
        user_repo: UserRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.user_repo = user_repo or UserRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.user_repo.session)

    def _to_dto(self, user: User) -> UserDTO:
        return UserDTO(
            id=user.id,
            username=user.username,
            full_name=user.full_name,
            role=user.role,
            is_active=user.is_active,
            must_change_password=user.must_change_password,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )

    def list_users(self, include_inactive: bool = True) -> list[UserDTO]:
        """Lista todos os operadores cadastrados (requer USER_MANAGE)."""
        SessionContext.require_permission(Permission.USER_MANAGE)
        return [self._to_dto(u) for u in self.user_repo.list_all(include_inactive=include_inactive)]

    def _refuse_repeated_login(self, username: str) -> None:
        existing = self.user_repo.get_by_username(username, include_removed=True)
        if existing is None:
            return
        if existing.is_active:
            raise DuplicateEntityError(f"Já existe um operador cadastrado com o login '{username}'.")
        raise DuplicateEntityError(
            f"Já existe um operador inativo com o login '{username}'. Para ele voltar a entrar, "
            "selecione-o na lista e clique em \"Inativar / Ativar\"."
        )

    def create_user(self, dto: UserCreateDTO) -> UserDTO:
        """Cadastra um novo operador garantindo unicidade case-insensitive e troca de senha compulsória."""
        SessionContext.require_permission(Permission.USER_MANAGE)

        clean_username = dto.username.strip()
        self._refuse_repeated_login(clean_username)

        pwd = dto.initial_password or dto.password
        PasswordHasher.validate_password_policy(pwd)
        hashed_password = PasswordHasher.hash_password(pwd)

        new_user = User(
            username=clean_username,
            full_name=dto.full_name.strip(),
            role=dto.role,
            password_hash=hashed_password,
            is_active=True,
            must_change_password=getattr(dto, "must_change_password", True),
        )
        new_user.validate_new_login()

        session = self.user_repo.session
        try:
            self.user_repo.begin_write()
            operator = SessionContext.require_permission(Permission.USER_MANAGE)
            self._refuse_repeated_login(clean_username)
            saved = self.user_repo.add(new_user, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="User",
                entity_id=saved.id,
                user=operator.username,
                user_id=operator.id,
                details={
                    "username": saved.username,
                    "full_name": saved.full_name,
                    "role": saved.role.value,
                },
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise

        return self._to_dto(saved)

    def update_user(self, dto: UserUpdateDTO, *, seen: UserDTO | None = None) -> UserDTO:
        """Atualiza operador preservando a invariante de que sempre exista um Administrador ativo."""
        SessionContext.require_permission(Permission.USER_MANAGE)

        session = self.user_repo.session
        try:
            self.user_repo.begin_write()
            operator = SessionContext.require_permission(Permission.USER_MANAGE)
            user = self.user_repo.get_by_id(dto.id, include_removed=True)
            _refuse_if_changed_since(seen, user)
            if not user:
                raise EntityNotFoundError(f"Operador {dto.id} não encontrado.")

            # Invariante serializada sob BEGIN IMMEDIATE: nunca remove o último Administrador ativo
            # S-23 (24/12/2026): o administrador já inativo não conta; mudar a função dele não tira nenhum.
            if user.role == UserRole.ADMINISTRADOR and user.is_active and dto.role != UserRole.ADMINISTRADOR:
                if self.user_repo.count_active_admins() <= 1:
                    raise CannotDemoteLastAdminError(
                        "Operação rejeitada: o último Administrador ativo do sistema não pode ter sua função alterada."
                    )
            if user.role == UserRole.ADMINISTRADOR and user.is_active and not dto.is_active:
                if self.user_repo.count_active_admins() <= 1:
                    raise CannotDeactivateLastAdminError(
                        "Operação rejeitada: o último Administrador ativo do sistema não pode ser inativado."
                    )

            before = snapshot(user, _AUDITED)
            user.full_name = dto.full_name.strip()
            user.role = dto.role
            user.is_active = dto.is_active
            user.deleted_at = None
            user.validate()
            user.mark_updated()

            saved = self.user_repo.update(user, commit=False)
            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="User",
                entity_id=saved.id,
                user=operator.username,
                user_id=operator.id,
                details={
                    "username": saved.username,
                    "full_name": saved.full_name,
                    "role": saved.role.value,
                    "is_active": saved.is_active,
                    "changes": changed_fields(before, snapshot(saved, _AUDITED)),
                },
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise

        return self._to_dto(saved)

    def deactivate_user(self, user_id: str, *, seen: UserDTO | None = None) -> UserDTO:
        """Inativa operador impedindo desativação do último Administrador ativo."""
        SessionContext.require_permission(Permission.USER_MANAGE)

        session = self.user_repo.session
        try:
            self.user_repo.begin_write()
            operator = SessionContext.require_permission(Permission.USER_MANAGE)
            user = self.user_repo.get_by_id(user_id, include_removed=True)
            _refuse_if_changed_since(seen, user)
            if not user:
                raise EntityNotFoundError(f"Operador {user_id} não encontrado.")

            # Invariante 1: último Administrador ativo não pode ser inativado
            if user.role == UserRole.ADMINISTRADOR and self.user_repo.count_active_admins() <= 1:
                raise CannotDeactivateLastAdminError(
                    "Operação rejeitada: o último Administrador ativo do sistema não pode ser desativado."
                )

            # Invariante 2: não pode inativar a própria conta se for o único administrador
            if operator.id == user.id and self.user_repo.count_active_admins() <= 1:
                raise CannotDeactivateLastAdminError(
                    "Operação rejeitada: você não pode desativar seu próprio acesso de Administrador sendo o único ativo."
                )

            user.is_active = False
            user.mark_updated()

            saved = self.user_repo.update(user, commit=False)
            self.audit_repo.log(
                action=AuditAction.DEACTIVATE,
                entity_name="User",
                entity_id=saved.id,
                user=operator.username,
                user_id=operator.id,
                details={"username": saved.username},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise

        return self._to_dto(saved)

    def activate_user(self, user_id: str, *, seen: UserDTO | None = None) -> UserDTO:
        """Reativa um operador inativo."""
        SessionContext.require_permission(Permission.USER_MANAGE)

        session = self.user_repo.session
        try:
            self.user_repo.begin_write()
            operator = SessionContext.require_permission(Permission.USER_MANAGE)
            user = self.user_repo.get_by_id(user_id, include_removed=True)
            _refuse_if_changed_since(seen, user)
            if not user:
                raise EntityNotFoundError(f"Operador {user_id} não encontrado.")
            user.is_active = True
            user.deleted_at = None
            user.mark_updated()

            saved = self.user_repo.update(user, commit=False)
            self.audit_repo.log(
                action=AuditAction.ACTIVATE,
                entity_name="User",
                entity_id=saved.id,
                user=operator.username,
                user_id=operator.id,
                details={"username": saved.username},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise

        return self._to_dto(saved)

    def reset_password(self, user_id: str, temporary_password: str) -> UserDTO:
        """Redefine a senha de um operador atribuindo senha temporária e exigindo troca no próximo login."""
        SessionContext.require_permission(Permission.USER_MANAGE)

        session = self.user_repo.session
        try:
            self.user_repo.begin_write()
            operator = SessionContext.require_permission(Permission.USER_MANAGE)
            user = self.user_repo.get_by_id(user_id, include_removed=True)
            if not user:
                raise EntityNotFoundError(f"Operador {user_id} não encontrado.")
            PasswordHasher.validate_password_policy(temporary_password)
            user.password_hash = PasswordHasher.hash_password(temporary_password)
            user.must_change_password = True
            user.mark_updated()

            saved = self.user_repo.update(user, commit=False)
            self.audit_repo.log(
                action=AuditAction.PASSWORD_CHANGE,
                entity_name="User",
                entity_id=saved.id,
                user=operator.username,
                user_id=operator.id,
                details={"user_id": saved.id, "event": "admin_reset"},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise

        return self._to_dto(saved)
