# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 165: N01 da 3ª auditoria independente (12/12/2026) — a ordem das linhas não pode reidentificar.

Antes, a aba ``Cooperados_Anonimizados`` saía na ordem alfabética do nome civil e ``COMUNIDADE-NN``
era numerada nessa mesma ordem: quem tivesse a lista nominal da cooperativa refazia o mapa
nome ↔ pseudônimo. As outras abas saíam na ordem do dia, que também ajuda a cruzar registros.

Regra agora:
* cooperados em ordem do pseudônimo (que depende do sal aleatório de cada exportação);
* comunidades numeradas pela primeira aparição nessa ordem, nunca pela ordem dos nomes;
* produção, vendas e custos ordenados pelas próprias colunas da planilha (mês, pseudônimo ou
  tipo, cultura...), nunca pelo dia.
Bases sintéticas; sal fixo só no teste, para o resultado ser reproduzível.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from coopera.application import report_service as report_module
from coopera.application.dtos import UserDTO
from coopera.application.pseudonymization_service import PseudonymizationService
from coopera.application.session_context import SessionContext
from coopera.domain.entities import Member, Product, ProductionCost, ProductionRecord
from coopera.domain.value_objects import AllocationMethod, CostCategory, UserRole
from tests.integration.test_economic_indicators_service import _create_buyer, _create_sale

SALT = "inc165-b"  # com estes ids, a ordem do pseudônimo inverte a ordem das comunidades
NAMES = ["Ana", "Bruno", "Carla", "Davi", "Elisa", "Fabio", "Gabi", "Hugo", "Iara", "Joao"]
COMMUNITIES = ["Vila Alta", "Beira Rio", "Cajueiro"]
FIRST_COLUMN = {
    "Cooperados_Anonimizados": "ID_Anonimo",
    "Entregas_Producao": "Data_Colheita",
    "Comercializacao_Vendas": "Data_Venda",
    "Custos_Producao": "Data_Custo",
}


class _FixedSalt(PseudonymizationService):
    def __init__(self, salt: str | None = None):
        super().__init__(salt=SALT)


@pytest.fixture(autouse=True)
def _admin_and_fixed_salt(monkeypatch):
    monkeypatch.setattr(report_module, "PseudonymizationService", _FixedSalt)
    # Este arquivo testa só a ordem; o agrupamento de comunidades pequenas (Inc 173) tem teste próprio.
    monkeypatch.setattr(report_module, "MIN_COMMUNITY_MEMBERS", 1)
    SessionContext.set_current_user(
        UserDTO(id="adm", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR)
    )
    yield
    SessionContext.clear()


def _member_id(n: int) -> str:
    return str(uuid.UUID(int=n + 1))


def _sheet_rows(path, sheet: str) -> list[dict[str, object]]:
    wb = load_workbook(path)
    try:
        rows = list(wb[sheet].iter_rows(values_only=True))
    finally:
        wb.close()
    h = next(i for i, row in enumerate(rows) if FIRST_COLUMN[sheet] in row)
    header = [cell for cell in rows[h] if cell is not None]
    return [dict(zip(header, row, strict=False)) for row in rows[h + 1:] if row[0]]


@pytest.fixture
def members(member_repo):
    return [
        member_repo.add(Member(id=_member_id(n), name=name, community=COMMUNITIES[n % 3]))
        for n, name in enumerate(NAMES)
    ]


def _expected_anon(members) -> dict[str, str]:
    pseudo = _FixedSalt()
    return {m.name: pseudo.get_anonymous_member_id(m.id) for m in members}


def test_salt_used_here_really_differs_from_name_order(members):
    """Pré-condição do teste: sem ela, a ordem antiga e a nova coincidiriam por acaso."""
    anon = _expected_anon(members)
    by_pseudonym = sorted(NAMES, key=anon.__getitem__)
    assert by_pseudonym != NAMES
    first_seen = list(dict.fromkeys(COMMUNITIES[NAMES.index(n) % 3] for n in by_pseudonym))
    assert first_seen == ["Cajueiro", "Beira Rio", "Vila Alta"]


def test_member_rows_follow_the_pseudonym_not_the_civil_name(report_service, members, tmp_path):
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx")
    rows = _sheet_rows(path, "Cooperados_Anonimizados")
    ids = [r["ID_Anonimo"] for r in rows]
    assert ids == sorted(ids)
    anon = _expected_anon(members)
    name_of = {code: name for name, code in anon.items()}
    assert [name_of[code] for code in ids] == sorted(NAMES, key=anon.__getitem__)
    assert [name_of[code] for code in ids] != NAMES  # nunca a ordem alfabética do nome civil


