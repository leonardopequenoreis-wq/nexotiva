# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para autenticação, controle de sessão e bootstrap seguro."""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from coopera.application.dtos import UserCreateDTO, UserDTO
from coopera.application.session_context import AuthenticatedUserDTO, SessionContext
from coopera.domain.entities import User
from coopera.domain.exceptions import (
    AccountLockedError,
    AdministrativeInconsistencyError,
    InvalidCredentialsError,
    ValidationError,
)
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.user_repo import UserRepository
from coopera.infrastructure.security.password_hasher import PasswordHasher


class AuthService:
    """Gerencia autenticação de operadores, proteção contra força bruta e bootstrap inicial."""

    MAX_FAILED_ATTEMPTS = 5
    LOCKOUT_DURATION_SECONDS = 60.0
    FAILURE_DELAY_SECONDS = 1.0

    def __init__(
        self,
        user_repo: UserRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.user_repo = user_repo or UserRepository()
        self.audit_repo = audit_repo or AuditRepository()

    def _to_dto(self, user: User) -> UserDTO:
        persisted_session_is_valid = self.user_repo.session_validator(user)
        user_id = user.id
        username = user.username
        role = user.role
        must_change_password = user.must_change_password

        def validate(candidate: UserDTO) -> bool:
            return (
                candidate.id == user_id
                and candidate.username == username
                and candidate.role == role
                and candidate.must_change_password == must_change_password
                and persisted_session_is_valid()
            )

        return AuthenticatedUserDTO(
            validate_session=validate,
            id=user.id,
            username=user.username,
            full_name=user.full_name,
            role=user.role,
            is_active=user.is_active,
            must_change_password=user.must_change_password,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )

    def check_system_initialization_status(self) -> str:
        """Determina o estado de inicialização do sistema.

        Retornos possíveis:
        - 'UNINITIALIZED': banco sem nenhum usuário cadastrado (count_all == 0).
        - 'INCONSISTENT': banco com usuários mas sem nenhum Administrador ativo.
        - 'READY': banco pronto com pelo menos um Administrador ativo.
        """
        total = self.user_repo.count_all()
        if total == 0:
            return "UNINITIALIZED"

        active_admins = self.user_repo.count_active_admins()
        if active_admins == 0:
            return "INCONSISTENT"

        return "READY"

    def bootstrap_first_admin(
        self,
        dto: UserCreateDTO | None = None,
        *,
        full_name: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ) -> UserDTO:
        """Executa a criação segura do primeiro Administrador em banco não inicializado."""
        total = self.user_repo.count_all()
        if total > 0:
            raise AdministrativeInconsistencyError(
                "Inconsistência administrativa: o assistente de configuração inicial só pode ser executado em uma base de dados nova (sem usuários)."
            )

        if dto is not None:
            admin_username = dto.username.strip()
            admin_full_name = dto.full_name.strip()
            admin_password = dto.initial_password or dto.password
        else:
            admin_username = (username or "").strip()
            admin_full_name = (full_name or "").strip()
            admin_password = password or ""

        # Valida dados e gera hash criptográfico
        PasswordHasher.validate_password_policy(admin_password)
        hashed_password = PasswordHasher.hash_password(admin_password)

        admin_user = User(
            username=admin_username,
            full_name=admin_full_name,
            role=UserRole.ADMINISTRADOR,
            password_hash=hashed_password,
            is_active=True,
            must_change_password=False,
        )
        admin_user.validate_new_login()
        # U9 (Inc 225): o assistente já deixa o Administrador conectado; sem isto a tela de
        # Operadores mostrava "Nunca acessou" e a auditoria não tinha o primeiro acesso.
        admin_user.last_login_at = datetime.now(UTC)

        # Transação atômica única: inserção do admin + log de auditoria
        session = self.user_repo.session
        try:
            self.user_repo.begin_write()
            if self.user_repo.count_all() > 0:
                raise AdministrativeInconsistencyError(
                    "Inconsistência administrativa: a base de dados já foi inicializada."
                )
            saved_user = self.user_repo.add(admin_user, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="User",
                entity_id=saved_user.id,
                user="SYSTEM",
                user_id=saved_user.id,
                details={
                    "username": saved_user.username,
                    "full_name": saved_user.full_name,
                    "role": saved_user.role.value,
                    "event": "initial_bootstrap",
                },
                session=session,
            )
            self.audit_repo.log(
                action=AuditAction.LOGIN,
                entity_name="Auth",
                entity_id=saved_user.id,
                user=saved_user.username,
                user_id=saved_user.id,
                details={
                    "username": saved_user.username,
                    "role": saved_user.role.value,
                    "event": "initial_bootstrap",
                },
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise

        user_dto = self._to_dto(saved_user)
        SessionContext.set_current_user(user_dto)
        return user_dto

    @staticmethod
    def _lockout_error(seconds: float) -> AccountLockedError:
        return AccountLockedError(
            "Conta bloqueada temporariamente por excesso de tentativas. "
            f"Aguarde {max(1, int(seconds))} segundos."
        )

    def login(
        self, username: str, password: str, *, wait: Callable[[float], None] | None = None
    ) -> UserDTO:
        """Autentica com verificação uniforme e janela de falhas persistida.

        Depois de várias falhas há uma espera antes da conferência. ``wait`` diz como esperar esses
        segundos sem travar a janela; sem ele, a própria chamada para.
        """
        clean_user = username.strip().lower()
        username_key = sha256(clean_user.encode("utf-8")).hexdigest()
        duration = timedelta(seconds=self.LOCKOUT_DURATION_SECONDS)
        session = self.user_repo.session
        try:
            recent = self.user_repo.recent_login_failures(
                username_key, datetime.now(UTC) - duration
            )
            if 3 <= len(recent) < self.MAX_FAILED_ATTEMPTS:
                (wait or time.sleep)(self.FAILURE_DELAY_SECONDS)

            self.user_repo.begin_write()
            now = datetime.now(UTC)
            recent = self.user_repo.recent_login_failures(username_key, now - duration)
            if len(recent) >= self.MAX_FAILED_ATTEMPTS:
                raise self._lockout_error((recent[0] + duration - now).total_seconds())

            self.user_repo.prune_login_failures(now - duration)
            user = self.user_repo.get_by_username(clean_user)
            if not user or not user.is_active or len(password) > PasswordHasher.MAX_PASSWORD_LENGTH:
                PasswordHasher.verify_dummy(password)
                password_ok = False
            else:
                password_ok = PasswordHasher.verify_password(password, user.password_hash)

            if not password_ok:
                self.user_repo.record_login_failure(username_key, datetime.now(UTC))
                shown_user = user.username if user else self._shortened(clean_user)
                self.audit_repo.log(
                    action=AuditAction.LOGIN_FAILED,
                    entity_name="Auth",
                    entity_id=shown_user,
                    user=shown_user,
                    details={"username": shown_user, "reason": "invalid_credentials"},
                    session=session,
                )
            else:
                self.user_repo.clear_login_failures(username_key)
                user.last_login_at = datetime.now(UTC)
                user.mark_updated()
                self.user_repo.update(user, commit=False)
                self.audit_repo.log(
                    action=AuditAction.LOGIN,
                    entity_name="Auth",
                    entity_id=user.id,
                    user=user.username,
                    user_id=user.id,
                    details={"username": user.username, "role": user.role.value},
                    session=session,
                )
            session.commit()
        except Exception:
            session.rollback()
            raise

        if user is None or not password_ok:
            if len(recent) + 1 >= self.MAX_FAILED_ATTEMPTS:
                raise self._lockout_error(self.LOCKOUT_DURATION_SECONDS)
            raise InvalidCredentialsError("Nome de usuário ou senha incorretos.")

        user_dto = self._to_dto(user)
        SessionContext.set_current_user(user_dto)
        return user_dto

    def logout(self) -> None:
        """Encerra a sessão ativa e registra na auditoria."""
        if SessionContext.is_authenticated():
            try:
                current = SessionContext.get_current_user()
                self.audit_repo.log(
                    action=AuditAction.LOGOUT,
                    entity_name="Auth",
                    entity_id=current.id,
                    user=current.username,
                    user_id=current.id,
                    details={"username": current.username},
                )
            except Exception:  # noqa: S110 - falha ao auditar o logout não impede sair
                pass
        SessionContext.clear()

    @staticmethod
    def _shortened(typed: str) -> str:
        """Só o começo de um nome que não é de nenhum operador (J-E03, 23/12/2026).

        A pessoa pode ter digitado ali o próprio CPF ou a senha, e a auditoria não se apaga.
        """
        return (typed[:2] if len(typed) >= 6 else "") + "***"

    @staticmethod
    def _failure_key(username: str) -> str:
        return sha256(username.strip().lower().encode("utf-8")).hexdigest()

    def ensure_current_operator_not_locked(self) -> None:
        """Recusa e encerra a sessão quando a conta do operador conectado está bloqueada.

        C-14 (Inc 182). DECISÃO (13/12/2026, responsável pelo produto: "Encerrar a sessão"): conta
        bloqueada por tentativas (no login de outra estação, por exemplo) não confere senha e não
        continua conectada.
        """
        user = SessionContext.get_current_user()
        duration = timedelta(seconds=self.LOCKOUT_DURATION_SECONDS)
        now = datetime.now(UTC)
        recent = self.user_repo.recent_login_failures(self._failure_key(user.username), now - duration)
        if len(recent) >= self.MAX_FAILED_ATTEMPTS:
            self.logout()
            raise self._lockout_error((recent[0] + duration - now).total_seconds())

    def record_wrong_operator_password(self, *, event: str) -> None:
        """Senha do operador conectado errada numa operação sensível: trilha e limite do login.

        C-14 (Inc 182). DECISÃO (13/12/2026, responsável pelo produto: "Contar como no login"): vale
        para a restauração de cópia não verificada como para a troca de senha (Inc 172). A tentativa
        que atinge o limite bloqueia a conta e encerra a sessão.
        """
        user = SessionContext.get_current_user()
        session = self.user_repo.session
        duration = timedelta(seconds=self.LOCKOUT_DURATION_SECONDS)
        key = self._failure_key(user.username)
        try:
            self.user_repo.begin_write()
            now = datetime.now(UTC)
            recent = self.user_repo.recent_login_failures(key, now - duration)
            self.user_repo.record_login_failure(key, now)
            self.audit_repo.log(
                action=AuditAction.LOGIN_FAILED,
                entity_name="Auth",
                entity_id=user.id,
                user=user.username,
                user_id=user.id,
                details={"username": user.username, "reason": "wrong_operator_password", "event": event},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        if len(recent) + 1 >= self.MAX_FAILED_ATTEMPTS:
            self.logout()
            raise self._lockout_error(self.LOCKOUT_DURATION_SECONDS)

    def change_own_password(self, current_password: str, new_password: str) -> UserDTO:
        """Permite que o operador conectado altere sua própria senha.

        N11 (Inc 172). DECISÃO (13/12/2026, responsável pelo produto: "Contar como no login"): senha
        atual errada vai para a trilha e soma no mesmo limite de tentativas do login (mesma chave e
        mesma janela). Conta já bloqueada recusa a troca sem conferir a senha; a tentativa que atinge
        o limite bloqueia a conta e encerra a sessão. A troca bem-sucedida zera as tentativas.
        C-14 (Inc 182; decisão "Encerrar a sessão"): conta que já estava bloqueada também encerra.
        """
        session = self.user_repo.session
        duration = timedelta(seconds=self.LOCKOUT_DURATION_SECONDS)
        wrong_password = False
        already_locked = False
        try:
            self.user_repo.begin_write()
            user_dto = SessionContext.get_current_user()
            user = self.user_repo.get_by_id(user_dto.id)
            if not user:
                raise InvalidCredentialsError("Operador não encontrado.")

            username_key = sha256(user.username.strip().lower().encode("utf-8")).hexdigest()
            now = datetime.now(UTC)
            recent = self.user_repo.recent_login_failures(username_key, now - duration)
            if len(recent) >= self.MAX_FAILED_ATTEMPTS:
                already_locked = True
                raise self._lockout_error((recent[0] + duration - now).total_seconds())

            if not PasswordHasher.verify_password(current_password, user.password_hash):
                self.user_repo.record_login_failure(username_key, now)
                self.audit_repo.log(
                    action=AuditAction.LOGIN_FAILED,
                    entity_name="Auth",
                    entity_id=user.id,
                    user=user.username,
                    user_id=user.id,
                    details={
                        "username": user.username,
                        "reason": "wrong_current_password",
                        "event": "own_password_change",
                    },
                    session=session,
                )
                session.commit()
                wrong_password = True
                raise InvalidCredentialsError("A senha atual informada está incorreta.")
            # S10 (Inc 152): a senha temporária é conhecida por quem a definiu; repeti-la não conta como troca.
            if PasswordHasher.verify_password(new_password, user.password_hash):
                raise ValidationError("A nova senha precisa ser diferente da atual.")

            PasswordHasher.validate_password_policy(new_password)
            user.password_hash = PasswordHasher.hash_password(new_password)
            user.must_change_password = False
            user.mark_updated()
            self.user_repo.clear_login_failures(username_key)

            user = self.user_repo.update(user, commit=False)
            self.audit_repo.log(
                action=AuditAction.PASSWORD_CHANGE,
                entity_name="User",
                entity_id=user.id,
                user=user.username,
                user_id=user.id,
                details={"user_id": user.id, "event": "own_password_change"},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            if already_locked:
                self.logout()
                raise
            if wrong_password and len(recent) + 1 >= self.MAX_FAILED_ATTEMPTS:
                self.logout()
                raise self._lockout_error(self.LOCKOUT_DURATION_SECONDS) from None
            raise

        updated_dto = self._to_dto(user)
        SessionContext.set_current_user(updated_dto)
        return updated_dto
