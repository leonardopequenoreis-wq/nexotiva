# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Leitura de extratos bancários OFX e CSV (camada de domínio, só biblioteca padrão).

Saiu de ``application/bank_reconciliation_service.py`` em 21/12/2026 (R5-07): o alvo de fuzzing
``fuzz/fuzz_extratos.py`` roda num ambiente só com o Atheris, e importar o serviço puxava o
SQLAlchemy, o openpyxl e o resto da aplicação. O serviço continua expondo estes nomes.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BankEntryDirection

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class ParsedBankRow:
    """Linha intermediária normalizada a partir de OFX ou CSV."""
    occurred_on: date
    amount: Decimal  # sempre positivo (2 casas decimais)
    direction: BankEntryDirection
    description: str
    external_fitid: str | None = None
    account: str | None = None  # conta do OFX; o CSV não informa


# Milhar de três em três: "12.34,56" é erro de digitação ou de exportação, não 1.234,56 (E8B-01).
_GROUPED = re.compile(r"^[0-9]{1,3}(?:\.[0-9]{3})+$|^[0-9]{1,3}(?:,[0-9]{3})+$|^[0-9]{1,3}(?: [0-9]{3})+$")
# Só os dígitos 0-9 (R5-07, 21/12/2026): "\d" aceitaria dígitos arábicos e de largura total.
_PT_BR_THOUSANDS = re.compile(r"^[0-9]{1,3}(\.[0-9]{3})+$")
_PLAIN_NUMBER = re.compile(r"^[0-9]{1,10}(\.[0-9]+)?$")
# Teto de Numeric(12, 2), a coluna do valor do extrato e do caixa.
_MAX_STATEMENT_AMOUNT = Decimal("9999999999.99")


def _parse_money_signed(raw: str, *, brazilian_csv: bool = False) -> Decimal:
    """Interpreta valor de extrato em pt-BR (`-1.234,56`) ou com ponto decimal (`-1234.56`).

    A08 (Inc 120): sem erro de escala nem arredondamento escondido.
    - CSV pt-BR (``brazilian_csv=True``): ponto só é milhar quando agrupa de três em três
      (`1.500` = 1500,00); vírgula com três casas (`1,500`) é ambígua e é recusada.
    - OFX: o ponto é o separador decimal do padrão (`1.500` = 1,50).
    - Mais de 2 casas que mudariam o valor (`0,005`, `100.005`) são recusadas, nunca arredondadas.
    - Milhar fora de lugar (`12.34,56`, `1.23,45`) é recusado: apagar o ponto trocaria o valor (E8B-01).
    """
    original = (raw or "").strip()
    txt = original.replace("R$", "").strip()
    if not txt:
        raise ValidationError("Valor monetário vazio no extrato.")
    negative = txt.startswith("-")
    if txt[0] in "+-":
        txt = txt[1:].strip()
    if " " in txt:
        whole = re.split(r"[.,]", txt, maxsplit=1)[0]
        if not _GROUPED.match(whole):
            raise ValidationError(f"Valor monetário inválido no extrato: '{original}'.")
        txt = whole.replace(" ", "") + txt[len(whole):]
    if "," in txt and "." in txt:
        decimal_mark = "," if txt.rfind(",") > txt.rfind(".") else "."
        whole, cents = txt.rsplit(decimal_mark, 1)
        if not _GROUPED.match(whole):
            raise ValidationError(
                f"Valor '{original}' tem o separador de milhar fora do lugar no extrato. Confira o arquivo do banco."
            )
        txt = re.sub(r"[.,]", "", whole) + "." + cents
    elif "," in txt:
        if txt.count(",") > 1:
            raise ValidationError(f"Valor monetário inválido no extrato: '{original}'.")
        if brazilian_csv and len(txt.split(",")[1]) == 3:
            raise ValidationError(
                f"Valor '{original}' é ambíguo no extrato: pode ser mil e tanto ou um valor com três "
                "casas decimais. Corrija a planilha para o formato 1.500,00 ou 1,50."
            )
        txt = txt.replace(",", ".")
    elif brazilian_csv and _PT_BR_THOUSANDS.match(txt):
        txt = txt.replace(".", "")
    if not _PLAIN_NUMBER.match(txt) or len(txt) > 40:
        raise ValidationError(f"Valor monetário inválido no extrato: '{original}'.")
    value = Decimal(txt)
    if value > _MAX_STATEMENT_AMOUNT:
        raise ValidationError(f"Valor '{original}' é grande demais para um lançamento do extrato.")
    if negative:
        value = -value
    rounded = value.quantize(Decimal("0.01"))
    if rounded != value:
        raise ValidationError(
            f"Valor '{original}' tem mais de 2 casas decimais no extrato e não foi arredondado. "
            "Confira o arquivo do banco."
        )
    return rounded


