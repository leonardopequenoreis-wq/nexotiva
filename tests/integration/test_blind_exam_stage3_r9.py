# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 3 do exame duplo-cego (24/12/2026): L-04/S-05, S-06, L-06 e L-07.

O extrato mostra a dívida que valia no fim do período, o banco só concilia com dinheiro que passou pelo caixa,
o CSV com aspas abertas é recusado e duas contas não são confundidas.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from random import Random
from uuid import uuid4

import pytest
from sqlalchemy import update

from coopera.application.bank_reconciliation_service import BankReconciliationService
from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    PriceFixationCreateDTO,
)
from coopera.application.member_account_service import MemberAccountService
from coopera.domain.bank_statement import parse_ofx_content, read_csv_statement
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import TitleOriginType, TitleStatus, TitleType
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BankStatementEntryModel,
    FinancialTitleModel,
    PriceFixationModel,
)
from tests.integration.test_bank_matching_r6 import _Bank

TODAY = date.today()
D = Decimal


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


class _Money(_Bank):
    def owe(self, amount="1250", day=None, kind=TitleType.PAYABLE):
        return self.svcs.title_service.create_title(FinancialTitleCreateDTO(
            title_type=kind, issue_date=day or ago(60), first_due_date=day or ago(60), total_amount=D(amount),
            origin_type=TitleOriginType.MANUAL, member_id=self.member, description="Repasse",
        ))[0]

    def pay(self, title, amount, day, cash=True):
        return self.svcs.title_service.settle_title(FinancialTitleSettlementCreateDTO(
            title_id=title.id, command_id=str(uuid4()), settlement_date=day, amount=D(amount), record_in_finance=cash,
        ))

    def give_back(self, settlement, day):
        self.svcs.title_service.reverse_settlement(
            settlement.id, command_id=str(uuid4()), reason="Pix devolvido", reversal_date=day
        )

    def account(self, start=None, end=None):
        return MemberAccountService().get_member_account_statement(self.member, start, end)


@pytest.fixture
def coop(db_session):
    return _Money()


# --- L-04/S-05: o extrato do período -------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [TitleType.PAYABLE, TitleType.RECEIVABLE])
def test_debt_reopened_inside_the_period_is_shown(coop, kind):
    title = coop.owe(day=ago(60), kind=kind)
    paid = coop.pay(title, "1250", ago(40))
    coop.give_back(paid, ago(20))

    def position(start, end):
        account = coop.account(start, end)
        is_payable = kind == TitleType.PAYABLE
        rows = account.payable_titles if is_payable else account.receivable_titles
        return len(rows), account.total_payable_open if is_payable else account.total_receivable_open

    assert position(ago(30), ago(10)) == (1, D("1250.00"))  # o estorno caiu dentro do período
    assert position(ago(20), ago(20)) == (1, D("1250.00"))
    assert position(ago(39), ago(21)) == (0, D("0.00"))  # ainda valia a baixa
    assert position(ago(50), ago(30)) == (1, D("0.00"))
    assert position(ago(9), None) == position(None, None) == (1, D("1250.00"))


def test_reopened_and_paid_again_shows_the_movement(coop):
    title = coop.owe(day=ago(60))
    coop.give_back(coop.pay(title, "1250", ago(40)), ago(20))
    coop.pay(title, "1000", ago(15))
    account = coop.account(ago(30), ago(10))
    assert (account.total_payable_settled, account.total_payable_open) == (D("1000.00"), D("250.00"))
    assert account.payable_titles[0].status == TitleStatus.PARTIALLY_SETTLED


