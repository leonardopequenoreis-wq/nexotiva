# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Verificação do manifesto assinado da instalação do controlador B0.1-R."""

from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from tests.bootstrap_context import (
    MAX_ANCHOR_BYTES,
    BootstrapValidationError,
    Win32SingleHandleReader,
    _assert_exact_keys,
    _canonical_json_bytes,
    _parse_trust_anchor,
    decode_p256_x962_public_key,
    load_and_verify_fixed_trust_anchor,
    parse_strict_json_bytes,
    verify_es256_signature,
)
from tests.provisioning_inventory import InventoryFile, measure_installation

_MANIFEST_SCHEMA = "coopera.b01r.provisioning_manifest.v1"
_MANIFEST_DOMAIN = b"COOPERA-B01R-PROVISIONING-MANIFEST-V1\x00"
_MAX_MANIFEST_BYTES = 4096


def _synthetic_public_keys() -> set[bytes]:
    return {
        decode_p256_x962_public_key(entry["public_key_p256_x962_b64url"])
        for entry in load_and_verify_fixed_trust_anchor()["keys"]
    }


def verify_provisioning_manifest(
    raw_manifest: bytes,
    *,
    provisioner_public_key: str,
    operational_anchor_bytes: bytes,
    measured_inventory_bytes: bytes,
) -> None:
    """Confere âncora e inventário contra a assinatura do provisionador.

    A chave pública vem da configuração protegida e independente do manifesto.
    O chamador deve manter protegidos os recursos medidos até o fim do uso e
    consumir os mesmos bytes da âncora conferida aqui.
    """
    label = "provisioning_manifest"
    envelope = _assert_exact_keys(
        parse_strict_json_bytes(raw_manifest, max_bytes=_MAX_MANIFEST_BYTES, label=label),
        frozenset({"payload", "signature"}),
        label=label,
    )
    payload = _assert_exact_keys(
        envelope["payload"],
        frozenset({"schema_version", "operational_anchor_sha256", "inventory_sha256"}),
        label=f"{label}.payload",
    )
    if payload["schema_version"] != _MANIFEST_SCHEMA:
        raise BootstrapValidationError("INVALID_MANIFEST", "Versão de manifesto não aprovada.")
    if decode_p256_x962_public_key(provisioner_public_key) in _synthetic_public_keys():
        raise BootstrapValidationError("INVALID_PROVISIONER_KEY", "Chave de ensaio usada pelo provisionador.")
    if not verify_es256_signature(
        signing_input=_MANIFEST_DOMAIN + _canonical_json_bytes(payload),
        signature_b64url=envelope["signature"],
        public_key_x962_b64url=provisioner_public_key,
    ):
        raise BootstrapValidationError("INVALID_MANIFEST_SIGNATURE", "Assinatura do manifesto inválida.")
    if payload["operational_anchor_sha256"] != sha256(operational_anchor_bytes).hexdigest():
        raise BootstrapValidationError("MANIFEST_ANCHOR_MISMATCH", "Âncora divergente do manifesto assinado.")
    if payload["inventory_sha256"] != sha256(measured_inventory_bytes).hexdigest():
        raise BootstrapValidationError("MANIFEST_INVENTORY_MISMATCH", "Inventário divergente do manifesto assinado.")


def load_manifest_bound_operational_anchor(
    raw_manifest: bytes,
    *,
    provisioner_public_key: str,
    operational_anchor_bytes: bytes,
    measured_inventory_bytes: bytes,
) -> dict[str, Any]:
    """Interpreta os bytes autenticados da âncora sem reabrir o arquivo."""
    verify_provisioning_manifest(
        raw_manifest,
        provisioner_public_key=provisioner_public_key,
        operational_anchor_bytes=operational_anchor_bytes,
        measured_inventory_bytes=measured_inventory_bytes,
    )
    anchor = _parse_trust_anchor(operational_anchor_bytes, expected_purpose="OPERATIONAL_CONTROLLER")
    entries = {
        decode_p256_x962_public_key(entry["public_key_p256_x962_b64url"])
        for entry in anchor["keys"]
    }
    if decode_p256_x962_public_key(provisioner_public_key) in entries:
        raise BootstrapValidationError("INVALID_TRUST_ANCHOR", "A âncora reutiliza a chave do provisionador.")
    if _synthetic_public_keys() & entries or anchor["pinned_policy"]["issuer_kind"] != "INDEPENDENT_CONTROLLER":
        raise BootstrapValidationError("INVALID_TRUST_ANCHOR", "A âncora exige autoridade independente.")
    return anchor


