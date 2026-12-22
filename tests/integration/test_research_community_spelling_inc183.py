# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 183 — extrator científico: grafia das comunidades e grupo sem comunidade (rodada 4, onda 4).

C-12. DECISÃO (14/12/2026, responsável pelo produto: "Maiúscula, espaço e acento"): nomes de
comunidade que diferem só em maiúsculas, espaços repetidos ou acentos contam como a mesma comunidade
na contagem do limite e no código anônimo. O nome no cadastro não muda.

DECISÃO (14/12/2026, responsável pelo produto: "Juntar com OUTRAS"): cooperados sem comunidade
informada, quando são menos de 5, saem como ``COMUNIDADE-OUTRAS``; com 5 ou mais, seguem como
``COMUNIDADE-INDETERMINADA``.
"""

from __future__ import annotations

import uuid

import pytest

from coopera.application.dtos import UserDTO
from coopera.application.pseudonymization_service import PseudonymizationService, community_key
from coopera.application.session_context import SessionContext
from coopera.domain.entities import Member
from coopera.domain.value_objects import UserRole
from tests.integration.test_research_extractor_order_inc165 import _sheet_rows


@pytest.fixture(autouse=True)
def _admin():
    SessionContext.set_current_user(
        UserDTO(id="adm", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR)
    )
    yield
    SessionContext.clear()


def _add(member_repo, communities, start):
    for n, community in enumerate(communities):
        member_repo.add(Member(id=str(uuid.UUID(int=start + n)), name=f"Pessoa {start + n}", community=community))


def _labels(report_service, tmp_path):
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx")
    return [r["Comunidade_Anonima"] for r in _sheet_rows(path, "Cooperados_Anonimizados")]


# --- C-12: grafias da mesma comunidade -------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Vila Alta", "vila alta"),
        ("Vila Alta", "VILA  ALTA"),
        ("Vila Alta", " Vila\tAlta "),
        ("São José", "Sao Jose"),
        ("Ilha das Onças", "ILHA DAS ONCAS"),
        ("Cajueiro", "Cajueiro"),
    ],
)
def test_spellings_of_the_same_community_share_a_key(a, b):
    assert community_key(a) == community_key(b)


@pytest.mark.parametrize(("a", "b"), [("Vila Alta", "Vila Baixa"), ("São José", "São João"), ("Rio", "Rio 2")])
def test_different_communities_keep_different_keys(a, b):
    assert community_key(a) != community_key(b)


@pytest.mark.parametrize("empty", [None, "", "   ", "\t"])
def test_empty_community_has_an_empty_key(empty):
    assert community_key(empty) == ""


def test_pseudonym_is_the_same_for_every_spelling():
    service = PseudonymizationService(salt="inc183")
    first = service.get_anonymous_community("São José")
    assert service.get_anonymous_community("sao  jose") == first
    assert service.get_anonymous_community("SÃO JOSÉ") == first
    assert service.get_anonymous_community("Vila Alta") != first


def test_spellings_add_up_to_reach_the_threshold(report_service, member_repo, tmp_path):
    # 5 grafias de "São José": nenhuma chega a 5 sozinha, juntas chegam.
    _add(member_repo, ["São José", "Sao Jose", "SÃO JOSÉ", "são  josé", "Sao José"], 3000)
    labels = _labels(report_service, tmp_path)
    assert labels == ["COMUNIDADE-01"] * 5


def test_spellings_share_one_code_in_the_export(report_service, member_repo, tmp_path):
    _add(member_repo, ["Vila Alta", "vila alta", "VILA  ALTA", "Vila Alta", "Vila  alta", "Vila Alta"], 3100)
    _add(member_repo, ["Cajueiro"] * 5, 3200)
    labels = _labels(report_service, tmp_path)
    assert sorted(labels.count(label) for label in set(labels)) == [5, 6]
    assert set(labels) == {"COMUNIDADE-01", "COMUNIDADE-02"}


# --- Cooperados sem comunidade ---------------------------------------------------------------------


def test_fewer_than_five_without_community_join_the_small_group(report_service, member_repo, tmp_path):
    _add(member_repo, ["Cajueiro"] * 5, 3300)
    _add(member_repo, [None, "", "  ", None], 3400)
    labels = _labels(report_service, tmp_path)
    assert labels.count("COMUNIDADE-OUTRAS") == 4
    assert "COMUNIDADE-INDETERMINADA" not in labels


def test_five_without_community_stay_undetermined(report_service, member_repo, tmp_path):
    _add(member_repo, ["Cajueiro"] * 5, 3500)
    _add(member_repo, [None, "", "  ", None, None], 3600)
    labels = _labels(report_service, tmp_path)
    assert labels.count("COMUNIDADE-INDETERMINADA") == 5
    assert "COMUNIDADE-OUTRAS" not in labels
