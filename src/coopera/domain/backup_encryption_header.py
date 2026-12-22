# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cabeçalho da cópia de segurança cifrada: formato e leitura defensiva (decisões B1 a B5, 22/12/2026).

O arquivo começa com ``MAGIC``, o tamanho do cabeçalho (4 bytes, big-endian) e o cabeçalho em JSON
canônico; depois vêm os blocos cifrados (``infrastructure/backup/encrypted_file.py``).

O cabeçalho é lido antes de qualquer conferência criptográfica, de um arquivo que pode ter sido
adulterado. Por isso só valores exatos são aceitos: nenhum campo a mais ou a menos, uma única forma
de escrever o mesmo conteúdo, e um custo de ``scrypt`` que não trava o computador.

Só biblioteca padrão: o job de fuzzing instala apenas o Atheris.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from coopera.domain.backup_exceptions import InvalidBackupArchiveError

MAGIC = b"NEXOBKP1"
LENGTH_BYTES = 4
MAX_HEADER_BYTES = 4096
FORMAT_VERSION = 1
CIPHER = "AES-256-GCM-STREAM"
CHUNK_BYTES = 1024 * 1024

KDF = "scrypt"
KDF_R = 8
KDF_P = 1
DEFAULT_KDF_N = 2**17  # 128 MiB: mais pesado que o do login, porque o ataque ao arquivo é sem limite
ALLOWED_KDF_N = frozenset({2**15, 2**16, 2**17})

_HEX = re.compile(r"[0-9a-f]+")
_FIELDS = {"version", "cipher", "chunk_bytes", "nonce_prefix", "key_id", "kdf", "wrapped_key"}
_KDF_FIELDS = {"name", "n", "r", "p", "salt"}
_WRAPPED_FIELDS = {"nonce", "ciphertext"}

INVALID_HEADER_MESSAGE = (
    "O cabeçalho desta cópia de segurança cifrada está danificado ou foi alterado. Use outra cópia."
)
UNSUPPORTED_VERSION_MESSAGE = (
    "Esta cópia de segurança foi feita por uma versão mais nova do Nexotiva. Atualize o programa para abri-la."
)


@dataclass(frozen=True)
class EncryptedBackupHeader:
    """Dados públicos da cópia cifrada. ``key_id`` é sorteado, nunca calculado a partir da frase."""

    key_id: bytes
    salt: bytes
    nonce_prefix: bytes
    wrap_nonce: bytes
    wrapped_key: bytes
    kdf_n: int = DEFAULT_KDF_N

    @property
    def key_label(self) -> str:
        """Código curto que identifica a folha de recuperação (ex.: ``3A7F-91C2``)."""
        return format_key_label(self.key_id)

    def public_fields(self) -> dict[str, Any]:
        """Campos sem a chave do arquivo: são o dado associado que protege a própria chave cifrada."""
        return {
            "version": FORMAT_VERSION,
            "cipher": CIPHER,
            "chunk_bytes": CHUNK_BYTES,
            "nonce_prefix": self.nonce_prefix.hex(),
            "key_id": self.key_id.hex(),
            "kdf": {"name": KDF, "n": self.kdf_n, "r": KDF_R, "p": KDF_P, "salt": self.salt.hex()},
        }

    def to_bytes(self) -> bytes:
        """Cabeçalho em JSON canônico (chaves em ordem, sem espaços, só ASCII)."""
        return canonical_json({
            **self.public_fields(),
            "wrapped_key": {"nonce": self.wrap_nonce.hex(), "ciphertext": self.wrapped_key.hex()},
        })


def format_key_label(key_id: bytes) -> str:
    """Formata o início do identificador da chave como aparece na tela e na folha impressa."""
    text = key_id[:4].hex().upper()
    return f"{text[:4]}-{text[4:]}"


def canonical_json(value: dict[str, Any]) -> bytes:
    """JSON canônico para este cabeçalho, que só tem textos ASCII e inteiros."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _exact_int(value: Any) -> int:
    if type(value) is not int:  # ``True`` também é ``int`` para o Python
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    return value


def _hex_field(value: Any, size: int) -> bytes:
    if not isinstance(value, str) or len(value) != size * 2 or not _HEX.fullmatch(value):
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    return bytes.fromhex(value)


def _object(value: Any, fields: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    return value


def parse_header(raw: bytes) -> EncryptedBackupHeader:
    """Lê o cabeçalho ou levanta ``InvalidBackupArchiveError``; nunca outra exceção."""
    if not raw or len(raw) > MAX_HEADER_BYTES:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    try:
        data = json.loads(raw.decode("ascii"))
    except (ValueError, RecursionError) as exc:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE) from exc
    if isinstance(data, dict) and type(data.get("version")) is int and data["version"] > FORMAT_VERSION:
        raise InvalidBackupArchiveError(UNSUPPORTED_VERSION_MESSAGE)

    data = _object(data, _FIELDS)
    kdf = _object(data["kdf"], _KDF_FIELDS)
    wrapped = _object(data["wrapped_key"], _WRAPPED_FIELDS)
    expected = (
        (_exact_int(data["version"]), FORMAT_VERSION),
        (data["cipher"], CIPHER),
        (_exact_int(data["chunk_bytes"]), CHUNK_BYTES),
        (kdf["name"], KDF),
        (_exact_int(kdf["r"]), KDF_R),
        (_exact_int(kdf["p"]), KDF_P),
    )
    kdf_n = _exact_int(kdf["n"])
    if any(found != wanted for found, wanted in expected) or kdf_n not in ALLOWED_KDF_N:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)

    header = EncryptedBackupHeader(
        key_id=_hex_field(data["key_id"], 16),
        salt=_hex_field(kdf["salt"], 16),
        nonce_prefix=_hex_field(data["nonce_prefix"], 7),
        wrap_nonce=_hex_field(wrapped["nonce"], 12),
        wrapped_key=_hex_field(wrapped["ciphertext"], 48),
        kdf_n=kdf_n,
    )
    # Uma forma só para o mesmo conteúdo: recusa chave repetida, espaços e outra ordem.
    if header.to_bytes() != raw:
        raise InvalidBackupArchiveError(INVALID_HEADER_MESSAGE)
    return header
