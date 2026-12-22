# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Prova descartável de chave ES256 sob o token do controlador."""

import ctypes
import os
import struct
from collections.abc import Callable
from contextlib import contextmanager
from ctypes import wintypes as wt
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from tests.controller_provisioning_identity import (
    ProvisioningIdentities,
    read_current_windows_identity,
    require_current_windows_key_owner,
)

_HANDLE = ctypes.c_size_t
_POINTER = ctypes.c_void_p
_PROVIDER = "Microsoft Software Key Storage Provider"
_PROBE_MESSAGE = b"COOPERA-B01R-CNG-PROBE\x00"
_PROBE_DIGEST = sha256(_PROBE_MESSAGE).digest()


def _checked(status: int, operation: str) -> None:
    if status:
        raise OSError(f"{operation}: SECURITY_STATUS=0x{status & 0xFFFFFFFF:08X}")


def probe_controller_key(
    identities: ProvisioningIdentities, *, while_key_exists: Callable[[str], None]
) -> tuple[bytes, bytes]:
    """Cria e exclui uma chave por usuário; retorna ponto público e assinatura do desafio fixo."""
    require_current_windows_key_owner(identities)
    return _probe_cng_key(while_key_exists)


def _cng_api():
    ncrypt = ctypes.WinDLL("ncrypt.dll", winmode=0x800)
    out_handle = ctypes.POINTER(_HANDLE)
    out_size = ctypes.POINTER(wt.DWORD)
    signatures = {
        "OpenStorageProvider": [out_handle, wt.LPCWSTR, wt.DWORD],
        "OpenKey": [_HANDLE, out_handle, wt.LPCWSTR, wt.DWORD, wt.DWORD],
        "CreatePersistedKey": [_HANDLE, out_handle, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, wt.DWORD],
        "SetProperty": [_HANDLE, wt.LPCWSTR, _POINTER, wt.DWORD, wt.DWORD],
        "GetProperty": [_HANDLE, wt.LPCWSTR, _POINTER, wt.DWORD, out_size, wt.DWORD],
        "FinalizeKey": [_HANDLE, wt.DWORD],
        "ExportKey": [_HANDLE, _HANDLE, wt.LPCWSTR, _POINTER, _POINTER, wt.DWORD, out_size, wt.DWORD],
        "SignHash": [_HANDLE, _POINTER, _POINTER, wt.DWORD, _POINTER, wt.DWORD, out_size, wt.DWORD],
        "DeleteKey": [_HANDLE, wt.DWORD],
        "FreeObject": [_HANDLE],
    }
    api = {}
    for name, argtypes in signatures.items():
        method = getattr(ncrypt, "NCrypt" + name)
        method.argtypes = argtypes
        method.restype = ctypes.c_int32
        api[name] = method

    return api


def probe_key_visibility(key_name: str) -> int:
    """Retorna SECURITY_STATUS de uma tentativa de abrir a chave no perfil atual."""
    api = _cng_api()
    provider = _HANDLE()
    key = _HANDLE()
    _checked(api["OpenStorageProvider"](ctypes.byref(provider), _PROVIDER, 0), "OpenStorageProvider")
    try:
        status = api["OpenKey"](provider, ctypes.byref(key), key_name, 0, 0x40)  # NCRYPT_SILENT_FLAG
        if not status:
            _checked(api["FreeObject"](key), "FreeObject")
        return status & 0xFFFFFFFF
    finally:
        _checked(api["FreeObject"](provider), "FreeObject")


def _probe_cng_key(while_key_exists: Callable[[str], None]) -> tuple[bytes, bytes]:
    with _disposable_cng_signer() as (key_name, public, sign):
        raw_signature = sign(_PROBE_MESSAGE)
        while_key_exists(key_name)
        return public, raw_signature


@contextmanager
def disposable_controller_signer(identities: ProvisioningIdentities):
    """Abre um assinador descartável somente sob a identidade do controlador."""
    require_current_windows_key_owner(identities)
    with _disposable_cng_signer() as signer:
        yield signer


def _bind_non_exportable_cng_key(api: dict[str, object], key: _HANDLE) -> tuple[bytes, Callable[[bytes], bytes]]:
    size = wt.DWORD()
    policy = wt.DWORD(0xFFFFFFFF)
    _checked(api["GetProperty"](key, "Export Policy", ctypes.byref(policy), 4, ctypes.byref(size), 0), "GetProperty")
    if size.value != 4 or policy.value != 0:
        raise PermissionError("A política persistida permite exportação.")
    status = api["ExportKey"](key, 0, "PKCS8_PRIVATEKEY", None, None, 0, ctypes.byref(size), 0)
    if status & 0xFFFFFFFF not in (0x8009000B, 0x80090010, 0x80090029):
        raise PermissionError(f"Recusa de exportação privada não comprovada: 0x{status & 0xFFFFFFFF:08X}")

    public = ctypes.create_string_buffer(72)
    _checked(api["ExportKey"](key, 0, "ECCPUBLICBLOB", None, public, len(public), ctypes.byref(size), 0), "ExportKey")
    if size.value != len(public) or struct.unpack_from("<II", public.raw) != (0x31534345, 32):
        raise ValueError("Ponto público P-256 inválido.")

    def sign(message: bytes) -> bytes:
        if not key.value:
            raise RuntimeError("A chave CNG já foi fechada.")
        digest = sha256(message).digest()
        raw_signature = ctypes.create_string_buffer(64)
        sig_size = wt.DWORD()
        _checked(
            api["SignHash"](key, None, digest, len(digest), raw_signature, 64, ctypes.byref(sig_size), 0),
            "SignHash",
        )
        if sig_size.value != len(raw_signature):
            raise ValueError("Assinatura P-256 com tamanho inválido.")
        return raw_signature.raw

    return b"\x04" + public.raw[8:], sign


