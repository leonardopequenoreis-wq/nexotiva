# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração para autenticação, proteção contra força bruta e bootstrap seguro."""

import pytest

from coopera.application.auth_service import AuthService
from coopera.application.dtos import UserCreateDTO
from coopera.application.session_context import SessionContext
from coopera.application.user_service import UserService
from coopera.domain.exceptions import (
    AccountLockedError,
    AdministrativeInconsistencyError,
    InvalidCredentialsError,
)
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.user_repo import UserRepository


class TestAuthAndLoginProtection:
    """Valida o bootstrap seguro, cooldown de ataques e fluxo de autenticação."""

    def test_bootstrap_first_admin_allowed_only_when_database_is_empty(
        self,
        auth_service: AuthService,
        user_repo: UserRepository,
    ):
        # 1. Banco totalmente limpo
        assert user_repo.count_all() == 0
        assert auth_service.check_system_initialization_status() == "UNINITIALIZED"

        # 2. Cria o primeiro administrador
        admin = auth_service.bootstrap_first_admin(
            full_name="Primeiro Administrador",
            username="admin.inicial",
            password="senha-forte-12345",
        )
        assert admin.username == "admin.inicial"
        assert admin.role == UserRole.ADMINISTRADOR
        assert admin.must_change_password is False

        # 3. Status agora deve ser READY
        assert auth_service.check_system_initialization_status() == "READY"

        # 4. Nova tentativa de bootstrap com banco populado é barrada
        with pytest.raises(AdministrativeInconsistencyError):
            auth_service.bootstrap_first_admin(
                full_name="Segundo Admin",
                username="admin2",
                password="outra-senha-12345",
            )

    def test_inconsistent_database_detected_when_no_active_admin_exists(
        self,
        auth_service: AuthService,
        user_repo: UserRepository,
        audit_repo: AuditRepository,
    ):
        user_service = UserService(user_repo=user_repo, audit_repo=audit_repo)

        # Cadastra um usuário não-administrador
        with SessionContext.system_scope():
            user_service.create_user(
                UserCreateDTO(
                    username="operador_comum",
                    full_name="Operador Técnico",
                    password="senha-segura-12345",
                    role=UserRole.TECNICO,
                )
            )

        assert user_repo.count_all() > 0
        assert user_repo.count_active_admins() == 0

        # O sistema deve acusar INCONSISTENT e proibir bootstrap inicial
        assert auth_service.check_system_initialization_status() == "INCONSISTENT"
        with pytest.raises(AdministrativeInconsistencyError, match="Inconsistência administrativa"):
            auth_service.bootstrap_first_admin(
                full_name="Invasor",
                username="hacker",
                password="senha-hacker-12345",
            )

    def test_login_brute_force_lockout_after_max_attempts(
        self,
        auth_service: AuthService,
    ):
        auth_service.bootstrap_first_admin(
            full_name="Admin Alvo",
            username="admin.alvo",
            password="senha-correta-12345",
        )

        # 4 tentativas falhas devem lançar InvalidCredentialsError
        for _ in range(4):
            with pytest.raises(InvalidCredentialsError):
                auth_service.login(username="admin.alvo", password="senha-errada")

        # 5ª tentativa falha bloqueia a conta
        with pytest.raises(AccountLockedError):
            auth_service.login(username="admin.alvo", password="senha-errada")

        # Mesmo acertando a senha em seguida, a conta continua bloqueada temporariamente
        with pytest.raises(AccountLockedError, match="bloqueada temporariamente"):
            auth_service.login(username="admin.alvo", password="senha-correta-12345")

    def test_successful_password_change_clears_must_change_flag(
        self,
        auth_service: AuthService,
        user_service: UserService,
    ):
        # Cria admin e um usuário com troca pendente
        auth_service.bootstrap_first_admin(
            full_name="Admin Master",
            username="admin.master",
            password="senha-master-12345",
        )

        with SessionContext.system_scope():
            user_service.create_user(
                UserCreateDTO(
                    username="usuario.temporario",
                    full_name="Usuário Temporário",
                    password="senha-temp-12345",
                    role=UserRole.TECNICO,
                    must_change_password=True,
                )
            )

        # Login bem-sucedido com flag ativa
        dto = auth_service.login(username="usuario.temporario", password="senha-temp-12345")
        assert dto.must_change_password is True

        # Troca de senha
        updated_dto = auth_service.change_own_password(
            current_password="senha-temp-12345",
            new_password="nova-senha-definitiva-12345",
        )
        assert updated_dto.must_change_password is False

        # Login subsequente com a nova senha
        re_login = auth_service.login(username="usuario.temporario", password="nova-senha-definitiva-12345")
        assert re_login.must_change_password is False


