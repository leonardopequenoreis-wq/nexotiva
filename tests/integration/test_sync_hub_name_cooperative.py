# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Nome da cooperativa como sugestão na primeira adesão (decisão D3, 5/12/2026).

"Preparar adesão de estação" pergunta o nome desta estação. Depois do primeiro pacote vale o último
nome usado (incremento 44). Antes dele, o campo vinha em branco; agora vem com o nome fantasia da
cooperativa cadastrada. Sem cadastro salvo (só o padrão "Minha Cooperativa" em memória), continua
em branco.
"""

from __future__ import annotations

from coopera.application.cooperative_service import CooperativeService, CooperativeUpdateDTO
from tests.integration.test_spoke_join import NEW, join  # noqa: F401 - fixture


def _register_cooperative(trade_name: str) -> None:
    CooperativeService().update_cooperative(CooperativeUpdateDTO(trade_name=trade_name))


def test_first_join_suggests_the_cooperative_name(join):  # noqa: F811
    _register_cooperative("Cooperativa Açaí do Marajó")
    assert join["h"].suggest_hub_device_name() == "Cooperativa Açaí do Marajó"


def test_without_a_saved_cooperative_the_suggestion_stays_empty(join):  # noqa: F811
    # O cadastro padrão ("Minha Cooperativa") existe só em memória: não é um nome escolhido.
    assert join["h"].suggest_hub_device_name() == ""


def test_last_issued_name_wins_over_the_cooperative_name(join, tmp_path):  # noqa: F811
    _register_cooperative("Cooperativa Açaí do Marajó")
    join["h"].export_join_package(spoke_device_id=NEW, spoke_device_name="Barracão",
                                  output_path=tmp_path / "a.coopera-join", hub_device_name="Sede")
    assert join["h"].suggest_hub_device_name() == "Sede"


def test_long_cooperative_name_is_cut_to_a_valid_station_name(join, tmp_path):  # noqa: F811
    _register_cooperative("Cooperativa " + "Agroextrativista " * 11)
    suggestion = join["h"].suggest_hub_device_name()
    assert 0 < len(suggestion) <= 128 and suggestion == suggestion.strip()
    issued = join["h"].export_join_package(spoke_device_id=NEW, spoke_device_name="Barracão",
                                           output_path=tmp_path / "b.coopera-join", hub_device_name=suggestion)
    assert issued.join_code
