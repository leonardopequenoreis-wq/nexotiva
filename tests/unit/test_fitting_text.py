# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Numa coluna estreita, o corte não pode esconder o que separa dois homônimos (25/12/2026)."""

import pytest

from coopera.presentation.components.table_utils import fitting_text

JOAO = "João da Silva"


@pytest.mark.parametrize(("text", "width", "shown"), [
    (f"{JOAO} (Vila Nova)", 40, f"{JOAO} (Vila Nova)"),
    (f"{JOAO} (Vila Nova) · 77ded417", 25, f"{JOAO} · 77ded417"),
    (f"{JOAO} (Vila Nova) · 77ded417", 20, "João da… · 77ded417"),
    (f"{JOAO} (Vila Nova) [CPF •••4725]", 23, "João da… [CPF •••4725]"),
    (f"{JOAO} [C-01] (Vila Nova)", 24, "João… [C-01] (Vila Nova)"),
    (f"{JOAO} [C-01] (Vila Nova)", 20, f"{JOAO} [C-01]"),
    (f"{JOAO} (Rio Acima)", 20, "João da… (Rio Acima)"),
    (f"{JOAO} (Vila Nova) — Acerto com Cooperado", 25, f"{JOAO} (Vila Nova)"),
    ("Ana (Vila Nova) · 77ded417", 15, "Ana · 77ded417"),
])
def test_the_name_is_cut_and_the_mark_stays(text, width, shown):
    result = fitting_text(text, width, len)
    assert result == shown and len(result) <= width


@pytest.mark.parametrize("text", [
    "Frete da safra de dezembro", "Maria Souza — Acerto com Cooperado", "", f"{JOAO} (Vila Nova) · 77ded417"])
def test_the_table_cuts_the_end_when_there_is_nothing_to_keep_or_no_room(text):
    assert fitting_text(text, 8, len) == text  # a própria tabela põe as reticências
