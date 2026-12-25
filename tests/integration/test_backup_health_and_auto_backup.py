# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes do Incremento 101: Aviso de Backup Desatualizado e Backup Automático com Retenção.

Cobre:
- BackupService.get_backup_health: RBAC (BACKUP_CREATE), sem backup, backup recente e backup antigo (> 7 dias);
- BackupService.create_auto_backup_if_stale: cria apenas quando desatualizado e aplica retenção sem apagar backups manuais;
- DashboardService + DashboardView: alerta de backup desatualizado respeita RBAC, aparece quando há dados sem backup recente e some após criar backup.
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import MemberCreateDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import UserRole
from coopera.presentation.views.backup_view import BackupView
from coopera.presentation.views.dashboard_view import DashboardView


def test_backup_health_requires_permission_and_detects_missing_fresh_and_stale(test_engine, tmp_path):
    svcs = build_application_services()
    bdir = tmp_path / "backups"
    bdir.mkdir()

    consulta = UserDTO(
        id="u-consulta-bkp",
        username="consulta",
        full_name="Usuário Consulta",
        role=UserRole.CONSULTA,
        is_active=True,
    )
    with SessionContext.scope_user(consulta), pytest.raises(PermissionDeniedError):
        svcs.backup_service.get_backup_health(backup_dir=bdir)

    # Sem backups -> is_stale=True
    h0 = svcs.backup_service.get_backup_health(backup_dir=bdir, reference_date=date(2026, 12, 8))
    assert h0.has_backup is False
    assert h0.is_stale is True
    assert h0.last_backup_date is None

    # Cria backup recente -> is_stale=False
    meta = svcs.backup_service.create_backup(destination_dir=bdir)
    today = date.today()
    h1 = svcs.backup_service.get_backup_health(backup_dir=bdir, reference_date=today)
    assert h1.has_backup is True
    assert h1.is_stale is False
    assert h1.days_since_last_backup == 0
    assert h1.backups_count == 1

    # Simula backup com 10 dias de idade -> is_stale=True
    old_ts = (datetime.now(UTC) - timedelta(days=10)).timestamp()
    os.utime(meta.file_path, (old_ts, old_ts))
    h2 = svcs.backup_service.get_backup_health(backup_dir=bdir, reference_date=today, stale_days=7)
    assert h2.has_backup is True
    assert h2.is_stale is True
    assert h2.days_since_last_backup is not None and h2.days_since_last_backup >= 9


def test_auto_backup_if_stale_creates_skips_when_fresh_and_preserves_manual_backups(test_engine, tmp_path):
    svcs = build_application_services()
    bdir = tmp_path / "auto_backups"
    bdir.mkdir()

    # Backup manual antigo (15 dias) -> NÃO pode ser apagado pela retenção automática
    manual = svcs.backup_service.create_backup(
        destination_dir=bdir,
        custom_filename="backup_manual_diretoria.coopera-backup",
    )
    old_ts = (datetime.now(UTC) - timedelta(days=15)).timestamp()
    os.utime(manual.file_path, (old_ts, old_ts))

    # 1ª chamada: está desatualizado -> cria auto_backup
    created_1 = svcs.backup_service.create_auto_backup_if_stale(
        destination_dir=bdir,
        stale_days=7,
        max_auto_backups=2,
    )
    assert created_1 is not None
    assert Path(created_1.file_path).name.startswith("auto_backup_")

    # 2ª chamada imediata: já está em dia -> não duplica
    skipped = svcs.backup_service.create_auto_backup_if_stale(
        destination_dir=bdir,
        stale_days=7,
        max_auto_backups=2,
    )
    assert skipped is None

    # Cria mais 2 auto-backups antigos fictícios para testar retenção (max_auto_backups=2)
    for idx, days_ago in enumerate((12, 11), start=1):
        name = f"auto_backup_2026010{idx}_000000.coopera-backup"
        f = Path(svcs.backup_service.create_backup(destination_dir=bdir, custom_filename=name).file_path)
        f.write_bytes(b"old")  # estragada depois de feita aqui
        ts = (datetime.now(UTC) - timedelta(days=days_ago)).timestamp()
        os.utime(f, (ts, ts))

    # Envelhece created_1 para forçar nova execução com retenção
    os.utime(created_1.file_path, (old_ts, old_ts))
    created_2 = svcs.backup_service.create_auto_backup_if_stale(
        destination_dir=bdir,
        stale_days=7,
        max_auto_backups=2,
    )
    assert created_2 is not None
    auto_files = list(bdir.glob("auto_backup_*.coopera-backup"))
    assert len(auto_files) == 2
    assert Path(manual.file_path).exists()


