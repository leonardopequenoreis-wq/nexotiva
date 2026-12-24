# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cifra em blocos da cópia de segurança (decisões B1 a B5, 22/12/2026).

* **Chave do arquivo:** 32 bytes aleatórios, nova a cada chamada de ``encrypt_file``. Vai no
  cabeçalho, cifrada pela chave de recuperação.
* **Chave de recuperação:** ``scrypt(frase-senha, salt)``. O computador da cooperativa pode guardá-la
  (DPAPI) e gerar cópias sem ninguém digitar a frase; outro computador a refaz com a frase.
* **Blocos (construção STREAM):** AES-256-GCM em blocos de 1 MiB. O nonce de cada um é
  ``prefixo do arquivo (7) + número do bloco (4) + marca de final (1)``, e o dado associado é o
  resumo de tudo o que vem antes dos blocos. Trocar, repetir, cortar ou acrescentar blocos, ou
  mudar qualquer byte do cabeçalho, impede a abertura.
* **Resumo:** o conteúdo cifrado começa com um resumo curto (data, versão, contagens), que cabe no
  primeiro bloco. A lista de cópias lê só esse bloco, sem decifrar o arquivo inteiro.
* **Leitura:** o resultado só existe no destino depois do bloco final conferido. Em qualquer erro,
  o arquivo parcial é apagado.

Trocar a frase-senha vale para as cópias novas; as antigas continuam abrindo com a frase antiga.
A biblioteca ``cryptography`` é importada só ao cifrar ou decifrar, como em ``payload_crypto``.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import BinaryIO

from coopera.domain.backup_encryption_header import (
    ALLOWED_KDF_N,
    CHUNK_BYTES,
    DEFAULT_KDF_N,
    INVALID_HEADER_MESSAGE,
    KDF_P,
    KDF_R,
    LENGTH_BYTES,
    MAGIC,
    MAX_HEADER_BYTES,
    EncryptedBackupHeader,
    canonical_json,
    format_key_label,
    parse_header,
)
from coopera.domain.backup_exceptions import (
    BackupDecryptionError,
    InvalidBackupArchiveError,
    WrongRecoveryPhraseError,
)
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.backup.archive import MAX_ARCHIVE_BYTES

MIN_PHRASE_LENGTH = 20
MAX_PHRASE_LENGTH = 256
KDF_MAX_MEMORY = 192 * 1024 * 1024  # N=2^17 com r=8 usa 128 MiB e mais uma folga interna do OpenSSL

MAX_SUMMARY_BYTES = 64 * 1024

_TAG_BYTES = 16
_SUMMARY_LENGTH_BYTES = 4
_WRAP_DOMAIN = b"NEXOTIVA-BACKUP-WRAP-V1\x00"

WRONG_KEY_MESSAGE = (
    "A cópia não abriu. A frase-senha não é a desta cópia ou o arquivo foi alterado. "
    "Confira o código da folha de recuperação. Nada foi restaurado."
)
DAMAGED_CONTENT_MESSAGE = (
    "Esta cópia de segurança está incompleta ou foi alterada. Use outra cópia. Nada foi restaurado."
)
NOT_ENCRYPTED_MESSAGE = "Este arquivo não é uma cópia de segurança cifrada do Nexotiva."
TOO_LARGE_MESSAGE = "A cópia de segurança passa do tamanho máximo aceito."


@dataclass(frozen=True)
class RecoveryKey:
    """Chave de recuperação e os dados públicos para refazê-la a partir da frase-senha."""

    key_id: bytes
    salt: bytes
    key: bytes = field(repr=False)
    kdf_n: int = DEFAULT_KDF_N

    @property
    def label(self) -> str:
        """Código curto da folha de recuperação."""
        return format_key_label(self.key_id)


def normalize_phrase(phrase: str) -> str:
    """Forma única da frase: maiúsculas, acentos e espaços a mais não mudam a chave.

    A frase é copiada de um papel, às vezes anos depois e em outro teclado.
    """
    decomposed = unicodedata.normalize("NFKD", phrase.casefold())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_accents.split())


