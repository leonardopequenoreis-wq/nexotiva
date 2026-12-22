# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pastas privadas do Nexotiva e diagnóstico de exposição da pasta de dados (S09, Inc 163).

Decisão do responsável pelo produto em 12/12/2026 ("Restringir novas + avisar"):

* toda pasta que o Nexotiva **criar** recebe permissão só para o usuário atual, o SYSTEM e os
  Administradores (DACL protegida, herdada pelos arquivos de dentro). No Windows isso é feito pela
  API de segurança (``SetNamedSecurityInfoW``), sem processo externo; fora do Windows, ``chmod 700``;
* pasta que **já existe** nunca é alterada: o diagnóstico só aponta o risco (liberada para Todos,
  Usuários etc., em pen drive ou rede, ou em disco sem permissões por usuário) para o Administrador.

Risco aceito e documentado: qualquer programa rodando na mesma conta do Windows consegue ler a pasta e
abrir a chave protegida pela DPAPI; por isso a recomendação é uma conta do Windows por operador e BitLocker.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

# Grupos amplos que não deveriam ler a pasta de dados (SIDs de SDDL, curtos ou numéricos).
OPEN_TRUSTEES: dict[str, str] = {
    "WD": "Todos", "S-1-1-0": "Todos",
    "BU": "Usuários", "S-1-5-32-545": "Usuários",
    "AU": "Usuários autenticados", "S-1-5-11": "Usuários autenticados",
    "IU": "Usuários interativos", "S-1-5-4": "Usuários interativos",
    "BG": "Convidados", "S-1-5-32-546": "Convidados",
    "AN": "Acesso anônimo", "S-1-5-7": "Acesso anônimo",
}
_ACE = re.compile(r"\(([^;()]*);([^;()]*);([^;()]*);([^;()]*);([^;()]*);([^;()]*)(?:;[^()]*)?\)")
_ACL_FILESYSTEMS = frozenset({"NTFS", "REFS"})
_DRIVE_REMOVABLE = 2
_DRIVE_REMOTE = 4
_DRIVE_CDROM = 5

_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_SDDL_REVISION_1 = 1
_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_TOKEN_IS_APP_CONTAINER = 29
_TOKEN_APP_CONTAINER_SID = 31


def open_trustees_in_sddl(sddl: str) -> list[str]:
    """Nomes, em pt-BR, dos grupos amplos com alguma permissão de acesso na DACL do SDDL."""
    dacl = sddl.split("D:", 1)[1] if "D:" in sddl else ""
    dacl = dacl.split("S:", 1)[0]
    names: list[str] = []
    for ace_type, _flags, _rights, _obj, _inherit_obj, sid in _ACE.findall(dacl):
        if ace_type not in ("A", "OA"):  # só concessões; negações não abrem a pasta
            continue
        name = OPEN_TRUSTEES.get(sid.strip())
        if name and name not in names:
            names.append(name)
    return names


def dacl_is_null(sddl: str) -> bool:
    """C-07 (Inc 177): DACL nula ou ausente, em que o Windows não restringe ninguém.

    É o oposto da DACL vazia (``D:`` sem ACEs), que não deixa ninguém entrar. As duas não têm ACE
    nenhuma; por isso contar concessões não basta para saber se a pasta está protegida.
    """
    if "D:" not in sddl:
        return True
    flags = sddl.split("D:", 1)[1].split("S:", 1)[0].split("(", 1)[0]
    return "NO_ACCESS_CONTROL" in flags


def is_junction(path: Path) -> bool:
    """C-17 (Inc 184): a pasta é uma junção do Windows (ponto de montagem), também no Python 3.11.

    ``Path.is_junction()`` só existe a partir do 3.12 e confere a mesma marca de redirecionamento
    (``st_reparse_tag``) do ``os.lstat``, que existe no Windows desde o 3.8. Fora do Windows é ``False``.
    """
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


