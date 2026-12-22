# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Por que uma alteração recebida espera, em linguagem simples (incremento 69, 6/12/2026).

Depois da decisão "Recusar fora do padrão" (incremento 68), um lançamento recusado deixa o que depende
dele à espera e segura o que a mesma estação mandou depois. A tela de sincronização passa a dizer, para
cada pendência, qual registro recusado ela espera, por quê, o que fazer e quantas alterações seguintes
ficam guardadas sem aplicar. Bases sintéticas (fixture ``db_session``) e serviço simulado na tela.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QInputDialog
from sqlalchemy import select

from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.management_service import (
    SyncManagementService,
    SyncOverviewDTO,
    SyncPeerSummaryDTO,
    SyncPendingEventDTO,
)
from coopera.application.sync.reconciliation_service import SyncReconciliationService
from coopera.config import config
from coopera.infrastructure.database.models import SyncInboxEventModel
from coopera.presentation.views.sync_view import SyncView
from tests.integration.sync_wire import wire_complete
from tests.integration.test_sync_three_stations import _event, _ingest

ORIGIN = "estacao-barracao-ensaio"
BELEM_NIGHT = "2026-12-05T23:00:00-03:00"


def _received(db_session, *, sale_date: str, sale_arrives: bool = True) -> dict:
    """Comprador, produto, venda, item e duas pessoas cooperadas lançadas depois, todos do Barracão."""
    generation = SyncActivationService(db_session).execute_initial_hub_activation(config.sync.device_id)
    ids = {name: str(uuid.uuid4()) for name in ("buyer", "product", "sale", "item", "member", "member2")}
    now = datetime.now(UTC)
    raws = [
        ("Buyer", {"id": ids["buyer"], "name": "Mercado do Barracão", "buyer_type": "MERCADO"}),
        ("Product", {"id": ids["product"], "name": "Açaí do Barracão", "default_unit": "kg"}),
        ("Sale", {"id": ids["sale"], "buyer_id": ids["buyer"], "sale_date": sale_date,
                  "status": "CONFIRMED", "payment_status": "PENDING", "total_amount": "9.00"}),
        ("SaleItem", {"id": ids["item"], "sale_id": ids["sale"], "product_id": ids["product"],
                      "quantity": "2.000", "unit": "kg", "unit_price": "4.50", "subtotal": "9.00"}),
        ("Member", {"id": ids["member"], "name": "Cooperada lançada depois", "is_active": True}),
        ("Member", {"id": ids["member2"], "name": "Cooperado lançado depois", "is_active": True}),
    ]
    if not sale_arrives:
        raws = [r for r in raws if r[0] != "Sale"]
    events = []
    for sequence, (entity_type, raw) in enumerate(raws, start=1):
        full = wire_complete(entity_type, {**raw, "created_at": now, "updated_at": now, "version": 1})
        if entity_type == "Sale":
            full["sale_date"] = sale_date  # o que a estação de origem escreveu, sem passar pela gravação
        events.append(_event(gen_id=generation, origin=ORIGIN, sequence=sequence, entity_type=entity_type,
                             raw=full))
    _ingest(db_session, generation, ORIGIN, events)
    SyncReconciliationService(db_session).reconcile_origin_stream(ORIGIN)
    states = dict(db_session.execute(select(SyncInboxEventModel.entity_type, SyncInboxEventModel.status)).all())
    expected = {"Buyer": "APPLIED", "Product": "APPLIED", "SaleItem": "PENDING_DEPENDENCY", "Member": "RECEIVED",
                **({"Sale": "REJECTED" if sale_date == BELEM_NIGHT else "APPLIED"} if sale_arrives else {})}
    assert states == expected, db_session.execute(select(
        SyncInboxEventModel.entity_type, SyncInboxEventModel.rejection_reason)).all()
    return ids


