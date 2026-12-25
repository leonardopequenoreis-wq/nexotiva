# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Só conta como "em dia" a cópia dos dados deste computador (25/12/2026)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import delete, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from coopera.application import backup_service as backup_module
from coopera.application.backup_service import BackupService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import MemberCreateDTO
from coopera.application.member_service import MemberService
from coopera.application.sync.spoke_join import SPOKE_JOIN_AUDIT_ENTITY
from coopera.config import config
from coopera.domain.value_objects import AuditAction
from coopera.infrastructure.database.connection import get_db_session
from coopera.infrastructure.database.models import AuditLogModel
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.presentation.views.backup_view import BackupView
from coopera.presentation.views.dashboard_view import DashboardView
from tests.integration import test_spoke_rejoin as rejoin_tests
from tests.integration.test_backup_encryption_stage2 import (  # noqa: F401 - fixtures
    ADMIN_PASSWORD,
    computers,
    real_admin,
)
from tests.integration.test_blind_exam_stage1_r9 import _damage, protected  # noqa: F401 - fixture
from tests.integration.test_screen_check_r9 import _copy, _days_ago

stations = rejoin_tests.stations
quarantine_dir = rejoin_tests.quarantine_dir


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _from_another_computer(monkeypatch, folder: Path, name: str, days: int = 0) -> Path:
    """Cópia que a auditoria deste banco não conhece, com conteúdo que nunca foi o dele."""
    AuditRepository().log(AuditAction.CREATE, "Simulação", name)
    path = _copy(monkeypatch, folder, name, days)
    with get_db_session() as session:
        session.execute(delete(AuditLogModel).where(AuditLogModel.entity_id.in_((name, path.name))))
        session.commit()
    return path