def _parse_flexible_date(raw: str) -> date:
    """Interpreta datas comuns em extratos BR/OFX (`dd/mm/yyyy`, `yyyy-mm-dd`, `yyyymmdd...`)."""
    txt = (raw or "").strip()
    if not txt:
        raise ValidationError("Data vazia no extrato.")
    m_ofx = re.match(r"^([0-9]{4})([0-9]{2})([0-9]{2})", txt)
    if m_ofx:
        try:
            return date(int(m_ofx.group(1)), int(m_ofx.group(2)), int(m_ofx.group(3)))
        except ValueError as exc:  # R5-07: dia ou mês impossível (ex.: 20261399)
            raise ValidationError(f"Data inválida no extrato: '{raw}'.") from exc
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(txt[:10], fmt).date()  # noqa: DTZ007 - só a data do extrato
        except ValueError:
            continue
    raise ValidationError(f"Formato de data não reconhecido no extrato: '{raw}'.")


def _ofx_account(segment: str) -> str | None:
    """Conta do último ``<BANKACCTFROM>`` (ou cartão) do trecho, só com letras e números.

    Os zeros à esquerda saem: o mesmo banco escreve a conta com e sem eles. ``<BANKACCTTO>`` é o destino de
    uma transferência, e não a conta do extrato. O código do banco fica de fora: nem todo arquivo o traz.
    """
    openings = [found.end() for found in _ACCOUNT_OPEN.finditer(segment)]
    if not openings:
        return None
    found = _ACCOUNT_NUMBER.search(segment, openings[-1], openings[-1] + 1000)
    return (re.sub(r"[^0-9A-Z]", "", found.group(1).upper()).lstrip("0") or None) if found else None


