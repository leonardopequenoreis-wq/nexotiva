# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários e de repositório para invariantes de usuários e unicidade case-insensitive."""

import pytest
from sqlalchemy.orm import Session

from coopera.application.dtos import UserCreateDTO, UserUpdateDTO
from coopera.application.user_service import UserService
from coopera.domain.exceptions import (
    CannotDeactivateLastAdminError,
    CannotDemoteLastAdminError,
    DuplicateEntityError,
)
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.user_repo import UserRepository


class TestUserInvariants:
    """Validação das invariantes de administradores e unicidade insensível à caixa."""

    def test_cannot_deactivate_last_active_admin(self, db_session: Session):
        user_repo = UserRepository(session=db_session)
        audit_repo = AuditRepository(session=db_session)
        service = UserService(user_repo=user_repo, audit_repo=audit_repo)

        # Cadastra o único admin
        admin = service.create_user(
            UserCreateDTO(
                username="admin_unico",
                full_name="Primeiro Admin",
                password="senha-segura-12345",
                role=UserRole.ADMINISTRADOR,
            )
        )

        assert user_repo.count_active_admins() == 1

        # Tentar inativar o único admin deve falhar
        with pytest.raises(CannotDeactivateLastAdminError):
            service.deactivate_user(admin.id)

    def test_cannot_demote_last_active_admin(self, db_session: Session):
        user_repo = UserRepository(session=db_session)
        audit_repo = AuditRepository(session=db_session)
        service = UserService(user_repo=user_repo, audit_repo=audit_repo)

        admin = service.create_user(
            UserCreateDTO(
                username="admin_master",
                full_name="Admin Master",
                password="senha-segura-12345",
                role=UserRole.ADMINISTRADOR,
            )
        )

        # Tentar mudar role para GESTOR
        with pytest.raises(CannotDemoteLastAdminError):
            service.update_user(
                UserUpdateDTO(
                    id=admin.id,
                    full_name="Admin Alterado",
                    role=UserRole.GESTOR,
                )
            )

    def test_can_deactivate_admin_when_another_active_admin_exists(self, db_session: Session):
        user_repo = UserRepository(session=db_session)
        audit_repo = AuditRepository(session=db_session)
        service = UserService(user_repo=user_repo, audit_repo=audit_repo)

        admin1 = service.create_user(
            UserCreateDTO(
                username="admin1",
                full_name="Admin Um",
                password="senha-segura-12345",
                role=UserRole.ADMINISTRADOR,
            )
        )
        admin2 = service.create_user(
            UserCreateDTO(
                username="admin2",
                full_name="Admin Dois",
                password="senha-segura-12345",
                role=UserRole.ADMINISTRADOR,
            )
        )

        assert user_repo.count_active_admins() == 2

        # Pode inativar admin1 pois admin2 continuará ativo
        service.deactivate_user(admin1.id)
        assert user_repo.count_active_admins() == 1

        # Agora tentar inativar admin2 deve falhar pois ele é o último restante
        with pytest.raises(CannotDeactivateLastAdminError):
            service.deactivate_user(admin2.id)

    def test_duplicate_username_case_insensitive_rejected(self, db_session: Session):
        user_repo = UserRepository(session=db_session)
        audit_repo = AuditRepository(session=db_session)
        service = UserService(user_repo=user_repo, audit_repo=audit_repo)

        service.create_user(
            UserCreateDTO(
                username="joao.silva",
                full_name="João da Silva",
                password="senha-segura-12345",
                role=UserRole.TECNICO,
            )
        )

        # Tentativa de criar com caixa alta ou mista deve falhar
        with pytest.raises(DuplicateEntityError, match="Já existe um operador"):
            service.create_user(
                UserCreateDTO(
                    username="JOAO.SILVA",
                    full_name="Outro João",
                    password="outra-senha-12345",
                    role=UserRole.TECNICO,
                )
            )

        with pytest.raises(DuplicateEntityError, match="Já existe um operador"):
            service.create_user(
                UserCreateDTO(
                    username="Joao.Silva",
                    full_name="Terceiro João",
                    password="outra-senha-12345",
                    role=UserRole.TECNICO,
                )
            )
