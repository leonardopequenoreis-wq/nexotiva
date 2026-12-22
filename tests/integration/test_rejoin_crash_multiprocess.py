# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Queda de energia no meio da readesão com troca dos dados (4/12/2026).

Depois do recomeço da Sede (R) em nova geração, o Barracão (P) adere de novo trocando os dados
dele pelos da Sede, com backup e planilha do que só ele tinha. O processo do Barracão é morto
com ``os._exit`` (sem rollback nem limpeza) em quatro pontos:

* ``after_backup``: backup conferido, nada trocado;
* ``after_report``: planilha gravada, dados ainda intactos;
* ``before_commit``: dados apagados e retrato adotado na transação, ainda não confirmada;
* ``after_commit``: transação confirmada, mas a tela não recebeu o resultado.

Depois de cada queda, um processo novo confere o banco, o keystore e os arquivos; o operador
tenta de novo. Bases sintéticas; Barracão montado uma vez e copiado para cada ponto.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.test_recovery_multiprocess import _DRIVER, _REPO, Station
from tests.integration.test_rotation_crash_multiprocess import (
    REASON,
    _deliver,
    _rows,
    ready_to_rotate,  # noqa: F401 - fixture reaproveitada
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Keystore DPAPI exige Windows.")

CRASH_EXIT_CODE = 70
ONLY_IN_P = "Cooperada lançada só no barracão depois do recomeço"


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
        [sys.executable, "-B", str(_DRIVER), "join_crash", str(args_file)], cwd=station.home, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False,
    )
    args_file.unlink(missing_ok=True)
    assert "RESULT " not in process.stdout, process.stdout[-2000:]
    return process.returncode


@pytest.fixture(scope="module")
def ready_to_rejoin(ready_to_rotate):  # noqa: F811
    """Sede recomeçou; o Barracão ainda está na geração encerrada, com um lançamento só dele."""
    env = ready_to_rotate
    r: Station = env["r"]
    p: Station = env["p"]
    shutil.rmtree(r.home)
    shutil.copytree(env["snapshot"], r.home)
    rotated = r.run("rotate", reason=REASON, report=str(env["root"] / "recomeco-descartadas.csv"))
    assert rotated.get("new_generation_number") == 2, rotated
    assert "error" not in p.run("member", name=ONLY_IN_P)
    issued = r.run("join_export", spoke_id=p.device_id, spoke_name="Barracão", hub_name="Sede",
                   output=str(r.home / "readesao.coopera-join"))
    assert issued.get("code"), issued
    before = p.run("status")
    keys_before = p.run("keys")
    assert ONLY_IN_P in before["members"]
    snapshot = env["root"] / "barracao-pronto"
    shutil.copytree(p.home, snapshot)
    return {**env, "issued": issued, "new_generation": rotated["new_generation_id"], "p_before": before,
            "p_keys_before": keys_before, "p_snapshot": snapshot}


def _fresh_barracao(env: dict) -> Station:
    p: Station = env["p"]
    shutil.rmtree(p.home)
    shutil.copytree(env["p_snapshot"], p.home)
    return p


def _join_args(env: dict, folder: Path) -> dict:
    return {"package": env["issued"]["path"], "code": env["issued"]["code"],
            "backup_dir": str(folder / "backups"), "report_path": str(folder / "so-no-barracao.csv")}


def _unreferenced_keys(keys: dict) -> list[str]:
    referenced = {f"{row['key_ref']}.dpapi" for row in keys["pairings"] if row["key_ref"]}
    return sorted(set(keys["files"]) - referenced)