def _derive_key(phrase: str, salt: bytes, kdf_n: int) -> bytes:
    if kdf_n not in ALLOWED_KDF_N:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    if len(phrase) > MAX_PHRASE_LENGTH:
        raise ValidationError(f"A frase-senha pode ter no máximo {MAX_PHRASE_LENGTH} caracteres.")
    return hashlib.scrypt(
        normalize_phrase(phrase).encode("utf-8"),
        salt=salt, n=kdf_n, r=KDF_R, p=KDF_P, dklen=32, maxmem=KDF_MAX_MEMORY,
    )


def create_recovery_key(phrase: str, *, kdf_n: int = DEFAULT_KDF_N) -> RecoveryKey:
    """Cria a chave de recuperação de uma frase nova, com identificador e salt sorteados."""
    if len(normalize_phrase(phrase)) < MIN_PHRASE_LENGTH:
        raise ValidationError(f"A frase-senha precisa ter pelo menos {MIN_PHRASE_LENGTH} caracteres.")
    salt = secrets.token_bytes(16)
    return RecoveryKey(secrets.token_bytes(16), salt, _derive_key(phrase, salt, kdf_n), kdf_n)


def recovery_key_from_phrase(phrase: str, header: EncryptedBackupHeader) -> RecoveryKey:
    """Refaz a chave de recuperação em outro computador, com a frase e o cabeçalho da cópia."""
    return RecoveryKey(header.key_id, header.salt, _derive_key(phrase, header.salt, header.kdf_n), header.kdf_n)


def is_encrypted_backup(path: str | Path) -> bool:
    """Diz se o arquivo começa como uma cópia cifrada (as cópias antigas são ZIP)."""
    with Path(path).open("rb") as source:
        return source.read(len(MAGIC)) == MAGIC


def read_encrypted_header(path: str | Path) -> EncryptedBackupHeader:
    """Lê só o cabeçalho, sem chave. O conteúdo dele ainda não foi autenticado."""
    with Path(path).open("rb") as source:
        return _read_prelude(source)[0]


def _read_prelude(source: BinaryIO) -> tuple[EncryptedBackupHeader, bytes]:
    start = source.read(len(MAGIC) + LENGTH_BYTES)
    if start[: len(MAGIC)] != MAGIC:
        raise InvalidBackupArchiveError(NOT_ENCRYPTED_MESSAGE)
    size = int.from_bytes(start[len(MAGIC):], "big")
    if len(start) != len(MAGIC) + LENGTH_BYTES or not 0 < size <= MAX_HEADER_BYTES:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    raw = source.read(size)
    if len(raw) != size:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    return parse_header(raw), start + raw


def _blocks(source: BinaryIO, size: int, prefix: bytes = b"") -> Iterator[tuple[int, bool, bytes]]:
    """Lê ``prefix`` e o arquivo em blocos de ``size`` bytes e avisa qual é o último."""
    index, current = 0, prefix + source.read(size - len(prefix))
    while True:
        following = source.read(size) if len(current) == size else b""
        yield index, not following, current
        if not following:
            return
        index, current = index + 1, following


def _nonce(prefix: bytes, index: int, final: bool) -> bytes:
    return prefix + index.to_bytes(4, "big") + (b"\x01" if final else b"\x00")


def _wrap_associated_data(header: EncryptedBackupHeader) -> bytes:
    return _WRAP_DOMAIN + canonical_json(header.public_fields())


def _write_new_file(destination: Path, chunks: Iterator[bytes]) -> None:
    """Grava num arquivo que ainda não existe e o apaga se algo falhar no meio."""
    with destination.open("xb") as output:
        try:
            for chunk in chunks:
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        except BaseException:
            output.close()
            destination.unlink(missing_ok=True)
            raise


