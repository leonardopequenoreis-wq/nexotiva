# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Alvo mínimo sintético de pytest para o ensaio experimental de bootstrap confinado (B0.1-R).

Este alvo:
- Utiliza exclusivamente dados sintéticos.
- Atravessa integralmente a segunda barreira de `tests/conftest.py` antes dos imports de negócio.
- Confirma sessão de bootstrap validada, isolamento do interpretador, trava operacional ativa e
  operação SQLite descartável sob SQLAlchemy e `coopera.*`.
"""

from __future__ import annotations

import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import UserRole
from tests.bootstrap_context import (
    TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
    get_active_bootstrap_session,
)


def test_confined_bootstrap_session_and_isolation_flags_active(tmp_path: Path) -> None:
    """Confirma que o alvo executou sob bootstrap validado, -I -S -B e entrada operacional travada."""
    assert TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED is False
    assert sys.flags.isolated == 1
    assert sys.flags.no_site == 1
    assert sys.flags.dont_write_bytecode == 1
    assert "site" not in sys.modules
    assert os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") == "1"

    session = get_active_bootstrap_session()
    assert session is not None
    assert session.pid == os.getpid()
    assert session.session_state == "ACTIVE"
    assert os.environ.get("COOPERA_TEST_ANCHOR") == session.anchor
    assert os.environ.get("COOPERA_DATA_DIR") == session.data_dir
    assert os.environ.get("COOPERA_DB_PATH") == session.db_path
    assert os.environ.get("COOPERA_DEVICE_ID") == session.device_id
    assert os.environ.get("TEMP") == session.temp_dir
    assert os.environ.get("TMP") == session.temp_dir
    assert os.environ.get("TMPDIR") == session.temp_dir
    assert Path(tempfile.gettempdir()).resolve() == Path(session.temp_dir).resolve()
    assert Path(session.basetemp).is_dir()
    assert tmp_path.resolve().is_relative_to(Path(session.basetemp).resolve())


def test_confined_bootstrap_disposable_sqlite_and_coopera_roundtrip(db_session: Session) -> None:
    """Confirma operação sintética com SQLite descartável e objetos de negócio após a segunda barreira."""
    session = get_active_bootstrap_session()
    assert session is not None

    bind = db_session.get_bind()
    db_file = Path(str(bind.url.database))
    assert db_file.is_file()
    assert db_file.resolve().is_relative_to(Path(session.temp_dir).resolve())

    probe_val = db_session.execute(text("SELECT 42")).scalar_one()
    assert probe_val == 42

    current_user = SessionContext.get_current_user()
    assert current_user is not None
    assert current_user.role == UserRole.ADMINISTRADOR
    assert Decimal("10.50") + Decimal("2.25") == Decimal("12.75")
