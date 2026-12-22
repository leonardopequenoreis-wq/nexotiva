# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de integração da Etapa 5 (NEX-BRAND-001): compatibilidade retroativa e fechamento PEND-008."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from alembic import command
from PySide6.QtWidgets import QApplication

from coopera.application.backup_service import BackupService
from coopera.application.restore_coordinator import RestoreCoordinator
from coopera.config import config
from coopera.domain.entities import Member
from coopera.infrastructure.backup.archive import BackupArchive
from coopera.infrastructure.backup.validator import BackupValidator
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
)
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.presentation.components.sidebar import Sidebar
from coopera.presentation.dialogs.about_dialog import AboutDialog
from coopera.presentation.dialogs.initial_setup_dialog import InitialSetupDialog
from coopera.presentation.dialogs.login_dialog import LoginDialog


def test_dec04_display_name_decoupled_from_persistent_storage():
    """Garante DEC-04: exibição Nexotiva desacoplada da pasta/banco COOPERA."""
    assert config.app_name == "Nexotiva"
    assert config.app_subtitle == "Gestão Cooperativa Inteligente"
    assert config.historical_name == "COOPERA"
    assert config.paths.app_name == "COOPERA"
    assert config.paths.database_path.name.endswith(".db")


def test_nexotiva_ui_titles_and_about_dialog_branding():
    """Garante ausência de 'COOPERA' em títulos de diálogos e presença da nota histórica em Sobre."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _ = QApplication.instance() or QApplication([])

    about = AboutDialog()
    login = LoginDialog()
    setup = InitialSetupDialog()
    sidebar = Sidebar()

    try:
        assert "Nexotiva" in about.windowTitle()
        assert "COOPERA" not in about.windowTitle()
        assert login.windowTitle() == "Acesso ao Sistema"
        assert "COOPERA" not in login.windowTitle()
        assert setup.windowTitle() == "Configuração Inicial"
        assert "COOPERA" not in setup.windowTitle()
        assert "Nexotiva" in sidebar.btn_about.text()
    finally:
        about.close()
        login.close()
        setup.close()
        sidebar.close()
        about.deleteLater()
        login.deleteLater()
        setup.deleteLater()
        sidebar.deleteLater()


def _real_admin_for_unverified_restore() -> str:
    """S03 (Inc 155): cópia sem assinatura local exige a senha de um operador gravado na base."""
    from coopera.application.dtos import UserCreateDTO
    from coopera.application.session_context import SessionContext
    from coopera.application.user_service import UserService
    from coopera.domain.value_objects import UserRole

    password = "senha-da-restauracao-12345"
    with SessionContext.system_scope():
        user = UserService().create_user(
            UserCreateDTO(
                username="admin.restauracao", full_name="Administrador da restauração",
                password=password, role=UserRole.ADMINISTRADOR, must_change_password=False,
            )
        )
    SessionContext.set_current_user(user)
    return password


def test_pend008_restore_e2e_backup_revision_008_into_009_staging(
    backup_service: BackupService,
    restore_coordinator: RestoreCoordinator,
    member_repo,
    tmp_path: Path,
):
    """PEND-008: valida restauração ponta a ponta (E2E) de backup .coopera-backup revisão 008 em staging 009."""
    # 1. Criar registro verificável e gerar backup base
    original = member_repo.add(
        Member(name="Maria da Castanha 008", community="Comunidade Rio Tapajos")
    )
    base_bkp = backup_service.create_backup(destination_dir=tmp_path / "base_bkp")

    # 2. Construir pacote .coopera-backup genuíno na revisão 008_auth_session_protection
    metadata, copied_db = BackupArchive.extract_package(
        Path(base_bkp.file_path), tmp_path / "extract_008"
    )
    command.downgrade(
        get_alembic_config(f"sqlite:///{copied_db.as_posix()}"),
        "008_auth_session_protection",
    )
    assert get_current_schema_revision(db_url=f"sqlite:///{copied_db.as_posix()}") == (
        "008_auth_session_protection"
    )
    metadata["schema_version"] = "008_auth_session_protection"
    metadata["database"]["sha256"] = BackupValidator.calculate_sha256(copied_db)
    metadata.pop("integrity", None)
    bkp_008_path = BackupArchive.create_package(
        copied_db, metadata, tmp_path / "legacy_008.coopera-backup"
    )
    assert bkp_008_path.is_file()

    # 3. Alterar a base ativa 009 (inserir intruso) e fechar sessão antes da restauração
    intruder = member_repo.add(Member(name="Intruso Pos-008", community="Belem"))
    assert member_repo.get_by_id(intruder.id) is not None
    operator_password = _real_admin_for_unverified_restore()
    member_repo.session.close()

    # 4. Inspecionar e restaurar ponta a ponta o backup 008 no staging ativo 009
    inspected_meta, archive_digest = restore_coordinator.inspect_backup_with_digest(bkp_008_path)
    assert inspected_meta["schema_version"] == "008_auth_session_protection"

    result = restore_coordinator.restore_backup(
        bkp_008_path,
        allow_unverified_origin=True,
        operator_password=operator_password,
        expected_archive_sha256=archive_digest,
        expected_db_sha256=inspected_meta["database"]["sha256"],
    )
    assert result.success is True
    assert Path(result.safety_snapshot_path).is_file()

    # 5. Validar upgrade automático para 009, integridade física SQLite e fidelidade dos dados
    active_db = restore_coordinator._active_db_path or DatabaseManager.get_active_db_path()
    assert get_current_schema_revision(db_url=f"sqlite:///{active_db.as_posix()}") == (
        config.schema_version
    )
    with sqlite3.connect(active_db) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    assert integrity == "ok"
    assert fk_errors == []

    fresh_repo = MemberRepository()
    restored = fresh_repo.get_by_id(original.id)
    assert restored is not None
    assert restored.name == "Maria da Castanha 008"
    assert fresh_repo.get_by_id(intruder.id) is None
