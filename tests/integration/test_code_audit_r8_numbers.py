# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varredura de código, rodada 8, etapa 1: contagem em base antiga e extratos bancários (E8B-01, 02 e 07)."""

from datetime import date, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import create_engine, text

from coopera.application.dtos import PhysicalCountItemDTO
from coopera.application.inventory_service import InventoryService
from coopera.domain.bank_statement import parse_ofx_content, read_csv_statement
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.database.connection import get_engine, reset_engine_for_testing
from coopera.infrastructure.database.migration_service import (
    get_alembic_config,
    run_database_migrations,
)

TODAY = date.today()


@pytest.fixture
def old_base(tmp_path):
    """Base da versão 009, com uma entrada de 10 (há 60 dias) e uma perda de 3 (há 30), sem data própria."""
    url = "sqlite:///" + (tmp_path / "v009.db").as_posix()
    command.upgrade(get_alembic_config(db_url=url), "009_performance_indexes_and_cpf_uniqueness")
    old, product = create_engine(url), str(uuid4())
    moves = [(str(uuid4()), "ENTRY_PRODUCTION", 10, 60), (str(uuid4()), "EXIT_LOSS", 3, 30)]
    with old.begin() as conn:
        conn.execute(
            text("INSERT INTO products(id,created_at,updated_at,name) VALUES(:p,:d,:d,'Cacau')"),
            {"p": product, "d": f"{TODAY - timedelta(days=90)} 12:00:00"},
        )
        for move_id, kind, quantity, ago in moves:
            conn.execute(
                text(
                    "INSERT INTO inventory_movements(id,created_at,updated_at,version,device_id,sync_status,"
                    "product_id,movement_type,quantity) VALUES(:i,:d,:d,1,'t','LOCAL_ONLY',:p,:k,:q)"
                ),
                {"i": move_id, "d": f"{TODAY - timedelta(days=ago)} 12:00:00", "p": product, "k": kind, "q": quantity},
            )
    old.dispose()
    run_database_migrations(db_url=url)
    engine = reset_engine_for_testing(url)
    yield InventoryService(), product, [move_id for move_id, *_ in moves]
    engine.dispose()


@pytest.mark.parametrize(("ago", "expected"), [(0, 7), (30, 7), (31, 10), (60, 10), (61, 0)])
def test_balance_of_a_day_includes_movements_recorded_without_their_own_date(old_base, ago, expected):
    service, product, moves = old_base
    for move_id in moves:
        service.regularize_legacy_unit(move_id, "kg", "Conferido no caderno")
    day = TODAY - timedelta(days=ago)
    assert service.own_balances_on(day)[product] == D(expected)
    # A tela e a gravação da contagem fazem a mesma conta.
    assert service.inventory_repo.get_balance_by_product(product, unit="kg", custody_regime="OWN", until=day) == D(expected)


def test_counting_what_is_there_changes_nothing_in_an_old_base(old_base):
    """Antes, contar os 7 kg que existiam lançava mais 7: o saldo ia para 14."""
    service, product, moves = old_base
    for move_id in moves:
        service.regularize_legacy_unit(move_id, "kg", "Conferido no caderno")
    result = service.apply_physical_count(command_id="c1", items=[PhysicalCountItemDTO(product, D(7))], reason="Mensal")
    assert result.movements_created == 0
    assert service.get_product_balance(product).own_balance == D(7)


def test_balance_of_a_day_still_refuses_an_exit_without_unit(old_base):
    service, _product, _moves = old_base
    with pytest.raises(ValidationError, match="unidade das saídas"):
        service.own_balances_on(TODAY)


def test_balances_of_a_day_do_not_ask_the_database_product_by_product(db_session, product_repo):
    from sqlalchemy import event

    from coopera.application.dtos import ProductCreateDTO
    from coopera.application.product_service import ProductService

    for number in range(12):
        ProductService().create_product(ProductCreateDTO(name=f"Produto {number}"))
    asked = []

    def count(_conn, _cursor, statement, *_rest):
        asked.append(statement)

    event.listen(get_engine(), "before_cursor_execute", count)
    try:
        balances = InventoryService().own_balances_on(TODAY)
    finally:
        event.remove(get_engine(), "before_cursor_execute", count)
    assert len(balances) >= 12 and set(balances.values()) == {D(0)}
    assert len(asked) <= 5, asked


# ---------- extratos ----------
def _csv(value):
    return read_csv_statement(f"Data;Histórico;Valor;Tipo\n23/12/2026;Mov;{value};Crédito\n").rows[0].amount


def _ofx(*blocks, end="</OFX>"):
    return parse_ofx_content("<OFX>" + "".join(blocks) + end)


GOOD = "<STMTTRN><DTPOSTED>20261223<TRNAMT>50.00<FITID>a</STMTTRN>"
MISPLACED = ["12.34,56", "1.23,45", "1,23.45", "1.2.3,4", "1234.567,89", "1,2345.00", "..1,00", "1 2,34", "12 34,56"]


@pytest.mark.parametrize("value", MISPLACED)
def test_misplaced_thousands_mark_is_refused(value):
    """Antes, "12.34,56" entrava como 1.234,56."""
    with pytest.raises(ValidationError):
        _csv(value)
    with pytest.raises(ValidationError):
        _ofx(f"<STMTTRN><DTPOSTED>20261223<TRNAMT>{value}<FITID>1</STMTTRN>")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1.234,56", "1234.56"), ("1.234.567,89", "1234567.89"), ("1,234.56", "1234.56"), ("- 12.345,67", "12345.67"),
     ("R$ 1.234,56", "1234.56"), ("-R$ 80,00", "80.00"), ("1 234,56", "1234.56"), ("1234,56", "1234.56")],
)
def test_usual_formats_are_still_read(value, expected):
    assert _csv(value) == D(expected)


@pytest.mark.parametrize(
    ("broken", "missing"),
    [("<STMTTRN><DTPOSTED>20261223<FITID>b</STMTTRN>", "sem valor"), ("<STMTTRN><TRNAMT>-80.00<FITID>b</STMTTRN>", "sem data"),
     ("<STMTTRN><DTPOSTED>20261223<TRNAMT></TRNAMT></STMTTRN>", "sem valor")],
)
def test_incomplete_ofx_entry_is_never_skipped_in_silence(broken, missing):
    with pytest.raises(ValidationError, match=f"lançamento 2 .*{missing}"):
        _ofx(GOOD, broken)


def test_ofx_cut_in_the_middle_is_refused():
    """Download interrompido: -1234.56 chegava cortado e entrava como -12."""
    with pytest.raises(ValidationError, match="incompleto"):
        _ofx(GOOD, "<STMTTRN><DTPOSTED>20261223<TRNAMT>-12", end="")
    assert len(_ofx(GOOD)) == 1