@pytest.mark.parametrize("seed", range(4))
def test_open_amount_does_not_depend_on_where_the_period_starts(coop, seed):
    """Sorteia títulos, baixas, estornos e cancelamentos e refaz a conta à parte, por dia."""
    rng = Random(seed)  # noqa: S311 - sorteio de teste
    book = []  # (emissão, valor, movimentos, cancelado em)
    for _ in range(6):
        issued = rng.randint(30, 60)
        value, moves, gone, paid = rng.randint(100, 900), [], None, 0
        title = coop.owe(str(value), ago(issued))
        for _step in range(rng.randint(0, 3)):
            if paid >= value:
                break
            part, day = rng.choice([value - paid, max(1, (value - paid) // 2)]), rng.randint(5, issued)
            settlement = coop.pay(title, str(part), ago(day))
            moves.append((day, part))
            paid += part
            if rng.random() < 0.6:
                back = rng.randint(1, day)
                coop.give_back(settlement, ago(back))
                moves.append((back, -part))
                paid -= part
        if paid == 0 and rng.random() < 0.5:
            coop.svcs.title_service.cancel_title(title.id, reason="Engano")
            gone = rng.randint(0, 4)  # depois de todo movimento, menos os estornos mais novos
            gone = min([gone, *(day for day, _ in moves)])
            _cancelled_on(title.id, ago(gone))
        book.append((issued, value, moves, gone))
    for _ in range(25):
        end = rng.randint(0, 60)
        start = rng.choice([None, rng.randint(end, 60)])
        expected = sum(
            max(0, value - sum(part for day, part in moves if day >= end))  # paga duas vezes até o estorno: zero
            for issued, value, moves, gone in book if issued >= end and gone is None
        )
        account = coop.account(None if start is None else ago(start), ago(end))
        assert account.total_payable_open == expected, (start, end, book)


def test_statement_pdf_shows_the_reopened_debt(coop, tmp_path, monkeypatch):
    coop.give_back(coop.pay(coop.owe(day=ago(60)), "1250", ago(40)), ago(20))
    pages = []
    reports = coop.svcs.report_service
    monkeypatch.setattr(type(reports), "render_html_to_pdf", lambda _self, text, path: pages.append(text) or path)
    reports.generate_member_statement_pdf(coop.member, ago(30), ago(10), tmp_path / "extrato.pdf")
    assert "A Pagar em Aberto:</b> R$ 1.250,00" in pages[0]


def _cancelled_on(title, day):
    """O cancelamento usa a hora do computador; aqui ela é trocada depois."""
    when = datetime.combine(day, time(12)).astimezone(UTC)
    with get_session_factory()() as s:
        for model, column in ((FinancialTitleModel, FinancialTitleModel.id),
                              (PriceFixationModel, PriceFixationModel.payable_title_id)):
            s.execute(update(model).where(column == title).values(updated_at=when))
        s.commit()


def test_cancelled_title_never_counts_and_the_statement_says_so(coop):
    title = coop.owe("750", ago(60))
    coop.svcs.title_service.cancel_title(title.id, reason="Engano")
    past = coop.account(ago(30), ago(10))
    assert past.total_payable_open == 0
    assert past.later_cancellations == [f"Repasse, R$ 750,00, cancelado em {TODAY:%d/%m/%Y}"]
    assert coop.account(ago(30), TODAY).later_cancellations == coop.account().later_cancellations == []

    _cancelled_on(title.id, ago(20))
    account = coop.account(ago(30), ago(10))
    assert account.later_cancellations == [] and [t.status for t in account.payable_titles] == [TitleStatus.CANCELLED]
    assert coop.account(ago(19), ago(10)).payable_titles == []  # já estava cancelado quando o período começou
    assert len(coop.account(ago(30), ago(21)).later_cancellations) == 1


def test_correcting_a_price_does_not_double_the_past_debt(coop, tmp_path, monkeypatch):
    """Achado do juiz: cancelar e lançar de novo com a data original somava a dívida errada e a certa."""
    product = coop.product("Cacau")
    coop.deliver(product, "10", ago(40))
    release = coop.release(product, "10", ago(40))

    def fix(price):
        return coop.svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
            command_id=str(uuid4()), member_id=coop.member, product_id=product, fixation_date=ago(40),
            fixed_quantity=D(10), unit_price=D(price), unit="kg", custody_authorization_id=release.id,
            create_payable_title=True,
        ))

    coop.svcs.title_service.cancel_title(fix("50").payable_title_id, reason="Preço errado")
    fix("5")
    past, now = coop.account(ago(60), ago(10)), coop.account()
    for account in (past, now):
        assert account.total_fixed_amount == account.total_payable_open == account.net_payable_balance == D("50.00")
    assert len(past.later_cancellations) == 1 and "R$ 500,00" in past.later_cancellations[0]
    pages = []
    reports = coop.svcs.report_service
    monkeypatch.setattr(type(reports), "render_html_to_pdf", lambda _self, text, path: pages.append(text) or path)
    reports.generate_member_statement_pdf(coop.member, ago(60), ago(10), tmp_path / "extrato.pdf")
    assert "A Pagar em Aberto:</b> R$ 50,00" in pages[0] and "fora da soma" in pages[0]


# --- S-06: conciliação só com dinheiro que passou pelo caixa -------------------------------------------------


def test_bank_entry_is_not_matched_with_a_settlement_without_cash(coop):
    (debit,) = coop.statement("-150,00")
    held = coop.pay(coop.owe("150", TODAY), "150", TODAY, cash=False)
    assert coop.suggested(debit) == set()
    with pytest.raises(ValidationError, match="não passou pelo caixa"):
        coop.bank.reconcile_entry(debit, settlement_id=held.id)
    paid = coop.pay(coop.owe("150", TODAY), "150", TODAY)
    assert coop.suggested(debit) == {paid.id, paid.financial_transaction_id}
    coop.bank.reconcile_entry(debit, settlement_id=paid.id)


def test_books_check_points_out_an_old_match_without_cash(coop):
    (debit,) = coop.statement("-150,00")
    held = coop.pay(coop.owe("150", TODAY), "150", TODAY, cash=False)
    with get_session_factory()() as s:
        s.execute(update(BankStatementEntryModel).where(BankStatementEntryModel.id == debit).values(
            reconciliation_status="MATCHED", matched_title_settlement_id=held.id
        ))
        s.commit()
    problems = [text for item in BooksCheckService().run().items for text in item.problems if "Extrato de" in text]
    assert len(problems) == 1 and "não passou pelo caixa" in problems[0]


# --- L-06: CSV com aspas abertas -----------------------------------------------------------------------------

HEAD = "Data;Valor;D/C;Descrição\n"
FIRST = "10/11/2026;10,00;C;Entrada\n"


@pytest.mark.parametrize("content", [
    HEAD + FIRST + '11/11/2026;20,00;D;"Despesa\n12/11/2026;300,00;D;Outra\n',
    HEAD + FIRST + '12/11/2026;300,00;D;"Só a última linha',
    HEAD + FIRST + '12/11/2026;"300,00;D;Valor engolido\n',
    HEAD + FIRST + '11/11/2026;20,00;D;"Despesa\n12/11/2026;300,00;D;Outra"\n',  # fecha por acaso
    HEAD + FIRST + '11/11/2026;20,00;D;"Despesa\n12/11/2026;300,00;D;"Outra"\n13/11/2026;5,00;D;Luz\n',
    'Data;Valor;D/C;"Descrição\n' + FIRST + '11/11/2026;20,00;D;"Outra"\n12/11/2026;5,00;D;Luz\n',
    'Descrição;Data;Valor\nEntrada;10/11/2026;10,00\n"Despesa;11/11/2026;-20,00\nOutra";12/11/2026;-300,00\n',
    '"Data","Descrição","Valor"\n"10/11/2026,"Luz","-20,00"\n"11/11/2026","Gás","-5,00"\n',
    '"Data";"Descrição";"Valor";"Saldo"\n"10/11/2026";"Luz;"-20,00";"1,00"\n',  # entraria com o valor do saldo
    'Data;Histórico;Documento;Valor;Saldo\n11/11/2026;"Posto;123";-50,00;4,00\n',  # entraria com o saldo
], ids=["engole-o-resto", "ultima-linha", "no-valor", "fecha-adiante", "fecha-na-aspa-seguinte", "cabecalho", "data-no-meio", "some-a-linha", "troca-o-valor", "junta-colunas"])
def test_csv_with_an_open_quote_is_refused_whole(coop, content):
    with pytest.raises(ValidationError, match="aspas"):
        coop.bank.import_statement(content, source_format="CSV")
    assert coop.bank.list_entries() == []


def test_the_message_says_where_the_quote_was_opened():
    with pytest.raises(ValidationError, match=r"linha 3.*Nada foi importado"):
        read_csv_statement(HEAD + FIRST + '11/11/2026;20,00;D;"Despesa\n12/11/2026;300,00;D;Outra\n')


@pytest.mark.parametrize(("quoted", "expected"), [
    ('"Pagamento\nreferente a novembro; lote 7"', "Pagamento\nreferente a novembro; lote 7"),
    ('"Pagamento\n\nde 01/11/2026"', "Pagamento\n\nde 01/11/2026"),
    ('"Compra no débito\n09/11/2026 14:30 Posto Rio"', "Compra no débito\n09/11/2026 14:30 Posto Rio"),
    ('"Compra em\n09/11/2026"', "Compra em\n09/11/2026"),
    ('"Pagamento\nlote 7" ', "Pagamento\nlote 7"),
    ('"Loja ""Boa Vista"""', 'Loja "Boa Vista"'),
    ('Cano 3/4" galvanizado', 'Cano 3/4" galvanizado'),
    ('"Loja "Boa" Vista"', 'Loja Boa" Vista"'),  # aspas soltas que não juntam colunas
])
def test_valid_descriptions_are_still_accepted(quoted, expected):
    rows = read_csv_statement(HEAD + f"11/11/2026;20,00;D;{quoted}\n12/11/2026;300,00;D;Outra\n").rows
    windows = f"Descrição;Data;Valor;D/C\n{quoted};11/11/2026;20,00;D\nOutra;12/11/2026;300,00;D\n".replace("\n", "\r\n")
    assert [row.amount for row in read_csv_statement(windows).rows] == [D("20.00"), D("300.00")]
    assert [(row.amount, row.description) for row in rows] == [(D("20.00"), expected), (D("300.00"), "Outra")]


def test_no_misplaced_quote_loses_an_entry_silently():
    """Tira ou põe uma aspa em cada posição de arquivos sorteados: ou o arquivo é recusado, ou nada se perde."""
    rng, delimiters = Random(24), [";", ","]  # noqa: S311 - sorteio de teste
    refused = 0
    for _ in range(60):
        delimiter, order = rng.choice(delimiters), rng.sample(["Data", "Valor", "Descrição", "Saldo"], 4)
        out = io.StringIO()
        writer = csv.writer(out, delimiter=delimiter, lineterminator="\n", quoting=rng.choice([csv.QUOTE_MINIMAL, csv.QUOTE_ALL]))
        writer.writerow(order)
        amounts = []
        for day in range(10, 10 + rng.randint(2, 5)):
            amounts.append(rng.randint(100, 90000))
            text = rng.choice(["Luz", "Pix\nreferente; lote 7", 'Loja "Boa"', "Frete, rio", "a\n\nb"])
            cells = {"Data": f"{day}/11/2026", "Valor": f"-{amounts[-1] / 100:.2f}".replace(".", ","),
                     "Descrição": text, "Saldo": "1,00"}
            writer.writerow([cells[name] for name in order])
        content = out.getvalue()
        assert [int(row.amount * 100) for row in read_csv_statement(content).rows] == amounts
        spots = [i for i, char in enumerate(content) if char == '"']
        starts = [i for i in range(1, len(content)) if content[i - 1] in f"{delimiter}\n"]
        for broken in [content[:i] + content[i + 1:] for i in spots] + [content[:i] + '"' + content[i:] for i in starts]:
            try:
                got = [int(row.amount * 100) for row in read_csv_statement(broken).rows]
            except ValidationError:
                refused += 1
            else:
                assert got == amounts, broken
    assert refused > 100


@pytest.mark.parametrize("note", [
    "Período;01/11/2026;30/11/2026", "Emitido pelo banco", "30/11/2026 14:35;Extrato emitido pela Internet",
    "01/11/2026 a 30/11/2026;Período", "11/11/2026;Sem movimento", "30/11/2026", '"Cliente: ""Coop"""',
])
def test_notes_of_the_bank_are_still_skipped(note):
    """O rodapé e as linhas de informação podem ter data, inclusive na primeira coluna."""
    text = f"Data;Descrição;Documento;Valor\n10/11/2026;Luz;1;-20,00\n\n{note}\n"
    assert [row.amount for row in read_csv_statement(text).rows] == [D("20.00")]


# --- L-07: a conta faz parte da identidade do lançamento -----------------------------------------------------


def _entry(memo="Depósito", fitid="000001"):
    return (f"<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>{TODAY:%Y%m%d}<TRNAMT>430.00<FITID>{fitid}<MEMO>{memo}</STMTTRN>")


def _account(number, *entries, bank="001"):
    source = f"<BANKACCTFROM><BANKID>{bank}<ACCTID>{number}<ACCTTYPE>CHECKING</BANKACCTFROM>" if number else ""
    return f"<STMTRS>{source}<BANKTRANLIST>{''.join(entries)}</BANKTRANLIST></STMTRS>"


def _ofx(*accounts):
    return f"<OFX>{''.join(accounts)}</OFX>"


def _load(coop, content):
    result = coop.bank.import_statement(content, source_format="OFX")
    return result.imported_count, result.skipped_duplicates


def test_two_accounts_with_the_same_code_are_both_imported(coop):
    assert _load(coop, _ofx(_account("111-1", _entry()))) == (1, 0)
    assert _load(coop, _ofx(_account("222-2", _entry()))) == (1, 0)
    assert _load(coop, _ofx(_account("0001111", _entry(), bank="1"))) == (0, 1)  # a mesma conta, escrita de outro jeito
    assert _load(coop, _ofx(_account("222-2", _entry()))) == (0, 1)
    assert _load(coop, _ofx(_account("222-2", _entry(memo="Dep. identificado")))) == (0, 1)  # o banco mudou o texto
    assert _load(coop, _ofx(_account("222-2", _entry()).replace("<BANKID>001", ""))) == (0, 1)


def test_each_statement_inside_one_file_keeps_its_account(coop):
    transfer = _entry().replace("<MEMO>", "<BANKACCTTO><BANKID>9<ACCTID>999</BANKACCTTO><MEMO>")
    content = _ofx(_account("111", transfer, _entry(fitid="2")), _account("222", _entry()), _account("333"))
    accounts = [row.account for row in parse_ofx_content(content)]
    assert accounts[0] == accounts[1] != accounts[2] and None not in accounts
    # Formato SGML sem fechamento: a conta seguinte vem dentro do pedaço do último lançamento.
    assert [row.account for row in parse_ofx_content(content.replace("</STMTTRN>", ""))] == accounts
    assert _load(coop, content) == (3, 0)
    assert _load(coop, _ofx(_account("222", _entry()))) == (0, 1)


def test_what_an_older_version_imported_is_not_repeated(coop):
    """A versão anterior não guardava a conta: o mesmo lançamento é reconhecido também pela descrição."""
    (old,) = parse_ofx_content(_ofx(_account("", _entry("Depósito conta A"))))
    assert old.account is None
    assert BankReconciliationService._compute_entry_hash("OFX", old, 0) == _hash_before_this_version(old)
    assert _load(coop, _ofx(_account("", _entry("Depósito conta A")))) == (1, 0)
    again = coop.bank.import_statement(_ofx(_account("111", _entry("Depósito conta A"))), source_format="OFX")
    assert (again.imported_count, again.skipped_duplicates, again.skipped_unknown_account) == (0, 1, 1)  # a tela avisa
    assert _load(coop, _ofx(_account("222", _entry("Depósito conta B")))) == (1, 0)
    assert _load(coop, _ofx(_account("222", _entry("Depósito conta B")))) == (0, 1)


def _hash_before_this_version(row):
    import hashlib

    raw = f"OFX|{row.occurred_on.isoformat()}|CREDIT|430.00|000001|0"
    return hashlib.sha256(raw.encode()).hexdigest()


def test_repeated_entries_of_one_account_still_count_apart(coop):
    twice = _ofx(_account("111", _entry(), _entry()))
    assert _load(coop, twice) == (2, 0)
    assert _load(coop, twice) == (0, 2)
