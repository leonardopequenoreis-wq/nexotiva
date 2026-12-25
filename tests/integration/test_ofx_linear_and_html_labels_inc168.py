# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 168 — leitura de OFX em tempo linear, teto de lançamentos e rótulos com HTML escapado.

N04 (conferência da auditoria de seg.164.1): ``re.findall(r"<STMTTRN>(.*?)</STMTTRN>")`` ficava
quadrático quando o arquivo não tinha ``</STMTTRN>`` (OFX SGML honesto ou arquivo hostil): cada
abertura varria o resto do arquivo. 20 mil aberturas (180 KB) levavam 18,6 s, e com 10 MB, horas.
Também não havia teto de lançamentos por importação.

N03: três rótulos com HTML interpolavam dados sem ``html.escape`` (nome do cooperado, comprador e
descrição do título); um nome com tags mudava o visual de telas financeiras.
"""

from __future__ import annotations

import os
import time
from decimal import Decimal
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from coopera.application.dtos import UserDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402

# R5-07: a leitura do extrato mora no domínio; o serviço só reexporta os nomes.
from coopera.domain import bank_statement as bank  # noqa: E402
from coopera.domain.exceptions import ValidationError  # noqa: E402
from coopera.domain.value_objects import TitleType, UserRole  # noqa: E402

HEADER = "OFXHEADER:100\nDATA:OFXSGML\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>\n"


def _sgml_block(i: int) -> str:
    """Lançamento em OFX SGML, sem ``</STMTTRN>`` (formato que vários bancos ainda exportam)."""
    return f"<STMTTRN>\n<TRNTYPE>CREDIT\n<DTPOSTED>20261205\n<TRNAMT>10.00\n<FITID>F{i}\n<MEMO>Venda {i}\n"


# --- N04: tempo linear ----------------------------------------------------------------------------


def test_ofx_without_closing_tags_is_read_in_linear_time():
    content = HEADER + "".join(_sgml_block(i) for i in range(4000)) + "</BANKTRANLIST></OFX>"
    started = time.perf_counter()
    rows = bank.parse_ofx_content(content)
    elapsed = time.perf_counter() - started

    assert len(rows) == 4000
    assert rows[0].external_fitid == "F0" and rows[-1].description == "Venda 3999"
    # A leitura antiga levava vários segundos aqui (cresce com o quadrado do arquivo).
    assert elapsed < 1.0, f"leitura do OFX levou {elapsed:.2f} s"


def test_flood_of_empty_transaction_tags_is_refused_quickly():
    content = HEADER + "<STMTTRN>" * 20_000
    started = time.perf_counter()
    with pytest.raises(ValidationError, match="lançamentos demais"):
        bank.parse_ofx_content(content)
    assert time.perf_counter() - started < 1.0


def test_closing_tag_bounds_each_transaction():
    content = (
        "<OFX><BANKTRANLIST>"
        "<STMTTRN><DTPOSTED>20261205<TRNAMT>-25.50<FITID>A1<NAME>Tarifa bancaria</STMTTRN>"
        "</BANKTRANLIST><LEDGERBAL><MEMO>Saldo do dia</MEMO></LEDGERBAL>"
        "<stmttrn><dtposted>20261206<trnamt>40.00<fitid>A2<memo>Deposito</stmttrn></OFX>"
    )
    rows = bank.parse_ofx_content(content)
    assert [(r.external_fitid, r.description, r.amount) for r in rows] == [
        ("A1", "Tarifa bancaria", Decimal("25.50")),
        ("A2", "Deposito", Decimal("40.00")),
    ]


def test_well_formed_xml_ofx_still_works():
    content = (
        "<OFX><STMTTRN><DTPOSTED>20261201</DTPOSTED><TRNAMT>12.34</TRNAMT><FITID>X1</FITID>"
        "<MEMO>Venda</MEMO></STMTTRN></OFX>"
    )
    [row] = bank.parse_ofx_content(content)
    assert (row.external_fitid, row.amount, row.description) == ("X1", Decimal("12.34"), "Venda")


# --- N04: teto de lançamentos ----------------------------------------------------------------------


def test_row_limit_is_ten_thousand_entries():
    assert bank.MAX_STATEMENT_ROWS == 10_000


def test_ofx_with_more_entries_than_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(bank, "MAX_STATEMENT_ROWS", 3)
    assert len(bank.parse_ofx_content(HEADER + "".join(_sgml_block(i) for i in range(3)) + "</OFX>")) == 3
    with pytest.raises(ValidationError, match="lançamentos demais"):
        bank.parse_ofx_content(HEADER + "".join(_sgml_block(i) for i in range(4)))


def test_csv_with_more_entries_than_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(bank, "MAX_STATEMENT_ROWS", 3)

    def csv_with(n: int) -> str:
        return "Data;Descrição;Valor\n" + "".join(f"05/12/2026;Venda {i};10,00\n" for i in range(n))

    assert len(bank.parse_csv_content(csv_with(3))) == 3
    with pytest.raises(ValidationError, match="lançamentos demais"):
        bank.parse_csv_content(csv_with(4))


# --- N03: rótulos com HTML ------------------------------------------------------------------------

HOSTILE = '<img src="\\\\host\\x"><font color="red">Ana</font>'


def _label_texts(dialog) -> str:
    return "\n".join(label.text() for label in dialog.findChildren(QLabel))


def _assert_escaped(dialog) -> None:
    text = _label_texts(dialog)
    assert "<img" not in text and "<font" not in text
    assert "&lt;img" in text


@pytest.fixture
def qt_admin():
    _ = QApplication.instance() or QApplication([])
    SessionContext.set_current_user(
        UserDTO(id="adm-168", username="adm168", full_name="Admin", role=UserRole.ADMINISTRADOR)
    )


def test_settle_title_dialog_escapes_the_title_description(qt_admin):
    from coopera.presentation.views.titles_panel import SettleTitleDialog

    title = SimpleNamespace(
        id="t-168", description=HOSTILE, remaining_amount=Decimal("10.00"), title_type=TitleType.PAYABLE
    )
    dialog = SettleTitleDialog(SimpleNamespace(settlement_categories=lambda _t: ([], None)), title, party=HOSTILE)
    try:
        _assert_escaped(dialog)
    finally:
        dialog.close()


def test_member_account_dialog_escapes_the_member_name(qt_admin, monkeypatch):
    from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog

    monkeypatch.setattr(MemberAccountDialog, "refresh", lambda self: None)
    member = SimpleNamespace(id="m-168", name=HOSTILE, label=HOSTILE, internal_code="C-168", formatted_cpf=None)
    dialog = MemberAccountDialog(object(), member)
    try:
        _assert_escaped(dialog)
    finally:
        dialog.close()


def test_sale_deliveries_dialog_escapes_the_buyer_name(qt_admin, monkeypatch):
    from coopera.presentation.dialogs.sale_deliveries_dialog import SaleDeliveriesDialog

    monkeypatch.setattr(SaleDeliveriesDialog, "refresh", lambda self: None)
    sale = SimpleNamespace(
        id="s-168", buyer_name=HOSTILE, formatted_date="05/12/2026", formatted_total="R$ 10,00", items=[]
    )
    dialog = SaleDeliveriesDialog(object(), sale)
    try:
        _assert_escaped(dialog)
    finally:
        dialog.close()
