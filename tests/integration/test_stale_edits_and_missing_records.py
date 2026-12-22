# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Edição sobre dado velho, registro que não existe mais e arquivos estranhos na pasta de cópias."""

from __future__ import annotations

import copy
import dataclasses
from datetime import date
from decimal import Decimal

import pytest

from coopera.application import backup_service as backup_module
from coopera.application import dtos as d
from coopera.application.report_service import _add_scaled_quantity, _format_quantity
from coopera.application.session_context import SessionContext
from coopera.domain import bank_statement as statement
from coopera.domain import entities as e
from coopera.domain.calculations import calculate_stock_balance, calculate_stock_summary_by_product
from coopera.domain.exceptions import CooperaDomainError, ValidationError
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CostCategory,
    MovementType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository

D = Decimal
DAY = date(2026, 12, 10)
NONE = "00000000-0000-4000-8000-000000000000"


# --- Edição concorrente ---------------------------------------------------------------------------

@pytest.fixture
def saved(db_session):
    """Um registro gravado de cada tipo, com o repositório e o método que o altera."""
    member = MemberRepository(db_session).add(e.Member(name="Ana"))
    product = ProductRepository(db_session).add(e.Product(name="Cacau"))
    finance = FinanceRepository(db_session)
    category = finance.add_category(e.FinancialCategory(name="Feira", category_type=TransactionType.ENTRADA))
    return {
        "cooperado": (MemberRepository(db_session).update, member),
        "produto": (ProductRepository(db_session).update, product),
        "comprador": (BuyerRepository(db_session).update, BuyerRepository(db_session).add(e.Buyer(name="Feirante"))),
        "custo": (ProductionCostRepository(db_session).update, ProductionCostRepository(db_session).add(
            e.ProductionCost(product_id=product.id, description="Adubo", amount=D("5"), cost_date=DAY))),
        "categoria": (finance.update_category, category),
        "lançamento": (finance.update_transaction, finance.add_transaction(e.FinancialTransaction(
            description="Venda", amount=D("5"), category_id=category.id, transaction_date=DAY))),
        "colheita": (ProductionRepository(db_session).update, ProductionRepository(db_session).add(e.ProductionRecord(
            member_id=member.id, product_id=product.id, quantity=D("5"), production_date=DAY))),
    }


@pytest.mark.parametrize("kind", ["cooperado", "produto", "comprador", "custo", "categoria", "lançamento", "colheita"])
def test_older_version_never_overwrites_a_newer_one(saved, kind):
    """Duas janelas abriram o mesmo registro: quem salva por último com o dado velho é recusado."""
    update, entity = saved[kind]
    old = copy.copy(entity)
    updated = update(copy.copy(entity))
    assert updated.version > old.version
    with pytest.raises((CooperaDomainError, ValueError), match=r"[Vv]ers"):
        update(old)
    missing = copy.copy(updated)
    missing.id = NONE
    with pytest.raises((CooperaDomainError, ValueError), match="não encontrad"):
        update(missing)


def test_searches_ignore_accents_and_respect_the_filters(db_session):
    buyers = BuyerRepository(db_session)
    school = buyers.add(e.Buyer(name="Escola São José", document="11.222.333/0001-81", buyer_type=BuyerType.INSTITUCIONAL))
    closed = buyers.add(e.Buyer(name="Escola Fechada", is_active=False))
    assert buyers.get_by_document("11222333000181").id == school.id
    assert buyers.get_by_document("11222333000181", exclude_id=school.id) is None
    assert buyers.get_by_document("sem número") is None
    assert [b.id for b in buyers.search("sao jose")] == [school.id]
    assert {b.id for b in buyers.search("escola", active_only=False)} == {school.id, closed.id}
    assert school.id in {b.id for b in buyers.search("  ")}
    products = ProductRepository(db_session)
    active, retired = products.add(e.Product(name="Açaí")), products.add(e.Product(name="Açaí antigo", is_active=False))
    assert products.get_by_name(" açaí ").id == active.id
    assert [p.id for p in products.search("acai")] == [active.id]
    assert {p.id for p in products.search("acai", active_only=False)} == {active.id, retired.id}
    assert active.id in {p.id for p in products.list_all_historical(include_deleted=False)}
    members = MemberRepository(db_session)
    ana = members.add(e.Member(name="Ana", community="Ramal 1", cpf="52998224725"))
    members.add(e.Member(name="Bia", community=" "))
    assert members.list_communities() == ["Ramal 1"]
    assert members.get_by_cpf("529.982.247-25").id == ana.id
    assert members.get_by_cpf("") is members.get_by_cpf("abc") is None
    costs = ProductionCostRepository(db_session)
    direct = costs.add(e.ProductionCost(product_id=active.id, description="Adubo", amount=D("5"), cost_date=DAY))
    shared = costs.add(e.ProductionCost(
        description="Luz", amount=D("5"), cost_date=DAY, category=CostCategory.INDIRECT,
        allocation_method=AllocationMethod.PROPORTIONAL))
    assert [c.id for c in costs.list_all(product_id=active.id)] == [direct.id]
    assert [c.id for c in costs.list_all(allocation_method=AllocationMethod.PROPORTIONAL)] == [shared.id]


