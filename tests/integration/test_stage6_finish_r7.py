# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 6 da revisão de 23/12/2026: acabamento (R12 a R17, R35, R36, R38, R40 e R41)."""

from __future__ import annotations

import inspect
import os
from datetime import date
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QCloseEvent  # noqa: E402
from PySide6.QtPdf import QPdfDocument  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QScrollArea, QTabWidget  # noqa: E402
from sqlalchemy import text  # noqa: E402

from coopera.application import backup_service, code_labels  # noqa: E402
from coopera.application.books_check_service import BooksCheckService  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.dtos import (  # noqa: E402
    FinancialTitleCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    ProductionRecordCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.export_service import validate_safe_export_path  # noqa: E402
from coopera.application.report_service import ReportService  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.config import config  # noqa: E402
from coopera.domain import value_objects  # noqa: E402
from coopera.domain.calculations import calculate_line_amount  # noqa: E402
from coopera.domain.exceptions import CooperaDomainError, ValidationError  # noqa: E402
from coopera.domain.value_objects import (  # noqa: E402
    PaymentMethod,
    TitleOriginType,
    TitleType,
    TransactionType,
)
from coopera.infrastructure.reports import pyside_pdf_renderer as pdf  # noqa: E402
from coopera.infrastructure.sync.package_transport import _validate_safe_package_path  # noqa: E402
from coopera.presentation.dialogs.audit_details_dialog import _format_audit_value  # noqa: E402
from coopera.presentation.dialogs.sale_deliveries_dialog import SaleDeliveriesDialog  # noqa: E402
from coopera.presentation.dialogs.sale_payments_dialog import _station  # noqa: E402
from coopera.presentation.main_window import MainWindow  # noqa: E402
from coopera.presentation.styles.fonts import load_nexotiva_fonts  # noqa: E402
from coopera.presentation.styles.theme import get_application_stylesheet  # noqa: E402
from coopera.presentation.views import backup_view  # noqa: E402
from coopera.presentation.views.commercial_operations_panel import (
    OperationDeliveryFormDialog,  # noqa: E402
)
from coopera.presentation.views.custody_authorizations_panel import (
    CustodyAuthorizationsPanel,  # noqa: E402
)
from coopera.presentation.views.management_view import ManagementView  # noqa: E402
from coopera.presentation.views.reports_view import ReportsView  # noqa: E402
from coopera.presentation.views.titles_panel import (  # noqa: E402
    RetainContributionDialog,
    TitlesPanel,
)

D = Decimal
SIGNATURE, LAST_LINE = "Diretoria Executiva / Presidente", "para arquivamento e assembleia"


@pytest.fixture
def app():
    instance = QApplication.instance() or QApplication([])
    before = instance.styleSheet()
    load_nexotiva_fonts()
    instance.setStyleSheet(get_application_stylesheet())
    yield instance
    instance.setStyleSheet(before)


@pytest.fixture
def window(test_engine, app):
    widget = MainWindow()
    widget.confirm_close = False
    widget.show()
    yield widget
    widget.view_backup.worker = None
    widget.close()


@pytest.fixture
def shown(monkeypatch):
    seen: list[tuple[str, str, str]] = []
    for kind in ("warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _p, title, message, *_a, k=kind: seen.append((k, title, message)))
    return seen


# --- R12: PDF --------------------------------------------------------------------------------------
def _pages(path: Path, *texts: str) -> tuple[int, list[int]]:
    document = QPdfDocument()
    document.load(str(path))
    pages = [" ".join(document.getAllText(number).text().split()) for number in range(document.pageCount())]
    document.close()
    return len(pages), [next(i for i, page in enumerate(pages) if wanted in page) for wanted in texts]


def _signed_pdf(path: Path, lines: int) -> tuple[int, list[int]]:
    service = ReportService.__new__(ReportService)
    body = "".join(f"<p style='margin: 0; font-size: 9pt;'>linha {number}</p>" for number in range(lines))
    pdf.PySidePdfRenderer().render_html_to_pdf(
        f"<html><body>{body}{service._get_footer_signatures_html()}</body></html>", path)
    return _pages(path, SIGNATURE, LAST_LINE)


def test_signatures_never_split_and_only_jump_when_needed(app, tmp_path, monkeypatch):
    kept = {lines: _signed_pdf(tmp_path / "a.pdf", lines) for lines in range(30, 82, 2)}
    assert all(first == last for _count, (first, last) in kept.values()), kept
    assert kept[30] == (1, [0, 0])  # coube: nenhuma página a mais
    monkeypatch.setattr(pdf, "_keep_last_block_on_one_page", lambda *_a: None)
    free = {lines: _signed_pdf(tmp_path / "b.pdf", lines) for lines in kept}
    split = [lines for lines, (_count, (first, last)) in free.items() if first != last]
    assert split  # sem a correção parte: a faixa testada inclui o defeito
    assert all(kept[lines] == free[lines] for lines in kept if lines not in split)


def test_money_never_breaks_between_the_symbol_and_the_value(app, tmp_path):
    pdf.PySidePdfRenderer().render_html_to_pdf(
        "<table><tr><td width='30'>R$ 1.234,56</td></tr></table>", tmp_path / "a.pdf")
    document = QPdfDocument()
    document.load(str(tmp_path / "a.pdf"))
    assert "R$\n" not in document.getAllText(0).text().replace("\r", "")
    document.close()


# --- R13 e R14: textos -----------------------------------------------------------------------------
def test_the_audit_translates_every_code_of_the_screens():
    codes = {code_labels.code_value(code) for name, labels in vars(code_labels).items()
             if name.endswith("_LABELS") and name != "SYNC_FIELD_LABELS" for code in labels}
    assert {"PAYABLE", "RECEIVABLE", "SETTLED", "PARTIALLY_PAID"} <= codes
    assert [code for code in codes if code != "PIX" and _format_audit_value("status", code) == code] == []
    technical = ("Sync", "Permission", "RevisionKind", "OOBVerificationMethod", "AuditAction")
    raw = {item.value for name, kind in vars(value_objects).items()
           if isinstance(kind, type) and issubclass(kind, Enum) and kind is not Enum and not name.startswith(technical)
           for item in kind if item.value != "PIX" and _format_audit_value("status", item.value) == item.value}
    assert raw == set()  # todo código de negócio, mesmo o de uma tela nova, precisa de rótulo
    assert _format_audit_value("title_type", "PAYABLE") == "A Pagar"
    assert _format_audit_value("status", "OPEN") == "Em aberto"  # os rótulos próprios da trilha continuam


def test_a_short_station_name_is_not_cut():
    assert _station("desktop-main") == "desktop-main"
    assert _station("0f8b1c2d-1111-4222-8333-444455556666") == "0f8b1c2d"


# --- R15: larguras ---------------------------------------------------------------------------------
def _open(window, page: str, tab: str):
    window._on_navigate(page)
    view = window.stack.currentWidget()
    tabs = view.findChild(QTabWidget)
    tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i) == tab))
    QApplication.processEvents()
    return tabs.currentWidget()


