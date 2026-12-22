# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Queda de energia na estação principal ao preparar o pacote de adesão (incremento 56, 5/12/2026).

Ensaio de reprodução, antes de qualquer mudança: o processo da Sede é morto com ``os._exit``
(sem rollback nem limpeza) em três pontos da preparação do pacote para o Barracão:

* ``after_package``: pacote gravado no disco, chaves ainda não guardadas;
* ``before_commit``: chaves do canal guardadas e pareamento na transação, ainda não confirmada;
* ``after_commit``: transação confirmada, mas a tela não recebeu o código.

O código de uso único nunca é gravado: se a tela não o recebeu, ninguém o viu. Depois de cada
queda, um processo novo confere banco, keystore e arquivos, e o operador tenta de novo.
Bases sintéticas; Sede montada uma vez e copiada para cada ponto.

Incremento 57 (decisão "Allow a new package (Recommended)"): depois da queda em ``after_commit``,
a nova tentativa pede confirmação e, confirmada, emite outro pacote, encerra o pareamento anterior
e apaga a chave dele (``test_join_reissue_lost_code.py`` cobre as recusas).
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.test_recovery_multiprocess import _DRIVER, _REPO, Station

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Keystore DPAPI exige Windows.")

CRASH_EXIT_CODE = 70
SPOKE = "5f1c2a9e-0000-4000-8000-0000000000ba"


def _integrity(db: Path) -> str:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def _crash(station: Station, point: str, **args) -> int:
    station._calls += 1
    args_file = station.home / f"args-{station._calls:03d}.json"
    args_file.write_text(json.dumps({**station._credentials, "point": point, **args}), encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "COOPERA_DATA_DIR": str(station.data), "COOPERA_DB_PATH": str(station.db),
        "COOPERA_DEVICE_ID": station.device_id, "PYTHONPATH": str(_REPO / "src"),
        "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8",
    })
    process = subprocess.run(
        [sys.executable, "-B", str(_DRIVER), "join_export_crash", str(args_file)], cwd=station.home, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False,
    )
    args_file.unlink(missing_ok=True)
    assert "RESULT " not in process.stdout, process.stdout[-2000:]
    return process.returncode


def _unreferenced_keys(keys: dict) -> list[str]:
    referenced = {f"{row['key_ref']}.dpapi" for row in keys["pairings"] if row["key_ref"]}
    return sorted(set(keys["files"]) - referenced)


@pytest.fixture(scope="module")
def sede_ready(tmp_path_factory):
    """Sede ativa como estação principal, ainda sem nenhum pacote de adesão."""
    root = tmp_path_factory.mktemp("queda-preparo-adesao")
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    r = Station(root, "5f1c2a9e-0000-4000-8000-0000000005ed", credentials)
    r.run("init")
    generation = r.run("activate_hub")["generation_id"]
    r.run("member", name="Cooperada 1 da sede")
    snapshot = root / "sede-pronta"
    shutil.copytree(r.home, snapshot)
    return {"root": root, "r": r, "snapshot": snapshot, "generation": generation}


def _fresh_sede(env: dict) -> Station:
    r: Station = env["r"]
    shutil.rmtree(r.home)
    shutil.copytree(env["snapshot"], r.home)
    return r


def _issue_args(folder: Path, name: str) -> dict:
    return {"spoke_id": SPOKE, "spoke_name": "Barracão", "hub_name": "Sede", "output": str(folder / name)}


@pytest.mark.parametrize("point", ["after_package", "before_commit"])
def test_crash_before_commit_allows_a_retry_and_shows_what_is_left(sede_ready, point):
    env = sede_ready
    r = _fresh_sede(env)
    folder = env["root"] / f"preparo-{point}"
    first = _issue_args(folder, "adesao-1.coopera-join")

    assert _crash(r, point, **first) == CRASH_EXIT_CODE
    assert _integrity(r.db) == "ok"
    keys_after_crash = r.run("keys")
    # Nada confirmado: nenhum pareamento com o Barracão.
    assert [row for row in keys_after_crash["pairings"] if row["peer_id"] == SPOKE] == []
    package_left = Path(first["output"]).exists()
    print(f"\n[{point}] pacote deixado: {package_left}; chaves sem pareamento: "
          f"{_unreferenced_keys(keys_after_crash)}; temporários: "
          f"{sorted(x.name for x in folder.glob('.coopera_join_*'))}")

    # O operador tenta de novo; o primeiro nome já existe, então escolhe outro.
    retry = r.run("join_export", **_issue_args(folder, "adesao-2.coopera-join"))
    assert retry.get("code") and "error" not in retry, retry
    keys = r.run("keys")
    active = [row for row in keys["pairings"] if row["peer_id"] == SPOKE and row["status"] == "ACTIVE"]
    assert len(active) == 1 and active[0]["generation_id"] == env["generation"]

    assert package_left  # o pacote da tentativa morta fica no disco (sem o código, não serve)
    if point == "after_package":
        assert _unreferenced_keys(keys_after_crash) == []
        assert _unreferenced_keys(keys) == []
    else:
        # RESÍDUO: a chave guardada antes da queda fica sem pareamento, e a nova tentativa usa
        # outra referência (adesão nova), então o arquivo sobra para sempre.
        assert len(_unreferenced_keys(keys_after_crash)) == 1
        assert _unreferenced_keys(keys) == _unreferenced_keys(keys_after_crash)
        assert f"{active[0]['key_ref']}.dpapi" not in _unreferenced_keys(keys)


def test_crash_after_commit_loses_the_code_and_a_new_package_needs_confirmation(sede_ready):
    env = sede_ready
    r = _fresh_sede(env)
    folder = env["root"] / "preparo-after_commit"
    first = _issue_args(folder, "adesao-1.coopera-join")

    assert _crash(r, "after_commit", **first) == CRASH_EXIT_CODE
    assert _integrity(r.db) == "ok"
    keys = r.run("keys")
    active = [row for row in keys["pairings"] if row["peer_id"] == SPOKE and row["status"] == "ACTIVE"]
    assert len(active) == 1 and _unreferenced_keys(keys) == []
    assert Path(first["output"]).exists()

    # A tela não mostrou o código; o operador tenta preparar de novo: o programa pergunta antes.
    asked = r.run("join_export", **_issue_args(folder, "adesao-2.coopera-join"))
    print(f"\n[after_commit] nova tentativa: {json.dumps(asked, ensure_ascii=False)[:500]}")
    assert asked.get("error") == "SyncJoinReissueRequiredError", asked
    assert "«Barracão»" in asked["message"] and SPOKE not in asked["message"]
    assert not (folder / "adesao-2.coopera-join").exists()
    assert r.run("keys") == keys

    # Confirmado o aviso: pacote novo; o pareamento anterior fica encerrado e a chave dele, apagada.
    retry = r.run("join_export", replace_unused_join=True, **_issue_args(folder, "adesao-2.coopera-join"))
    assert retry.get("code") and "error" not in retry, retry
    assert _integrity(r.db) == "ok"
    after = r.run("keys")
    mine = [row for row in after["pairings"] if row["peer_id"] == SPOKE]
    assert sorted(row["status"] for row in mine) == ["ACTIVE", "SUPERSEDED"]
    new_active = next(row for row in mine if row["status"] == "ACTIVE")
    assert retry["join_id"] in new_active["key_ref"] and new_active["key_ref"] != active[0]["key_ref"]
    assert f"{active[0]['key_ref']}.dpapi" not in after["files"]
    assert f"{new_active['key_ref']}.dpapi" in after["files"]
    assert _unreferenced_keys(after) == []
