# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Fuzzing (Atheris) da leitura de extratos bancários OFX e CSV (R5-07, 21/12/2026).

O extrato vem de fora (arquivo do banco ou planilha) e é uma das entradas do modelo de ameaça.
Propriedades conferidas para qualquer texto de entrada:
- ``parse_ofx_content`` e ``parse_csv_content`` devolvem a lista de lançamentos ou levantam
  ``ValidationError`` com mensagem para o usuário (nunca ``InvalidOperation``, ``csv.Error``,
  ``ValueError`` de data impossível ou outra exceção);
- cada lançamento tem valor finito, positivo, com 2 casas e dentro do teto de ``Numeric(12, 2)``;
- a descrição tem no máximo 500 caracteres e o identificador do banco no máximo 120;
- nunca passam de ``MAX_STATEMENT_ROWS`` lançamentos.

Execução: ``PYTHONPATH=src python fuzz/fuzz_extratos.py -max_total_time=60``.
"""

import sys
from datetime import date
from decimal import Decimal

import atheris

with atheris.instrument_imports():
    # Só domínio (biblioteca padrão): o job de fuzzing instala apenas o Atheris.
    from coopera.domain.bank_statement import (
        MAX_STATEMENT_ROWS,
        parse_csv_content,
        parse_ofx_content,
    )
    from coopera.domain.exceptions import ValidationError
    from coopera.domain.value_objects import BankEntryDirection

_CEILING = Decimal("9999999999.99")
_PARSERS = (parse_ofx_content, parse_csv_content)


def check_statement_text(text: str) -> None:
    """Confere as propriedades acima para um texto qualquer, nos dois leitores."""
    for parser in _PARSERS:
        try:
            rows = parser(text)
        except ValidationError:
            continue
        if not rows or len(rows) > MAX_STATEMENT_ROWS:
            raise AssertionError(f"{parser.__name__} devolveu {len(rows)} lançamentos")
        for row in rows:
            amount = row.amount
            if not isinstance(amount, Decimal) or not amount.is_finite():
                raise AssertionError(f"{parser.__name__} devolveu valor {amount!r}")
            if amount <= 0 or amount > _CEILING or amount.as_tuple().exponent != -2:
                raise AssertionError(f"{parser.__name__} devolveu valor fora da coluna: {amount!r}")
            if not isinstance(row.occurred_on, date) or not isinstance(row.direction, BankEntryDirection):
                raise AssertionError(f"{parser.__name__} devolveu data ou sentido inválido: {row!r}")
            if len(row.description) > 500 or (row.external_fitid and len(row.external_fitid) > 120):
                raise AssertionError(f"{parser.__name__} devolveu texto longo demais")


def TestOneInput(data: bytes) -> None:  # noqa: N802 - nome exigido pelo Atheris
    provider = atheris.FuzzedDataProvider(data)
    check_statement_text(provider.ConsumeUnicodeNoSurrogates(4096))


def main() -> None:
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