@pytest.mark.parametrize("point", ["after_backup", "after_report", "before_commit"])
def test_crash_before_commit_keeps_old_data_and_allows_a_retry(ready_to_rejoin, point):
    env = ready_to_rejoin
    p = _fresh_barracao(env)
    folder = env["root"] / f"readesao-{point}"
    args = _join_args(env, folder)

    assert _crash(p, point, **args) == CRASH_EXIT_CODE
    assert _integrity(p.db) == "ok"
    after = p.run("status")
    # Nada foi trocado: mesma geração, mesmos cadastros, o lançamento só do Barracão continua.
    assert after["generation_id"] == env["p_before"]["generation_id"]
    assert after["members"] == env["p_before"]["members"]
    assert after["local_counter"] == env["p_before"]["local_counter"]
    backups = sorted((folder / "backups").glob("*.coopera-backup"))
    assert len(backups) == 1  # o backup feito antes da queda fica guardado
    keys_after_crash = p.run("keys")
    print(f"\n[{point}] planilha deixada: {Path(args['report_path']).exists()}; "
          f"chaves sem pareamento: {_unreferenced_keys(keys_after_crash)}; "
          f"temporários: {sorted(x.name for x in folder.glob('.coopera_rel_*'))}")
    assert sorted(x.name for x in folder.glob(".coopera_rel_*")) == []

    # O operador tenta de novo, com os mesmos nomes.
    retry = p.run("join_import", replace_local_data=True, **args)
    print(f"[{point}] nova tentativa: {json.dumps(retry, ensure_ascii=False)[:400]}")
    assert retry.get("sync_generation_id") == env["new_generation"], retry
    rows = _rows(Path(retry["report_path"]))
    assert any(row["Resumo"] == ONLY_IN_P for row in rows)
    assert ONLY_IN_P not in p.run("status")["members"]
    keys = p.run("keys")
    assert _unreferenced_keys(keys) == [], keys  # nenhuma chave sobrando depois da nova tentativa
    if point == "before_commit":
        # A queda depois de guardar a chave deixa o arquivo sem pareamento até a nova tentativa,
        # que grava por cima dele (referência fixa por adesão), com as mesmas chaves.
        assert len(_unreferenced_keys(keys_after_crash)) == 1
        active = [row for row in keys["pairings"]
                  if row["status"] == "ACTIVE" and row["generation_id"] == env["new_generation"]]
        assert len(active) == 1
        assert f"{active[0]['key_ref']}.dpapi" == _unreferenced_keys(keys_after_crash)[0]
        assert keys["digests"][f"{active[0]['key_ref']}.dpapi"] == keys_after_crash["digests"][
            _unreferenced_keys(keys_after_crash)[0]]
    else:
        assert _unreferenced_keys(keys_after_crash) == []


def test_crash_after_commit_leaves_a_complete_rejoin(ready_to_rejoin):
    env = ready_to_rejoin
    p = _fresh_barracao(env)
    r: Station = env["r"]
    folder = env["root"] / "readesao-after_commit"
    args = _join_args(env, folder)

    assert _crash(p, "after_commit", **args) == CRASH_EXIT_CODE
    assert _integrity(p.db) == "ok"
    after = p.run("status")
    assert after["generation_id"] == env["new_generation"]
    assert ONLY_IN_P not in after["members"]
    rows = _rows(Path(args["report_path"]))
    assert any(row["Resumo"] == ONLY_IN_P for row in rows)
    assert _unreferenced_keys(p.run("keys")) == []

    # Sem ver o resultado, o operador tenta de novo: recusado, nada muda.
    retry = p.run("join_import", replace_local_data=True, **{**args, "report_path": str(folder / "de-novo.csv")})
    print(f"\n[after_commit] nova tentativa: {json.dumps(retry, ensure_ascii=False)[:400]}")
    assert retry.get("error") == "SyncOperationAlreadyDoneError", retry
    assert "readesão" in retry["user_message"] and args["report_path"] in retry["user_message"]
    assert not (folder / "de-novo.csv").exists()
    assert p.run("status")["generation_id"] == env["new_generation"]

    # A readesão vale: a Sede entrega um lote novo ao Barracão.
    assert "error" not in r.run("member", name="Primeira da geração 2 na sede")
    imported = _deliver(r, p, "lote-g2")
    assert "error" not in imported, imported
    assert "Primeira da geração 2 na sede" in p.run("status")["members"]
