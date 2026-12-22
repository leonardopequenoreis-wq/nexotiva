# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Provisionador do caso aprovado para um convidado já preparado."""

import argparse
import ctypes
import json
import os
import struct
import threading
from contextlib import ExitStack
from ctypes import wintypes as wt
from pathlib import Path
from types import SimpleNamespace

from tests.controller_provisioning_identity import ProvisioningIdentities
from tests.experimental_authority_provisioner import (
    ASSIGN,
    CASE_RIGHTS,
    QUOTA,
    deliver_launcher_handoff,
    run_disposable_case,
)
from tests.experimental_authority_windows_policy import WindowsDisposableAccounts
from tests.experimental_creation_entry import load_prepared_guest_session
from tests.experimental_integrated_launch import prepare_chain_access, recheck_cng_receipt
from tests.experimental_object_access import verify_live_access_roles
from tests.synthetic_appcontainer_controller import (
    RealWin32ControllerBackend,
    assert_no_external_authority_override_env,
    assert_operational_entrypoint_locked,
    build_confined_child_env,
)

CHAIN_CASES = {"PA-chain": None, "PA-chain-collision": "collision", "PA-chain-tampered": "receipt",
               "PA-chain-cng": "cng"}


def controller_arguments(case):
    if case not in CASE_RIGHTS:
        raise ValueError("Caso de autoridade inválido.")
    if case == "T1":
        return ["--independent", "--t1"]
    if case == "T-pipe":
        return ["--independent", "--measure-pipe"]
    if case in CHAIN_CASES:
        fault = CHAIN_CASES[case]
        return ["--independent", "--measure-chain", *(("--chain-fault", fault) if fault else ())]
    if case == "PA-environment":
        return ["--independent", "--controller-profile", "--measure-environment"]
    if case == "PA-access":
        return ["--independent", "--controller-profile", "--measure-access"]
    return ["--independent", "--controller-profile"] if case.endswith("-profile") else ["--independent"]


def _observe_privileges(backend, process):
    token = wt.HANDLE()
    if not backend._adv.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = backend._get_token_var(token.value, 3)  # TokenPrivileges
        raw = bytes(info) if info is not None else b""
        if len(raw) < 4:
            raise RuntimeError("Privilégios do novo logon indisponíveis.")
        count = struct.unpack_from("<I", raw)[0]
        if count > (len(raw) - 4) // 12:
            raise RuntimeError("Lista de privilégios do novo logon truncada.")
        present = {(low, high): flags for low, high, flags in struct.iter_unpack("<IiI", raw[4:4 + count * 12])}
        lookup = backend._adv.LookupPrivilegeValueW
        lookup.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPVOID]
        lookup.restype = wt.BOOL
        result = {}
        for name in (QUOTA, ASSIGN, "SeImpersonatePrivilege"):
            luid = ctypes.create_string_buffer(8)
            if not lookup(None, name, luid):
                raise ctypes.WinError(ctypes.get_last_error())
            value = present.get(struct.unpack("<Ii", luid))
            result[name] = {"present": value is not None, "enabled": None if value is None else bool(value & 2)}
        return result
    finally:
        backend._k32.CloseHandle(token)


def verify_case_report(data, *, state, controller_sid, controller_pid):
    expected = {"created": True, "assigned": True, "verified": True, "terminated": True, "job_empty": True}
    if (
        data.get("host_session_id") != state.host_session_id or data.get("session_guid") != state.guid
        or data.get("operational_entrypoint_locked") is not True or data.get("status") != "COMPLETED"
    ):
        raise ValueError("Resultado da etapa independente sem vínculo com a sessão.")
    pair = data.get("independent_creation", {})
    if pair.get("controller_sid") != controller_sid or pair.get("launcher_sid") != state.launcher_account.user_sid:
        raise ValueError("Resultado da etapa independente com identidade divergente.")
    for phase in ("control", "appcontainer"):
        observed = pair.get(phase, {})
        if observed.get("status") != "COMPLETED" or observed.get("result") != expected:
            raise ValueError("Relatório de criação ou contenção incompleto.")
        parent = observed.get("process_parent", {})
        child_pid = parent.get("child_pid")
        if type(child_pid) is not int or child_pid <= 0 or child_pid == controller_pid or (
            parent.get("parent_pid") != controller_pid
        ):
            raise ValueError("Processo pai divergente ou ausente no relatório.")


