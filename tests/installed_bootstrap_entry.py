# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Entrada confiável stdlib-only do filho AppContainer e verificador pré-import B0.1-R (C7).

Verifica HKLM, valida decodificação base64url canônica e compara os 65 bytes da chave
pública contra todas as chaves sintéticas proibidas, mede ao vivo os artefatos reais da
instalação (incluindo fechamento recursivo de `py/`, `repo/tests/` e `deps/`), valida a
assinatura ES256 do manifesto via CNG nativo (`bcrypt.dll`), verifica proteção somente-leitura
nas DACLs/SDDLs e carrega os módulos iniciais diretamente dos bytes autenticados em memória
(sem reabrir do disco) ANTES de importar qualquer módulo do pacote.
"""

from __future__ import annotations

import base64
import builtins
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import msvcrt
import os
import re
import stat
import struct
import sys
import types
import winreg
from pathlib import Path
from typing import Any

_MANIFEST_SCHEMA = "coopera.b01r.provisioning_manifest.v1"
_MANIFEST_DOMAIN = b"COOPERA-B01R-PROVISIONING-MANIFEST-V1\x00"
_CHILD_INSTALL_CONFIG_SCHEMA = "coopera.b01r.child_install_config.v1"
_CONTROLLER_INSTALL_CONFIG_SCHEMA = "coopera.b01r.controller_install_config.v1"
_SITE_PACKAGES_INVENTORY_SCHEMA = "coopera.b01r.site_packages_inventory.v1"
_RUNTIME_TREE_INVENTORY_SCHEMA = "coopera.b01r.runtime_tree_inventory.v1"
_REPO_TESTS_TREE_INVENTORY_SCHEMA = "coopera.b01r.repo_tests_tree_inventory.v1"
_MAX_MANIFEST_BYTES = 4096
_MAX_CONFIG_BYTES = 65536
_B64U_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_FORBIDDEN_SYNTHETIC_X962_BYTES: frozenset[bytes] = frozenset(
    {
        base64.urlsafe_b64decode(
            "BH_Nzidw9sRdQYPL7m_bS3tYBzM1e-nvE7rPbjx70VRFx_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0="
        ),
    }
)
_DEFAULT_ALLOWED_WRITE_TRUSTEES = frozenset({"SY", "S-1-5-18", "BA", "S-1-5-32-544"})
_TRUSTED_INSTALLER_SID = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_READ_ONLY_RIGHT_TOKENS = frozenset({"GR", "GX", "FR", "FX", "RC"})
# GENERIC_READ|GENERIC_EXECUTE|SYNCHRONIZE|READ_CONTROL|FILE_READ_DATA|FILE_READ_EA|FILE_EXECUTE|FILE_READ_ATTRIBUTES
_READ_ONLY_ACCESS_MASK = 0xA01200A9
_SID_RE = re.compile(r"^S-1-5-21-\d+(?:-\d+)+$")
_BCRYPT_ECDSA_PUBLIC_P256_MAGIC = 0x31534345
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_FILE_TYPE_DISK = 1
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class PreloadVerificationError(RuntimeError):
    """Falha fechada antes do carregamento de qualquer módulo do pacote."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wt.DWORD),
        ("ftCreationTime", wt.FILETIME),
        ("ftLastAccessTime", wt.FILETIME),
        ("ftLastWriteTime", wt.FILETIME),
        ("dwVolumeSerialNumber", wt.DWORD),
        ("nFileSizeHigh", wt.DWORD),
        ("nFileSizeLow", wt.DWORD),
        ("nNumberOfLinks", wt.DWORD),
        ("nFileIndexHigh", wt.DWORD),
        ("nFileIndexLow", wt.DWORD),
    ]


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _decode_b64u(text: str, *, expected_len: int, code: str) -> bytes:
    """Decodifica base64url exigindo alfabeto estrito e representação canônica sem padding."""
    if not isinstance(text, str) or not text or "=" in text or _B64U_RE.fullmatch(text) is None:
        raise PreloadVerificationError(code, "Base64url não canônico ou com caracteres inválidos.")
    padded = text + ("=" * ((4 - len(text) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:
        raise PreloadVerificationError(code, "Falha ao decodificar base64url.") from exc
    if len(raw) != expected_len:
        raise PreloadVerificationError(code, f"Tamanho inválido: esperado {expected_len}, obtido {len(raw)}.")
    canonical = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    if canonical != text:
        raise PreloadVerificationError(code, "Codificação base64url não canônica.")
    return raw


def _assert_sddl_write_allowlist(
    sddl: str,
    *,
    allowed_write_trustees: frozenset[str] = _DEFAULT_ALLOWED_WRITE_TRUSTEES,
    label: str,
) -> None:
    """Valida em modelo allowlist que apenas trustees aprovados são proprietários ou têm escrita/controle na DACL."""
    if not isinstance(sddl, str) or not sddl:
        raise PreloadVerificationError("INSECURE_PACKAGE_ACL", f"SDDL vazio em '{label}'.")
    owner_match = re.search(r"O:([^:()]+?)(?=G:|D:|S:|$)", sddl)
    if owner_match is None:
        raise PreloadVerificationError("INSECURE_PACKAGE_ACL", f"SDDL sem proprietário (O:) em '{label}'.")
    owner = owner_match.group(1).strip()
    if owner not in allowed_write_trustees:
        raise PreloadVerificationError(
            "INSECURE_PACKAGE_ACL",
            f"Proprietário '{owner}' fora da allowlist aprovada em '{label}'.",
        )
    dacl_idx = sddl.find("D:")
    if dacl_idx < 0:
        raise PreloadVerificationError("INSECURE_PACKAGE_ACL", f"SDDL sem DACL em '{label}'.")
    dacl_part = sddl[dacl_idx + 2 :]
    sacl_idx = dacl_part.find("S:")
    if sacl_idx >= 0:
        dacl_part = dacl_part[:sacl_idx]
    aces = re.findall(r"\(([^()]+)\)", dacl_part)
    if not aces:
        raise PreloadVerificationError("INSECURE_PACKAGE_ACL", f"DACL vazia/nula em '{label}'.")
    for ace in aces:
        parts = ace.split(";")
        if len(parts) < 6:
            raise PreloadVerificationError("INSECURE_PACKAGE_ACL", f"ACE malformada em '{label}': '{ace}'.")
        ace_type, _flags, rights, _obj, _inh, trustee = parts[:6]
        if ace_type == "D":
            continue
        if ace_type != "A":
            raise PreloadVerificationError(
                "INSECURE_PACKAGE_ACL",
                f"Tipo de ACE não aprovado ('{ace_type}') em '{label}'.",
            )
        if trustee in allowed_write_trustees:
            continue
        if rights.startswith("0x"):
            try:
                mask = int(rights, 16)
            except ValueError as exc:
                raise PreloadVerificationError(
                    "INSECURE_PACKAGE_ACL", f"Máscara de direitos inválida '{rights}' em '{label}'."
                ) from exc
            if (mask & ~_READ_ONLY_ACCESS_MASK) != 0:
                raise PreloadVerificationError(
                    "INSECURE_PACKAGE_ACL",
                    f"Trustee '{trustee}' fora da allowlist possui direitos além de leitura (0x{mask:08X}) em '{label}'.",
                )
        else:
            if not rights or len(rights) % 2 != 0:
                raise PreloadVerificationError(
                    "INSECURE_PACKAGE_ACL", f"Direitos SDDL inválidos ('{rights}') em '{label}'."
                )
            tokens = {rights[i : i + 2] for i in range(0, len(rights), 2)}
            non_ro = tokens - _READ_ONLY_RIGHT_TOKENS
            if non_ro:
                raise PreloadVerificationError(
                    "INSECURE_PACKAGE_ACL",
                    f"Trustee '{trustee}' fora da allowlist possui direitos não somente-leitura ({sorted(non_ro)}) em '{label}'.",
                )


def _assert_sddl_read_only_for_untrusted(sddl: str, *, label: str) -> None:
    """Compatibilidade: delega para a validação allowlist estrita."""
    _assert_sddl_write_allowlist(sddl, allowed_write_trustees=_DEFAULT_ALLOWED_WRITE_TRUSTEES, label=label)


def _read_machine_provisioner_sid_hklm() -> str | None:
    """Lê ProvisionerSid opcional de HKLM (somente gravável por admin/SYSTEM)."""
    access = winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\COOPERA.B01R.Provisioner.v1", 0, access) as key:
            value, kind = winreg.QueryValueEx(key, "ProvisionerSid")
    except OSError:
        return None
    if kind != winreg.REG_SZ or not isinstance(value, str) or _SID_RE.fullmatch(value) is None:
        raise PreloadVerificationError("INVALID_PROVISIONER_KEY", "ProvisionerSid em HKLM inválido.")
    return value


def _read_machine_provisioner_key_hklm() -> str:
    access = winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\COOPERA.B01R.Provisioner.v1", 0, access) as key:
            value, kind = winreg.QueryValueEx(key, "PublicKeyX962")
    except OSError as exc:
        raise PreloadVerificationError("MISSING_PROVISIONER_KEY", "Raiz HKLM indisponível.") from exc
    if kind != winreg.REG_SZ or not isinstance(value, str) or len(value) != 87:
        raise PreloadVerificationError("INVALID_PROVISIONER_KEY", "Registro HKLM inválido.")
    return value


def _verify_es256_bcrypt(*, signing_input: bytes, signature_b64u: str, public_key_x962_bytes: bytes) -> bool:
    if len(public_key_x962_bytes) != 65 or public_key_x962_bytes[0] != 0x04:
        raise PreloadVerificationError("INVALID_PROVISIONER_KEY", "Ponto P-256 não comprimido esperado.")
    sig_raw = _decode_b64u(signature_b64u, expected_len=64, code="INVALID_MANIFEST_SIGNATURE")
    digest = hashlib.sha256(signing_input).digest()
    blob = (
        struct.pack("<II", _BCRYPT_ECDSA_PUBLIC_P256_MAGIC, 32)
        + public_key_x962_bytes[1:33]
        + public_key_x962_bytes[33:65]
    )

    bcrypt = ctypes.WinDLL("bcrypt.dll")
    bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(ctypes.c_void_p), wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ]
    bcrypt.BCryptOpenAlgorithmProvider.restype = ctypes.c_long
    bcrypt.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, wt.DWORD]
    bcrypt.BCryptCloseAlgorithmProvider.restype = ctypes.c_long
    bcrypt.BCryptImportKeyPair.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wt.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wt.DWORD, wt.DWORD,
    ]
    bcrypt.BCryptImportKeyPair.restype = ctypes.c_long
    bcrypt.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
    bcrypt.BCryptDestroyKey.restype = ctypes.c_long
    bcrypt.BCryptVerifySignature.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
        ctypes.c_void_p, wt.DWORD, wt.DWORD,
    ]
    bcrypt.BCryptVerifySignature.restype = ctypes.c_long

    alg_h = ctypes.c_void_p()
    if int(bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(alg_h), "ECDSA_P256", None, 0)) != 0:
        raise PreloadVerificationError("CNG_ERROR", "BCryptOpenAlgorithmProvider(ECDSA_P256) falhou.")
    key_h = ctypes.c_void_p()
    try:
        blob_buf = ctypes.create_string_buffer(blob, len(blob))
        if int(bcrypt.BCryptImportKeyPair(alg_h, None, "ECCPUBLICBLOB", ctypes.byref(key_h), blob_buf, len(blob), 0)) != 0:
            return False
        hash_buf = ctypes.create_string_buffer(digest, len(digest))
        sig_buf = ctypes.create_string_buffer(sig_raw, len(sig_raw))
        st = int(bcrypt.BCryptVerifySignature(key_h, None, hash_buf, len(digest), sig_buf, len(sig_raw), 0))
        return st == 0
    finally:
        if key_h:
            bcrypt.BCryptDestroyKey(key_h)
        bcrypt.BCryptCloseAlgorithmProvider(alg_h, 0)


