# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório SQLAlchemy para gerenciamento de operadores e credenciais."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from coopera.domain.entities import User
from coopera.domain.value_objects import SyncStatus, UserRole
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import LoginFailureModel, UserModel
from coopera.infrastructure.repositories.base_repo import BaseRepository


class UserRepository(BaseRepository):
    """Encapsula operações de banco de dados para a entidade User."""

    def _to_domain(self, model: UserModel) -> User:
        """Converte UserModel para a entidade de domínio User.

        Versões até 22/12/2026 inativavam gravando ``deleted_at``: esse operador é sempre inativo.
        """
        return User(
            id=model.id,
            created_at=model.created_at,
            updated_at=model.updated_at,
            deleted_at=model.deleted_at,
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status),
            username=model.username,
            full_name=model.full_name,
            role=UserRole(model.role),
            password_hash=model.password_hash,
            is_active=model.is_active and model.deleted_at is None,
            must_change_password=model.must_change_password,
            last_login_at=model.last_login_at,
            session_generation=model.session_generation,
        )

    def _to_model(self, entity: User) -> UserModel:
        """Converte a entidade User para o modelo ORM UserModel."""
        return UserModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            username=entity.username,
            full_name=entity.full_name,
            role=entity.role.value,
            password_hash=entity.password_hash,
            is_active=entity.is_active,
            must_change_password=entity.must_change_password,
            last_login_at=entity.last_login_at,
            session_generation=entity.session_generation,
        )

    def get_by_id(self, user_id: str, *, include_removed: bool = False) -> User | None:
        """Busca operador pelo UUID primário (``include_removed``: também o inativado com ``deleted_at``)."""
        stmt = select(UserModel).where(UserModel.id == user_id)
        if not include_removed:
            stmt = stmt.where(UserModel.deleted_at.is_(None))
        model = self.session.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def get_by_username(self, username: str, *, include_removed: bool = False) -> User | None:
        """Busca operador por login com comparação case-insensitive (``include_removed`` como em ``get_by_id``)."""
        clean_user = username.strip().lower()
        stmt = select(UserModel).where(func.lower(UserModel.username) == clean_user)
        if not include_removed:
            stmt = stmt.where(UserModel.deleted_at.is_(None))
        model = self.session.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def list_all(self, include_inactive: bool = False) -> list[User]:
        """Lista os operadores; com ``include_inactive``, também os inativados com ``deleted_at``."""
        stmt = select(UserModel)
        if not include_inactive:
            stmt = stmt.where(UserModel.is_active.is_(True), UserModel.deleted_at.is_(None))
        stmt = stmt.order_by(UserModel.full_name.asc())
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def count_all(self) -> int:
        """Conta absolutamente todos os registros de usuários existentes.

        Utilizado para determinar se o sistema está em estado de primeira instalação.
        """
        stmt = select(func.count(UserModel.id))
        return self.session.execute(stmt).scalar() or 0

    def count_total_active(self) -> int:
        """Conta operadores ativos e não removidos."""
        stmt = select(func.count(UserModel.id)).where(
            UserModel.is_active.is_(True),
            UserModel.deleted_at.is_(None),
        )
        return self.session.execute(stmt).scalar() or 0

    def count_active_admins(self) -> int:
        """Conta Administradores ativos e válidos para preservar invariantes."""
        stmt = select(func.count(UserModel.id)).where(
            UserModel.role == UserRole.ADMINISTRADOR.value,
            UserModel.is_active.is_(True),
            UserModel.deleted_at.is_(None),
        )
        return self.session.execute(stmt).scalar() or 0

    def add(self, user: User, commit: bool = True) -> User:
        """Adiciona um novo operador ao banco de dados."""
        model = self._to_model(user)
        self.session.add(model)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def update(self, user: User, commit: bool = True) -> User:
        """Atualiza os dados de um operador existente."""
        stmt = select(UserModel).where(UserModel.id == user.id)
        model = self.session.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()
        if not model:
            raise ValueError(f"Operador {user.id} não encontrado para atualização.")

        if (
            model.role != user.role.value
            or model.username != user.username
            or model.password_hash != user.password_hash
            or model.is_active != user.is_active
            or model.must_change_password != user.must_change_password
            or model.deleted_at != user.deleted_at
        ):
            model.session_generation = str(uuid4())
        model.username = user.username
        model.full_name = user.full_name
        model.role = user.role.value
        model.password_hash = user.password_hash
        model.is_active = user.is_active
        model.must_change_password = user.must_change_password
        model.last_login_at = user.last_login_at
        model.updated_at = user.updated_at
        model.deleted_at = user.deleted_at
        model.version = user.version

        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain(model)

    def begin_write(self) -> None:
        """Serializa leituras e escritas de autenticação entre conexões SQLite."""
        DatabaseManager.register_session_write(self.session)
        conn = self.session.connection()
        raw = conn.connection.dbapi_connection
        if not raw.in_transaction:
            conn.exec_driver_sql("BEGIN IMMEDIATE")

    def session_validator(self, user: User) -> Callable[[], bool]:
        """Valida uma sessão por leitura nova do arquivo, sem reutilizar o pool do operador."""
        bind = self.session.get_bind()
        stmt = select(UserModel.id).where(
            UserModel.id == user.id,
            UserModel.session_generation == user.session_generation,
            UserModel.username == user.username,
            UserModel.role == user.role.value,
            UserModel.must_change_password == user.must_change_password,
            UserModel.is_active.is_(True),
            UserModel.deleted_at.is_(None),
        )
        database = bind.engine.url.database
        if database is None or database == ":memory:":
            def validate_in_memory() -> bool:
                with Session(bind) as session:
                    return session.execute(stmt).scalar_one_or_none() is not None

            return validate_in_memory

        path = Path(database).resolve(strict=True)
        stat = path.stat()
        file_identity = (stat.st_dev, stat.st_ino)
        uri = f"{path.as_uri()}?mode=ro"
        compiled = stmt.compile(dialect=bind.dialect)
        parameters = tuple(compiled.params[key] for key in compiled.positiontup)

        def is_same_database() -> bool:
            current = path.stat()
            return (current.st_dev, current.st_ino) == file_identity

        def validate_file() -> bool:
            if not is_same_database():
                return False
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                valid = connection.execute(str(compiled), parameters).fetchone() is not None
            return valid and is_same_database()

        return validate_file

    def recent_login_failures(self, username_key: str, cutoff: datetime) -> list[datetime]:
        stmt = (
            select(LoginFailureModel.created_at)
            .where(
                LoginFailureModel.username_key == username_key,
                LoginFailureModel.created_at > cutoff,
            )
            .order_by(LoginFailureModel.created_at)
        )
        return list(self.session.scalars(stmt))

    def record_login_failure(self, username_key: str, occurred_at: datetime) -> None:
        self.session.add(
            LoginFailureModel(
                id=str(uuid4()),
                username_key=username_key,
                created_at=occurred_at,
                updated_at=occurred_at,
            )
        )

    def clear_login_failures(self, username_key: str) -> None:
        self.session.execute(delete(LoginFailureModel).where(LoginFailureModel.username_key == username_key))

    def prune_login_failures(self, cutoff: datetime) -> None:
        # Dados operacionais temporários. A trilha de auditoria mantém cada falha.
        self.session.execute(delete(LoginFailureModel).where(LoginFailureModel.created_at <= cutoff))