def test_pending_item_names_the_refused_sale_and_what_it_holds(db_session):
    ids = _received(db_session, sale_date=BELEM_NIGHT)
    pending = SyncManagementService(db_session, FakeSecureChannelKeyStore()).list_pending_dependency_events()

    assert [(p.entity_type, p.entity_id) for p in pending] == [("SaleItem", ids["item"])]
    item = pending[0]
    assert (item.waiting_on_entity_type, item.waiting_on_entity_id) == ("Sale", ids["sale"])
    assert item.waiting_on_rejection_code == "NON_CANONICAL_PAYLOAD", item.waiting_on_rejection_reason
    assert "sale_date" in item.waiting_on_rejection_reason and BELEM_NIGHT in item.waiting_on_rejection_reason
    assert item.blocked_after_count == 2  # as duas pessoas lançadas depois


def test_pending_item_whose_parent_never_arrived_says_nothing_was_refused(db_session):
    ids = _received(db_session, sale_date="2026-12-05T00:00:00Z", sale_arrives=False)
    pending = SyncManagementService(db_session, FakeSecureChannelKeyStore()).list_pending_dependency_events()

    assert [(p.entity_type, p.entity_id) for p in pending] == [("SaleItem", ids["item"])]
    item = pending[0]
    assert item.waiting_on_entity_type is None and item.waiting_on_entity_id is None
    assert item.waiting_on_rejection_code is None and item.waiting_on_rejection_reason is None
    assert item.blocked_after_count == 2


# --- Texto na tela -----------------------------------------------------------------------------------

def _pending(**overrides) -> SyncPendingEventDTO:
    fields = {
        "event_id": "evento-item", "origin_device_id": ORIGIN, "sequence": 4, "entity_type": "SaleItem",
        "entity_id": "item-0001", "operation": "CREATE", "received_at_utc": datetime(2026, 12, 6, tzinfo=UTC),
        "waiting_on_entity_type": "Sale", "waiting_on_entity_id": "a1b2c3d4-0000-4000-8000-000000000000",
        "waiting_on_rejection_code": "NON_CANONICAL_PAYLOAD",
        "waiting_on_rejection_reason": "Lançamento de 'Sale' fora da forma padrão do Nexotiva (sale_date: "
                                       f"enviado '{BELEM_NIGHT}', ficaria '2026-12-05T00:00:00Z').",
        "blocked_after_count": 1,
    }
    return SyncPendingEventDTO(**{**fields, **overrides})


NAMES = {ORIGIN: "Barracão"}


def test_explanation_for_a_refused_sale_says_why_and_what_to_do():
    text = SyncView.explain_pending(_pending(), NAMES)
    assert "Venda" in text and "a1b2c3d4" in text and "Barracão" in text and ORIGIN not in text
    assert "recusad" in text and "formato diferente" in text and "nada" in text.lower()
    assert "relance" in text.lower() and "descarta" in text.lower() and "motivo" in text
    assert "1 alteração seguinte" in text
    assert "Detalhe técnico" in text and BELEM_NIGHT in text


def test_explanation_gives_the_relaunch_guide_in_order():
    """Incremento 72: roteiro ensaiado em test_relaunch_refused_sale_multiprocess."""
    text = SyncView.explain_pending(_pending(), NAMES)
    steps = ["Como resolver:", "1. Em «Barracão»: cancele esse registro e relance-o inteiro",
             "2. Troque os pacotes", "3. Aqui: selecione esta pendência e use “Descartar Pendência Irrecuperável…”"]
    positions = [text.find(step) for step in steps]
    assert -1 not in positions and positions == sorted(positions), (positions, text)
    assert "Não relance sem cancelar o antigo" in text and "contado duas vezes" in text
    assert "Com um só motivo" in text and "(o item e o cancelamento)" in text  # incremento 75
    assert "Detalhe técnico" in text.split("\n")[-1]  # o detalhe continua por último


def test_cancellation_of_a_refused_record_says_it_can_be_discarded():
    sale_id = "a1b2c3d4-0000-4000-8000-000000000000"
    text = SyncView.explain_pending(_pending(entity_type="Sale", entity_id=sale_id, operation="UPDATE",
                                             waiting_on_entity_id=sale_id), NAMES)
    assert text.startswith("É uma alteração (por exemplo, o cancelamento) de um registro de Venda (a1b2c3d4)")
    assert "nunca foi gravado nesta estação" in text and "Como resolver:" in text
    created = SyncView.explain_pending(_pending(operation="CREATE"), NAMES)
    assert created.startswith("Espera um registro de Venda (a1b2c3d4)")