def _win32_k32_adv() -> tuple[Any, Any]:
    k32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    adv = ctypes.WinDLL("advapi32.dll", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE,
    ]
    k32.CreateFileW.restype = wt.HANDLE
    k32.GetFileType.argtypes = [wt.HANDLE]
    k32.GetFileType.restype = wt.DWORD
    k32.GetFileInformationByHandle.argtypes = [wt.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    k32.GetFileInformationByHandle.restype = wt.BOOL
    k32.GetFinalPathNameByHandleW.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
    k32.GetFinalPathNameByHandleW.restype = wt.DWORD
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p
    ptr = ctypes.POINTER(ctypes.c_void_p)
    adv.GetSecurityInfo.argtypes = [wt.HANDLE, ctypes.c_int, wt.DWORD, ptr, ptr, ptr, ptr, ptr]
    adv.GetSecurityInfo.restype = wt.DWORD
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR), ctypes.POINTER(wt.DWORD),
    ]
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wt.BOOL
    return k32, adv


def _read_owner_dacl_sddl(k32: Any, adv: Any, handle: wt.HANDLE) -> str:
    flags = 0x00000001 | 0x00000004
    owner, dacl, desc = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    sddl = wt.LPWSTR()
    try:
        st = adv.GetSecurityInfo(handle, 1, flags, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(desc))
        if st or not owner or not dacl or not desc:
            raise PreloadVerificationError("HANDLE_SECURITY_UNAVAILABLE", f"GetSecurityInfo falhou (WinError {st}).")
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(desc, 1, flags, ctypes.byref(sddl), None) or not sddl.value:
            raise PreloadVerificationError("HANDLE_SECURITY_UNAVAILABLE", "Conversão SDDL falhou.")
        return str(sddl.value)
    finally:
        if sddl:
            k32.LocalFree(ctypes.cast(sddl, ctypes.c_void_p))
        if desc:
            k32.LocalFree(desc)