def test_community_numbers_follow_the_row_order_not_the_names(report_service, members, tmp_path):
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx")
    rows = _sheet_rows(path, "Cooperados_Anonimizados")
    labels = [r["Comunidade_Anonima"] for r in rows]
    first_seen = list(dict.fromkeys(labels))
    assert first_seen == ["COMUNIDADE-01", "COMUNIDADE-02", "COMUNIDADE-03"]
    anon = _expected_anon(members)
    label_of = {r["ID_Anonimo"]: r["Comunidade_Anonima"] for r in rows}
    # "Ana" (1ª em ordem alfabética, Vila Alta) não recebe COMUNIDADE-01: Vila Alta aparece por último.
    assert label_of[anon["Ana"]] == "COMUNIDADE-03"
    assert label_of[anon["Carla"]] == "COMUNIDADE-01"  # Cajueiro aparece primeiro nesta ordem
    assert label_of[anon["Bruno"]] == "COMUNIDADE-02"


def _non_decreasing(rows, columns) -> bool:
    keys = [tuple(str(r[c]) for c in columns) for r in rows]
    return keys == sorted(keys)


def test_production_rows_follow_month_and_pseudonym_not_the_day(
    report_service, members, product_repo, production_repo, tmp_path
):
    product = product_repo.add(Product(name="Açaí Inc165", default_unit="kg", is_active=True))
    by_name = {m.name: m for m in members}
    # Dias fora de qualquer ordem: Carla 15, Elisa 2, Iara 28 (mesmo mês).
    for name, day in (("Iara", 28), ("Carla", 15), ("Elisa", 2)):
        production_repo.add(ProductionRecord(
            member_id=by_name[name].id, product_id=product.id, quantity=Decimal("1.000"),
            unit="kg", production_date=date(2026, 11, day),
        ))
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx")
    rows = _sheet_rows(path, "Entregas_Producao")
    anon = _expected_anon(members)
    assert [r["Produtor_Anonimo"] for r in rows] == sorted(anon[n] for n in ("Iara", "Carla", "Elisa"))
    assert _non_decreasing(rows, ("Data_Colheita", "Produtor_Anonimo", "Cultura"))


def test_sales_rows_follow_month_and_columns_not_the_day(
    report_service, members, product_repo, sale_repo, db_session, tmp_path
):
    buyer = _create_buyer(db_session)
    for name, day in (("Cacau Inc165", 25), ("Açaí Inc165", 15), ("Babaçu Inc165", 5)):
        product = product_repo.add(Product(name=name, default_unit="kg", is_active=True))
        _create_sale(sale_repo, buyer, date(2026, 10, day), [(product.id, Decimal("1.000"), Decimal("2.00"))])
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx")
    rows = _sheet_rows(path, "Comercializacao_Vendas")
    assert [r["Cultura"] for r in rows] == ["Açaí Inc165", "Babaçu Inc165", "Cacau Inc165"]
    assert _non_decreasing(rows, ("Data_Venda", "Tipo_Comprador", "Cultura"))


def test_cost_rows_follow_month_and_columns_not_the_day(
    report_service, members, product_repo, cost_repo, tmp_path
):
    for name, day in (("Cacau Inc165", 25), ("Açaí Inc165", 15), ("Babaçu Inc165", 5)):
        product = product_repo.add(Product(name=name, default_unit="kg", is_active=True))
        cost_repo.add(ProductionCost(
            cost_date=date(2026, 9, day), category=CostCategory.INPUTS, amount=Decimal("10.00"),
            description=f"Insumo {name}", allocation_method=AllocationMethod.DIRECT, product_id=product.id,
        ))
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx")
    rows = _sheet_rows(path, "Custos_Producao")
    assert [r["Cultura_Alvo"] for r in rows] == ["Açaí Inc165", "Babaçu Inc165", "Cacau Inc165"]
    assert _non_decreasing(rows, ("Data_Custo", "Categoria_Custo", "Metodo_Alocacao", "Cultura_Alvo"))


def test_csv_fallback_is_also_ordered_by_month_and_pseudonym(
    report_service, members, product_repo, production_repo, tmp_path
):
    product = product_repo.add(Product(name="Cupuaçu Inc165", default_unit="kg", is_active=True))
    by_name = {m.name: m for m in members}
    for name, day in (("Iara", 28), ("Carla", 15), ("Elisa", 2)):
        production_repo.add(ProductionRecord(
            member_id=by_name[name].id, product_id=product.id, quantity=Decimal("1.000"),
            unit="kg", production_date=date(2026, 8, day),
        ))
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.csv", format_type="csv")
    text = path.read_text(encoding="utf-8-sig")
    anon = _expected_anon(members)
    positions = [text.index(code) for code in sorted(anon[n] for n in ("Iara", "Carla", "Elisa"))]
    assert positions == sorted(positions)


def test_each_export_still_gets_its_own_random_salt():
    """A ordem só protege porque o sal muda a cada exportação (Inc 161): a fábrica não fixa sal."""
    a, b = PseudonymizationService(), PseudonymizationService()
    assert a.get_anonymous_member_id("uuid-x") != b.get_anonymous_member_id("uuid-x")
