# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 153 — achado S05 da auditoria de segurança (11/12/2026): rejeição atômica do lote.

Um lote com equívoco é recusado inteiro. Só a suspensão da origem fica gravada; os eventos
válidos que vieram antes do equívoco no mesmo lote não podem ficar custodiados na caixa de
entrada, porque a origem que os mandou acabou de se mostrar não confiável.
"""

from __future__ import annotations

import dataclasses
import uuid

import pytest
from sqlalchemy import func, select

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.contracts import compute_event_fingerprint_v1
from coopera.application.sync.inbox_service import SyncInboxService
from coopera.config import config
from coopera.domain.exceptions import SyncCausalError
from coopera.domain.value_objects import SyncOriginStreamStatus
from coopera.infrastructure.database.models import SyncInboxEventModel, SyncOriginStateModel
from tests.integration.test_sync_inbox_and_ack import _make_batch, _make_v1_event


def _event(gen_id, origin, sequence, name):
    return _make_v1_event(
        gen_id=gen_id, origin_device_id=origin, sequence=sequence, entity_id=str(uuid.uuid4()), name=name
    )


def _with_event_id(ev, event_id):
    """Mesmo evento com outro event_id e fingerprint recalculado (integridade válida)."""
    fields = {f.name: getattr(ev, f.name) for f in dataclasses.fields(ev)}
    fields["event_id"] = event_id
    fp_args = {k: v for k, v in fields.items() if k not in ("event_fingerprint", "resolution_metadata_json")}
    fields["event_fingerprint"] = compute_event_fingerprint_v1(**fp_args)
    return type(ev)(**fields)


def _state(db_session, gen_id, origin):
    return db_session.execute(
        select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id,
            SyncOriginStateModel.origin_device_id == origin,
        )
    ).scalar_one()


def _inbox_ids(db_session, origin):
    rows = db_session.execute(
        select(SyncInboxEventModel.event_id).where(SyncInboxEventModel.origin_device_id == origin)
    ).scalars()
    return set(rows)


def test_slot_equivocation_rejects_the_whole_batch(db_session):
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    origin = "spoke-s05-slot"
    inbox = SyncInboxService(db_session)
    first = _event(gen_id, origin, 1, "Original")
    third = _event(gen_id, origin, 3, "Chegou antes, com lacuna na 2")
    inbox.ingest_batch(_make_batch(gen_id, origin, [first, third]))

    # O lote precisa vir em ordem crescente: a 2 (válida) vem antes da 3 forjada no slot já ocupado.
    valid_new = _event(gen_id, origin, 2, "Válido antes do equívoco")
    forged = _event(gen_id, origin, 3, "Forjado no mesmo slot")
    with pytest.raises(SyncCausalError, match="EQUIVOCATION_DETECTED"):
        inbox.ingest_batch(_make_batch(gen_id, origin, [valid_new, forged]))

    db_session.expire_all()
    state = _state(db_session, gen_id, origin)
    assert state.status == SyncOriginStreamStatus.SUSPENDED.value
    assert state.suspension_reason == "EQUIVOCATION_DETECTED"
    assert _inbox_ids(db_session, origin) == {first.event_id, third.event_id}, "evento do lote recusado ficou custodiado"
    assert state.custody_contiguous_sequence == 1
    assert state.highest_seen_sequence == 3


def test_event_id_reuse_rejects_the_whole_batch(db_session):
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    origin = "spoke-s05-id"
    inbox = SyncInboxService(db_session)
    first = _event(gen_id, origin, 1, "Primeiro")
    inbox.ingest_batch(_make_batch(gen_id, origin, [first]))

    valid_new = _event(gen_id, origin, 2, "Válido")
    reused = _with_event_id(_event(gen_id, origin, 3, "Reaproveita id"), first.event_id)
    with pytest.raises(SyncCausalError, match="EQUIVOCATION_DETECTED"):
        inbox.ingest_batch(_make_batch(gen_id, origin, [valid_new, reused]))

    db_session.expire_all()
    assert _state(db_session, gen_id, origin).status == SyncOriginStreamStatus.SUSPENDED.value
    assert _inbox_ids(db_session, origin) == {first.event_id}


def test_equivocation_on_a_new_origin_still_records_the_suspension(db_session):
    """Origem vista pela primeira vez no próprio lote recusado: a suspensão não pode se perder."""
    gen_id = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=config.sync.device_id)
    origin = "spoke-s05-new"
    a = _event(gen_id, origin, 1, "A")
    b = _with_event_id(_event(gen_id, origin, 2, "B reaproveita o id de A"), a.event_id)
    with pytest.raises(SyncCausalError, match="EQUIVOCATION_DETECTED"):
        SyncInboxService(db_session).ingest_batch(_make_batch(gen_id, origin, [a, b]))

    db_session.expire_all()
    assert _state(db_session, gen_id, origin).status == SyncOriginStreamStatus.SUSPENDED.value
    total = db_session.execute(
        select(func.count()).select_from(SyncInboxEventModel).where(SyncInboxEventModel.origin_device_id == origin)
    ).scalar_one()
    assert total == 0
