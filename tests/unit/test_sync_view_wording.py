# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Textos da comparação de um conflito de sincronização: o que a pessoa lê antes de escolher um lado."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from coopera.presentation.views import sync_view as view

MOMENT = datetime(2026, 12, 22, 15, 4, 5, tzinfo=UTC)
LOCAL = MOMENT.astimezone().strftime("%d/%m/%Y %H:%M:%S")
ENTITY = "12345678-0000-4000-8000-000000000000"


def _side(local, remote, side="local"):
    raw = [value if isinstance(value, str) else json.dumps(value) for value in (local, remote)]
    return view._format_conflict_side_ptbr(*raw, side=side)


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (None, "—"), ("", "—"), (MOMENT, LOCAL), (MOMENT.replace(tzinfo=None), LOCAL), ("2026-12-22T15:04:05Z", LOCAL),
        ("2026-12-22T15:04:05", LOCAL), ("ontem", "ontem"), (5, "—"),
    ],
)
def test_moments_are_shown_in_local_time(value, shown):
    assert view._format_local_datetime(value) == shown


@pytest.mark.parametrize(
    ("key", "value", "shown"),
    [
        ("name", None, "Não informado"), ("name", "", "Não informado"), ("is_active", True, "Ativo"),
        ("active", False, "Inativo"), ("paid", True, "Sim"), ("paid", False, "Não"), ("cpf", "52998224725", "529.982.247-25"),
        ("cpf", "123", "123"), ("status", "PAID", "Pago"), ("day", "2026-12-22", "22/12/2026"), ("day", "2026-13-45", "2026-13-45"),
        ("at", "2026-12-22 15:04:05+00:00", LOCAL), ("name", " Ana ", "Ana"), ("quantity", 7, "7"),
    ],
)
def test_field_values_are_readable(key, value, shown):
    assert view._format_ptbr_field_value(key, value) == shown


def test_record_is_identified_by_the_first_name_available():
    def summary(local, remote):
        return view._extract_payload_summary(json.dumps(local), remote, ENTITY)

    assert summary({"name": " Ana ", "description": "x"}, "{}") == "Ana (12345678)"
    assert summary({"name": 5, "description": "Frete"}, "{}") == "Frete (12345678)"
    assert summary({"x": 1}, '{"full_name": "Beto"}') == "Beto (12345678)"
    assert summary([], "nada") == "12345678"


def test_differences_come_first_and_only_in_the_side_shown():
    local, remote = {"name": "Ana", "phone": "1"}, {"name": "Ana Maria", "phone": "1", "notes": "novo"}
    text = _side(local, remote)
    assert text.index("Ana  [diferente]") < text.index("Demais campos:")
    assert "Não informado  [diferente]" in text  # campo que só existe do outro lado
    assert "Ana Maria  [diferente]" in _side(local, remote, "remote")
    same = _side({"name": "Ana"}, {"name": "Ana"})
    assert "Campos com diferença" not in same and same.startswith("Demais campos:")
    only_different = _side({"name": "Ana"}, {"name": "Bia"})
    assert "Demais campos" not in only_different
    assert _side({"name": "Ana"}, "ilegível").startswith("Demais campos:")


def test_unreadable_or_technical_payloads_do_not_hide_the_conflict():
    assert _side("ilegível", {"name": "Ana"}) == "ilegível"
    assert _side({"name": "Ana"}, "[1]", "remote") == "[1]"
    technical = {next(iter(view._TECHNICAL_PAYLOAD_KEYS)): "x"}
    assert _side(technical, technical) == "Sem campos de cadastro para exibir."


def test_suggested_file_names_are_safe():
    assert view._slugify_filename_part("Estação São José / 2") == "estacao-sao-jose-2"
    assert view._slugify_filename_part("???") == view._slugify_filename_part("") == "estacao"
    assert len(view._slugify_filename_part("a" * 80)) == 32
