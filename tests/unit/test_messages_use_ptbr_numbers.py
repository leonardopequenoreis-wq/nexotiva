# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Mensagens para a pessoa usam número no formato brasileiro, nunca ``R$ 999.00`` ou ``20.000 kg``.

``20.000 kg`` é o pior caso: em português lê-se vinte mil quilos, e eram vinte. A varredura abaixo lê o
código e recusa formatação crua (``{valor:.2f}``) dentro de erros e avisos; a troca certa é
``format_currency`` ou ``format_quantity``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import coopera
from coopera.utils.validators import parse_decimal, parse_percent, parse_quantity

SOURCE = Path(coopera.__file__).parent
MESSAGE_CALLS = ("Error", "warning", "information", "critical", "question", "setText", "setToolTip")


def _raw_numbers(tree: ast.AST) -> list[int]:
    """Linhas em que uma mensagem formata número com ponto decimal e ninguém troca o ponto."""
    found = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not ast.unparse(call.func).endswith(MESSAGE_CALLS):
            continue
        swapped = {
            id(node)
            for inner in ast.walk(call)
            if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == "replace"
            for node in ast.walk(inner.func.value)
        }
        for node in ast.walk(call):
            if isinstance(node, ast.FormattedValue) and node.format_spec is not None and id(node) not in swapped:
                if ast.unparse(node.format_spec).strip("f'\"").endswith(("1f", "2f", "3f", "1", "2", "3")):
                    found.append(node.lineno)
    return found


def test_the_scan_sees_a_raw_number_and_accepts_the_swapped_one():
    assert _raw_numbers(ast.parse('raise ValidationError(f"Saldo {x:.3f} kg")')) == [1]
    assert _raw_numbers(ast.parse('w.setText(f"{x:.2f}%".replace(".", ","))')) == []


def test_no_message_shows_a_raw_number():
    raw = {
        f"{path.relative_to(SOURCE).as_posix()}:{line}"
        for path in SOURCE.rglob("*.py")
        for line in _raw_numbers(ast.parse(path.read_text(encoding="utf-8")))
    }
    assert raw == set()


@pytest.mark.parametrize(("parse", "message"), [
    (parse_decimal, "Valor monetário inválido"),
    (parse_quantity, "Quantidade inválida"),
    (parse_percent, "Percentual inválido"),
])
@pytest.mark.parametrize("text", ["abc", "", "NaN", None])
def test_refusal_names_the_field_in_plain_portuguese(parse, message, text):
    with pytest.raises(ValueError, match=f"^{message}") as refused:
        parse(text)
    assert "class" not in str(refused.value) and "Valor de" not in str(refused.value)
