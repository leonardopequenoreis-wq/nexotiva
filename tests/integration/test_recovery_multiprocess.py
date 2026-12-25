# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ensaio de recuperação com processos independentes no mesmo computador.

Cada operação de cada estação roda num processo novo do sistema operacional, com diretório de
dados, banco SQLite, identidade de dispositivo e keystore DPAPI próprios; as estações só trocam
arquivos (pacotes ``.coopera-data`` e o pacote de adesão ``.coopera-join``). Limites declarados:
mesmo computador e mesmo usuário do Windows. P é uma instalação nova que adere a R com o código de
uso único (sem pareamento provisionado pelo ensaio); uma terceira estação, cópia da base de R,
comprova que a cópia não pode lançar.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_DRIVER = Path(__file__).with_name("recovery_station_driver.py")

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Keystore DPAPI exige Windows.")


class Station:
    def __init__(self, root: Path, device_id: str, credentials: dict):
        self.device_id = device_id
        self.home = root / device_id
        self.data = self.home / "data"
        self.db = self.data / "coopera.db"
        self.data.mkdir(parents=True)
        self._credentials = credentials
        self._calls = 0
        # Um processo novo e já encerrado por chamada. O Windows reaproveita PIDs de processos
        # encerrados, então PIDs repetidos entre chamadas não indicam processo compartilhado.
        self.pids: list[int] = []

    def run(self, command: str, **args) -> dict:
        self._calls += 1
        args_file = self.home / f"args-{self._calls:03d}.json"
        args_file.write_text(json.dumps({**self._credentials, **args}), encoding="utf-8")
        env = os.environ.copy()
        env.update({
            "COOPERA_DATA_DIR": str(self.data),
            "COOPERA_DB_PATH": str(self.db),
            "COOPERA_DEVICE_ID": self.device_id,
            "PYTHONPATH": str(_REPO / "src"),
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONIOENCODING": "utf-8",
        })
        process = subprocess.Popen(
            [sys.executable, "-B", str(_DRIVER), command, str(args_file)],
            cwd=self.home, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace",
        )
        self.pids.append(process.pid)
        try:
            out, err = process.communicate(timeout=180)
        finally:
            args_file.unlink(missing_ok=True)
        lines = [line for line in out.splitlines() if line.startswith("RESULT ")]
        if process.returncode != 0 or not lines:
            pytest.fail(f"{self.device_id} {command}: rc={process.returncode}\n{out[-2000:]}\n{err[-4000:]}")
        return json.loads(lines[-1][len("RESULT "):])


def _copy_database(source: Path, target: Path) -> None:
    with sqlite3.connect(source) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    src.close()
    dst.close()


def _join(hub: Station, spoke: Station, hub_name: str, spoke_name: str) -> dict:
    issued = hub.run("join_export", spoke_id=spoke.device_id, spoke_name=spoke_name, hub_name=hub_name,
                     output=str(hub.home / "adesao.coopera-join"))
    code = issued["code"]
    assert len(code) == 23 and code.count("-") == 3, issued
    wrong = ("2" if code[0] != "2" else "3") + code[1:]
    refused = spoke.run("join_import", package=issued["path"], code=wrong)
    assert refused.get("error") == "SyncCausalError" and "Código de adesão incorreto" in refused["message"]
    assert spoke.run("status")["generation_id"] is None  # nada foi gravado
    joined = spoke.run("join_import", package=issued["path"], code=code.lower())
    assert joined["hub_device_id"] == hub.device_id and joined["hub_device_name"] == hub_name, joined
    assert joined["join_id"] == issued["join_id"]
    return issued


def _assert_code_never_stored(code: str, *stations: Station) -> None:
    """O código de adesão não aparece em nenhum arquivo das estações (bancos, WAL, chaves, logs)."""
    variants = {code.encode(), code.replace("-", "").encode(), code.lower().encode(),
                code.replace("-", "").lower().encode()}
    for station in stations:
        for path in station.home.rglob("*"):
            if path.is_file() and path.suffix != ".json":  # args-*.json do ensaio já são apagados
                data = path.read_bytes()
                assert not any(variant in data for variant in variants), path


# Inc 218: ao gerar a adesão, a principal cria as 12 categorias financeiras padrão, que viram os
# lançamentos 1 a 12 dela e vão no retrato. Os lançamentos seguintes da principal começam em K + 1.
K = 12


