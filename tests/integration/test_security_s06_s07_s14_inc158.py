# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 158: achados S06, S07, S14 e ``PRAGMA synchronous`` da auditoria de segurança de 11/12/2026.

* S14: a validação do SQLite restaurado confere triggers e views antes de ler qualquer tabela,
  com ``trusted_schema`` desligado; manifesto aninhado demais vira erro de validação limpo.
* S06: a lista de backups lê só ``metadata.json``, sem descompactar o banco.
* S07: a adesão revalida "lançamentos só desta estação" já com a base travada; a quarentena lê
  o arquivo por um único descritor com limite e grava a cópia por nome temporário exclusivo.
* Durabilidade: ``PRAGMA synchronous=FULL`` explícito em toda conexão.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.sync import local_mutation_coordinator as coordinator_module
from coopera.application.sync import management_service as management_module
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.spoke_join import SpokeJoinImporter, read_join_package
from coopera.domain.backup_exceptions import CorruptDatabaseError
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.backup.archive import BackupArchive
from coopera.infrastructure.backup.validator import BackupValidator
from coopera.infrastructure.database import connection as connection_module
from coopera.infrastructure.database.models import CollectionPointModel, SyncDatasetMetadataModel
from tests.integration import test_recovery_quarantine as _quarantine
from tests.integration import test_spoke_join as _join

join = _join.join
stations = _quarantine.stations
quarantine_dir = _quarantine.quarantine_dir


def _deep(levels: int) -> dict:
    value: dict = {"fim": 1}
    for _ in range(levels):
        value = {"a": value}
    return value


