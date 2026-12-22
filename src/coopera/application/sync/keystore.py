# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Porta e implementações do repositório de chaves de canal seguras (KeyStore)."""

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Protocol

from coopera.config import config
from coopera.utils.atomic_io import safe_create_temp_file
from coopera.utils.private_storage import ensure_private_dir

_KEY_REF_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_WINDOWS_RESERVED_DEVICE_NAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}
)
_DPAPI_ENTROPY = b"COOPERA-DPAPI-SYNC-KEYSTORE-V1\x00"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class KeyStoreUnavailableError(RuntimeError):
    """Erro levantado quando o backend nativo de keystore do SO não está configurado ou falha."""


class SecureChannelKeyStoreProtocol(Protocol):
    """Protocolo formal para armazenamento seguro de chaves de canal AEAD no SO."""

    def store_channel_keys(
        self,
        key_ref: str,
        tx_key: bytes,
        rx_key: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Armazena o par de chaves direcionais associado à referência opaca."""
        ...

    def load_channel_keys(self, key_ref: str) -> tuple[bytes, bytes] | None:
        """Carrega o par (tx_key, rx_key) ou retorna None se inexistente."""
        ...

    def delete_channel_keys(self, key_ref: str) -> bool:
        """Remove as chaves associadas à referência. Retorna True se existia."""
        ...

    def contains_channel_keys(self, key_ref: str) -> bool:
        """Verifica a presença das chaves seguras para a referência indicada."""
        ...


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _make_blob(data: bytes) -> tuple[_DATA_BLOB, Any]:
    if not data:
        return _DATA_BLOB(0, None), None
    buf = ctypes.create_string_buffer(data, len(data))
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi_protect(plaintext: bytes, entropy: bytes = _DPAPI_ENTROPY) -> bytes:
    if sys.platform != "win32":
        raise KeyStoreUnavailableError("Windows DPAPI indisponível fora da plataforma Windows.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wt.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wt.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_blob, _in_buf = _make_blob(plaintext)
    ent_blob, _ent_buf = _make_blob(entropy)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "COOPERA Sync Channel Key",
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        err = ctypes.get_last_error()
        raise KeyStoreUnavailableError(f"Falha ao cifrar chave via Windows DPAPI (WinError {err}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, entropy: bytes = _DPAPI_ENTROPY) -> bytes:
    if sys.platform != "win32":
        raise KeyStoreUnavailableError("Windows DPAPI indisponível fora da plataforma Windows.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wt.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wt.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_blob, _in_buf = _make_blob(ciphertext)
    ent_blob, _ent_buf = _make_blob(entropy)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        err = ctypes.get_last_error()
        raise KeyStoreUnavailableError(
            f"Falha ao decifrar chave via Windows DPAPI: blob adulterado ou conta incompatível (WinError {err})."
        )
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


class WindowsDpapiChannelKeyStore:
    """Armazenamento persistente de chaves de canal cifrado com Windows DPAPI (CryptProtectData)."""

    def __init__(self, storage_dir: Path | str):
        if sys.platform != "win32":
            raise KeyStoreUnavailableError("WindowsDpapiChannelKeyStore requer plataforma Windows.")
        self._storage_dir = Path(storage_dir).resolve()

    def _resolve_key_file(self, key_ref: str) -> Path:
        if (
            not isinstance(key_ref, str)
            or not _KEY_REF_PATTERN.fullmatch(key_ref)
            or key_ref in (".", "..")
            or ".." in key_ref
            or key_ref.split(".", 1)[0].upper() in _WINDOWS_RESERVED_DEVICE_NAMES
        ):
            raise ValueError(f"Referência de chave inválida ou insegura: {key_ref!r}")
        target = (self._storage_dir / f"{key_ref}.dpapi").resolve()
        if not target.is_relative_to(self._storage_dir):
            raise ValueError(f"Path Traversal bloqueado em key_ref: {key_ref!r}")
        return target

    def store_channel_keys(
        self,
        key_ref: str,
        tx_key: bytes,
        rx_key: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if not isinstance(tx_key, (bytes, bytearray)) or not isinstance(rx_key, (bytes, bytearray)):
            raise ValueError("tx_key e rx_key devem ser bytes.")
        if len(tx_key) == 0 or len(rx_key) == 0:
            raise ValueError("tx_key e rx_key não podem ser vazias.")

        target = self._resolve_key_file(key_ref)
        ensure_private_dir(self._storage_dir)  # S09: chaves só para o usuário atual

        payload = {
            "v": 1,
            "key_ref": key_ref,
            "tx_key_hex": bytes(tx_key).hex(),
            "rx_key_hex": bytes(rx_key).hex(),
            "metadata": metadata or {},
        }
        plaintext = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        encrypted = _dpapi_protect(plaintext)

        fd, tmp_name = safe_create_temp_file(self._storage_dir, prefix=".ks_", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(encrypted)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def load_channel_keys(self, key_ref: str) -> tuple[bytes, bytes] | None:
        target = self._resolve_key_file(key_ref)
        if not target.is_file():
            return None
        ciphertext = target.read_bytes()
        plaintext = _dpapi_unprotect(ciphertext)
        try:
            doc = json.loads(plaintext.decode("utf-8"))
            if doc.get("v") != 1 or doc.get("key_ref") != key_ref:
                raise KeyStoreUnavailableError("Envelope de chave DPAPI inconsistente com key_ref solicitado.")
            tx_key = bytes.fromhex(doc["tx_key_hex"])
            rx_key = bytes.fromhex(doc["rx_key_hex"])
            return tx_key, rx_key
        except KeyStoreUnavailableError:
            raise
        except Exception as exc:
            raise KeyStoreUnavailableError(f"Envelope de chave DPAPI inválido: {exc}") from exc

    def delete_channel_keys(self, key_ref: str) -> bool:
        target = self._resolve_key_file(key_ref)
        if not target.is_file():
            return False
        target.unlink()
        return True

    def contains_channel_keys(self, key_ref: str) -> bool:
        target = self._resolve_key_file(key_ref)
        return target.is_file()


def get_default_channel_keystore(storage_dir: Path | str | None = None) -> SecureChannelKeyStoreProtocol:
    """Retorna o backend nativo seguro do SO (Windows DPAPI) ou fail-closed em plataformas sem suporte."""
    if sys.platform == "win32":
        target_dir = Path(storage_dir) if storage_dir is not None else (config.data_dir / "keystore")
        return WindowsDpapiChannelKeyStore(target_dir)
    return UnavailableSecureChannelKeyStore()


class UnavailableSecureChannelKeyStore:
    """Implementação padrão fail-closed de produção enquanto dependência não for autorizada."""

    def store_channel_keys(
        self,
        key_ref: str,
        tx_key: bytes,
        rx_key: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        raise KeyStoreUnavailableError(
            "Concrete OS secure keystore backend not implemented — dependency authorization required."
        )

    def load_channel_keys(self, key_ref: str) -> tuple[bytes, bytes] | None:
        raise KeyStoreUnavailableError(
            "Concrete OS secure keystore backend not implemented — dependency authorization required."
        )

    def delete_channel_keys(self, key_ref: str) -> bool:
        raise KeyStoreUnavailableError(
            "Concrete OS secure keystore backend not implemented — dependency authorization required."
        )

    def contains_channel_keys(self, key_ref: str) -> bool:
        raise KeyStoreUnavailableError(
            "Concrete OS secure keystore backend not implemented — dependency authorization required."
        )


class FakeSecureChannelKeyStore:
    """Implementação em memória isolada para execução de testes automatizados."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[bytes, bytes]] = {}

    def store_channel_keys(
        self,
        key_ref: str,
        tx_key: bytes,
        rx_key: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._store[key_ref] = (tx_key, rx_key)

    def load_channel_keys(self, key_ref: str) -> tuple[bytes, bytes] | None:
        return self._store.get(key_ref)

    def delete_channel_keys(self, key_ref: str) -> bool:
        return self._store.pop(key_ref, None) is not None

    def contains_channel_keys(self, key_ref: str) -> bool:
        return key_ref in self._store

    def clear(self) -> None:
        self._store.clear()
