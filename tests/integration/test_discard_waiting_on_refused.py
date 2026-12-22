# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Descartar de uma vez o que espera um registro recusado (incremento 75, 6/12/2026).

Decisão do responsável pelo produto ("Descartar todas de uma vez"), que resolve a DECISÃO PENDENTE do
incremento 68: continua manual — o administrador lê a explicação e informa o motivo —, mas um só pedido
descarta todas as pendências que esperam aquele registro recusado, inclusive as que só aparecem quando o
recebimento retoma (o segundo item, o cancelamento). Cada descarte fica na auditoria. Nada que espere
outro registro, ou um registro que ainda não chegou, é tocado.

Bases sintéticas (fixture ``db_session``) e serviço simulado na tela.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
from sqlalchemy import select

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import (
    PendingDiscardDTO,
    SyncManagementService,
    SyncOverviewDTO,
    SyncPeerSummaryDTO,
    SyncPendingEventDTO,
)
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.database.models import AuditLogModel, SyncInboxEventModel
from coopera.presentation.views.sync_view import SyncView
from tests.integration.sync_wire import wire_complete
from tests.integration.test_sync_three_stations import _event, _ingest

ORIGIN = "estacao-barracao-lote"
BELEM_NIGHT = "2026-12-05T23:00:00-03:00"
GOOD_DAY = "2026-12-05T00:00:00Z"
REASON = "Venda recusada; cancelada e relançada no Barracão"


def _stream(db_session, plan: list[tuple[str, str, dict]]) -> dict[str, str]:
    """Recebe e reconcilia uma sequência do Barracão. ``plan``: (rótulo, entidade, campos)."""
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    now = datetime.now(UTC)
    events, labels = [], {}
    for sequence, (label, entity_type, raw) in enumerate(plan, start=1):
        full = wire_complete(entity_type, {**raw, "created_at": now, "updated_at": now, "version": 1})
        if entity_type == "Sale":
            full["sale_date"] = raw["sale_date"]  # como a estação de origem escreveu
        events.append(_event(gen_id=generation, origin=ORIGIN, sequence=sequence, entity_type=entity_type,
                             raw=full))
        labels[events[-1].event_id] = label
    _ingest(db_session, generation, ORIGIN, events)
    SyncReconciliationService(db_session).reconcile_origin_stream(ORIGIN)
    return labels


def _states(db_session, labels: dict[str, str]) -> dict[str, str]:
    rows = db_session.execute(select(SyncInboxEventModel.event_id, SyncInboxEventModel.status)).all()
    return {labels[event_id]: status for event_id, status in rows}


def _ids() -> dict[str, str]:
    return {name: str(uuid.uuid4()) for name in ("buyer", "product", "sale_a", "sale_b", "a1", "a2", "b1", "m")}


def _base(ids: dict[str, str]) -> list[tuple[str, str, dict]]:
    return [
        ("comprador", "Buyer", {"id": ids["buyer"], "name": "Mercado do Barracão", "buyer_type": "MERCADO"}),
        ("produto", "Product", {"id": ids["product"], "name": "Açaí do Barracão", "default_unit": "kg"}),
    ]


def _sale(ids, key: str, day: str) -> tuple[str, str, dict]:
    return (key, "Sale", {"id": ids[key], "buyer_id": ids["buyer"], "sale_date": day, "status": "CONFIRMED",
                          "payment_status": "PENDING", "total_amount": "9.00"})


def _item(ids, key: str, sale_key: str) -> tuple[str, str, dict]:
    return (key, "SaleItem", {"id": ids[key], "sale_id": ids[sale_key], "product_id": ids["product"],
                              "quantity": "1.000", "unit": "kg", "unit_price": "4.50", "subtotal": "4.50"})


def _member(ids) -> tuple[str, str, dict]:
    return ("pessoa", "Member", {"id": ids["m"], "name": "Cooperada lançada depois", "is_active": True})


def _service(db_session) -> SyncManagementService:
    return SyncManagementService(db_session, FakeSecureChannelKeyStore())


