# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Trilha de auditoria das escritas internas de sincronização (A-N08, Inc 186)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.repositories.audit_repo import AuditRepository


def log_sync_write(
    session: Session, *, action: AuditAction, entity_name: str, entity_id: str, details: dict[str, Any]
) -> None:
    """Grava a linha em ``audit_logs`` na mesma transação da mudança, sem commit próprio.

    Se a mudança for desfeita (rollback), a linha some junto; se a linha falhar, a mudança não sobe.
    Sem operador (tarefa interna em ``system_scope``), o autor fica "sistema".
    """
    authenticated = SessionContext.is_authenticated()
    AuditRepository(session).log(
        action=action,
        entity_name=entity_name,
        entity_id=entity_id,
        user=SessionContext.get_current_username() if authenticated else "sistema",
        user_id=SessionContext.get_current_user_id() if authenticated else None,
        details=details,
        session=session,
    )
