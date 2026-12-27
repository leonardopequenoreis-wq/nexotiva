# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Gerenciador central de contexto de sessão do operador baseado em ContextVar.

Aplica isolamento estrito de contexto (thread-safe e async-safe), princípio deny-by-default,
bloqueia execuções quando must_change_password estiver ativo e previne fallbacks silenciosos
para manter a rastreabilidade estrita da auditoria.
"""

import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from coopera.application.dtos import UserDTO
from coopera.domain.exceptions import (
    MustChangePasswordError,
    PermissionDeniedError,
    UnauthenticatedError,
)
from coopera.domain.value_objects import ROLE_PERMISSIONS, Permission, UserRole
from coopera.utils.storage_failure import entry_advice

logger = logging.getLogger(__name__)


@dataclass
class AuthenticatedUserDTO(UserDTO):
    """Operador autenticado com validação de vigência preservada nos workers."""

    validate_session: Callable[[UserDTO], bool] = field(kw_only=True, repr=False, compare=False)


class SessionContext:
    """Controlador de sessão do operador ativo isolado por ContextVar."""

    _current_user_var: ContextVar[UserDTO | None] = ContextVar("coopera_current_user", default=None)
    _system_scope_var: ContextVar[int] = ContextVar("coopera_system_scope_depth", default=0)

    @classmethod
    def set_current_user(cls, user: UserDTO | None) -> None:
        """Define o operador autenticado na sessão atual."""
        cls._current_user_var.set(user)

    @classmethod
    def get_current_user(cls) -> UserDTO:
        """Retorna o operador autenticado ou lança UnauthenticatedError."""
        user = cls._current_user_var.get()
        if user is None:
            raise UnauthenticatedError(
                "Operação rejeitada: nenhum operador autenticado na sessão ativa."
            )
        try:
            valid = user.is_active and (
                not isinstance(user, AuthenticatedUserDTO) or user.validate_session(user)
            )
        except Exception as exc:
            logger.exception("A sessão não pôde ser conferida.")
            if advice := entry_advice(exc):  # "entre de novo" não resolve base danificada nem disco cheio
                raise UnauthenticatedError(advice) from exc
            valid = False
        if not valid:
            raise UnauthenticatedError(
                "Não foi possível validar a sessão. Encerre a sessão e faça login novamente."
            )
        return user

    @classmethod
    def get_current_username(cls) -> str:
        """Retorna o identificador do operador atual ou 'SYSTEM' se em escopo interno."""
        if cls._system_scope_var.get() > 0:
            return "SYSTEM"
        user = cls._current_user_var.get()
        if user is None:
            raise UnauthenticatedError(
                "Operação rejeitada: nenhum operador autenticado na sessão ativa."
            )
        return user.username

    @classmethod
    def get_current_user_id(cls) -> str | None:
        """Retorna o UUID do operador atual se autenticado."""
        if cls._system_scope_var.get() > 0:
            return None
        user = cls._current_user_var.get()
        return user.id if user else None

    @classmethod
    def is_authenticated(cls) -> bool:
        """Verifica se há um operador conectado."""
        return cls._current_user_var.get() is not None

    @classmethod
    def clear(cls) -> None:
        """Invalida e elimina a sessão ativa no contexto atual."""
        cls._current_user_var.set(None)

    @classmethod
    def has_permission(cls, permission: Permission) -> bool:
        """Verifica se o operador autenticado possui a permissão informada (deny-by-default)."""
        if cls._system_scope_var.get() > 0:
            return True
        try:
            user = cls.get_current_user()
        except UnauthenticatedError:
            return False

        role = user.role
        allowed_permissions = ROLE_PERMISSIONS.get(role, set())
        return permission in allowed_permissions

    @classmethod
    def has_any_permission(cls, *permissions: Permission) -> bool:
        """Verifica se o operador autenticado possui ao menos uma das permissões informadas."""
        if cls._system_scope_var.get() > 0:
            return True
        try:
            user = cls.get_current_user()
        except UnauthenticatedError:
            return False
        role = user.role
        allowed_permissions = ROLE_PERMISSIONS.get(role, set())
        return any(p in allowed_permissions for p in permissions)

    @classmethod
    def require_permission(
        cls,
        permission: Permission,
        allow_during_password_change: bool = False,
    ) -> UserDTO:
        """Valida autenticação, pendência de senha e permissão na camada de aplicação.

        Lança UnauthenticatedError, MustChangePasswordError ou PermissionDeniedError.
        """
        if cls._system_scope_var.get() > 0:
            return UserDTO(
                id="system-internal",
                username="SYSTEM",
                full_name="Sistema Interno",
                role=UserRole.ADMINISTRADOR,
            )

        user = cls.get_current_user()

        if user.must_change_password and not allow_during_password_change:
            raise MustChangePasswordError(
                "Operação bloqueada: o operador deve obrigatoriamente alterar sua senha antes de prosseguir."
            )

        role = user.role
        allowed = ROLE_PERMISSIONS.get(role, set())
        if permission not in allowed:
            raise PermissionDeniedError(
                f"Acesso negado: o perfil '{role.value}' não possui a permissão necessária '{permission.value}'."
            )

        return user

    @classmethod
    def require_any_permission(
        cls,
        *permissions: Permission,
        allow_during_password_change: bool = False,
    ) -> UserDTO:
        """Valida autenticação e garante que o usuário possui pelo menos uma das permissões."""
        if cls._system_scope_var.get() > 0:
            return UserDTO(
                id="system-internal",
                username="SYSTEM",
                full_name="Sistema Interno",
                role=UserRole.ADMINISTRADOR,
            )

        user = cls.get_current_user()

        if user.must_change_password and not allow_during_password_change:
            raise MustChangePasswordError(
                "Operação bloqueada: o operador deve obrigatoriamente alterar sua senha antes de prosseguir."
            )

        role = user.role
        allowed = ROLE_PERMISSIONS.get(role, set())
        if not any(p in allowed for p in permissions):
            perms_str = ", ".join(p.value for p in permissions)
            raise PermissionDeniedError(
                f"Acesso negado: o perfil '{role.value}' não possui nenhuma das permissões necessárias ({perms_str})."
            )

        return user

    @classmethod
    @contextmanager
    def system_scope(cls) -> Generator[None, None, None]:
        """Context manager explícito para tarefas de background e bootstrap interno."""
        depth = cls._system_scope_var.get()
        token = cls._system_scope_var.set(depth + 1)
        try:
            yield
        finally:
            cls._system_scope_var.reset(token)

    @classmethod
    @contextmanager
    def scope_user(cls, user: UserDTO) -> Generator[None, None, None]:
        """Context manager utilitário para definir um operador temporário no contexto atual."""
        token = cls._current_user_var.set(user)
        try:
            yield
        finally:
            cls._current_user_var.reset(token)