def _redirected(path: Path) -> bool:
    """C-06 (Inc 177): a pasta ou alguma pasta acima dela é um link ou uma junção."""
    current = Path(os.path.abspath(path))
    for candidate in (current, *current.parents):
        try:
            if candidate.is_symlink() or is_junction(candidate):
                return True
        except OSError:
            continue
    return False


def _allowed_trustees(sddl: str) -> list[str]:
    """Titulares (SID ou abreviação) das concessões da DACL do SDDL; negações ficam de fora."""
    dacl = sddl.split("D:", 1)[1] if "D:" in sddl else ""
    dacl = dacl.split("S:", 1)[0]
    return [sid.strip() for ace_type, *_rest, sid in _ACE.findall(dacl) if ace_type in ("A", "OA")]


def other_accounts_in_sddl(sddl: str, own_sid: str) -> int:
    """N04/N07 (Inc 170): quantas contas, além da atual, têm alguma concessão na DACL do SDDL.

    Contas de usuário e grupos criados num computador ou domínio têm SID ``S-1-5-21-...``. SYSTEM,
    Administradores, CREATOR OWNER e OWNER RIGHTS têm SIDs bem conhecidos e não contam. As
    abreviações que o Windows usa ao escrever a DACL (ex.: ``LA``) são convertidas antes de comparar.
    """
    own = own_sid.upper()
    accounts = {
        full for full in (_full_sid(trustee).upper() for trustee in _allowed_trustees(sddl))
        if full.startswith("S-1-5-21-") and full != own
    }
    return len(accounts)


def _full_sid(trustee: str) -> str:
    """SID completo de um titular de SDDL; abreviações como ``LA`` viram ``S-1-5-21-...-500``."""
    trustee = trustee.strip()
    if trustee.upper().startswith("S-"):
        return trustee
    ctypes, wt, advapi32, kernel32 = _win()
    sid = ctypes.c_void_p()
    if not advapi32.ConvertStringSidToSidW(trustee, ctypes.byref(sid)):
        return trustee
    text = wt.LPWSTR()
    try:
        if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            return trustee
        return text.value or trustee
    finally:
        if text:
            kernel32.LocalFree(text)
        kernel32.LocalFree(sid)


# --- Windows: API de segurança --------------------------------------------------------------


def _win():
    import ctypes
    import ctypes.wintypes as wt

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    vp = ctypes.c_void_p

    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.LocalFree.argtypes = [vp]
    kernel32.LocalFree.restype = vp
    kernel32.GetDriveTypeW.argtypes = [wt.LPCWSTR]
    kernel32.GetDriveTypeW.restype = wt.UINT
    kernel32.GetVolumeInformationW.argtypes = [
        wt.LPCWSTR, wt.LPWSTR, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD),
        ctypes.POINTER(wt.DWORD), wt.LPWSTR, wt.DWORD,
    ]
    kernel32.GetVolumeInformationW.restype = wt.BOOL
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.OpenProcessToken.restype = wt.BOOL
    advapi32.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, vp, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    advapi32.GetTokenInformation.restype = wt.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [vp, ctypes.POINTER(wt.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wt.BOOL
    advapi32.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, ctypes.POINTER(vp)]
    advapi32.ConvertStringSidToSidW.restype = wt.BOOL
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR, wt.DWORD, ctypes.POINTER(vp), ctypes.POINTER(wt.ULONG),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wt.BOOL
    advapi32.GetSecurityDescriptorDacl.argtypes = [vp, ctypes.POINTER(wt.BOOL), ctypes.POINTER(vp), ctypes.POINTER(wt.BOOL)]
    advapi32.GetSecurityDescriptorDacl.restype = wt.BOOL
    advapi32.SetNamedSecurityInfoW.argtypes = [wt.LPWSTR, ctypes.c_int, wt.DWORD, vp, vp, vp, vp]
    advapi32.SetNamedSecurityInfoW.restype = wt.DWORD
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wt.LPCWSTR, ctypes.c_int, wt.DWORD, ctypes.POINTER(vp), ctypes.POINTER(vp),
        ctypes.POINTER(vp), ctypes.POINTER(vp), ctypes.POINTER(vp),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wt.DWORD
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        vp, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR), ctypes.POINTER(wt.ULONG),
    ]
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wt.BOOL
    return ctypes, wt, advapi32, kernel32


