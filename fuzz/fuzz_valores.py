# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Fuzzing (Atheris) da leitura de valores monetários e quantidades digitados em pt-BR.

Propriedades conferidas para qualquer texto de entrada:
- ``parse_decimal`` e ``parse_quantity`` devolvem ``Decimal`` ou levantam ``ValueError``
  (nunca outra exceção, como ``InvalidOperation`` ou ``IndexError``);
- o resultado é finito, tem a escala da coluna (2 casas no dinheiro, 3 na quantidade)
  e respeita o teto de ``Numeric(12, 2)`` e ``Numeric(12, 3)``;
- formatar e ler de novo devolve o mesmo valor (``format_currency`` → ``parse_decimal``
  e ``format_quantity`` → ``parse_quantity``).

Execução: ``PYTHONPATH=src python fuzz/fuzz_valores.py -max_total_time=60``.
"""

import sys
from decimal import Decimal

import atheris

with atheris.instrument_imports():
    from coopera.utils.formatting import format_currency, format_quantity
    from coopera.utils.validators import parse_decimal, parse_quantity

_LIMITS = (
    (parse_decimal, -2, Decimal("9999999999.99")),
    (parse_quantity, -3, Decimal("999999999.999")),
)


def _parse_or_none(parser, text: str) -> Decimal | None:
    try:
        return parser(text)
    except ValueError:
        return None


def check_amount_text(text: str) -> None:
    """Confere as propriedades acima para um texto qualquer."""
    for parser, exponent, ceiling in _LIMITS:
        value = _parse_or_none(parser, text)
        if value is None:
            continue
        if not isinstance(value, Decimal) or not value.is_finite():
            raise AssertionError(f"{parser.__name__} devolveu {value!r}")
        if value.as_tuple().exponent != exponent:
            raise AssertionError(f"{parser.__name__} devolveu escala errada: {value!r}")
        if abs(value) > ceiling:
            raise AssertionError(f"{parser.__name__} passou do teto: {value!r}")

        shown = format_currency(value) if parser is parse_decimal else format_quantity(value)
        again = parser(shown)
        if again != value:
            raise AssertionError(f"{parser.__name__}({shown!r}) = {again!r}, esperado {value!r}")


def TestOneInput(data: bytes) -> None:  # noqa: N802 - nome exigido pelo Atheris
    provider = atheris.FuzzedDataProvider(data)
    check_amount_text(provider.ConsumeUnicodeNoSurrogates(48))


def main() -> None:
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
