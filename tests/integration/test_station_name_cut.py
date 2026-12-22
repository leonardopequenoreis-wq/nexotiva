# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Nome longo da cooperativa sugerido como nome da estação sem partir palavra (incremento 71, 6/12/2026).

Decisão do responsável pelo produto ("Cortar no último espaço", 6/12/2026): quando o nome fantasia (ou a
razão social) passa de 128 caracteres, a sugestão para no último espaço que cabe, sem espaço nem
pontuação solta no fim. Sem espaço nos primeiros 128 caracteres, corta em 128. Até 128, nada muda.
"""

from __future__ import annotations

import pytest

from coopera.application.sync.spoke_join import STATION_NAME_MAX_LENGTH, fit_station_name
from tests.integration.test_spoke_join import NEW, join  # noqa: F401 - fixture
from tests.integration.test_sync_hub_name_cooperative import _register_cooperative

LONG = ("Cooperativa Mista dos Produtores Agroextrativistas, Pescadores Artesanais Ribeirinhos e Agricultores Familiares "
        "das Ilhas e Várzeas do Baixo Tocantins e Região")


def test_example_name_is_longer_than_the_limit():
    assert len(LONG) > STATION_NAME_MAX_LENGTH == 128


def test_long_name_stops_at_the_last_whole_word():
    cut = fit_station_name(LONG)
    assert len(cut) <= 128
    assert LONG.startswith(cut) and LONG[len(cut)] == " "  # a palavra seguinte não coube inteira
    assert cut == ("Cooperativa Mista dos Produtores Agroextrativistas, Pescadores Artesanais Ribeirinhos e Agricultores "
                   "Familiares das Ilhas e")


@pytest.mark.parametrize("name", ["Cooperativa Açaí do Marajó", "x" * 128, ("palavra " * 16).strip()])
def test_name_up_to_the_limit_is_kept(name):
    assert len(name) <= 128
    assert fit_station_name(name) == name


def test_cut_exactly_before_a_space_keeps_all_128_characters():
    name = "a" * 120 + " bbbbbbb" + " depois"  # 128 caracteres e depois um espaço
    assert len(name[:128]) == 128 and name[128] == " "
    assert fit_station_name(name) == name[:128]


@pytest.mark.parametrize("tail", [", ", " - ", " – ", "; ", ": ", " / ", " (", " & "])
def test_no_loose_punctuation_at_the_end(tail):
    name = "Cooperativa " + "b" * 100 + tail + "P" * 30  # a palavra depois da pontuação não cabe
    cut = fit_station_name(name)
    assert cut == "Cooperativa " + "b" * 100, (tail, cut)


def test_without_any_space_it_cuts_at_the_limit():
    name = "C" * 200
    assert fit_station_name(name) == "C" * 128


def test_surrounding_spaces_are_ignored_and_result_is_a_valid_station_name():
    cut = fit_station_name("   " + LONG + "   ")
    assert cut == fit_station_name(LONG) and cut == cut.strip()


def test_suggestion_uses_the_rule_and_the_package_accepts_it(join, tmp_path):  # noqa: F811
    _register_cooperative(LONG[:200])
    suggestion = join["h"].suggest_hub_device_name()
    assert suggestion == fit_station_name(LONG)
    issued = join["h"].export_join_package(spoke_device_id=NEW, spoke_device_name="Barracão",
                                           output_path=tmp_path / "c.coopera-join", hub_device_name=suggestion)
    assert issued.join_code
