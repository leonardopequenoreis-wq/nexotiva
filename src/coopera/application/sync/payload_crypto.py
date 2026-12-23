# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Criptografia autenticada do conteúdo dos pacotes de intercâmbio (S02, Inc 159).

Decisão do responsável pelo produto em 12/12/2026 ("Criptografar"): o conteúdo dos pacotes
``.coopera-data`` e ``.coopera-join`` leva CPF, telefone, endereço e lançamentos, e circula por
pen drive ou mensageiro. Ele vai cifrado com AES-256-GCM.

* **Chave:** ``HMAC-SHA256(chave_do_canal, domínio)``. A chave do canal (``tx_key``/``rx_key``)
  ou a chave do pacote de adesão continua servindo só ao HMAC; a de cifra é derivada dela com
  rótulo próprio, para nunca usar a mesma chave em dois algoritmos.
* **Nonce:** 12 bytes aleatórios por pacote, gravados no manifesto.
* **Dado associado:** o manifesto canônico sem ``payload_sha256`` (que é o resumo do próprio
  texto cifrado) e sem ``hmac_sha256``. Mudar qualquer outro campo do manifesto impede a
  decifração, mesmo que o HMAC fosse refeito.
* **Ordem na leitura:** HMAC sobre manifesto e texto cifrado, resumo do texto cifrado e, só
  então, a decifração.

A biblioteca ``cryptography`` é importada só ao cifrar ou decifrar: a inicialização confinada
dos testes (que não troca pacotes) não precisa dela na lista de pacotes permitidos.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any

from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.domain.exceptions import SyncCausalError, ValidationError

PAYLOAD_CIPHER = "AES-256-GCM"
ENCRYPTION_FIELD = "payload_encryption"
NONCE_BYTES = 12
_KEY_DOMAIN = b"COOPERA-PAYLOAD-AEAD-V1\x00"
_AAD_EXCLUDED = frozenset({"payload_sha256", "hmac_sha256"})

LEGACY_PLAINTEXT_MESSAGE = (
    "Pacote em formato antigo, sem criptografia. Atualize o Nexotiva na outra estação e gere o "
    "pacote de novo. Nada foi gravado."
)
UNSUPPORTED_ENCRYPTION_MESSAGE = "Pacote com criptografia em formato não suportado. Nada foi gravado."
DECRYPTION_FAILED_MESSAGE = (
    "Não foi possível decifrar o conteúdo do pacote: pacote alterado ou chave divergente. "
    "Nada foi gravado."
)


def derive_payload_key(channel_key: bytes) -> bytes:
    """Chave AES-256 de cifra derivada da chave de autenticação do canal (separação de chaves)."""
    return hmac.new(channel_key, _KEY_DOMAIN, hashlib.sha256).digest()


def new_encryption_header() -> dict[str, str]:
    """Cabeçalho de cifra de um pacote novo: algoritmo e nonce aleatório de 96 bits."""
    return {"cipher": PAYLOAD_CIPHER, "nonce_hex": os.urandom(NONCE_BYTES).hex()}


def _associated_data(manifest: dict[str, Any]) -> bytes:
    return jcs_canonical_bytes({k: v for k, v in manifest.items() if k not in _AAD_EXCLUDED})


def _nonce(manifest: dict[str, Any]) -> bytes:
    header = manifest.get(ENCRYPTION_FIELD)
    if header is None:
        raise ValidationError(LEGACY_PLAINTEXT_MESSAGE)
    if not isinstance(header, dict) or set(header) != {"cipher", "nonce_hex"} or (
            header["cipher"] != PAYLOAD_CIPHER):
        raise ValidationError(UNSUPPORTED_ENCRYPTION_MESSAGE)
    try:
        nonce = bytes.fromhex(str(header["nonce_hex"]))
    except ValueError as exc:
        raise ValidationError(UNSUPPORTED_ENCRYPTION_MESSAGE) from exc
    if len(nonce) != NONCE_BYTES:
        raise ValidationError(UNSUPPORTED_ENCRYPTION_MESSAGE)
    return nonce


def seal_payload(channel_key: bytes, manifest_core: dict[str, Any], plaintext: bytes) -> bytes:
    """Cifra ``plaintext`` com o nonce de ``manifest_core[ENCRYPTION_FIELD]`` e o manifesto como AAD."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(derive_payload_key(channel_key)).encrypt(
        _nonce(manifest_core), plaintext, _associated_data(manifest_core)
    )


def open_payload(channel_key: bytes, manifest: dict[str, Any], ciphertext: bytes) -> bytes:
    """Decifra e confere o conteúdo; qualquer divergência vira erro, nunca texto parcial."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = _nonce(manifest)
    try:
        return AESGCM(derive_payload_key(channel_key)).decrypt(nonce, ciphertext, _associated_data(manifest))
    except InvalidTag as exc:
        raise SyncCausalError(DECRYPTION_FAILED_MESSAGE) from exc