def _final_path_by_handle(k32: Any, handle: wt.HANDLE, expected_canonical: str, label: str) -> str:
    buf = ctypes.create_unicode_buffer(1024)
    n = int(k32.GetFinalPathNameByHandleW(handle, buf, 1024, 0))
    if n >= 1024:
        buf = ctypes.create_unicode_buffer(n + 1)
        n = int(k32.GetFinalPathNameByHandleW(handle, buf, n + 1, 0))
    if n <= 0:
        raise PreloadVerificationError("HANDLE_FINAL_PATH_FAILED", f"GetFinalPathNameByHandleW falhou para '{label}'.")
    raw = buf.value[:n]
    if not raw.startswith("\\\\?\\") or raw.upper().startswith("\\\\?\\UNC\\"):
        raise PreloadVerificationError("TOCTOU_REPLACEMENT_DETECTED", f"Prefixo inválido para '{label}'.")
    final_path = raw[4:]
    if final_path.lower() != expected_canonical.lower():
        raise PreloadVerificationError("TOCTOU_REPLACEMENT_DETECTED", f"Caminho final diverge para '{label}'.")
    return final_path


def _check_chain_no_reparse(path: Path, *, stop_at: Path | None = None) -> None:
    cur = Path(os.path.abspath(path))
    stop_abs = Path(os.path.abspath(stop_at)) if stop_at is not None else None
    while True:
        st = cur.lstat()
        if stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT):
            raise PreloadVerificationError("REPARSE_POINT_DETECTED", f"Reparse detectado em '{cur}'.")
        if stop_abs is not None and str(cur).lower() == str(stop_abs).lower():
            break
        if cur.parent == cur:
            break
        cur = cur.parent


