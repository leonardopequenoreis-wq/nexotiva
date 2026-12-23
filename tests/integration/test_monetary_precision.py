# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Precisão monetária com valores grandes no SQLite (4/12/2026).

O SQLite não tem tipo decimal: colunas ``Numeric(12, 2)`` e ``Numeric(12, 3)`` são gravadas como
ponto flutuante (``REAL``) e o SQLAlchemy devolve ``Decimal`` formatado na escala da coluna. Dentro
do limite de 12 dígitos significativos, o ponto flutuante de 64 bits (15 dígitos exatos) guarda o
valor sem perda. As garantias medidas aqui:

* ida e volta exatas até o teto de cada coluna, inclusive na leitura crua do banco;
* casas extras digitadas são recusadas (22/12/2026); as de conta interna (``Decimal``) são
  arredondadas (meio para cima) **antes** de gravar, e o banco guarda o valor já arredondado (somas
  feitas pelo banco não veem subcentavos);
* valores acima do teto são recusados;
* a entrada pela sincronização recusa valor com mais casas ou mais dígitos do que a coluna aceita,
  em vez de gravá-lo cru.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from coopera.application.dtos import TransactionCreateDTO
from coopera.application.finance_service import FinanceService
from coopera.application.sync.reconciliation_service import _coerce_column_value
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import TransactionType
from coopera.infrastructure.database.models import (
    FinancialTransactionModel,
    InventoryMovementModel,
    ProductionCostModel,
    ReceivingModel,
    SaleItemModel,
    SaleModel,
)

MONEY_MAX = Decimal("9999999999.99")
QUANTITY_MAX = Decimal("999999999.999")


def _record(finance_service: FinanceService, amount, kind=TransactionType.ENTRADA, day=10):
    category = next(c for c in finance_service.list_categories() if c.category_type == kind)
    return finance_service.record_transaction(TransactionCreateDTO(
        transaction_date=date(2026, 11, day), description="Lançamento sintético de precisão",
        amount=amount, transaction_type=kind, category_id=category.id,
    ))


def _raw(db_session, transaction_id):
    """Valor e tipo físicos gravados no SQLite, sem o processador ``Numeric`` do SQLAlchemy."""
    return db_session.execute(
        text("SELECT amount, typeof(amount) FROM financial_transactions WHERE id = :id"),
        {"id": transaction_id},
    ).one()


@pytest.mark.parametrize("amount", ["9999999999.99", "0.01", "1234567890.12", "8765432109.87"])
def test_large_and_small_amounts_round_trip_exactly(finance_service, db_session, amount):
    saved = _record(finance_service, Decimal(amount))
    assert saved.amount == Decimal(amount)
    reread = next(t for t in finance_service.list_transactions() if t.id == saved.id)
    assert reread.amount == Decimal(amount) and str(reread.amount) == amount
    raw, kind = _raw(db_session, saved.id)
    assert kind == "real" and Decimal(repr(raw)) == Decimal(amount)


@pytest.mark.parametrize(("computed", "stored"), [
    ("0.105", "0.11"), ("2.675", "2.68"), ("1234.565", "1234.57"), ("0.005", "0.01"),
])
def test_extra_decimals_are_rounded_half_up_before_reaching_the_database(
    finance_service, db_session, computed, stored
):
    """Sem o arredondamento prévio, o banco guardaria 2.675 e a leitura mostraria 2.67."""
    saved = _record(finance_service, Decimal(computed))
    assert str(saved.amount) == stored
    raw, _kind = _raw(db_session, saved.id)
    assert Decimal(repr(raw)) == Decimal(stored)


@pytest.mark.parametrize("typed", ["0,105", "2,675", "1.234,565", "0,005"])
def test_extra_decimals_typed_by_a_person_are_refused_and_nothing_is_saved(finance_service, db_session, typed):
    """Regra de 22/12/2026: o que foi digitado é gravado igual ou recusado, nunca arredondado calado."""
    before = db_session.execute(text("SELECT count(*) FROM financial_transactions")).scalar()
    with pytest.raises(ValueError, match="no máximo 2 casas"):
        _record(finance_service, typed)
    assert db_session.execute(text("SELECT count(*) FROM financial_transactions")).scalar() == before


