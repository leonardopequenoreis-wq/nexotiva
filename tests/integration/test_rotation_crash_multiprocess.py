# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Queda de energia no meio do recomeço em nova geração (4/12/2026).

O processo da Sede é morto com ``os._exit`` (sem rollback, sem limpeza, como numa queda de
energia) em três pontos do recomeço:

* ``after_report``: a planilha das versões descartadas já foi gravada; o banco não mudou;
* ``before_commit``: a geração nova já foi escrita na transação, ainda não confirmada;
* ``after_commit``: a transação foi confirmada, mas a tela não recebeu o resultado.

Depois de cada queda, um processo novo confere o banco (integridade, geração, contadores) e o
operador tenta de novo. Bases sintéticas; estação montada uma vez e copiada para cada ponto.
"""

from __future__ import annotations

import csv
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.test_recovery_multiprocess import (
    _DRIVER,
    _REPO,
    Station,
    _copy_database,
    _join,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Keystore DPAPI exige Windows.")

REASON = "P guardava outra versão do lançamento 2 da sede; mantemos a da sede."
CRASH_EXIT_CODE = 70


def _deliver(sender: Station, receiver: Station, name: str) -> dict:
    batch, ack = sender.home / f"{name}.coopera-data", receiver.home / f"ack-{name}.coopera-data"
    sender.run("export_batch", peer_id=receiver.device_id, output=str(batch))
    imported = receiver.run("import_batch", peer_id=sender.device_id, package=str(batch), ack=str(ack))
    if "error" not in imported and ack.exists():
        sender.run("import_ack", peer_id=receiver.device_id, package=str(ack))
    return imported


def _crash(station: Station, point: str, report: Path) -> int:
    """Roda o recomeço num processo que morre no ponto pedido; devolve o código de saída."""
    station._calls += 1
    args_file = station.home / f"args-{station._calls:03d}.json"
    args_file.write_text(json.dumps({**station._credentials, "point": point, "reason": REASON,
                                     "report": str(report)}), encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "COOPERA_DATA_DIR": str(station.data), "COOPERA_DB_PATH": str(station.db),
        "COOPERA_DEVICE_ID": station.device_id, "PYTHONPATH": str(_REPO / "src"),
        "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8",
    })
    process = subprocess.run(
        [sys.executable, "-B", str(_DRIVER), "rotate_crash", str(args_file)], cwd=station.home, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False,
    )
    station.pids.append(-1)  # processo próprio, já encerrado
    args_file.unlink(missing_ok=True)
    assert "RESULT " not in process.stdout, process.stdout[-2000:]  # morreu antes de responder
    return process.returncode


def _integrity(db: Path) -> str:
    conn = sqlite3.connect(db)  # "with" não fecha a conexão; fechada à mão para liberar o arquivo
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def _rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


def _leftover_temp_files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.glob(".coopera_rel_*"))


@pytest.fixture(scope="module")
def ready_to_rotate(tmp_path_factory):
    """Sede (R) em recuperação, divergência confirmada pelo Barracão (P): pronta para recomeçar."""
    root = tmp_path_factory.mktemp("queda-recomeco")
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    r = Station(root, "estacao-r-queda", credentials)
    p = Station(root, "estacao-p-queda", credentials)
    r.run("init")
    p.run("init")
    first_generation = r.run("activate_hub")["generation_id"]
    _join(r, p, "Sede", "Barracão")
    r.run("member", name="Cooperada 1 da sede")
    _deliver(r, p, "lote-1")
    old_file = root / "copia-manual.db"
    _copy_database(r.db, old_file)
    r.run("member", name="Versão de R2 entregue a P")
    _deliver(r, p, "lote-2")
    _copy_database(old_file, r.db)  # volta manual da base, fora do programa
    r.run("member", name="Versão de R2 escrita depois da cópia")
    backup = r.run("backup", destination=str(r.home / "backups"))["path"]
    assert r.run("restore", path=backup)["success"]
    pedido = r.home / "pedido.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido))
    devolucao = p.run("send_events", peer_id=r.device_id, challenge=str(pedido),
                      output=str(p.home / "devolucao.coopera-data"))
    r.run("quarantine", peer_id=p.device_id, package=devolucao["path"])
    assert "error" not in r.run("apply_quarantine", exclude_divergent=True)
    confirm = r.home / "confirmacao.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(confirm))
    resposta = p.run("respond", peer_id=r.device_id, challenge=str(confirm),
                     output=str(p.home / "resposta.coopera-data"))
    assert r.run("compare", peer_id=p.device_id, package=resposta["path"])["freshness"] == "COMPROVADA"
    before = r.run("status")
    assert before["generation_status"] == "RECOVERY_INCOMPLETE" and before["generation_id"] == first_generation
    snapshot = root / "sede-pronta"
    shutil.copytree(r.home, snapshot)
    return {"root": root, "r": r, "p": p, "snapshot": snapshot, "before": before}


def _fresh_sede(env: dict, name: str) -> Station:
    """Cópia da Sede pronta para recomeçar, num diretório próprio (mesma identidade e chaves)."""
    r: Station = env["r"]
    shutil.rmtree(r.home)
    shutil.copytree(env["snapshot"], r.home)
    return r


@pytest.mark.parametrize("point", ["after_report", "before_commit"])
def test_crash_before_commit_keeps_the_old_generation_and_allows_a_retry(ready_to_rotate, point):
    env = ready_to_rotate
    r = _fresh_sede(env, point)
    reports = env["root"] / f"planilhas-{point}"
    report = reports / "descartadas.csv"

    assert _crash(r, point, report) == CRASH_EXIT_CODE
    assert _integrity(r.db) == "ok"
    after = r.run("status")
    # Nada do recomeço ficou no banco.
    assert after["generation_id"] == env["before"]["generation_id"]
    assert after["generation_status"] == "RECOVERY_INCOMPLETE"
    assert after["local_counter"] == env["before"]["local_counter"]
    assert after["members"] == env["before"]["members"]
    assert _leftover_temp_files(reports) == []
    leftover = report.exists()

    # O operador tenta de novo com o mesmo nome de planilha.
    retry = r.run("rotate", reason=REASON, report=str(report))
    print(f"\n[{point}] planilha deixada pela queda: {leftover}; nova tentativa: {json.dumps(retry, ensure_ascii=False)[:400]}")
    assert retry.get("new_generation_number") == 2, retry
    assert len(_rows(Path(retry["report_path"]))) == 1
    assert r.run("status")["generation_status"] == "ACTIVE"


def test_crash_after_commit_leaves_a_complete_restart(ready_to_rotate):
    env = ready_to_rotate
    r = _fresh_sede(env, "after_commit")
    reports = env["root"] / "planilhas-after_commit"
    report = reports / "descartadas.csv"

    assert _crash(r, "after_commit", report) == CRASH_EXIT_CODE
    assert _integrity(r.db) == "ok"
    after = r.run("status")
    assert after["generation_id"] != env["before"]["generation_id"]
    assert after["generation_status"] == "ACTIVE" and after["local_counter"] == 0
    assert after["members"] == env["before"]["members"]
    rows = _rows(report)
    assert len(rows) == 1 and rows[0]["Sequência (suporte)"] == str(12 + 2)  # Inc 218: + 12 categorias padrão na adesão
    assert _leftover_temp_files(reports) == []

    # Sem ver o resultado, o operador tenta de novo: é recusado e nada muda.
    retry = r.run("rotate", reason=REASON, report=str(reports / "de-novo.csv"))
    print(f"\n[after_commit] nova tentativa: {json.dumps(retry, ensure_ascii=False)[:400]}")
    assert retry.get("error") == "SyncOperationAlreadyDoneError", retry
    assert "já foi feito" in retry["user_message"] and str(report) in retry["user_message"]
    assert not (reports / "de-novo.csv").exists()
    assert r.run("status")["generation_id"] == after["generation_id"]

    # O recomeço vale: o Barracão consegue readerir com troca dos dados.
    p: Station = env["p"]
    issued = r.run("join_export", spoke_id=p.device_id, spoke_name="Barracão", hub_name="Sede",
                   output=str(r.home / "volta.coopera-join"))
    assert issued.get("code"), issued
    joined = p.run("join_import", package=issued["path"], code=issued["code"], replace_local_data=True,
                   backup_dir=str(p.home / "backups"), report_path=str(p.home / "so-no-barracao.csv"))
    assert joined.get("sync_generation_id") == after["generation_id"], joined
