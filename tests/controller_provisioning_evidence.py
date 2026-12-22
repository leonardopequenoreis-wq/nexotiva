# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Critérios de aceite da prova descartável de acesso à chave."""

import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep

from tests.controller_provisioning_identity import ProvisioningIdentities

_DENIED_OR_HIDDEN = frozenset({"0x80090010", "0x80090016", "0x00000005"})


@dataclass(frozen=True)
class KeyObservation:
    pid: int
    user_sid: str
    elevated: bool
    appcontainer: bool
    open_status: str
    appcontainer_sid: str | None = None


def verify_live_key_observations(
    identities: ProvisioningIdentities,
    *,
    expected_appcontainer_sid: str,
    owner: KeyObservation,
    launcher: KeyObservation,
    child: KeyObservation,
) -> None:
    """Exige um controle positivo e duas recusas enquanto a chave existe."""
    if not expected_appcontainer_sid.startswith("S-1-15-2-"):
        raise ValueError("SID esperado do AppContainer inválido.")
    observations = (owner, launcher, child)
    if any(type(item.pid) is not int or item.pid <= 0 for item in observations):
        raise ValueError("PID inválido na prova da chave.")
    if len({item.pid for item in observations}) != len(observations):
        raise ValueError("A prova exige três instâncias distintas.")

    identities.require_key_owner(owner.user_sid, elevated=owner.elevated, appcontainer=owner.appcontainer)
    if owner.appcontainer_sid is not None or owner.open_status != "0x00000000":
        raise ValueError("Controle positivo de abertura da chave falhou.")
    for item, expected_appcontainer in ((launcher, False), (child, True)):
        if (
            item.user_sid != identities.launcher_sid
            or item.elevated is not False
            or item.appcontainer is not expected_appcontainer
            or item.appcontainer_sid != (expected_appcontainer_sid if expected_appcontainer else None)
            or item.open_status not in _DENIED_OR_HIDDEN
        ):
            raise ValueError("Identidade ou recusa de abertura da chave não comprovada.")

def collect_live_key_evidence(
    identities: ProvisioningIdentities,
    expected_appcontainer_sid: str,
    owner_session: AbstractContextManager[tuple[str, KeyObservation]],
    observe_launcher: Callable[[str], KeyObservation],
    observe_child: Callable[[str], KeyObservation],
) -> tuple[KeyObservation, KeyObservation, KeyObservation]:
    """Coordena a janela em que a chave existe sob a identidade do controlador."""
    with owner_session as (key_name, owner):
        launcher = observe_launcher(key_name)
        child = observe_child(key_name)
        verify_live_key_observations(
            identities,
            expected_appcontainer_sid=expected_appcontainer_sid,
            owner=owner,
            launcher=launcher,
            child=child,
        )
    return owner, launcher, child

@contextmanager
def live_owner_session(
    *,
    ready: Path,
    release: Path,
    report: Path,
    owner_pid: int,
    wait_owner: Callable[[int], tuple[bool, int | None]],
) -> Iterator[tuple[str, KeyObservation]]:
    """Sincroniza a prova com o processo da conta do controlador já iniciado."""
    try:
        deadline = monotonic() + 15
        while not ready.is_file():
            ended, code = wait_owner(0)
            if ended:
                raise RuntimeError(f"O controlador encerrou antes da prova da chave (código {code}).")
            if monotonic() >= deadline:
                raise TimeoutError("A chave do controlador não ficou disponível.")
            sleep(0.05)

        data = json.loads(ready.read_text(encoding="utf-8"))
        owner = KeyObservation(**data["owner"])
        if owner.pid != owner_pid or not data["key_name"].startswith("Coopera-B01R-Test-"):
            raise ValueError("O marcador não corresponde ao processo controlador iniciado.")
        yield data["key_name"], owner
    finally:
        release.touch(exist_ok=False)
        ended, code = wait_owner(65000)
        if not ended or code != 0:
            raise RuntimeError(f"Término do controlador e exclusão da chave não confirmados (código {code}).")
        if json.loads(report.read_text(encoding="utf-8")).get("deleted") is not True:
            raise RuntimeError("O controlador não confirmou a exclusão da chave.")