def test_the_contributions_table_fits_a_common_screen(window):
    window.resize(1024, 640)
    panel = _open(window, "finance", "Contribuição")
    assert panel.assessments_table.horizontalScrollBar().maximum() == 0


def test_the_titles_table_shows_the_situation_without_scrolling(window):
    window.title_service.create_title(FinancialTitleCreateDTO(
        TitleType.PAYABLE, date(2026, 12, 1), date(2026, 12, 20), D("1234.56"), TitleOriginType.MANUAL, "Frete"))
    window.resize(1024, 640)
    table = _open(window, "finance", "Títulos").table
    header = table.horizontalHeader()
    assert table.horizontalHeaderItem(7).text() == "Situação" and "Aberto" in table.horizontalHeaderItem(6).text()
    for column in (6, 7):
        assert header.sectionViewportPosition(column) + header.sectionSize(column) <= table.viewport().width()


@pytest.mark.parametrize(("page", "tab"), [
    ("reports", "Relatórios && Exportações"), ("sales", "Contratos && Oferta"), ("finance", "Contribuição")])
def test_the_smallest_window_does_not_scroll_the_page_sideways(window, page, tab):
    window.resize(860, 480)
    _open(window, page, tab)
    areas = [a for a in window.stack.currentWidget().findChildren(QScrollArea) if a.isVisible()]
    assert areas and all(area.horizontalScrollBar().maximum() == 0 for area in areas)


