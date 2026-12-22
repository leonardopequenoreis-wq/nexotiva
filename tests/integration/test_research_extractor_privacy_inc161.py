# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 161: decisão 6 do responsável pelo produto (12/12/2026), "Pseudônimo maior e mês".

* O pseudônimo do cooperado tem 12 caracteres hexadecimais (antes 6) e a exportação confere que
  dois cooperados nunca recebem o mesmo pseudônimo.
* Todas as datas da base analítica saem como ano-mês (AAAA-MM), nunca o dia.
Bases sintéticas; fuso fixado em UTC-3 (Belém).
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from sqlalchemy import update

from coopera.application.dtos import UserDTO
from coopera.application.pseudonymization_service import PseudonymizationService
from coopera.application.session_context import SessionContext
from coopera.domain.entities import Member, Product, ProductionCost, ProductionRecord
from coopera.domain.value_objects import AllocationMethod, CostCategory, UserRole
from coopera.infrastructure.database.models import MemberModel
from coopera.utils import formatting
from tests.integration.test_economic_indicators_service import _create_buyer, _create_sale

PSEUDONYM = re.compile(r"^COOP-[0-9A-F]{12}$")
MONTH = re.compile(r"^\d{4}-\d{2}$")
DATE_COLUMNS = {
    "Cooperados_Anonimizados": ("Data_Ingresso", "Data_Cadastro_Sistema"),
    "Entregas_Producao": ("Data_Colheita",),
    "Comercializacao_Vendas": ("Data_Venda",),
    "Custos_Producao": ("Data_Custo",),
}


@pytest.fixture(autouse=True)
def _belem_admin(monkeypatch):
    monkeypatch.setattr(formatting, "local_timezone", lambda: timezone(timedelta(hours=-3)))
    SessionContext.set_current_user(
        UserDTO(id="adm", username="adm", full_name="Adm", role=UserRole.ADMINISTRADOR)
    )
    yield
    SessionContext.clear()


# --- Pseudônimo -----------------------------------------------------------------------------


def test_pseudonym_has_twelve_hex_characters():
    service = PseudonymizationService(salt="sal-fixo")
    anon = service.get_anonymous_member_id("uuid-membro-1")
    assert PSEUDONYM.match(anon), anon
    assert service.get_anonymous_member_id("uuid-membro-1") == anon


class _CollidingPseudonyms(PseudonymizationService):
    """Força a primeira tentativa de todo cooperado a dar o mesmo resumo (colisão garantida)."""

    def _digest(self, member_id: str, attempt: int) -> str:
        if attempt == 0:
            return "ab" * 32
        return super()._digest(member_id, attempt)


def test_colliding_pseudonyms_are_resolved_to_distinct_codes():
    service = _CollidingPseudonyms(salt="sal-fixo")
    first = service.get_anonymous_member_id("uuid-a")
    second = service.get_anonymous_member_id("uuid-b")
    third = service.get_anonymous_member_id("uuid-c")
    assert first == "COOP-ABABABABABAB"
    assert len({first, second, third}) == 3
    assert all(PSEUDONYM.match(code) for code in (first, second, third))
    # Continua reproduzível dentro da mesma exportação.
    assert service.get_anonymous_member_id("uuid-b") == second


def test_collision_resolution_does_not_depend_on_the_cache_of_the_same_member():
    service = _CollidingPseudonyms(salt="sal-fixo")
    codes = [service.get_anonymous_member_id(f"uuid-{n}") for n in range(20)]
    assert len(set(codes)) == 20


# --- Datas por mês --------------------------------------------------------------------------


def _sheet_rows(path, sheet: str) -> list[dict[str, object]]:
    wb = load_workbook(path)
    try:
        rows = list(wb[sheet].iter_rows(values_only=True))
    finally:
        wb.close()
    first_column = {
        "Cooperados_Anonimizados": "ID_Anonimo", "Entregas_Producao": "Data_Colheita",
        "Comercializacao_Vendas": "Data_Venda", "Custos_Producao": "Data_Custo",
    }[sheet]
    h = next(i for i, row in enumerate(rows) if first_column in row)
    header = [cell for cell in rows[h] if cell is not None]
    return [dict(zip(header, row, strict=False)) for row in rows[h + 1:] if row[0]]


