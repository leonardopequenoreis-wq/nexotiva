# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Estrutura do ZIP recebido: diretório adulterado é recusado antes de abrir qualquer entrada."""

from __future__ import annotations

import io
import struct
import zipfile

import pytest

from coopera.infrastructure import zip_layout


def _zip(names=("a.json", "b.bin")) -> bytearray:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"conteudo")
    return bytearray(buffer.getvalue())


def _open(raw, **limits):
    with zip_layout.open_bounded_zip(bytes(raw), 1_000_000, **limits) as archive:
        return archive.namelist()


def _footer(raw) -> int:
    return raw.rindex(zipfile.stringEndArchive)


def _directory(raw) -> int:
    return raw.index(zipfile.stringCentralDir)


def _with(raw, offset, layout, *values):
    struct.pack_into(layout, raw, offset, *values)
    return raw


def test_intact_archive_opens_even_with_a_prefix_or_a_comment():
    raw = _zip()
    assert _open(raw) == ["a.json", "b.bin"]
    assert _open(b"lixo antes" + bytes(raw)) == ["a.json", "b.bin"]
    end = _footer(raw)
    assert _open(bytes(_with(raw, end + 20, "<H", 3)) + b"oi!") == ["a.json", "b.bin"]


def test_older_python_reads_the_same_layout(monkeypatch):
    """Sem o auxiliar que o Python novo tem, a posição do diretório é calculada pelo rodapé."""
    monkeypatch.delattr(zipfile, "_handle_prepended_data", raising=False)
    raw = _zip()
    zip_layout._validate_zip_layout(io.BytesIO(raw), 1_000_000)
    end = _footer(raw)
    with pytest.raises(zipfile.BadZipFile, match="Posição do diretório"):
        zip_layout._validate_zip_layout(io.BytesIO(_with(raw, end + 16, "<L", len(raw) * 2)), 1_000_000)


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lambda r: _with(r, _footer(r) + 4, "<HH", 1, 1), "único volume"),
        (lambda r: _with(r, _footer(r) + 8, "<HH", 1, 2), "único volume"),
        (lambda r: _with(r, _footer(r) + 8, "<HH", 1, 1), "divergente do rodapé"),
        (lambda r: _with(r, _directory(r), "<4s", b"XXXX"), "Cabeçalho do diretório ZIP inválido"),
        (lambda r: _with(r, _directory(r) + 28, "<H", 9_000), "Entrada do diretório ZIP truncada"),
        (lambda r: r[: _footer(r)], "ausente"),
    ],
)
def test_damaged_directory_is_refused(damage, message):
    with pytest.raises(zipfile.BadZipFile, match=message):
        _open(damage(_zip()))


def test_directory_with_fewer_entries_than_announced():
    raw = _zip(["a.json"])
    with pytest.raises(zipfile.BadZipFile, match="truncado"):
        _open(_with(raw, _footer(raw) + 8, "<HH", 2, 2))


def test_limits_apply_before_reading():
    raw = _zip(["a", "b", "c"])
    with pytest.raises(zip_layout.ZipBudgetError, match="excede o limite seguro"):
        _open(raw)
    assert len(_open(raw, max_entries=3)) == 3
    with pytest.raises(zip_layout.ZipBudgetError, match="tamanho físico"), zip_layout.open_bounded_zip(bytes(raw), 10):
        pass
    stream = zip_layout._ArchiveStream(io.BytesIO(b"x" * 100))
    stream.max_directory_bytes = 10
    with pytest.raises(zip_layout.ZipBudgetError, match="diretório ZIP acima"):
        stream.read(11)
    with pytest.raises(zip_layout.ZipBudgetError, match="rodapé ZIP acima"):
        stream.read()
    assert stream.read(5) == b"xxxxx" or stream.tell() > 0
    stream.checking_directory = False
    stream.seek(0)
    assert len(stream.read()) == 100
