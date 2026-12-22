# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cifra em blocos da cópia de segurança (decisões B1 a B5, 22/12/2026).

Só dados sintéticos. O custo do ``scrypt`` cai para o mínimo aceito, exceto no teste do valor padrão.
"""

import json
import secrets
import tracemalloc

import pytest

from coopera.domain.backup_encryption_header import (
    CHUNK_BYTES,
    DEFAULT_KDF_N,
    LENGTH_BYTES,
    MAGIC,
    parse_header,
)
from coopera.domain.backup_exceptions import BackupDecryptionError, InvalidBackupArchiveError
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.backup import encrypted_file as enc

PHRASE = "castanha rio canoa farinha açaí terreiro"
FAST_N = 2**15
SEALED_BLOCK = CHUNK_BYTES + 16


@pytest.fixture(scope="module")
def recovery():
    return enc.create_recovery_key(PHRASE, kdf_n=FAST_N)


@pytest.fixture
def sealed(tmp_path, recovery):
    """Arquivo de 3 blocos cheios mais um pedaço, já cifrado."""
    source = tmp_path / "origem.zip"
    source.write_bytes(secrets.token_bytes(3 * CHUNK_BYTES + 123))
    target = tmp_path / "copia.coopera-backup"
    enc.encrypt_file(source, target, recovery)
    return source, target


def _split(path):
    raw = path.read_bytes()
    start = len(MAGIC) + LENGTH_BYTES
    size = int.from_bytes(raw[len(MAGIC):start], "big")
    body = raw[start + size:]
    return raw[:start + size], [body[i:i + SEALED_BLOCK] for i in range(0, len(body), SEALED_BLOCK)]


def _assert_refused(tmp_path, content, recovery, error=BackupDecryptionError, match=None):
    broken, out = tmp_path / "alterada", tmp_path / "saida"
    broken.write_bytes(content)
    with pytest.raises(error, match=match):
        enc.decrypt_file(broken, out, recovery)
    assert not out.exists()  # nada parcial fica no disco


@pytest.mark.parametrize("size", [0, 1, CHUNK_BYTES - 5, CHUNK_BYTES - 4, CHUNK_BYTES - 3, CHUNK_BYTES, 2 * CHUNK_BYTES - 4])
def test_round_trip_at_block_boundaries(tmp_path, recovery, size):
    source, target, out = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    source.write_bytes(secrets.token_bytes(size))
    written = enc.encrypt_file(source, target, recovery)
    assert enc.is_encrypted_backup(target) and not enc.is_encrypted_backup(source)
    assert enc.read_encrypted_header(target) == written == enc.decrypt_file(target, out, recovery)
    assert out.read_bytes() == source.read_bytes()


def test_content_and_metadata_are_not_readable(tmp_path, recovery):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes("CPF 529.982.247-25 Cooperativa Sintética".encode() * 50)
    enc.encrypt_file(source, target, recovery)
    raw = target.read_bytes()
    assert b"529.982" not in raw and b"Cooperativa" not in raw
    assert recovery.key not in raw and recovery.key.hex().encode() not in raw


def test_another_computer_opens_with_the_phrase_only(tmp_path, sealed):
    source, target = sealed
    header = enc.read_encrypted_header(target)
    typed = "  CASTANHA rio canoa  farinha acai TERREIRO "  # caixa, acento e espaços da digitação
    rebuilt = enc.recovery_key_from_phrase(typed, header)
    enc.decrypt_file(target, tmp_path / "saida", rebuilt)
    assert (tmp_path / "saida").read_bytes() == source.read_bytes()


def test_wrong_phrase_is_refused(tmp_path, sealed):
    target = sealed[1]
    wrong = enc.recovery_key_from_phrase(PHRASE + " errada", enc.read_encrypted_header(target))
    with pytest.raises(BackupDecryptionError, match="frase-senha"):
        enc.decrypt_file(target, tmp_path / "saida", wrong)
    assert not (tmp_path / "saida").exists()


@pytest.mark.parametrize("change", ["trocar", "repetir", "cortar_final", "cortar_no_meio", "acrescentar", "so_cabecalho"])
def test_block_tampering_is_refused(tmp_path, sealed, recovery, change):
    prelude, blocks = _split(sealed[1])
    assert len(blocks) == 4
    altered = {
        "trocar": [blocks[1], blocks[0], *blocks[2:]],
        "repetir": [blocks[0], *blocks],
        "cortar_final": blocks[:-1],
        "cortar_no_meio": [*blocks[:-1], blocks[-1][:-5]],
        "acrescentar": [*blocks, b"x"],
        "so_cabecalho": [],
    }[change]
    _assert_refused(tmp_path, prelude + b"".join(altered), recovery)


def test_blocks_from_another_copy_are_refused(tmp_path, sealed, recovery):
    other = tmp_path / "outra"
    enc.encrypt_file(sealed[0], other, recovery)  # mesmo conteúdo e mesma chave de recuperação
    prelude, blocks = _split(sealed[1])
    _assert_refused(tmp_path, prelude + _split(other)[1][0] + b"".join(blocks[1:]), recovery)


@pytest.mark.parametrize("field", ["key_id", "nonce_prefix", "salt", "n"])
def test_changing_any_public_field_is_refused(tmp_path, sealed, recovery, field):
    prelude, blocks = _split(sealed[1])
    data = json.loads(prelude[len(MAGIC) + LENGTH_BYTES:])
    if field == "n":
        data["kdf"]["n"] = 2**16
    elif field == "salt":
        data["kdf"]["salt"] = "00" * 16
    else:
        data[field] = "00" * (len(data[field]) // 2)
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    parse_header(raw)  # o cabeçalho alterado é bem formado: quem recusa é a criptografia
    content = MAGIC + len(raw).to_bytes(LENGTH_BYTES, "big") + raw + b"".join(blocks)
    # A recusa vem já na abertura da chave do arquivo, antes de decifrar qualquer bloco.
    _assert_refused(tmp_path, content, recovery, match="frase-senha")


def test_each_copy_uses_new_random_values(tmp_path, sealed, recovery):
    first = enc.read_encrypted_header(sealed[1])
    second = enc.encrypt_file(sealed[0], tmp_path / "outra", recovery)
    assert (first.key_id, first.salt) == (second.key_id, second.salt)
    assert first.nonce_prefix != second.nonce_prefix
    assert first.wrap_nonce != second.wrap_nonce and first.wrapped_key != second.wrapped_key


def test_changing_the_phrase_keeps_old_copies_on_the_old_phrase(tmp_path, sealed, recovery):
    new = enc.create_recovery_key("tucupi vazante remo paneiro ingá maré", kdf_n=FAST_N)
    assert new.label != recovery.label and new.key_id != recovery.key_id
    enc.encrypt_file(sealed[0], tmp_path / "nova", new)
    enc.decrypt_file(sealed[1], tmp_path / "antiga_aberta", recovery)
    for path, key in ((sealed[1], new), (tmp_path / "nova", recovery)):
        with pytest.raises(BackupDecryptionError):
            enc.decrypt_file(path, tmp_path / "saida", key)


def test_key_id_does_not_come_from_the_phrase():
    a, b = (enc.create_recovery_key(PHRASE, kdf_n=FAST_N) for _ in range(2))
    assert a.key_id != b.key_id and a.salt != b.salt and a.key != b.key


def test_key_never_appears_in_repr(recovery):
    assert recovery.key.hex() not in repr(recovery) and repr(recovery.key) not in repr(recovery)


def test_default_cost_fits_the_memory_ceiling():
    """N=2^17 não cabia no teto de 128 MiB usado no login ("memory limit exceeded")."""
    assert enc.create_recovery_key(PHRASE).kdf_n == DEFAULT_KDF_N == 2**17


def test_phrase_length_limits():
    with pytest.raises(ValidationError, match="pelo menos"):
        enc.create_recovery_key("curta      demais     ", kdf_n=FAST_N)
    with pytest.raises(ValidationError, match="no máximo"):
        enc.create_recovery_key("a" * 257, kdf_n=FAST_N)


def test_existing_destination_is_never_overwritten(tmp_path, sealed, recovery):
    taken = tmp_path / "ocupado"
    taken.write_bytes(b"importante")
    with pytest.raises(FileExistsError):
        enc.encrypt_file(sealed[0], taken, recovery)
    with pytest.raises(FileExistsError):
        enc.decrypt_file(sealed[1], taken, recovery)
    assert taken.read_bytes() == b"importante"


def test_write_failure_leaves_no_partial_copy(tmp_path, sealed, recovery, monkeypatch):
    def disk_full(_fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(enc.os, "fsync", disk_full)
    with pytest.raises(OSError, match="No space left"):
        enc.encrypt_file(sealed[0], tmp_path / "parcial", recovery)
    assert not (tmp_path / "parcial").exists()


def test_size_ceiling_is_enforced_while_reading(tmp_path, sealed, recovery):
    with pytest.raises(InvalidBackupArchiveError, match="tamanho máximo"):
        enc.decrypt_file(sealed[1], tmp_path / "saida", recovery, max_bytes=CHUNK_BYTES)
    assert not (tmp_path / "saida").exists()


def test_large_file_is_processed_in_blocks(tmp_path, recovery):
    source, target, out = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    with source.open("wb") as handle:
        handle.truncate(64 * CHUNK_BYTES)
    tracemalloc.start()
    try:
        enc.encrypt_file(source, target, recovery)
        enc.decrypt_file(target, out, recovery)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert out.stat().st_size == 64 * CHUNK_BYTES
    assert peak < 8 * CHUNK_BYTES


@pytest.mark.parametrize("content", [b"", b"PK\x03\x04", MAGIC, MAGIC + b"\x00\x00\x00\x00",
                                     MAGIC + b"\xff\xff\xff\xff", MAGIC + b"\x00\x00\x00\x09{}"])
def test_file_that_is_not_an_encrypted_copy(tmp_path, recovery, content):
    _assert_refused(tmp_path, content, recovery, InvalidBackupArchiveError)


def test_header_refuses_expensive_or_ambiguous_variants(sealed):
    prelude, _blocks = _split(sealed[1])
    raw = prelude[len(MAGIC) + LENGTH_BYTES:]
    assert parse_header(raw).to_bytes() == raw
    variants = (
        raw.replace(b'"n":32768', b'"n":1073741824'),  # 1 TiB de memória
        raw.replace(b'"n":32768', b'"n":1024'),
        raw.replace(b'"r":8', b'"r":8.0'),
        raw.replace(b'"p":1', b'"p":true'),
        raw.replace(b'"version":1', b'"version":1,"version":1'),
        raw.replace(b'"chunk_bytes":1048576', b'"chunk_bytes":2147483647'),
        raw.replace(b"{", b"{ ", 1),
        raw + b"\n",
    )
    for variant in variants:
        assert variant != raw
        with pytest.raises(InvalidBackupArchiveError):
            parse_header(variant)
    with pytest.raises(InvalidBackupArchiveError, match="versão mais nova"):
        parse_header(raw.replace(b'"version":1', b'"version":2'))


@pytest.mark.parametrize("size", [0, 200, enc.MAX_SUMMARY_BYTES])
def test_summary_is_read_without_opening_the_rest(tmp_path, recovery, size):
    source, target, out = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    source.write_bytes(secrets.token_bytes(2 * CHUNK_BYTES))
    summary = secrets.token_bytes(size)
    enc.encrypt_file(source, target, recovery, summary=summary)
    enc.decrypt_file(target, out, recovery)
    assert out.read_bytes() == source.read_bytes()  # o resumo não entra no conteúdo

    prelude, blocks = _split(target)
    target.write_bytes(prelude + blocks[0] + b"".join(b"\x00" * len(b) for b in blocks[1:]))
    assert enc.read_summary(target, recovery) == summary
    target.write_bytes(prelude + b"\x00" * SEALED_BLOCK)
    with pytest.raises(BackupDecryptionError):
        enc.read_summary(target, recovery)


def test_summary_size_is_limited(tmp_path, recovery):
    (tmp_path / "a").write_bytes(b"x")
    with pytest.raises(ValidationError, match="resumo"):
        enc.encrypt_file(tmp_path / "a", tmp_path / "b", recovery, summary=b"x" * (enc.MAX_SUMMARY_BYTES + 1))
    assert not (tmp_path / "b").exists()