def encrypt_file(
    source_path: str | Path, destination_path: str | Path, recovery: RecoveryKey, *, summary: bytes = b""
) -> EncryptedBackupHeader:
    """Cifra ``source_path`` em ``destination_path`` (que não pode existir) e devolve o cabeçalho."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(summary) > MAX_SUMMARY_BYTES:
        raise ValidationError("O resumo da cópia de segurança passa do tamanho máximo aceito.")
    if Path(source_path).stat().st_size > MAX_ARCHIVE_BYTES:
        raise InvalidBackupArchiveError(TOO_LARGE_MESSAGE)
    file_key = AESGCM.generate_key(bit_length=256)
    unsealed = EncryptedBackupHeader(
        key_id=recovery.key_id, salt=recovery.salt, nonce_prefix=secrets.token_bytes(7),
        wrap_nonce=secrets.token_bytes(12), wrapped_key=b"", kdf_n=recovery.kdf_n,
    )
    wrapped_key = AESGCM(recovery.key).encrypt(unsealed.wrap_nonce, file_key, _wrap_associated_data(unsealed))
    header = replace(unsealed, wrapped_key=wrapped_key)
    raw_header = header.to_bytes()
    prelude = MAGIC + len(raw_header).to_bytes(LENGTH_BYTES, "big") + raw_header
    associated = hashlib.sha256(prelude).digest()
    cipher = AESGCM(file_key)
    prefix = len(summary).to_bytes(_SUMMARY_LENGTH_BYTES, "big") + summary

    with Path(source_path).open("rb") as source:
        def sealed() -> Iterator[bytes]:
            yield prelude
            for index, final, block in _blocks(source, CHUNK_BYTES, prefix):
                yield cipher.encrypt(_nonce(header.nonce_prefix, index, final), block, associated)

        _write_new_file(Path(destination_path), sealed())
    return header


def _split_summary(first_block: bytes) -> tuple[bytes, bytes]:
    size = int.from_bytes(first_block[:_SUMMARY_LENGTH_BYTES], "big")
    end = _SUMMARY_LENGTH_BYTES + size
    if len(first_block) < end or size > MAX_SUMMARY_BYTES:
        raise BackupDecryptionError(DAMAGED_CONTENT_MESSAGE)
    return first_block[_SUMMARY_LENGTH_BYTES:end], first_block[end:]


def _open_blocks(source: BinaryIO, recovery: RecoveryKey) -> tuple[EncryptedBackupHeader, Iterator[bytes]]:
    """Abre a chave do arquivo e devolve o cabeçalho e os blocos decifrados, um a um."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    header, prelude = _read_prelude(source)
    try:
        file_key = AESGCM(recovery.key).decrypt(header.wrap_nonce, header.wrapped_key, _wrap_associated_data(header))
    except InvalidTag as exc:
        raise WrongRecoveryPhraseError(WRONG_KEY_MESSAGE) from exc
    associated = hashlib.sha256(prelude).digest()
    cipher = AESGCM(file_key)

    def opened() -> Iterator[bytes]:
        for index, final, block in _blocks(source, CHUNK_BYTES + _TAG_BYTES):
            try:
                plain = cipher.decrypt(_nonce(header.nonce_prefix, index, final), block, associated)
            except (InvalidTag, ValueError) as exc:
                raise BackupDecryptionError(DAMAGED_CONTENT_MESSAGE) from exc
            yield plain

    return header, opened()


def read_summary(path: str | Path, recovery: RecoveryKey) -> bytes:
    """Decifra só o resumo. Não diz se o resto do arquivo está inteiro."""
    with Path(path).open("rb") as source:
        _header, blocks = _open_blocks(source, recovery)
        return _split_summary(next(blocks))[0]


def verify_file(path: str | Path, recovery: RecoveryKey) -> bytes:
    """Confere todos os blocos, sem gravar nada, e devolve o resumo."""
    with Path(path).open("rb") as source:
        _header, blocks = _open_blocks(source, recovery)
        summary = _split_summary(next(blocks))[0]
        for _block in blocks:
            pass
        return summary


def decrypt_file(
    source_path: str | Path,
    destination_path: str | Path,
    recovery: RecoveryKey,
    *,
    max_bytes: int = MAX_ARCHIVE_BYTES,
) -> EncryptedBackupHeader:
    """Decifra para ``destination_path`` (que não pode existir). O destino deve ser uma pasta privada."""
    with Path(source_path).open("rb") as source:
        header, blocks = _open_blocks(source, recovery)

        def content() -> Iterator[bytes]:
            total = 0
            for index, plain in enumerate(blocks):
                chunk = plain if index else _split_summary(plain)[1]
                total += len(chunk)
                if total > max_bytes:
                    raise InvalidBackupArchiveError(TOO_LARGE_MESSAGE)
                yield chunk

        _write_new_file(Path(destination_path), content())
    return header
