# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inspeção experimental do mesmo handle de token usado pelo controlador.

Não autentica o processo de origem nem cria ou autoriza processos.
"""

import ctypes
from ctypes import wintypes as wt
from dataclasses import dataclass

from tests.bootstrap_context import (
    _ADMIN_GROUP_SIDS,
    _INTEGRITY_RID_LABELS,
    _SID_AND_ATTRIBUTES,
    _TOKEN_MANDATORY_LABEL,
    SE_GROUP_ENABLED,
    SE_GROUP_USE_FOR_DENY_ONLY,
    TOKEN_ELEVATION_CLASS,
    TOKEN_GROUPS_CLASS,
    TOKEN_INTEGRITY_LEVEL_CLASS,
    TOKEN_IS_APPCONTAINER_CLASS,
    TOKEN_USER_CLASS,
    Win32OSProcessInspector,
    _win32_process_inspection_dlls,
)

_TOKEN_TYPE_CLASS = 8
_TOKEN_PRIMARY = 1


@dataclass(frozen=True)
class TokenIdentity:
    user_sid: str
    is_primary: bool
    elevated: bool
    admin_enabled: bool
    appcontainer: bool
    integrity: str = "Medium"
    restricted: bool = False


def inspect_primary_token(token_handle: int) -> TokenIdentity:
    """Lê a identidade diretamente do handle fornecido, sem reabrir o processo."""
    kernel, adv, _ = _win32_process_inspection_dlls()
    inspector = Win32OSProcessInspector()

    def number(info_class: int, label: str) -> int:
        buf = inspector._get_token_var(adv, token_handle, info_class, label=label)
        if len(buf) < ctypes.sizeof(wt.DWORD):
            raise ValueError("Informação de token truncada.")
        return int(ctypes.cast(buf, ctypes.POINTER(wt.DWORD)).contents.value)

    user = inspector._get_token_var(adv, token_handle, TOKEN_USER_CLASS, label="TokenUser")
    if len(user) < ctypes.sizeof(_SID_AND_ATTRIBUTES):
        raise ValueError("TokenUser truncado.")
    sid_ptr = ctypes.cast(user, ctypes.POINTER(_SID_AND_ATTRIBUTES)).contents.Sid
    sid = inspector._sid_to_string(kernel, adv, sid_ptr, label="TokenUser")
    groups_buf = inspector._get_token_var(adv, token_handle, TOKEN_GROUPS_CLASS, label="TokenGroups")
    groups = inspector._parse_token_groups_sids(kernel, adv, groups_buf, label="TokenGroups")
    admin = any(
        group_sid in _ADMIN_GROUP_SIDS and bool(attrs & SE_GROUP_ENABLED)
        and not bool(attrs & SE_GROUP_USE_FOR_DENY_ONLY)
        for group_sid, attrs in groups
    )
    integrity_buf = inspector._get_token_var(adv, token_handle, TOKEN_INTEGRITY_LEVEL_CLASS, label="TokenIntegrityLevel")
    if len(integrity_buf) < ctypes.sizeof(_TOKEN_MANDATORY_LABEL):
        raise ValueError("TokenIntegrityLevel truncado.")
    integrity_sid = ctypes.cast(integrity_buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents.Label.Sid
    if not integrity_sid:
        raise ValueError("SID de integridade ausente.")
    count = adv.GetSidSubAuthorityCount(integrity_sid)
    if not count or not count.contents.value:
        raise ValueError("SID de integridade inválido.")
    rid = adv.GetSidSubAuthority(integrity_sid, int(count.contents.value) - 1)
    if not rid or int(rid.contents.value) not in _INTEGRITY_RID_LABELS:
        raise ValueError("Integridade desconhecida.")
    return TokenIdentity(
        sid, number(_TOKEN_TYPE_CLASS, "TokenType") == _TOKEN_PRIMARY,
        bool(number(TOKEN_ELEVATION_CLASS, "TokenElevation")), admin,
        bool(number(TOKEN_IS_APPCONTAINER_CLASS, "TokenIsAppContainer")),
        _INTEGRITY_RID_LABELS[int(rid.contents.value)], bool(adv.IsTokenRestricted(token_handle)),
    )


def validate_launcher_identity(identity: TokenIdentity, *, expected_sid: str, controller_sid: str) -> None:
    """Recusa identidade divergente, conta do controlador ou token incompatível."""
    if (
        not expected_sid or not controller_sid or identity.user_sid != expected_sid
        or expected_sid == controller_sid or expected_sid == "S-1-5-18"
        or not identity.is_primary or identity.elevated or identity.admin_enabled or identity.appcontainer
        or identity.integrity != "Medium" or identity.restricted
    ):
        raise ValueError("Token do lançador não atende à política experimental.")
