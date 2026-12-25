# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Os cinco pontos da conferência de telas de 24/12/2026 (E1 a E5)."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application import backup_service as backup_module
from coopera.application.backup_service import BackupService
from coopera.application.dtos import (
    BuyerCreateDTO,
    PhysicalCountResultDTO,
    ProductCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.management_service import SyncOverviewDTO
from coopera.domain.value_objects import BuyerType, UserRole
from coopera.presentation.dialogs.buyers_dialog import BuyersDialog
from coopera.presentation.dialogs.sale_dialog import SaleDialog
from coopera.presentation.views import inventory_view, sales_view
from coopera.presentation.views.inventory_view import InventoryView, count_saved_text
from coopera.presentation.views.sales_view import SalesView
from coopera.presentation.views.sync_view import SyncView
from tests.integration.test_blind_exam_stage1_r9 import _damage, protected  # noqa: F401 - fixture


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def notices(monkeypatch):
    shown: list[tuple[str, str]] = []
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda _parent, title, text, *_a, **_k: shown.append((title, text)))
    return shown


# ------------------------------------------------------------------ E1: data das cópias
def _copy(monkeypatch, folder: Path, name: str, days: int) -> Path:
    """Cópia feita ``days`` dias atrás e trazida hoje: por dentro a data antiga, no arquivo a de agora."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) - timedelta(days=days)

    with monkeypatch.context() as past:
        past.setattr(backup_module, "datetime", Clock)
        made = BackupService().create_backup(destination_dir=folder, custom_filename=f"{name}.coopera-backup")
    return Path(made.file_path)


def _days_ago(days: int) -> date:
    return (datetime.now(UTC) - timedelta(days=days)).astimezone().date()


def _brought_from_elsewhere(monkeypatch, folder: Path) -> None:
    service = BackupService()
    _copy(monkeypatch, folder, "trazida", 10)
    health = service.get_backup_health(backup_dir=folder)
    assert (health.is_stale, health.last_backup_date, health.backups_count) == (True, _days_ago(10), 1)
    listed, = service.list_available_backups(folder)
    assert listed.created_at_local.startswith(f"{health.last_backup_date:%d/%m/%Y}")  # a mesma data da lista
    assert service.create_auto_backup_if_stale(destination_dir=folder) is not None
    health = service.get_backup_health(backup_dir=folder)
    assert (health.is_stale, health.last_backup_date) == (False, _days_ago(0))


def test_an_old_copy_brought_today_is_not_up_to_date(db_session, tmp_path, monkeypatch):
    _brought_from_elsewhere(monkeypatch, tmp_path / "copias")


def test_an_old_protected_copy_brought_today_is_not_up_to_date(
    db_session, tmp_path, monkeypatch, protected  # noqa: F811
):
    _brought_from_elsewhere(monkeypatch, tmp_path / "copias")


def _file_date(path: Path, days: int) -> None:
    moment = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    os.utime(path, (moment, moment))


def test_the_newest_own_copy_is_kept_when_an_old_one_gets_a_new_file_date(db_session, tmp_path, monkeypatch):
    """A limpeza das cópias automáticas também olhava a data do arquivo e apagava a mais nova."""
    folder = tmp_path / "copias"
    recent = _copy(monkeypatch, folder, "auto_backup_recente", 8)
    _file_date(recent, 8)
    old = _copy(monkeypatch, folder, "auto_backup_velha", 30)
    made = BackupService().create_auto_backup_if_stale(destination_dir=folder, max_auto_backups=2)
    assert made is not None and recent.exists() and not old.exists() and Path(made.file_path).exists()


@pytest.mark.parametrize("file_days", [0, 60])  # baixada hoje, ou de pendrive, que mantém a data
def test_the_cleanup_never_deletes_a_copy_from_another_computer(db_session, tmp_path, monkeypatch, file_days):
    folder = tmp_path / "copias"
    own = [_copy(monkeypatch, folder, f"auto_backup_{days}", days) for days in (8, 16, 24, 32, 40)]
    for path, days in zip(own, (8, 16, 24, 32, 40), strict=True):
        _file_date(path, days)
    # O nome que a auditoria daqui não conhece é o que distingue a cópia de outro computador.
    other = _copy(monkeypatch, folder, "auto_backup_x", 60).rename(folder / "auto_backup_outro.coopera-backup")
    _file_date(other, file_days)
    made = BackupService().create_auto_backup_if_stale(destination_dir=folder)
    assert made is not None and other.exists() and Path(made.file_path).exists()
    assert [path.exists() for path in own] == [True, True, True, True, False]  # cinco daqui, com a nova


def test_the_cleanup_never_deletes_the_copy_it_has_just_made(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    for number in range(5):
        path = _copy(monkeypatch, folder, f"auto_backup_{number}", -30)
        _damage(path)
        _file_date(path, -30)
    made = BackupService().create_auto_backup_if_stale(destination_dir=folder)
    assert made is not None and Path(made.file_path).exists() and len(list(folder.iterdir())) == 5


def test_nothing_is_deleted_when_the_new_copy_fails(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    old = _copy(monkeypatch, folder, "auto_backup_velha", 30)

    def fail(*_args, **_kwargs):
        raise OSError("disco cheio")

    monkeypatch.setattr(BackupService, "create_backup", fail)
    with pytest.raises(OSError, match="disco cheio"):
        BackupService().create_auto_backup_if_stale(destination_dir=folder, max_auto_backups=1)
    assert old.exists()


def test_a_copy_dated_in_the_future_is_not_up_to_date(db_session, tmp_path, monkeypatch):
    """Feita aqui com o relógio 30 dias adiantado: por dentro e no arquivo, a data ainda não chegou."""
    folder, service = tmp_path / "copias", BackupService()
    _file_date(_copy(monkeypatch, folder, "auto_backup_futuro", -30), -30)
    assert service.get_backup_health(backup_dir=folder).is_stale is True
    assert service.create_auto_backup_if_stale(destination_dir=folder) is not None
    health = service.get_backup_health(backup_dir=folder)
    assert (health.is_stale, health.last_backup_date, health.backups_count) == (False, _days_ago(0), 2)


def test_a_copy_made_with_the_clock_ahead_counts_from_the_file_date(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    _copy(monkeypatch, folder, "adiantada", -400)
    service = BackupService()
    assert service.get_backup_health(backup_dir=folder).last_backup_date == _days_ago(0)
    later = date.today() + timedelta(days=8)
    assert service.get_backup_health(backup_dir=folder, reference_date=later).is_stale is True


@pytest.mark.parametrize("written", [
    "", "ontem", "2026-13-45", None, "0001-01-01T00:00:00+00:00", "9999-12-31T23:59:59-12:00",
])
def test_a_copy_without_a_usable_date_counts_from_the_file_date(db_session, tmp_path, monkeypatch, written):
    folder = tmp_path / "copias"
    BackupService().create_backup(destination_dir=folder)
    read = backup_module.read_copy_summary

    def summary(*args, **kwargs):
        metadata, code = read(*args, **kwargs)
        return {**metadata, "created_at_utc": written}, code

    monkeypatch.setattr(backup_module, "read_copy_summary", summary)
    monkeypatch.setattr(backup_module.BackupValidator, "validate_metadata", lambda *_a, **_k: None)
    health = BackupService().get_backup_health(backup_dir=folder)
    assert (health.last_backup_date, health.invalid_backups_count) == (_days_ago(0), 0)


# ------------------------------------------------------------------ E2: contagem gravada
def _result(changed: int) -> PhysicalCountResultDTO:
    return PhysicalCountResultDTO("c", date(2026, 12, 24), "", [], changed)


def test_the_count_says_it_was_saved_and_what_changed():
    assert count_saved_text(_result(0)) == (
        "Contagem de 24/12/2026 gravada.\n\nNenhuma diferença: o estoque não mudou."
    )
    assert count_saved_text(_result(1)).endswith("Estoque ajustado em 1 produto.")
    assert count_saved_text(_result(3)).endswith("Estoque ajustado em 3 produtos.")


@pytest.mark.parametrize(("accepted", "result", "expected"), [
    (1, _result(1), ["Contagem gravada"]),
    (1, None, []),  # falha depois de gravar: a própria janela já explicou
    (0, None, []),
])
def test_the_stock_screen_announces_the_count(qapp, monkeypatch, notices, accepted, result, expected):
    reloads: list[bool] = []

    class Screen(InventoryView):
        def __init__(self):  # só o botão interessa aqui
            super(InventoryView, self).__init__()
            self.inventory_service = Mock()
            self.inventory_service.get_stock_position.return_value = [Mock(is_active=True)]

        def refresh(self):
            reloads.append(True)

    monkeypatch.setattr(
        inventory_view, "PhysicalCountDialog",
        lambda *_a, **_k: Mock(exec=lambda: inventory_view.QDialog.DialogCode(accepted), result_dto=result),
    )
    screen = Screen()
    screen.open_physical_count_dialog()
    assert [title for title, _text in notices] == expected and len(reloads) == accepted
    screen.deleteLater()


# ------------------------------------------------------------------ E3: onde preparar a adesão
def test_activation_says_where_to_prepare_the_next_station(qapp, monkeypatch, notices):
    service = Mock()
    service.get_overview.return_value = SyncOverviewDTO("g", "local", 0, 0, 0)
    for name in ("list_peers", "list_open_conflicts", "list_pending_dependency_events"):
        getattr(service, name).return_value = []
    view = SyncView(service)
    view._on_activate_v09()
    (_title, text), = notices
    assert view.btn_prepare_join.text() in text
    assert "Mostrar ações avançadas" in text and view.btn_toggle_advanced.text().startswith("Mostrar ações avançadas")
    view.deleteLater()


# ------------------------------------------------------------------ E4: quem pode estornar não pede a outro
@pytest.mark.parametrize(("role", "asks"), [
    (UserRole.ADMINISTRADOR, False), (UserRole.GESTOR, False), (UserRole.FINANCEIRO, True),
])
def test_only_who_cannot_reverse_is_told_to_ask(qapp, notices, role, asks):
    service = Mock()
    service.get_sale_payment_progress.return_value = (Decimal("300.00"), Decimal("0.00"), 1)
    with SessionContext.scope_user(UserDTO("u", "pessoa", "Pessoa", role, True)):
        if not SessionContext.has_permission(sales_view.Permission.SALES_WRITE):
            pytest.skip("Este perfil não cancela vendas.")
        SalesView._cancel_sale(Mock(sale_service=service), "venda")
    (_title, text), = notices
    assert ("peça a um Gestor ou Administrador" in text) is asks
    service.cancel_sale.assert_not_called()


# ------------------------------------------------------------------ E5: formatos
def test_buyers_show_the_document_with_punctuation(qapp, buyer_service):
    buyer_service.create_buyer(BuyerCreateDTO("Escola", BuyerType.INSTITUCIONAL, document="11222333000181"))
    buyer_service.create_buyer(BuyerCreateDTO("Feira", BuyerType.FEIRANTE))
    dialog = BuyersDialog(buyer_service)
    assert {dialog.table.item(row, 2).text() for row in range(2)} == {"11.222.333/0001-81", "-"}
    dialog.deleteLater()


def test_a_new_sale_shows_quantities_like_the_other_screens(qapp, product_service):
    product = product_service.create_product(ProductCreateDTO("Cacau", default_unit="kg"))
    dialog = SaleDialog([], [product])
    dialog.items_data = [
        SaleItemCreateDTO(product_id=product.id, quantity=Decimal(quantity), unit="kg", unit_price=Decimal("20.00"))
        for quantity in ("12.500", "1250.000", "0.005")
    ]
    dialog._refresh_table()
    assert [dialog.table.item(row, 1).text() for row in range(3)] == ["12,5 kg", "1.250,0 kg", "0,005 kg"]
    dialog.deleteLater()
