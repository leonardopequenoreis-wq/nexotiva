# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 177 — diagnóstico da pasta de dados (C-06 e C-07 da rodada 4 de auditoria).

* C-06: o serviço resolvia os caminhos (``Path.resolve()``) antes de inspecionar; a junção ou o link
  sumia e o aviso de atalho nunca chegava ao Administrador. Agora o caminho configurado é inspecionado
  como está, e o destino real também.
* C-07: uma DACL nula (``D:NO_ACCESS_CONTROL``) libera tudo para todos, mas não tem nenhuma ACE; quem só
  contava ACEs concluía "protegida". Agora ela é avisada como pasta sem nenhuma restrição.

As permissões só são alteradas em pastas temporárias criadas pelos próprios testes.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from coopera.application.session_context import SessionContext
from coopera.application.storage_security_service import StorageSecurityService, _default_locations
from coopera.domain.value_objects import UserRole
from coopera.utils import private_storage as ps
from tests.integration.test_security_s01_s10_inc152 import _user
from tests.integration.test_storage_privacy_s09_inc163 import WINDOWS

SHORTCUT = "atalho"
NO_RESTRICTION = "sem nenhuma restrição de acesso"


def _junction(target: Path, link: Path) -> Path:
    import _winapi

    target.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))
    return link


# --- C-06: o atalho chega ao Administrador -------------------------------------------------------


@WINDOWS
def test_default_locations_keep_the_configured_path_and_add_its_target(tmp_path, monkeypatch):
    target = tmp_path / "destino"
    link = _junction(target, tmp_path / "dados")
    monkeypatch.setenv("COOPERA_DATA_DIR", str(link))
    monkeypatch.delenv("COOPERA_DB_PATH", raising=False)
    locations = _default_locations()
    assert locations[0] == link
    assert target.resolve() in locations
    assert len(locations) == len(set(locations))


@WINDOWS
def test_service_reports_a_data_folder_that_is_a_junction(tmp_path, monkeypatch):
    link = _junction(tmp_path / "destino", tmp_path / "dados")
    monkeypatch.setenv("COOPERA_DATA_DIR", str(link))
    monkeypatch.delenv("COOPERA_DB_PATH", raising=False)
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    findings = {f.path: f.problems for f in StorageSecurityService().check_data_locations()}
    assert any(SHORTCUT in p for p in findings.get(str(link), [])), findings


@WINDOWS
def test_folder_inside_a_junction_is_reported(tmp_path):
    link = _junction(tmp_path / "destino", tmp_path / "local")
    inner = link / "COOPERA"
    inner.mkdir()
    assert any(SHORTCUT in p for p in ps.describe_exposure(inner))
    assert not any(SHORTCUT in p for p in ps.describe_exposure(tmp_path / "destino" / "COOPERA"))


def test_default_locations_are_absolute_without_following_links(tmp_path, monkeypatch):
    monkeypatch.setenv("COOPERA_DATA_DIR", str(tmp_path / "dados"))
    monkeypatch.delenv("COOPERA_DB_PATH", raising=False)
    locations = _default_locations()
    data_dir = Path(os.path.abspath(tmp_path / "dados"))
    assert locations[0] == data_dir
    for name in ("backups", "logs", "sync", "keystore", "recovery"):
        assert data_dir / name in locations
    assert data_dir / "coopera.db" in locations


# --- C-07: DACL nula -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sddl", "null"),
    [
        ("D:NO_ACCESS_CONTROL", True),
        ("D:PNO_ACCESS_CONTROL", True),
        ("O:BAG:SY", True),  # descritor sem DACL: o Windows não restringe ninguém
        ("D:P(A;OICI;FA;;;SY)", False),
        ("D:", False),  # DACL vazia: ninguém entra
        ("D:P", False),
    ],
)
def test_null_dacl_is_recognized(sddl, null):
    assert ps.dacl_is_null(sddl) is null


@WINDOWS
def test_null_dacl_read_from_the_folder_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "read_dacl_sddl", lambda _p: "D:NO_ACCESS_CONTROL")
    problems = ps.describe_exposure(tmp_path)
    assert any(NO_RESTRICTION in p for p in problems), problems


@WINDOWS
def test_real_folder_with_null_dacl_is_reported(tmp_path):
    folder = tmp_path / "aberta"
    folder.mkdir()
    ctypes, _wt, advapi32, _kernel32 = ps._win()
    error = advapi32.SetNamedSecurityInfoW(
        str(folder),
        ps._SE_FILE_OBJECT,
        ps._DACL_SECURITY_INFORMATION | ps._PROTECTED_DACL_SECURITY_INFORMATION,
        None,
        None,
        None,
        None,
    )
    assert error == 0, ctypes.WinError(error)
    assert ps.dacl_is_null(ps.read_dacl_sddl(folder))
    assert any(NO_RESTRICTION in p for p in ps.describe_exposure(folder))