def test_cooldown_is_visible_from_an_independent_repository(auth_service, test_engine):
    from sqlalchemy.orm import Session

    for _ in range(AuthService.MAX_FAILED_ATTEMPTS - 1):
        with pytest.raises(InvalidCredentialsError):
            auth_service.login("login.inexistente", "senha-invalida")

    with Session(test_engine) as session:
        from sqlalchemy import func, select

        from coopera.infrastructure.database.models import LoginFailureModel

        assert session.scalar(select(func.count()).select_from(LoginFailureModel)) == (
            AuthService.MAX_FAILED_ATTEMPTS - 1
        )
        second_auth = AuthService(user_repo=UserRepository(session=session))
        with pytest.raises(AccountLockedError):
            second_auth.login(" LOGIN.INEXISTENTE ", "senha-invalida")


def test_reset_revokes_captured_session(auth_service, user_service):
    from coopera.domain.exceptions import UnauthenticatedError
    from coopera.domain.value_objects import Permission

    admin = auth_service.bootstrap_first_admin(
        full_name="Administrador Principal",
        username="admin.principal",
        password="senha-original-12345",
    )
    with SessionContext.system_scope():
        user_service.reset_password(admin.id, "senha-temporaria-12345")

    with SessionContext.scope_user(admin), pytest.raises(UnauthenticatedError):
        SessionContext.require_permission(Permission.USER_MANAGE)

    new_session = auth_service.login("admin.principal", "senha-temporaria-12345")
    assert new_session.must_change_password


@pytest.mark.parametrize("change", ["role", "inactive", "password"])
def test_access_change_revokes_sessions_across_connections(auth_service, test_engine, change):
    from sqlalchemy.orm import Session

    from coopera.application.dtos import UserUpdateDTO
    from coopera.domain.exceptions import UnauthenticatedError
    from coopera.domain.value_objects import Permission

    auth_service.bootstrap_first_admin(
        full_name="Primeiro Administrador", username="admin.principal", password="senha-forte-12345"
    )
    manager = UserService()
    operator = manager.create_user(
        UserCreateDTO(
            full_name="Segundo Administrador",
            username="admin.secundario",
            password="senha-correta-12345",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
    )
    captured = auth_service.login(operator.username, "senha-correta-12345")
    second_login = auth_service.login(operator.username, "senha-correta-12345")
    with SessionContext.scope_user(captured):
        assert manager.list_users()

    with Session(test_engine) as other_session, SessionContext.system_scope():
        other_manager = UserService(user_repo=UserRepository(session=other_session))
        if change == "password":
            other_manager.reset_password(operator.id, "outra-senha-12345")
        else:
            other_manager.update_user(
                UserUpdateDTO(
                    id=operator.id,
                    full_name=operator.full_name,
                    role=UserRole.CONSULTA if change == "role" else UserRole.ADMINISTRADOR,
                    is_active=change != "inactive",
                )
            )
            # Restaurar os privilégios originais deve exigir nova autenticação.
            other_manager.update_user(
                UserUpdateDTO(
                    id=operator.id,
                    full_name=operator.full_name,
                    role=UserRole.ADMINISTRADOR,
                    is_active=True,
                )
            )

    for session_user in (captured, second_login):
        with SessionContext.scope_user(session_user):
            assert not SessionContext.has_permission(Permission.USER_MANAGE)
            with pytest.raises(UnauthenticatedError, match="faça login novamente"):
                manager.list_users()


def test_concurrent_login_failures_share_the_threshold(test_engine):
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    from coopera.infrastructure.database.models import LoginFailureModel

    def attempt_login(_: int) -> type[Exception]:
        with Session(test_engine) as session:
            service = AuthService(user_repo=UserRepository(session=session))
            with pytest.raises((InvalidCredentialsError, AccountLockedError)) as error:
                service.login("operador.sem.cadastro", "senha-de-ensaio")
            return type(error.value)

    with ThreadPoolExecutor(max_workers=AuthService.MAX_FAILED_ATTEMPTS + 1) as workers:
        results = list(workers.map(attempt_login, range(AuthService.MAX_FAILED_ATTEMPTS + 1)))

    assert results.count(InvalidCredentialsError) == AuthService.MAX_FAILED_ATTEMPTS - 1
    assert results.count(AccountLockedError) == 2
    with Session(test_engine) as session:
        assert session.scalar(select(func.count()).select_from(LoginFailureModel)) == (
            AuthService.MAX_FAILED_ATTEMPTS
        )


def test_failed_session_validation_denies_application_access(auth_service, user_service, monkeypatch):
    import sqlite3

    from coopera.domain.exceptions import UnauthenticatedError

    auth_service.bootstrap_first_admin(
        full_name="Administrador", username="admin.ensaio", password="senha-correta-12345"
    )

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("banco de ensaio indisponível")

    monkeypatch.setattr(sqlite3, "connect", unavailable)
    with pytest.raises(UnauthenticatedError, match="faça login novamente"):
        user_service.list_users()