def test_explanation_for_other_refusals_and_for_a_missing_record():
    invalid = SyncView.explain_pending(_pending(waiting_on_rejection_code="DOMAIN_INVARIANT_VIOLATION",
                                                waiting_on_rejection_reason="Valor negativo."), NAMES)
    assert "dado inválido" in invalid and "formato diferente" not in invalid

    missing = SyncView.explain_pending(_pending(
        waiting_on_entity_type=None, waiting_on_entity_id=None, waiting_on_rejection_code=None,
        waiting_on_rejection_reason=None, blocked_after_count=0), NAMES)
    assert "ainda não chegou" in missing and "recusad" not in missing
    assert "alteração seguinte" not in missing and "Detalhe técnico" not in missing


@pytest.mark.parametrize(("count", "expected"), [
    (0, None),
    (1, "Enquanto isso, 1 alteração seguinte de «Barracão» fica guardada sem ser aplicada."),
    (2, "Enquanto isso, 2 alterações seguintes de «Barracão» ficam guardadas sem ser aplicadas."),
    (3, "Enquanto isso, 3 alterações seguintes de «Barracão» ficam guardadas sem ser aplicadas."),
])
def test_blocked_count_wording(count, expected):
    """Incremento 73: a frase concorda com o número; nada de "(s)" para o produtor ler."""
    text = SyncView.explain_pending(_pending(blocked_after_count=count), NAMES)
    if expected is None:
        assert "seguinte" not in text
    else:
        assert expected in text.split("\n"), text
    assert "(s)" not in text


def test_sync_view_shows_reason_column_and_explains_selected_pending(monkeypatch):
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 1)
    service.list_peers.return_value = [SyncPeerSummaryDTO(
        ORIGIN, "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True,
    )]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = [_pending()]
    view = SyncView(service)
    view.refresh()

    headers = [view.table_pending.horizontalHeaderItem(c).text() for c in range(view.table_pending.columnCount())]
    assert headers[-1] == "Por que espera"
    assert view.table_pending.item(0, len(headers) - 1).text() == "Venda recusada (formato diferente)"
    assert view.table_pending.item(0, 1).text() == "Barracão"  # nome cadastrado, não o identificador

    assert "Selecione" in view.lbl_pending_explanation.text()
    view.table_pending.selectRow(0)
    app.processEvents()
    assert view.lbl_pending_explanation.text() == SyncView.explain_pending(_pending(), NAMES)

    prompts = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kw: (prompts.append(args[2]), ("", False))[1])
    view._on_reject_selected_pending()
    assert prompts and "formato diferente" in prompts[0] and "Barracão" in prompts[0]
    view.close()


@pytest.mark.parametrize("width", [980, 1456])
def test_reason_column_is_never_cut(width):
    """Incremento 70: no exe14 a coluna aparecia "Venda recusada (formato …" mesmo maximizada, porque quem
    esticava era a do ID. Agora "Por que espera" cabe inteira e recebe a sobra; o ID mostra o resto na dica."""
    app = QApplication.instance() or QApplication([])
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 1)
    service.list_peers.return_value = [SyncPeerSummaryDTO(
        ORIGIN, "Barracão", "REGISTERED", "PAIRED", 0, 0, has_active_pairing=True,
    )]
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = [
        _pending(), _pending(waiting_on_entity_type="ProductionRecord", waiting_on_rejection_code="X")]
    view = SyncView(service)
    view.resize(width, 900)
    view.show()
    view.refresh()
    app.processEvents()

    table = view.table_pending
    reason_col = table.columnCount() - 1
    longest = max(table.fontMetrics().horizontalAdvance(table.item(r, reason_col).text())
                  for r in range(table.rowCount()))
    assert table.columnWidth(reason_col) >= longest + 12, (table.columnWidth(reason_col), longest)
    assert table.item(1, reason_col).text() == "Registro de produção recusado (dado inválido)"
    id_item = table.item(0, 4)
    assert id_item.toolTip() == id_item.text()  # o ID pode encolher: o texto inteiro fica na dica
    view.close()
