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
    """
    original = (raw or "").strip()
    txt = original.replace("R$", "").replace(" ", "")
    if not txt:
        raise ValidationError("Valor monetário vazio no extrato.")
    negative = txt.startswith("-")
    if txt[0] in "+-":
        txt = txt[1:]
    if "," in txt and "." in txt:
        if txt.rfind(",") > txt.rfind("."):
            txt = txt.replace(".", "").replace(",", ".")
        else:
            txt = txt.replace(",", "")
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


def parse_ofx_content(content: str) -> list[ParsedBankRow]:
    """Extrai blocos `<STMTTRN>` de arquivos OFX/SGML ou XML sem dependências externas.

    N04 (Inc 168): leitura em tempo linear. Cada lançamento vai da abertura ``<STMTTRN>`` até o
    seu ``</STMTTRN>``, se houver (OFX XML), ou até a próxima abertura (OFX SGML, sem fechamento).
    A expressão antiga ``<STMTTRN>(.*?)</STMTTRN>``, sem fechamento no arquivo, varria de novo o
    resto do texto a cada abertura: o tempo crescia com o quadrado do tamanho do arquivo.
    """
    blocks = _STMTTRN_OPEN.split(content)[1:]
    if len(blocks) > MAX_STATEMENT_ROWS:
        raise _too_many_rows()

    rows: list[ParsedBankRow] = []
    for raw_block in blocks:
        closing = _STMTTRN_CLOSE.search(raw_block)
        block = raw_block[: closing.start()] if closing else raw_block

        def _tag(name: str, _b: str = block) -> str:
            m = re.search(rf"<{name}>\s*([^\r\n<]+)", _b, flags=re.IGNORECASE)
            return m.group(1).strip() if m else ""

        dt_raw = _tag("DTPOSTED")
        amt_raw = _tag("TRNAMT")
        if not dt_raw or not amt_raw:
            continue
        occurred_on = _parse_flexible_date(dt_raw)
        signed = _parse_money_signed(amt_raw)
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


def _too_many_rows() -> ValidationError:
    limit = f"{MAX_STATEMENT_ROWS:,}".replace(",", ".")
    return ValidationError(
        f"O extrato tem lançamentos demais para importar de uma vez (limite de {limit}). "
        "Exporte no banco um período menor, por exemplo um mês, e importe de novo."
    )


def parse_csv_content(content: str) -> list[ParsedBankRow]:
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

    norm_map = {h.strip().casefold(): h for h in fieldnames if h}

    def _find_col(candidates: tuple[str, ...]) -> str | None:
        for cand in candidates:
            for norm_k, orig_k in norm_map.items():
                if cand in norm_k:
                    return orig_k
        return None

    col_date = _find_col(("data", "date", "dt"))
    col_desc = _find_col(("descri", "hist", "memo", "lancamento", "lançamento"))
    col_amount = _find_col(("valor", "amount", "quantia"))
    col_type = _find_col(("tipo", "direc", "d/c", "natureza"))
    col_fitid = _find_col(("fitid", "id", "documento", "doc"))

    if not col_date or not col_amount:
        raise ValidationError(
            "O CSV precisa conter ao menos as colunas de data (ex.: Data) e valor (ex.: Valor)."
        )

    rows: list[ParsedBankRow] = []
    try:
        return _read_csv_rows(reader, rows, col_date, col_desc, col_amount, col_type, col_fitid)
    except csv.Error as exc:  # R5-07: campo gigante, aspas sem fechar, caractere nulo
        raise ValidationError(f"Extrato CSV malformado, linha {reader.line_num}: confira o arquivo.") from exc


def _read_csv_rows(
    reader: csv.DictReader,
    rows: list[ParsedBankRow],
    col_date: str,
    col_desc: str | None,
    col_amount: str,
    col_type: str | None,
    col_fitid: str | None,
) -> list[ParsedBankRow]:
    for raw_row in reader:
        dt_val = (raw_row.get(col_date) or "").strip()
        amt_val = (raw_row.get(col_amount) or "").strip()
        if not dt_val or not amt_val:
            continue
        try:
            occurred_on = _parse_flexible_date(dt_val)
            signed = _parse_money_signed(amt_val, brazilian_csv=True)
        except ValidationError as exc:
            raise ValidationError(f"Extrato CSV, linha {reader.line_num}: {exc}") from exc
        if signed == ZERO:
            continue

        type_hint = (raw_row.get(col_type) or "").strip().casefold() if col_type else ""
        if signed < ZERO or type_hint in {"d", "debito", "débito", "debit", "saida", "saída"}:
            direction = BankEntryDirection.DEBIT
        else:
            direction = BankEntryDirection.CREDIT

        if len(rows) >= MAX_STATEMENT_ROWS:
            raise _too_many_rows()
        desc = (raw_row.get(col_desc) or "").strip() if col_desc else ""
        fitid = (raw_row.get(col_fitid) or "").strip() if col_fitid else ""
        rows.append(
            ParsedBankRow(
                occurred_on=occurred_on,
                amount=abs(signed),
                direction=direction,
                description=(desc or "Lançamento bancário CSV")[:500],
                external_fitid=fitid[:120] or None,
            )
        )

    if not rows:
        raise ValidationError("Nenhum lançamento válido encontrado no arquivo CSV.")
    return rows
