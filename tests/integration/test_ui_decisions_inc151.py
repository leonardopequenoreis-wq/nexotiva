# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Decisões de UX do responsável pelo produto (Inc 151, 11/12/2026).

Item 4  — "Compactar itens": os 16 itens do menu cabem sem rolar numa tela de notebook (1456×819,
          menu com cerca de 750 px de altura), mantendo alvo de clique de pelo menos 24 px.
Item 7  — "Mesmo período ano anterior": a Análise Gerencial compara 01/01–31/01/2026 com
          01/01–31/01/2025 (antes: os dias imediatamente anteriores, ex.: 21/01–31/12/2025).
Item 17 — "Uso diário + Avançado": em Sincronização ficam à vista as ações do dia a dia; as de
          recuperação, eventos, geração e adesão ficam numa seção "Avançado" que abre ao clicar.
          Com recuperação pendente a seção já abre, para a liberação não ficar escondida.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFontDatabase  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from coopera.presentation.styles.theme import get_application_stylesheet  # noqa: E402

SEGOE_UI = "C:/Windows/Fonts/segoeui.ttf"


@pytest.fixture
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def styled_app(qt_app):
    previous = qt_app.styleSheet()
    qt_app.setStyleSheet(get_application_stylesheet())
    try:
        yield qt_app
    finally:
        qt_app.setStyleSheet(previous)


# --- Item 4: menu sem rolagem -------------------------------------------------------------------

def test_all_menu_items_fit_a_laptop_screen_without_scrolling(styled_app):
    from coopera.presentation.components.sidebar import Sidebar
    from coopera.presentation.styles.fonts import load_nexotiva_fonts

    load_nexotiva_fonts()
    if os.path.isfile(SEGOE_UI):
        QFontDatabase.addApplicationFont(SEGOE_UI)
    sidebar = Sidebar()
    sidebar.resize(224, 750)  # altura do menu com a janela maximizada em 1456×819
    sidebar.show()
    styled_app.processEvents()
    try:
        assert sidebar.nav_scroll.verticalScrollBar().maximum() == 0, "o menu ainda precisa rolar"
        assert all(button.height() >= 24 for button in sidebar.buttons.values()), "alvo de clique < 24 px"
        assert sidebar.buttons["users"].isVisibleTo(sidebar)
    finally:
        sidebar.close()


# --- Item 7: mesmo período do ano anterior --------------------------------------------------------

@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2026, 1, 1), date(2026, 12, 11), (date(2025, 1, 1), date(2025, 12, 11))),
        (date(2026, 1, 1), date(2026, 1, 31), (date(2025, 1, 1), date(2025, 1, 31))),
        # 29 de fevereiro vira 28 no ano sem dia 29
        (date(2024, 2, 29), date(2024, 3, 31), (date(2023, 2, 28), date(2023, 3, 31))),
        # período de 366 dias: a comparação termina antes do início, sem sobrepor
        (date(2025, 1, 1), date(2026, 1, 1), (date(2024, 1, 1), date(2024, 12, 31))),
    ],
)
def test_comparison_is_the_same_period_of_the_previous_year(start, end, expected):
    from coopera.application.management_service import same_period_last_year

    assert same_period_last_year(start, end) == expected


def test_management_report_compares_with_last_year(finance_service, test_engine):
    from coopera.application.dtos import TransactionCreateDTO
    from coopera.application.management_service import ManagementService
    from coopera.domain.value_objects import TransactionType

    for day, amount in ((date(2025, 1, 15), "70.00"), (date(2025, 12, 20), "30.00"), (date(2026, 1, 10), "100.00")):
        finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=day, description="Venda de polpa", amount=amount,
                transaction_type=TransactionType.ENTRADA,
            )
        )
    report = ManagementService().analyze(date(2026, 1, 1), date(2026, 1, 31))
    assert (report.previous_start, report.previous_end) == (date(2025, 1, 1), date(2025, 1, 31))
    assert report.previous_income == Decimal("70.00")  # dezembro de 2025 não entra
    assert report.income == Decimal("100.00")