def test_restore_recovery_flow_between_independent_processes(tmp_path):
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    r = Station(tmp_path, "estacao-r-ensaio", credentials)
    p = Station(tmp_path, "estacao-p-ensaio", credentials)

    r.run("init")
    p.run("init")  # instalação nova, sem sincronização
    generation = r.run("activate_hub")["generation_id"]
    # Cópia da base de R: sem contador próprio, não pode lançar com a identidade de R (4/12/2026).
    c = Station(tmp_path, "estacao-copia-ensaio", credentials)
    _copy_database(r.db, c.db)
    copied = c.run("member", name="Lançamento na cópia")
    assert copied.get("error") == "SyncDeviceIdentityError", copied
    assert "Lançamento na cópia" not in c.run("status")["members"]
    # P adere com pacote e código de uso único; a adesão já deixa R e P pareados.
    issued = _join(r, p, "Estação R", "Estação P")

    # Operação normal: três lançamentos em R, backup depois do segundo, entrega a P com ACK.
    for name in ("Cooperada sintética 1", "Cooperada sintética 2"):
        assert "id" in r.run("member", name=name)
    backup = r.run("backup", destination=str(r.home / "backups"))["path"]
    assert "id" in r.run("member", name="Cooperada sintética 3")
    batch, ack = r.home / "lote.coopera-data", p.home / "ack.coopera-data"
    assert r.run("export_batch", peer_id=p.device_id, output=str(batch))["events_count"] == 3
    assert p.run("import_batch", peer_id=r.device_id, package=str(batch), ack=str(ack))["applied"] == 3
    assert r.run("import_ack", peer_id=p.device_id, package=str(ack))["acknowledged"] == K + 3
    # P faz um lançamento próprio depois do backup de R; R recebe, aplica e confirma a entrega.
    assert "id" in p.run("member", name="Cooperada cadastrada em P")
    p_batch, r_ack = p.home / "lote-p.coopera-data", r.home / "ack-r.coopera-data"
    assert p.run("export_batch", peer_id=r.device_id, output=str(p_batch))["events_count"] == 1
    assert r.run("import_batch", peer_id=p.device_id, package=str(p_batch), ack=str(r_ack))["applied"] == 1
    assert p.run("import_ack", peer_id=r.device_id, package=str(r_ack))["acknowledged"] == 1
    assert "Cooperada cadastrada em P" in r.run("status")["members"]
    p_before = p.run("status")
    assert p_before["generation_status"] == "ACTIVE" and len(p_before["members"]) == 4

    # Restauração do backup antigo em R: bloqueio preventivo.
    assert r.run("restore", path=backup)["success"]
    restored = r.run("status")
    assert restored["generation_id"] == generation
    assert restored["generation_status"] == "RECOVERY_INCOMPLETE"
    assert restored["local_counter"] == K + 2 and len(restored["members"]) == 2
    blocked = r.run("member", name="Depois da restauração")
    assert "SYNC_RESTORE_RECOVERY_REQUIRED" in blocked.get("message", "")
    assert "até concluir a recuperação em Sincronização" in blocked["message"]  # texto pt-BR íntegro entre processos
    assert "SYNC_RESTORE_RECOVERY_REQUIRED" in r.run(
        "export_batch", peer_id=p.device_id, output=str(r.home / "nao-deve-existir.coopera-data")
    ).get("message", "")
    assert not (r.home / "nao-deve-existir.coopera-data").exists()

    # Evidência sem pedido: autêntica, mas atualidade não comprovada.
    unsolicited = p.run("evidence", peer_id=r.device_id, output=str(p.home / "livre.coopera-data"))["path"]
    assert r.run("compare", peer_id=p.device_id, package=unsolicited)["freshness"] == "NAO_SOLICITADA"

    # Pedido de atualidade R -> P -> R.
    challenge = r.run("challenge", peer_id=p.device_id, output=str(r.home / "pedido.coopera-data"))
    assert challenge["responder_device_id"] == p.device_id
    answer = p.run("respond", peer_id=r.device_id, challenge=str(r.home / "pedido.coopera-data"),
                   output=str(p.home / "resposta.coopera-data"))["path"]
    comparison = r.run("compare", peer_id=p.device_id, package=answer)
    assert comparison["freshness"] == "COMPROVADA"
    assert comparison["challenge_id"] == challenge["challenge_id"]
    assert comparison["local_origin_unknown_locally"] == [[r.device_id, K + 3]]
    assert comparison["local_origin_counter"] == K + 2
    assert comparison["remote_highest_local_origin_sequence"] == K + 3
    assert comparison["sequence_reuse_risk"] is True
    assert comparison["divergent"] == []

    inventory = r.run("inventory")
    peer = next(item for item in inventory["peers"] if item["peer_device_id"] == p.device_id)
    assert peer["last_fresh_comparison"]["sequence_reuse_risk"] is True
    assert inventory["unreadable_records"] == 0

    # Um pedido dirigido a R não pode ser respondido por R (reflexo).
    reflected = r.run("respond", peer_id=p.device_id, challenge=str(r.home / "pedido.coopera-data"),
                      output=str(r.home / "reflexo.coopera-data"))
    assert reflected.get("error") in {"SyncCausalError", "ValidationError"}
    assert not (r.home / "reflexo.coopera-data").exists()

    # Devolução de R:3 por P, guardada em quarentena em R sem aplicar.
    pedido_eventos = r.home / "pedido-eventos.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido_eventos))
    devolucao = p.run("send_events", peer_id=r.device_id, challenge=str(pedido_eventos),
                      output=str(p.home / "devolucao.coopera-data"))["path"]
    guarded = r.run("quarantine", peer_id=p.device_id, package=devolucao)
    assert guarded["freshness"] == "COMPROVADA" and not guarded["already_quarantined"]
    assert guarded["classification"]["recovered_sequences"] == [K + 3]
    assert guarded["classification"]["already_present_sequences"] == [K + 1, K + 2]
    assert guarded["classification"]["divergent_sequences"] == []
    # O lançamento de P que R tinha recebido e perdeu também volta, vindo do journal de P.
    assert guarded["classification"]["other_recovered"] == [[p.device_id, 1]]
    assert guarded["classification"]["other_divergent"] == []
    stored = Path(guarded["quarantine_file"])
    assert stored.is_relative_to(r.data) and stored.read_bytes() == Path(devolucao).read_bytes()
    assert r.run("quarantine", peer_id=p.device_id, package=devolucao)["already_quarantined"] is True
    coverage = r.run("coverage")
    assert coverage["local_counter"] == K + 2 and coverage["highest_known_sequence"] == K + 3
    assert coverage["quarantined_sequences"] == [K + 3] and coverage["missing_sequences"] == []
    assert coverage["damaged_quarantine_packages"] == 0
    assert coverage["other_quarantined"] == [[p.device_id, 1]]
    # Relatório somente leitura: com a confirmação de P posterior à restauração e R:3 em
    # quarentena, o único impedimento restante é aplicar a quarentena.
    readiness = r.run("readiness")
    assert readiness["recovery_pending"] is True and readiness["ready"] is False
    assert readiness["restored_at_utc"] and readiness["required_peers"] == [p.device_id]
    assert [(item["code"], item["count"]) for item in readiness["blockers"]] == [("QUARENTENA_AINDA_NAO_APLICADA", 2)]
    # Reflexo: R não pode usar o próprio pedido para "devolver" eventos a si mesma.
    refused = r.run("send_events", peer_id=p.device_id, challenge=str(pedido_eventos),
                    output=str(r.home / "reflexo-eventos.coopera-data"))
    assert refused.get("error") in {"SyncCausalError", "ValidationError"}
    assert not (r.home / "reflexo-eventos.coopera-data").exists()

    # Até aqui nada foi aplicado: os dados de R são os de logo após a restauração.
    guarded_state = r.run("status")
    assert guarded_state["members"] == restored["members"] and guarded_state["local_counter"] == K + 2
    assert guarded_state["local_journal_count"] == restored["local_journal_count"]
    assert guarded_state["inbox"] == restored["inbox"]

    # Aplicação controlada da quarentena: R:3 e P:1 voltam, a geração continua bloqueada.
    applied = r.run("apply_quarantine")
    assert applied.get("applied_own_sequences") == [K + 3], applied
    assert applied["applied_other"] == [[p.device_id, 1]]
    assert (applied["counter_before"], applied["counter_after"]) == (K + 2, K + 3)
    assert applied["generation_status"] == "RECOVERY_INCOMPLETE" and applied["nothing_to_apply"] is False
    assert r.run("apply_quarantine")["nothing_to_apply"] is True
    applied_state = r.run("status")
    assert applied_state["generation_status"] == "RECOVERY_INCOMPLETE" and applied_state["local_counter"] == K + 3
    assert applied_state["members"] == p_before["members"]  # R volta a ter o mesmo cadastro que P
    assert applied_state["local_journal_count"] == K + 3
    assert "SYNC_RESTORE_RECOVERY_REQUIRED" in r.run("member", name="Ainda bloqueada").get("message", "")

    # Liberação (decisão de 4/12/2026): a confirmação de P é anterior à aplicação e não serve mais.
    after = r.run("readiness")
    assert [(item["code"], item["peer_device_id"]) for item in after["blockers"]] == [
        ("PAR_SEM_CONFIRMACAO_APOS_APLICACAO", p.device_id)
    ]
    early = r.run("release", peers=[p.device_id])
    assert early.get("error") == "SyncRecoveryBlockedError" and "PAR_SEM_CONFIRMACAO_APOS_APLICACAO" in early["message"]
    assert "ainda não pode ser liberada" in early["user_message"], early
    assert f"{p.device_id}: confirmou antes da aplicação" in early["user_message"], early
    assert r.run("status")["generation_status"] == "RECOVERY_INCOMPLETE"
    pedido_final = r.home / "pedido-final.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido_final))
    resposta_final = p.run("respond", peer_id=r.device_id, challenge=str(pedido_final),
                           output=str(p.home / "resposta-final.coopera-data"))["path"]
    final_comparison = r.run("compare", peer_id=p.device_id, package=resposta_final)
    assert final_comparison["freshness"] == "COMPROVADA" and final_comparison["divergent"] == []
    assert final_comparison["sequence_reuse_risk"] is False
    assert final_comparison["local_origin_unknown_locally"] == []
    ready = r.run("readiness")
    assert ready["ready"] is True and ready["blockers"] == [], ready
    assert r.run("release", peers=["outro"]).get("error") == "SyncCausalError"
    released = r.run("release", peers=[p.device_id])
    assert released.get("generation_status") == "ACTIVE", released
    assert released["confirmed_peers"] == [p.device_id] and released["local_counter"] == K + 3

    # Operação normal retomada: novo lançamento em R continua a numeração e chega a P.
    assert "id" in r.run("member", name="Depois da liberação")
    resumed = r.run("status")
    assert resumed["generation_status"] == "ACTIVE" and resumed["local_counter"] == K + 4
    lote_final, ack_final = r.home / "lote-final.coopera-data", p.home / "ack-final.coopera-data"
    assert r.run("export_batch", peer_id=p.device_id, output=str(lote_final))["events_count"] >= 1
    imported = p.run("import_batch", peer_id=r.device_id, package=str(lote_final), ack=str(ack_final))
    assert imported["conflicts"] == 0 and imported["rejected"] == 0, imported
    assert r.run("import_ack", peer_id=p.device_id, package=str(ack_final))["acknowledged"] >= 1
    final_r, final_p = r.run("status"), p.run("status")
    assert final_r["members"] == final_p["members"] == sorted([*p_before["members"], "Depois da liberação"])
    assert final_p["generation_status"] == "ACTIVE"
    assert len(r.pids) == r._calls and len(p.pids) == p._calls
    assert os.getpid() not in r.pids + p.pids
    r_keys, p_keys = list((r.data / "keystore").glob("channel_key_*.dpapi")), list((p.data / "keystore").glob("channel_key_*.dpapi"))
    assert len(r_keys) == 1 and len(p_keys) == 1
    assert r_keys[0].read_bytes() != p_keys[0].read_bytes()
    _assert_code_never_stored(issued["code"], r, p)
    assert credentials["password"] not in json.dumps([final_r, final_p, comparison, inventory, guarded, coverage])


