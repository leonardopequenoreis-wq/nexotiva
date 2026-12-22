# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Confirmação do diário para o bootstrap experimental com autoridade de ensaio."""

import os
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from typing import Any

from tests.bootstrap_context import (
    RFC7515_ES256_TEST_VECTOR,
    BootstrapValidationError,
    _assert_exact_keys,
    _canonical_json_bytes,
    parse_strict_json_bytes,
    sign_es256_bytes,
    verify_es256_signature,
)
from tests.launch_journal import LaunchJournal

CONSUMPTION_DOMAIN = b"COOPERA-B01R-EXPERIMENTAL-CONSUMED-V1\x00"
PROVISIONED_CONSUMPTION_DOMAIN = b"COOPERA-B01R-PROVISIONED-CONSUMED-V1\x00"
MAX_RECEIPT_BYTES = 4096


def publish_experimental_consumption(context_path: Path, context: bytes, receipt: bytes) -> None:
    """Publica em diretório protegido pelo provisionador, antes de retomar o filho."""
    if not isinstance(context, bytes) or not context:
        raise ValueError("Contexto de lançamento inválido.")
    if not isinstance(receipt, bytes) or not 0 < len(receipt) <= MAX_RECEIPT_BYTES:
        raise ValueError("Confirmação de consumo inválida.")
    try:
        context_path.lstat()
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError("O contexto de lançamento já existe.")
    receipt_path = context_path.with_name(context_path.name + ".consumed.json")
    for path, contents in ((receipt_path, receipt), (context_path, context)):
        with path.open("xb") as output:
            if output.write(contents) != len(contents):
                raise OSError("Publicação experimental incompleta.")
            output.flush()
            os.fsync(output.fileno())


def _binding(context_bytes: bytes, launch_id: str, pid: int, creation_time: int, *, provisioned=False) -> dict[str, Any]:
    digest = sha256(context_bytes).hexdigest()
    LaunchJournal._check_id(launch_id)
    LaunchJournal._check_binding(digest, pid, creation_time)
    return {
        'schema_version': ('coopera.b01r.provisioned_consumption.v1' if provisioned
                           else 'coopera.b01r.experimental_consumption.v1'),
        'state': 'consumed',
        'launch_id': launch_id,
        'context_sha256': digest,
        'pid': pid,
        'creation_time': creation_time,
    }


def issue_experimental_consumption_receipt(
    journal: LaunchJournal, context_bytes: bytes, *, launch_id: str, pid: int, creation_time: int,
) -> bytes:
    """Assina apenas registros cujo consumo já foi confirmado no diário SQLite."""
    payload = _binding(context_bytes, launch_id, pid, creation_time)
    if not journal.confirmed(launch_id, payload['context_sha256'], pid, creation_time):
        raise BootstrapValidationError('CONSUMPTION_NOT_CONFIRMED', 'Consumo durável ausente ou divergente.')
    key = RFC7515_ES256_TEST_VECTOR
    signature = sign_es256_bytes(
        signing_input=CONSUMPTION_DOMAIN + _canonical_json_bytes(payload),
        x_b64url=key['x_b64url'], y_b64url=key['y_b64url'], d_b64url=key['d_b64url'],
    )
    return _canonical_json_bytes({'payload': payload, 'key_id': key['key_id'], 'signature': signature})


def verify_experimental_consumption_receipt(
    raw_receipt: bytes, *, context_bytes: bytes, launch_id: str, pid: int, creation_time: int,
    anchor: dict[str, Any], context_key_id: str,
) -> None:
    """Confere a confirmação contra a chave do contexto já validado pelo bootstrap."""
    _verify_consumption_receipt(raw_receipt, context_bytes=context_bytes, launch_id=launch_id, pid=pid,
                                creation_time=creation_time, anchor=anchor, context_key_id=context_key_id)


def issue_provisioned_consumption_receipt(
    journal: LaunchJournal, context_bytes: bytes, *, launch_id: str, pid: int, creation_time: int,
    key_id: str, sign,
) -> bytes:
    """Usa o assinador provisionado somente após conferir o consumo da instância."""
    if not isinstance(key_id, str) or not key_id or len(key_id) > 128 or key_id == RFC7515_ES256_TEST_VECTOR['key_id']:
        raise BootstrapValidationError('INVALID_CONSUMPTION_KEY', 'Chave provisionada inválida.')
    payload = _binding(context_bytes, launch_id, pid, creation_time, provisioned=True)
    if not journal.confirmed(launch_id, payload['context_sha256'], pid, creation_time):
        raise BootstrapValidationError('CONSUMPTION_NOT_CONFIRMED', 'Consumo durável ausente ou divergente.')
    signature = sign(PROVISIONED_CONSUMPTION_DOMAIN + _canonical_json_bytes(payload))
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise BootstrapValidationError('INVALID_CONSUMPTION_SIGNATURE', 'O assinador retornou dados inválidos.')
    encoded = urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return _canonical_json_bytes({'payload': payload, 'key_id': key_id, 'signature': encoded})


def verify_provisioned_consumption_receipt(
    raw_receipt: bytes, *, context_bytes: bytes, launch_id: str, pid: int, creation_time: int,
    anchor: dict[str, Any], context_key_id: str,
) -> None:
    """Exige âncora operacional autenticada pelo chamador e domínio provisionado."""
    if anchor.get("purpose") != "OPERATIONAL_CONTROLLER" or context_key_id == RFC7515_ES256_TEST_VECTOR['key_id']:
        raise BootstrapValidationError('INVALID_CONSUMPTION_KEY', 'Âncora ou chave fora do domínio provisionado.')
    _verify_consumption_receipt(raw_receipt, context_bytes=context_bytes, launch_id=launch_id, pid=pid,
                                creation_time=creation_time, anchor=anchor, context_key_id=context_key_id,
                                provisioned=True)


def _verify_consumption_receipt(
    raw_receipt, *, context_bytes, launch_id, pid, creation_time, anchor, context_key_id, provisioned=False,
):
    envelope = _assert_exact_keys(
        parse_strict_json_bytes(raw_receipt, max_bytes=MAX_RECEIPT_BYTES, label='consumption_receipt'),
        frozenset({'payload', 'key_id', 'signature'}), label='consumption_receipt',
    )
    expected = _binding(context_bytes, launch_id, pid, creation_time, provisioned=provisioned)
    payload = _assert_exact_keys(envelope['payload'], frozenset(expected), label='consumption_receipt.payload')
    if (type(payload['pid']) is not int or type(payload['creation_time']) is not int
            or payload != expected or envelope['key_id'] != context_key_id):
        raise BootstrapValidationError('CONSUMPTION_BINDING_MISMATCH', 'Confirmação de outro contexto ou processo.')
    keys = {key['key_id']: key for key in anchor['keys']}
    key = keys.get(context_key_id)
    if (key is None or key['status'] != 'ACTIVE' or key['key_epoch'] < anchor['min_key_epoch']
            or context_key_id in anchor['revoked_key_ids']):
        raise BootstrapValidationError('INVALID_CONSUMPTION_KEY', 'Chave de confirmação não aprovada.')
    if not verify_es256_signature(
        signing_input=(PROVISIONED_CONSUMPTION_DOMAIN if provisioned else CONSUMPTION_DOMAIN)
        + _canonical_json_bytes(payload),
        signature_b64url=envelope['signature'],
        public_key_x962_b64url=key['public_key_p256_x962_b64url'],
    ):
        raise BootstrapValidationError('INVALID_CONSUMPTION_SIGNATURE', 'Assinatura da confirmação inválida.')
