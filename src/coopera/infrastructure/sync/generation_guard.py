# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Proteção comum da linhagem causal, inclusive após restauração de cópia antiga."""

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from coopera.domain.exceptions import (
    SyncCausalError,
    SyncRecoveryRequiredError,
    SyncStaleGenerationError,
)
from coopera.domain.value_objects import SyncGenerationStatus
from coopera.infrastructure.database.models import SyncDatasetMetadataModel, SyncGenerationModel


def require_operational_generation(
    session: Session, generation_id: str | None = None
) -> str | None:
    """Ausência de dataset permite legado; linhagem bloqueada nunca permite fallback."""
    try:
        meta = session.scalar(
            select(SyncDatasetMetadataModel)
            .where(
                SyncDatasetMetadataModel.id == 1,
            )
            .execution_options(populate_existing=True)
        )
    except OperationalError as exc:
        if generation_id is None and "no such table: sync_dataset_metadata" in str(exc).lower():
            return None  # Banco anterior à fundação 007, sem geração v0.9.
        raise
    if meta is None:
        if generation_id is not None:
            raise SyncCausalError("A geração informada não pertence a um dataset ativo.")
        return None
    if not meta.current_generation_id:
        raise SyncCausalError(
            "Dataset sem ponteiro de geração. Verifique a recuperação da sincronização."
        )
    current = session.scalar(
        select(SyncGenerationModel)
        .where(
            SyncGenerationModel.generation_id == meta.current_generation_id,
        )
        .execution_options(populate_existing=True)
    )
    if current is not None and current.status == SyncGenerationStatus.RECOVERY_INCOMPLETE.value:
        raise SyncRecoveryRequiredError(
            "Nada foi gravado: esta base veio de uma cópia de segurança restaurada e está em modo de consulta. "
            "Novos lançamentos ficam bloqueados até concluir a recuperação em Sincronização. A faixa amarela no "
            "alto da janela mostra o próximo passo. Guarde a cópia de segurança.\n\n"
            "Código para o suporte: SYNC_RESTORE_RECOVERY_REQUIRED"
        )
    if current is None or current.status != SyncGenerationStatus.ACTIVE.value:
        raise SyncCausalError(f"Geração {meta.current_generation_id} não está ACTIVE.")
    if generation_id is not None and generation_id != current.generation_id:
        raise SyncStaleGenerationError("A geração informada diverge da geração atual do dataset.")
    return current.generation_id