def test_join_with_data_then_sync_both_ways_between_independent_processes(tmp_path):
    """Adesão depois de lançamentos: P recebe o retrato e as duas direções do canal funcionam."""
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    h = Station(tmp_path, "estacao-h-ensaio", credentials)
    n = Station(tmp_path, "estacao-n-ensaio", credentials)
    h.run("init")
    n.run("init")
    h.run("activate_hub")
    for name in ("Cooperada antes da adesão 1", "Cooperada antes da adesão 2"):
        assert "id" in h.run("member", name=name)
    issued = _join(h, n, "Sede", "Barracão")
    assert issued["entities"] == K + 2 and issued["frontiers"] == {h.device_id: K + 2}
    joined = n.run("status")
    assert joined["generation_id"] == h.run("status")["generation_id"]
    assert joined["generation_status"] == "ACTIVE" and joined["local_counter"] == 0
    assert joined["members"] == ["Cooperada antes da adesão 1", "Cooperada antes da adesão 2"]

    # H -> N: só o lançamento novo segue no lote; N confirma a entrega.
    assert "id" in h.run("member", name="Cooperada depois da adesão")
    lote, ack = h.home / "lote.coopera-data", n.home / "ack.coopera-data"
    assert h.run("export_batch", peer_id=n.device_id, output=str(lote))["events_count"] == 1
    imported = n.run("import_batch", peer_id=h.device_id, package=str(lote), ack=str(ack))
    assert imported["applied"] == 1 and imported["conflicts"] == 0 and imported["rejected"] == 0, imported
    # O comprovante leva a fronteira de entrega: K + 2 (retrato) + 1 (lote).
    assert h.run("import_ack", peer_id=n.device_id, package=str(ack))["acknowledged"] == K + 3

    # N -> H: a estação nova lança com numeração própria a partir de 1.
    assert "id" in n.run("member", name="Cooperada cadastrada no barracão")
    assert n.run("status")["local_counter"] == 1
    lote_n, ack_h = n.home / "lote-n.coopera-data", h.home / "ack-h.coopera-data"
    assert n.run("export_batch", peer_id=h.device_id, output=str(lote_n))["events_count"] == 1
    back = h.run("import_batch", peer_id=n.device_id, package=str(lote_n), ack=str(ack_h))
    assert back["applied"] == 1 and back["conflicts"] == 0 and back["rejected"] == 0, back
    assert n.run("import_ack", peer_id=h.device_id, package=str(ack_h))["acknowledged"] == 1
    final_h, final_n = h.run("status"), n.run("status")
    assert final_h["members"] == final_n["members"] and len(final_h["members"]) == 4

    # Segunda adesão com o mesmo pacote: recusada, avisando que a adesão já foi feita.
    again = n.run("join_import", package=issued["path"], code=issued["code"])
    assert again.get("error") == "SyncOperationAlreadyDoneError", again
    assert "já foi feita" in again["user_message"] and "«Sede»" in again["user_message"]
    # Readesão da mesma identidade na estação principal: recusada.
    repeat = h.run("join_export", spoke_id=n.device_id, spoke_name="Barracão", hub_name="Sede",
                   output=str(h.home / "de-novo.coopera-join"))
    assert repeat.get("error") == "SyncCausalError" and not (h.home / "de-novo.coopera-join").exists()
    _assert_code_never_stored(issued["code"], h, n)

    # Revogação auditada: N perdeu o aparelho. H apaga a chave e recusa os pacotes de N.
    assert "id" in n.run("member", name="Lançado antes de N ser revogado")
    lote_tarde = n.home / "lote-tarde.coopera-data"
    assert n.run("export_batch", peer_id=h.device_id, output=str(lote_tarde))["events_count"] == 1
    revoked = h.run("revoke", peer_id=n.device_id, reason="Aparelho perdido no barco")
    assert revoked["keys_removed"] is True and revoked["during_recovery"] is False, revoked
    assert list((h.data / "keystore").glob("channel_key_*.dpapi")) == []
    late = h.run("import_batch", peer_id=n.device_id, package=str(lote_tarde), ack=str(h.home / "x.coopera-data"))
    assert "REVOKED" in late.get("message", ""), late
    assert "Lançado antes de N ser revogado" not in h.run("status")["members"]
    assert "REVOKED" in h.run("export_batch", peer_id=n.device_id, output=str(h.home / "nao.coopera-data")).get("message", "")
    assert h.run("revoke", peer_id=n.device_id, reason="De novo").get("error") == "SyncCausalError"
    assert os.getpid() not in h.pids + n.pids


