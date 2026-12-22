# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 214 — correções da revisão automática do PR #18 (Inc 213), 18/12/2026.

1. Tipo proibido na sincronização é recusado em qualquer operação, antes da lógica causal: a
   alteração de um registro que nunca chega aqui não fica mais aguardando nem trava a estação.
2. A espera por atualização fica gravada na pendência: logo depois de atualizar, antes de
   "Tentar aplicar de novo", ela continua sem poder ser descartada.
3. "Descartar todas de uma vez" deixa de fora a que espera atualização, em vez de parar no meio.
4. O aviso de "Tentar aplicar de novo" conta recusas, conflitos e tentativa adiada.
"""

from decimal import Decimal
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QMessageBox
from sqlalchemy import select

from coopera.application.session_context import SessionContext
from coopera.application.sync.reconciliation_service import (
    AWAITING_STATION_UPDATE,
    FORBIDDEN_ENTITY_TYPE,
    ReconciliationSummary,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import AuditLogModel, SyncInboxEventModel
from coopera.presentation.views.sync_view import retry_result_text
from tests.integration.test_discard_waiting_on_refused import _pending, _service, _view
from tests.integration.test_inc204_sale_payments import _cash
from tests.integration.test_inc213_pr16_review import (
    _payment_held_by_old_station,
    _receive_on_old_station,
)
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)

SALE_ID = "a1b2c3d4-0000-4000-8000-000000000000"


def _inbox(spoke, event_id: str) -> SyncInboxEventModel:
    spoke.expire_all()
    return spoke.scalars(select(SyncInboxEventModel).where(SyncInboxEventModel.event_id == event_id)).one()


def test_forbidden_update_without_local_record_is_refused_and_does_not_hold_the_station(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    _payment_held_by_old_station(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        held = _receive_on_old_station(st, tmp_path, monkeypatch)
        spoke = st["spoke_session"]
        # Alteração de um operador que esta estação nunca recebeu (nem vai receber).
        held.entity_type, held.operation = "User", "UPDATE"
        held.base_version, held.new_version, held.base_state_hash = 1, 2, "0" * 64
        spoke.commit()
        summaries = st["spoke_sync"].retry_pending_events()
        row = _inbox(spoke, held.event_id)
        assert (row.status, row.rejection_code) == ("REJECTED", FORBIDDEN_ENTITY_TYPE)
        assert "não é sincronizado entre estações: User" in row.rejection_reason
        assert sum(s.rejected_count for s in summaries) == 1
        assert _cash(spoke) == [Decimal("300.00")]  # o que vinha depois entrou
        assert st["spoke_sync"].list_pending_dependency_events() == []
        audit = spoke.scalars(select(AuditLogModel).where(AuditLogModel.entity_id == held.event_id)).all()
        assert any("sync_remote_rejected_forbidden" in (a.details_json or "") for a in audit)


def test_updated_station_still_protects_the_pending_until_it_is_reapplied(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    _payment_held_by_old_station(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        held = _receive_on_old_station(st, tmp_path, monkeypatch)  # já com o mapa completo: "atualizada"
        spoke = st["spoke_session"]
        assert _inbox(spoke, held.event_id).rejection_code == AWAITING_STATION_UPDATE
        (pend,) = st["spoke_sync"].list_pending_dependency_events()
        assert pend.needs_update is True
        with pytest.raises(ValidationError, match="não pode ser descartado"):
            st["spoke_sync"].reject_pending_dependency_event(pend.event_id, reason="Já atualizei")

        st["spoke_sync"].retry_pending_events()
        row = _inbox(spoke, held.event_id)
        assert (row.status, row.rejection_code, row.rejection_reason) == ("APPLIED", None, None)
        assert _cash(spoke) == [Decimal("300.00")]


def test_discard_all_leaves_out_the_pending_that_waits_for_the_update(db_session, monkeypatch):
    service = _service(db_session)
    protected = _pending(event_id="evento-novo", entity_type="SalePaymentV2", needs_update=True)
    normal = _pending(event_id="evento-item", sequence=5)
    listings = iter([[protected, normal], [protected]])
    monkeypatch.setattr(service, "list_pending_dependency_events", lambda: next(listings))
    service.reject_pending_dependency_event = Mock(return_value=ReconciliationSummary("o", 0, 0, 4))
    with SessionContext.scope_user(_make_user(UserRole.ADMINISTRADOR, "admin.sede")):
        discarded = service.reject_pending_waiting_on(SALE_ID, reason="Venda recusada e relançada")
        assert [d.event_id for d in discarded] == ["evento-item"]
        service.reject_pending_dependency_event.assert_called_once_with("evento-item", reason="Venda recusada e relançada")

        monkeypatch.setattr(service, "list_pending_dependency_events", lambda: [protected])
        with pytest.raises(ValidationError, match="Nada foi descartado"):
            service.reject_pending_waiting_on(SALE_ID, reason="Venda recusada e relançada")


def test_retry_message_reports_refusals_conflicts_and_deferral(monkeypatch):
    summaries = [
        ReconciliationSummary("a", 2, 1, 7, rejected_count=1),
        ReconciliationSummary("", 0, 0, 0, resumed=False, resume_deferred_reason="Banco SQLite ocupado."),
    ]
    assert retry_result_text(summaries, 3) == (
        "2 alterações aplicadas.\n"
        "1 alteração recusada por dado inválido ou por não ser sincronizada entre estações. "
        "Ela fica registrada na trilha de auditoria.\n"
        "1 conflito aberto: veja a lista de conflitos para decidir.\n"
        "Tentativa adiada: Banco SQLite ocupado.\n"
        "3 alterações continuam aguardando na caixa de entrada."
    )

    view, service = _view(_pending())
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kw: shown.append((args[1], args[2])))
    service.retry_pending_events.return_value = summaries
    assert view.retry_pending() == 2
    assert shown[0][0] == "Pendências (Tentativa Adiada)"
    assert "Tentativa adiada: Banco SQLite ocupado." in shown[0][1]
    view.close()


def test_forbidden_record_that_ends_the_package_still_moves_the_station_forward(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    _payment_held_by_old_station(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        held = _receive_on_old_station(st, tmp_path, monkeypatch)
        spoke = st["spoke_session"]
        last = spoke.scalars(
            select(SyncInboxEventModel).where(SyncInboxEventModel.origin_device_id == held.origin_device_id)
            .order_by(SyncInboxEventModel.sequence.desc())
        ).first()
        last.entity_type = "AuditLog"  # o último do pacote é um registro que nunca se sincroniza
        spoke.commit()
        summaries = st["spoke_sync"].retry_pending_events()
        (origin,) = [s for s in summaries if s.origin_device_id == held.origin_device_id]
        assert origin.last_applied_contiguous_sequence == last.sequence
        assert _inbox(spoke, last.event_id).status == "REJECTED"
