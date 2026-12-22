# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 173 — extrator científico junta comunidades pequenas (quase-identificador).

DECISÃO (13/12/2026, responsável pelo produto: "Agrupar abaixo de 5"): comunidade com menos de 5
cooperados na base sai como ``COMUNIDADE-OUTRAS`` e não recebe número; as demais seguem numeradas
pela ordem de aparição (Inc 165). Desde o Inc 183 (decisão "Juntar com OUTRAS", 14/12/2026),
menos de 5 cooperados sem comunidade também saem como ``COMUNIDADE-OUTRAS``.
"""

from __future__ import annotations

import uuid

import pytest

from coopera.application import report_service as report_module
from coopera.application.dtos import UserDTO
from coopera.application.pseudonymization_service import PseudonymizationService
from coopera.application.session_context import SessionContext
from coopera.domain.entities import Member
from coopera.domain.value_objects import UserRole
from tests.integration.test_research_extractor_order_inc165 import _sheet_rows

# 6 + 5 + 4 + 1 cooperados, mais 2 sem comunidade; "Beira Rio " com espaço conta junto.
POPULATION = (
    [("Vila Alta", 6), ("Beira Rio", 4), ("Beira Rio ", 1), ("Cajueiro", 4), ("Ilha Pequena", 1), (None, 2)]
)


@pytest.fixture(autouse=True)
def _admin():
    SessionContext.set_current_user(
        UserDTO(id="adm", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR)
    )
    yield
    SessionContext.clear()


@pytest.fixture
def members(member_repo):
    created = []
    n = 0
    for community, count in POPULATION:
        for _ in range(count):
            n += 1
            created.append(
                member_repo.add(
                    Member(id=str(uuid.UUID(int=1000 + n)), name=f"Pessoa {n:02d}", community=community)
                )
            )
    return created


def _labels(report_service, tmp_path):
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx")
    return [r["Comunidade_Anonima"] for r in _sheet_rows(path, "Cooperados_Anonimizados")]


def test_threshold_is_five():
    assert report_module.MIN_COMMUNITY_MEMBERS == 5
    assert report_module.SMALL_COMMUNITIES_LABEL == "COMUNIDADE-OUTRAS"


def test_small_communities_are_grouped(report_service, members, tmp_path):
    labels = _labels(report_service, tmp_path)
    assert len(labels) == len(members)
    # Cajueiro (4), Ilha Pequena (1) e os 2 sem comunidade (Inc 183)
    assert labels.count("COMUNIDADE-OUTRAS") == 4 + 1 + 2
    assert "COMUNIDADE-INDETERMINADA" not in labels


def test_communities_at_the_threshold_keep_a_number(report_service, members, tmp_path):
    labels = _labels(report_service, tmp_path)
    numbered = sorted({label for label in labels if label[-2:].isdigit()})
    assert numbered == ["COMUNIDADE-01", "COMUNIDADE-02"]  # Vila Alta (6) e Beira Rio (5)
    assert sorted(labels.count(label) for label in numbered) == [5, 6]


class _FixedSalt(PseudonymizationService):
    def __init__(self, salt: str | None = None):
        super().__init__(salt="inc173-0")  # com este sal, uma comunidade pequena vem primeiro


def test_grouping_does_not_consume_numbers(report_service, member_repo, tmp_path, monkeypatch):
    monkeypatch.setattr(report_module, "PseudonymizationService", _FixedSalt)
    for n in range(5):
        member_repo.add(Member(id=str(uuid.UUID(int=2000 + n)), name=f"Grande {n}", community="Grande"))
    for n in range(6):
        member_repo.add(
            Member(id=str(uuid.UUID(int=2100 + n)), name=f"Sozinha {n}", community=f"Pequena {n}")
        )
    labels = _labels(report_service, tmp_path)
    # Pré-condição: uma comunidade pequena aparece antes da grande, senão o teste não provaria nada.
    assert labels[0] == "COMUNIDADE-OUTRAS"
    assert set(labels) == {"COMUNIDADE-01", "COMUNIDADE-OUTRAS"}