def test_solo_station_restore_released_by_declaration_between_processes(tmp_path):
    """Sede sem nenhum outro aparelho: restauração, bloqueio e liberação por declaração escrita."""
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    s = Station(tmp_path, "estacao-sede-ensaio", credentials)
    s.run("init")
    s.run("activate_hub")
    assert "id" in s.run("member", name="Antes do backup")
    backup = s.run("backup", destination=str(s.home / "backups"))["path"]
    assert "id" in s.run("member", name="Perdida na restauração")
    assert s.run("restore", path=backup)["success"]
    restored = s.run("status")
    assert restored["generation_status"] == "RECOVERY_INCOMPLETE" and restored["members"] == ["Antes do backup"]
    readiness = s.run("readiness")
    assert [b["code"] for b in readiness["blockers"]] == ["NENHUM_PAR_EXIGIDO"], readiness
    refused = s.run("release", peers=[])
    assert "NENHUM_PAR_EXIGIDO" in refused.get("message", ""), refused
    declaration = "Só este computador da sede usa a base; nenhum outro aparelho recebeu lançamentos."
    released = s.run("release", peers=[], declaration=declaration)
    assert released["released_by_declaration"] is True and released["local_counter"] == 1, released
    assert "id" in s.run("member", name="Depois da liberação")
    final = s.run("status")
    assert final["generation_status"] == "ACTIVE" and final["local_counter"] == 2
    assert final["members"] == ["Antes do backup", "Depois da liberação"]


