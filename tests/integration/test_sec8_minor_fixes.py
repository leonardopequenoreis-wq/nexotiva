# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Correções menores da Seção 8 (incremento 95): textos de esquema em device.py, detalhe técnico e E1.

1. Recusas de esquema de sincronização danificado e falha ao inspecionar o banco em ``utils/device.py``
   passam a usar texto claro em pt-BR (mesmo padrão da B11), sem nomes internos no corpo, e lançam
   ``SyncDeviceIdentityError`` (subclasse de ``SyncCausalError``).
2. A explicação de pendência em ``SyncView.explain_pending`` deixa de expor nomes internos como
   ``'Sale'`` e ``sale_date`` na linha final.
3. Os cartões (``StatCard``) na mesma linha em Painel, Custos e Indicadores mantêm altura uniforme
   em ``980x620`` e ``1456x900`` (E1).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest
from PySide6.QtWidgets import QApplication

from coopera.application.sync.management_service import SyncPendingEventDTO
from coopera.application.sync.refusal_messages import looks_technical
from coopera.domain.exceptions import SyncCausalError, SyncDeviceIdentityError
from coopera.presentation.main_window import MainWindow
from coopera.presentation.styles.fonts import load_nexotiva_fonts
from coopera.presentation.styles.theme import get_application_stylesheet
from coopera.presentation.views.sync_view import SyncView
from coopera.utils.device import get_or_create_device_id

ORIGIN = "11111111-1111-4111-8111-111111111111"
BELEM_NIGHT = "2026-12-05T23:00:00-03:00"


def _assert_plain_identity_error(message: str) -> None:
    body, sep, support = message.partition("\n\nCódigo para o suporte:")
    assert sep, f"Falta seção de código para o suporte: {message!r}"
    assert "Nada foi alterado." in body
    assert "O que fazer:" in body
    assert "sync_generations" not in body and "sync_pairings" not in body and "revisão=" not in body
    assert not looks_technical(body), body
    assert support.strip() == "DEVICE_ID_RECOVERY_REQUIRED"


def test_device_schema_incomplete_uses_plain_pt_br_and_identity_error(tmp_path, monkeypatch):
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    db_path = tmp_path / "incompleto.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE sync_generations (id TEXT PRIMARY KEY);")
    conn.commit()
    conn.close()

    with pytest.raises(SyncDeviceIdentityError) as refused:
        get_or_create_device_id(data_dir=data_dir, db_path=db_path)
    assert isinstance(refused.value, SyncCausalError)
    _assert_plain_identity_error(str(refused.value))


def test_device_db_inspection_failure_uses_plain_pt_br_and_identity_error(tmp_path, monkeypatch):
    monkeypatch.delenv("COOPERA_DEVICE_ID", raising=False)
    data_dir = tmp_path / "dados"
    data_dir.mkdir()
    corrupt_db = tmp_path / "corrompido.db"
    corrupt_db.write_bytes(b"ISTO NAO E UM ARQUIVO SQLITE VALIDO")

    with pytest.raises(SyncDeviceIdentityError) as refused:
        get_or_create_device_id(data_dir=data_dir, db_path=corrupt_db)
    assert isinstance(refused.value, SyncCausalError)
    _assert_plain_identity_error(str(refused.value))


def test_pending_explanation_hides_internal_field_and_entity_names():
    pend = SyncPendingEventDTO(
        event_id="evento-item",
        origin_device_id=ORIGIN,
        sequence=4,
        entity_type="SaleItem",
        entity_id="item-0001",
        operation="CREATE",
        received_at_utc=datetime(2026, 12, 6, tzinfo=UTC),
        waiting_on_entity_type="Sale",
        waiting_on_entity_id="a1b2c3d4-0000-4000-8000-000000000000",
        waiting_on_rejection_code="NON_CANONICAL_PAYLOAD",
        waiting_on_rejection_reason=(
            f"Lançamento de 'Sale' fora da forma padrão do Nexotiva "
            f"(sale_date: enviado '{BELEM_NIGHT}', ficaria '2026-12-05T00:00:00Z')."
        ),
        blocked_after_count=1,
    )
    text = SyncView.explain_pending(pend, {ORIGIN: "Barracão"})
    assert "'Sale'" not in text and "sale_date" not in text, text
    assert BELEM_NIGHT in text


@pytest.fixture
def window(test_engine):
    app = QApplication.instance() or QApplication([])
    load_nexotiva_fonts()
    app.setStyleSheet(get_application_stylesheet())
    widget = MainWindow()
    widget.resize(980, 620)
    widget.show()
    QApplication.processEvents()
    yield widget
    widget.close()


@pytest.mark.parametrize("size", [(980, 620), (1456, 900)])
def test_e1_stat_cards_share_equal_height_in_dashboard_costs_and_economic(window, size):
    window.resize(*size)

    checks = [
        (
            "dashboard",
            (
                window.view_dashboard.card_members,
                window.view_dashboard.card_income,
                window.view_dashboard.card_expense,
                window.view_dashboard.card_balance,
            ),
        ),
        (
            "costs",
            (
                window.view_costs.card_total,
                window.view_costs.card_direct,
                window.view_costs.card_indirect,
                window.view_costs.card_count,
            ),
        ),
        (
            "economic",
            (
                window.view_economic.card_avg_revenue,
                window.view_economic.card_total_revenue,
                window.view_economic.card_total_cost,
                window.view_economic.card_global_margin,
            ),
        ),
    ]
    for view_key, cards in checks:
        window._on_navigate(view_key)
        QApplication.processEvents()
        heights = [c.height() for c in cards]
        assert len(set(heights)) == 1, f"Alturas desiguais em {view_key} ({size}): {heights}"
        assert heights[0] <= 150, f"Cartões muito altos em {view_key} ({size}): {heights}"