def _clear_test_backups_dir() -> None:
    if config.backups_dir.is_dir():
        for entry in config.backups_dir.glob("*.coopera-backup"):
            entry.unlink(missing_ok=True)


def test_dashboard_backup_alert_respects_rbac_and_clears_after_backup(test_engine):
    QApplication.instance() or QApplication([])
    _clear_test_backups_dir()
    svcs = build_application_services()
    svcs.member_service.create_member(MemberCreateDTO(name="Cooperado Backup", community="Comunidade"))

    # TECNICO não tem BACKUP_CREATE -> backup_health é None
    tecnico = UserDTO(
        id="u-tec-bkp",
        username="tecnico",
        full_name="Técnico",
        role=UserRole.TECNICO,
        is_active=True,
    )
    with SessionContext.scope_user(tecnico):
        m_tec = svcs.dashboard_service.get_metrics()
        assert m_tec.backup_health is None

    # Admin com dados e sem backup -> banner exibe aviso de Backup
    view = DashboardView(svcs.dashboard_service)
    view.resize(736, 548)
    view.show()
    view.refresh()
    QApplication.processEvents()

    assert view.alerts_box.isVisible()
    assert "Backup:" in view.alerts_label.text()

    # Após criar backup na pasta padrão -> aviso de backup desaparece
    svcs.backup_service.create_backup(destination_dir=config.backups_dir)
    view.refresh()
    QApplication.processEvents()
    assert "Backup:" not in view.alerts_label.text()
    assert not view.alerts_box.isVisible()
    view.close()


def test_quick_backup_button_in_dashboard_and_backup_view(test_engine, monkeypatch):
    QApplication.instance() or QApplication([])
    _clear_test_backups_dir()
    svcs = build_application_services()
    svcs.member_service.create_member(MemberCreateDTO(name="Cooperado Quick", community="Sede"))

    # 1. DashboardView exibe btn_quick_backup quando backup está desatualizado e emite sinal
    dash = DashboardView(svcs.dashboard_service)
    dash.resize(736, 548)
    dash.show()
    dash.refresh()
    QApplication.processEvents()

    assert hasattr(dash, "btn_quick_backup")
    assert dash.btn_quick_backup.accessibleName()
    assert dash.btn_quick_backup.isVisible()

    triggered: list[bool] = []
    dash.action_quick_backup.connect(lambda: triggered.append(True))
    dash.btn_quick_backup.click()
    assert triggered == [True]

    # 2. BackupView exibe saúde do backup e executa Backup Rápido sem duplicar
    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, title, text, *a, **k: infos.append((title, text)) or QMessageBox.StandardButton.Ok),
    )

    bkp_view = BackupView(svcs.backup_service, svcs.restore_coordinator)
    bkp_view.resize(736, 548)
    bkp_view.show()
    bkp_view.refresh()
    QApplication.processEvents()

    assert hasattr(bkp_view, "backup_health_label")
    assert hasattr(bkp_view, "btn_quick_backup")
    assert bkp_view.btn_quick_backup.accessibleName()
    assert "nenhuma cópia" in bkp_view.backup_health_label.text().lower()

    # 1º clique -> cria backup rápido e atualiza status para "em dia"
    bkp_view.btn_quick_backup.click()
    QApplication.processEvents()
    assert len(infos) == 1
    assert "em dia" in bkp_view.backup_health_label.text().lower()

    # 2º clique imediato -> informa que já está atualizado (não duplica)
    bkp_view.btn_quick_backup.click()
    QApplication.processEvents()
    assert len(infos) == 2
    assert "já está" in infos[1][1].lower() or "em dia" in infos[1][1].lower()

    # Dashboard agora oculta btn_quick_backup após atualização
    dash.refresh()
    QApplication.processEvents()
    assert dash.btn_quick_backup.isHidden()
    assert not dash.btn_quick_backup.isVisible()

    bkp_view.close()
    dash.close()