@pytest.mark.parametrize("case", ["sem_ancora", "fora_da_ancora", "sem_dispositivo"])
def test_station_driver_refuses_non_disposable_environment(tmp_path, case):
    anchor = os.environ.get("COOPERA_TEST_ANCHOR")
    assert anchor, "o bootstrap de testes deve declarar a âncora descartável"
    args = tmp_path / "args.json"
    args.write_text("{}", encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "COOPERA_DATA_DIR": str(tmp_path / "data"), "COOPERA_DB_PATH": str(tmp_path / "data" / "x.db"),
        "COOPERA_DEVICE_ID": "estacao-recusa", "PYTHONPATH": str(_REPO / "src"),
    })
    if case == "sem_ancora":
        env.pop("COOPERA_TEST_ANCHOR")
    elif case == "fora_da_ancora":
        env["COOPERA_TEST_ANCHOR"] = str(tmp_path / "outra-ancora")
    else:
        env.pop("COOPERA_DEVICE_ID")
    result = subprocess.run(
        [sys.executable, "-B", str(_DRIVER), "status", str(args)],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode != 0 and "DRIVER_REFUSED" in result.stderr
    assert not (tmp_path / "data" / "x.db").exists()


def test_quarantine_travels_inside_backup_and_comes_back_between_processes(tmp_path):
    """Quarentena no backup (4/12/2026): a pasta se perde e a restauração do backup a devolve."""
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    r = Station(tmp_path, "estacao-r-quarentena", credentials)
    p = Station(tmp_path, "estacao-p-quarentena", credentials)
    r.run("init")
    p.run("init")
    r.run("activate_hub")
    _join(r, p, "Estação R", "Estação P")
    for name in ("Cooperada sintética 1", "Cooperada sintética 2"):
        assert "id" in r.run("member", name=name)
    old_backup = r.run("backup", destination=str(r.home / "backups"))["path"]
    assert "id" in r.run("member", name="Cooperada sintética 3")
    batch, ack = r.home / "lote.coopera-data", p.home / "ack.coopera-data"
    assert r.run("export_batch", peer_id=p.device_id, output=str(batch))["events_count"] == 3
    assert p.run("import_batch", peer_id=r.device_id, package=str(batch), ack=str(ack))["applied"] == 3
    r.run("import_ack", peer_id=p.device_id, package=str(ack))

    # R restaura o backup antigo e recebe de P o lançamento perdido, guardado em quarentena.
    assert r.run("restore", path=old_backup)["success"]
    pedido = r.home / "pedido.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido))
    devolucao = p.run("send_events", peer_id=r.device_id, challenge=str(pedido),
                      output=str(p.home / "devolucao.coopera-data"))["path"]
    guarded = r.run("quarantine", peer_id=p.device_id, package=devolucao)
    assert guarded["classification"]["recovered_sequences"] == [K + 3]
    folder = r.data / "recovery" / "quarantine"
    copies = sorted(folder.glob("*.coopera-data"))
    assert len(copies) == 1
    content = copies[0].read_bytes()

    # Backup novo leva a cópia guardada; a pasta se perde e a recuperação passa a ver o dano.
    new_backup = r.run("backup", destination=str(r.home / "backups"))["path"]
    copies[0].unlink()
    assert r.run("coverage")["damaged_quarantine_packages"] == 1

    # Restaurar o backup novo devolve a cópia, idêntica, e a quarentena volta a valer.
    assert r.run("restore", path=new_backup)["success"]
    assert copies[0].read_bytes() == content
    coverage = r.run("coverage")
    assert coverage["damaged_quarantine_packages"] == 0 and coverage["quarantined_sequences"] == [K + 3]
    assert r.run("status")["generation_status"] == "RECOVERY_INCOMPLETE"


def _deliver(sender: Station, receiver: Station, name: str, *, new_events: int | None = None,
             resend: bool = False) -> dict:
    """Entrega completa de um lote (com ACK) entre duas estações, só por arquivos."""
    batch, ack = sender.home / f"{name}.coopera-data", receiver.home / f"ack-{name}.coopera-data"
    exported = sender.run("export_batch", peer_id=receiver.device_id, output=str(batch))
    assert exported.get("events_count", 0) >= 1, exported
    imported = receiver.run("import_batch", peer_id=sender.device_id, package=str(batch), ack=str(ack))
    assert imported.get("conflicts") == 0 and imported.get("rejected") == 0, imported
    expected = exported["events_count"] if new_events is None else new_events
    if resend:
        assert 1 <= imported["applied"] <= exported["events_count"], (exported, imported)
    else:
        assert imported["applied"] == expected, (exported, imported)
    # O ACK informa a última sequência de custódia confirmada (acumulada), não o tamanho do lote.
    assert sender.run("import_ack", peer_id=receiver.device_id, package=str(ack))["acknowledged"] >= imported["applied"]
    return {**imported, "exported": exported["events_count"]}


def test_restore_recovery_with_sales_stock_and_receivings_between_processes(tmp_path):
    """Ensaio com vendas, estoque e recebimentos (4/12/2026).

    Depois do backup, R cadastra comprador, lança estoque, vende (itens com valores ``Decimal``) e
    confere uma entrega; P vende do estoque recebido. R restaura o backup antigo, recebe tudo de
    volta pela quarentena, aplica em ordem causal (comprador antes da venda, venda antes dos itens
    e da baixa de estoque, origem antes da entrega) e precisa terminar com o mesmo retrato
    comercial de P, centavo por centavo e grama por grama.
    """
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    r = Station(tmp_path, "estacao-r-vendas", credentials)
    p = Station(tmp_path, "estacao-p-vendas", credentials)
    r.run("init")
    p.run("init")
    r.run("activate_hub")
    _join(r, p, "Estação R", "Estação P")

    member = r.run("member", name="Cooperada sintética da entrega")["id"]
    acai = r.run("product", name="Açaí sintético")["id"]
    castanha = r.run("product", name="Castanha sintética")["id"]
    mercado = r.run("buyer", name="Mercado sintético 1")["id"]
    assert "id" in r.run("stock_entry", product_id=acai, quantity="100.250", date="2026-11-30")
    first = r.run("sale", buyer_id=mercado, date="2026-11-30",
                  items=[{"product_id": acai, "quantity": "10.125", "unit_price": "7.33"}])
    assert "id" in first, first
    _deliver(r, p, "lote-1")
    backup = r.run("backup", destination=str(r.home / "backups"))["path"]
    at_backup = r.run("business")

    # Depois do backup: comprador novo, estoque, venda com dois itens e entrega conferida em R.
    feira = r.run("buyer", name="Feira sintética 2")["id"]
    assert "id" in r.run("stock_entry", product_id=castanha, quantity="50.000", date="2026-12-01")
    second = r.run("sale", buyer_id=feira, date="2026-12-01",
                   items=[{"product_id": castanha, "quantity": "12.345", "unit_price": "19.99"},
                          {"product_id": acai, "quantity": "5.500", "unit_price": "7.33"}])
    assert "id" in second, second
    receipt = r.run("receiving", member_id=member, product_id=acai, origin="Lote sintético da várzea",
                    date="2026-12-02", gross="120.000", tare="20.000", accepted="90.000",
                    reason="Umidade acima do limite")
    assert receipt.get("accepted") == "90.000", receipt
    _deliver(r, p, "lote-2")
    # P vende do estoque recebido ao comprador que R cadastrou depois do backup (dependência entre
    # origens); R recebe a venda de P antes de perder os dados.
    third = p.run("sale", buyer_id=feira, date="2026-12-03",
                  items=[{"product_id": acai, "quantity": "3.000", "unit_price": "8.10"}])
    assert "id" in third, third
    _deliver(p, r, "lote-p")
    target = p.run("business")
    assert r.run("business") == target
    assert len(target["sales"]) == 3 and len(target["receipts"]) == 1
    assert {sale[3] for sale in target["sales"]} == {first["total"], second["total"], third["total"]}

    # Restauração do backup antigo: R volta ao retrato do backup e fica bloqueada.
    assert r.run("restore", path=backup)["success"]
    assert r.run("business") == at_backup
    blocked = r.run("sale", buyer_id=mercado, date="2026-12-04",
                    items=[{"product_id": acai, "quantity": "1.000", "unit_price": "7.33"}])
    assert "SYNC_RESTORE_RECOVERY_REQUIRED" in blocked.get("message", ""), blocked

    # Devolução por P, quarentena e aplicação controlada.
    pedido = r.home / "pedido.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido))
    devolucao = p.run("send_events", peer_id=r.device_id, challenge=str(pedido),
                      output=str(p.home / "devolucao.coopera-data"))["path"]
    guarded = r.run("quarantine", peer_id=p.device_id, package=devolucao)
    classification = guarded["classification"]
    assert classification["divergent_sequences"] == [] and classification["other_divergent"] == []
    assert classification["recovered_sequences"], classification
    assert [origin for origin, _ in classification["other_recovered"]] == [p.device_id] * len(
        classification["other_recovered"])
    assert r.run("business") == at_backup  # guardar não aplica
    applied = r.run("apply_quarantine")
    assert applied.get("generation_status") == "RECOVERY_INCOMPLETE", applied
    assert applied["applied_own_sequences"] == classification["recovered_sequences"]
    recovered = r.run("business")
    assert recovered == target, (recovered, target)

    # Confirmação posterior à aplicação, liberação e operação retomada com nova venda.
    pedido_final = r.home / "pedido-final.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido_final))
    resposta = p.run("respond", peer_id=r.device_id, challenge=str(pedido_final),
                     output=str(p.home / "resposta-final.coopera-data"))["path"]
    comparison = r.run("compare", peer_id=p.device_id, package=resposta)
    assert comparison["divergent"] == [] and comparison["sequence_reuse_risk"] is False, comparison
    released = r.run("release", peers=[p.device_id])
    assert released.get("generation_status") == "ACTIVE", released
    fourth = r.run("sale", buyer_id=feira, date="2026-12-04",
                   items=[{"product_id": castanha, "quantity": "0.655", "unit_price": "21.50"}])
    assert "id" in fourth, fourth
    # A restauração devolveu R ao ponto de entrega do backup: o lote reenvia os 11 eventos do
    # lote-2 (incluindo o InventoryMovement de custódia do recebimento) que P já tem (descartados sem conflito)
    # e só a venda nova (venda, item, baixa) é aplicada.
    final_batch = _deliver(r, p, "lote-final", new_events=3)
    assert final_batch["exported"] == 14, final_batch
    final_r, final_p = r.run("business"), p.run("business")
    assert final_r == final_p and len(final_r["sales"]) == 4
    stock = {row[0]: row[1] for row in final_r["stock"]}
    # Açaí: 100,250 - 10,125 - 5,500 - 3,000 = 81,625 (próprio) + 90,000 (custódia) = 171,625;
    # castanha: 50,000 - 12,345 - 0,655 = 37,000.
    assert stock == {"Açaí sintético": "171.625", "Castanha sintética": "37.000"}, stock


def test_restore_recovery_with_cancellations_and_reversals_between_processes(tmp_path):
    """Ensaio com cancelamentos e estornos (4/12/2026): alterações de registros já existentes.

    Depois do backup, R cancela uma venda e estorna uma entrega que já estavam no backup, além de
    vender e conferir uma entrega nova; P vende e cancela a própria venda. Depois da recuperação,
    R precisa ter o mesmo retrato de P e continuar podendo cancelar e estornar os próprios
    lançamentos recuperados; P continua impedida de cancelar vendas de R.
    """
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    r = Station(tmp_path, "estacao-r-cancela", credentials)
    p = Station(tmp_path, "estacao-p-cancela", credentials)
    r.run("init")
    p.run("init")
    r.run("activate_hub")
    _join(r, p, "Estação R", "Estação P")

    member = r.run("member", name="Cooperada sintética do estorno")["id"]
    acai = r.run("product", name="Açaí sintético")["id"]
    mercado = r.run("buyer", name="Mercado sintético")["id"]
    assert "id" in r.run("stock_entry", product_id=acai, quantity="100.000", date="2026-11-30")
    old_sale = r.run("sale", buyer_id=mercado, date="2026-11-30",
                     items=[{"product_id": acai, "quantity": "10.000", "unit_price": "7.50"}])
    old_receipt = r.run("receiving", member_id=member, product_id=acai, origin="Lote sintético antigo",
                        date="2026-11-30", gross="50.000", tare="5.000", accepted="45.000")
    assert "id" in old_sale and old_receipt.get("accepted") == "45.000", (old_sale, old_receipt)
    _deliver(r, p, "lote-1")
    backup = r.run("backup", destination=str(r.home / "backups"))["path"]
    at_backup = r.run("business")

    # Depois do backup: alterações de registros que o backup já tem, e lançamentos novos.
    assert r.run("cancel_sale", sale_id=old_sale["id"]).get("status") == "SaleStatus.CANCELLED"
    assert r.run("reverse_receiving", receipt_id=old_receipt["id"],
                 reason="Entrega devolvida ao cooperado")["status"] == "REVERSED"
    new_sale = r.run("sale", buyer_id=mercado, date="2026-12-01",
                     items=[{"product_id": acai, "quantity": "4.250", "unit_price": "7.90"}])
    new_receipt = r.run("receiving", member_id=member, product_id=acai, origin="Lote sintético novo",
                        date="2026-12-01", gross="30.000", tare="2.500", accepted="27.500")
    assert "id" in new_sale and new_receipt.get("accepted") == "27.500", (new_sale, new_receipt)
    _deliver(r, p, "lote-2")
    # P só cancela o que ela mesma registrou.
    refused = p.run("cancel_sale", sale_id=new_sale["id"])
    assert "estação que registrou" in refused.get("message", ""), refused
    p_sale = p.run("sale", buyer_id=mercado, date="2026-12-02",
                   items=[{"product_id": acai, "quantity": "2.000", "unit_price": "8.00"}])
    assert p.run("cancel_sale", sale_id=p_sale["id"]).get("status") == "SaleStatus.CANCELLED"
    _deliver(p, r, "lote-p")
    target = p.run("business")
    assert r.run("business") == target
    statuses = {sale[0]: sale[4] for sale in target["sales"]}
    assert statuses == {old_sale["id"]: "SaleStatus.CANCELLED", new_sale["id"]: "SaleStatus.CONFIRMED",
                        p_sale["id"]: "SaleStatus.CANCELLED"}, statuses

    # Restauração, devolução, quarentena e aplicação.
    assert r.run("restore", path=backup)["success"]
    assert r.run("business") == at_backup
    pedido = r.home / "pedido.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido))
    devolucao = p.run("send_events", peer_id=r.device_id, challenge=str(pedido),
                      output=str(p.home / "devolucao.coopera-data"))["path"]
    guarded = r.run("quarantine", peer_id=p.device_id, package=devolucao)
    assert guarded["classification"]["divergent_sequences"] == [], guarded
    assert guarded["classification"]["other_divergent"] == [], guarded
    applied = r.run("apply_quarantine")
    assert applied.get("generation_status") == "RECOVERY_INCOMPLETE", applied
    assert r.run("business") == target

    pedido_final = r.home / "pedido-final.coopera-data"
    r.run("challenge", peer_id=p.device_id, output=str(pedido_final))
    resposta = p.run("respond", peer_id=r.device_id, challenge=str(pedido_final),
                     output=str(p.home / "resposta-final.coopera-data"))["path"]
    assert r.run("compare", peer_id=p.device_id, package=resposta)["divergent"] == []
    assert r.run("release", peers=[p.device_id]).get("generation_status") == "ACTIVE"

    # R continua dona dos próprios lançamentos recuperados: cancela a venda e estorna a entrega.
    cancelled = r.run("cancel_sale", sale_id=new_sale["id"])
    assert cancelled.get("status") == "SaleStatus.CANCELLED", cancelled
    reversed_ = r.run("reverse_receiving", receipt_id=new_receipt["id"], reason="Devolvida após conferência")
    assert reversed_.get("status") == "REVERSED", reversed_
    # E continua sem poder cancelar a venda que P registrou (já cancelada) nem as de outra estação.
    assert "error" in r.run("cancel_sale", sale_id=p_sale["id"])
    # Reenvio conhecido após a restauração: P descarta o que já tem e aplica só as alterações novas.
    final_batch = _deliver(r, p, "lote-final", resend=True)
    assert final_batch["applied"] >= 2, final_batch  # ao menos o cancelamento e o estorno
    final_r, final_p = r.run("business"), p.run("business")
    assert final_r == final_p
    assert {sale[0]: sale[4] for sale in final_r["sales"]} == dict.fromkeys(
        (old_sale["id"], new_sale["id"], p_sale["id"]), "SaleStatus.CANCELLED")
    stock = {row[0]: row[1] for row in final_r["stock"]}
    assert stock == {"Açaí sintético": "100.000"}, stock  # todas as vendas canceladas e estornadas
