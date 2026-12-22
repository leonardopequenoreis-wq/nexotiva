# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Limites de leitura da estrutura ZIP dos pacotes COOPERA."""

import io
import struct
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

_MAX_ENTRIES = 2
# Nome, campos extras e comentário têm comprimentos de 16 bits por entrada.
_MAX_DIRECTORY_BYTES = _MAX_ENTRIES * (zipfile.sizeCentralDir + 3 * 0xFFFF)


def directory_budget(core_entries: int, small_entries: int, small_variable_bytes: int = 512) -> int:
    """Limite de bytes do diretório: entradas principais com campos máximos e entradas pequenas."""
    return core_entries * (zipfile.sizeCentralDir + 3 * 0xFFFF) + small_entries * (
        zipfile.sizeCentralDir + small_variable_bytes)


class ZipBudgetError(zipfile.BadZipFile):
    """O arquivo excede um limite físico ou estrutural do pacote."""


class _ArchiveStream(io.BufferedReader):
    # Mantém a alocação limitada se o rodapé mudar entre a pré-validação e a abertura.
    checking_directory = True
    max_directory_bytes = _MAX_DIRECTORY_BYTES

    def read(self, size: int = -1) -> bytes:
        if not self.checking_directory:
            return super().read(size)
        if size > self.max_directory_bytes:
            raise ZipBudgetError("Estrutura do pacote inválida: leitura do diretório ZIP acima do limite.")
        # Versões anteriores do Python leem até EOF ao procurar um rodapé com comentário.
        data = super().read(self.max_directory_bytes + 1 if size < 0 else size)
        if len(data) > self.max_directory_bytes:
            raise ZipBudgetError("Estrutura do pacote inválida: leitura do rodapé ZIP acima do limite.")
        return data


@contextmanager
def open_bounded_zip(
    path: Path | bytes, max_archive_bytes: int, *, max_entries: int = _MAX_ENTRIES,
    max_directory_bytes: int = _MAX_DIRECTORY_BYTES,
) -> Iterator[zipfile.ZipFile]:
    """Valida a estrutura e abre o ZIP pelo mesmo descritor de arquivo.

    Padrão: 2 entradas (pacotes de sincronização e adesão). O backup pede mais entradas, para as
    cópias da quarentena, com limite de diretório calculado por ``directory_budget``.

    A-N06 (Inc 185): ``path`` também pode ser o conteúdo já lido (``bytes``). Assim quem leu o
    arquivo uma vez autentica exatamente esses bytes, sem abrir o caminho de novo.
    """
    raw = io.BytesIO(path) if isinstance(path, bytes | bytearray) else io.FileIO(path, "r")
    with _ArchiveStream(raw) as stream:
        stream.max_directory_bytes = max_directory_bytes
        _validate_zip_layout(stream, max_archive_bytes, max_entries, max_directory_bytes)
        with zipfile.ZipFile(stream, mode="r") as archive:
            stream.checking_directory = False
            yield archive


def _validate_zip_layout(
    stream: BinaryIO, max_archive_bytes: int, max_entries: int = _MAX_ENTRIES,
    max_directory_bytes: int = _MAX_DIRECTORY_BYTES,
) -> None:
    """Confere o tamanho e percorre o diretório sem materializar entradas ZIP."""
    stream.seek(0, 2)
    if stream.tell() > max_archive_bytes:
        raise ZipBudgetError("O tamanho físico do arquivo ZIP excede o limite seguro.")

    # Usa o mesmo leitor de rodapé do ZipFile para manter o suporte a comentários
    # e ZIP64. O leitor da biblioteca limita a busca à janela final do ZIP.
    try:
        end = zipfile._EndRecData(stream)
    except OSError as exc:
        raise zipfile.BadZipFile("Rodapé do arquivo ZIP ilegível.") from exc
    if end is None:
        raise zipfile.BadZipFile("Rodapé do arquivo ZIP ausente.")

    entries = end[zipfile._ECD_ENTRIES_TOTAL]
    directory_size = end[zipfile._ECD_SIZE]
    if entries > max_entries or directory_size > max_directory_bytes:
        raise ZipBudgetError("Estrutura do pacote inválida: diretório ZIP excede o limite seguro.")
    if (
        end[zipfile._ECD_DISK_NUMBER] != 0
        or end[zipfile._ECD_DISK_START] != 0
        or end[zipfile._ECD_ENTRIES_THIS_DISK] != entries
    ):
        raise zipfile.BadZipFile("Estrutura do ZIP não corresponde a um único volume.")

    directory_end = end[zipfile._ECD_LOCATION]
    if hasattr(zipfile, "_handle_prepended_data"):
        _, prefix_size = zipfile._handle_prepended_data(end)
        directory_start = end[zipfile._ECD_OFFSET] + prefix_size
        directory_end = directory_start + directory_size
    else:
        # Nas versões anteriores, a posição retornada aponta para o rodapé clássico.
        if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
            directory_end -= zipfile.sizeEndCentDir64 + zipfile.sizeEndCentDir64Locator
        directory_start = directory_end - directory_size
    if directory_start < end[zipfile._ECD_OFFSET]:
        raise zipfile.BadZipFile("Posição do diretório ZIP inválida.")

    stream.seek(directory_start)
    for _ in range(entries):
        if directory_end - stream.tell() < zipfile.sizeCentralDir:
            raise zipfile.BadZipFile("Diretório ZIP truncado.")
        raw_header = stream.read(zipfile.sizeCentralDir)
        if len(raw_header) != zipfile.sizeCentralDir:
            raise zipfile.BadZipFile("Cabeçalho do diretório ZIP truncado.")
        header = struct.unpack(zipfile.structCentralDir, raw_header)
        if header[zipfile._CD_SIGNATURE] != zipfile.stringCentralDir:
            raise zipfile.BadZipFile("Cabeçalho do diretório ZIP inválido.")
        variable_size = (
            header[zipfile._CD_FILENAME_LENGTH]
            + header[zipfile._CD_EXTRA_FIELD_LENGTH]
            + header[zipfile._CD_COMMENT_LENGTH]
        )
        if variable_size > directory_end - stream.tell():
            raise zipfile.BadZipFile("Entrada do diretório ZIP truncada.")
        stream.seek(variable_size, 1)
    if stream.tell() != directory_end:
        raise zipfile.BadZipFile("Quantidade de entradas ZIP divergente do rodapé.")
