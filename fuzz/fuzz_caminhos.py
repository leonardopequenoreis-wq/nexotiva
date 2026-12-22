# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Fuzzing (Atheris) da validação lexical de caminhos do Windows (perfil COOPERA-LEX-01).

Propriedades conferidas para qualquer caminho e qualquer finalidade conhecida:
- a validação aprova ou recusa só com ``LexicalValidationError`` ou ``ConfigurationError``,
  nunca com outra exceção;
- um caminho aprovado não tem componentes ``.`` nem ``..``, usa só ``[A-Za-z0-9_.-]`` nos
  componentes e respeita o limite de 240 unidades UTF-16 (236 no banco de teste);
- um caminho de sessão aprovado fica dentro da âncora configurada.

Parte das entradas começa pela âncora ou pela pasta da sessão, para alcançar as regras de sessão.

Execução: ``PYTHONPATH=src python fuzz/fuzz_caminhos.py -max_total_time=60``.
"""

import re
import sys

import atheris

with atheris.instrument_imports():
    from coopera.utils.path_validation import (
        KNOWN_PURPOSES,
        SESSION_PURPOSES,
        ConfigurationError,
        LexicalValidationError,
        validate_path_lexical,
    )

ANCHOR = "C:\\NexotivaFuzz\\ancora"
SESSION_UUID = "3f2b8c1e-9d4a-4b7e-8f1a-2c3d4e5f6a7b"
PURPOSES = sorted(KNOWN_PURPOSES)
# Prefixos que levam o fuzzer às regras de âncora e de sessão (pasta coopera_test_<uuid>).
PREFIXES = ("", f"{ANCHOR}\\", f"{ANCHOR}\\coopera_test_{SESSION_UUID}\\")
_COMPONENT = re.compile(r"[A-Za-z0-9_.\-]+")


def check_path(raw_path: str, purpose: str) -> None:
    """Confere as propriedades acima para um caminho e uma finalidade."""
    try:
        result = validate_path_lexical(raw_path, purpose, anchor=ANCHOR, expected_uuid=SESSION_UUID)
    except (LexicalValidationError, ConfigurationError):
        return

    if result.raw_input != raw_path or result.purpose != purpose:
        raise AssertionError("o resultado não corresponde à entrada")
    for component in result.components:
        if component in {".", ".."} or not _COMPONENT.fullmatch(component):
            raise AssertionError(f"componente aprovado indevidamente: {component!r}")
    limit = 236 if purpose == "BANCO_TESTE" else 240
    if len(raw_path.encode("utf-16-le")) // 2 > limit:
        raise AssertionError("caminho aprovado acima do limite de comprimento")
    if purpose in SESSION_PURPOSES:
        anchor_parts = tuple(part.casefold() for part in ANCHOR.split("\\")[1:])
        key = tuple(part.casefold() for part in result.components)
        if key[: len(anchor_parts)] != anchor_parts:
            raise AssertionError(f"caminho de sessão fora da âncora: {raw_path!r}")


def TestOneInput(data: bytes) -> None:  # noqa: N802 - nome exigido pelo Atheris
    provider = atheris.FuzzedDataProvider(data)
    purpose = PURPOSES[provider.ConsumeIntInRange(0, len(PURPOSES) - 1)]
    prefix = PREFIXES[provider.ConsumeIntInRange(0, len(PREFIXES) - 1)]
    check_path(prefix + provider.ConsumeUnicodeNoSurrogates(200), purpose)


def main() -> None:
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