def verify_pipe_report(data, *, state, controller_sid, launcher_pid):
    expected = {"controller_sid": controller_sid, "launcher_sid": state.launcher_account.user_sid,
                "launcher_pid": launcher_pid, "launch_id": state.launch_id, "authenticated": True}
    if (
        data.get("host_session_id") != state.host_session_id or data.get("session_guid") != state.guid
        or data.get("operational_entrypoint_locked") is not True or data.get("status") != "COMPLETED"
        or data.get("pipe") != expected
    ):
        raise ValueError("Relatório do canal fora da sessão ou lançador divergente.")


def verify_t1_report(data, *, state, controller_sid):
    if (
        data.get("host_session_id") != state.host_session_id or data.get("session_guid") != state.guid
        or data.get("operational_entrypoint_locked") is not True or data.get("status") != "COMPLETED"
    ):
        raise ValueError("Resultado T1 sem vínculo com a sessão.")
    measurement = data.get("t1", {})
    if (measurement.get("controller_sid") != controller_sid
            or measurement.get("launcher_sid") != state.launcher_account.user_sid):
        raise ValueError("Resultado T1 com identidade divergente.")
    if measurement.get("profile_contexts", {}).get("identity_restore") != "CONFIRMED":
        raise ValueError("Restauração da identidade T1 não confirmada.")


def verify_chain_report(data, *, state, controller_sid, controller_pid, launcher_pid, fault=None):
    if (
        data.get("host_session_id") != state.host_session_id or data.get("session_guid") != state.guid
        or data.get("operational_entrypoint_locked") is not True or data.get("status") != "COMPLETED"
    ):
        raise ValueError("Relatório integrado de outra sessão ou incompleto.")
    chain = data.get("chain", {})
    expected = {"controller_sid": controller_sid, "controller_pid": controller_pid, "parent_pid": controller_pid,
                "launcher_sid": state.launcher_account.user_sid, "launcher_pid": launcher_pid,
                "launch_id": state.launch_id, "scenario": fault or "valid"}
    if any(chain.get(key) != value for key, value in expected.items()) or not all(
        chain.get(key) is True for key in ("launcher_authenticated", "consumed", "replay_rejected")
    ):
        raise ValueError("Identidade ou autorização da cadeia divergente.")
    if fault == "collision":
        expected_result = {"collision_rejected": True, "resumed": False}
    elif fault == "receipt":
        expected_result = {"tamper_rejected": True, "receipt_verified": False, "bootstrap_accepted": False}
    else:
        expected_result = {"resumed": True, "bootstrap_accepted": True, "receipt_verified": True,
                           "bootstrap_exit_code": 0}
    if any(chain.get(key) != value for key, value in expected_result.items()):
        raise ValueError("Resultado da prova integrada divergente do caso.")
    if fault == "cng" and not all(
        chain.get("cng", {}).get(key) is True
        for key in ("non_exportable_policy_checked", "receipt_verified", "cross_domain_rejected", "key_deleted")
    ):
        raise ValueError("Resultado da prova CNG incompleto.")
    if chain.get("containment") != dict.fromkeys(("created", "assigned", "verified", "terminated", "job_empty"), True):
        raise ValueError("Contenção do lançamento integrado incompleta.")
    if chain.get("controller_profile") != {"created": True, "sid_matches": True, "deleted": True}:
        raise ValueError("Limpeza do perfil integrado incompleta.")


