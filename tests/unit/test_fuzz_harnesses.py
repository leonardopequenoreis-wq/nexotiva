# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Alvos de fuzzing (fuzz/) e o job que os roda (.github/workflows/fuzzing.yml).

O Atheris só existe no job de Linux. Aqui os alvos são carregados com um módulo ``atheris``
substituto, e as mesmas propriedades que o fuzzer confere são exercitadas com casos de borda
escolhidos à mão. Assim um alvo quebrado aparece na suíte normal, antes do job de fuzzing.
"""

from __future__ import annotations

import contextlib
import importlib.util
import re
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FUZZ_DIR = ROOT / "fuzz"
WORKFLOW = ROOT / ".github" / "workflows" / "fuzzing.yml"
TARGETS = sorted(path.stem for path in FUZZ_DIR.glob("fuzz_*.py"))


def _load(name: str, monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    stub = types.ModuleType("atheris")
    stub.instrument_imports = contextlib.nullcontext
    monkeypatch.setitem(sys.modules, "atheris", stub)
    spec = importlib.util.spec_from_file_location(f"fuzz_alvo_{name}", FUZZ_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_target_is_an_atheris_harness_listed_in_the_workflow():
    assert TARGETS == ["fuzz_backup_cifrado", "fuzz_caminhos", "fuzz_documentos", "fuzz_extratos", "fuzz_valores"]
    workflow = WORKFLOW.read_text(encoding="utf-8")
    matrix = re.search(r"target:\s*\[(?P<items>[^\]]+)\]", workflow)
    assert matrix is not None
    assert sorted(item.strip() for item in matrix["items"].split(",")) == TARGETS
    for name in TARGETS:
        source = (FUZZ_DIR / f"{name}.py").read_text(encoding="utf-8")
        # O OpenSSF Scorecard reconhece o fuzzing de Python por "import atheris".
        assert "\nimport atheris\n" in source
        assert "def TestOneInput(data: bytes) -> None:" in source
        assert "atheris.Setup(sys.argv, TestOneInput)" in source


def test_fuzz_dependency_is_pinned_by_hash_and_installed_without_resolving():
    lock = (FUZZ_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^atheris==\d+\.\d+\.\d+ \\\n\s+--hash=sha256:[0-9a-f]{64}$", lock, re.MULTILINE)
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "pip install --require-hashes --no-deps -r fuzz/requirements.txt" in workflow
    assert "permissions:\n  contents: read" in workflow
    # O nome do alvo chega ao shell por variável de ambiente, nunca interpolado no script.
    run_blocks = re.findall(r"run: \|\n((?:\s{10}.*\n)+)", workflow)
    assert run_blocks and all("${{" not in block for block in run_blocks)


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "529.982.247-25",
        "CPF: 529.982.247-25",
        "111.111.111-11",
        "11.222.333/0001-81",
        "00000000000000",
        "١٢٣",
        "５２９９８２２４７２５",
        "٥٢٩.٩٨٢.٢٤٧-٢٥",
        "529.98２.247-25",
        "११.२२२.३३३/०००१-८१",
        "cpf:",
        "\x00\x7f\u202e",
        "9" * 64,
    ],
)
def test_document_properties_hold_on_edge_cases(text, monkeypatch):
    _load("fuzz_documentos", monkeypatch).check_document_text(text)


def test_document_property_catches_validator_accepting_foreign_digits(monkeypatch):
    """A propriedade detecta o defeito antigo: validador que aceita dígito fora de 0-9."""
    module = _load("fuzz_documentos", monkeypatch)
    monkeypatch.setattr(module, "validate_cpf", lambda _text: True)
    with pytest.raises(AssertionError, match="fora de 0-9"):
        module.check_document_text("٥٢٩.٩٨٢.٢٤٧-٢٥")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "R$ 1.234,56",
        "-0,00",
        "1.000",
        "1.500,250",
        "0.125",
        "9999999999,99",
        "10000000000",
        "999999999,9995",
        "1e999999999",
        "-1E-999999999",
        "NaN",
        "Infinity",
        "sNaN",
        "1_000",
        "١٢٣",
        "R$R$ 5",
        ",",
        ".",
    ],
)
def test_amount_properties_hold_on_edge_cases(text, monkeypatch):
    _load("fuzz_valores", monkeypatch).check_amount_text(text)


@pytest.mark.parametrize(
    "tail",
    [
        "dados",
        "..",
        "a\\..\\b",
        "con",
        "a:b",
        "x" * 65,
        "data_3f2b8c1e-9d4a-4b7e-8f1a-2c3d4e5f6a7b",
        "data_3f2b8c1e-9d4a-4b7e-8f1a-2c3d4e5f6a7b\\test.db",
        "",
    ],
)
def test_path_properties_hold_on_edge_cases(tail, monkeypatch):
    harness = _load("fuzz_caminhos", monkeypatch)
    for purpose in harness.PURPOSES:
        for prefix in harness.PREFIXES:
            harness.check_path(prefix + tail, purpose)


def test_path_harness_reaches_accepted_session_paths(monkeypatch):
    harness = _load("fuzz_caminhos", monkeypatch)
    session = harness.PREFIXES[2].rstrip("\\")
    result = harness.validate_path_lexical(
        session, "SESSAO", anchor=harness.ANCHOR, expected_uuid=harness.SESSION_UUID
    )
    assert result.components[-1] == f"coopera_test_{harness.SESSION_UUID}"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "<STMTTRN><DTPOSTED>20261201<TRNAMT>-150.25<MEMO>Tarifa</STMTTRN>",
        "<STMTTRN><DTPOSTED>20261201<TRNAMT>" + "9" * 40,
        "<STMTTRN><DTPOSTED>99999999<TRNAMT>1.00",
        "<STMTTRN><DTPOSTED>20261201<TRNAMT>١٢٣.٤٥",
        "Data;Valor;Descrição\n01/12/2026;1.500,00;Venda PNAE",
        "Data;Valor\n01/12/2026;" + "9" * 40,
        "Data;Valor\n01/12/2026;" + "x" * 200_000,
        "x" * 200_000 + ";Valor\n1",
        "Data;Valor\n\"01/12/2026;1,00",
        "Data;Valor\n01/12/2026;1,00\x00",
    ],
    ids=lambda text: f"len{len(text)}",  # textos de 200 mil caracteres não cabem no nome do teste
)
def test_statement_properties_hold_on_edge_cases(text, monkeypatch):
    """R5-07: estes casos levantavam InvalidOperation, csv.Error ou ValueError antes da correção."""
    _load("fuzz_extratos", monkeypatch).check_statement_text(text)


def test_statement_harness_reaches_accepted_rows(monkeypatch):
    harness = _load("fuzz_extratos", monkeypatch)
    rows = harness.parse_csv_content("Data;Valor\n01/12/2026;1.500,00")
    assert [str(r.amount) for r in rows] == ["1500.00"]


@pytest.mark.parametrize(
    "raw",
    [b"", b"{}", b"[]", b"[" * 4000, b"\xff", b'{"version":2}', b'{"version":true}', b"1" * 4096, b" " * 5000],
    ids=lambda raw: f"len{len(raw)}",
)
def test_encrypted_backup_header_properties_hold_on_edge_cases(raw, monkeypatch):
    _load("fuzz_backup_cifrado", monkeypatch).check_header(raw)


def test_encrypted_backup_harness_reaches_accepted_headers(monkeypatch):
    harness = _load("fuzz_backup_cifrado", monkeypatch)
    assert harness.parse_header(harness.VALID_HEADER).to_bytes() == harness.VALID_HEADER
