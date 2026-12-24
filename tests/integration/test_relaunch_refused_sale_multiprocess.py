# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Roteiro de relançamento de uma venda recusada, ponta a ponta (incremento 72, 6/12/2026).

Processos separados (base SQLite, identidade e keystore DPAPI próprios; as estações só trocam arquivos).
A venda do Barracão sai com a data escrita com fuso, como faria uma estação de outra implementação, e a
Sede a recusa (incremento 68). Segue-se o roteiro que a tela de sincronização mostra:

1. no Barracão (origem): cancelar a venda recusada e relançá-la inteira;
2. trocar os pacotes;
3. na Sede: descartar, com um só motivo e num só pedido, todas as pendências que esperam a venda recusada
   (o item e o cancelamento; incremento 75).

No fim, as duas estações têm o mesmo estoque, as mesmas movimentações e as mesmas vendas válidas; a
venda recusada fica cancelada na origem e ausente na Sede. Único passo simulado: a escrita com fuso,
com ``keep_origin_head`` (a estação de outra implementação guarda o registro no formato dela).
"""

from __future__ import annotations

import secrets
import sys

import pytest

from tests.integration.test_recovery_multiprocess import Station, _join
from tests.integration.test_rotation_multiprocess import _deliver

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Keystore DPAPI exige Windows.")

DAY = "2026-12-05"
BELEM_NIGHT = "2026-12-05T23:00:00-03:00"
REASON = "Venda recusada fora do padrão; cancelada e relançada no Barracão"


def _valid_sales(business: dict) -> list:
    return sorted(sale for sale in business["sales"] if "CANCELLED" not in sale[4])


def test_relaunch_guide_leaves_both_stations_consistent(tmp_path):
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    sede = Station(tmp_path, "estacao-sede-relance", credentials)
    barracao = Station(tmp_path, "estacao-barracao-relance", credentials)
    sede.run("init")
    barracao.run("init")
    sede.run("activate_hub")
    _join(sede, barracao, "Sede", "Barracão")
    product = barracao.run("product", name="Açaí do Barracão")["id"]
    buyer = barracao.run("buyer", name="Mercado do Barracão")["id"]
    assert "id" in barracao.run("stock_entry", product_id=product, quantity="100", date=DAY)
    items = [{"product_id": product, "quantity": "2", "unit_price": "4.50"}]
    assert _deliver(barracao, sede, "lote-cadastros").get("rejected") == 0

    refused = barracao.run("sale", buyer_id=buyer, date=DAY, items=items)["id"]
    barracao.run("rewrite_sale_wire_date", sale_id=refused, value=BELEM_NIGHT, keep_origin_head=True)
    assert _deliver(barracao, sede, "lote-com-fuso").get("rejected") == 1
    first = sede.run("pending_reasons")["pending"]
    assert [(p["entity_type"], p["operation"], p["waiting_on_entity_id"]) for p in first] == [
        ("SaleItem", "CREATE", refused)], first
    assert "Como resolver:" in first[0]["text"] and "«Barracão»" in first[0]["text"]

    # 1. Origem: cancela a venda recusada e relança.
    cancelled = barracao.run("cancel_sale", sale_id=refused)
    assert "CANCELLED" in cancelled.get("status", ""), cancelled
    relaunched = barracao.run("sale", buyer_id=buyer, date=DAY, items=items)["id"]

    # 2. Troca de pacotes: nada é aplicado enquanto o item espera.
    held = _deliver(barracao, sede, "lote-relance")
    assert held.get("applied") == 0 and held.get("rejected") == 0, held
    assert relaunched not in sede.run("sales", day=DAY)["sales"]

    # 3. Sede: um só pedido, com motivo, descarta o que espera a venda recusada: o item e o cancelamento
    # (incremento 75, "Descartar todas de uma vez"; o cancelamento só fica pendente depois que o item sai).
    discarded = sede.run("discard_waiting", refused_id=refused, reason=REASON)["discarded"]
    assert [(d["entity_type"], d["operation"], d["resumed"]) for d in discarded] == [
        ("SaleItem", "CREATE", True), ("Sale", "UPDATE", True)], discarded
    assert discarded[1]["entity_id"] == refused
    status = sede.run("status")
    assert set(status["inbox"]) <= {"APPLIED", "REJECTED"}, status  # nada esperando nem guardado
    assert not sede.run("pending_reasons")["pending"]

    # Resultado: as duas estações conferem.
    at_sede, at_barracao = sede.run("business"), barracao.run("business")
    assert at_sede["stock"] == at_barracao["stock"], (at_sede["stock"], at_barracao["stock"])
    assert at_sede["movements"] == at_barracao["movements"]
    assert _valid_sales(at_sede) == _valid_sales(at_barracao)
    assert [s[0] for s in _valid_sales(at_sede)] == [relaunched]
    assert refused not in [s[0] for s in at_sede["sales"]]  # nunca gravada na Sede
    assert [s[4] for s in at_barracao["sales"] if s[0] == refused] == ["SaleStatus.CANCELLED"]
    # Rodada 6: a venda cancelada e o estorno dela se anulam; não contam como entrada nem saída.
    assert at_sede["stock"][0][1:] == ["98.000", "100.000", "2.000"]