# --- R16: erro ao gravar relatório -----------------------------------------------------------------
@pytest.mark.parametrize(("error", "kind", "expected"), [
    (PermissionError("Sem permissão para criar arquivo na pasta."), "warning", "Sem permissão para criar"),
    (PermissionError(13, "Access is denied", "C:/x"), "warning", "escolha outra pasta"),
    (OSError(28, "No space left on device"), "warning", "Falta espaço no disco ou no pendrive"),
    (RuntimeError("boom at 0x7f"), "critical", "Não foi possível gerar o PDF"),
])
def test_a_report_that_cannot_be_saved_says_what_to_do(app, shown, error, kind, expected):
    ReportsView._show_report_error(SimpleNamespace(), error, "Erro", "gerar o PDF")
    [(level, _title, message)] = shown
    assert level == kind and expected in message
    assert not any(raw in message for raw in ("denied", "No space", "boom", "Errno"))


# --- R17: entregas ---------------------------------------------------------------------------------
def test_the_delivery_summary_names_the_accepted_quantity(app):
    service = MagicMock()
    service.get_delivery_summary.return_value, service.list_deliveries.return_value = [], []
    dialog = SaleDeliveriesDialog(service, MagicMock(id="v", items=[]))
    headers = [dialog.summary_table.horizontalHeaderItem(i).text() for i in range(7)]
    assert headers[2] == "Aceito" and "Entregue" not in headers
    assert "Destino da Recusa" in dialog.summary_note.text()


# --- R35 e R36: arquivos ---------------------------------------------------------------------------
def test_two_backups_with_the_same_name_are_both_kept(test_engine, tmp_path):
    service = build_application_services().backup_service
    made = [service.create_backup(destination_dir=tmp_path, custom_filename="copia.coopera-backup") for _ in range(3)]
    assert [m.file_name for m in made] == ["copia.coopera-backup", "copia_2.coopera-backup", "copia_3.coopera-backup"]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(m.file_name for m in made)
    assert [Path(m.file_path).name for m in made] == [m.file_name for m in made]


def test_a_name_taken_at_the_last_moment_is_not_overwritten(tmp_path, monkeypatch):
    ready, target = tmp_path / "novo.tmp", tmp_path / "copia.coopera-backup"
    ready.write_text("nova", encoding="utf-8")
    real = os.rename

    def late(source, destination):
        if Path(destination) == target and not target.exists():
            target.write_text("de outro programa", encoding="utf-8")
            raise FileExistsError(destination)
        real(source, destination)

    monkeypatch.setattr(backup_service.os, "rename", late)
    placed = backup_service._place_without_overwriting(str(ready), target)
    assert placed.name == "copia_2.coopera-backup" and placed.read_text(encoding="utf-8") == "nova"
    assert target.read_text(encoding="utf-8") == "de outro programa"


@pytest.mark.parametrize("check", [validate_safe_export_path, _validate_safe_package_path])
def test_a_refused_path_is_explained_without_showing_it(check, tmp_path):
    with pytest.raises((ValueError, ValidationError)) as refused:
        check(tmp_path / ".." / "fora.pdf")
    assert "Escolha a pasta de novo" in str(refused.value)
    assert "Traversal" not in str(refused.value) and str(tmp_path) not in str(refused.value)


