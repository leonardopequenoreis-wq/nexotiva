# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Fuzzing (Atheris) dos validadores e formatadores de CPF e CNPJ.

Propriedades conferidas para qualquer texto de entrada:
- os validadores devolvem ``bool`` e nunca levantam exceção;
- ``normalize_cpf_digits`` devolve ``None`` ou exatamente 11 dígitos ASCII (0-9);
- nenhum validador aceita texto com dígito fora de 0-9 (arábico, de largura total...);
- um CPF aceito por ``validate_cpf`` normaliza para os mesmos dígitos que
  ``extract_cpf_query_digits`` usa na busca;
- os formatadores devolvem texto e nunca levantam exceção.

Execução: ``PYTHONPATH=src python fuzz/fuzz_documentos.py -max_total_time=60``.
"""

import sys

import atheris

with atheris.instrument_imports():
    from coopera.utils.formatting import clean_document, format_cpf, format_document
    from coopera.utils.validators import (
        extract_cpf_query_digits,
        normalize_cpf_digits,
        validate_cnpj,
        validate_cpf,
        validate_document,
    )


def check_document_text(text: str) -> None:
    """Confere as propriedades acima para um texto qualquer."""
    foreign_digit = any(ch.isdigit() and not ("0" <= ch <= "9") for ch in text)
    for validator in (validate_cpf, validate_cnpj, validate_document):
        result = validator(text)
        if not isinstance(result, bool):
            raise AssertionError(f"{validator.__name__} devolveu {type(result).__name__}")
        if result and foreign_digit:
            raise AssertionError(f"{validator.__name__} aceitou dígito fora de 0-9")

    digits = normalize_cpf_digits(text)
    if digits is not None and (len(digits) != 11 or not (digits.isascii() and digits.isdigit())):
        raise AssertionError(f"normalize_cpf_digits devolveu {digits!r}")
    if digits is not None and validate_cpf(text) and extract_cpf_query_digits(text) != digits:
        raise AssertionError("busca e cadastro leem dígitos diferentes do mesmo CPF")

    for formatter in (format_cpf, format_document, clean_document):
        if not isinstance(formatter(text), str):
            raise AssertionError(f"{formatter.__name__} não devolveu texto")


def TestOneInput(data: bytes) -> None:  # noqa: N802 - nome exigido pelo Atheris
    provider = atheris.FuzzedDataProvider(data)
    check_document_text(provider.ConsumeUnicodeNoSurrogates(64))


def main() -> None:
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
