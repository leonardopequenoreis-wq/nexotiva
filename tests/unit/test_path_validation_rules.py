# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Validação lexical de caminhos: cada regra recusa pelo código certo, e cada finalidade tem um só lugar."""

from __future__ import annotations

import pytest

from coopera.utils import path_validation as lex

ANCHOR = "C:\\CooperaQA\\testes"
SID = "3f2b8c1e-9d4a-4b7e-8f1a-2c3d4e5f6a7b"
SESSION = f"{ANCHOR}\\coopera_test_{SID}"
DATA = f"{SESSION}\\data_{SID}"
PLACES = {
    "SESSAO": SESSION, "DADOS": DATA, "BANCO_TESTE": f"{DATA}\\test.db", "WAL_TESTE": f"{DATA}\\test.db-wal",
    "SHM_TESTE": f"{DATA}\\test.db-shm", "LOGS": f"{SESSION}\\audit_logs", "TEMP": f"{SESSION}\\temp",
    "BASETEMP": f"{SESSION}\\pytest_basetemp", "CACHE": f"{SESSION}\\pytest_cache",
}


def _code(path, purpose="REFERENCIA_PROTEGIDA", **options):
    with pytest.raises(lex.LexicalValidationError) as refused:
        lex.validate_path_lexical(path, purpose, **options)
    return refused.value.code


@pytest.mark.parametrize(
    ("path", "code"),
    [
        (None, "LEX_TIPO"), (b"C:\\a", "LEX_TIPO"), ("", "LEX_VAZIO"),
        (" C:\\a", "LEX_WHITESPACE_EXTREMO"), ("C:\\a\u00a0", "LEX_WHITESPACE_EXTREMO"),
        ("C:/a", "LEX_BARRA"), ("C:", "LEX_UNIDADE"), ("ab\\c", "LEX_UNIDADE"), ("\\\\servidor\\a", "LEX_UNIDADE"),
        ("C:\\a:fluxo", "LEX_DOIS_PONTOS"), ("C:\\a\\", "LEX_SEPARADOR"), ("C:\\a\\\\b", "LEX_SEPARADOR"),
        ("C:\\a\\..\\b", "LEX_TRAVESSIA"), ("C:\\.", "LEX_TRAVESSIA"), ("C:\\a.\\b", "LEX_TERMINACAO"),
        ("C:\\a \\b", "LEX_TERMINACAO"), ("C:\\a?b", "LEX_CARACTERE_PROIBIDO"), ("C:\\a\x01b", "LEX_CARACTERE_PROIBIDO"),
        ("C:\\con", "LEX_DISPOSITIVO"), ("C:\\nul.txt", "LEX_DISPOSITIVO"), ("C:\\COM¹", "LEX_DISPOSITIVO"),
        ("C:\\a\ud800b", "LEX_UNICODE"), ("C:\\ação", "LEX_ALFABETO"),
        ("C:\\" + "a" * 65, "LEX_COMPRIMENTO"), ("C:\\" + "\\".join(["a" * 60] * 4), "LEX_COMPRIMENTO"),
    ],
)
def test_each_lexical_rule_refuses_with_its_own_code(path, code):
    assert _code(path) == code


def test_purpose_defines_what_the_path_may_be():
    assert _code(ANCHOR, "OUTRA") == _code(ANCHOR, None) == _code(ANCHOR, "VOLUME") == "LEX_FINALIDADE"
    assert _code("C:\\", "ANCORA") == "LEX_FINALIDADE"
    assert lex.validate_path_lexical("C:\\", "VOLUME").components == ()
    accepted = lex.validate_path_lexical("C:\\CooperaQA\\Testes", "ANCORA")
    assert accepted.comparison_key == ("c:", "cooperaqa", "testes") and accepted.extracted_uuid is None


@pytest.mark.parametrize("purpose", sorted(PLACES))
def test_each_session_purpose_accepts_only_its_own_place(purpose):
    options = {"anchor": ANCHOR, "expected_uuid": SID}
    result = lex.validate_path_lexical(PLACES[purpose], purpose, **options)
    assert result.extracted_uuid == SID
    for other, path in PLACES.items():
        if other != purpose:
            assert _code(path, purpose, **options) == "LEX_FINALIDADE"
    assert _code(PLACES[purpose].replace("C:", "D:"), purpose, **options) == "LEX_FINALIDADE"
    assert _code("C:\\CooperaQA", purpose, **options) == "LEX_FINALIDADE"
    assert _code(PLACES[purpose].replace("testes", "outros"), purpose, **options) == "LEX_FINALIDADE"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"expected_uuid": SID}, "exige parâmetro 'anchor'"),
        ({"anchor": ANCHOR}, "exige parâmetro 'expected_uuid'"),
        ({"anchor": 5, "expected_uuid": SID}, "'anchor' deve ser do tipo str"),
        ({"anchor": "C:/x", "expected_uuid": SID}, "LEX_BARRA"),
        ({"anchor": ANCHOR, "expected_uuid": 5}, "deve ser do tipo str"),
        ({"anchor": ANCHOR, "expected_uuid": SID[:-1]}, "36 caracteres"),
        ({"anchor": ANCHOR, "expected_uuid": SID.replace("-", "a")}, "sem hífen"),
        ({"anchor": ANCHOR, "expected_uuid": SID.upper()}, "hexadecimal minúsculo"),
        ({"anchor": ANCHOR, "expected_uuid": SID.replace("-4b7e", "-1b7e")}, "versão 4"),
        ({"anchor": ANCHOR, "expected_uuid": SID.replace("-8f1a", "-0f1a")}, "UUID v4|variante"),
    ],
)
def test_wrong_configuration_is_not_reported_as_a_wrong_path(options, message):
    with pytest.raises(lex.ConfigurationError, match=message):
        lex.validate_path_lexical(SESSION, "SESSAO", **options)