class GuestTrialRunner:
    def __init__(self, state, backend):
        self.state = state
        self.backend = backend
        self.launcher = None
        self.controller = None
        self.spawn_uncertain = False

    def run_case(self, account, *, case, report):
        import msvcrt

        b, state = self.backend, self.state
        creds = b._load_launcher_creds()
        if not creds or any(creds.get(key) != expected for key, expected in (
            ("created_by_session", True), ("session_guid", state.guid),
            ("username", state.launcher_account.username), ("user_sid", state.launcher_account.user_sid),
            ("collector_user_sid", state.collector_account.user_sid),
        )):
            raise PermissionError("O lançador provisionado não pertence à sessão.")
        self.spawn_uncertain = True
        b._ensure_launcher_worker_rpc()
        self.spawn_uncertain = False
        launcher_handle = b._launcher_proc_handle
        self.launcher = SimpleNamespace(
            process_handle=launcher_handle, pid=b._launcher_rpc_pid,
            creation_time_100ns=b._get_creation_time(launcher_handle),
        )
        if case not in ("T1", "T-pipe"):
            observation = b._rpc_call(
                "observe_appcontainer_profile", appcontainer_sid=state.appcontainer_sid,
                launcher_sid=state.launcher_account.user_sid,
            )
            if observation.get("pid") != self.launcher.pid or observation.get("user_sid") != state.launcher_account.user_sid:
                raise PermissionError("A observação do perfil não corresponde ao processo retido.")
            report["launcher_process_profile"] = observation
        identities = ProvisioningIdentities(state.collector_account.user_sid, account.sid, state.launcher_account.user_sid)
        if case in CHAIN_CASES:
            prepare_chain_access(state, b, controller_sid=account.sid, fault=CHAIN_CASES[case])
        with ExitStack() as cleanup:
            reader, writer = os.pipe()
            cleanup.callback(os.close, reader)
            output = cleanup.enter_context(open(os.devnull, "wb"))
            # O processo controlador recebe a entrada privada e nada de saída do Host é herdado.
            for fd in (reader, output.fileno()):
                os.set_inheritable(fd, True)
            stdin = cleanup.enter_context(os.fdopen(writer, "wb", buffering=0))
            self.spawn_uncertain = True
            self.controller = b._spawn_with_logon(
                username=account.username, password=account.password,
                cmd=[
                    "C:/pkg/python/python.exe", "-I", "-S", "-B", "-c",
                    "import sys; sys.path.insert(0, 'C:/pkg/repo'); "
                    "from tests.experimental_creation_entry import main; "
                    + f"raise SystemExit(main({controller_arguments(case)!r}))",
                ],
                env=build_confined_child_env(state.sentinels), cwd=Path("C:/pkg/repo"),
                stdio=(msvcrt.get_osfhandle(reader), msvcrt.get_osfhandle(output.fileno()),
                       msvcrt.get_osfhandle(output.fileno())),
            )
            self.spawn_uncertain = False
            privileges = _observe_privileges(b, self.controller.process_handle)
            report["controller_logon_privileges"] = privileges
            if any(not privileges[name]["present"] for name in CASE_RIGHTS[case]):
                raise PermissionError("O novo logon não contém os privilégios autorizados para este caso.")
            deliver_launcher_handoff(
                b, state=state, launcher=self.launcher, controller=self.controller,
                identities=identities, private_input=stdin,
            )
            stdin.close()
            send_failure = None
            if case == "T-pipe" or case in CHAIN_CASES:
                try:
                    sent = b._rpc_call("send_experimental_authorization", launch_id=state.launch_id)
                    if sent is not True:
                        raise RuntimeError("O lançador não confirmou o envio.")
                except Exception as exc:
                    send_failure = exc
                    report["pipe_send_failure_type"] = type(exc).__name__
            stopped, code = b._wait_local_process_terminated(self.controller.process_handle, 90_000)
            report.update(controller_terminated=stopped, controller_exit_code=code)
            if send_failure is not None:
                raise send_failure
            if not stopped or code != 0:
                raise RuntimeError("A etapa independente terminou com falha ou ficou inconclusiva.")
            report_name = {"T1": "independent-t1.json", "T-pipe": "independent-pipe.json",
                           **dict.fromkeys(CHAIN_CASES, "independent-chain.json")}.get(
                case, "independent-creation-probe.json",
            )
            report_path = Path("C:/out") / report_name
            with Path(report_path).open("rb") as result:
                raw = result.read(65537)
            if len(raw) > 65536:
                raise ValueError("Relatório da etapa independente excede o limite.")
            if case == "T1":
                verify_t1_report(json.loads(raw), state=state, controller_sid=account.sid)
            elif case == "T-pipe":
                verify_pipe_report(json.loads(raw), state=state, controller_sid=account.sid,
                                   launcher_pid=self.launcher.pid)
            elif case in CHAIN_CASES:
                data = json.loads(raw)
                verify_chain_report(data, state=state, controller_sid=account.sid,
                                    controller_pid=self.controller.pid, launcher_pid=self.launcher.pid,
                                    fault=CHAIN_CASES[case])
                if case == "PA-chain-cng":
                    recheck_cng_receipt(state, data["chain"])
                    report["cng_receipt_rechecked"] = True
            else:
                data = json.loads(raw)
                verify_case_report(data, state=state, controller_sid=account.sid,
                                   controller_pid=self.controller.pid)
                if case == "PA-environment":
                    for phase in ("control", "appcontainer"):
                        env = data["independent_creation"][phase].get("environment", {})
                        if env.get("status") != "PASSED" or "startup_matches" not in env:
                            raise ValueError("Medição do ambiente ausente ou incompleta.")
                if case == "PA-access":
                    for phase in ("control", "appcontainer"):
                        verify_live_access_roles(data["independent_creation"][phase].get("live_access", {}),
                                                 confined=phase == "appcontainer")
            report["independent_report_verified"] = True

    def confirm_stopped(self):
        b = self.backend
        if self.spawn_uncertain:
            return False
        if self.controller is not None:
            stopped, _ = b._wait_local_process_terminated(self.controller.process_handle, 5000)
            if not stopped:
                return False
            b._close_local_handle(self.controller.thread_handle)
            b._close_local_handle(self.controller.process_handle)
            self.controller = None
        if b._launcher_proc_handle:
            evidence = b.confirm_and_close_launcher_session()
            return evidence.terminated_observed_on_open_handle
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASE_RIGHTS, required=True)
    args = parser.parse_args()
    assert_operational_entrypoint_locked()
    assert_no_external_authority_override_env()
    if os.name != "nt" or Path(__file__).absolute() != Path("C:/pkg/repo/tests/experimental_authority_guest_runner.py"):
        raise PermissionError("O provisionador só pode operar na área fixa do convidado de ensaio.")
    _, state, _ = load_prepared_guest_session(staged_only=args.case in CHAIN_CASES)
    backend = RealWin32ControllerBackend()
    runner = GuestTrialRunner(state, backend)
    policy = WindowsDisposableAccounts(state, backend, runner)
    backend.bind_session_workspace(state)
    report_path = Path("C:/out/authority-provisioner.json")
    report = {"host_session_id": state.host_session_id, "session_guid": state.guid, "case": args.case}
    failure = None
    with report_path.open("x", encoding="utf-8") as output:
        try:
            run_disposable_case(
                policy, session_guid=state.guid, provisioner_sid=state.collector_account.user_sid,
                launcher_sid=state.launcher_account.user_sid, case=args.case, report=report,
            )
        except BaseException as exc:
            report["failure_type"] = type(exc).__name__
            failure = exc
        json.dump(report, output, indent=2)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    if report.get("rollback_failure_type") and not report.get("processes_stopped"):
        print("CONTAINMENT_UNCONFIRMED: mantenha a instância do Sandbox aberta para revisão.", flush=True)
        threading.Event().wait()
    if failure is not None:
        raise failure
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
