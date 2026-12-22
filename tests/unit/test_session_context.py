# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para o gerenciador central de contexto de sessão (SessionContext)."""

import pytest

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import (
    MustChangePasswordError,
    PermissionDeniedError,
    UnauthenticatedError,
)
from coopera.domain.value_objects import Permission, UserRole


class TestSessionContext:
    """Valida o isolamento, enforçamento de permissão e bloqueio por troca pendente."""

    def test_unauthenticated_raises_error(self):
        SessionContext.clear()
        assert SessionContext.is_authenticated() is False

        with pytest.raises(UnauthenticatedError):
            SessionContext.get_current_user()

        with pytest.raises(UnauthenticatedError):
            SessionContext.get_current_username()

        with pytest.raises(UnauthenticatedError):
            SessionContext.require_permission(Permission.MEMBER_READ)

    def test_authenticated_user_permission_granted_and_denied(self):
        user = UserDTO(
            id="u-consulta",
            username="fiscal_leitor",
            full_name="Fiscal do Conselho",
            role=UserRole.CONSULTA,
            must_change_password=False,
        )
        SessionContext.set_current_user(user)

        assert SessionContext.is_authenticated() is True
        assert SessionContext.get_current_username() == "fiscal_leitor"
        assert SessionContext.get_current_user_id() == "u-consulta"

        # Consulta tem permissão de leitura
        ret_user = SessionContext.require_permission(Permission.MEMBER_READ)
        assert ret_user.username == "fiscal_leitor"

        # Mas NÃO tem permissão de escrita
        with pytest.raises(PermissionDeniedError, match="Acesso negado"):
            SessionContext.require_permission(Permission.MEMBER_WRITE)

    def test_must_change_password_blocks_normal_operations(self):
        user_pending = UserDTO(
            id="u-pending",
            username="novo_operador",
            full_name="Novo Operador",
            role=UserRole.ADMINISTRADOR,
            must_change_password=True,
        )
        SessionContext.set_current_user(user_pending)

        # Mesmo sendo Administrador, operação normal é bloqueada por troca pendente
        with pytest.raises(MustChangePasswordError, match="obrigatoriamente alterar sua senha"):
            SessionContext.require_permission(Permission.MEMBER_READ)

        with pytest.raises(MustChangePasswordError):
            SessionContext.require_permission(Permission.BACKUP_CREATE)

        # Apenas chamadas com allow_during_password_change=True são permitidas
        ret = SessionContext.require_permission(
            Permission.MEMBER_READ,
            allow_during_password_change=True,
        )
        assert ret.username == "novo_operador"

    def test_require_any_permission(self):
        user_tec = UserDTO(
            id="u-tec",
            username="tecnico1",
            full_name="Técnico Florestal",
            role=UserRole.TECNICO,
            must_change_password=False,
        )
        SessionContext.set_current_user(user_tec)

        # Possui PRODUCTION_READ, mas não SALES_READ ou FINANCE_READ
        ret = SessionContext.require_any_permission(
            Permission.SALES_READ,
            Permission.PRODUCTION_READ,
        )
        assert ret.username == "tecnico1"

        # Falha se não possuir nenhuma das requeridas
        with pytest.raises(PermissionDeniedError):
            SessionContext.require_any_permission(
                Permission.SALES_WRITE,
                Permission.FINANCE_WRITE,
            )

    def test_system_scope_temporary_override(self):
        SessionContext.clear()
        assert SessionContext.is_authenticated() is False

        with SessionContext.system_scope():
            assert SessionContext.has_permission(Permission.BACKUP_RESTORE) is True
            assert SessionContext.get_current_username() == "SYSTEM"
            u = SessionContext.require_permission(Permission.USER_MANAGE)
            assert u.username == "SYSTEM"

        # Ao sair do bloco, volta a estar desconectado
        assert SessionContext.is_authenticated() is False
        with pytest.raises(UnauthenticatedError):
            SessionContext.get_current_username()