@pytest.fixture
def dataset(report_service, member_repo, product_repo, production_repo, sale_repo, cost_repo, db_session, tmp_path):
    member = member_repo.add(
        Member(name="Cooperada da Virada", community="Vila de Beja", admission_date=date(2019, 3, 15))
    )
    # 01:30 UTC de 1º/1/2027 ainda é 31/12/2026 em Belém: o mês local é dezembro.
    db_session.execute(
        update(MemberModel).where(MemberModel.id == member.id)
        .values(created_at=datetime(2027, 1, 1, 1, 30, tzinfo=UTC))
    )
    db_session.commit()
    product = product_repo.add(Product(name="Açaí Inc161", default_unit="kg", is_active=True))
    production_repo.add(ProductionRecord(
        member_id=member.id, product_id=product.id, quantity=Decimal("10.000"), unit="kg",
        production_date=date(2026, 11, 20),
    ))
    _create_sale(sale_repo, _create_buyer(db_session), date(2026, 10, 7),
                 [(product.id, Decimal("2.000"), Decimal("15.00"))])
    cost_repo.add(ProductionCost(
        cost_date=date(2026, 9, 3), category=CostCategory.INPUTS, amount=Decimal("40.00"),
        description="Insumo Inc161", allocation_method=AllocationMethod.DIRECT, product_id=product.id,
    ))
    return report_service.export_anonymized_research_dataset(tmp_path / "base.xlsx", format_type="xlsx")


def test_every_date_in_the_dataset_is_year_month(dataset):
    for sheet, columns in DATE_COLUMNS.items():
        rows = _sheet_rows(dataset, sheet)
        assert rows, sheet
        for row in rows:
            for column in columns:
                value = row[column]
                if value in (None, ""):
                    continue
                assert MONTH.match(str(value)), (sheet, column, value)


def test_month_values_and_local_month_of_registration(dataset):
    (member_row,) = _sheet_rows(dataset, "Cooperados_Anonimizados")
    assert member_row["Data_Ingresso"] == "2019-03"
    assert member_row["Data_Cadastro_Sistema"] == "2026-12"  # mês local, não o de UTC (2027-01)
    assert PSEUDONYM.match(member_row["ID_Anonimo"])
    production = _sheet_rows(dataset, "Entregas_Producao")
    assert [r["Data_Colheita"] for r in production] == ["2026-11"]
    assert production[0]["Produtor_Anonimo"] == member_row["ID_Anonimo"]
    assert [r["Data_Venda"] for r in _sheet_rows(dataset, "Comercializacao_Vendas")] == ["2026-10"]
    assert [r["Data_Custo"] for r in _sheet_rows(dataset, "Custos_Producao")] == ["2026-09"]


def test_csv_fallback_also_uses_month(report_service, member_repo, product_repo, production_repo, tmp_path):
    member = member_repo.add(Member(name="Cooperado CSV", community="Ramal"))
    product = product_repo.add(Product(name="Cacau Inc161", default_unit="kg", is_active=True))
    production_repo.add(ProductionRecord(
        member_id=member.id, product_id=product.id, quantity=Decimal("1.000"), unit="kg",
        production_date=date(2026, 8, 30),
    ))
    path = report_service.export_anonymized_research_dataset(tmp_path / "base.csv", format_type="csv")
    text = path.read_text(encoding="utf-8-sig")
    assert "2026-08" in text and "2026-08-30" not in text


def test_each_retry_after_a_collision_hashes_different_material():
    """Sem o contador no material, um cooperado com colisão real repetiria o mesmo código para sempre."""
    import hashlib

    service = PseudonymizationService(salt="sal-fixo")
    assert service._digest("uuid-x", 0) == hashlib.sha256(b"sal-fixo:uuid-x").hexdigest()
    assert service._digest("uuid-x", 1) == hashlib.sha256(b"sal-fixo:uuid-x:1").hexdigest()
    assert len({service._digest("uuid-x", n) for n in range(5)}) == 5
