# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ensaio multiprocesso do recomeço em nova geração (4/12/2026).

Cada operação roda num processo novo, com base SQLite, identidade e keystore DPAPI próprios; as
estações só trocam arquivos. Bases sintéticas.

Como a divergência nasce (o único "defeito" introduzido pelo ensaio): o operador de R volta a
base copiando à mão, fora do programa, um arquivo antigo do banco. A cópia não passa pela
restauração do programa, então R não fica bloqueada e volta a numerar a partir do ponto antigo:
o lançamento R:2 passa a existir em duas versões, uma em P e outra em R. Todo o resto usa os
serviços de produção: entrega de lotes, restauração, pedido de devolução, quarentena, aplicação
sem as versões divergentes, confirmação, recomeço, planilhas, readesão com troca dos dados e
retomada nos dois sentidos.
"""

from __future__ import annotations

import csv
import os
import secrets
import sys
from pathlib import Path

import pytest

from tests.integration.test_recovery_multiprocess import Station, _copy_database, _join

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Keystore DPAPI exige Windows.")

REASON = "P guardava outra versão do lançamento 2 da sede; mantemos a da sede."


def _deliver(sender: Station, receiver: Station, name: str) -> dict:
    batch, ack = sender.home / f"{name}.coopera-data", receiver.home / f"ack-{name}.coopera-data"
    exported = sender.run("export_batch", peer_id=receiver.device_id, output=str(batch))
    assert exported.get("events_count", 0) >= 1, exported
    imported = receiver.run("import_batch", peer_id=sender.device_id, package=str(batch), ack=str(ack))
    if "error" not in imported and ack.exists():
        sender.run("import_ack", peer_id=receiver.device_id, package=str(ack))
    return {**imported, "exported": exported["events_count"], "batch": str(batch)}


def _confirm(r: Station, p: Station, name: str) -> dict:
    pedido = r.home / f"pedido-{name}.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido))
    resposta = p.run("respond", peer_id=r.device_id, challenge=str(pedido),
                     output=str(p.home / f"resposta-{name}.coopera-data"))
    assert "path" in resposta, resposta
    return r.run("compare", peer_id=p.device_id, package=resposta["path"])


def _rows(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


# Inc 218: ao gerar a adesão, a principal cria as 12 categorias financeiras padrão, que viram os
# lançamentos 1 a 12 dela na primeira geração. Os seguintes começam em K + 1.
K = 12


def test_divergence_rotation_and_rejoin_between_independent_processes(tmp_path):
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    r = Station(tmp_path, "estacao-r-recomeco", credentials)
    p = Station(tmp_path, "estacao-p-recomeco", credentials)
    r.run("init")
    p.run("init")
    first_generation = r.run("activate_hub")["generation_id"]
    _join(r, p, "Sede", "Barracão")

    # Operação normal: R:1 e R:2 chegam a P; P:1 chega a R.
    assert "id" in r.run("member", name="Cooperada 1 da sede")
    assert _deliver(r, p, "lote-1")["applied"] == 1
    old_file = tmp_path / "copia-manual-coopera.db"
    _copy_database(r.db, old_file)  # o arquivo que alguém guardou à mão, com R:1
    assert "id" in r.run("member", name="Versão de R2 entregue a P")
    assert _deliver(r, p, "lote-2")["applied"] == 1
    assert "id" in p.run("member", name="Cooperada lançada no barracão")
    assert _deliver(p, r, "lote-p1")["applied"] == 1
    assert r.run("status")["members"] == p.run("status")["members"]

    # Volta manual da base em R, fora do programa: R não fica bloqueada e repete a numeração.
    _copy_database(old_file, r.db)
    copied = r.run("status")
    assert copied["generation_status"] == "ACTIVE" and copied["local_counter"] == K + 1
    assert "id" in r.run("member", name="Versão de R2 escrita depois da cópia")
    assert r.run("status")["local_counter"] == K + 2
    # P recebe a segunda versão de R:2, detecta a repetição, não aplica nada e suspende R como origem.
    # R não percebe sozinha que voltou no tempo: só quem guardou a outra versão pode acusar.
    clash = _deliver(r, p, "lote-repetido")
    assert clash.get("error") == "SyncEquivocationError" and "EQUIVOCATION_DETECTED" in clash["message"], clash
    assert f"seq={K + 2}" in clash["message"]
    assert f"«{r.device_id}» enviou um lançamento com um número" in clash["user_message"], clash
    assert "não reenvie" in clash["user_message"]
    # Os lotes seguintes de R ficam bloqueados em P, com a explicação do bloqueio.
    blocked = _deliver(r, p, "lote-bloqueado")
    assert blocked.get("error") == "SyncOriginSuspendedError", blocked
    assert "número de lançamento repetido" in blocked["user_message"], blocked
    assert "Versão de R2 escrita depois da cópia" not in p.run("status")["members"]

    # O responsável percebe e põe R em recuperação pela restauração do programa.
    backup = r.run("backup", destination=str(r.home / "backups"))["path"]
    assert r.run("restore", path=backup)["success"]
    assert r.run("status")["generation_status"] == "RECOVERY_INCOMPLETE"

    # P devolve o que tem; R guarda em quarentena e vê a divergência em R:2.
    pedido = r.home / "pedido-devolucao.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido))
    devolucao = p.run("send_events", peer_id=r.device_id, challenge=str(pedido),
                      output=str(p.home / "devolucao.coopera-data"))
    assert "path" in devolucao, devolucao
    guarded = r.run("quarantine", peer_id=p.device_id, package=devolucao["path"])
    classification = guarded["classification"]
    assert classification["divergent_sequences"] == [K + 2], guarded
    assert classification["already_present_sequences"] == [K + 1] and classification["recovered_sequences"] == []
    assert classification["other_recovered"] == [[p.device_id, 1]], guarded
    assert classification["other_divergent"] == []

    # Aplicar tudo é recusado; aplicar sem a versão divergente traz P:1 e mantém a versão de R.
    refused = r.run("apply_quarantine")
    assert "diverg" in refused.get("message", "").lower(), refused
    applied = r.run("apply_quarantine", exclude_divergent=True)
    assert applied.get("applied_other") == [[p.device_id, 1]], applied
    assert applied["generation_status"] == "RECOVERY_INCOMPLETE"
    members = r.run("status")["members"]
    assert "Cooperada lançada no barracão" in members
    assert "Versão de R2 escrita depois da cópia" in members and "Versão de R2 entregue a P" not in members

    # A liberação normal continua recusada; o recomeço exige confirmação posterior à aplicação.
    early = r.run("rotate", reason=REASON, report=str(r.home / "cedo.csv"))
    # P ainda não confirmou nada depois da restauração: o recomeço é recusado e nada é gravado.
    assert "PAR_SEM_CONFIRMACAO_POSTERIOR" in early.get("message", ""), early
    assert early["error"] == "SyncRecoveryBlockedError", early
    assert "ainda não pode recomeçar" in early["user_message"] and "Pedir evidência atualizada" in early["user_message"]
    assert "PAR_SEM_CONFIRMACAO_POSTERIOR" not in early["user_message"].split("Código para o suporte:")[0]
    assert not (r.home / "cedo.csv").exists()
    comparison = _confirm(r, p, "depois-da-aplicacao")
    assert comparison["freshness"] == "COMPROVADA" and comparison["divergent"] == [[r.device_id, K + 2]]
    # Inc 218: as categorias padrão (R:1 a R:12) chegaram a P no retrato da adesão, não como
    # lançamentos; a evidência de P não as lista, e elas aparecem como "somente em R". É só informativo:
    # a liberação olha as divergências e o que só P tem.
    assert comparison["only_local"] == [[r.device_id, s] for s in range(1, K + 1)]
    assert comparison["only_remote"] == []
    refused_release = r.run("release", peers=[p.device_id])
    assert refused_release.get("error") == "SyncRecoveryBlockedError", refused_release
    assert "Recomeçar em nova geração" in refused_release["user_message"], refused_release
    short = r.run("rotate", reason="curto", report=str(r.home / "curto.csv"))
    assert short.get("error") == "ValidationError" and not (r.home / "curto.csv").exists()

    rotated = r.run("rotate", reason=REASON, report=str(r.home / "descartadas.csv"))
    assert rotated.get("new_generation_number") == 2, rotated
    assert rotated["previous_generation_id"] == first_generation
    assert rotated["discarded_slots"] == [[r.device_id, K + 2]] and rotated["peers_to_rejoin"] == [p.device_id]
    discarded = _rows(rotated["report_path"])
    assert len(discarded) == 1 and discarded[0]["Sequência (suporte)"] == str(K + 2)
    assert discarded[0]["Resumo"] == "Versão de R2 entregue a P"
    new_generation = rotated["new_generation_id"]
    status = r.run("status")
    assert status["generation_id"] == new_generation and status["generation_status"] == "ACTIVE"
    assert status["local_counter"] == 0

    # Operação volta em R com numeração do zero; pacotes da geração antiga são recusados.
    assert "id" in r.run("member", name="Primeira da geração 2")
    assert r.run("status")["local_counter"] == 1
    refused_export = r.run("export_batch", peer_id=p.device_id, output=str(r.home / "nao.coopera-data"))
    assert refused_export.get("error") == "SyncPairingNotActiveError", refused_export
    assert "readesão" in refused_export["user_message"], refused_export
    assert not (r.home / "nao.coopera-data").exists()

    # P não sabe do recomeço e continua lançando na geração encerrada.
    assert "id" in p.run("member", name="Só no barracão depois do recomeço")
    stale = p.run("export_batch", peer_id=r.device_id, output=str(p.home / "lote-antigo.coopera-data"))
    assert stale.get("events_count", 0) >= 1, stale
    late = r.run("import_batch", peer_id=p.device_id, package=str(p.home / "lote-antigo.coopera-data"),
                 ack=str(r.home / "ack-antigo.coopera-data"))
    # A primeira barreira é a da geração; sem ela, a falta de pareamento na geração antiga ainda recusaria.
    assert late.get("error") == "SyncStaleGenerationError", late
    assert "diverge da geração atual" in late["message"], late
    assert "readesão com troca dos dados" in late["user_message"], late
    assert not (r.home / "ack-antigo.coopera-data").exists()
    assert "Só no barracão depois do recomeço" not in r.run("status")["members"]

    # Readesão de P com troca dos dados: código, backup conferido e planilha do que só P tinha.
    assert p.run("needs_replacement")["needs_replacement"] is True
    issued = r.run("join_export", spoke_id=p.device_id, spoke_name="Barracão", hub_name="Sede",
                   output=str(r.home / "volta.coopera-join"))
    assert issued.get("code"), issued
    plain = p.run("join_import", package=issued["path"], code=issued["code"])
    assert "readesão com troca" in plain.get("message", ""), plain
    joined = p.run("join_import", package=issued["path"], code=issued["code"], replace_local_data=True,
                   backup_dir=str(p.home / "backups"), report_path=str(p.home / "so-no-barracao.csv"))
    assert joined.get("replaced_local_data") is True, joined
    assert joined["sync_generation_id"] == new_generation
    assert Path(joined["backup_path"]).is_file()
    only_p = _rows(joined["report_path"])
    assert sorted((row["Identidade da estação de origem (suporte)"], row["Sequência (suporte)"], row["Situação"]) for row in only_p) == [
        (p.device_id, "2", "Não chegou à estação principal"),
        (r.device_id, str(K + 2), "A estação principal tem outra versão deste registro")]
    names = sorted(row["Resumo"] for row in only_p)
    assert names == ["Só no barracão depois do recomeço", "Versão de R2 entregue a P"]

    # P passa a ter exatamente o cadastro de R, na geração nova.
    assert p.run("status")["members"] == r.run("status")["members"]
    assert p.run("status")["generation_id"] == new_generation
    assert "Só no barracão depois do recomeço" not in p.run("status")["members"]

    # Retomada nos dois sentidos.
    assert "id" in r.run("member", name="Segunda da geração 2")
    assert _deliver(r, p, "lote-g2-r")["applied"] == 1
    assert "id" in p.run("member", name="Barracão na geração 2")
    back = _deliver(p, r, "lote-g2-p")
    assert back["applied"] == 1 and back["conflicts"] == 0 and back["rejected"] == 0, back
    final_r, final_p = r.run("status"), p.run("status")
    assert final_r["members"] == final_p["members"]
    assert final_p["local_counter"] == 1 and final_r["local_counter"] == 2

    # O pacote de readesão não serve uma segunda vez.
    again = p.run("join_import", package=issued["path"], code=issued["code"], replace_local_data=True,
                  backup_dir=str(p.home / "backups"), report_path=str(p.home / "de-novo.csv"))
    assert "error" in again, again
    assert os.getpid() not in r.pids + p.pids
    assert len(r.pids) == r._calls and len(p.pids) == p._calls