def test_one_request_discards_every_pending_that_waits_on_the_refused_sale(db_session):
    ids = _ids()
    labels = _stream(db_session, [*_base(ids), _sale(ids, "sale_a", BELEM_NIGHT), _item(ids, "a1", "sale_a"),
                                  _item(ids, "a2", "sale_a"), _member(ids)])
    assert _states(db_session, labels) == {"comprador": "APPLIED", "produto": "APPLIED", "sale_a": "REJECTED",
                                           "a1": "PENDING_DEPENDENCY", "a2": "RECEIVED", "pessoa": "RECEIVED"}

    discarded = _service(db_session).reject_pending_waiting_on(ids["sale_a"], reason=REASON)

    # o segundo item só fica pendente depois que o primeiro sai: o pedido segue até não sobrar nenhum
    assert [(d.entity_type, d.entity_id) for d in discarded] == [("SaleItem", ids["a1"]), ("SaleItem", ids["a2"])]
    assert all(isinstance(d, PendingDiscardDTO) for d in discarded) and discarded[-1].resumed
    assert _states(db_session, labels) == {"comprador": "APPLIED", "produto": "APPLIED", "sale_a": "REJECTED",
                                           "a1": "REJECTED", "a2": "REJECTED", "pessoa": "APPLIED"}
    rows = db_session.execute(select(SyncInboxEventModel).where(
        SyncInboxEventModel.entity_id.in_([ids["a1"], ids["a2"]]))).scalars().all()
    assert {(r.rejection_code, r.rejection_reason) for r in rows} == {("DEPENDENCY_UNRESOLVABLE", REASON)}
    details = [json.loads(log.details_json or "{}") for log in db_session.execute(select(AuditLogModel)).scalars()]
    audits = [d for d in details if d.get("source") == "sync_pending_dependency_explicit_reject"]
    assert sorted(a["event_id"] for a in audits) == sorted(d.event_id for d in discarded)
    assert all(a["rejection_reason"] == REASON for a in audits)  # um registro de auditoria por descarte


def test_pending_that_waits_on_another_refused_record_is_left_alone(db_session):
    ids = _ids()
    labels = _stream(db_session, [*_base(ids), _sale(ids, "sale_a", BELEM_NIGHT), _sale(ids, "sale_b", BELEM_NIGHT),
                                  _item(ids, "a1", "sale_a"), _item(ids, "b1", "sale_b"),
                                  _item(ids, "a2", "sale_a"), _member(ids)])

    discarded = _service(db_session).reject_pending_waiting_on(ids["sale_a"], reason=REASON)

    assert [d.entity_id for d in discarded] == [ids["a1"]]
    states = _states(db_session, labels)
    assert states["b1"] == "PENDING_DEPENDENCY"  # espera a venda B: decisão à parte
    assert states["a2"] == "RECEIVED" and states["pessoa"] == "RECEIVED"  # atrás do item da venda B
    pending = _service(db_session).list_pending_dependency_events()
    assert [(p.entity_id, p.waiting_on_entity_id) for p in pending] == [(ids["b1"], ids["sale_b"])]


def test_nothing_is_discarded_when_the_awaited_record_never_arrived(db_session):
    ids = _ids()
    labels = _stream(db_session, [*_base(ids), _item(ids, "a1", "sale_a"), _member(ids)])
    before = _states(db_session, labels)
    assert before["a1"] == "PENDING_DEPENDENCY"

    with pytest.raises(ValidationError, match="Nenhuma pendência espera um registro recusado"):
        _service(db_session).reject_pending_waiting_on(ids["sale_a"], reason=REASON)
    assert _states(db_session, labels) == before


def test_reason_is_required_and_nothing_changes_without_it(db_session):
    ids = _ids()
    labels = _stream(db_session, [*_base(ids), _sale(ids, "sale_a", BELEM_NIGHT), _item(ids, "a1", "sale_a")])
    before = _states(db_session, labels)

    with pytest.raises(ValidationError, match="Motivo"):
        _service(db_session).reject_pending_waiting_on(ids["sale_a"], reason="   ")
    assert _states(db_session, labels) == before


