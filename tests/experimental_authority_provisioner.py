# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Coordenação e entrega local para a autoridade descartável da etapa 07."""

import ctypes
import json
from ctypes import wintypes as wt
from uuid import UUID

from tests.controller_provisioning_identity import ProvisioningIdentities
from tests.experimental_launcher_token import inspect_primary_token, validate_launcher_identity
from tests.synthetic_appcontainer_controller import assert_operational_entrypoint_locked

QUOTA = "SeIncreaseQuotaPrivilege"
ASSIGN = "SeAssignPrimaryTokenPrivilege"
CASE_RIGHTS = {"T1": frozenset(), "P0": frozenset(), "P1": frozenset({QUOTA}), "P2": frozenset({QUOTA, ASSIGN}),
               "P0-profile": frozenset(), "P1-profile": frozenset({QUOTA}),
               "PA-profile": frozenset({ASSIGN}), "P2-profile": frozenset({QUOTA, ASSIGN}),
               "PA-environment": frozenset({ASSIGN}), "PA-access": frozenset({ASSIGN}), "T-pipe": frozenset(),
               "PA-chain": frozenset({ASSIGN}), "PA-chain-collision": frozenset({ASSIGN}),
               "PA-chain-tampered": frozenset({ASSIGN}), "PA-chain-cng": frozenset({ASSIGN})}


def run_disposable_case(backend, *, session_guid, provisioner_sid, launcher_sid, case, report):
    """Executa um caso, confirmando término antes da reversão dos direitos."""
    assert_operational_entrypoint_locked()
    guid = UUID(session_guid)
    if str(guid) != session_guid or guid.version != 4 or case not in CASE_RIGHTS:
        raise ValueError("Sessão ou caso de provisionamento inválido.")
    controller = backend.create_controller(f"coopera_ctl_{guid.hex[:8]}")
    sid = controller.sid
    report.update(case=case, session_guid=session_guid, controller_sid=sid, processes_stopped=False,
                  rights_restored=False, controller_deleted=False)
    baseline = None
    added = frozenset()
    failure = None
    try:
        ProvisioningIdentities(provisioner_sid, sid, launcher_sid)
        if len({value.rsplit("-", 1)[0] for value in (provisioner_sid, sid, launcher_sid)}) != 1:
            raise ValueError("As contas do ensaio devem pertencer ao mesmo computador convidado.")
        baseline = frozenset(backend.list_rights(sid))
        added = CASE_RIGHTS[case] - baseline
        report.update(baseline_rights=sorted(baseline), requested_additions=sorted(added))
        if added:
            backend.add_rights(sid, added)
        if frozenset(backend.list_rights(sid)) != baseline | added:
            raise RuntimeError("Política do controlador diverge da matriz.")
        backend.run_case(controller, case=case, report=report)
    except BaseException as exc:
        failure = exc
        report["trial_failure_type"] = type(exc).__name__
    try:
        if backend.confirm_stopped() is not True:
            raise RuntimeError("Término da sessão não confirmado. Reversão e exclusão bloqueadas.")
        report["processes_stopped"] = True
        if baseline is not None:
            current = frozenset(backend.list_rights(sid))
            remove = current & added
            if remove:
                backend.remove_rights(sid, remove)
            if frozenset(backend.list_rights(sid)) != baseline:
                raise RuntimeError("Reversão da política não confirmada.")
            report.update(rights_restored=True, rights_removed=sorted(remove))
        backend.delete_controller(controller)
        report["controller_deleted"] = True
    except BaseException as exc:
        report["rollback_failure_type"] = type(exc).__name__
        if failure is not None:
            raise exc from failure
        raise
    if failure is not None:
        raise failure


def _validate_process(backend, process, *, expected_sid, other_sid):
    kernel, adv = backend._k32, backend._adv
    kernel.GetProcessId.argtypes = [wt.HANDLE]
    kernel.GetProcessId.restype = wt.DWORD
    handle = process.process_handle
    if (
        not handle or kernel.GetProcessId(handle) != process.pid
        or backend._get_creation_time(handle) != process.creation_time_100ns
        or kernel.WaitForSingleObject(handle, 0) != 258
    ):
        raise PermissionError("Instância retida divergente ou encerrada.")
    token = wt.HANDLE()
    if not adv.OpenProcessToken(handle, 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        validate_launcher_identity(inspect_primary_token(token.value), expected_sid=expected_sid,
                                   controller_sid=other_sid)
    finally:
        kernel.CloseHandle(token)


def deliver_launcher_handoff(backend, *, state, launcher, controller, identities, private_input):
    """Duplica somente consulta e sincronização e entrega o valor pela entrada privada.

    O controlador deve estar bloqueado aguardando a entrada. O chamador retém
    os handles de ambos os processos e confirma seu término ao sair.
    """
    assert_operational_entrypoint_locked()
    if (
        identities.provisioner_sid != state.collector_account.user_sid
        or identities.launcher_sid != state.launcher_account.user_sid
        or launcher.pid == controller.pid
    ):
        raise PermissionError("Os papéis do handoff não correspondem à sessão.")
    _validate_process(backend, launcher, expected_sid=identities.launcher_sid, other_sid=identities.controller_sid)
    _validate_process(backend, controller, expected_sid=identities.controller_sid, other_sid=identities.launcher_sid)
    kernel = backend._k32
    duplicate = wt.HANDLE()
    query_and_synchronize = 0x00101000
    if not kernel.DuplicateHandle(
        kernel.GetCurrentProcess(), launcher.process_handle, controller.process_handle,
        ctypes.byref(duplicate), query_and_synchronize, False, 0,
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    payload = {
        "host_session_id": state.host_session_id,
        "guid": state.guid,
        "launch_id": state.launch_id,
        "controller_sid": identities.controller_sid,
        "launcher_process_handle": duplicate.value,
        "launcher_pid": launcher.pid,
        "launcher_creation_time_100ns": launcher.creation_time_100ns,
    }
    data = json.dumps(payload, ensure_ascii=True).encode("ascii") + b"\n"
    if private_input.write(data) != len(data):
        raise OSError("A entrega privada do handoff ficou incompleta.")
    private_input.flush()