def _token_sid(info_class: int) -> str | None:
    ctypes, wt, advapi32, kernel32 = _win()
    token = wt.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wt.DWORD(0)
        advapi32.GetTokenInformation(token, info_class, None, 0, ctypes.byref(size))
        if size.value == 0:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, info_class, buffer, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid_pointer = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        if not sid_pointer:
            return None
        text = wt.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)


def _is_app_container() -> bool:
    ctypes, wt, advapi32, kernel32 = _win()
    token = wt.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        return False
    try:
        flag = wt.DWORD(0)
        size = wt.DWORD(0)
        ok = advapi32.GetTokenInformation(token, _TOKEN_IS_APP_CONTAINER, ctypes.byref(flag), 4, ctypes.byref(size))
        return bool(ok and flag.value)
    finally:
        kernel32.CloseHandle(token)


def private_dacl_sddl() -> str:
    """SDDL da DACL privada: usuário atual, SYSTEM e Administradores, herdada por pastas e arquivos."""
    user_sid = _token_sid(_TOKEN_USER)
    aces = [f"(A;OICI;FA;;;{user_sid})", "(A;OICI;FA;;;SY)", "(A;OICI;FA;;;BA)"]
    if _is_app_container():
        # Dentro de um AppContainer o próprio processo precisa constar da DACL para continuar acessando.
        container_sid = _token_sid(_TOKEN_APP_CONTAINER_SID)
        if container_sid:
            aces.append(f"(A;OICI;FA;;;{container_sid})")
    return "D:P" + "".join(aces)


def apply_dacl_sddl(path: Path, sddl: str) -> None:
    """Grava a DACL descrita em SDDL na pasta, protegida contra herança do pai."""
    ctypes, wt, advapi32, kernel32 = _win()
    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present, defaulted = wt.BOOL(), wt.BOOL()
        dacl = ctypes.c_void_p()
        if not advapi32.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(dacl),
                                                  ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not present.value or not dacl.value:
            # N07 (Inc 170): descritor sem DACL (ou com DACL nula) liberaria acesso total à pasta.
            raise ValueError("O descritor de segurança não tem DACL; a permissão não foi alterada.")
        error = advapi32.SetNamedSecurityInfoW(
            str(path), _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, dacl, None,
        )
        if error:
            raise ctypes.WinError(error)
    finally:
        kernel32.LocalFree(descriptor)


def read_dacl_sddl(path: Path) -> str:
    """DACL atual da pasta ou arquivo, em SDDL."""
    ctypes, wt, advapi32, kernel32 = _win()
    descriptor = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    error = advapi32.GetNamedSecurityInfoW(
        str(path), _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION, None, None, ctypes.byref(dacl), None,
        ctypes.byref(descriptor),
    )
    if error:
        raise ctypes.WinError(error)
    try:
        text = wt.LPWSTR()
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, _SDDL_REVISION_1, _DACL_SECURITY_INFORMATION, ctypes.byref(text), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value or ""
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.LocalFree(descriptor)


def _volume_root(path: Path) -> str:
    anchor = Path(os.path.abspath(path)).anchor
    return anchor if anchor.endswith("\\") else anchor + "\\"


def _drive_type(path: Path) -> int:
    _ctypes, _wt, _advapi32, kernel32 = _win()
    return int(kernel32.GetDriveTypeW(_volume_root(path)))


def _filesystem_name(path: Path) -> str | None:
    ctypes, _wt, _advapi32, kernel32 = _win()
    name = ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumeInformationW(_volume_root(path), None, 0, None, None, None, name, 64):
        return None
    return name.value or None


# --- Uso pelo aplicativo --------------------------------------------------------------------


def restrict_to_current_user(path: Path) -> None:
    """Deixa a pasta só para o usuário atual (e SYSTEM/Administradores no Windows)."""
    if sys.platform == "win32":
        apply_dacl_sddl(path, private_dacl_sddl())
    else:
        os.chmod(path, stat.S_IRWXU)