def test_accepted_sale_has_no_pending_to_discard(db_session):
    ids = _ids()
    labels = _stream(db_session, [*_base(ids), _sale(ids, "sale_a", GOOD_DAY), _item(ids, "a1", "sale_a")])
    assert _states(db_session, labels)["a1"] == "APPLIED"
    with pytest.raises(ValidationError):
        _service(db_session).reject_pending_waiting_on(ids["sale_a"], reason=REASON)


# --- Tela -----------------------------------------------------------------------------------------------

SALE_ID = "a1b2c3d4-0000-4000-8000-000000000000"


def _pending(**overrides) -> SyncPendingEventDTO:
    fields = {
        "event_id": "evento-item", "origin_device_id": ORIGIN, "sequence": 4, "entity_type": "SaleItem",
        "entity_id": "item-0001", "operation": "CREATE", "received_at_utc": datetime(2026, 12, 6, tzinfo=UTC),
        "waiting_on_entity_type": "Sale", "waiting_on_entity_id": SALE_ID,
        "waiting_on_rejection_code": "NON_CANONICAL_PAYLOAD", "waiting_on_rejection_reason": "fora do padrão",
        "blocked_after_count": 1,
    }
    return SyncPendingEventDTO(**{**fields, **overrides})


def _view(pending: SyncPendingEventDTO) -> tuple[SyncView, Mock]:
    QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 1)
    service.list_peers.return_value = [SyncPeerSummaryDTO(
        ORIGIN, "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True)]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = [pending]
    service.reject_pending_waiting_on.return_value = [
        PendingDiscardDTO("evento-item", ORIGIN, 4, "SaleItem", "item-0001", "CREATE", True),
        PendingDiscardDTO("evento-cancel", ORIGIN, 6, "Sale", SALE_ID, "UPDATE", True),
    ]
    view = SyncView(service)
    view.refresh()
    view.table_pending.selectRow(0)
    QApplication.processEvents()
    return view, service


def _answer(monkeypatch, reason: str) -> list[str]:
    asked: list[str] = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kw: (asked.append(args[2]), (reason, True))[1])
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kw: (
        asked.append(args[2]), QMessageBox.StandardButton.Yes)[1])
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kw: asked.append(args[2]))
    return asked


def test_discard_button_sends_one_request_for_everything_that_waits_on_the_refused_sale(monkeypatch):
    view, service = _view(_pending())
    asked = _answer(monkeypatch, f"  {REASON}  ")

    view._on_reject_selected_pending()

    service.reject_pending_waiting_on.assert_called_once_with(SALE_ID, reason=REASON)
    service.reject_pending_dependency_event.assert_not_called()
    confirm = asked[1]
    assert "todas as pendências que esperam" in confirm and "Venda (a1b2c3d4)" in confirm and REASON in confirm
    assert "auditoria" in confirm
    done = asked[-1]
    assert done.startswith("2 pendências descartadas") and "Item de venda" in done and "Venda" in done
    view.close()


def test_pending_whose_record_never_arrived_is_still_discarded_alone(monkeypatch):
    view, service = _view(_pending(waiting_on_entity_type=None, waiting_on_entity_id=None,
                                   waiting_on_rejection_code=None, waiting_on_rejection_reason=None))
    _answer(monkeypatch, REASON)

    view._on_reject_selected_pending()

    service.reject_pending_dependency_event.assert_called_once_with("evento-item", reason=REASON)
    service.reject_pending_waiting_on.assert_not_called()
    view.close()


def test_guide_step_three_says_one_reason_discards_them_all():
    text = SyncView.explain_pending(_pending(), {ORIGIN: "Barracão"})
    assert ("3. Aqui: selecione esta pendência e use “Descartar Pendência Irrecuperável…”. Com um só motivo, "
            "o sistema descarta juntas todas as pendências que esperam esse registro (o item e o "
            "cancelamento), e cada uma fica registrada na auditoria.") in text.split("\n")
