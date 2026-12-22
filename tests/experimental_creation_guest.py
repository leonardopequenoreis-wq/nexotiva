# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Liga prova suspensa ao token do processo lançador retido na sessão descartável.

Não é CLI nem faz limpeza; o chamador deve tratar diagnóstico e contenção.
"""

import ctypes
import json
import os
from contextlib import contextmanager
from ctypes import wintypes as wt
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from uuid import uuid4

from tests.controller_provisioning_identity import (
    ProvisioningIdentities,
    read_current_windows_identity,
)
from tests.experimental_child_environment import environment_arguments, observe_environment
from tests.experimental_creation_probe import ProbeContainmentError, run_suspended_creation_probe
from tests.experimental_launcher_creation import (
    create_suspended_appcontainer_from_token,
    create_suspended_standard_from_token,
)
from tests.experimental_launcher_token import inspect_primary_token, validate_launcher_identity
from tests.experimental_object_access import (
    _open_fixture_objects,
    decode_live_access,
    live_access_arguments,
    measure_dacl_access,
    verify_live_access_roles,
)
from tests.experimental_process_security import (
    controller_object_security,
    verify_controller_object_security,
)
from tests.experimental_profile_diagnostic import collect_profile_contexts, trace_controls
from tests.synthetic_appcontainer_controller import (
    RealWin32ControllerBackend,
    assert_operational_entrypoint_locked,
    assert_report_outside_disposable_root,
    build_confined_bootstrap_child_env,
)


@dataclass(frozen=True)
class LauncherHandoff:
    controller_sid: str
    process_handle: int
    pid: int
    creation_time_100ns: int


class ProfileCleanupUnconfirmed(RuntimeError):
    """O perfil criado pelo controlador ainda pode existir."""


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
        ("heap_id", ctypes.c_size_t), ("module_id", wt.DWORD), ("threads", wt.DWORD),
        ("parent_pid", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
        ("image", wt.WCHAR * 260),
    ]


def _observe_parent_pid(kernel, child_pid):
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = [wt.DWORD, wt.DWORD]
    snapshot.restype = wt.HANDLE
    first, next_entry = kernel.Process32FirstW, kernel.Process32NextW
    for read in (first, next_entry):
        read.argtypes = [wt.HANDLE, ctypes.POINTER(_ProcessEntry)]
        read.restype = wt.BOOL
    handle = snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        found = first(handle, ctypes.byref(entry))
        while found:
            if entry.pid == child_pid:
                return entry.parent_pid
            found = next_entry(handle, ctypes.byref(entry))
        error = ctypes.get_last_error()
        if error != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(error)
        raise RuntimeError("Filho suspenso ausente da lista de processos do Windows.")
    finally:
        kernel.CloseHandle(handle)


def create_exclusive_profile(backend, name):
    """Aceita apenas criação nova e converte o SID retornado."""
    ptr = ctypes.c_void_p()
    hr = int(backend._userenv.CreateAppContainerProfile(name, "COOPERA teste", "Perfil descartável", None, 0,
                                                         ctypes.byref(ptr)))
    if hr & 0xFFFFFFFF == 0x800700B7:
        raise FileExistsError("Perfil do controlador já existe.")
    if hr != 0:
        raise OSError(f"CreateAppContainerProfile HRESULT=0x{hr & 0xffffffff:08X}")
    try:
        sid_text = wt.LPWSTR()
        if not ptr or not backend._adv.ConvertSidToStringSidW(ptr, ctypes.byref(sid_text)):
            raise ValueError("SID de perfil recém-criado indisponível.")
        try:
            if not sid_text.value:
                raise ValueError("SID de perfil recém-criado vazio.")
            return str(sid_text.value)
        finally:
            backend._k32.LocalFree(sid_text)
    except BaseException as exc:
        try:
            backend.delete_appcontainer(name)
        except BaseException as cleanup:
            raise ProfileCleanupUnconfirmed("Exclusão do perfil recém-criado não confirmada.") from cleanup
        raise exc
    finally:
        if ptr:
            backend._adv.FreeSid(ptr)


def run_controller_profile_probe(backend, *, profile_name, expected_sid, evidence, probe):
    sid = backend.create_exclusive_profile(profile_name)
    evidence.update(created=True, sid_matches=(sid == expected_sid), deleted=False)
    contained = True
    try:
        if sid != expected_sid:
            raise ValueError("SID do perfil do controlador diverge do SID do lançador.")
        return probe()
    except ProbeContainmentError:
        contained = False
        raise
    finally:
        if contained:
            try:
                backend.delete_appcontainer(profile_name)
                evidence["deleted"] = True
            except BaseException as exc:
                raise ProfileCleanupUnconfirmed("Exclusão do perfil não confirmada.") from exc


@contextmanager
def _retained_launcher_token(launcher_backend, *, handoff=None):
    if handoff is None:
        launcher_backend._ensure_launcher_worker_rpc()
        handle = launcher_backend._launcher_proc_handle
    else:
        handle = handoff.process_handle
        kernel = launcher_backend._k32
        kernel.GetProcessId.argtypes = [wt.HANDLE]
        kernel.GetProcessId.restype = wt.DWORD
        if (
            kernel.GetProcessId(handle) != handoff.pid
            or launcher_backend._get_creation_time(handle) != handoff.creation_time_100ns
        ):
            raise PermissionError("O handle não corresponde à instância retida do lançador.")

    def require_live_launcher():
        if not handle or launcher_backend._k32.WaitForSingleObject(handle, 0) != 258:
            raise RuntimeError("Instância retida do lançador não está ativa.")

    require_live_launcher()
    token = wt.HANDLE()
    if not launcher_backend._adv.OpenProcessToken(handle, 0x000B, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield token.value, require_live_launcher
    finally:
        launcher_backend._k32.CloseHandle(token)


def _require_independent_controller(local_backend, identities):
    sid, elevated, confined, _ = read_current_windows_identity()
    identities.require_key_owner(sid, elevated=elevated, appcontainer=confined)
    token = wt.HANDLE()
    if not local_backend._adv.OpenProcessToken(local_backend._k32.GetCurrentProcess(), 0x0008,
                                               ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        validate_launcher_identity(
            inspect_primary_token(token.value),
            expected_sid=identities.controller_sid,
            controller_sid=identities.provisioner_sid,
        )
    finally:
        local_backend._k32.CloseHandle(token)


def run_independent_t1(state, launcher_backend, *, provisioner_sid, handoff, evidence):
    """Mede a identidade da thread sem criar filho ou alterar direitos."""
    assert_operational_entrypoint_locked()
    identities = ProvisioningIdentities(provisioner_sid, handoff.controller_sid, state.launcher_account.user_sid)
    local_backend = RealWin32ControllerBackend(direct_mode=True)
    _require_independent_controller(local_backend, identities)
    evidence.update(controller_sid=identities.controller_sid, launcher_sid=identities.launcher_sid)
    evidence["profile_contexts"] = {}
    with _retained_launcher_token(launcher_backend, handoff=handoff) as (token, require_live_launcher):
        require_live_launcher()
        collect_profile_contexts(
            local_backend, token, appcontainer_sid=state.appcontainer_sid,
            launcher_sid=identities.launcher_sid, controller_sid=identities.controller_sid,
            report=evidence["profile_contexts"], measure_profile=False,
        )
    return evidence


def run_independent_pipe(state, backend, *, provisioner_sid, handoff, evidence):
    from tests.experimental_pipe_server import receive_from_retained_launcher, session_pipe_name

    assert_operational_entrypoint_locked()
    identities = ProvisioningIdentities(provisioner_sid, handoff.controller_sid, state.launcher_account.user_sid)
    _require_independent_controller(backend, identities)
    evidence.update(controller_sid=identities.controller_sid, launcher_sid=identities.launcher_sid,
                    launcher_pid=handoff.pid, launch_id=state.launch_id, authenticated=False)
    backend._k32.GetProcessId.argtypes = [wt.HANDLE]
    backend._k32.GetProcessId.restype = wt.DWORD
    if (backend._k32.GetProcessId(handoff.process_handle) != handoff.pid
            or backend._get_creation_time(handoff.process_handle) != handoff.creation_time_100ns):
        raise PermissionError("A instância retida diverge do handoff.")
    request = receive_from_retained_launcher(
        session_pipe_name(state.launch_id), controller_sid=identities.controller_sid,
        launcher_sid=identities.launcher_sid, launcher_handle=handoff.process_handle, timeout_ms=15000,
    )
    if request != b"authorize-v1":
        raise PermissionError("Pedido experimental desconhecido.")
    evidence["authenticated"] = True


def run_independent_guest_creation_pair(
    state, launcher_backend, *, provisioner_sid, limits, evidence, handoff=None, measure_environment=False,
    measure_access=False,
):
    """Prova interna para sessão vinculada por um chamador confiável.

    O chamador detém a instância do lançador e responde pela contenção em caso
    de ProbeContainmentError. As entradas não são dados de uma solicitação RPC.
    """
    assert_operational_entrypoint_locked()
    controller_sid = state.collector_account.user_sid if handoff is None else handoff.controller_sid
    identities = ProvisioningIdentities(provisioner_sid, controller_sid, state.launcher_account.user_sid)
    local_backend = RealWin32ControllerBackend(direct_mode=True)
    _require_independent_controller(local_backend, identities)
    evidence.update(controller_sid=identities.controller_sid, launcher_sid=identities.launcher_sid)
    evidence["control"] = {"status": "NOT_EXECUTED"}
    evidence["appcontainer"] = {"status": "NOT_EXECUTED"}
    sentinels = state.sentinels
    options = {
        "expected_launcher_sid": identities.launcher_sid,
        "executable": str(sentinels.runtime_python_exe),
        "arguments": ["-I", "-S", "-B", "-c", "pass"],
        "working_directory": str(sentinels.authorized_temp_dir),
        "environment": build_confined_bootstrap_child_env(sentinels),
    }
    if measure_environment:
        options["arguments"] = environment_arguments(sentinels.authorized_temp_dir, normalize=True)

    def create_job(job_limits, *, name=None):
        with controller_object_security(controller_sid=identities.controller_sid,
                                        launcher_sid=identities.launcher_sid) as (attrs, _):
            return local_backend.create_job(job_limits, local_security_attributes=ctypes.byref(attrs),
                                            local_name=name)

    token_context = (
        _retained_launcher_token(launcher_backend) if handoff is None
        else _retained_launcher_token(launcher_backend, handoff=handoff)
    )
    with token_context as (token, require_live_launcher):
        for phase, factory, extra in (
            ("control", create_suspended_standard_from_token, {}),
            ("appcontainer", create_suspended_appcontainer_from_token, {"appcontainer_sid": state.appcontainer_sid}),
        ):
            phase_report = evidence[phase]
            job_name = f"Global\\CooperaObjectProbe-{uuid4().hex}" if measure_access else None

            def create(factory=factory, extra=extra, phase_report=phase_report):
                require_live_launcher()
                if extra:
                    import winreg

                    phase_report["paths"] = {
                        "executable_exists": Path(options["executable"]).is_file(),
                        "working_directory_exists": Path(options["working_directory"]).is_dir(),
                    }
                    try:
                        with winreg.OpenKey(winreg.HKEY_USERS, identities.launcher_sid):
                            phase_report["paths"]["launcher_profile_hive_loaded"] = True
                    except OSError as exc:
                        phase_report["paths"]["launcher_profile_hive_loaded"] = False if exc.winerror == 2 else None
                        phase_report["paths"]["profile_query_winerror"] = exc.winerror
                    phase_report["profile_contexts"] = {}
                    collect_profile_contexts(
                        local_backend, token, appcontainer_sid=state.appcontainer_sid,
                        launcher_sid=identities.launcher_sid, controller_sid=identities.controller_sid,
                        report=phase_report["profile_contexts"],
                    )
                    phase_report["native_calls"] = []
                    phase_report["trace_controls"] = trace_controls()
                    extra = {**extra, "native_calls": phase_report["native_calls"]}
                return factory(token, **options, **extra)

            def verify_objects(child, job, phase_report=phase_report, extra=extra, job_name=job_name):
                confined = bool(extra)
                parent_pid = _observe_parent_pid(local_backend._k32, child.pid)
                phase_report["process_parent"] = {"child_pid": child.pid, "parent_pid": parent_pid}
                if parent_pid != os.getpid():
                    raise PermissionError("O processo pai observado diverge do controlador.")
                verify_controller_object_security(child, job, controller_sid=identities.controller_sid)
                phase_report["dacl_access"] = {}
                measure_dacl_access(
                    local_backend, child, job, launcher_token=token,
                    report=phase_report["dacl_access"], confined=confined,
                )
                if measure_environment:
                    phase_report["environment"] = {}
                    observe_environment(local_backend, child, phase_report["environment"])
                if measure_access:
                    live = phase_report["live_access"] = {}
                    kernel = local_backend._k32
                    kernel.GetThreadId.argtypes = [wt.HANDLE]
                    kernel.GetThreadId.restype = wt.DWORD
                    tid = kernel.GetThreadId(child.thread_handle)
                    if not tid:
                        raise ctypes.WinError(ctypes.get_last_error())
                    live["controller"] = decode_live_access(_open_fixture_objects(child.pid, tid, job_name))
                    args = live_access_arguments(child.pid, tid, job_name)
                    observers = [("launcher", create_suspended_standard_from_token, {})]
                    if confined:
                        observers.append(("appcontainer", create_suspended_appcontainer_from_token, extra))
                    for role, observer_factory, observer_extra in observers:
                        def collect(observer, _job, role=role):
                            local_backend.resume_thread(observer.thread_handle)
                            stopped, code = local_backend.wait_process_terminated(observer.process_handle, 5000)
                            live[role] = decode_live_access(code) if stopped else None

                        require_live_launcher()
                        run_suspended_creation_probe(
                            local_backend, limits=limits,
                            create=partial(observer_factory, token, **{**options, "arguments": args},
                                           **observer_extra),
                            verify_objects=collect, create_job=create_job,
                        )

            try:
                result = run_suspended_creation_probe(
                    local_backend, limits=limits, create=create,
                    create_job=partial(create_job, name=job_name), verify_objects=verify_objects,
                )
            except BaseException as exc:
                phase_report.update({
                    "status": "CONTAINMENT_UNCONFIRMED" if isinstance(exc, ProbeContainmentError) else "FAILED",
                    "failure_type": type(exc).__name__, "winerror": getattr(exc, "winerror", None),
                })
                raise
            phase_report.update(status="COMPLETED", result=result)
    if measure_environment and any(
        evidence[phase]["environment"]["status"] != "PASSED" for phase in ("control", "appcontainer")
    ):
        raise RuntimeError("A prova de ambiente encontrou divergência ou ficou inconclusiva.")
    if measure_access:
        for phase in ("control", "appcontainer"):
            verify_live_access_roles(evidence[phase]["live_access"], confined=phase == "appcontainer")
    return evidence


def run_guest_creation_probe(state, launcher_backend, *, limits, diagnostic=None):
    """Coordena a prova histórica. O chamador retém a instância do lançador."""
    if state.launcher_account is None or not state.launcher_account.user_sid:
        raise ValueError("Identidade do lançador indisponível.")
    with _retained_launcher_token(launcher_backend) as (token, require_live_launcher):
        local_backend = RealWin32ControllerBackend(direct_mode=True)
        sentinels = state.sentinels

        def create():
            require_live_launcher()
            if diagnostic is not None:
                import winreg

                sid = state.launcher_account.user_sid
                diagnostic["executable_exists"] = Path(sentinels.runtime_python_exe).is_file()
                diagnostic["working_directory_exists"] = Path(sentinels.authorized_temp_dir).is_dir()
                try:
                    with winreg.OpenKey(winreg.HKEY_USERS, sid):
                        diagnostic["launcher_profile_hive_loaded"] = True
                except FileNotFoundError:
                    diagnostic["launcher_profile_hive_loaded"] = False
                except OSError as exc:
                    diagnostic["launcher_profile_hive_loaded"] = None
                    diagnostic["profile_query_winerror"] = exc.winerror
            return create_suspended_appcontainer_from_token(
                token, expected_launcher_sid=state.launcher_account.user_sid,
                appcontainer_sid=state.appcontainer_sid, executable=str(sentinels.runtime_python_exe),
                arguments=["-I", "-S", "-B", "-c", "pass"],
                working_directory=str(sentinels.authorized_temp_dir),
                environment=build_confined_bootstrap_child_env(sentinels),
            )

        return run_suspended_creation_probe(local_backend, limits=limits, create=create)


def run_guest_probe_with_diagnostic(
    state, launcher_backend, *, limits, report_path: Path, provisioner_sid=None, handoff=None, controller_profile=False,
    measure_environment=False,
    measure_access=False,
):
    """Escreve diagnóstico exclusivo sem credenciais nem valores de handles.

    A exceção de contenção é relançada; o chamador mantém o processo vivo e os
    handles, e não executa limpeza automática enquanto não houver contenção.
    """
    assert_operational_entrypoint_locked()
    if handoff is not None and provisioner_sid is None:
        raise ValueError("Handoff independente exige a identidade do provisionador.")
    assert_report_outside_disposable_root(report_path, state.disposable_root)
    with report_path.open("x", encoding="utf-8") as output:
        report = {
            "schema_version": "coopera.b01r.experimental_controller_creation_probe.v1",
            "host_session_id": state.host_session_id,
            "session_guid": state.guid,
            "operational_entrypoint_locked": True,
            "status": "IN_PROGRESS",
        }
        failure = None
        before_creation = {}
        try:
            if provisioner_sid is None:
                report["result"] = run_guest_creation_probe(
                    state, launcher_backend, limits=limits, diagnostic=before_creation,
                )
            else:
                report["independent_creation"] = {}
                def pair():
                    return run_independent_guest_creation_pair(
                        state, launcher_backend, limits=limits, provisioner_sid=provisioner_sid,
                        evidence=report["independent_creation"], handoff=handoff,
                        measure_environment=measure_environment,
                        measure_access=measure_access,
                    )

                if controller_profile:
                    from types import SimpleNamespace

                    local = RealWin32ControllerBackend(direct_mode=True)
                    if handoff is None:
                        raise ValueError("Perfil do controlador exige handoff independente.")
                    identities = ProvisioningIdentities(provisioner_sid, handoff.controller_sid,
                                                        state.launcher_account.user_sid)
                    _require_independent_controller(local, identities)
                    adapter = SimpleNamespace(
                        create_exclusive_profile=lambda name: create_exclusive_profile(local, name),
                        delete_appcontainer=local.delete_appcontainer,
                    )
                    report["controller_profile"] = {}
                    run_controller_profile_probe(
                        adapter, profile_name=state.appcontainer_name, expected_sid=state.appcontainer_sid,
                        evidence=report["controller_profile"], probe=pair,
                    )
                else:
                    pair()
            report["status"] = "COMPLETED"
        except BaseException as exc:
            failure = exc
            report["status"] = (
                "CONTAINMENT_UNCONFIRMED" if isinstance(exc, (ProbeContainmentError, ProfileCleanupUnconfirmed))
                else "FAILED"
            )
            report["failure_type"] = type(exc).__name__
            report["winerror"] = getattr(exc, "winerror", None)
        report["before_creation"] = before_creation
        try:
            json.dump(report, output, indent=2, ensure_ascii=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        except Exception as exc:
            if failure is not None:
                failure.add_note(f"Não foi possível preservar o diagnóstico: {type(exc).__name__}.")
                raise failure from exc
            raise
        if failure is not None:
            raise failure
    return report


def finish_guest_probe(report, launcher_backend, *, cleanup):
    """Permite limpeza somente após prova completa e término limpo do lançador."""
    if report.get("status") != "COMPLETED" or report.get("result") != {
        "created": True, "assigned": True, "verified": True, "terminated": True, "job_empty": True,
    }:
        raise RuntimeError("Limpeza bloqueada: prova incompleta.")
    evidence = launcher_backend.confirm_and_close_launcher_session()
    if not evidence.terminated_observed_on_open_handle or evidence.exit_code != 0:
        raise RuntimeError("Limpeza bloqueada: término do lançador não confirmado.")
    cleanup()
    return evidence


def run_guest_probe_lifecycle(state, launcher_backend, *, limits, report_path: Path, cleanup):
    """Coordena prova e diagnóstico antes de permitir encerramento e limpeza.

    Propaga falhas sem limpeza automática. O dono do processo deve manter os
    handles e tratar ProbeContainmentError antes de encerrar o chamador.
    """
    report = run_guest_probe_with_diagnostic(state, launcher_backend, limits=limits, report_path=report_path)
    finish_guest_probe(report, launcher_backend, cleanup=cleanup)
    return report
