# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 187 — A-N13 e B-N08 (rodada 3, ainda abertos na rodada 4).

A-N13:
- ``_csv_bytes`` (relatório da rotação de geração) dependia da sanitização dos chamadores contra
  fórmula em planilha. Agora neutraliza sozinho o texto que começa com ``=``, ``+``, ``-``, ``@`` ou
  controle; números continuam números.
- ``COOPERA.spec`` rodado direto pulava as travas do ``scripts/build_exe.py``. Agora recusa ambiente
  fora do ``requirements.lock`` e apaga o ``__pycache__`` das migrations antes de empacotar.
- Comentário obsoleto ``DECISÃO PENDENTE`` num teste: a decisão é de 11/12/2026 ("Manter bloqueado").

B-N08 (hipótese das auditorias, medida aqui): o total vendido é somado pelo SQLite (``SUM`` de valores
REAL) e arredondado para 2 casas na leitura. Desde a versão 3.43 o SQLite soma REAL com compensação
(Kahan-Babuska-Neumaier); o Python 3.14 do executável traz o 3.50.4. Medido: centavos pequenos e 1000
vendas no teto da coluna (R$ 9.999.999.999,99) dão o total exato. Sem mudança de código; estes testes
ficam como guarda, para acusar se um SQLite mais antigo ou outra soma entrar.
"""

from __future__ import annotations

import csv
import importlib.metadata
import io
import re
import shutil
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from coopera.application.sync import generation_rotation as rotation
from coopera.domain.value_objects import PaymentStatus, SaleStatus
from coopera.infrastructure.database.models import BuyerModel, SaleModel
from coopera.infrastructure.repositories.sale_repo import SaleRepository

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "COOPERA.spec"
MIGRATIONS = ROOT / "src" / "coopera" / "infrastructure" / "database" / "migrations"


# --- A-N13: CSV da rotação ---------------------------------------------------------------------------


def _cells(content: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))


@pytest.mark.parametrize("hostile", ["=1+1", "+SOMA(A1)", "-2+3", "@cmd", " =HIPERLINK(x)", "\t=1"])
def test_rotation_csv_neutralizes_formulas_by_itself(hostile):
    rows = _cells(rotation._csv_bytes(("Coluna",), [[hostile]]))
    assert rows[1][0] == f"'{hostile}"


def test_rotation_csv_keeps_numbers_and_plain_text():
    rows = _cells(rotation._csv_bytes(("A", "B", "C", "D"), [[-3, 7, "Cooperado 1", None]]))
    assert rows[1] == ["-3", "7", "Cooperado 1", ""]


def test_rotation_csv_does_not_prefix_twice():
    rows = _cells(rotation._csv_bytes(("A",), [["'=já neutralizado"]]))
    assert rows[1][0] == "'=já neutralizado"


# --- A-N13: COOPERA.spec -----------------------------------------------------------------------------


def _pins() -> dict[str, str]:
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    return {name.lower(): version for name, version in re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\\;]+)", lock, re.MULTILINE)}


def _run_spec(monkeypatch, version):
    calls: dict[str, dict] = {}
    removed: list[str] = []

    def factory(kind):
        def make(*args, **kwargs):
            calls[kind] = {"args": args, **kwargs}
            return type(kind, (), {"pure": [], "scripts": [], "binaries": [], "datas": []})()
        return make

    monkeypatch.setattr(importlib.metadata, "version", version)
    monkeypatch.setattr(shutil, "rmtree", lambda path, *a, **k: removed.append(str(path)))
    namespace = {"SPECPATH": str(ROOT), "__file__": str(SPEC)}
    for kind in ("Analysis", "PYZ", "EXE", "COLLECT"):
        namespace[kind] = factory(kind)
    exec(compile(SPEC.read_text(encoding="utf-8"), str(SPEC), "exec"), namespace)  # noqa: S102
    return calls, removed


def test_spec_refuses_an_environment_outside_the_lock(monkeypatch):
    with pytest.raises(SystemExit, match=r"requirements.lock"):
        _run_spec(monkeypatch, lambda name: "0.0.0")


def test_spec_builds_with_the_locked_versions_and_cleans_migrations_cache(monkeypatch):
    (MIGRATIONS / "__pycache__").mkdir(exist_ok=True)  # cache comum depois de rodar os testes
    pins = _pins()
    calls, removed = _run_spec(monkeypatch, lambda name: pins[name.lower()])
    assert "Analysis" in calls and "COLLECT" in calls
    assert any(Path(path) == MIGRATIONS / "__pycache__" for path in removed), removed
    assert all(Path(path).name == "__pycache__" and MIGRATIONS in Path(path).parents for path in removed)


# --- A-N13: comentário obsoleto ----------------------------------------------------------------------


def test_no_pending_decision_marker_left_in_tests():
    stale = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "tests").rglob("*.py")
        if path.name != Path(__file__).name and "# DECISÃO PENDENTE:" in path.read_text(encoding="utf-8")
    ]
    assert stale == []


# --- B-N08: total vendido em centavos exatos ---------------------------------------------------------


def _sale(session, buyer_id: str, amount: str, status: SaleStatus = SaleStatus.CONFIRMED) -> None:
    session.add(SaleModel(
        id=str(uuid.uuid4()), buyer_id=buyer_id, sale_date=datetime(2026, 12, 10, 12),
        status=status.value, payment_status=PaymentStatus.PAID.value, total_amount=Decimal(amount),
    ))


@pytest.fixture
def buyer(db_session):
    model = BuyerModel(id=str(uuid.uuid4()), name="Comprador sintético", buyer_type="DISTRIBUIDOR")
    db_session.add(model)
    db_session.commit()
    return model.id


def test_total_sold_is_exact_in_cents(db_session, buyer):
    for amount in ("0.10", "0.20", "0.30"):
        _sale(db_session, buyer, amount)
    db_session.commit()
    total = SaleRepository(db_session).get_total_sold_in_period(date(2026, 12, 1), date(2026, 12, 31))
    assert total == Decimal("0.60")
    assert total.as_tuple().exponent == -2


def test_total_sold_handles_many_large_values_and_skips_cancelled(db_session, buyer):
    # 1000 vendas no teto da coluna (R$ 9.999.999.999,99): uma soma de ponto flutuante simples perderia centavos.
    for _ in range(1000):
        _sale(db_session, buyer, "9999999999.99")
    _sale(db_session, buyer, "500.00", SaleStatus.CANCELLED)
    db_session.commit()
    total = SaleRepository(db_session).get_total_sold_in_period(date(2026, 12, 1), date(2026, 12, 31))
    assert total == Decimal("9999999999990.00")


def test_total_sold_without_sales_is_zero(db_session):
    total = SaleRepository(db_session).get_total_sold_in_period(date(2026, 12, 1), date(2026, 12, 31))
    assert total == Decimal("0.00") and total.as_tuple().exponent == -2