def parse_ofx_content(content: str) -> list[ParsedBankRow]:
    """Extrai blocos `<STMTTRN>` de arquivos OFX/SGML ou XML sem dependências externas.

    N04 (Inc 168): leitura em tempo linear. Cada lançamento vai da abertura ``<STMTTRN>`` até o
    seu ``</STMTTRN>``, se houver (OFX XML), ou até a próxima abertura (OFX SGML, sem fechamento).
    A expressão antiga ``<STMTTRN>(.*?)</STMTTRN>``, sem fechamento no arquivo, varria de novo o
    resto do texto a cada abertura: o tempo crescia com o quadrado do tamanho do arquivo.

    E8B-02 (23/12/2026): lançamento sem data ou sem valor recusa o arquivo, em vez de sumir calado.
    Arquivo que abre ``<OFX>`` e não fecha foi cortado no download, e o último valor pode estar pela
    metade (`-1234.56` virando `-12`): também é recusado.
    """
    preamble, *blocks = _STMTTRN_OPEN.split(content)
    account = _ofx_account(preamble)
    if len(blocks) > MAX_STATEMENT_ROWS:
        raise _too_many_rows()
    if _OFX_OPEN.search(content) and not _OFX_CLOSE.search(content):
        raise ValidationError("O arquivo OFX está incompleto: falta o final. Baixe o extrato de novo no banco.")

    rows: list[ParsedBankRow] = []
    for number, raw_block in enumerate(blocks, start=1):
        closing = _STMTTRN_CLOSE.search(raw_block)
        block = raw_block[: closing.start()] if closing else raw_block

        def _tag(name: str, _b: str = block) -> str:
            m = re.search(rf"<{name}>\s*([^\r\n<]+)", _b, flags=re.IGNORECASE)
            return m.group(1).strip() if m else ""

        dt_raw = _tag("DTPOSTED")
        amt_raw = _tag("TRNAMT")
        if not dt_raw or not amt_raw:
            raise ValidationError(
                f"O lançamento {number} do extrato OFX está sem {'valor' if dt_raw else 'data'}. "
                "Nada foi importado. Baixe o extrato de novo no banco."
            )
        occurred_on = _parse_flexible_date(dt_raw)
        signed = _parse_money_signed(amt_raw)
        # L-07: um arquivo pode trazer várias contas; a próxima vem depois do último lançamento desta.
        own_account, account = account, _ofx_account(raw_block) or account
        if signed == ZERO:
            continue
        direction = BankEntryDirection.CREDIT if signed > ZERO else BankEntryDirection.DEBIT
        memo = _tag("MEMO") or _tag("NAME") or "Lançamento bancário OFX"
        fitid = _tag("FITID") or None
        rows.append(
            ParsedBankRow(
                occurred_on=occurred_on,
                amount=abs(signed),
                direction=direction,
                description=memo[:500],
                external_fitid=fitid[:120] if fitid else None,
                account=own_account,
            )
        )
    if not rows:
        raise ValidationError("Nenhum lançamento válido (<STMTTRN>) encontrado no arquivo OFX.")
    return rows


# N04 (Inc 168): teto de lançamentos por importação. Um extrato mensal tem dezenas ou centenas
# de lançamentos; 10 mil cobrem anos de movimento de uma cooperativa e cortam o arquivo hostil
# antes do trabalho pesado (conferência de duplicados e gravação).
MAX_STATEMENT_ROWS = 10_000
_STMTTRN_OPEN = re.compile(r"<STMTTRN>", re.IGNORECASE)
_STMTTRN_CLOSE = re.compile(r"</STMTTRN>", re.IGNORECASE)
_ACCOUNT_OPEN = re.compile(r"<(?:BANK|CC)ACCTFROM>", re.IGNORECASE)
_ACCOUNT_NUMBER = re.compile(r"<ACCTID>\s*([^\r\n<]+)", re.IGNORECASE)
_OFX_OPEN = re.compile(r"<OFX>", re.IGNORECASE)
_OFX_CLOSE = re.compile(r"</OFX>", re.IGNORECASE)


def _too_many_rows() -> ValidationError:
    limit = f"{MAX_STATEMENT_ROWS:,}".replace(",", ".")
    return ValidationError(
        f"O extrato tem lançamentos demais para importar de uma vez (limite de {limit}). "
        "Exporte no banco um período menor, por exemplo um mês, e importe de novo."
    )


@dataclass(frozen=True)
class CsvStatement:
    """Extrato CSV lido, com o que a pessoa precisa saber antes de confiar nele."""
    rows: list[ParsedBankRow]
    skipped_balances: int  # linhas de saldo ou total, que não são dinheiro que entrou ou saiu
    side_unknown: list[ParsedBankRow]  # entraram como entrada sem o arquivo dizer o lado


@dataclass(frozen=True)
class _CsvColumns:
    date: str | None
    description: str | None
    amounts: tuple[str, ...]  # uma só, a menos que haja Crédito e Débito separados
    credit: str | None
    debit: str | None
    kinds: tuple[str, ...]  # colunas que podem dizer o lado, da mais certa para a menos
    document: str | None