@contextmanager
def persisted_cng_signer(key_name: str):
    """Abre chave P-256 CNG persistida no perfil atual, confere export_policy=0 e assina sem excluir."""
    if not isinstance(key_name, str) or not key_name.strip():
        raise ValueError("Nome de chave CNG inválido.")
    api = _cng_api()
    provider = _HANDLE()
    key = _HANDLE()
    _checked(api["OpenStorageProvider"](ctypes.byref(provider), _PROVIDER, 0), "OpenStorageProvider")
    try:
        _checked(api["OpenKey"](provider, ctypes.byref(key), key_name, 0, 0x40), "OpenKey")
        try:
            public_x962, sign = _bind_non_exportable_cng_key(api, key)
            yield public_x962, sign
        finally:
            status = api["FreeObject"](key)
            key.value = 0
            if status:
                _checked(status, "FreeObject")
    finally:
        _checked(api["FreeObject"](provider), "FreeObject")


@contextmanager
def _disposable_cng_signer():
    api = _cng_api()
    key_name = f"Coopera-B01R-Test-{uuid4()}"
    provider = _HANDLE()
    key = _HANDLE()
    _checked(api["OpenStorageProvider"](ctypes.byref(provider), _PROVIDER, 0), "OpenStorageProvider")
    try:
        _checked(
            api["CreatePersistedKey"](provider, ctypes.byref(key), "ECDSA_P256", key_name, 0, 0),
            "CreatePersistedKey",
        )
        try:
            policy = wt.DWORD(0)
            _checked(api["SetProperty"](key, "Export Policy", ctypes.byref(policy), 4, 0), "Export Policy")
            _checked(api["FinalizeKey"](key, 0), "FinalizeKey")
            public_x962, sign = _bind_non_exportable_cng_key(api, key)
            yield key_name, public_x962, sign
        finally:
            status = api["DeleteKey"](key, 0)
            if status:
                api["FreeObject"](key)
            key.value = 0
            if status:
                _checked(status, "DeleteKey")
    finally:
        _checked(api["FreeObject"](provider), "FreeObject")

def build_key_probe_command(python: Path, repo: Path, *arguments: str) -> list[str]:
    """Executa a sonda do pacote somente leitura, com ambiente Python isolado."""
    if not python.is_absolute() or not repo.is_absolute():
        raise ValueError("O runtime e o repositório da sonda exigem caminhos absolutos.")
    return [
        str(python),
        "-I",
        "-S",
        "-B",
        "-c",
        "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
        "runpy.run_module('tests.controller_provisioning_key',run_name='__main__')",
        str(repo),
        *arguments,
    ]


def _main() -> int:
    import argparse
    import json
    from base64 import urlsafe_b64encode
    from time import monotonic, sleep

    from tests.bootstrap_context import verify_es256_signature

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    owner = commands.add_parser("owner")
    owner.add_argument("--provisioner-sid", required=True)
    owner.add_argument("--controller-sid", required=True)
    owner.add_argument("--launcher-sid", required=True)
    owner.add_argument("--ready", type=Path, required=True)
    owner.add_argument("--release", type=Path, required=True)
    owner.add_argument("--report", type=Path, required=True)
    observer = commands.add_parser("observe")
    observer.add_argument("--key-name", required=True)
    observer.add_argument("--report", type=Path)
    args = parser.parse_args()

    def observe_key(name: str) -> dict[str, object]:
        sid, elevated, appcontainer, appcontainer_sid = read_current_windows_identity()
        status = probe_key_visibility(name)
        return {
            "pid": os.getpid(),
            "user_sid": sid,
            "elevated": elevated,
            "appcontainer": appcontainer,
            "appcontainer_sid": appcontainer_sid,
            "open_status": f"0x{status:08X}",
        }

    if args.command == "observe":
        observation = observe_key(args.key_name)
        if args.report is None:
            print(json.dumps(observation))
        else:
            with args.report.open("x", encoding="utf-8") as report:
                json.dump(observation, report)
        return 0 if observation["open_status"] in ("0x80090010", "0x80090016", "0x00000005") else 2

    if args.release.exists():
        raise FileExistsError("O marcador de término deve pertencer a uma sessão nova.")
    identities = ProvisioningIdentities(args.provisioner_sid, args.controller_sid, args.launcher_sid)
    key_name = ""

    def wait_for_observers(name: str) -> None:
        nonlocal key_name
        key_name = name
        observation = observe_key(name)
        if observation["open_status"] != "0x00000000":
            raise PermissionError("O controle positivo não conseguiu abrir a chave.")
        partial = args.ready.with_name(args.ready.name + ".partial")
        with partial.open("x", encoding="utf-8") as ready:
            json.dump({"key_name": name, "owner": observation}, ready)
        partial.rename(args.ready)
        deadline = monotonic() + 60
        while not args.release.exists():
            if monotonic() >= deadline:
                raise TimeoutError("As sondas de acesso não concluíram no prazo.")
            sleep(0.1)

    public, signature = probe_controller_key(identities, while_key_exists=wait_for_observers)

    def encode(value: bytes) -> str:
        return urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    public_b64url = encode(public)
    signature_b64url = encode(signature)
    if not verify_es256_signature(
        signing_input=_PROBE_MESSAGE, signature_b64url=signature_b64url, public_key_x962_b64url=public_b64url
    ):
        raise ValueError("Assinatura do desafio não confirmada.")
    if probe_key_visibility(key_name) != 0x80090016:
        raise OSError("Ausência da chave após exclusão não confirmada.")
    with args.report.open("x", encoding="utf-8") as report:
        json.dump({"public_key_x962_b64url": public_b64url, "signature_b64url": signature_b64url, "deleted": True}, report)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