@pytest.fixture
def standard_folder(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "padrao"
    monkeypatch.setattr(type(config), "backups_dir", property(lambda _self: folder))
    return folder


def _summary(health) -> tuple:
    return health.has_backup, health.is_stale, health.last_backup_date, health.backups_count, health.other_copies_count


def test_a_recent_copy_from_another_computer_is_not_up_to_date(db_session, tmp_path, monkeypatch):
    folder, service = tmp_path / "copias", BackupService()
    other = _from_another_computer(monkeypatch, folder, "auto_backup_outro", 2)
    assert _summary(service.get_backup_health(backup_dir=folder)) == (False, True, None, 0, 1)

    made = service.create_auto_backup_if_stale(destination_dir=folder)
    assert made is not None and other.exists()
    assert _summary(service.get_backup_health(backup_dir=folder)) == (True, False, _days_ago(0), 1, 1)
    assert service.create_auto_backup_if_stale(destination_dir=folder) is None


def test_a_recent_protected_copy_from_another_base_is_not_up_to_date(
    db_session, tmp_path, monkeypatch, protected  # noqa: F811
):
    """A chave está neste computador, mas os dados da cópia são de outra base."""
    folder = tmp_path / "copias"
    _from_another_computer(monkeypatch, folder, "protegida", 1)
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (False, True, None, 0, 1)


def test_the_date_comes_from_the_own_copy_even_when_the_other_is_newer(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    _from_another_computer(monkeypatch, folder, "outra", 1)
    _copy(monkeypatch, folder, "daqui", 9)
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (True, True, _days_ago(9), 1, 1)


def test_an_own_copy_with_another_file_name_is_still_ours(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    _copy(monkeypatch, folder, "daqui", 1).rename(folder / "antes da safra.coopera-backup")
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (True, False, _days_ago(1), 1, 0)


def test_the_name_of_an_own_copy_does_not_make_another_one_ours(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    other = _from_another_computer(monkeypatch, folder, "outra", 0)
    own = _copy(monkeypatch, tmp_path / "pendrive", "daqui", 0)
    other.rename(folder / own.name)
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (False, True, None, 0, 1)


def test_a_damaged_copy_is_invalid_and_not_from_another_computer(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    _damage(_copy(monkeypatch, folder, "estragada", 0))
    health = BackupService().get_backup_health(backup_dir=folder)
    assert (health.has_backup, health.invalid_backups_count, health.other_copies_count) == (False, 1, 0)


def test_after_a_restore_the_restored_copy_is_ours_and_newer_ones_are_not(
    computers, real_admin, restore_coordinator, auth_service, tmp_path, monkeypatch  # noqa: F811
):
    """O registro de criação fica fora da própria cópia: quem a reconhece é o registro da restauração."""
    folder = tmp_path / "copias"
    restored = _copy(monkeypatch, folder, "restaurada", 3)
    MemberService().create_member(MemberCreateDTO(name="Entrou depois", community="Ramal 1"))
    _copy(monkeypatch, folder, "depois", 1)
    assert BackupService().get_backup_health(backup_dir=folder).last_backup_date == _days_ago(1)

    assert restore_coordinator.restore_backup(str(restored)).success is True
    auth_service.login(username="admin.cifra", password=ADMIN_PASSWORD)
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (True, False, _days_ago(3), 1, 1)


def test_without_the_audit_records_no_copy_is_up_to_date(db_session, tmp_path, monkeypatch):
    """A tela de cópias precisa abrir justamente quando o banco tem problema."""
    folder = tmp_path / "copias"
    _copy(monkeypatch, folder, "daqui", 0)

    def fail(*_args, **_kwargs):
        raise OperationalError("select", {}, Exception("database disk image is malformed"))

    monkeypatch.setattr(AuditRepository, "details_of", fail)
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (False, True, None, 0, 1)


def test_the_audit_details_ignore_what_is_not_a_record(db_session):
    repo = AuditRepository()
    for details in ("texto livre", ["lista"], None, {"sha256": "abc"}):
        repo.log(AuditAction.BACKUP_CREATED, "DatabaseBackup", "x", details=details)
    repo.log(AuditAction.BACKUP_CREATED, "Outro", "x", details={"sha256": "outro"})
    (log, details), = repo.details_of(("DatabaseBackup", "Nenhum"))
    assert (log.action, details, log.timestamp.tzinfo is not None) == (AuditAction.BACKUP_CREATED, {"sha256": "abc"}, True)


def test_only_the_creation_and_the_restore_make_a_copy_ours(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    other = _from_another_computer(monkeypatch, folder, "outra", 0)
    fingerprint = backup_module.read_copy_summary(other, BackupService().encryption)[0]["database"]["sha256"]
    for action, ours in ((AuditAction.ACTIVATE, False), (AuditAction.BACKUP_RESTORED, True)):
        AuditRepository().log(action, "DatabaseBackup", "x", details={"sha256": fingerprint})
        assert BackupService().get_backup_health(backup_dir=folder).has_backup is ours


def test_the_number_of_queries_does_not_depend_on_the_copies(db_session, test_engine, tmp_path, monkeypatch):
    """O Painel Inicial lê a situação das cópias a cada abertura."""
    folder, statements = tmp_path / "copias", []

    def note(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    for number in range(3):
        _copy(monkeypatch, folder, f"daqui_{number}", number)
        event.listen(test_engine, "before_cursor_execute", note)
        try:
            assert BackupService().get_backup_health(backup_dir=folder).backups_count == number + 1
        finally:
            event.remove(test_engine, "before_cursor_execute", note)
        assert len(statements) == 1
        statements.clear()


def test_after_a_real_rejoin_the_copy_of_the_old_data_is_not_ours(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch  # noqa: F811
):
    """A readesão troca os dados pelos da Sede e mantém a auditoria da estação."""
    rejoin_tests._rotated(db_session, stations, monkeypatch, tmp_path)
    rejoin_tests._rejoin(stations, monkeypatch, rejoin_tests._issue(stations, tmp_path), tmp_path)
    station = sessionmaker(bind=stations["p_session"].get_bind())
    monkeypatch.setattr(backup_module, "get_session_factory", lambda: station)
    assert len(list((tmp_path / "backups").glob("*.coopera-backup"))) == 1
    assert _summary(BackupService().get_backup_health(backup_dir=tmp_path / "backups")) == (False, True, None, 0, 1)


def test_a_copy_made_after_the_join_is_ours(db_session, tmp_path, monkeypatch):
    folder = tmp_path / "copias"
    _copy(monkeypatch, folder, "antes", 1)
    for outcome in ("JOIN_PACKAGE_ISSUED", "JOIN_PACKAGE_ACCEPTED"):
        ours = BackupService().get_backup_health(backup_dir=folder)
        assert ours.has_backup is True  # só a adesão aceita troca os dados
        AuditRepository().log(AuditAction.UPDATE, SPOKE_JOIN_AUDIT_ENTITY, "x", details={"event": outcome})
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (False, True, None, 0, 1)
    _copy(monkeypatch, folder, "depois", 0)
    assert _summary(BackupService().get_backup_health(backup_dir=folder)) == (True, False, _days_ago(0), 1, 1)


# ------------------------------------------------------------------ o que as telas dizem
def test_the_copies_screen_says_whose_the_copies_are(qapp, db_session, monkeypatch, standard_folder):
    services = build_application_services()
    _from_another_computer(monkeypatch, standard_folder, "outra", 1)
    view = BackupView(services.backup_service, services.restore_coordinator)
    view.refresh()
    shown = view.backup_health_label.text()
    assert shown.startswith("Situação: nenhuma cópia reconhecida dos dados atuais deste computador.")
    assert "pode ser de outro computador" in shown  # possibilidade: a causa certa nem sempre dá para saber

    _copy(monkeypatch, standard_folder, "daqui", 9)
    view.refresh()
    assert "última cópia dos dados atuais deste computador há 9 dias" in view.backup_health_label.text()
    _copy(monkeypatch, standard_folder, "daqui_hoje", 0)
    view.refresh()
    assert "em dia" in view.backup_health_label.text()


def test_the_home_screen_asks_for_a_copy_of_this_computer(qapp, db_session, monkeypatch, standard_folder):
    services = build_application_services()
    MemberService().create_member(MemberCreateDTO(name="Raimunda Fictícia", community="Ramal 1"))
    _from_another_computer(monkeypatch, standard_folder, "outra", 1)
    view = DashboardView(services.dashboard_service)
    view.refresh()
    assert view.alerts_label.text().startswith("Backup: nenhuma cópia reconhecida dos dados atuais deste computador.")
