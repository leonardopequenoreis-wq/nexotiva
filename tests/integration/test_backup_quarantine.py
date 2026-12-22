# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Quarentena de recuperação dentro do backup (decisão do responsável pelo produto em 4/12/2026).

O backup leva as cópias guardadas das devoluções; a restauração as recoloca na pasta da
quarentena, só acrescentando, antes de trocar o banco.
"""

import hashlib
import json
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.backup_service import expected_quarantine_digests
from coopera.application.session_context import SessionContext
from coopera.application.sync.management_service import SyncManagementService
from coopera.domain.backup_exceptions import InvalidBackupArchiveError
from coopera.infrastructure.backup.archive import BackupArchive
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import AuditLogModel
from tests.integration import test_generation_rotation as rotation_tests
from tests.integration import test_recovery_apply as apply_tests

stations = apply_tests.stations
quarantine_dir = apply_tests.quarantine_dir


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _guarded(db_session, st, monkeypatch, tmp_path, quarantine_dir):
    rotation_tests._diverged(db_session, st, monkeypatch, tmp_path)
    files = sorted(quarantine_dir.glob("*.coopera-data"))
    assert len(files) == 1 and files[0].stem == _sha(files[0])
    return files[0]


def _rewrite(src, dst, *, add=None, drop=(), metadata=None):
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename in drop:
                continue
            data = zin.read(info.filename)
            if info.filename == "metadata.json" and metadata is not None:
                data = json.dumps(metadata(json.loads(data))).encode("utf-8")
            zout.writestr(info.filename, data)
        for name, data in (add or {}).items():
            zout.writestr(name, data)
    return dst


def _restore(restore_coordinator, db_session, path, **kwargs):
    operator = SessionContext.get_current_user()
    db_session.close()
    result = restore_coordinator.restore_backup(path, **kwargs)
    SessionContext.set_current_user(operator)
    return result


def test_backup_carries_quarantine_and_restore_puts_it_back(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch, backup_service, restore_coordinator
):
    st = stations
    stored = _guarded(db_session, st, monkeypatch, tmp_path, quarantine_dir)
    content = stored.read_bytes()
    before = st["r"].get_recovery_coverage()
    assert before.damaged_quarantine_packages == 0 and before.quarantined_sequences == (2,)

    backup = backup_service.create_backup(destination_dir=tmp_path / "backups")
    with zipfile.ZipFile(backup.file_path) as zf:
        metadata = json.loads(zf.read("metadata.json"))
        assert f"quarantine-{stored.stem}.coopera-data" in zf.namelist()
    assert metadata["recovery_quarantine"] == {
        "files": [{"sha256": stored.stem, "size_bytes": len(content)}], "skipped_damaged": 0,
    }
    assert BackupService_origin_ok(metadata)

    # A pasta se perde (outro computador, disco trocado): sem as cópias, a recuperação fica travada.
    stored.unlink()
    assert st["r"].get_recovery_coverage().damaged_quarantine_packages == 1

    result = _restore(restore_coordinator, db_session, backup.file_path)
    assert result.success and result.quarantine_copies_in_backup == 1 and result.quarantine_copies_restored == 1
    assert stored.read_bytes() == content
    with Session(DatabaseManager.get_engine()) as session:
        coverage = SyncManagementService(session, st["r"]._keystore).get_recovery_coverage()
        assert coverage.damaged_quarantine_packages == 0 and coverage.quarantined_sequences == (2,)
        rows = session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "DatabaseBackup")).all()
        restored = [json.loads(row.details_json) for row in rows if "recovery_quarantine" in row.details_json]
        assert restored[-1]["recovery_quarantine"] == {
            "placed": 1, "already_present": 0, "repaired": 0, "in_backup": 1,
        }


def BackupService_origin_ok(metadata):  # noqa: N802 - legível no teste
    from coopera.application.restore_coordinator import RestoreCoordinator

    return RestoreCoordinator.verify_backup_origin(metadata)


def test_restore_keeps_present_copy_and_repairs_damaged_one_without_deleting(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch, backup_service, restore_coordinator
):
    st = stations
    stored = _guarded(db_session, st, monkeypatch, tmp_path, quarantine_dir)
    content = stored.read_bytes()
    backup = backup_service.create_backup(destination_dir=tmp_path / "backups")

    # Cópia presente e igual: fica como está.
    result = _restore(restore_coordinator, db_session, backup.file_path)
    assert result.quarantine_copies_in_backup == 1 and result.quarantine_copies_restored == 0
    assert stored.read_bytes() == content

    # Cópia com o mesmo nome e conteúdo diferente: é guardada de lado e a boa volta.
    stored.write_bytes(b"conteudo danificado")
    result = _restore(restore_coordinator, db_session, backup.file_path)
    assert result.quarantine_copies_restored == 1 and stored.read_bytes() == content
    aside = list(quarantine_dir.glob(f"{stored.name}.danificada-*"))
    assert len(aside) == 1 and aside[0].read_bytes() == b"conteudo danificado"


def test_damaged_copy_is_left_out_of_backup_and_counted(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch, backup_service
):
    st = stations
    stored = _guarded(db_session, st, monkeypatch, tmp_path, quarantine_dir)
    stored.write_bytes(b"danificada")
    (quarantine_dir / "anotacoes.txt").write_text("arquivo alheio", encoding="utf-8")
    backup = backup_service.create_backup(destination_dir=tmp_path / "backups")
    with zipfile.ZipFile(backup.file_path) as zf:
        metadata = json.loads(zf.read("metadata.json"))
        assert sorted(zf.namelist()) == ["database.sqlite", "metadata.json"]
    assert metadata["recovery_quarantine"] == {"files": [], "skipped_damaged": 1}


def test_copy_not_listed_in_signed_manifest_is_refused_and_nothing_placed(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch, backup_service, restore_coordinator
):
    st = stations
    stored = _guarded(db_session, st, monkeypatch, tmp_path, quarantine_dir)
    backup = backup_service.create_backup(destination_dir=tmp_path / "backups")
    stored.unlink()
    extra = b"copia sem registro"
    forged = _rewrite(backup.file_path, tmp_path / "forjado.coopera-backup",
                      add={f"quarantine-{hashlib.sha256(extra).hexdigest()}.coopera-data": extra})
    BackupArchive.validate_structure(forged)  # estrutura aceitável; o manifesto assinado é que recusa
    with pytest.raises(InvalidBackupArchiveError, match="não conferem com o manifesto"):
        _restore(restore_coordinator, db_session, forged)
    assert list(quarantine_dir.glob("*")) == []

    # Cópia listada mas ausente no pacote também é recusada.
    missing = _rewrite(backup.file_path, tmp_path / "sem-copia.coopera-backup",
                       drop={f"quarantine-{stored.stem}.coopera-data"})
    with pytest.raises(InvalidBackupArchiveError, match="não conferem com o manifesto"):
        _restore(restore_coordinator, db_session, missing)
    assert list(quarantine_dir.glob("*")) == []


def test_copy_whose_content_does_not_match_its_name_is_refused(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch, backup_service, restore_coordinator
):
    st = stations
    stored = _guarded(db_session, st, monkeypatch, tmp_path, quarantine_dir)
    backup = backup_service.create_backup(destination_dir=tmp_path / "backups")
    stored.unlink()
    name = f"quarantine-{stored.stem}.coopera-data"
    swapped = _rewrite(backup.file_path, tmp_path / "trocado.coopera-backup", drop={name},
                       add={name: b"outro conteudo"})
    with pytest.raises(InvalidBackupArchiveError, match="SHA-256"):
        _restore(restore_coordinator, db_session, swapped)
    assert list(quarantine_dir.glob("*")) == []


def test_archive_structure_rules_for_quarantine_members(tmp_path):
    db = tmp_path / "db.sqlite"
    db.write_bytes(b"x")
    good = tmp_path / ("a" * 64 + ".coopera-data")
    good.write_bytes(b"conteudo")
    package = BackupArchive.create_package(db, {"k": 1}, tmp_path / "ok.coopera-backup", [("a" * 64, good)])
    BackupArchive.validate_structure(package)
    assert BackupArchive.quarantine_digests(package) == {"a" * 64}
    for bad in ("quarantine-ABC.coopera-data", "quarentena.coopera-data", "quarantine-" + "a" * 63 + ".coopera-data"):
        forged = _rewrite(package, tmp_path / "ruim.coopera-backup", add={bad: b"x"})
        with pytest.raises(InvalidBackupArchiveError, match="Estrutura do pacote inválida"):
            BackupArchive.validate_structure(forged)
        forged.unlink()
    missing_db = _rewrite(package, tmp_path / "sem-banco.coopera-backup", drop={"database.sqlite"})
    with pytest.raises(InvalidBackupArchiveError):
        BackupArchive.validate_structure(missing_db)


def test_zip_entry_limits_stay_strict_by_default_and_cap_backup_copies(tmp_path):
    """Pacotes de sincronização seguem com 2 entradas; o backup aceita no máximo 1.000 cópias."""
    from coopera.infrastructure.backup.archive import MAX_QUARANTINE_MEMBERS
    from coopera.infrastructure.zip_layout import ZipBudgetError, open_bounded_zip

    three = tmp_path / "tres.zip"
    with zipfile.ZipFile(three, "w") as zf:
        for name in ("a", "b", "c"):
            zf.writestr(name, b"x")
    with pytest.raises(ZipBudgetError, match="diretório ZIP excede"):
        with open_bounded_zip(three, 10_000):
            pass
    with open_bounded_zip(three, 10_000, max_entries=3) as zf:
        assert len(zf.namelist()) == 3

    db = tmp_path / "db.sqlite"
    db.write_bytes(b"x")
    many = tmp_path / "muitas.coopera-backup"
    with zipfile.ZipFile(many, "w") as zf:
        zf.writestr("metadata.json", b"{}")
        zf.write(db, arcname="database.sqlite")
        for index in range(MAX_QUARANTINE_MEMBERS + 1):
            zf.writestr(f"quarantine-{index:064x}.coopera-data", b"")
    with pytest.raises(Exception, match=r"excede|demais"):
        BackupArchive.validate_structure(many)


def test_manifest_without_quarantine_section_means_no_copies():
    assert expected_quarantine_digests({}) == set()
    assert expected_quarantine_digests({"recovery_quarantine": {"files": [], "skipped_damaged": 0}}) == set()
    for bad in ({"recovery_quarantine": []}, {"recovery_quarantine": {"files": [{"sha256": "x"}]}},
                {"recovery_quarantine": {"files": [{"sha256": "a" * 64}, {"sha256": "a" * 64}]}}):
        with pytest.raises(InvalidBackupArchiveError):
            expected_quarantine_digests(bad)
