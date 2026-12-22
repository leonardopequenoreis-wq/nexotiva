# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 170 — pasta de dados (N07 do Antigravity e N04 do segundo agente).

DACL nula recusada; o diagnóstico avisa permissão ilegível, concessão a outra conta, atalho ou junção,
subpastas sensíveis e o arquivo do banco; banco em ``COOPERA_DB_PATH`` fora da pasta de dados nasce em
pasta privada.

O Inc 170 tem três arquivos de teste (pasta, quarentena e build). Num arquivo só, a coleta completa
expunha uma queda antiga do Qt num teste de painel; ver o relatório do Inc 170.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coopera.application.storage_security_service import StorageSecurityService, _default_locations
from coopera.config import config
from coopera.utils import private_storage as ps
from tests.integration.test_storage_privacy_s09_inc163 import READ, WINDOWS, open_base  # noqa: F401

# --- N07/N04: pasta de dados ---------------------------------------------------------------------


@WINDOWS
@pytest.mark.parametrize("sddl", ["O:BA", "D:NO_ACCESS_CONTROL"], ids=["sem_dacl", "dacl_nula"])
def test_descriptor_without_dacl_is_refused_and_folder_is_untouched(tmp_path, sddl):
    folder = tmp_path / "pasta"
    folder.mkdir()
    before = ps.read_dacl_sddl(folder)
    with pytest.raises(ValueError, match="não tem DACL"):
        ps.apply_dacl_sddl(folder, sddl)
    assert ps.read_dacl_sddl(folder) == before


@WINDOWS
def test_unreadable_permissions_are_reported_not_silenced(tmp_path, monkeypatch):
    def unreadable(_path):
        raise PermissionError(5, "Acesso negado")

    monkeypatch.setattr(ps, "read_dacl_sddl", unreadable)
    problems = ps.describe_exposure(tmp_path)
    assert any("Não foi possível conferir as permissões" in p for p in problems)


@WINDOWS
def test_grant_to_another_named_account_is_reported(tmp_path, monkeypatch):
    own = ps._token_sid(ps._TOKEN_USER)
    other = "S-1-5-21-1-2-3-1001"
    monkeypatch.setattr(ps, "read_dacl_sddl", lambda _p: (
        f"D:P(A;OICI;FA;;;{own})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;{READ};;;{other})"
        f"(A;OICI;{READ};;;S-1-5-21-9-9-9-1002)(A;;{READ};;;{other})"
    ))
    problems = ps.describe_exposure(tmp_path)
    assert any("2 outras contas" in p for p in problems), problems


@WINDOWS
def test_own_account_system_admins_and_denials_are_not_reported(tmp_path, monkeypatch):
    own = ps._token_sid(ps._TOKEN_USER)
    monkeypatch.setattr(ps, "read_dacl_sddl", lambda _p: (
        f"D:PAI(A;OICI;FA;;;{own})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICIIO;FA;;;CO)"
        "(A;;FA;;;OW)(D;;FA;;;S-1-5-21-1-2-3-1001)"
    ))
    assert ps.describe_exposure(tmp_path) == []
    assert ps.other_accounts_in_sddl("D:(A;;FA;;;S-1-5-21-1-2-3-1001)", own) == 1
    assert ps.other_accounts_in_sddl(f"D:(A;;FA;;;{own.lower()})", own) == 0


@WINDOWS
def test_abbreviated_trustees_are_resolved_before_comparing():
    # "LA" é o Administrador embutido (final -500): a mesma conta quando é ela quem roda o Nexotiva.
    la = ps._full_sid("LA")
    assert la.startswith("S-1-5-21-") and la.endswith("-500")
    assert ps.other_accounts_in_sddl("D:(A;OICI;FA;;;LA)", la) == 0
    assert ps.other_accounts_in_sddl("D:(A;OICI;FA;;;LA)", "S-1-5-21-1-2-3-1001") == 1


@WINDOWS
def test_data_folder_that_is_a_junction_is_reported(tmp_path):
    import _winapi

    target = tmp_path / "destino"
    target.mkdir()
    link = tmp_path / "dados"
    _winapi.CreateJunction(str(target), str(link))
    assert any("atalho" in p for p in ps.describe_exposure(link))
    assert not any("atalho" in p for p in ps.describe_exposure(target))


def test_default_locations_include_sensitive_children_and_the_database():
    data_dir = Path(config.paths.data_dir).resolve()
    locations = _default_locations()
    assert locations[0] == data_dir
    for name in ("backups", "logs", "sync", "keystore", "recovery"):
        assert data_dir / name in locations
    assert Path(config.paths.database_path).resolve() in locations


def test_child_location_reports_only_what_its_parent_did_not(tmp_path):
    root = tmp_path / "dados"
    backups = root / "backups"
    database = root / "coopera.db"
    elsewhere = tmp_path / "outra"
    for folder in (backups, elsewhere):
        folder.mkdir(parents=True)
    database.write_bytes(b"")
    found = {
        root: ["aberta para Usuários"],
        backups: ["aberta para Usuários", "liberada para 1 outra conta"],
        database: ["aberta para Usuários"],
        elsewhere: ["aberta para Usuários"],
    }
    service = StorageSecurityService(
        locations=lambda: [root, elsewhere, backups, database], inspector=lambda p: found[p]
    )
    findings = {Path(f.path): f.problems for f in service.check_data_locations()}
    assert findings == {
        root: ["aberta para Usuários"],
        elsewhere: ["aberta para Usuários"],
        backups: ["liberada para 1 outra conta"],
    }


@WINDOWS
def test_custom_database_folder_is_born_private(open_base, monkeypatch):  # noqa: F811
    custom = open_base / "novo" / "base"
    monkeypatch.setenv("COOPERA_DB_PATH", str(custom / "coopera.db"))
    assert config.paths.database_path == custom / "coopera.db"
    created = open_base / "novo"
    assert created.is_dir() and (custom).is_dir()
    sddl = ps.read_dacl_sddl(created)
    assert sddl.startswith("D:P") and ps.open_trustees_in_sddl(sddl) == []