def test_commands_on_people_that_do_not_exist(member_service, user_service):
    for command in (
        lambda: member_service.deactivate_member(NONE),
        lambda: member_service.activate_member(NONE),
        lambda: member_service.update_member(d.MemberUpdateDTO(id=NONE, name="Ana")),
        lambda: user_service.deactivate_user(NONE),
        lambda: user_service.activate_user(NONE),
        lambda: user_service.reset_password(NONE, "frase-sintetica-1"),
        lambda: user_service.update_user(d.UserUpdateDTO(NONE, "Ana", UserRole.GESTOR)),
    ):
        with pytest.raises((CooperaDomainError, ValueError), match=r"não (foi )?encontrad"):
            command()


def test_the_only_administrator_cannot_be_turned_off(auth_service, user_service):
    auth_service.bootstrap_first_admin(full_name="Admin", username="admin.unico", password="frase-sintetica-1")
    auth_service.login(username="admin.unico", password="frase-sintetica-1")
    with pytest.raises(CooperaDomainError):
        user_service.deactivate_user(SessionContext.get_current_user_id())


# --- Pasta de cópias de segurança -----------------------------------------------------------------

def test_strange_files_in_the_backup_folder_are_ignored(backup_service, tmp_path):
    folder = tmp_path / "copias"
    assert backup_service.list_available_backups(folder) == []
    good = backup_service.create_backup(destination_dir=folder)
    (folder / "leia-me.txt").write_text("anotação", encoding="utf-8")
    (folder / "pasta.coopera-backup").mkdir()
    (folder / "quebrada.coopera-backup").write_bytes(b"PK\x03\x04 pela metade")
    assert [b.file_name for b in backup_service.list_available_backups(folder)] == [good.file_name]
    health = backup_service.inspect_backup_health(backup_dir=folder)
    assert (health.backups_count, health.invalid_backups_count) == (1, 1)


def test_automatic_copies_keep_the_newest_and_never_touch_the_manual_ones(backup_service, tmp_path):
    folder = tmp_path / "copias"
    manual = backup_service.create_backup(destination_dir=folder)
    far = date(2030, 1, 1)
    first = backup_service.create_auto_backup_if_stale(destination_dir=folder, reference_date=far, max_auto_backups=0)
    second = backup_service.create_auto_backup_if_stale(destination_dir=folder, reference_date=far, max_auto_backups=1)
    names = {p.name for p in folder.iterdir()}
    assert {manual.file_name, second.file_name} <= names and first.file_name not in names


def test_copy_is_not_started_without_room_or_permission(backup_service, tmp_path, monkeypatch):
    usage = type("Uso", (), {"free": 10 * 1024 * 1024})
    monkeypatch.setattr(backup_module.shutil, "disk_usage", lambda _path: usage)
    with pytest.raises(OSError, match=r"[Ee]spaço"):
        backup_service.create_backup(destination_dir=tmp_path / "cheio")
    assert not list((tmp_path / "cheio").glob("*.coopera-backup"))


# --- Leitura de extrato e quantidades -------------------------------------------------------------

def test_statement_lines_that_say_nothing_are_skipped():
    content = "Data;Valor;Descrição\n01/12/2026;10,00;Venda\n;;\n02/12/2026;0,00;Nada\n03-12-2026;-5,00;Tarifa"
    rows = statement.parse_csv_content(content)
    assert [(r.occurred_on, r.amount) for r in rows] == [(date(2026, 12, 1), D("10.00")), (date(2026, 12, 3), D("5.00"))]
    ofx = "<STMTTRN><DTPOSTED>20261201<TRNAMT>0.00</STMTTRN><STMTTRN><TRNAMT>5</STMTTRN><STMTTRN><DTPOSTED>20261202<TRNAMT>7.50</STMTTRN>"
    assert [r.amount for r in statement.parse_ofx_content(ofx)] == [D("7.50")]


@pytest.mark.parametrize("line", ["01/12/2026;1,2,3", "ontem;1,00", "01/12/2026;99999999999,00", "01/12/2026;dez"])
def test_statement_lines_that_cannot_be_trusted_stop_the_import(line):
    with pytest.raises(ValidationError):
        statement.parse_csv_content(f"Data;Valor\n{line}")


def test_quantities_are_added_without_rounding():
    total = (0, 0)
    for value in (D("1.005"), "2.1", D("-0.5"), D("3E+2"), 4):
        total = _add_scaled_quantity(total, value)
    assert _format_quantity(total) == "306,605"
    assert _format_quantity(None) == "0,00" and _format_quantity("-1.5") == "-1,50" and _format_quantity(D("2E+3")) == "2.000,00"
    assert _format_quantity(1.25) == "1,25"
    for bad in (D("NaN"), D("Infinity"), "sNaN"):
        with pytest.raises(ValueError, match="finito"):
            _format_quantity(bad)
        with pytest.raises(ValueError, match="finito"):
            _add_scaled_quantity((0, 0), bad)


def test_unknown_movement_type_does_not_change_the_balance():
    entry = e.InventoryMovement(product_id="p", movement_type=MovementType.ENTRY_PRODUCTION, quantity=D("5"))
    leave = dataclasses.replace(entry, movement_type=MovementType.EXIT_LOSS, quantity=D("2"))
    odd = dataclasses.replace(entry, movement_type="OUTRO", quantity=D("100"))
    assert calculate_stock_balance([entry, leave, odd]) == D("3.000")
    assert calculate_stock_summary_by_product([entry, leave, odd])["p"] == {
        "entries": D("5.000"), "exits": D("2.000"), "balance": D("3.000"),
    }