def _plain(text: str) -> str:
    """Minúsculas, sem acento: ``Crédito (R$)`` vira ``credito (r$)``."""
    decomposed = unicodedata.normalize("NFKD", text.strip().casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _words(text: str) -> list[str]:
    return [word for word in re.split(r"[^a-z0-9]+", _plain(text)) if word]


# Colunas de valor que não são o valor do lançamento (R28).
_NOT_THE_AMOUNT = (
    "saldo", "bloquead", "dispon", "limite", "tarifa", "taxa", "iof", "juros", "multa", "desconto",
)
_NOT_MONEY = ("conta", "cartao", "cod", "agencia")  # "Conta Débito" guarda um número de conta
_BALANCE_WORDS = frozenset(
    ["saldo", "sdo", "subtotal", "total", "totais", "anterior", "atual", "final", "inicial", "do", "da", "de", "dia", "periodo", "mes", "diario", "disponivel", "bloqueado", "parcial", "em", "ate", "conta", "corrente", "cc", "c", "geral", "credito", "creditos", "debito", "debitos", "entradas", "saidas", "aplic", "aplicacao", "aut", "automatica", "mais", "poupanca", "invest", "investimento"]
)


def _is_balance(description: str) -> bool:
    """Linha de saldo ou total: começa como saldo e não tem nenhuma palavra fora do vocabulário de saldo."""
    words = _words(description)
    if len(words) > 1 and all(len(word) == 1 for word in words):  # "S A L D O"
        words = ["".join(words)]
    return bool(words) and words[0] in {"saldo", "sdo", "subtotal", "total", "totais"} and all(
        word in _BALANCE_WORDS or word.isdigit() for word in words
    )


def _has_both_sides(words: list[str]) -> bool:
    return bool({"dc", "cd"} & set(words)) or {"d", "c"} <= set(words) or (
        any(w.startswith("deb") for w in words) and any(w.startswith("cred") for w in words)
    )


def _amount_columns(fieldnames: list[str]) -> list[str]:
    """As colunas que podem ser o valor do lançamento, já reduzidas às de nome mais certo."""
    found: list[tuple[str, str]] = []
    for name in fieldnames:
        words = _words(name)
        one_sided = any(w.startswith(("cred", "deb")) for w in words) and not _has_both_sides(words)
        if (
            any(w.startswith(("valor", "vlr", "amount", "quantia")) for w in words)
            and not any(w.startswith(_NOT_THE_AMOUNT) for w in words)
            and not one_sided
        ):
            found.append((" ".join(w for w in words if w not in {"r", "brl"}), name))
    chosen = (
        [item for item in found if item[0] in {"valor", "vlr", "amount", "quantia"}]
        or [item for item in found if any(w in item[0] for w in ("lancamento", "moviment", "transac"))]
        or found
    )
    return [name for _core, name in chosen]


def _choose_columns(fieldnames: list[str]) -> _CsvColumns:
    """Escolhe as colunas pelo nome exato primeiro; depois, pela palavra que começa como o esperado.

    R28 (23/12/2026): a primeira coluna que continha "valor" era usada, e "Valor Bloqueado" antes de
    "Valor" trocava o número importado. "id" também era achado dentro de "Cidade".
    """
    names = [name for name in fieldnames if name and name.strip()]

    def find(*wanted: str, avoid: tuple[str, ...] = ()) -> str | None:
        usable = [name for name in names if not any(w.startswith(avoid) for w in _words(name))] if avoid else names
        for word in wanted:
            for name in usable:
                if _plain(name) == word:
                    return name
        for word in wanted:
            for name in usable:
                if any(part.startswith(word) for part in _words(name)):
                    return name
        return None

    credit = find("credito", "credit", "cred", "entrada", avoid=("deb", *_NOT_MONEY, *_NOT_THE_AMOUNT))
    debit = find("debito", "debit", "deb", "saida", avoid=("cred", *_NOT_MONEY, *_NOT_THE_AMOUNT))
    split = credit is not None and debit is not None
    amounts = _amount_columns(names)
    if len(amounts) > 1 and not split:
        listed = ", ".join(f"'{name.strip()}'" for name in amounts)
        raise ValidationError(f"O extrato tem mais de uma coluna de valor: {listed}. Deixe só a do lançamento.")
    others = [name for name in names if name not in amounts]
    kinds = [name for name in others if _has_both_sides(_words(name))]
    kinds += [
        name for name in others
        if name not in kinds
        and any(w.startswith(("sinal", "tipo", "type", "direc", "natureza", "moviment")) for w in _words(name))
        and not any(w.startswith(("data", "valor", "saldo")) for w in _words(name))
    ]
    columns = _CsvColumns(
        date=find("data", "date", "dt"),
        description=find("descri", "hist", "memo", "lancamento", avoid=("data", "valor")),
        amounts=tuple(amounts),
        credit=credit if split else None,
        debit=debit if split else None,
        kinds=() if split else tuple(kinds),
        document=find("fitid", "identificador", "documento", "doc", "id"),
    )
    for name in (columns.date, columns.credit, columns.debit, *columns.kinds):
        if name is not None and names.count(name) > 1:
            raise ValidationError(f"A coluna '{name.strip()}' aparece mais de uma vez no extrato. Deixe só uma.")
    return columns


def _side(text: str) -> BankEntryDirection | None:
    """Entrada ou saída, pelo texto da coluna de tipo; ``None`` quando o texto não diz."""
    plain, words = _plain(text), _words(text)
    if len(words) > 1 and words[0] in {"d", "c"} and words[1].startswith(("deb", "cred")):  # "D - Débito"
        plain = words[0]
    if plain in {"d", "-"} or plain.startswith(("deb", "db", "sai")):
        return BankEntryDirection.DEBIT
    if plain in {"c", "+"} or plain.startswith(("cred", "cr", "entr")):
        return BankEntryDirection.CREDIT
    return None


def _csv_money(raw: str) -> Decimal:
    return _parse_money_signed(raw, brazilian_csv=True) if raw else ZERO


_END_MARK = "\x1ffim do extrato"


def _refuse_open_quotes(text: str, delimiter: str, header: list[str], date_column: str | None) -> None:
    """Recusa o arquivo em que uma aspa aberta engoliu as linhas seguintes (L-06, 24/12/2026).

    Três sinais: a aspa não fecha até o fim (a linha colocada depois do texto não aparece sozinha); um só
    lançamento ocupa mais de uma linha do arquivo com data na coluna de data; ou uma aspa fora do lugar juntou
    linhas ou colunas. A descrição que o banco quebra em várias linhas continua aceita, e também a que tem
    aspas soltas sem perder coluna.
    """
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    date_index = header.index(date_column) if date_column in header else None

    def has_date(line: str, only: int | None) -> bool:
        cells = [re.sub(r'^"(.*)"$', r"\1", cell.strip()) for cell in line.split(delimiter)]
        return any(_looks_like_date(cell) for cell in (cells if only is None else cells[only:only + 1]))

    reader = csv.reader(io.StringIO(f"{text}\n{_END_MARK}"), delimiter=delimiter)
    start = opened = 0  # onde começam o próximo registro e o último lido
    closed = False
    try:
        for record in reader:
            closed = record == [_END_MARK]
            taken = lines[start:reader.line_num]
            opened, start = start, reader.line_num
            in_header = opened == 0
            if len(taken) > 1 and not closed and (
                sum(has_date(line, None if in_header else date_index) for line in taken) > (0 if in_header else 1)
            ):
                raise _open_quote(opened + 1)
            joined = len(taken) > 1 or 0 < len(record) < len(header)  # juntou linhas ou colunas
            if not closed and joined and _misplaced_quote(taken, delimiter):
                raise _open_quote(opened + 1)
    except csv.Error as exc:
        raise ValidationError(f"Extrato CSV malformado, linha {reader.line_num}: confira o arquivo.") from exc
    if not closed:
        raise _open_quote(opened + 1)


def _misplaced_quote(lines: list[str], delimiter: str) -> bool:
    """Se há texto colado depois de uma aspa que fecha, o que nenhum programa escreve num CSV certo."""
    if not any('"' in line for line in lines):
        return False
    tidy = [re.sub(rf'" +(?={re.escape(delimiter)}|$)', '"', line) + "\n" for line in lines]
    try:
        for _record in csv.reader(tidy, delimiter=delimiter, strict=True):
            pass
    except csv.Error:
        return True
    return False


_ONLY_A_DATE = re.compile(
    r"(?:[0-9]{2}([/-])[0-9]{2}\1[0-9]{4}|[0-9]{4}([/-]?)[0-9]{2}\2[0-9]{2})(?:[ T][0-9:.]+)?"
)


def _looks_like_date(text: str) -> bool:
    """Se o texto é só uma data, com ou sem hora; "09/11/2026 Posto Rio" é descrição."""
    return bool(_ONLY_A_DATE.fullmatch(text.strip()))


def _looks_like_money(text: str) -> bool:
    return bool(re.fullmatch(r"[+-]?(?:R\$)? ?[0-9][0-9.,]*[.,][0-9]{2}", text.strip()))


def _open_quote(line: int) -> ValidationError:
    return ValidationError(
        f'Extrato CSV, linha {line}: há aspas (") abertas ou fora do lugar, e parte dos lançamentos se '
        "perderia. Nada foi importado. Corrija as aspas ou baixe o extrato de novo no banco."
    )


def read_csv_statement(content: str) -> CsvStatement:
    """Extrai lançamentos de extrato CSV (`;` ou `,`, cabeçalhos pt-BR/EN)."""
    cleaned = content.lstrip("\ufeff").strip()
    if not cleaned:
        raise ValidationError("Arquivo CSV de extrato está vazio.")
    first_line = cleaned.splitlines()[0]
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(cleaned), delimiter=delimiter)
    try:
        fieldnames = reader.fieldnames
    except csv.Error as exc:  # R5-07: cabeçalho malformado
        raise ValidationError("Cabeçalho CSV malformado no extrato: confira o arquivo.") from exc
    if not fieldnames:
        raise ValidationError("Cabeçalho CSV não encontrado no extrato.")

    names = list(fieldnames)
    try:
        columns = _choose_columns(names)
    except ValidationError:
        _refuse_open_quotes(cleaned, delimiter, names, None)  # o cabeçalho engolido também cai aqui
        raise
    _refuse_open_quotes(cleaned, delimiter, names, columns.date)
    if not columns.date or not (columns.amounts or columns.credit):
        raise ValidationError(
            "O CSV precisa ter a coluna de data (ex.: Data) e a de valor (ex.: Valor), ou as de Crédito e Débito."
        )
    try:
        return _read_csv_rows(reader, columns)
    except csv.Error as exc:  # R5-07: campo gigante, aspas sem fechar, caractere nulo
        raise ValidationError(f"Extrato CSV malformado, linha {reader.line_num}: confira o arquivo.") from exc


