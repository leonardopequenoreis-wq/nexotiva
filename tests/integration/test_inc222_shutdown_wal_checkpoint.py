# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 222 — U0: ao sair, o banco é fechado com checkpoint e o ``coopera.db`` sozinho já contém os dados.

Achado do teste de usabilidade de 20/12/2026: depois de uma sessão inteira e de fechar a janela, uma
cópia apenas do ``coopera.db`` abria sem nenhum cooperado, venda ou lançamento; tudo estava no ``-wal``.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from coopera.infrastructure.database.connection import DatabaseManager, MaintenanceState


def _count_probe_rows_in_copy_without_wal(db_path: Path, tmp_path: Path) -> int | None:
    """Copia só o arquivo principal (sem -wal/-shm) e conta as linhas da tabela de prova."""
    copy = tmp_path / "somente_o_db.db"
    shutil.copyfile(db_path, copy)
    conn = sqlite3.connect(f"file:{copy.as_posix()}?mode=ro", uri=True)
    try:
        exists = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='u0_probe'"
        ).fetchone()[0]
        if not exists:
            return None
        return conn.execute("SELECT count(*) FROM u0_probe").fetchone()[0]
    finally:
        conn.close()


def _wal_size(db_path: Path) -> int:
    wal = db_path.with_name(db_path.name + "-wal")
    return wal.stat().st_size if wal.exists() else 0


def test_close_for_shutdown_folds_wal_into_main_file(test_engine, temp_db_path: Path, tmp_path: Path):
    with test_engine.begin() as conn:
        conn.execute(text("CREATE TABLE u0_probe (id INTEGER PRIMARY KEY, nome TEXT)"))
        conn.execute(text("INSERT INTO u0_probe (nome) VALUES ('cooperado de teste')"))

    # Controle: com a conexão do pool aberta, o dado está só no -wal.
    assert _wal_size(temp_db_path) > 0
    assert _count_probe_rows_in_copy_without_wal(temp_db_path, tmp_path) in (None, 0)

    assert DatabaseManager.close_for_shutdown() is True

    assert _wal_size(temp_db_path) == 0
    assert _count_probe_rows_in_copy_without_wal(temp_db_path, tmp_path) == 1
    assert DatabaseManager._engine is None


def test_checkpoint_reaches_main_file_even_with_another_connection_open(
    test_engine, temp_db_path: Path, tmp_path: Path
):
    """Com outra conexão aberta (ex.: esquecida por um worker), fechar o pool não basta: falta o checkpoint."""
    with test_engine.begin() as conn:
        conn.execute(text("CREATE TABLE u0_probe (id INTEGER PRIMARY KEY, nome TEXT)"))
        conn.execute(text("INSERT INTO u0_probe (nome) VALUES ('cooperado de teste')"))
    other = sqlite3.connect(str(temp_db_path))
    assert other.execute("SELECT count(*) FROM u0_probe").fetchone() == (1,)  # já leu; transação encerrada
    try:
        assert DatabaseManager.close_for_shutdown() is True
        assert _count_probe_rows_in_copy_without_wal(temp_db_path, tmp_path) == 1
    finally:
        other.close()


