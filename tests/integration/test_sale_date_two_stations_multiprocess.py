# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Data da venda entre duas estações, ponta a ponta (incremento 68, 6/12/2026).

Processos separados (base SQLite, identidade e keystore DPAPI próprios; as estações só trocam arquivos):

- uma venda lançada no Barracão para 05/12 chega à Sede em 05/12, e uma lançada na Sede chega ao
  Barracão em 05/12 (decisão "Data como escrita", incremento 67);
- uma venda escrita por outra implementação com horário e fuso ("2026-12-05T23:00:00-03:00") é
  recusada na Sede com o código NON_CANONICAL_PAYLOAD e nada dela é gravado (decisão "Recusar fora do
  padrão"). Antes, ela era aceita e a Sede deixava de conseguir preparar adesão de estação nova
  ("As cabeças de sincronização desta base não conferem com os registros"); agora a adesão continua
  possível;
- efeito conhecido e aceito: o item da venda recusada fica à espera dela, e o que o Barracão mandar
  depois fica guardado na Sede sem ser aplicado, até o administrador da Sede descartar a pendência com
  motivo (caminho que já existia na tela de sincronização, auditado); aí o recebimento retoma.
  Decisão do responsável pelo produto (incremento 75, "Descartar todas de uma vez"): o descarte
  continua manual e com motivo, mas um só pedido descarta tudo o que espera o registro recusado.

O único passo simulado é a escrita da data com fuso (comando ``rewrite_sale_wire_date`` do driver),
porque o Nexotiva sempre envia a meia-noite UTC. Bases sintéticas.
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


def _sale(station: Station, buyer: str, product: str) -> str:
    sale = station.run("sale", buyer_id=buyer, date=DAY,
                       items=[{"product_id": product, "quantity": "2", "unit_price": "4.50"}])
    assert "id" in sale, sale
    return sale["id"]


def _seller(station: Station, place: str) -> tuple[str, str]:
    product = station.run("product", name=f"Açaí do {place}")["id"]
    buyer = station.run("buyer", name=f"Mercado do {place}")["id"]
    assert "id" in station.run("stock_entry", product_id=product, quantity="100", date=DAY)
    return buyer, product


def _assert_on_day(view: dict, sale_id: str) -> None:
    seen = view["sales"][sale_id]
    assert seen["date"] == DAY and seen["text"] == "05/12/2026", seen
    assert seen["stored"].startswith("2026-12-05 00:00:00"), seen  # meia-noite do dia escrito
    assert sale_id in view["on_day"] and sale_id not in view["on_next_day"], view


def test_sale_date_between_two_stations(tmp_path):
    credentials = {"username": "ensaio.admin", "password": "Ensaio " + secrets.token_hex(12)}
    sede = Station(tmp_path, "estacao-sede-data-venda", credentials)
    barracao = Station(tmp_path, "estacao-barracao-data-venda", credentials)
    sede.run("init")
    barracao.run("init")
    sede.run("activate_hub")
    _join(sede, barracao, "Sede", "Barracão")

    # 1. Vendas comuns nos dois sentidos chegam no mesmo dia.
    buyer, product = _seller(barracao, "Barracão")
    common = _sale(barracao, buyer, product)
    sent = _deliver(barracao, sede, "lote-venda-barracao")
    assert sent.get("rejected") == 0 and sent.get("conflicts") == 0, sent
    _assert_on_day(sede.run("sales", day=DAY), common)
    assert sede.run("head_matches", sale_id=common)["matches"]

    sede_buyer, sede_product = _seller(sede, "Sede")
    from_sede = _sale(sede, sede_buyer, sede_product)
    back = _deliver(sede, barracao, "lote-venda-sede")
    assert back.get("rejected") == 0 and back.get("conflicts") == 0, back
    _assert_on_day(barracao.run("sales", day=DAY), from_sede)

    # 2. Venda escrita com horário e fuso por outra implementação (passo simulado): recusada na Sede.
    foreign = _sale(barracao, buyer, product)
    rewritten = barracao.run("rewrite_sale_wire_date", sale_id=foreign, value=BELEM_NIGHT)
    assert rewritten["before"].startswith("2026-12-05T00:00:00") and rewritten["after"] == BELEM_NIGHT, rewritten
    refused = _deliver(barracao, sede, "lote-venda-com-fuso")
    assert refused.get("rejected") == 1 and refused.get("conflicts") == 0, refused
    rejections = sede.run("inbox_rejections")["rejected"]
    assert [(r["entity_type"], r["entity_id"], r["code"]) for r in rejections] == [
        ("Sale", foreign, "NON_CANONICAL_PAYLOAD")], rejections
    reason = rejections[0]["reason"]
    assert "sale_date" in reason and BELEM_NIGHT in reason and "2026-12-05T00:00:00Z" in reason, reason
    assert "Nada foi gravado" in reason
    at_sede = sede.run("sales", day=DAY)
    assert foreign not in at_sede["sales"], at_sede  # nada da venda recusada foi gravado
    _assert_on_day(at_sede, common)

    # 3. A Sede continua podendo preparar adesão de estação nova.
    joined = sede.run("join_export", spoke_id="estacao-nova-data-venda", spoke_name="Galpão", hub_name="Sede",
                      output=str(sede.home / "nova.coopera-join"))
    assert "error" not in joined and joined.get("code"), joined

    # 4. Efeito conhecido e aceito (sem liberação automática, inc. 75): o item da venda recusada espera por ela e o que o Barracão
    #    mandar depois fica guardado na Sede sem ser aplicado.
    assert sede.run("status")["inbox"].get("PENDING_DEPENDENCY") == 1
    assert "id" in barracao.run("member", name="Cooperada lançada depois")
    later = _deliver(barracao, sede, "lote-depois")
    assert later.get("applied") == 0 and later.get("rejected") == 0, later
    status = sede.run("status")
    assert "Cooperada lançada depois" not in status["members"] and status["inbox"].get("RECEIVED", 0) >= 1, status

    # 4b. A tela da Sede diz o que a pendência espera, por quê, o que fazer e o que ela segura (inc. 69).
    reasons = sede.run("pending_reasons")["pending"]
    assert len(reasons) == 1, reasons
    shown = reasons[0]
    assert shown["entity_type"] == "SaleItem" and shown["waiting_on_entity_id"] == foreign, shown
    assert shown["short"] == "Venda recusada (formato diferente)", shown
    assert "«Barracão»" in shown["text"] and "estacao-barracao" not in shown["text"], shown
    assert "relance" in shown["text"] and "seguinte" in shown["text"] and BELEM_NIGHT in shown["text"], shown
    assert shown["blocked_after_count"] >= 1, shown

    # 5. Caminho que já existe (botão "descartar pendência" da tela de sincronização): o administrador da
    #    Sede descarta, com motivo e auditoria, o que esperava pela venda recusada; o recebimento retoma.
    discarded = sede.run("discard_pending", reason="Venda recusada fora do padrão; será relançada na origem")
    assert discarded.get("discarded"), discarded
    assert {d["entity_type"] for d in discarded["discarded"]} == {"SaleItem"}, discarded
    assert discarded["discarded"][-1]["resumed"], discarded
    status = sede.run("status")
    assert "Cooperada lançada depois" in status["members"], status
    assert not status["inbox"].get("PENDING_DEPENDENCY") and not status["inbox"].get("RECEIVED"), status
    assert foreign not in sede.run("sales", day=DAY)["sales"]  # a venda recusada continua fora
