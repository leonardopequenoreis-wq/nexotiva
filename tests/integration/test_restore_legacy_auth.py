# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Compatibilidade e invalidação de sessão na troca física do banco."""

import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import MemberCreateDTO
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.exceptions import UnauthenticatedError
from coopera.infrastructure.backup.archive import BackupArchive
from coopera.infrastructure.backup.validator import BackupValidator
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    get_current_schema_revision,
)


@pytest.mark.parametrize("legacy", [False, True])
def test_restore_keeps_data_and_invalidates_previous_authentication(test_engine, tmp_path, backup_service, restore_coordinator, legacy):
    services = build_application_services()
    password = "Senha-Sintetica!2026"
    previous_user = services.auth_service.bootstrap_first_admin(
        username="operador", full_name="Operador sintético", password=password,
    )
    member = services.member_service.create_member(MemberCreateDTO(name="Cooperado sintético"))
    with closing(sqlite3.connect(test_engine.url.database)) as conn:
        old_generation = conn.execute("SELECT session_generation FROM users WHERE id = ?", (previous_user.id,)).fetchone()[0]
    backup = backup_service.create_backup()
    path = Path(backup.file_path)
    if legacy:
        metadata, copied_db = BackupArchive.extract_package(path, tmp_path / "previous%fixture")
        command.downgrade(get_alembic_config(f"sqlite:///{copied_db.as_posix()}"), config.sync.schema_version)
        metadata["schema_version"] = config.sync.schema_version
        metadata["database"]["sha256"] = BackupValidator.calculate_sha256(copied_db)
        metadata.pop("integrity", None)
        path = BackupArchive.create_package(copied_db, metadata, tmp_path / "legacy.coopera-backup")
    with zipfile.ZipFile(path) as archive:
        original_metadata = archive.read("metadata.json")

    metadata, digest = restore_coordinator.inspect_backup_with_digest(path)
    SessionContext.set_current_user(previous_user)  # S03 (Inc 155): a senha é conferida na base
    result = restore_coordinator.restore_backup(
        path, allow_unverified_origin=legacy, expected_archive_sha256=digest,
        expected_db_sha256=metadata["database"]["sha256"],
        operator_password=password if legacy else None,
    )

    assert result.success
    assert get_current_schema_revision(db_url=str(test_engine.url)) == config.schema_version
    with closing(sqlite3.connect(test_engine.url.database)) as conn:
        generation = conn.execute("SELECT session_generation FROM users WHERE id = ?", (previous_user.id,)).fetchone()[0]
    assert generation not in {"legacy", old_generation}
    SessionContext.set_current_user(previous_user)
    with pytest.raises(UnauthenticatedError):
        SessionContext.get_current_user()
    services = build_application_services()
    services.auth_service.login("operador", password)
    assert [record.id for record in services.member_service.list_members()] == [member.id]
    with zipfile.ZipFile(path) as archive:
        assert archive.read("metadata.json") == original_metadata
