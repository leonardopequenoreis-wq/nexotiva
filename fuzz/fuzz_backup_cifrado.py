# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Fuzzing (Atheris) do cabeçalho da cópia de segurança cifrada (22/12/2026).

O cabeçalho é lido antes de qualquer conferência criptográfica, de um arquivo que pode ter vindo de
fora. Propriedades conferidas para quaisquer bytes de entrada:
- ``parse_header`` devolve o cabeçalho ou levanta ``InvalidBackupArchiveError``, nunca outra exceção;
- o custo do ``scrypt`` aceito está na lista permitida;
- o que foi aceito, gravado de novo, dá exatamente os mesmos bytes.

Metade das entradas altera um cabeçalho válido, para o fuzzer passar das primeiras conferências.

Execução: ``PYTHONPATH=src python fuzz/fuzz_backup_cifrado.py -max_total_time=60``.
"""

import sys

import atheris

with atheris.instrument_imports():
    # Só domínio (biblioteca padrão): o job de fuzzing instala apenas o Atheris.
    from coopera.domain.backup_encryption_header import (
        ALLOWED_KDF_N,
        EncryptedBackupHeader,
        parse_header,
    )
    from coopera.domain.backup_exceptions import InvalidBackupArchiveError

VALID_HEADER = EncryptedBackupHeader(
    key_id=bytes(range(16)), salt=bytes(16), nonce_prefix=bytes(7), wrap_nonce=bytes(12), wrapped_key=bytes(48)
).to_bytes()


def check_header(raw: bytes) -> None:
    """Confere as propriedades acima para bytes quaisquer."""
    try:
        header = parse_header(raw)
    except InvalidBackupArchiveError:
        return
    if header.kdf_n not in ALLOWED_KDF_N:
        raise AssertionError(f"custo de scrypt fora da lista: {header.kdf_n}")
    if header.to_bytes() != raw:
        raise AssertionError("cabeçalho aceito não volta aos mesmos bytes")


def TestOneInput(data: bytes) -> None:  # noqa: N802 - nome exigido pelo Atheris
    provider = atheris.FuzzedDataProvider(data)
    if provider.ConsumeBool():
        start = provider.ConsumeIntInRange(0, len(VALID_HEADER))
        end = provider.ConsumeIntInRange(start, len(VALID_HEADER))
        check_header(VALID_HEADER[:start] + provider.ConsumeBytes(256) + VALID_HEADER[end:])
    else:
        check_header(provider.ConsumeBytes(8192))


def main() -> None:
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
