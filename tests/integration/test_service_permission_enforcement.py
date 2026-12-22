# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração garantindo o enforçamento inegociável de RBAC na Camada de Aplicação."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from coopera.application.backup_service import BackupService
from coopera.application.dtos import (
    MemberCreateDTO,
    TransactionCreateDTO,
    UserCreateDTO,
    UserDTO,
)
from coopera.application.finance_service import FinanceService
from coopera.application.member_service import MemberService
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.application.session_context import SessionContext
from coopera.application.user_service import UserService
from coopera.domain.exceptions import (
    MustChangePasswordError,
    PermissionDeniedError,
    UnauthenticatedError,
)
from coopera.domain.value_objects import (
    TransactionType,
    UserRole,
)


class TestServicePermissionEnforcement:
    """Garante que chamadas diretas aos serviços de aplicação sem UI são barradas por RBAC."""

    def test_unauthenticated_call_to_service_is_blocked(self, member_service: MemberService):
        SessionContext.clear()
        with pytest.raises(UnauthenticatedError):
            member_service.list_members()

    def test_read_only_user_cannot_create_member(self, member_service: MemberService):
        SessionContext.set_current_user(
            UserDTO(
                id="u-consulta",
                username="leitor",
                full_name="Usuário Consulta",
                role=UserRole.CONSULTA,
                must_change_password=False,
            )
        )
        # Leitura é permitida
        members = member_service.list_members()
        assert isinstance(members, list)

        # Escrita é negada
        with pytest.raises(PermissionDeniedError):
            member_service.create_member(MemberCreateDTO(name="Novo Membro"))

    def test_tecnico_cannot_record_financial_transaction(self, finance_service: FinanceService):
        SessionContext.set_current_user(
            UserDTO(
                id="u-tec",
                username="tecnico_campo",
                full_name="Técnico de Campo",
                role=UserRole.TECNICO,
                must_change_password=False,
            )
        )
        with pytest.raises(PermissionDeniedError):
            finance_service.record_transaction(
                TransactionCreateDTO(
                    transaction_date=date.today(),
                    description="Venda de Frutas",
                    amount=Decimal("150.00"),
                    transaction_type=TransactionType.ENTRADA,
                )
            )

    def test_gestor_cannot_create_backup(self, backup_service: BackupService):
        SessionContext.set_current_user(
            UserDTO(
                id="u-gestor",
                username="gestor_geral",
                full_name="Gestor Geral",
                role=UserRole.GESTOR,
                must_change_password=False,
            )
        )
        with pytest.raises(PermissionDeniedError):
            backup_service.create_backup()

    def test_gestor_cannot_restore_backup(self, restore_coordinator: RestoreCoordinator, temp_db_path: Path):
        SessionContext.set_current_user(
            UserDTO(
                id="u-gestor",
                username="gestor_geral",
                full_name="Gestor Geral",
                role=UserRole.GESTOR,
                must_change_password=False,
            )
        )
        with pytest.raises(PermissionDeniedError):
            restore_coordinator.restore_backup(temp_db_path)

    def test_gestor_cannot_manage_users(self, user_service: UserService):
        SessionContext.set_current_user(
            UserDTO(
                id="u-gestor",
                username="gestor_geral",
                full_name="Gestor Geral",
                role=UserRole.GESTOR,
                must_change_password=False,
            )
        )
        with pytest.raises(PermissionDeniedError):
            user_service.create_user(
                UserCreateDTO(
                    username="novo_usuario",
                    full_name="Novo Operador",
                    password="senha-segura-12345",
                    role=UserRole.TECNICO,
                )
            )

    def test_must_change_password_blocks_service_operations(self, member_service: MemberService):
        SessionContext.set_current_user(
            UserDTO(
                id="u-admin-pending",
                username="admin_pendente",
                full_name="Admin com Senha Temporária",
                role=UserRole.ADMINISTRADOR,
                must_change_password=True,
            )
        )
        # Bloqueia mesmo sendo administrador
        with pytest.raises(MustChangePasswordError):
            member_service.list_members()

        with pytest.raises(MustChangePasswordError):
            member_service.create_member(MemberCreateDTO(name="Teste"))