def test_management_screen_says_what_is_compared(qt_app, finance_service, test_engine):
    from coopera.application.management_service import ManagementService
    from coopera.presentation.views.management_view import ManagementView

    view = ManagementView(ManagementService())
    try:
        view.start.setDate(date(2026, 1, 1))
        view.end.setDate(date(2026, 1, 31))
        view.refresh()
        texts = " ".join(label.text() for label in view.findChildren(type(view.summary)))
        assert "mesmo período de 2025 (01/01/2025 a 31/01/2025)" in texts
    finally:
        view.close()


# --- Item 17: Sincronização com "Avançado" --------------------------------------------------------

class _SyncStub:
    def __init__(self, recovery_required: bool = False):
        self.recovery_required = recovery_required

    def get_overview(self):
        from coopera.application.sync.management_service import SyncOverviewDTO

        return SyncOverviewDTO(
            active_generation_id="g" * 32, local_device_id="d" * 32, peers_count=0,
            open_conflicts_count=0, pending_inbox_count=0, recovery_required=self.recovery_required,
        )

    def get_recovery_diagnostic(self):
        from coopera.application.sync.management_service import RecoveryDiagnosticDTO

        return RecoveryDiagnosticDTO(
            generation_id="g" * 32, recovery_required=True, local_event_count=0, last_local_sequence=0
        )

    def __getattr__(self, name):
        return lambda *args, **kwargs: []


ADVANCED = (
    "btn_export_evidence", "btn_compare_evidence", "btn_request_evidence", "btn_answer_request",
    "btn_recovery_inventory", "btn_send_events", "btn_quarantine_events", "btn_apply_quarantine",
    "btn_release_readiness", "btn_release_generation", "btn_rotate_generation", "btn_prepare_join",
    "btn_join", "btn_revoke_peer", "btn_rejoin",
)
DAILY = ("btn_export_pkg", "btn_import_pkg", "btn_import_ack")


def _sync_view(monkeypatch, recovery_required=False):
    from coopera.presentation.views.sync_view import SyncView

    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: pytest.fail(f"aviso inesperado: {a[2:]}"))
    view = SyncView(_SyncStub(recovery_required))
    view.resize(1200, 900)
    view.show()
    view.refresh()
    QApplication.processEvents()
    return view


def test_sync_shows_daily_actions_and_hides_advanced_until_asked(qt_app, monkeypatch):
    view = _sync_view(monkeypatch)
    try:
        for name in DAILY:
            assert getattr(view, name).isVisibleTo(view), name
        for name in ADVANCED:
            assert not getattr(view, name).isVisibleTo(view), f"{name} deveria estar em Avançado"
        assert view.btn_toggle_advanced.text().startswith("Mostrar ações avançadas")
        view.btn_toggle_advanced.click()
        QApplication.processEvents()
        for name in ADVANCED:
            assert getattr(view, name).isVisibleTo(view), name
        assert view.btn_toggle_advanced.text().startswith("Ocultar ações avançadas")
        view.btn_toggle_advanced.click()
        assert not view.btn_release_generation.isVisibleTo(view)
    finally:
        view.close()


def test_sync_opens_advanced_when_recovery_is_pending(qt_app, monkeypatch):
    view = _sync_view(monkeypatch, recovery_required=True)
    try:
        assert view.btn_release_generation.isVisibleTo(view)
        assert view.btn_toggle_advanced.isChecked()
    finally:
        view.close()


def test_sync_keeps_advanced_open_after_refresh_when_the_user_opened_it(qt_app, monkeypatch):
    view = _sync_view(monkeypatch)
    try:
        view.btn_toggle_advanced.click()
        view.refresh()
        assert view.btn_release_generation.isVisibleTo(view)
    finally:
        view.close()