def test_internal_folder_and_database_are_refused_without_showing_the_path():
    for path in (config.data_dir / "a.pdf", config.database_path):
        with pytest.raises(ValueError) as refused:
            validate_safe_export_path(path)
        assert str(config.data_dir) not in str(refused.value)


# --- R38: fechar durante a cópia -------------------------------------------------------------------
def test_the_window_does_not_close_during_a_backup(window, shown, monkeypatch):
    worker = backup_view.BackupWorker(MagicMock())
    running = [True]
    monkeypatch.setattr(worker, "isRunning", lambda: running[0], raising=False)
    window.view_backup.worker = worker
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted() and "Cópia de Segurança em Andamento" in shown[0][1]
    running[0] = False
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted() and len(shown) == 1


# --- R40: motivo verdadeiro ------------------------------------------------------------------------
@pytest.mark.parametrize(("error", "expected"), [
    (ValidationError("Regra explicada."), "Regra explicada."), (RuntimeError("boom"), "Não foi possível carregar")])
def test_the_custody_panel_shows_the_real_reason(test_engine, app, caplog, error, expected):
    services = build_application_services()
    panel = CustodyAuthorizationsPanel(
        services.custody_authorization_service, services.member_service, services.product_service)
    panel.custody_service = MagicMock()
    panel.custody_service.list_authorizations.side_effect = error
    said: list[str] = []
    panel._clear_data = said.append
    panel.refresh()
    assert expected in said[-1] and "perfil" not in said[-1] and "boom" not in said[-1]
    assert ("Falha inesperada" in caplog.text) == isinstance(error, RuntimeError)


def test_a_failed_preview_does_not_blame_the_price(app):
    service = MagicMock()
    service.preview_contribution.side_effect = RuntimeError("boom")
    operation = SimpleNamespace(
        id="x", unit="kg", member_name="Ana", buyer_name="Feira", product_name="Cacau", modality="MEDIATED_DIRECT",
        agreed_unit_price=None, unit_price=None, operation_date=date(2026, 12, 1), quantity=D("5"))
    form = OperationDeliveryFormDialog(service, operation)
    form.delivered_input.setText("5")
    form.accepted_input.setText("5")
    form.price_input.setText("10,00")
    form._update_preview()
    assert "Não foi possível calcular" in form.preview_label.text()
    form.price_input.setText("abc")
    form._update_preview()
    assert form.preview_label.text() == "Preço inválido."


# --- R41 -------------------------------------------------------------------------------------------
def test_the_month_is_written_as_people_read_it():
    assert "dez/2026" in ManagementView.detail_text("2026-12", 1, 0)


def test_only_overdue_counts_as_a_filter(db_session, app):
    services = build_application_services()
    services.title_service.create_title(FinancialTitleCreateDTO(
        TitleType.PAYABLE, date(2026, 12, 1), date(2999, 1, 1), D("10"), TitleOriginType.MANUAL, "Longe"))
    panel = TitlesPanel(services.title_service, services.member_service)
    panel.overdue_check.setChecked(True)
    assert panel.table.rowCount() == 0
    assert panel.empty_state.title_label.text() == "Nenhum título para os filtros atuais"


def test_a_contribution_bigger_than_the_balance_cannot_be_retained(app, monkeypatch):
    dialog = RetainContributionDialog(MagicMock(), MagicMock(remaining_amount=D("100.00"), description="Acerto"))
    monkeypatch.setattr(dialog, "_selected", lambda: SimpleNamespace(computed_amount=D("100.01")))
    monkeypatch.setattr(SessionContext, "has_permission", classmethod(lambda *_a: True))
    dialog._update_summary()
    assert not dialog.btn_save.isEnabled() and "maior que o saldo" in dialog.hint_label.text()
    assert "-R$" not in dialog.summary_label.text() and "repasse" not in dialog.summary_label.text()
    monkeypatch.setattr(dialog, "_selected", lambda: SimpleNamespace(computed_amount=D("100.00")))
    dialog._update_summary()
    assert dialog.btn_save.isEnabled() and "repasse de R$ 0,00" in dialog.summary_label.text()


