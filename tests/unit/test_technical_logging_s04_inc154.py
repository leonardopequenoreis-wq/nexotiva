# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 154 — achado S04 da auditoria de segurança (11/12/2026): log técnico ligado e higienizado.

Antes: ``setup_technical_logging`` não tinha nenhum chamador, então no executável sem console os
avisos do aplicativo se perdiam; e o filtro só protegia senhas entre aspas, sem CPF/CNPJ nem a
pilha de exceções.
"""

from __future__ import annotations

import logging
import sys
from types import SimpleNamespace

import pytest

from coopera.utils import logging as tech_logging


@pytest.fixture
def log_file(tmp_path):
    settings = SimpleNamespace(
        paths=SimpleNamespace(logs_dir=tmp_path / "logs"),
        logging=SimpleNamespace(level="INFO", max_bytes=1_000_000, backup_count=1, file_logging_enabled=True),
    )
    root = logging.getLogger("coopera")
    before = list(root.handlers)
    previous_level = root.level
    for handler in before:  # o teste precisa do seu próprio arquivo
        root.removeHandler(handler)
    tech_logging.setup_technical_logging(settings, log_file_name="s04.log")
    added = [h for h in root.handlers if h not in before]
    try:
        yield tmp_path / "logs" / "s04.log"
    finally:
        for handler in added:
            handler.close()
            root.removeHandler(handler)
        for handler in before:
            root.addHandler(handler)
        root.setLevel(previous_level)


def _read(path):
    for handler in logging.getLogger("coopera").handlers:
        handler.flush()
    return path.read_text(encoding="utf-8")


SECRETS = (
    "123.456.789-09",
    "12345678909",
    "12.345.678/0001-90",
    "abc12345",
    "XYZ-77",
    "frase-secreta",
)


def test_log_file_masks_documents_and_unquoted_secrets(log_file):
    log = logging.getLogger("coopera.teste_s04")
    log.warning(
        "Cooperado CPF 123.456.789-09 (sem pontos 12345678909), comprador CNPJ 12.345.678/0001-90, "
        "senha=abc12345 join_code=XYZ-77 passphrase: frase-secreta"
    )
    text = _read(log_file)
    for secret in SECRETS:
        assert secret not in text, secret
    assert "[DOCUMENTO_PROTEGIDO]" in text
    assert "senha=[PROTEGIDO]" in text


def test_log_file_masks_exception_messages_and_arguments(log_file):
    log = logging.getLogger("coopera.teste_s04")
    try:
        raise ValueError("Já existe um cooperado cadastrado com o CPF '123.456.789-09'.")
    except ValueError:
        log.exception("Falha ao salvar %s", {"cpf": "123 456 789 09", "nome": "Ana"})
    text = _read(log_file)
    assert "123.456.789-09" not in text
    assert "123 456 789 09" not in text  # formato fora do padrão: protegido pela chave "cpf"
    assert "'nome': 'Ana'" in text
    assert "Traceback" in text and "ValueError" in text  # a pilha continua útil


def test_ordinary_numbers_stay_readable(log_file):
    logging.getLogger("coopera.teste_s04").warning(
        "Lote 8f14e45f-ceea-4672-9a1b-123456789012 com R$ 1.234,56 em 11/12/2026, sequência 42"
    )
    text = _read(log_file)
    assert "8f14e45f-ceea-4672-9a1b-123456789012" in text
    assert "R$ 1.234,56" in text and "11/12/2026" in text and "sequência 42" in text


def test_desktop_entrypoint_turns_on_technical_logging(monkeypatch):
    from coopera import main as entry

    calls = []
    monkeypatch.setattr(entry, "setup_technical_logging", lambda *a, **k: calls.append("log"))
    monkeypatch.setattr(entry, "run_desktop_app", lambda: calls.append("app") or 0)
    monkeypatch.setattr(sys, "argv", ["coopera"])
    with pytest.raises(SystemExit) as exit_info:
        entry.main()
    assert exit_info.value.code == 0
    assert calls == ["log", "app"], "o log técnico precisa ser ligado antes de abrir a janela"


def test_desktop_still_opens_when_the_log_folder_cannot_be_created(monkeypatch):
    from coopera import main as entry

    def broken(*_a, **_k):
        raise PermissionError("pasta de logs sem permissão")

    opened = []
    monkeypatch.setattr(entry, "setup_technical_logging", broken)
    monkeypatch.setattr(entry, "run_desktop_app", lambda: opened.append(True) or 0)
    monkeypatch.setattr(sys, "argv", ["coopera"])
    with pytest.raises(SystemExit):
        entry.main()
    assert opened == [True]
