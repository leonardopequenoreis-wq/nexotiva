# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório para persistência da trilha de auditoria.

API estritamente append-only na camada de aplicação para garantir rastreabilidade,
conformidade contábil e transparência para cooperativas.
"""

import json
from collections.abc import Callable, Collection
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from coopera.domain.entities import AuditLog, ensure_utc
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.database.models import AuditLogModel
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.utils.formatting import local_day_bounds_utc
from coopera.utils.validators import fold_search_text

_AUDIT_SAFE_PUBLIC_KEYS = frozenset({"sha256", "sha256_hash", "file_sha256"})
_AUDIT_SENSITIVE_EXACT_KEYS = frozenset({"hash", "pwd"})
_AUDIT_SENSITIVE_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "seed",
    "salt",
    "hmac",
    "private_key",
    "master_key",
    "derived_key",
    "api_key",
    "credential",
    # S13 (Inc 156): termos em português, códigos de adesão e chaves do canal.
    "senha",
    "passphrase",
    "recovery_phrase",
    "frase",
    "join_code",
    "cpf",
    "tx_key",
    "rx_key",
)


def _is_sensitive_audit_key(key: str) -> bool:
    low = key.lower()
    if low in _AUDIT_SAFE_PUBLIC_KEYS:
        return False
    if low in _AUDIT_SENSITIVE_EXACT_KEYS:
        return True
    return any(tok in low for tok in _AUDIT_SENSITIVE_SUBSTRINGS)


def sanitize_audit_details(details: dict[str, Any] | Any) -> Any:
    """Higieniza recursivamente dicionários e listas impedindo vazamento de senhas, hashes, seeds ou segredos."""
    if isinstance(details, list):
        return [sanitize_audit_details(item) for item in details]
    if isinstance(details, tuple):
        return [sanitize_audit_details(item) for item in details]
    if not isinstance(details, dict):
        return details

    sanitized: dict[str, Any] = {}
    for k, v in details.items():
        if isinstance(k, str) and _is_sensitive_audit_key(k):
            continue
        sanitized[k] = sanitize_audit_details(v)
    return sanitized


def _serialize_audit_details(details: Any) -> str | None:
    """Limpa e serializa os detalhes (S13, Inc 156): dicionário, lista ou texto JSON.

    Texto que não é JSON é observação livre e fica como foi escrito.
    """
    if isinstance(details, str):
        try:
            parsed = json.loads(details)
        except ValueError:
            return details
        if not isinstance(parsed, (dict, list)):
            return details
        details = parsed
    if isinstance(details, (dict, list, tuple)):
        return json.dumps(sanitize_audit_details(details), ensure_ascii=False)
    return details


class AuditRepository(BaseRepository):
    """Grava e consulta eventos de auditoria imutáveis (append-only)."""

    def __init__(self, session: Session | None = None, device_id: str | None = None):
        super().__init__(session=session, device_id=device_id)
        self._owns_session = session is None

    def _to_domain(self, m: AuditLogModel) -> AuditLog:
        return AuditLog(
            id=m.id,
            timestamp=m.timestamp,
            user=m.user,
            user_id=m.user_id,
            action=AuditAction(m.action) if m.action in AuditAction._value2member_map_ else AuditAction.CREATE,
            entity_name=m.entity_name,
            entity_id=m.entity_id,
            details_json=m.details_json,
        )

    def log(
        self,
        action: AuditAction,
        entity_name: str,
        entity_id: str,
        user: str = "sistema",
        user_id: str | None = None,
        details: dict[str, Any] | str | None = None,
        session: Session | None = None,
        commit: bool = True,
    ) -> AuditLog:
        """Registra uma ação de auditoria com sanitização de credenciais.

        Permite passagem de sessão externa para transação atômica única com
        a operação de negócio. Sessões fornecidas externamente participam da
        transação do chamador e NUNCA são comitadas implicitamente pelo repositório.
        """
        details_str = _serialize_audit_details(details)

        audit = AuditLog(
            user=user,
            user_id=user_id,
            action=action,
            entity_name=entity_name,
            entity_id=entity_id,
            details_json=details_str,
        )
        model = AuditLogModel(
            id=audit.id,
            timestamp=audit.timestamp,
            user=audit.user,
            user_id=audit.user_id,
            action=audit.action.value,
            entity_name=audit.entity_name,
            entity_id=audit.entity_id,
            details_json=audit.details_json,
        )

        is_external_session = (session is not None) or (not self._owns_session)
        target_session = session or self.session
        target_session.add(model)

        if is_external_session:
            # Sessão pertence ao chamador / unidade de trabalho externa:
            # Nunca comita nem reverte; participa via flush().
            target_session.flush()
        else:
            # Sessão de propriedade interna do próprio AuditRepository:
            if commit:
                target_session.commit()
            else:
                target_session.flush()

        return audit

    def list_recent(self, limit: int = 50) -> list[AuditLog]:
        """Recupera os registros mais recentes de auditoria."""
        stmt = (
            select(AuditLogModel)
            .order_by(AuditLogModel.timestamp.desc())
            .limit(limit)
        )
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def list_for_entity(
        self,
        entity_name: str,
        entity_id: str,
        action: AuditAction | None = None,
        session: Session | None = None,
    ) -> list[AuditLog]:
        """Retorna registros de auditoria para uma entidade específica em ordem cronológica."""
        target_session = session or self.session
        stmt = select(AuditLogModel).where(
            AuditLogModel.entity_name == entity_name,
            AuditLogModel.entity_id == entity_id,
        )
        if action is not None:
            stmt = stmt.where(AuditLogModel.action == action.value)
        stmt = stmt.order_by(AuditLogModel.timestamp.asc())
        models = target_session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def details_of(
        self, entity_name: str, actions: Collection[AuditAction] = tuple(AuditAction)
    ) -> list[tuple[datetime, dict[str, Any]]]:
        """Horário e detalhes estruturados dos registros de uma entidade, seja qual for o identificador."""
        stmt = select(AuditLogModel.timestamp, AuditLogModel.details_json).where(
            AuditLogModel.entity_name == entity_name,
            AuditLogModel.action.in_([action.value for action in actions]),
            AuditLogModel.details_json.is_not(None),
        )
        found = []
        for moment, raw in self.session.execute(stmt):
            try:
                details = json.loads(raw)
            except ValueError:
                continue  # observação livre
            if isinstance(details, dict):
                found.append((ensure_utc(moment), details))
        return found

    def _apply_filters(
        self,
        stmt,
        *,
        start_date: datetime | date | None = None,
        end_date: datetime | date | None = None,
        action: AuditAction | str | None = None,
        entity_name: str | None = None,
        user: str | None = None,
        shown_user: Callable[[str], str | None] | None = None,
    ):
        """Aplica filtros compostos na consulta de auditoria (retorna None se nenhum operador casa).

        A busca por operador compara com o nome como ele aparece para quem busca (``shown_user``).
        """
        # Dia local do operador, no mesmo fuso usado para mostrar a hora na tela.
        if start_date:
            if isinstance(start_date, date) and not isinstance(start_date, datetime):
                start_dt = local_day_bounds_utc(start_date)[0]
            else:
                start_dt = ensure_utc(start_date)
            stmt = stmt.where(AuditLogModel.timestamp >= start_dt)

        if end_date:
            if isinstance(end_date, date) and not isinstance(end_date, datetime):
                end_dt = local_day_bounds_utc(end_date)[1]
            else:
                end_dt = ensure_utc(end_date)
            stmt = stmt.where(AuditLogModel.timestamp <= end_dt)

        if action:
            act_val = action.value if hasattr(action, "value") else str(action)
            stmt = stmt.where(AuditLogModel.action == act_val)

        if entity_name and entity_name.strip():
            stmt = stmt.where(AuditLogModel.entity_name == entity_name.strip())

        if user and user.strip():
            needle = fold_search_text(user)
            if needle:
                distinct_users = self.get_distinct_users()
                shown = shown_user or (lambda name: name)
                matched = [u for u in distinct_users if needle in fold_search_text(shown(u) or "")]
                if not matched:
                    return None
                if len(matched) <= 500:
                    stmt = stmt.where(AuditLogModel.user.in_(matched))
                else:
                    chunks = [matched[i : i + 500] for i in range(0, len(matched), 500)]
                    stmt = stmt.where(or_(*[AuditLogModel.user.in_(chunk) for chunk in chunks]))

        return stmt

    def search(
        self,
        start_date: datetime | date | None = None,
        end_date: datetime | date | None = None,
        action: AuditAction | str | None = None,
        entity_name: str | None = None,
        user: str | None = None,
        limit: int = 100,
        offset: int = 0,
        shown_user: Callable[[str], str | None] | None = None,
    ) -> list[AuditLog]:
        """Consulta avançada na trilha de auditoria com filtros compostos."""
        stmt = self._apply_filters(
            select(AuditLogModel),
            start_date=start_date,
            end_date=end_date,
            action=action,
            entity_name=entity_name,
            user=user,
            shown_user=shown_user,
        )
        if stmt is None:
            return []

        stmt = stmt.order_by(AuditLogModel.timestamp.desc()).offset(offset).limit(limit)
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain(m) for m in models]

    def count_filtered(
        self,
        start_date: datetime | date | None = None,
        end_date: datetime | date | None = None,
        action: AuditAction | str | None = None,
        entity_name: str | None = None,
        user: str | None = None,
        shown_user: Callable[[str], str | None] | None = None,
    ) -> int:
        """Retorna o número total de registros que satisfazem aos filtros informados."""
        stmt = self._apply_filters(
            select(func.count(AuditLogModel.id)),
            start_date=start_date,
            end_date=end_date,
            action=action,
            entity_name=entity_name,
            user=user,
            shown_user=shown_user,
        )
        if stmt is None:
            return 0

        return self.session.execute(stmt).scalar() or 0

    def get_distinct_users(self) -> list[str]:
        """Retorna lista de operadores com registros na auditoria."""
        stmt = select(AuditLogModel.user).distinct().order_by(AuditLogModel.user.asc())
        return [row[0] for row in self.session.execute(stmt).all() if row[0]]

    def get_distinct_entities(self) -> list[str]:
        """Retorna lista de entidades auditadas no sistema."""
        stmt = select(AuditLogModel.entity_name).distinct().order_by(AuditLogModel.entity_name.asc())
        return [row[0] for row in self.session.execute(stmt).all() if row[0]]