def test_checkpoint_reports_false_while_a_reader_blocks_it(test_engine, temp_db_path: Path):
    with test_engine.begin() as conn:
        conn.execute(text("CREATE TABLE u0_probe (id INTEGER PRIMARY KEY, nome TEXT)"))
        conn.execute(text("INSERT INTO u0_probe (nome) VALUES ('cooperado de teste')"))
    reader = sqlite3.connect(str(temp_db_path), isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM u0_probe").fetchone()  # leitura aberta segura o WAL
        assert DatabaseManager.close_for_shutdown() is False
        assert DatabaseManager._engine is None  # mesmo assim as conexões do aplicativo foram fechadas
    finally:
        reader.execute("COMMIT")
        reader.close()


def test_close_for_shutdown_does_nothing_during_restore(test_engine, temp_db_path: Path, tmp_path: Path):
    with test_engine.begin() as conn:
        conn.execute(text("CREATE TABLE u0_probe (id INTEGER PRIMARY KEY, nome TEXT)"))
        conn.execute(text("INSERT INTO u0_probe (nome) VALUES ('cooperado de teste')"))
    engine_before = DatabaseManager._engine
    DatabaseManager.set_maintenance_state(MaintenanceState.RESTORING)
    try:
        assert DatabaseManager.close_for_shutdown() is False
        assert DatabaseManager._engine is engine_before
        assert _wal_size(temp_db_path) > 0
    finally:
        DatabaseManager.set_maintenance_state(MaintenanceState.NORMAL)
    assert DatabaseManager.close_for_shutdown() is True


class _FakeApp:
    def __init__(self) -> None:
        self.exec_calls = 0

    def exec(self) -> int:
        self.exec_calls += 1
        return 7

    def styleSheet(self) -> str:  # noqa: N802
        return ""

    def setStyleSheet(self, _css: str) -> None:  # noqa: N802
        pass


class _FakeWindow:
    authenticate_result = True

    def __init__(self, services) -> None:
        self.services = services
        self.shown = False

    def authenticate_and_initialize(self) -> bool:
        return self.authenticate_result

    def show(self) -> None:
        self.shown = True


@pytest.mark.parametrize(("authenticated", "expected_code"), [(True, 7), (False, 0)])
def test_run_desktop_app_always_closes_database(monkeypatch, authenticated: bool, expected_code: int):
    import coopera.presentation.app as app_module

    calls: list[str] = []
    fake_app = _FakeApp()
    window_cls = type("Win", (_FakeWindow,), {"authenticate_result": authenticated})

    monkeypatch.setattr(app_module, "create_app", lambda: fake_app)
    monkeypatch.setattr(app_module, "is_first_installation", lambda: False)
    monkeypatch.setattr(app_module, "check_schema_compatibility", lambda: None)
    monkeypatch.setattr(app_module, "damaged_data_warning", lambda: None)
    monkeypatch.setattr(app_module, "build_application_services", lambda: object())
    monkeypatch.setattr(app_module, "_show_opening_notice", lambda _app: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(app_module, "MainWindow", window_cls)
    monkeypatch.setattr(app_module, "shutdown_database", lambda: calls.append("shutdown") or True)

    assert app_module.run_desktop_app() == expected_code
    assert calls == ["shutdown"]
    assert fake_app.exec_calls == (1 if authenticated else 0)


def test_run_desktop_app_closes_database_even_when_exec_raises(monkeypatch):
    import coopera.presentation.app as app_module

    calls: list[str] = []

    class _BoomApp(_FakeApp):
        def exec(self) -> int:
            raise RuntimeError("falha simulada no laço de eventos")

    monkeypatch.setattr(app_module, "create_app", lambda: _BoomApp())
    monkeypatch.setattr(app_module, "is_first_installation", lambda: False)
    monkeypatch.setattr(app_module, "check_schema_compatibility", lambda: None)
    monkeypatch.setattr(app_module, "damaged_data_warning", lambda: None)
    monkeypatch.setattr(app_module, "build_application_services", lambda: object())
    monkeypatch.setattr(app_module, "_show_opening_notice", lambda _app: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(app_module, "MainWindow", _FakeWindow)
    monkeypatch.setattr(app_module, "shutdown_database", lambda: calls.append("shutdown") or True)

    with pytest.raises(RuntimeError):
        app_module.run_desktop_app()
    assert calls == ["shutdown"]


def test_bootstrap_shutdown_database_delegates_to_manager(monkeypatch):
    from coopera.application import bootstrap

    monkeypatch.setattr(DatabaseManager, "close_for_shutdown", classmethod(lambda cls: "delegado"))
    assert bootstrap.shutdown_database() == "delegado"