def read_installed_operational_anchor(
    *,
    manifest_path: Path,
    anchor_path: Path,
    provisioner_public_key: str,
    measured_inventory_bytes: bytes,
) -> dict[str, Any]:
    """Lê os caminhos da configuração confiável e valida os bytes lidos.

    A configuração instalada fornece os caminhos e a chave pública. O
    chamador fornece o inventário medido e mantém a proteção dos recursos
    durante o uso.
    """
    reader = Win32SingleHandleReader()
    manifest = reader.read_verified_bounded_file(
        str(manifest_path),
        max_bytes=_MAX_MANIFEST_BYTES,
        label="provisioning_manifest",
        purpose="ANCORA",
        lexical_error_code="INVALID_MANIFEST_PATH",
    )
    anchor = reader.read_verified_bounded_file(
        str(anchor_path),
        max_bytes=MAX_ANCHOR_BYTES,
        label="operational_trust_anchor",
        purpose="ANCORA",
        lexical_error_code="INVALID_TRUST_ANCHOR",
    )
    return load_manifest_bound_operational_anchor(
        manifest.raw_bytes,
        provisioner_public_key=provisioner_public_key,
        operational_anchor_bytes=anchor.raw_bytes,
        measured_inventory_bytes=measured_inventory_bytes,
    )


def verify_measured_installation(
    raw_manifest: bytes,
    *,
    provisioner_public_key: str,
    operational_anchor_bytes: bytes,
    files: Mapping[str, InventoryFile],
    directories: Mapping[str, tuple[Path, Path]],
) -> None:
    """Mede a instalação e compara a composição com o manifesto assinado."""
    measured = measure_installation(files, directories)
    verify_provisioning_manifest(
        raw_manifest,
        provisioner_public_key=provisioner_public_key,
        operational_anchor_bytes=operational_anchor_bytes,
        measured_inventory_bytes=measured,
    )


def read_machine_provisioner_public_key() -> str:
    """Lê a raiz instalada na visão de 64 bits de HKLM."""
    import winreg

    access = winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\COOPERA.B01R.Provisioner.v1", 0, access) as key:
            value, kind = winreg.QueryValueEx(key, "PublicKeyX962")
    except OSError as exc:
        raise BootstrapValidationError("MISSING_PROVISIONER_KEY", "Raiz da instalação indisponível.") from exc
    if kind != winreg.REG_SZ or not isinstance(value, str) or len(value) != 87:
        raise BootstrapValidationError("INVALID_PROVISIONER_KEY", "Registro da chave pública inválido.")
    decode_p256_x962_public_key(value)
    return value


def read_measured_installed_anchor(
    *,
    manifest_path: Path,
    anchor_path: Path,
    files: Mapping[str, InventoryFile],
    directories: Mapping[str, tuple[Path, Path]],
) -> dict[str, Any]:
    """Mede os recursos configurados antes de verificar a âncora instalada."""
    required = {"controller", "runtime", "anchor", "journal"}
    if not required.issubset(files) or not required.issubset(directories):
        raise BootstrapValidationError("INVALID_INVENTORY", "Recursos obrigatórios ausentes.")
    if files["anchor"].path.absolute() != anchor_path.absolute():
        raise BootstrapValidationError("INVALID_INVENTORY", "Caminho da âncora divergente.")
    for role in required:
        directory, root = directories[role]
        file_path = files[role].path.absolute()
        directory = directory.absolute()
        root = root.absolute()
        if file_path.parent != directory or (directory != root and root not in directory.parents):
            raise BootstrapValidationError("INVALID_INVENTORY", f"Cadeia inválida para {role}.")
    measured = measure_installation(files, directories)
    return read_installed_operational_anchor(
        manifest_path=manifest_path,
        anchor_path=anchor_path,
        provisioner_public_key=read_machine_provisioner_public_key(),
        measured_inventory_bytes=measured,
    )