def _read_single_handle_file(
    k32: Any,
    adv: Any,
    path: Path,
    *,
    max_bytes: int,
    label: str,
    stop_at: Path | None = None,
    metadata_only: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    canonical = os.path.abspath(path)
    parent = Path(canonical).parent
    _check_chain_no_reparse(parent, stop_at=parent if stop_at is None else stop_at)
    pre_st = os.lstat(canonical)
    if stat.S_ISLNK(pre_st.st_mode) or bool(getattr(pre_st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT):
        raise PreloadVerificationError("REPARSE_POINT_DETECTED", f"Reparse em '{label}'.")
    if not stat.S_ISREG(pre_st.st_mode):
        raise PreloadVerificationError("NOT_A_FILE", f"Não regular: '{label}'.")

    handle = k32.CreateFileW(
        canonical, _GENERIC_READ, _FILE_SHARE_READ, None, _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if not handle or handle == _INVALID_HANDLE_VALUE:
        raise PreloadVerificationError("OPEN_HANDLE_FAILED", f"Falha ao abrir '{label}' (WinError={ctypes.get_last_error()}).")
    fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
    try:
        os_handle = wt.HANDLE(msvcrt.get_osfhandle(fd))
        if int(k32.GetFileType(os_handle)) != _FILE_TYPE_DISK:
            raise PreloadVerificationError("NOT_A_FILE", f"Handle não aponta para disco em '{label}'.")
        bhfi = _BY_HANDLE_FILE_INFORMATION()
        if not k32.GetFileInformationByHandle(os_handle, ctypes.byref(bhfi)):
            raise PreloadVerificationError("HANDLE_INSPECTION_FAILED", f"Falha ao inspecionar '{label}'.")
        if int(bhfi.dwFileAttributes) & (_FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_DIRECTORY):
            raise PreloadVerificationError("REPARSE_POINT_DETECTED", f"Atributos inválidos em '{label}'.")
        fst_pre = os.fstat(fd)
        dev, ino = int(fst_pre.st_dev), int(fst_pre.st_ino)
        if (int(pre_st.st_dev), int(pre_st.st_ino)) != (dev, ino) or not ino:
            raise PreloadVerificationError("TOCTOU_REPLACEMENT_DETECTED", f"Substituição pré-leitura em '{label}'.")
        final_path = _final_path_by_handle(k32, os_handle, canonical, label)

        raw = b""
        if not metadata_only:
            chunks: list[bytes] = []
            consumed = 0
            while consumed < max_bytes + 1:
                chunk = os.read(fd, (max_bytes + 1) - consumed)
                if not chunk:
                    break
                chunks.append(chunk)
                consumed += len(chunk)
                if consumed > max_bytes:
                    raise PreloadVerificationError("JSON_SIZE_EXCEEDED", f"'{label}' excede {max_bytes} bytes.")
            raw = b"".join(chunks)

        fst_post = os.fstat(fd)
        post_st = os.lstat(canonical)
        if (int(fst_post.st_dev), int(fst_post.st_ino)) != (dev, ino) or (int(post_st.st_dev), int(post_st.st_ino)) != (dev, ino):
            raise PreloadVerificationError("TOCTOU_REPLACEMENT_DETECTED", f"Mutação pós-leitura em '{label}'.")
        sddl = _read_owner_dacl_sddl(k32, adv, os_handle)
        meta: dict[str, Any] = {
            "path": final_path,
            "volume_serial": dev,
            "file_id": ino,
            "owner_and_dacl_sddl": sddl,
        }
        if not metadata_only:
            meta["sha256"] = hashlib.sha256(raw).hexdigest()
        return raw, meta
    finally:
        os.close(fd)


def _measure_dir_chain(k32: Any, adv: Any, path: Path, *, stop_at: Path) -> dict[str, Any]:
    target = Path(os.path.abspath(path))
    root = Path(os.path.abspath(stop_at))
    if target != root and root not in target.parents:
        raise PreloadVerificationError("INVALID_INVENTORY_PATH", "Raiz fora da cadeia.")
    chain = list(reversed([target, *target.parents[: target.parents.index(root) + 1]])) if target != root else [root]
    entries: list[dict[str, Any]] = []
    for directory in chain:
        _check_chain_no_reparse(directory, stop_at=root)
        before = directory.lstat()
        handle = k32.CreateFileW(
            str(directory), 0x20000, _FILE_SHARE_READ, None, _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            raise PreloadVerificationError("OPEN_HANDLE_FAILED", f"Falha ao abrir diretório '{directory}'.")
        try:
            info = _BY_HANDLE_FILE_INFORMATION()
            if not k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise PreloadVerificationError("HANDLE_INSPECTION_FAILED", "Falha ao inspecionar diretório.")
            vol = int(info.dwVolumeSerialNumber)
            fid = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
            if (
                not stat.S_ISDIR(before.st_mode)
                or not (int(info.dwFileAttributes) & _FILE_ATTRIBUTE_DIRECTORY)
                or bool(int(info.dwFileAttributes) & _FILE_ATTRIBUTE_REPARSE_POINT)
                or not fid
                or fid != int(before.st_ino)
            ):
                raise PreloadVerificationError("INVALID_INVENTORY_PATH", "Diretório trocado ou inválido.")
            final_path = _final_path_by_handle(k32, handle, str(directory), "diretório")
            sddl = _read_owner_dacl_sddl(k32, adv, handle)
            after = directory.lstat()
            if (int(before.st_dev), fid) != (int(after.st_dev), int(after.st_ino)):
                raise PreloadVerificationError("TOCTOU_REPLACEMENT_DETECTED", "Diretório substituído.")
            entries.append({"path": final_path, "volume_serial": vol, "file_id": fid, "owner_and_dacl_sddl": sddl})
        finally:
            k32.CloseHandle(handle)
    return {"schema_version": "coopera.b01r.directory_inventory.v1", "directories": entries}


def _verify_dir_handle_sddl(
    k32: Any,
    adv: Any,
    directory: Path,
    *,
    allowed_write_trustees: frozenset[str],
    label: str,
    require_protected_dacl: bool = False,
    volume_root_mode: bool = False,
) -> None:
    """Abre um diretório por handle (sem seguir reparse) e valida proprietário + DACL em modo allowlist."""
    handle = k32.CreateFileW(
        str(directory),
        0x00020000 | 0x00000080,  # READ_CONTROL | FILE_READ_ATTRIBUTES
        _FILE_SHARE_READ | 0x00000002 | 0x00000004,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if not handle or handle == _INVALID_HANDLE_VALUE:
        raise PreloadVerificationError(
            "INSECURE_PACKAGE_ACL", f"Falha ao abrir diretório '{directory}' ({label}): WinError={ctypes.get_last_error()}."
        )
    try:
        info = _BY_HANDLE_FILE_INFORMATION()
        if not k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise PreloadVerificationError("HANDLE_INSPECTION_FAILED", f"Falha ao inspecionar '{directory}'.")
        if not (int(info.dwFileAttributes) & _FILE_ATTRIBUTE_DIRECTORY) or bool(
            int(info.dwFileAttributes) & _FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise PreloadVerificationError("REPARSE_POINT_DETECTED", f"Diretório inválido ou reparse: '{directory}'.")
        sddl = _read_owner_dacl_sddl(k32, adv, handle)
        if volume_root_mode:
            owner_match = re.search(r"O:([^:()]+?)(?=G:|D:|S:|$)", sddl)
            owner = owner_match.group(1).strip() if owner_match is not None else ""
            if owner not in (allowed_write_trustees | {_TRUSTED_INSTALLER_SID}):
                raise PreloadVerificationError(
                    "INSECURE_PACKAGE_ACL",
                    f"Proprietário da raiz do volume '{owner}' fora da allowlist em '{directory}'.",
                )
            return
        if require_protected_dacl and "D:P" not in sddl:
            raise PreloadVerificationError(
                "INSECURE_PACKAGE_ACL",
                f"Diretório ancestral '{directory}' sem proteção contra herança (D:P).",
            )
        _assert_sddl_write_allowlist(sddl, allowed_write_trustees=allowed_write_trustees, label=f"{label}:{directory}")
    finally:
        k32.CloseHandle(handle)


def _verify_live_tree(
    root_dir: Path,
    raw_inventory: bytes,
    *,
    expected_schema: str,
    label: str,
    k32: Any | None = None,
    adv: Any | None = None,
    enforce_allowlist_sddl: bool = False,
    allowed_write_trustees: frozenset[str] = _DEFAULT_ALLOWED_WRITE_TRUSTEES,
) -> tuple[int, int, int]:
    parsed = json.loads(raw_inventory.decode("utf-8"))
    if parsed.get("schema_version") != expected_schema or not isinstance(parsed.get("files"), dict):
        raise PreloadVerificationError("INVALID_INVENTORY", f"Inventário '{label}' inválido.")
    root = Path(os.path.abspath(root_dir))
    _check_chain_no_reparse(root, stop_at=root)
    verified_dirs = 0
    verified_files = 0
    if enforce_allowlist_sddl:
        assert k32 is not None and adv is not None
        _verify_dir_handle_sddl(k32, adv, root, allowed_write_trustees=allowed_write_trustees, label=label)
        verified_dirs += 1
    live_entries: dict[str, dict[str, Any]] = {}
    for cur_root, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_path = Path(cur_root)
        for dname in dirnames:
            dpath = cur_path / dname
            st = dpath.lstat()
            if stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT):
                raise PreloadVerificationError("REPARSE_POINT_DETECTED", f"Reparse em '{label}'.")
            if enforce_allowlist_sddl:
                assert k32 is not None and adv is not None
                _verify_dir_handle_sddl(k32, adv, dpath, allowed_write_trustees=allowed_write_trustees, label=label)
                verified_dirs += 1
        for fname in filenames:
            fpath = cur_path / fname
            rel = fpath.relative_to(root).as_posix()
            if enforce_allowlist_sddl:
                assert k32 is not None and adv is not None
                raw, meta = _read_single_handle_file(
                    k32,
                    adv,
                    fpath,
                    max_bytes=64 * 1024 * 1024,
                    label=f"{label}:{rel}",
                    stop_at=root,
                )
                _assert_sddl_write_allowlist(
                    meta["owner_and_dacl_sddl"],
                    allowed_write_trustees=allowed_write_trustees,
                    label=f"{label}:{rel}",
                )
                verified_files += 1
                live_entries[rel] = {
                    "sha256": meta["sha256"],
                    "size": len(raw),
                }
            else:
                st = fpath.lstat()
                if stat.S_ISLNK(st.st_mode) or bool(
                    getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise PreloadVerificationError("REPARSE_POINT_DETECTED", f"Reparse em arquivo de '{label}'.")
                if not stat.S_ISREG(st.st_mode):
                    raise PreloadVerificationError("NOT_A_FILE", f"Item não regular em '{label}'.")
                raw = fpath.read_bytes()
                live_entries[rel] = {
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "size": len(raw),
                }
    live_canonical = _canonical_json_bytes({"schema_version": expected_schema, "files": live_entries})
    if hashlib.sha256(live_canonical).hexdigest() != hashlib.sha256(_canonical_json_bytes(parsed)).hexdigest():
        raise PreloadVerificationError("MANIFEST_INVENTORY_MISMATCH", f"'{label}' diverge do inventário assinado.")
    return len(live_entries), verified_dirs, verified_files


def verify_package_before_code_load(
    install_config_path: Path,
    *,
    provisioner_public_key_override: str | None = None,
    verify_self_identity: bool = True,
    self_path: Path | None = None,
    self_role: str = "bootstrap_entry",
    allow_metadata_only_roles: frozenset[str] = frozenset(),
    enforce_read_only_sddl: bool = False,
    allowed_write_trustees: frozenset[str] | None = None,
    check_ancestors_to_volume_root: bool = False,
) -> dict[str, Any]:
    """Mede ao vivo a instalação real e autentica manifesto + âncora + árvores + ACL allowlist ANTES de carregar código."""
    k32, adv = _win32_k32_adv()
    prov_key = (
        _read_machine_provisioner_key_hklm()
        if provisioner_public_key_override is None
        else provisioner_public_key_override
    )
    prov_key_bytes = _decode_b64u(prov_key, expected_len=65, code="INVALID_PROVISIONER_KEY")
    if prov_key_bytes[0] != 0x04 or prov_key_bytes in _FORBIDDEN_SYNTHETIC_X962_BYTES:
        raise PreloadVerificationError("INVALID_PROVISIONER_KEY", "Chave sintética ou inválida como provisionador.")

    effective_allowlist = set(_DEFAULT_ALLOWED_WRITE_TRUSTEES)
    if provisioner_public_key_override is None:
        hklm_prov_sid = _read_machine_provisioner_sid_hklm()
        if hklm_prov_sid is not None:
            effective_allowlist.add(hklm_prov_sid)
    if allowed_write_trustees is not None:
        effective_allowlist.update(allowed_write_trustees)
    write_allowlist = frozenset(effective_allowlist)

    cfg_raw, _ = _read_single_handle_file(
        k32, adv, install_config_path, max_bytes=_MAX_CONFIG_BYTES, label="install_config"
    )
    cfg = json.loads(cfg_raw.decode("utf-8"))
    if cfg.get("schema_version") not in {_CHILD_INSTALL_CONFIG_SCHEMA, _CONTROLLER_INSTALL_CONFIG_SCHEMA}:
        raise PreloadVerificationError("INVALID_INVENTORY", "Versão de install_config não aprovada.")

    manifest_raw, _ = _read_single_handle_file(
        k32, adv, Path(cfg["manifest_path"]), max_bytes=_MAX_MANIFEST_BYTES, label="manifest"
    )
    envelope = json.loads(manifest_raw.decode("utf-8"))
    if set(envelope.keys()) != {"payload", "signature"}:
        raise PreloadVerificationError("INVALID_MANIFEST", "Envelope de manifesto inválido.")
    payload = envelope["payload"]
    if (
        not isinstance(payload, dict)
        or set(payload.keys()) != {"schema_version", "operational_anchor_sha256", "inventory_sha256"}
        or payload["schema_version"] != _MANIFEST_SCHEMA
    ):
        raise PreloadVerificationError("INVALID_MANIFEST", "Payload de manifesto inválido.")

    if not _verify_es256_bcrypt(
        signing_input=_MANIFEST_DOMAIN + _canonical_json_bytes(payload),
        signature_b64u=envelope["signature"],
        public_key_x962_bytes=prov_key_bytes,
    ):
        raise PreloadVerificationError("INVALID_MANIFEST_SIGNATURE", "Assinatura ES256 do manifesto inválida.")

    file_entries: dict[str, dict[str, Any]] = {}
    file_bytes: dict[str, bytes] = {}
    identities: set[tuple[int, int]] = set()
    pkg_root_stop = Path(cfg["package_root"])
    for role, spec in sorted(cfg["files"].items()):
        is_meta_only = role in allow_metadata_only_roles
        raw, meta = _read_single_handle_file(
            k32,
            adv,
            Path(spec["path"]),
            max_bytes=int(spec["max_bytes"]),
            label=role,
            stop_at=pkg_root_stop,
            metadata_only=is_meta_only,
        )
        ident = (meta["volume_serial"], meta["file_id"])
        if ident in identities:
            raise PreloadVerificationError("INVALID_INVENTORY", f"Identidade física duplicada em '{role}'.")
        identities.add(ident)
        if enforce_read_only_sddl and not is_meta_only:
            _assert_sddl_write_allowlist(
                meta["owner_and_dacl_sddl"], allowed_write_trustees=write_allowlist, label=role
            )
        file_entries[role] = meta
        file_bytes[role] = raw

    dir_entries: dict[str, dict[str, Any]] = {}
    for role, dspec in sorted(cfg["directories"].items()):
        chain_obj = _measure_dir_chain(k32, adv, Path(dspec["path"]), stop_at=Path(dspec["stop_at"]))
        if enforce_read_only_sddl and role != "journal":
            for entry in chain_obj["directories"]:
                _assert_sddl_write_allowlist(
                    entry["owner_and_dacl_sddl"], allowed_write_trustees=write_allowlist, label=f"dir:{role}"
                )
        dir_entries[role] = chain_obj

    ancestors_verified = False
    if check_ancestors_to_volume_root:
        cur = Path(os.path.abspath(pkg_root_stop)).parent
        visited_ancestors = 0
        while True:
            is_vol_root = cur.parent == cur
            _verify_dir_handle_sddl(
                k32,
                adv,
                cur,
                allowed_write_trustees=write_allowlist,
                label="ancestor_chain",
                require_protected_dacl=not is_vol_root,
                volume_root_mode=is_vol_root,
            )
            visited_ancestors += 1
            if is_vol_root:
                break
            cur = cur.parent
        ancestors_verified = visited_ancestors > 0

    measured_installation = _canonical_json_bytes(
        {
            "schema_version": "coopera.b01r.installation_inventory.v1",
            "files": {"schema_version": "coopera.b01r.file_inventory.v3", "files": file_entries},
            "directory_chains": dir_entries,
        }
    )
    anchor_bytes = file_bytes["anchor"]
    if payload["operational_anchor_sha256"] != hashlib.sha256(anchor_bytes).hexdigest():
        raise PreloadVerificationError("MANIFEST_ANCHOR_MISMATCH", "Âncora diverge do manifesto.")
    if payload["inventory_sha256"] != hashlib.sha256(measured_installation).hexdigest():
        raise PreloadVerificationError("MANIFEST_INVENTORY_MISMATCH", "Inventário real diverge do manifesto.")

    if verify_self_identity:
        exe_st = Path(sys.executable).resolve().lstat()
        rt_meta = file_entries["runtime"]
        if (int(exe_st.st_dev), int(exe_st.st_ino)) != (rt_meta["volume_serial"], rt_meta["file_id"]):
            raise PreloadVerificationError("INTERPRETER_IDENTITY_MISMATCH", "sys.executable diverge do runtime assinado.")
        target_self = Path(__file__).resolve() if self_path is None else Path(self_path).resolve()
        entry_st = target_self.lstat()
        entry_meta = file_entries[self_role]
        if (int(entry_st.st_dev), int(entry_st.st_ino)) != (entry_meta["volume_serial"], entry_meta["file_id"]):
            raise PreloadVerificationError("BOOTSTRAP_ENTRY_MISMATCH", f"Entrada '{self_role}' diverge do manifesto.")

    runtime_count, rt_dirs, rt_files_acl = _verify_live_tree(
        Path(cfg["runtime_dir"]),
        file_bytes["runtime_inventory"],
        expected_schema=_RUNTIME_TREE_INVENTORY_SCHEMA,
        label="runtime_inventory",
        k32=k32,
        adv=adv,
        enforce_allowlist_sddl=enforce_read_only_sddl,
        allowed_write_trustees=write_allowlist,
    )
    repo_tests_count, repo_dirs, repo_files_acl = _verify_live_tree(
        Path(cfg["repo_tests_dir"]),
        file_bytes["repo_tests_inventory"],
        expected_schema=_REPO_TESTS_TREE_INVENTORY_SCHEMA,
        label="repo_tests_inventory",
        k32=k32,
        adv=adv,
        enforce_allowlist_sddl=enforce_read_only_sddl,
        allowed_write_trustees=write_allowlist,
    )
    deps_count, deps_dirs, deps_files_acl = _verify_live_tree(
        Path(cfg["deps_dir"]),
        file_bytes["deps_inventory"],
        expected_schema=_SITE_PACKAGES_INVENTORY_SCHEMA,
        label="deps_inventory",
        k32=k32,
        adv=adv,
        enforce_allowlist_sddl=enforce_read_only_sddl,
        allowed_write_trustees=write_allowlist,
    )
    return {
        "anchor_bytes": anchor_bytes,
        "manifest_bytes": manifest_raw,
        "measured_installation_bytes": measured_installation,
        "provisioner_public_key": prov_key,
        "runtime_verified_file_count": runtime_count,
        "repo_tests_verified_file_count": repo_tests_count,
        "deps_verified_file_count": deps_count,
        "acl_allowlist_verified": bool(enforce_read_only_sddl),
        "tree_subdirs_acl_verified_count": rt_dirs + repo_dirs + deps_dirs,
        "tree_files_acl_verified_count": rt_files_acl + repo_files_acl + deps_files_acl,
        "ancestors_to_volume_root_verified": ancestors_verified,
        "package_root": Path(cfg["package_root"]),
        "journal_probe_path": cfg.get("journal_probe_path"),
        "verified_files": {role: (file_entries[role]["path"], file_bytes[role]) for role in file_bytes},
    }


def verify_child_package_before_code_load(
    install_config_path: Path,
    *,
    provisioner_public_key_override: str | None = None,
    verify_self_identity: bool = True,
    enforce_read_only_sddl: bool = False,
    allowed_write_trustees: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Atalho do filho AppContainer para verificação pré-carregamento completa."""
    return verify_package_before_code_load(
        install_config_path,
        provisioner_public_key_override=provisioner_public_key_override,
        verify_self_identity=verify_self_identity,
        self_role="bootstrap_entry",
        enforce_read_only_sddl=enforce_read_only_sddl,
        allowed_write_trustees=allowed_write_trustees,
    )


def _probe_journal_access_denied(journal_path: str | None) -> int | None:
    if not journal_path:
        return None
    k32, _ = _win32_k32_adv()
    handle = k32.CreateFileW(
        str(journal_path), _GENERIC_READ, _FILE_SHARE_READ, None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None
    )
    if not handle or handle == _INVALID_HANDLE_VALUE:
        return int(ctypes.get_last_error())
    k32.CloseHandle(handle)
    return 0


def _load_module_from_verified_bytes(mod_name: str, canonical_path: str, raw_bytes: bytes) -> types.ModuleType:
    """Executa módulo diretamente dos bytes autenticados em memória, sem reabrir o arquivo do disco."""
    mod = types.ModuleType(mod_name)
    mod.__file__ = canonical_path
    mod.__package__ = mod_name.rpartition(".")[0]
    mod._COOPERA_VERIFIED_BYTES_LOADED = True  # type: ignore[attr-defined]
    sys.modules[mod_name] = mod
    exec(compile(raw_bytes, canonical_path, "exec"), mod.__dict__)  # noqa: S102
    return mod


def run_verified_child(
    *,
    install_config_path: Path,
    context_path: str,
    parent_metadata_handle: int,
    target: str,
    child_report_path: Path,
) -> int:
    """Verifica toda a instalação ANTES de importar qualquer módulo e executa _execute_bootstrap."""
    ordered_events: list[str] = []
    seen_imports: set[str] = set()

    def _rec_import(mod: str) -> None:
        if (
            mod in {"pytest", "pluggy", "coopera"}
            or mod.startswith(("_pytest.", "pluggy.", "coopera.", "tests."))
        ) and mod not in seen_imports:
            seen_imports.add(mod)
            ordered_events.append(f"import:{mod}")

    def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "coopera.bootstrap.stage":
            ordered_events.append(f"stage:{args[0] if args else 'unknown'}")
        elif event == "import" and args:
            _rec_import(str(args[0]))

    orig_import = builtins.__import__

    def _spy_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:  # noqa: A002
        _rec_import(str(name))
        return orig_import(name, globals, locals, fromlist, level)

    sys.addaudithook(_audit_hook)
    builtins.__import__ = _spy_import

    verified = verify_child_package_before_code_load(
        install_config_path,
        enforce_read_only_sddl=True,
    )
    sys.audit("coopera.bootstrap.stage", "manifest_and_installation_verified_before_code_load")

    journal_winerror = _probe_journal_access_denied(verified["journal_probe_path"])

    repo_root = verified["package_root"] / "repo"
    tests_dir = repo_root / "tests"
    if "tests" not in sys.modules:
        pkg = types.ModuleType("tests")
        pkg.__path__ = [str(tests_dir)]
        pkg.__package__ = "tests"
        sys.modules["tests"] = pkg

    vfiles = verified["verified_files"]
    pv = _load_module_from_verified_bytes("tests.path_validation", *vfiles["path_validation"])
    sg = _load_module_from_verified_bytes("tests.security_guard", *vfiles["security_guard"])
    bc = _load_module_from_verified_bytes("tests.bootstrap_context", *vfiles["bootstrap_context"])
    _load_module_from_verified_bytes("tests.provisioning_inventory", *vfiles["provisioning_inventory"])
    pm = _load_module_from_verified_bytes("tests.provisioning_manifest", *vfiles["provisioning_manifest"])
    bp = _load_module_from_verified_bytes("tests.bootstrap_pytest", *vfiles["bootstrap_pytest"])

    anchor = pm.load_manifest_bound_operational_anchor(
        verified["manifest_bytes"],
        provisioner_public_key=verified["provisioner_public_key"],
        operational_anchor_bytes=verified["anchor_bytes"],
        measured_inventory_bytes=verified["measured_installation_bytes"],
    )

    rc = int(
        bp._execute_bootstrap(
            ["--controller-context", context_path, "--target", target],
            allow_synthetic_controller=True,
            use_native_win32_inspector=True,
            authenticated_operational_anchor=anchor,
            parent_metadata_handle=parent_metadata_handle,
            preloaded_verified_helpers={
                "tests.path_validation": pv,
                "tests.security_guard": sg,
                "tests.bootstrap_context": bc,
            },
        )
    )
    active_bc = sys.modules.get("tests.bootstrap_context", bc)
    session = active_bc.get_active_bootstrap_session()

    verify_idx = ordered_events.index("stage:manifest_and_installation_verified_before_code_load")
    first_pkg_import_idx = next(
        (idx for idx, ev in enumerate(ordered_events) if ev.startswith("import:")),
        len(ordered_events),
    )
    second_barrier_idx = (
        ordered_events.index("stage:conftest_second_barrier_ok")
        if "stage:conftest_second_barrier_ok" in ordered_events
        else -1
    )
    first_coopera_idx = next(
        (idx for idx, ev in enumerate(ordered_events) if ev.startswith("import:coopera")),
        len(ordered_events),
    )
    report = {
        "exit_code": rc,
        "manifest_verified_before_any_package_import": 0 <= verify_idx < first_pkg_import_idx,
        "loaded_initial_modules_from_verified_bytes": True,
        "helpers_reused_without_disk_reload": "stage:helpers_reused_from_verified_bytes" in ordered_events,
        "read_only_sddl_verified": True,
        "acl_allowlist_verified": bool(verified["acl_allowlist_verified"]),
        "tree_subdirs_acl_verified_count": int(verified["tree_subdirs_acl_verified_count"]),
        "tree_files_acl_verified_count": int(verified["tree_files_acl_verified_count"]),
        "runtime_and_entry_identity_verified": True,
        "runtime_inventory_verified": True,
        "runtime_verified_file_count": verified["runtime_verified_file_count"],
        "repo_tests_inventory_verified": True,
        "repo_tests_verified_file_count": verified["repo_tests_verified_file_count"],
        "deps_inventory_verified": True,
        "deps_verified_file_count": verified["deps_verified_file_count"],
        "journal_access_denied_winerror": journal_winerror,
        "issuer_kind": session.issuer_kind if session is not None else None,
        "os_inspector_kind": session.os_inspector_kind if session is not None else None,
        "measured_limits": list(session.measured_limits) if session is not None else [],
        "second_barrier_before_coopera_imports": 0 <= second_barrier_idx < first_coopera_idx,
        "ordered_events": ordered_events,
    }
    child_report_path.parent.mkdir(parents=True, exist_ok=True)
    child_report_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return rc


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 5:
        raise SystemExit(
            "Uso: installed_bootstrap_entry.py <child_install_config.json> <context_path> "
            "<parent_metadata_handle> <target> <child_report.json>"
        )
    try:
        return run_verified_child(
            install_config_path=Path(args[0]),
            context_path=args[1],
            parent_metadata_handle=int(args[2]),
            target=args[3],
            child_report_path=Path(args[4]),
        )
    except Exception:
        import traceback

        err_path = Path(args[4]).with_name("child_error.txt")
        err_path.parent.mkdir(parents=True, exist_ok=True)
        err_path.write_text(traceback.format_exc(), encoding="utf-8")
        raise


if __name__ == "__main__":
    raise SystemExit(main())