@pytest.mark.parametrize("amount", ["10000000000.00", Decimal("9999999999.995"), "-10000000000"])
def test_amounts_above_the_column_limit_are_refused(finance_service, db_session, amount):
    before = db_session.execute(text("SELECT count(*) FROM financial_transactions")).scalar()
    with pytest.raises(Exception, match="limite"):
        _record(finance_service, amount)
    assert db_session.execute(text("SELECT count(*) FROM financial_transactions")).scalar() == before


def test_totals_of_many_large_and_small_amounts_are_exact(finance_service):
    """Fórmula: saldo = Σ entradas − Σ saídas, somado em ``Decimal`` (nunca em ponto flutuante)."""
    for _ in range(3):
        _record(finance_service, MONEY_MAX)
    for _ in range(200):
        _record(finance_service, "0,10", TransactionType.SAIDA, day=11)
    _record(finance_service, "0,01", TransactionType.SAIDA, day=12)
    summary = finance_service.get_monthly_summary(2026, 11)
    assert summary.total_income == Decimal("29999999999.97")
    assert summary.total_expenses == Decimal("20.01")
    assert summary.net_balance == Decimal("29999999979.96")


MONEY_COLUMNS = [
    FinancialTransactionModel.__table__.c.amount, SaleModel.__table__.c.total_amount,
    SaleItemModel.__table__.c.unit_price, SaleItemModel.__table__.c.subtotal,
    ProductionCostModel.__table__.c.amount, InventoryMovementModel.__table__.c.unit_cost,
]
QUANTITY_COLUMNS = [
    SaleItemModel.__table__.c.quantity, InventoryMovementModel.__table__.c.quantity,
    ReceivingModel.__table__.c.net_quantity,
]


@pytest.mark.parametrize("column", MONEY_COLUMNS, ids=lambda c: f"{c.table.name}.{c.name}")
def test_sync_input_accepts_money_within_column_limits(column):
    for value in ("9999999999.99", "-9999999999.99", "0.01", "7.5", "0", 12):
        assert _coerce_column_value(column, value) == Decimal(str(value))


@pytest.mark.parametrize("column", MONEY_COLUMNS, ids=lambda c: f"{c.table.name}.{c.name}")
@pytest.mark.parametrize("value", ["0.105", "2.675", "9999999999.999", "10000000000.00", "1E+11"])
def test_sync_input_refuses_money_beyond_column_scale_or_precision(column, value):
    with pytest.raises(ValidationError, match=r"casas decimais|dígitos|fora da faixa"):
        _coerce_column_value(column, value)


@pytest.mark.parametrize("column", QUANTITY_COLUMNS, ids=lambda c: f"{c.table.name}.{c.name}")
def test_sync_input_quantity_limits(column):
    assert _coerce_column_value(column, str(QUANTITY_MAX)) == QUANTITY_MAX
    assert _coerce_column_value(column, "0.125") == Decimal("0.125")
    for value in ("0.0005", "1000000000.000", "9999999999.999"):
        with pytest.raises(ValidationError, match=r"casas decimais|dígitos|fora da faixa"):
            _coerce_column_value(column, value)


def test_sync_refusal_message_is_plain_portuguese():
    with pytest.raises(ValidationError) as excinfo:
        _coerce_column_value(SaleModel.__table__.c.total_amount, "0.105")
    message = str(excinfo.value)
    assert "total_amount" in message and "2 casas decimais" in message


# --- Proteção na própria coluna e varredura somente leitura (4/12/2026) ---------------------

def test_exact_rule_accepts_only_exact_decimals_that_fit():
    from coopera.utils.validators import exact_decimal_for_column

    assert exact_decimal_for_column(Decimal("7.500"), 12, 2, "x") == Decimal("7.5")
    assert exact_decimal_for_column(12, 12, 3, "x") == Decimal(12)
    assert exact_decimal_for_column(MONEY_MAX, 12, 2, "x") == MONEY_MAX
    for bad, message in ((7.5, "decimal exato"), ("7.50", "decimal exato"), (True, "decimal exato"),
                         (Decimal("NaN"), "finito"), (Decimal("0.105"), "casas decimais"),
                         (Decimal(10000000000), "dígitos")):
        with pytest.raises(ValueError, match=message):
            exact_decimal_for_column(bad, 12, 2, "x")