def _traced_connect(monkeypatch, log: list[str]):
    real_connect = sqlite3.connect

    def connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(log.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(sqlite3.dbapi2, "connect", connect)  # o SQLAlchemy usa o dbapi2


def _db_with_view(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE members (id TEXT, deleted_at TEXT)")
        conn.execute("CREATE VIEW alembic_version AS SELECT 'x' AS version_num")
    conn.close()


# --- S14: validação do SQLite -------------------------------------------------------------


def test_sqlite_validation_rejects_views_before_reading_any_table(tmp_path, monkeypatch):
    db = tmp_path / "adulterado.sqlite"
    _db_with_view(db)
    log: list[str] = []
    _traced_connect(monkeypatch, log)
    with pytest.raises(CorruptDatabaseError, match="não autorizados"):
        BackupValidator.validate_sqlite_database(db)
    executed = " | ".join(log).lower()
    assert "trusted_schema" in executed
    assert "from alembic_version" not in executed
    assert "integrity_check" not in executed
    first_master = next(i for i, sql in enumerate(log) if "sqlite_master" in sql)
    first_trusted = next(i for i, sql in enumerate(log) if "trusted_schema" in sql.lower())
    assert first_trusted < first_master


def test_deeply_nested_manifest_is_a_clean_validation_error():
    with pytest.raises(ValidationError, match="aninhad"):
        jcs_canonical_bytes({"x": _deep(5000)})
    assert jcs_canonical_bytes({"x": _deep(50)})  # profundidade normal segue funcionando


def test_join_package_with_deep_manifest_is_refused_before_hmac(join, tmp_path):
    issued = _join._issue(join, tmp_path)
    manifest, payload = read_join_package(issued.package_path)
    manifest["extra"] = _deep(5000)
    with pytest.raises(ValidationError, match="aninhad"):
        SpokeJoinImporter.authenticate(manifest, payload, issued.join_code, _join.NEW)


# --- S06: lista de backups -----------------------------------------------------------------


def test_backup_list_reads_only_metadata(backup_service, tmp_path, monkeypatch):
    backup_dir = tmp_path / "backups"
    created = backup_service.create_backup(destination_dir=backup_dir)
    (backup_dir / "lixo.coopera-backup").write_bytes(b"isto nao e zip")

    def never_extract(*_args, **_kwargs):
        raise AssertionError("a lista de backups não deve descompactar o banco")

    monkeypatch.setattr(BackupArchive, "extract_package", never_extract)
    listed = backup_service.list_available_backups(backup_dir)

    assert [item.file_name for item in listed] == [Path(created.file_path).name]
    assert listed[0].sha256_hash == created.sha256_hash
    assert listed[0].schema_version == created.schema_version


def test_read_metadata_refuses_oversized_metadata(backup_service, tmp_path, monkeypatch):
    from coopera.domain.backup_exceptions import ZipSecurityError
    from coopera.infrastructure.backup import archive as archive_module

    created = backup_service.create_backup(destination_dir=tmp_path / "backups")
    assert BackupArchive.read_metadata(created.file_path)["database"]["sha256"] == created.sha256_hash
    monkeypatch.setattr(archive_module, "MAX_METADATA_BYTES", 10)
    with pytest.raises(ZipSecurityError):
        BackupArchive.read_metadata(created.file_path)


# --- S07: adesão revalida sob a trava; quarentena lê e grava com segurança ------------------


def test_join_rechecks_station_local_data_after_taking_the_lock(join, tmp_path, monkeypatch):
    st = join
    issued = _join._issue(st, tmp_path)
    real_acquire = coordinator_module.LocalSyncMutationCoordinator.acquire_begin_immediate
    bind = st["n_session"].get_bind()

    def acquire_after_concurrent_write(self):
        # Outro processo grava um lançamento só desta estação entre a 1ª conferência e a trava.
        with Session(bind) as other:
            other.add(CollectionPointModel(id="ponto-concorrente", name="Ponto sintético", community="Gleba"))
            other.commit()
        monkeypatch.setattr(coordinator_module.LocalSyncMutationCoordinator, "acquire_begin_immediate", real_acquire)
        return real_acquire(self)

    monkeypatch.setattr(
        coordinator_module.LocalSyncMutationCoordinator, "acquire_begin_immediate", acquire_after_concurrent_write
    )
    with pytest.raises(ValidationError, match="entrar ou readerir"):
        _join._accept(st, monkeypatch, issued)
    n = st["n_session"]
    n.expire_all()
    assert n.scalar(select(func.count()).select_from(SyncDatasetMetadataModel)) == 0
    assert st["n_keys"]._store == {}


def _returned_package(db_session, st, monkeypatch, tmp_path) -> Path:
    template = _quarantine._template(db_session, st["r_id"])
    _quarantine._into_inbox(st["p_session"], template)
    _quarantine._into_inbox(st["p_session"], _quarantine._forge(template, 2, label="2"))
    _quarantine._block(db_session, st["generation"])
    return _quarantine._ask_events(st, monkeypatch, tmp_path)


def test_quarantine_reads_with_one_bounded_descriptor(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    package = _returned_package(db_session, st, monkeypatch, tmp_path)
    size = package.stat().st_size

    def no_read_bytes(self):
        raise AssertionError("a quarentena deve ler por um único descritor com limite")

    read_sizes: list[int] = []
    real_open = Path.open

    class _Spy:
        def __init__(self, stream):
            self._stream = stream

        def read(self, size=-1):
            read_sizes.append(size)
            return self._stream.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._stream.close()

    def spy_open(self, *args, **kwargs):
        stream = real_open(self, *args, **kwargs)
        return _Spy(stream) if self == package else stream

    monkeypatch.setattr(Path, "read_bytes", no_read_bytes)
    monkeypatch.setattr(Path, "open", spy_open)
    monkeypatch.setattr(management_module, "MAX_PACKAGE_ARCHIVE_BYTES", size - 1)
    with pytest.raises(ValidationError, match="excede o tamanho máximo"):
        st["r"].quarantine_recovery_events(peer_id=_quarantine.PEER, package_path=package)
    assert not quarantine_dir.exists() or not any(quarantine_dir.iterdir())
    assert read_sizes and all(0 <= n <= size for n in read_sizes)  # nunca "leia tudo"

    monkeypatch.setattr(Path, "open", real_open)
    monkeypatch.setattr(management_module, "MAX_PACKAGE_ARCHIVE_BYTES", size)
    result = st["r"].quarantine_recovery_events(peer_id=_quarantine.PEER, package_path=package)
    assert result.classification.recovered_sequences == (2,)


def test_quarantine_copy_does_not_use_a_predictable_temporary_name(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    package = _returned_package(db_session, st, monkeypatch, tmp_path)
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    quarantine_dir.mkdir(parents=True)
    (quarantine_dir / f"{digest}.tmp").mkdir()  # nome previsível já ocupado

    result = st["r"].quarantine_recovery_events(peer_id=_quarantine.PEER, package_path=package)

    stored = quarantine_dir / f"{digest}.coopera-data"
    assert result.package_sha256 == digest
    assert stored.read_bytes() == package.read_bytes()
    assert sorted(p.name for p in quarantine_dir.iterdir()) == sorted([stored.name, f"{digest}.tmp"])


def test_quarantine_failed_copy_leaves_no_temporary_file(
    db_session, stations, quarantine_dir, tmp_path, monkeypatch
):
    st = stations
    package = _returned_package(db_session, st, monkeypatch, tmp_path)

    def replace_fails(*_args, **_kwargs):
        raise OSError("disco cheio (simulado)")

    monkeypatch.setattr(management_module.os, "replace", replace_fails)
    with pytest.raises(OSError, match="simulado"):
        st["r"].quarantine_recovery_events(peer_id=_quarantine.PEER, package_path=package)
    assert list(quarantine_dir.iterdir()) == []


# --- Durabilidade ---------------------------------------------------------------------------


def test_every_connection_sets_synchronous_full(tmp_path, monkeypatch):
    log: list[str] = []
    _traced_connect(monkeypatch, log)
    engine = connection_module.create_db_engine(f"sqlite:///{(tmp_path / 'sintetica.db').as_posix()}")
    try:
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA synchronous").scalar() == 2
    finally:
        engine.dispose()
    assert any(sql.replace(" ", "").upper() == "PRAGMASYNCHRONOUS=FULL" for sql in log)