def parse_csv_content(content: str) -> list[ParsedBankRow]:
    """Só os lançamentos de ``read_csv_statement``."""
    return read_csv_statement(content).rows


def _row_money(columns: _CsvColumns, cell: Callable[[str | None], str]) -> tuple[Decimal, BankEntryDirection | None]:
    """Valor com sinal da linha e o lado que o arquivo informa, se informar."""
    if columns.credit is None:
        raw = cell(columns.amounts[0])
        marked = re.fullmatch(r"(.*[0-9])\s*([CD])", raw, re.IGNORECASE)  # "100,00 D", comum em cooperativas de crédito
        if marked:
            return _csv_money(marked.group(1)), _side(marked.group(2))
        signed = _csv_money(raw)
        sides = [side for side in (_side(cell(name)) for name in columns.kinds) if side is not None]
        if signed > ZERO and len(set(sides)) > 1:
            raise ValidationError("uma coluna diz crédito e outra diz débito. Confira o arquivo do banco.")
        return signed, sides[0] if sides else None
    credit, debit = _csv_money(cell(columns.credit)), _csv_money(cell(columns.debit))
    if credit and debit:
        raise ValidationError("a mesma linha tem valor em crédito e em débito. Confira o arquivo do banco.")
    if not credit and not debit and any(_csv_money(cell(name)) for name in columns.amounts):
        raise ValidationError("a linha tem Valor, mas Crédito e Débito estão vazios. Confira o arquivo do banco.")
    signed = credit - abs(debit)
    return signed, BankEntryDirection.CREDIT if signed > ZERO else BankEntryDirection.DEBIT


