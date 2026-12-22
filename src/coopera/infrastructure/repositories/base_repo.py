# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Classe base para repositórios do COOPERA com suporte a outbox de sincronização."""

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.database.connection import DatabaseManager, get_session_factory

if TYPE_CHECKING:
    from coopera.application.sync.contracts import SyncEvent
    from coopera.application.sync.local_mutation_coordinator import (
        LocalMutationContext,
        LocalSyncMutationCoordinator,
    )


class BaseRepository:
    """Repositório base que recebe uma sessão opcional ou instancia a padrão."""

    def __init__(self, session: Session | None = None, device_id: str | None = None):
        self._session = session
        self._external_session = session is not None
        self._session_generation = DatabaseManager.get_generation()
        self._device_id = device_id

    @property
    def session(self) -> Session:
        current_gen = DatabaseManager.get_generation()
        if not self._external_session and (
            self._session is None or self._session_generation != current_gen
        ):
            if self._session is not None:
                try:
                    self._session.close()
                except Exception:  # noqa: S110 - sessão antiga já invalidada; abre-se uma nova
                    pass
            self._session = get_session_factory()()
            self._session_generation = current_gen
        elif self._session is None:
            self._session = get_session_factory()()
        return self._session

    def _get_session(self, session: Session | None = None) -> Session:
        """Retorna a sessão transacional fornecida ou a sessão padrão do repositório."""
        if session is not None:
            return session
        return self.session

    def get_mutation_coordinator(self, session: Session | None = None) -> "LocalSyncMutationCoordinator":
        """Instancia o coordenador de sincronização vinculado à sessão ativa."""
        from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator

        sess = self._get_session(session)
        return LocalSyncMutationCoordinator(session=sess, device_id=self._device_id)

    @property
    def mutation_coordinator(self) -> "LocalSyncMutationCoordinator":
        return self.get_mutation_coordinator()

    def prepare_sync_mutation(
        self,
        entity_type: str,
        entity_id: str,
        operation: SyncOperation,
        current_data: dict[str, Any] | Any | None = None,
        base_version: int | None = None,
        session: Session | None = None,
    ) -> "LocalMutationContext":
        """Prepara a mutação de sincronização com bloqueio de manutenção, drenagem e writer lock imediato."""
        sess = self._get_session(session)
        DatabaseManager.register_session_write(sess)
        coordinator = self.get_mutation_coordinator(session=sess)
        return coordinator.prepare_mutation(
            entity_type=entity_type,
            entity_id=entity_id,
            operation=operation,
            current_data=current_data,
            base_version=base_version,
        )

    def complete_sync_mutation(
        self,
        ctx: "LocalMutationContext",
        new_data: dict[str, Any] | Any,
        new_version: int | None = None,
        session: Session | None = None,
    ) -> "SyncEvent":
        """Completa a mutação de sincronização gerando o evento e avançando o cabeçote via CAS."""
        coordinator = self.get_mutation_coordinator(session=session)
        return coordinator.complete_mutation(
            ctx=ctx,
            new_data=new_data,
            new_version=new_version,
        )

    def record_sync_event(
        self,
        entity_type: str,
        entity_id: str,
        operation: SyncOperation,
        base_version: int,
        new_version: int,
        payload: dict[str, Any],
        session: Session | None = None,
    ) -> None:
        """Legado v0.8: registra evento na outbox de sincronização."""
        from coopera.infrastructure.repositories.sync_repo import SyncEventRepository

        sess = self._get_session(session)
        sync_repo = SyncEventRepository(session=sess)
        sync_repo.record_event(
            entity_type=entity_type,
            entity_id=entity_id,
            operation=operation,
            base_version=base_version,
            new_version=new_version,
            raw_payload=payload,
            session=sess,
        )