@pytest.mark.parametrize(("value", "message"), [
    (Decimal("0.105"), "casas decimais"), (Decimal("10000000000.00"), "dígitos"), (7.5, "decimal exato"),
])
def test_column_refuses_inexact_value_on_write_even_bypassing_services(
    finance_service, db_session, value, message
):
    """Um serviço que esquecesse de arredondar não consegue gravar valor cru."""
    from sqlalchemy.exc import StatementError

    saved = _record(finance_service, "10,00")
    row = db_session.get(FinancialTransactionModel, saved.id)
    row.amount = value
    with pytest.raises(StatementError, match=message):
        db_session.flush()
    db_session.rollback()
    assert Decimal(repr(_raw(db_session, saved.id)[0])) == Decimal("10.00")


def _inject_raw(db_session, saved_ids):
    """Simula valores gravados antes da proteção (SQL direto, sem o tipo da coluna)."""
    db_session.execute(text("UPDATE financial_transactions SET amount = 0.105 WHERE id = :id"), {"id": saved_ids[0]})
    db_session.execute(text("UPDATE financial_transactions SET amount = 'doze reais' WHERE id = :id"),
                       {"id": saved_ids[1]})
    db_session.execute(text("UPDATE financial_transactions SET amount = 12345678901.5 WHERE id = :id"),
                       {"id": saved_ids[2]})
    db_session.commit()


def test_scan_lists_inexact_values_without_changing_anything(finance_service, db_session):
    from coopera.application.numeric_integrity import (
        REASON_INEXACT,
        REASON_NOT_NUMBER,
        exact_numeric_columns,
        scan_inexact_numeric_values,
    )

    ids = [_record(finance_service, amount).id for amount in ("1,00", "2,00", "3,00", "9.999.999.999,99")]
    clean = scan_inexact_numeric_values(db_session)
    assert clean.clean and clean.values_checked >= 4
    # 28 até a 012; 013-018 acrescentaram 13 (Inc 116); a 019 acrescentou 9 e a 021 acrescentou paid_amount.
    # Inc 208: + sale_payments.amount.
    assert clean.columns_checked == len(exact_numeric_columns()) == 53
    assert ("sales", "paid_amount", 12, 2) in exact_numeric_columns()

    _inject_raw(db_session, ids)
    dump_before = db_session.execute(text("SELECT id, amount FROM financial_transactions ORDER BY id")).all()
    result = scan_inexact_numeric_values(db_session)
    found = {(item.record_id, item.reason, item.stored_value) for item in result.problems}
    assert found == {
        (ids[0], REASON_INEXACT, "0.105"), (ids[1], REASON_NOT_NUMBER, "doze reais"),
        (ids[2], REASON_INEXACT, "12345678901.5"),
    }
    assert {item.table + "." + item.column for item in result.problems} == {"financial_transactions.amount"}
    assert db_session.execute(text("SELECT id, amount FROM financial_transactions ORDER BY id")).all() == dump_before


def _load_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "scan_numeric_values.py"
    spec = importlib.util.spec_from_file_location("scan_numeric_values_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_reads_a_copy_without_touching_it(finance_service, db_session, tmp_path, capsys):
    import hashlib
    import sqlite3

    ids = [_record(finance_service, amount).id for amount in ("1,00", "2,00", "3,00")]
    _inject_raw(db_session, ids)
    copy = tmp_path / "copia.db"
    source = sqlite3.connect(db_session.get_bind().url.database)
    target = sqlite3.connect(copy)
    source.backup(target)
    source.close()
    target.close()
    digest = hashlib.sha256(copy.read_bytes()).hexdigest()

    assert _load_script().main(["scan", str(copy)]) == 1
    output = capsys.readouterr().out
    assert "problemas: 3" in output and "NAO_E_NUMERO" in output and "INEXATO" in output
    assert hashlib.sha256(copy.read_bytes()).hexdigest() == digest
    assert sorted(p.name for p in tmp_path.iterdir()) == ["copia.db"]  # nada de -wal/-shm


def test_script_refuses_production_paths_and_missing_files(tmp_path, monkeypatch, capsys):
    script = _load_script()
    local = tmp_path / "local"
    production = local / "COOPERA" / "coopera.db"
    production.parent.mkdir(parents=True)
    production.write_bytes(b"nao deve ser aberto")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert script.main(["scan", str(production)]) == 2
    assert "produção" in capsys.readouterr().out
    home_copy = tmp_path / "home" / ".coopera" / "coopera.db"
    home_copy.parent.mkdir(parents=True)
    home_copy.write_bytes(b"x")
    monkeypatch.setattr(script.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert script.main(["scan", str(home_copy)]) == 2
    assert script.main(["scan", str(tmp_path / "nao-existe.db")]) == 2
    assert script.main(["scan"]) == 2
