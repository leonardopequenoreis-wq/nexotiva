# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 159: S02 — conteúdo dos pacotes de intercâmbio criptografado (AES-256-GCM).

Decisão do responsável pelo produto em 12/12/2026 ("Criptografar"): o conteúdo de todo pacote
``.coopera-data`` (lotes, confirmações, recuperação) e do pacote de adesão ``.coopera-join`` vai
criptografado com chave derivada da chave do canal (ou do código de adesão). O manifesto segue
legível, autenticado pelo HMAC e amarrado à criptografia como dado associado. Pacote no formato
antigo, sem criptografia, é recusado com mensagem clara e sem gravar nada.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
import uuid
import zipfile
from pathlib import Path

import pytest

from coopera.application.sync import payload_crypto
from coopera.application.sync.activation_service import SyncActivationService
from coopera.application.sync.batch_export_service import SyncBatchExportService
from coopera.application.sync.keystore import FakeSecureChannelKeyStore
from coopera.application.sync.spoke_join import (
    SpokeJoinImporter,
    _package_hmac,
    derive_join_keys,
    read_join_package,
)
from coopera.domain.exceptions import SyncCausalError, ValidationError
from coopera.domain.value_objects import SyncOperation
from coopera.infrastructure.repositories.sync_repo import SyncEventRepository
from coopera.infrastructure.sync.package_transport import SyncPackageTransport
from tests.integration import test_spoke_join as _join
from tests.integration.test_sync_transport_and_recovery import _setup_paired_channel

join = _join.join

CPF = "52998224725"
NAME = "Dona Socorro Sintética"
A_TO_B, B_TO_A = b"K" * 32, b"M" * 32


@pytest.fixture
def channel(db_session):
    local = str(uuid.uuid4())
    generation = SyncActivationService(db_session).execute_initial_hub_activation(local_device_id=local)
    sender, receiver = FakeSecureChannelKeyStore(), FakeSecureChannelKeyStore()
    pairing = _setup_paired_channel(db_session, generation, "par-cifra", sender, tx_key=A_TO_B, rx_key=B_TO_A)
    receiver.store_channel_keys(pairing.channel_key_ref, tx_key=B_TO_A, rx_key=A_TO_B)
    member_id = str(uuid.uuid4())
    SyncEventRepository(db_session).record_event(
        entity_type="Member", entity_id=member_id, operation=SyncOperation.CREATE, base_version=0,
        new_version=1, raw_payload={"id": member_id, "name": NAME, "cpf": CPF, "phone": "91988887777",
                                    "is_active": True},
        source_device_id=local, sync_generation_id=generation,
    )
    db_session.commit()
    batch = SyncBatchExportService(db_session).export_batch_for_peer(
        peer_id="par-cifra", origin_device_id=local, sender_device_id=local,
    )
    return {
        "batch": batch,
        "send": SyncPackageTransport(db_session, sender),
        "receive": SyncPackageTransport(db_session, receiver),
    }


def _members_of(path: Path) -> tuple[dict, bytes]:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        manifest = json.loads(zf.read("manifest.json"))
        payload = zf.read(next(n for n in names if n != "manifest.json"))
    return manifest, payload


def _write(path: Path, manifest: dict, payload_name: str, payload: bytes) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr(payload_name, payload)


# --- Pacotes de sincronização ---------------------------------------------------------------


def test_batch_package_hides_personal_data_and_still_roundtrips(channel, tmp_path):
    package = channel["send"].export_batch_package(
        batch=channel["batch"], peer_id="par-cifra", output_path=tmp_path / "lote.coopera-data",
    )
    manifest, payload = _members_of(package)
    raw = package.read_bytes()
    for secret in (CPF, NAME, "91988887777", "Socorro"):
        assert secret.encode() not in payload and secret.encode() not in raw
    assert manifest["format_version"] == 3
    assert manifest["payload_encryption"]["cipher"] == "AES-256-GCM"
    assert len(bytes.fromhex(manifest["payload_encryption"]["nonce_hex"])) == 12
    assert manifest["payload_sha256"] == hashlib.sha256(payload).hexdigest()
    assert channel["receive"].import_batch_package(package_path=package, peer_id="par-cifra") == channel["batch"]


def test_each_package_uses_a_fresh_nonce(channel, tmp_path):
    first = channel["send"].export_batch_package(
        batch=channel["batch"], peer_id="par-cifra", output_path=tmp_path / "um.coopera-data")
    second = channel["send"].export_batch_package(
        batch=channel["batch"], peer_id="par-cifra", output_path=tmp_path / "dois.coopera-data")
    (m1, p1), (m2, p2) = _members_of(first), _members_of(second)
    assert m1["payload_encryption"]["nonce_hex"] != m2["payload_encryption"]["nonce_hex"]
    assert p1 != p2