def ensure_private_dir(path: Path) -> Path:
    """Cria a pasta, se faltar, já restrita ao usuário atual. Pasta existente não é alterada.

    Só a pasta mais alta que precisou ser criada recebe a DACL protegida; as de dentro herdam.
    Falha ao restringir (ex.: pen drive FAT32) não impede o uso: fica registrada no log técnico e o
    diagnóstico de exposição avisa o Administrador.
    """
    path = Path(path)
    if path.is_dir():
        return path
    topmost_new = path
    while not topmost_new.parent.exists() and topmost_new.parent != topmost_new:
        topmost_new = topmost_new.parent
    path.mkdir(parents=True, exist_ok=True)
    try:
        restrict_to_current_user(topmost_new)
    except OSError as exc:
        logger.warning("Não foi possível restringir a permissão da pasta %s: %s", topmost_new, exc)
    return path


def describe_exposure(path: Path) -> list[str]:
    """Problemas de proteção da pasta (texto para o Administrador); lista vazia quando está protegida."""
    path = Path(path)
    problems: list[str] = []
    if sys.platform != "win32":
        try:
            mode = path.stat().st_mode
        except OSError:
            return problems
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            problems.append("A pasta de dados também pode ser lida por outros usuários deste computador.")
        return problems

    if _redirected(path):
        # N07 (Inc 170): o atalho leva os dados para outro lugar, com as permissões de lá.
        problems.append(
            "A pasta de dados (ou uma pasta acima dela) é um atalho (link ou junção) para outro lugar do "
            "disco. Confira onde os dados ficam de fato e quem tem acesso a esse lugar."
        )
    try:
        kind = _drive_type(path)
    except OSError:
        kind = 0
    if kind in (_DRIVE_REMOVABLE, _DRIVE_CDROM):
        problems.append(
            "A pasta de dados está num dispositivo removível (pen drive ou cartão). "
            "Se ele for perdido, qualquer pessoa pode ler os dados."
        )
    elif kind == _DRIVE_REMOTE or str(path).startswith("\\\\"):
        problems.append(
            "A pasta de dados está numa pasta de rede. Outras pessoas da rede podem conseguir ler os dados."
        )
    try:
        filesystem = _filesystem_name(path)
    except OSError:
        filesystem = None
    if filesystem and filesystem.upper() not in _ACL_FILESYSTEMS:
        problems.append(
            f"O disco da pasta de dados usa {filesystem}, que não tem permissões por usuário: "
            "qualquer pessoa com acesso a ele lê os dados."
        )
    try:
        sddl = read_dacl_sddl(path)
    except OSError:
        # N04/N07 (Inc 170): permissão ilegível não prova proteção; o Administrador fica sabendo.
        problems.append(
            "Não foi possível conferir as permissões da pasta de dados. Peça a quem cuida do computador "
            "para conferir quais contas do Windows têm acesso a ela."
        )
        return problems
    if dacl_is_null(sddl):
        problems.append(
            "A pasta de dados está sem nenhuma restrição de acesso (DACL nula): qualquer conta deste "
            "computador pode ler e alterar o banco, os backups e os registros."
        )
        return problems
    trustees = open_trustees_in_sddl(sddl)
    if trustees:
        problems.append(
            f"A pasta de dados também está liberada para: {', '.join(trustees)}. "
            "Outras contas deste computador podem ler o banco, os backups e os registros."
        )
    try:
        own_sid = _token_sid(_TOKEN_USER)
    except OSError:
        own_sid = None
    others = other_accounts_in_sddl(sddl, own_sid) if own_sid else 0
    if others:
        # N04/N07 (Inc 170): concessão a uma conta nominal também expõe os dados, não só grupos amplos.
        problems.append(
            f"A pasta de dados também está liberada para {others} "
            f"{'outra conta' if others == 1 else 'outras contas'} do Windows, além da sua. Quem entrar "
            "no computador com essa conta pode ler o banco, os backups e os registros."
        )
    return problems
