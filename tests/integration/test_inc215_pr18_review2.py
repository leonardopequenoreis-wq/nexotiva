# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 215 — segunda revisão automática do PR #18 (Inc 214), 19/12/2026.

1. "Tentar aplicar de novo" explica as pendências de estação suspensa ou retirada, que ela não
   alcança, em vez de calar.
2. O botão "Tentar aplicar de novo" desliga quando a tela é limpa (acesso restrito, falha).
3. Se a reaplicação falhar no meio, a tela é atualizada e diz que o que entrou continua aplicado.
4. A contagem final é a da caixa de entrada inteira, ou diz que não pôde ser conferida.
Pendências gravadas pela versão do Inc 211, sem a marca de espera, ficam como DECISÃO PENDENTE.
"""


from PySide6.QtWidgets import QMessageBox
from sqlalchemy import select

from coopera.application.sync import reconciliation_service
from coopera.application.sync.management_service import SyncOverviewDTO
from coopera.application.sync.reconciliation_service import (
    SUSPENDED_ORIGIN_DEFERRED,
    ReconciliationSummary,
)
from coopera.infrastructure.database.models import SyncOriginStateModel
from coopera.presentation.views.sync_view import retry_result_text
from tests.integration.test_discard_waiting_on_refused import _pending, _view
from tests.integration.test_inc204_sale_payments import _cash
from tests.integration.test_inc213_pr16_review import (
    _payment_held_by_old_station,
    _receive_on_old_station,
)
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _as_device,
    two_stations,  # noqa: F401
)


def test_retry_explains_pending_of_a_suspended_station_without_applying_it(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    _payment_held_by_old_station(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        held = _receive_on_old_station(st, tmp_path, monkeypatch)
        spoke = st["spoke_session"]
        origin = spoke.scalars(
            select(SyncOriginStateModel).where(SyncOriginStateModel.origin_device_id == held.origin_device_id)
        ).one()
        origin.status = "SUSPENDED"
        spoke.commit()
        summaries = st["spoke_sync"].retry_pending_events()
        assert [(s.origin_device_id, s.resumed, s.resume_deferred_reason) for s in summaries] == [
            (held.origin_device_id, False, SUSPENDED_ORIGIN_DEFERRED)
        ]
        assert len(st["spoke_sync"].list_pending_dependency_events()) == 1
        assert _cash(spoke) == []  # nada foi aplicado
    assert "Tentativa adiada: Há alterações de uma estação suspensa" in retry_result_text(summaries, 2)


def test_active_station_still_waiting_for_update_is_not_called_suspended(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    _payment_held_by_old_station(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive_on_old_station(st, tmp_path, monkeypatch)
        full_map = reconciliation_service.ENTITY_MODEL_MAP
        monkeypatch.setattr(
            reconciliation_service, "ENTITY_MODEL_MAP", {k: v for k, v in full_map.items() if k != "SalePayment"}
        )
        summaries = st["spoke_sync"].retry_pending_events()  # ainda sem atualizar: a estação está ativa
        assert all(s.resume_deferred_reason != SUSPENDED_ORIGIN_DEFERRED for s in summaries)
        assert len(st["spoke_sync"].list_pending_dependency_events()) == 1


def test_retry_button_turns_off_when_the_screen_is_cleared():
    view, _ = _view(_pending())
    view.table_pending.clearSelection()  # sem linha marcada, limpar a tela não muda a seleção
    assert view.btn_retry_pending.isEnabled()
    view._clear_for_restricted_access("Sem permissão.")
    assert not view.btn_retry_pending.isEnabled()
    view.close()


def test_retry_failure_refreshes_the_screen_and_says_what_entered_stays(monkeypatch):
    view, service = _view(_pending())
    service.retry_pending_events.side_effect = RuntimeError("origem 2 falhou")
    service.list_pending_dependency_events.return_value = []  # a origem 1 entrou antes da falha
    errors: list[str] = []
    monkeypatch.setattr(view, "_show_operation_error", lambda title, exc, text: errors.append(text))
    assert view.retry_pending() == 0
    assert view.table_pending.rowCount() == 0
    assert errors and errors[0].endswith("As alterações que já entraram continuam aplicadas.")
    view.close()


def test_retry_count_is_the_whole_inbox_or_says_it_could_not_be_checked(monkeypatch):
    view, service = _view(_pending())
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kw: shown.append(args[2]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kw: None)
    service.retry_pending_events.return_value = [ReconciliationSummary("o", 0, 0, 3)]
    # Uma pendência e três eventos parados atrás dela: todos esperam.
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 4)
    view.retry_pending()
    assert shown[-1].endswith("4 alterações continuam aguardando na caixa de entrada.")

    service.get_overview.side_effect = RuntimeError("banco indisponível")
    view.retry_pending()
    assert shown[-1].endswith("Não foi possível conferir quantas alterações continuam aguardando.")
    view.close()
    assert retry_result_text([ReconciliationSummary("o", 1, 0, 1)], None) == (
        "1 alteração aplicada.\nNão foi possível conferir quantas alterações continuam aguardando."
    )