def test_manifest_is_bound_to_the_ciphertext(channel, tmp_path):
    """Mesmo com o HMAC refeito, mudar o manifesto quebra a decifração (dado associado)."""
    package = channel["send"].export_batch_package(
        batch=channel["batch"], peer_id="par-cifra", output_path=tmp_path / "lote.coopera-data")
    manifest, payload = _members_of(package)
    core = {k: v for k, v in manifest.items() if k != "hmac_sha256"}
    core["created_at_utc"] = "2020-01-01T00:00:00.000000Z"
    forged = tmp_path / "forjado.coopera-data"
    _write(forged, {**core, "hmac_sha256": SyncPackageTransport._compute_hmac(A_TO_B, core, payload)},
           "batch.json", payload)
    with pytest.raises(SyncCausalError, match="decifr"):
        channel["receive"].import_batch_package(package_path=forged, peer_id="par-cifra")


def test_old_plaintext_package_is_refused_with_clear_message(channel, tmp_path):
    package = channel["send"].export_batch_package(
        batch=channel["batch"], peer_id="par-cifra", output_path=tmp_path / "lote.coopera-data")
    manifest, _ = _members_of(package)
    plaintext = channel["batch"].canonical_bytes()
    core = {k: v for k, v in manifest.items() if k not in ("hmac_sha256", "payload_encryption")}
    core["format_version"] = 1
    core["payload_sha256"] = hashlib.sha256(plaintext).hexdigest()
    legacy = tmp_path / "antigo.coopera-data"
    _write(legacy, {**core, "hmac_sha256": SyncPackageTransport._compute_hmac(A_TO_B, core, plaintext)},
           "batch.json", plaintext)
    with pytest.raises(ValidationError, match="formato antigo"):
        channel["receive"].import_batch_package(package_path=legacy, peer_id="par-cifra")


@pytest.mark.parametrize("header", [
    None,
    {"cipher": "AES-128-CBC", "nonce_hex": "00" * 12},
    {"cipher": "AES-256-GCM", "nonce_hex": "00" * 8},
    {"cipher": "AES-256-GCM", "nonce_hex": "zz"},
    {"cipher": "AES-256-GCM", "nonce_hex": "00" * 12, "extra": 1},
    "AES-256-GCM",
])
def test_unsupported_encryption_header_is_a_validation_error(header):
    manifest = {"format_version": 3, "payload_sha256": "x"}
    if header is not None:
        manifest["payload_encryption"] = header
    with pytest.raises(ValidationError):
        payload_crypto.open_payload(A_TO_B, manifest, b"\x00" * 32)


def test_payload_key_is_separate_from_the_mac_key():
    derived = payload_crypto.derive_payload_key(A_TO_B)
    assert len(derived) == 32 and derived != A_TO_B
    assert derived != payload_crypto.derive_payload_key(B_TO_A)


def test_cryptography_is_a_declared_dependency():
    root = Path(__file__).resolve().parents[2]
    deps = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    assert any(dep.replace(" ", "").startswith("cryptography>=") for dep in deps)


def test_release_license_notice_covers_cryptography(tmp_path):
    import importlib.util

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("gen_tp_inc159", root / "scripts" / "generate_third_party_licenses.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = module.generate_third_party_licenses(tmp_path / "THIRD_PARTY.txt").read_text(encoding="utf-8")
    assert "  - cryptography " in text and "Apache-2.0 OR BSD-3-Clause" in text
    assert "  - cffi " in text and "  - pycparser " in text


# --- Pacote de adesão -----------------------------------------------------------------------


def test_join_package_hides_members_and_still_joins(join, tmp_path, monkeypatch):
    st = join
    issued = _join._issue(st, tmp_path)
    manifest, payload = read_join_package(issued.package_path)
    raw = Path(issued.package_path).read_bytes()
    for secret in ("Cooperada sintética A", "Cooperada sintética B"):
        assert secret.encode() not in payload and secret.encode() not in raw
    assert manifest["format_version"] == 2
    assert manifest["payload_encryption"]["cipher"] == "AES-256-GCM"
    keys, plaintext = SpokeJoinImporter.open_package(manifest, payload, issued.join_code, _join.NEW)
    assert keys == SpokeJoinImporter.authenticate(manifest, payload, issued.join_code, _join.NEW)
    assert len(json.loads(plaintext)["entities"]) == 2 + 12  # Inc 218: + categorias financeiras padrão
    accepted = _join._accept(st, monkeypatch, issued)
    assert accepted.entities_count == 2 + 12
    assert _join._members(st["n_session"]) == ["Cooperada sintética A", "Cooperada sintética B"]


def test_old_plaintext_join_package_is_refused(join, tmp_path, monkeypatch):
    st = join
    issued = _join._issue(st, tmp_path)
    manifest, payload = read_join_package(issued.package_path)
    keys = derive_join_keys(issued.join_code, bytes.fromhex(manifest["kdf"]["salt_hex"]),
                            manifest["hub_device_id"], manifest["spoke_device_id"])
    _keys, plaintext = SpokeJoinImporter.open_package(manifest, payload, issued.join_code, _join.NEW)
    core = {k: v for k, v in manifest.items() if k not in ("hmac_sha256", "payload_encryption")}
    core["format_version"] = 1
    core["payload_sha256"] = hashlib.sha256(plaintext).hexdigest()
    _write(Path(issued.package_path), {**core, "hmac_sha256": _package_hmac(keys.package_key, core, plaintext)},
           "join.json", plaintext)
    with pytest.raises(ValidationError, match="formato antigo"):
        _join._accept(st, monkeypatch, issued)
    _join._untouched(st)
