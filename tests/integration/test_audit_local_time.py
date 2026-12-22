# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Hora da Auditoria no horário local.

Achado da conferência no executável (4/12/2026): um evento feito às 16:47 em
Belém aparecia como 19:47 na tela de Auditoria. A base grava UTC (correto),
mas a tela, a janela de detalhes e as exportações mostravam esse horário como
se fosse o local, sem aviso.

Os testes fixam o fuso em UTC-3 (``local_timezone``) para não depender do
relógio da máquina.
"""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime, timedelta, timezone

import openpyxl
import pytest
from sqlalchemy import update

from coopera.application.audit_service import AuditService
from coopera.application.dtos import AuditLogDTO, AuditLogFilterDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.infrastructure.database.models import AuditLogModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils import formatting

BELEM = timezone(timedelta(hours=-3))
# 19:47:28 UTC = 16:47:28 em Belém (mesmo dia)
EVENT_UTC = datetime(2026, 12, 4, 19, 47, 28, tzinfo=UTC)
# 01:30 UTC do dia 5 = 22:30 do dia 4 em Belém
LATE_UTC = datetime(2026, 12, 5, 1, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _belem(monkeypatch):
    monkeypatch.setattr(formatting, "local_timezone", lambda: BELEM)


@pytest.fixture
def admin():
    SessionContext.set_current_user(
        UserDTO(
            id="admin-hora",
            username="admin.hora",
            full_name="Admin Hora",
            role=UserRole.ADMINISTRADOR,
            must_change_password=False,
        )
    )
    yield
    SessionContext.clear()


def _dto(ts: datetime) -> AuditLogDTO:
    return AuditLogDTO(
        id="a1",
        timestamp=ts,
        user="admin.hora",
        action=AuditAction.CREATE,
        entity_name="SyncGenerationActivation",
        entity_id="g1",
    )


def _log_at(db_session, repo: AuditRepository, entity_id: str, ts: datetime) -> None:
    log = repo.log(
        action=AuditAction.CREATE,
        entity_name="SyncGenerationActivation",
        entity_id=entity_id,
        user="admin.hora",
    )
    db_session.execute(update(AuditLogModel).where(AuditLogModel.id == log.id).values(timestamp=ts))
    db_session.commit()


# --- Formatação ---------------------------------------------------------------


def test_dto_shows_local_time_and_keeps_utc_apart():
    dto = _dto(EVENT_UTC)
    assert dto.formatted_timestamp == "04/12/2026 16:47:28"
    assert dto.formatted_timestamp_utc == "04/12/2026 19:47:28 UTC"


def test_event_after_utc_midnight_stays_on_the_local_day():
    assert _dto(LATE_UTC).formatted_timestamp == "04/12/2026 22:30:00"


def test_naive_timestamp_is_read_as_utc():
    # A base grava UTC; um valor sem fuso nunca é hora local.
    naive = EVENT_UTC.replace(tzinfo=None)
    assert _dto(naive).formatted_timestamp == "04/12/2026 16:47:28"
    assert _dto(naive).formatted_timestamp_utc == "04/12/2026 19:47:28 UTC"


def test_system_timezone_is_the_default(monkeypatch):
    monkeypatch.undo()
    assert formatting.local_timezone() is None
    expected = EVENT_UTC.astimezone().strftime("%d/%m/%Y %H:%M:%S")
    assert _dto(EVENT_UTC).formatted_timestamp == expected


# --- Filtro de período --------------------------------------------------------


def test_period_filter_uses_the_local_day(db_session, admin):
    repo = AuditRepository(session=db_session)
    _log_at(db_session, repo, "tarde", EVENT_UTC)
    _log_at(db_session, repo, "noite", LATE_UTC)
    service = AuditService(audit_repo=repo)

    day4 = service.query_logs(AuditLogFilterDTO(start_date=date(2026, 12, 4), end_date=date(2026, 12, 4)))
    day5 = service.query_logs(AuditLogFilterDTO(start_date=date(2026, 12, 5), end_date=date(2026, 12, 5)))

    assert {log.entity_id for log in day4} == {"tarde", "noite"}
    assert {log.entity_id for log in day5} == set()


def test_local_day_bounds_cover_the_whole_local_day():
    start, end = formatting.local_day_bounds_utc(date(2026, 12, 4))
    assert start == datetime(2026, 12, 4, 3, tzinfo=UTC)
    assert end == datetime(2026, 12, 5, 2, 59, 59, 999999, tzinfo=UTC)


# --- Tela ---------------------------------------------------------------------


def test_audit_table_shows_local_time_and_whole_entity_name(db_session, admin):
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.views.audit_view import AuditLogView

    app = QApplication.instance() or QApplication([])
    assert app is not None
    repo = AuditRepository(session=db_session)
    recent = datetime.now(UTC).replace(microsecond=0)
    _log_at(db_session, repo, "g1", recent)

    view = AuditLogView(audit_service=AuditService(audit_repo=repo))
    try:
        view.resize(1200, 700)
        view.refresh()
        header = view.table.horizontalHeaderItem(0).text()
        assert header == "Data/Hora (horário local)"
        assert view.table.item(0, 0).text() == recent.astimezone(BELEM).strftime("%d/%m/%Y %H:%M:%S")

        label = view.table.item(0, 3).text()
        assert label == "Ativação da Sincronização"
        assert view.table.columnWidth(3) >= view.table.fontMetrics().horizontalAdvance(label), (
            "nome da entidade cortado na tabela"
        )
    finally:
        view.close()
        view.deleteLater()


def test_details_dialog_shows_local_and_utc_time():
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.dialogs.audit_details_dialog import AuditDetailsDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None
    dialog = AuditDetailsDialog(_dto(EVENT_UTC))
    try:
        from PySide6.QtWidgets import QTableWidget

        table = dialog.findChild(QTableWidget)
        rows = {table.item(r, 0).text(): table.item(r, 1).text() for r in range(table.rowCount())}
        assert rows["Data e Hora (horário local)"] == "04/12/2026 16:47:28"
        assert rows["Data e Hora (UTC)"] == "04/12/2026 19:47:28 UTC"
    finally:
        dialog.close()
        dialog.deleteLater()


# --- Exportações --------------------------------------------------------------


def test_csv_export_carries_local_and_utc_columns(db_session, admin, tmp_path):
    repo = AuditRepository(session=db_session)
    _log_at(db_session, repo, "g1", EVENT_UTC)
    path = AuditService(audit_repo=repo).export_audit_csv(file_path=tmp_path / "aud.csv")

    with open(path, encoding="utf-8-sig", newline="") as fp:
        rows = list(csv.reader(fp, delimiter=";"))
    assert rows[0][:2] == ["Data/Hora (horário local)", "Data/Hora (UTC)"]
    row = next(r for r in rows[1:] if "g1" in r)
    assert row[:2] == ["04/12/2026 16:47:28", "04/12/2026 19:47:28 UTC"]


def test_xlsx_export_carries_local_and_utc_columns(db_session, admin, tmp_path):
    repo = AuditRepository(session=db_session)
    _log_at(db_session, repo, "g1", EVENT_UTC)
    path = AuditService(audit_repo=repo).export_audit_xlsx(file_path=tmp_path / "aud.xlsx")

    wb = openpyxl.load_workbook(path)
    try:
        ws = wb.active
        assert [ws["A1"].value, ws["B1"].value] == ["Data/Hora (horário local)", "Data/Hora (UTC)"]
        row = next(r for r in ws.iter_rows(min_row=2, values_only=True) if "g1" in r)
        assert list(row[:2]) == ["04/12/2026 16:47:28", "04/12/2026 19:47:28 UTC"]
    finally:
        wb.close()
