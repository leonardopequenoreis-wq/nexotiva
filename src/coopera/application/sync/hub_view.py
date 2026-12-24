# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0
"""O que a Sede informa a um posto sobre os registros com mudanças paralelas (ver ``SyncHubViewV1``)."""

from __future__ import annotations

from sqlalchemy import func, select, tuple_, union_all
from sqlalchemy.orm import Session

from coopera.application.sync.contracts import SyncHubViewV1
from coopera.domain.value_objects import SyncInboxStatus, SyncPeerRole
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncInboxEventModel,
    SyncPeerModel,
)

# Recebidos e guardados que ainda não valem nesta base.
WAITING_STATUSES = (
    SyncInboxStatus.RECEIVED.value, SyncInboxStatus.PENDING_DEPENDENCY.value, SyncInboxStatus.CONFLICT.value,
)
# Teto de lançamentos citados (cerca de 1 MB); os registros mudados por último entram primeiro. O que ficar de
# fora volta a entrar quando mudar.
MAX_CITED_EVENTS = 20_000


def hub_view_for(session: Session, peer_id: str) -> SyncHubViewV1 | None:
    """As versões que valem aqui, para o posto ``peer_id``; ``None`` se esta não é a Sede dele ou não há o que dizer.

    Só entram os registros em que duas mudanças partiram da mesma versão, ou que foram criados duas vezes: sem
    isso, o histórico é uma linha só, e todas as estações chegam ao mesmo valor. Fica de fora o registro em que
    a Sede recusou uma mudança do próprio posto: ela não foi julgada, e seguir a Sede apagaria a mudança.
    """
    peer = session.get(SyncPeerModel, peer_id)
    meta = session.get(SyncDatasetMetadataModel, 1)
    if peer is None or peer.role != SyncPeerRole.SPOKE.value or meta is None or not meta.current_generation_id:
        return None
    generation_id = meta.current_generation_id
    head, received = SyncEntityHeadModel, SyncInboxEventModel
    steps = union_all(*(
        select(model.entity_type, model.entity_id, model.base_version, model.base_state_hash).where(
            model.sync_generation_id == generation_id)
        for model in (SyncEventModel, received)
    )).subquery()
    forked = select(steps.c.entity_type, steps.c.entity_id).group_by(*steps.c).having(func.count() > 1)
    refused = select(received.entity_type, received.entity_id).where(
        received.sync_generation_id == generation_id,
        received.origin_device_id == peer_id,
        received.status == SyncInboxStatus.REJECTED.value,
    )
    # Lidos antes das versões que valem: se outra gravação entrar no meio, a versão nova não está aqui, e o
    # registro espera o próximo pacote.
    decided: dict[tuple[str, str], list[str]] = {}
    for model, only in ((SyncEventModel, ()), (received, (received.status.not_in(WAITING_STATUSES),))):
        for entity_type, entity_id, event_id in session.execute(
            select(model.entity_type, model.entity_id, model.event_id).where(
                model.sync_generation_id == generation_id, *only,
                tuple_(model.entity_type, model.entity_id).in_(forked),
                tuple_(model.entity_type, model.entity_id).not_in(refused),
            ).order_by(model.origin_device_id, model.sequence)
        ):
            decided.setdefault((entity_type, entity_id), []).append(event_id)
    records: dict[str, tuple[str, ...]] = {}
    room = MAX_CITED_EVENTS
    for entity_type, entity_id, in_force in session.execute(
        select(head.entity_type, head.entity_id, head.event_id).where(
            head.sync_generation_id == generation_id, head.event_id.is_not(None),
            tuple_(head.entity_type, head.entity_id).in_(forked),
        ).order_by(head.updated_at_utc.desc(), head.entity_type, head.entity_id)
    ):
        events = decided.get((entity_type, entity_id), [])
        if in_force not in events:
            continue
        room -= len(events)
        if room < 0:
            break
        records[SyncHubViewV1.key(entity_type, entity_id)] = (in_force, *(e for e in events if e != in_force))
    return SyncHubViewV1(records) if records else None