def _read_csv_rows(reader: csv.DictReader, columns: _CsvColumns) -> CsvStatement:
    rows: list[ParsedBankRow] = []
    unknown: list[ParsedBankRow] = []
    balances, any_negative, unsigned_debit = 0, False, False
    delimiter = reader.reader.dialect.delimiter
    for raw_row in reader:

        def _cell(column: str | None, _row: dict = raw_row) -> str:
            return (_row.get(column) or "").strip() if column else ""

        dt_val, desc = _cell(columns.date), _cell(columns.description)
        if _is_balance(desc):
            balances += 1
            continue
        try:
            unnamed = [*(raw_row.get(None) or []), *(value for name, value in raw_row.items() if name is not None and not name.strip())]
            if any((value or "").strip() for value in unnamed):
                raise ValidationError(
                    "há mais dados do que colunas com nome, como num valor com vírgula sem aspas. Confira o arquivo do banco."
                )
            cells = [value or "" for name, value in raw_row.items() if name is not None]
            signed, side = _row_money(columns, _cell)
            if signed == ZERO:
                # O rodapé do banco pode ter data e poucas colunas; a aspa solta mostra que a linha foi partida.
                money = [name for name in (*columns.amounts, columns.credit, columns.debit) if name]
                if all(raw_row.get(name) is None for name in money) and any('"' in cell for cell in cells) and any(
                    _looks_like_date(cell) or _looks_like_money(cell) for cell in cells
                ):
                    raise ValidationError(
                        'há aspas (") fora do lugar, e um lançamento se perderia. Nada foi importado. Corrija as aspas '
                        "ou baixe o extrato de novo no banco."
                    )
                continue
            if None in raw_row.values() and any(delimiter in cell for cell in cells):
                raise ValidationError(
                    f"faltam colunas, e um texto entre aspas tem '{delimiter}': o valor pode estar trocado. Nada foi "
                    "importado. Confira as aspas ou baixe o extrato em OFX."
                )
            if not dt_val:
                raise ValidationError("a linha tem valor, mas não tem data. Confira o arquivo do banco.")
            occurred_on = _parse_flexible_date(dt_val)
        except ValidationError as exc:
            raise ValidationError(f"Extrato CSV, linha {reader.line_num}: {exc}") from exc

        any_negative = any_negative or signed < ZERO
        unsigned_debit = unsigned_debit or (signed > ZERO and side is BankEntryDirection.DEBIT)
        if len(rows) >= MAX_STATEMENT_ROWS:
            raise _too_many_rows()
        rows.append(
            ParsedBankRow(
                occurred_on=occurred_on,
                amount=abs(signed),
                direction=BankEntryDirection.DEBIT if signed < ZERO else side or BankEntryDirection.CREDIT,
                description=(desc or "Lançamento bancário CSV")[:500],
                external_fitid=_cell(columns.document)[:120] or None,
            )
        )
        if signed > ZERO and side is None:
            unknown.append(rows[-1])

    if not rows:
        raise ValidationError("Nenhum lançamento válido encontrado no arquivo CSV.")
    # Valor negativo mostra que o arquivo usa sinal, a menos que ele também marque saída sem sinal.
    trusts_the_sign = any_negative and not unsigned_debit
    return CsvStatement(rows, balances, side_unknown=[] if trusts_the_sign else unknown)