def test_old_cash_entries_and_harvests_can_be_reached_by_year(window):
    category = window.finance_service.create_category("Doações", TransactionType.ENTRADA)
    window.finance_service.record_transaction(TransactionCreateDTO(
        transaction_date=date(2012, 3, 5), description="Antigo", amount=D("7"),
        transaction_type=TransactionType.ENTRADA, category_id=category.id, payment_method=PaymentMethod.PIX))
    member = window.member_service.create_member(MemberCreateDTO(name="Ana Teste", community="Vila"))
    product = window.product_service.create_product(ProductCreateDTO(name="Produto Teste", default_unit="kg"))
    window.production_service.record_production(ProductionRecordCreateDTO(
        member_id=member.id, product_id=product.id, production_date=date(2011, 5, 5), quantity=D("3"),
        unit=product.default_unit))
    for page, view, oldest in (("finance", window.view_finance, 2012), ("production", window.view_production, 2011)):
        window._on_navigate(page)
        combo = view.year_combo
        years = [combo.itemData(i) for i in range(combo.count())]
        assert years == list(range(oldest, date.today().year + 2)) and combo.currentData() == date.today().year
        view.month_combo.setCurrentIndex(view.month_combo.findData(3 if page == "finance" else 5))
        combo.setCurrentIndex(0)
        assert view.table.rowCount() == 1


# --- Limpeza ---------------------------------------------------------------------------------------
def test_there_is_one_account_of_quantity_times_price():
    assert calculate_line_amount(D("0.5"), D("0.09")) == D("0.05")  # meio centavo sobe
    root = Path(inspect.getfile(calculate_line_amount)).parents[1]
    copies = [f"{p.name}:{n}" for p in root.rglob("*.py")
              for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
              if "price).quantize(" in line and p.name not in ("calculations.py", "books_check_service.py")]
    assert copies == []


def test_every_menu_item_opens_its_own_screen(window):
    for key in window.sidebar.buttons:
        window._on_navigate(key)
        assert window.stack.currentWidget() is getattr(window, f"view_{key}"), key


def test_the_dashboard_shortcuts_open_the_right_tab(window):
    for key, index, title in (
        ("finance", 1, "Títulos"), ("finance", 3, "Conciliação"), ("receiving", 0, "Entregas"),
        ("receiving", 2, "Coleta && Expedição"), ("inventory", 2, "Custódia"), ("inventory", 3, "Reservas"),
        ("reports", 1, "Documentos && Pendências"), ("sales", 2, "Contratos && Oferta"),
    ):
        window._navigate_to_target(key, index)
        tabs = window.stack.currentWidget().tabs
        assert tabs.tabText(tabs.currentIndex()) == title


def test_nothing_is_recorded_without_someone_logged_in(db_session):
    service = build_application_services().member_service
    assert "user" not in inspect.signature(service.create_member).parameters
    SessionContext.clear()
    with pytest.raises(CooperaDomainError):
        service.create_member(MemberCreateDTO(name="Ninguém", community="Vila"))


def test_the_books_check_finds_records_without_their_owner(db_session):
    def links():
        return next(i for i in BooksCheckService().run().items if i.name == "Ligações entre registros")

    assert links().problems == ()
    db_session.commit()
    db_session.execute(text("PRAGMA foreign_keys = OFF"))
    db_session.execute(text(
        "INSERT INTO sale_items (id, sale_id, product_id, quantity, unit, unit_price, subtotal, created_at, updated_at,"
        " version, sync_status) VALUES ('i', 'sumiu', 'sumiu', 1, 'kg', 1, 1, '2026-12-01', '2026-12-01', 1, 'pending')"))
    db_session.commit()
    db_session.execute(text("PRAGMA foreign_keys = ON"))
    found = links()
    assert found.checked == 1 and len(found.problems) == 2
    assert all("1 registro aponta para um registro que não existe" in problem for problem in found.problems)
