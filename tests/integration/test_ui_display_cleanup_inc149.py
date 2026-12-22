# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Detalhes de exibição (Inc 149, avaliação de UX de 11/12/2026, itens 5, 6, 8, 9 e 10).

5. Pedaços de código interno ao lado dos nomes ("Produtora Célia · 4a8a7112", "Cacau · b560397b").
   Agora o nome aparece sozinho; o pedaço do código só aparece quando dois registros diferentes têm
   o mesmo nome, para não confundir homônimos.
6. Mês como "2026-01" na Análise Gerencial; agora "jan/2026".
8. Números de linha à esquerda das tabelas (Recebimentos, Análise Gerencial, Planejamento,
   Sincronização, venda e unidades legadas).
9. Título repetido em Estoque: o cabeçalho já diz "Controle de Estoque Físico".
10. A lista "A conferir" de Recebimentos não tinha rótulo.
"""

from __future__ import annotations

import os
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from coopera.application.receiving_contracts import (  # noqa: E402
    CustodyPositionDTO,
    ReceivingDTO,
)
from coopera.domain.receiving import ReceivingStatus  # noqa: E402
from coopera.utils.formatting import distinct_labels, format_month  # noqa: E402

SRC = Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation"
ID_A = "4a8a7112-0000-4000-8000-000000000001"
ID_B = "b560397b-0000-4000-8000-000000000002"
ID_C = "c948395e-0000-4000-8000-000000000003"


@pytest.fixture
def qt_app():
    return QApplication.instance() or QApplication([])


# --- 6. Mês por extenso -------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "shown"),
    [("2026-01", "jan/2026"), ("2026-03", "mar/2026"), ("2025-12", "dez/2025"), ("2026-05", "mai/2026")],
)
def test_month_is_shown_as_name_and_year(raw, shown):
    assert format_month(raw) == shown


def test_month_text_that_is_not_a_month_stays_as_it_is():
    assert format_month("") == ""
    assert format_month("2026-13") == "2026-13"


# --- 5. Nome sem código interno, salvo homônimos ------------------------------------------------

def test_unique_names_are_shown_alone_and_homonyms_keep_a_short_code():
    labels = distinct_labels([(ID_A, "Produtora Célia"), (ID_B, "Cacau"), (ID_C, "Cacau")])
    assert labels[ID_A] == "Produtora Célia"
    assert labels[ID_B] == "Cacau · b560397b"
    assert labels[ID_C] == "Cacau · c948395e"


def test_same_record_twice_is_not_a_homonym():
    labels = distinct_labels([(ID_A, "Produtora Célia"), (ID_A, "Produtora Célia")])
    assert labels == {ID_A: "Produtora Célia"}


def test_homonyms_are_found_ignoring_case_and_spaces():
    labels = distinct_labels([(ID_A, "Maria da Silva"), (ID_B, " maria da silva ")])
    assert labels[ID_A].endswith("· 4a8a7112") and labels[ID_B].endswith("· b560397b")


def test_management_ranking_shows_product_names_without_codes(test_engine, monkeypatch):
    from coopera.application.management_service import ManagementService
    from coopera.infrastructure.repositories.management_repo import ManagementRepository

    rows = [("Cacau", ID_A, Decimal("8400.00")), ("Açaí", ID_B, Decimal("100.00")),
            ("Açaí", ID_C, Decimal("50.00"))]
    monkeypatch.setattr(ManagementRepository, "sales", lambda self, start, end: ([Decimal("8550.00")], rows))
    report = ManagementService().analyze(date(2026, 1, 1), date(2026, 1, 31))
    names = [item.name for item in report.sold_products]
    assert names == ["Cacau", "Açaí · b560397b", "Açaí · c948395e"]


def _receipt(member_id: str, member_name: str) -> ReceivingDTO:
    return ReceivingDTO(
        id=f"r-{member_id}", status=ReceivingStatus.PENDING, version=1, occurred_on=date(2026, 12, 9),
        member_id=member_id, member_name=member_name, origin_description="Lote 1", product_name="Castanha",
        unit="kg", net_quantity=Decimal("150.000"), accepted_quantity=None, decision_by=None,
        decision_at=None, decision_reason=None, reversed_by=None, reversed_at=None, reversal_reason=None,
    )


class _ReceivingStub:
    def __init__(self, receipts, positions):
        self.receipts = receipts
        self.positions = positions

    def list_receipts(self, *, pending=False):
        return self.receipts

    def custody_position(self, *args, **kwargs):
        return self.positions

    @staticmethod
    def custody_differences():
        return []

    @staticmethod
    def summarize_custody(positions):
        from coopera.application.receiving_service import ReceivingService

        return ReceivingService.summarize_custody(positions)


def _position(member_id, member_name, product_id, product_name):
    return CustodyPositionDTO(
        product_id=product_id, product_name=product_name, unit="kg", member_id=member_id,
        member_name=member_name, origin_id="o1", origin_description="Lote 1", deliveries=1,
        quantity=Decimal("10.000"), first_on=date(2026, 12, 1), last_on=date(2026, 12, 9),
    )


def _receiving_view(receipts, positions):
    from coopera.presentation.views.receiving_view import ReceivingView

    return ReceivingView(_ReceivingStub(receipts, positions), members=None, products=None)


def test_receiving_tables_show_member_names_without_codes(qt_app):
    view = _receiving_view(
        [_receipt(ID_A, "Produtora Célia"), _receipt(ID_B, "Maria"), _receipt(ID_C, "Maria")],
        [_position(ID_A, "Produtora Célia", ID_B, "Castanha")],
    )
    try:
        view.refresh()
        shown = [view.table.item(row, 1).text() for row in range(view.table.rowCount())]
        assert shown == ["Produtora Célia", "Maria · b560397b", "Maria · c948395e"]
        view.refresh_position()
        assert view.position_table.item(0, 1).text() == "Produtora Célia"
        assert "b560397b" not in view.position_summary.text()
        assert "Castanha" in view.position_summary.text()
    finally:
        view.close()


def test_receiving_summary_keeps_codes_only_for_products_with_the_same_name(qt_app):
    view = _receiving_view([], [_position(ID_A, "Ana", ID_B, "Castanha"), _position(ID_A, "Ana", ID_C, "Castanha")])
    try:
        view.refresh_position()
        assert "Castanha · b560397b" in view.position_summary.text()
        assert "Castanha · c948395e" in view.position_summary.text()
    finally:
        view.close()


# --- 10. Rótulo da lista de Recebimentos --------------------------------------------------------

def test_receiving_filter_has_a_visible_label(qt_app):
    view = _receiving_view([], [])
    try:
        buddies = [label for label in view.findChildren(QLabel) if label.buddy() is view.filter]
        assert len(buddies) == 1
        assert buddies[0].text().replace("&", "") == "Mostrar:"
    finally:
        view.close()


# --- 6 (na tela). Meses da Análise Gerencial ----------------------------------------------------

def test_management_months_table_shows_month_names(qt_app, test_engine):
    from coopera.application.management_service import ManagementService
    from coopera.presentation.views.management_view import ManagementView

    view = ManagementView(ManagementService())
    try:
        view.start.setDate(date(2026, 1, 1))
        view.end.setDate(date(2026, 2, 28))
        view.refresh()
        assert [view.months.item(r, 0).text() for r in range(view.months.rowCount())] == ["jan/2026", "fev/2026"]
        assert "jan/2026" in view.chart.accessibleDescription() + view.chart.accessibleName()
    finally:
        view.close()


# --- 8. Sem números de linha ---------------------------------------------------------------------

def test_every_table_hides_the_row_numbers():
    """Cada QTableWidget/QTableView criado nas telas esconde o cabeçalho vertical (números de linha)."""
    missing = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        created = len(re.findall(r"\bQTable(?:Widget|View)\(", text))
        hidden = text.count("verticalHeader().setVisible(False)")
        if created > hidden:
            missing.append(f"{path.relative_to(SRC)}: {created} tabela(s), {hidden} sem números")
    assert not missing, missing


def test_shared_table_helper_hides_row_numbers(qt_app):
    from coopera.presentation.views.management_view import make_table

    table = make_table("Teste", ["A", "B"])
    assert not table.verticalHeader().isVisibleTo(table)


# --- 9. Estoque sem título repetido -------------------------------------------------------------

def test_inventory_does_not_repeat_the_header_title(qt_app, db_session):
    from coopera.application.inventory_service import InventoryService
    from coopera.application.product_service import ProductService
    from coopera.infrastructure.repositories.audit_repo import AuditRepository
    from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
    from coopera.infrastructure.repositories.product_repo import ProductRepository
    from coopera.presentation.views.inventory_view import InventoryView

    products, audit = ProductRepository(session=db_session), AuditRepository(session=db_session)
    view = InventoryView(
        inventory_service=InventoryService(
            inventory_repo=InventoryRepository(session=db_session), product_repo=products, audit_repo=audit
        ),
        product_service=ProductService(product_repo=products, audit_repo=audit),
    )
    try:
        titles = [lbl.text() for lbl in view.findChildren(QLabel) if "Controle de Estoque" in lbl.text()]
        assert titles == []
    finally:
        view.close()
