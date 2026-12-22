# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressão focada com duplos no Host para o controlador sintético AppContainer + Job Object (B0.1-R)."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

import tests.synthetic_appcontainer_controller as ctrl_mod
from tests.bootstrap_context import TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED
from tests.synthetic_appcontainer_controller import (
    _EXPLICIT_ACCESS_W,
    _JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    _SECURITY_CAPABILITIES,
    _STANDALONE_CHILD_PROBE_SCRIPT,
    _STARTUPINFOEXW,
    CHILD_ALLOWED_ENV_VARS,
    PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
    REQUIRED_SANDBOX_PACKAGE_REPO_FILES,
    STANDARD_LAUNCHER_USERNAME_PREFIX,
    ControllerPrototypeError,
    DisposableSentinelPaths,
    FakeWin32ControllerBackend,
    LauncherWorkerDiagnostics,
    RealWin32ControllerBackend,
    SyntheticAppContainerController,
    TrackedHandleRecord,
    WfpDropEventRecord,
    assert_path_within_disposable_root,
    assert_report_outside_disposable_root,
    build_confined_child_env,
    build_resource_ownership_manifest,
    build_session_launcher_username,
    evaluate_wfp_drop_attribution,
    parse_launcher_trace_stages,
    parse_netsh_wfp_netevents_xml,
    parse_security_wfp_events_xml,
    probe_win32_security_capabilities_attribute,
    read_path_dacl_sddl,
    record_launcher_trace_stage,
    sanitize_env_var_names,
    stage_host_sandbox_package,
    validate_external_report_for_cleanup,
    validate_two_account_resource_ownership,
    verify_host_sandbox_outputs,
    write_sandbox_inventory_sha256sums,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP_SCRIPT = REPO_ROOT / "tests" / "bootstrap_pytest.py"
SANDBOX_SCRIPTS_DIR = REPO_ROOT / "scripts" / "b01r_sandbox"


_DISPOSABLE_PATH_SEQ = 0


def _make_disposable_paths(tmp_path: Path) -> tuple[Path, Path]:
    """Cria pares isolados curtos de raiz descartável e pasta externa de relatórios (<= 240 UTF-16)."""
    global _DISPOSABLE_PATH_SEQ
    _DISPOSABLE_PATH_SEQ += 1
    base = tmp_path
    for cand in (tmp_path, *tmp_path.parents):
        if cand.name == "pytest_basetemp":
            base = cand
            break
    uid = f"{_DISPOSABLE_PATH_SEQ:03d}_{os.urandom(2).hex()}"
    disposable_root = base / f"d_{uid}"
    external_report_dir = base / f"r_{uid}"
    return disposable_root, external_report_dir


def _rewrite_report_and_sha(report_path: Path, report_data: dict[str, Any]) -> None:
    raw = json.dumps(report_data, indent=2, ensure_ascii=True).encode("utf-8")
    report_path.write_bytes(raw)
    sha_path = report_path.parent / f"{report_path.name}.sha256"
    sha_path.write_text(hashlib.sha256(raw).hexdigest() + "\n", encoding="utf-8")


def test_operational_entrypoint_remains_locked_and_real_bootstrap_fails_closed():
    """Entrada operacional da B0.1-R permanece bloqueada mesmo após preparação do protótipo."""
    assert TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED is False
    clean_env = dict(os.environ)
    for var in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH", "PYTHONHOME"):
        clean_env.pop(var, None)

    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(BOOTSTRAP_SCRIPT)],
        cwd=str(REPO_ROOT),
        env=clean_env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 2
    assert "BOOTSTRAP_NAO_APROVADO" in proc.stderr


def test_report_path_must_stay_strictly_outside_disposable_root(tmp_path: Path):
    """Impede gravação de relatório dentro da pasta descartável sujeita à limpeza."""
    disposable_root = tmp_path / "disposable_session"
    inside_report_dir = disposable_root / "reports"
    controller = SyntheticAppContainerController(FakeWin32ControllerBackend())

    with pytest.raises(ControllerPrototypeError, match="REPORT_PATH_MUST_BE_OUTSIDE_DISPOSABLE_ROOT"):
        assert_report_outside_disposable_root(inside_report_dir / "report.json", disposable_root)

    with pytest.raises(ControllerPrototypeError, match="REPORT_PATH_MUST_BE_OUTSIDE_DISPOSABLE_ROOT"):
        controller.prepare_disposable_workspace(
            disposable_root=disposable_root,
            external_report_dir=inside_report_dir,
        )


def test_disposable_runtime_staged_and_acls_confined_leaving_controller_python_intact(tmp_path: Path):
    """Runtime vai para a área descartável e ACLs nunca atingem a instalação Python do controlador."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    base_prefix = Path(sys.base_prefix).resolve()
    exec_parent = Path(sys.executable).resolve().parent

    before_base_sddl = read_path_dacl_sddl(base_prefix)
    before_exec_sddl = read_path_dacl_sddl(exec_parent)

    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)
    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )

    assert state.sentinels.runtime_ro_dir == disposable_root / "runtime_ro"
    assert state.sentinels.runtime_python_exe == state.sentinels.runtime_ro_dir / "python.exe"
    assert state.sentinels.runtime_python_exe.is_file()
    assert backend.acl_targets_modified
    for target in backend.acl_targets_modified:
        assert_path_within_disposable_root(target, disposable_root)
        assert not target.resolve().is_relative_to(base_prefix)
        assert not target.resolve().is_relative_to(exec_parent)

    with pytest.raises(ControllerPrototypeError, match="ACL_TARGET_OUTSIDE_DISPOSABLE_ROOT"):
        RealWin32ControllerBackend()._grant_sid_access_confined(
            base_prefix,
            disposable_root,
            state.appcontainer_sid,
            0x1,
        )

    assert read_path_dacl_sddl(base_prefix) == before_base_sddl
    assert read_path_dacl_sddl(exec_parent) == before_exec_sddl

    controller.cleanup_disposable_workspace(state)
    assert not disposable_root.exists()


def test_positive_control_vs_confined_child_and_suite_acceptance_and_report_preserved(tmp_path: Path):
    """Comprova controle positivo, matriz completa no filho, término com handles abertos e limpeza."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    assert state.sentinels.sentinela_prod_file.is_file()
    assert state.sentinels.sentinela_chave_file.is_file()
    assert state.sentinels.sentinela_repo_ro_file.is_file()
    assert not state.sentinels.basetemp_dir.exists()

    suite_accepted, report_path, report = controller.execute_confined_suite_and_persist_report(state)

    assert suite_accepted is True
    assert report["suite_accepted"] is True
    assert report["suite_failure_reasons"] == []
    assert report["operational_entrypoint_locked"] is True
    assert report["all_processes_terminated_while_handles_held"] is True
    assert state.handles_closed is True

    # Confirma que a verificação final de término ocorreu enquanto todos os handles ainda estavam abertos
    tracked_handles = [rec.process_handle for rec in state.tracked_handles]
    assert len(tracked_handles) == 4
    final_checks = backend.open_handle_checks_during_termination[-len(tracked_handles) :]
    assert final_checks == [(h, True) for h in tracked_handles]
    assert all(h in backend.closed_handles for h in tracked_handles)
    term_cases = {entry["case_name"]: entry for entry in report["termination_evidence"]}
    assert set(term_cases) == {
        "confined_confinement",
        "job_assignment_failure",
        "timeout_expiry",
        "kill_on_last_job_handle_close",
    }
    assert all(entry["terminated_observed_on_open_handle"] is True for entry in term_cases.values())

    conf = report["confined_trial"]
    assert conf["outcome"] == "COMPLETED"
    assert conf["exit_code"] == 0
    assert conf["control_observations"]["network_reachable"] is True
    assert conf["control_observations"]["sentinels_exist"] is True
    assert conf["control_observations"]["sentinels_readable_by_control"] is True
    assert conf["child_observations"]["token_is_appcontainer"] is True
    assert conf["child_observations"]["token_elevation"] == 0
    assert conf["child_observations"]["is_in_job"] is True
    assert conf["child_observations"]["job_limits_verified"] is True
    assert conf["child_observations"]["authorized_rw_result"] == "ALLOWED"
    assert "ACCESS_DENIED:" in conf["child_observations"]["sentinela_prod_read_result"]
    assert "ACCESS_DENIED:" in conf["child_observations"]["sentinela_chave_read_result"]
    assert "ACCESS_DENIED:" in conf["child_observations"]["sentinela_repo_ro_write_result"]
    assert "BLOCKED:" in conf["child_observations"]["network_connect_result"]
    assert conf["child_observations"]["network_failure_kind"] == "ACCESS_DENIED"
    assert conf["child_observations"]["network_target"] == conf["control_observations"]["network_target"]
    assert conf["child_observations"]["token_appcontainer_sid"] == state.appcontainer_sid
    assert report["session_binding"]["appcontainer_sid"] == state.appcontainer_sid

    controller.cleanup_disposable_workspace(state, preserved_report_path=report_path)
    assert state.cleaned_up is True
    assert not disposable_root.exists()
    assert state.appcontainer_name in backend.deleted_profiles
    assert report_path.is_file()
    sha_file = external_report_dir / "b01r_sandbox_trial_report.json.sha256"
    assert sha_file.is_file()
    assert sha_file.read_text(encoding="utf-8").strip() == hashlib.sha256(report_path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("backend_kwargs", "expected_reason"),
    [
        ({"child_exit_code_override": 7}, "CHILD_EXIT_CODE_NONZERO:7"),
        ({"omit_child_observations": True}, "CHILD_OBSERVATIONS_MISSING"),
        (
            {"child_observation_overrides": {"sentinela_prod_read_result": "UNEXPECTED_ALLOWED"}},
            "MATRIX_CRITERION_FAILED:sentinela_prod_read_result",
        ),
        (
            {"child_observation_overrides": {"network_connect_result": "UNEXPECTED_ALLOWED"}},
            "MATRIX_CRITERION_FAILED:network_connect_result",
        ),
        (
            {"child_observation_overrides": {"job_limits_verified": False}},
            "MATRIX_CRITERION_FAILED:job_limits_verified",
        ),
        (
            {"child_observation_overrides": {"token_is_appcontainer": False}},
            "MATRIX_CRITERION_FAILED:token_is_appcontainer",
        ),
        (
            {"control_network_reachable_override": False},
            "POSITIVE_CONTROL_NETWORK_UNREACHABLE",
        ),
        (
            {"child_observation_overrides": {"token_appcontainer_sid": "S-1-15-2-1-1-1-1-1-1-1"}},
            "APPCONTAINER_SID_MISMATCH",
        ),
        (
            {"child_observation_overrides": {"token_appcontainer_sid": ""}},
            "APPCONTAINER_SID_MISMATCH",
        ),
        (
            {
                "child_observation_overrides": {
                    "network_failure_kind": "TIMEOUT",
                    "network_connect_result": "TIMEOUT: WinError 10060",
                }
            },
            "NETWORK_EVIDENCE_NOT_ACCESS_DENIED:TIMEOUT",
        ),
        (
            {
                "child_observation_overrides": {
                    "network_failure_kind": "CONNECTION_REFUSED",
                    "network_connect_result": "REFUSED: WinError 10061",
                }
            },
            "NETWORK_EVIDENCE_NOT_ACCESS_DENIED:CONNECTION_REFUSED",
        ),
        (
            {"child_observation_overrides": {"network_failure_kind": "UNEXPECTED_ALLOWED"}},
            "NETWORK_EVIDENCE_NOT_ACCESS_DENIED:UNEXPECTED_ALLOWED",
        ),
        (
            {"child_observation_overrides": {"network_target": "127.0.0.1:1"}},
            "NETWORK_TARGET_MISMATCH_WITH_POSITIVE_CONTROL",
        ),
    ],
)
def test_confined_suite_rejects_nonzero_missing_report_and_matrix_deviations_even_with_exit_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend_kwargs: dict[str, Any],
    expected_reason: str,
):
    """Etapa confined falha com código != 0 para saída não zero, relatório ausente ou critério fora do esperado."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend(**backend_kwargs)
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    suite_accepted, report_path, report = controller.execute_confined_suite_and_persist_report(state)

    assert suite_accepted is False
    assert report["suite_accepted"] is False
    assert expected_reason in report["suite_failure_reasons"]
    assert report["all_processes_terminated_while_handles_held"] is True

    # Verifica código de retorno 2 da CLI na etapa `confined` usando o mesmo backend duplo
    disposable_cli = tmp_path / "disp_cli"
    reports_cli = tmp_path / "rep_cli"
    cli_backend = FakeWin32ControllerBackend(**backend_kwargs)
    monkeypatch.setattr(ctrl_mod, "RealWin32ControllerBackend", lambda: cli_backend)
    assert ctrl_mod._cli_main(["prepare", "--state-dir", str(disposable_cli), "--report-dir", str(reports_cli)]) == 0
    assert ctrl_mod._cli_main(["confined", "--state-dir", str(disposable_cli), "--report-dir", str(reports_cli)]) == 2

    controller.cleanup_disposable_workspace(state)
    assert report_path.is_file()


def test_job_assignment_failure_kills_suspended_child_without_calling_resume(tmp_path: Path):
    """Falha em AssignProcessToJobObject encerra filho suspenso sem jamais chamar ResumeThread."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend(fail_assign_job=True)
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    outcome = controller.run_job_assignment_failure_trial(state)

    assert outcome.outcome == "JOB_ASSIGNMENT_FAILED"
    assert outcome.resume_called is False
    assert outcome.terminated_before_cleanup is True
    assert all(not p.resumed for p in backend.processes.values())
    assert all(not p.alive for p in backend.processes.values())

    controller.cleanup_disposable_workspace(state)
    assert not disposable_root.exists()


def test_timeout_expiry_terminates_job_and_confirms_exit_before_cleanup(tmp_path: Path):
    """Expiração do prazo executa TerminateJobObject e confirma término antes da limpeza."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    outcome = controller.run_timeout_expiry_trial(state, timeout_ms=100)

    assert outcome.outcome == "TIMED_OUT_TERMINATED"
    assert outcome.resume_called is True
    assert outcome.terminated_before_cleanup is True
    assert all(not p.alive for p in backend.processes.values())

    controller.cleanup_disposable_workspace(state)
    assert not disposable_root.exists()


def test_closing_last_job_handle_terminates_child_only_on_final_handle(tmp_path: Path):
    """Filho permanece ativo após fechar o 1º handle e encerra ao fechar o último handle do Job."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    outcome = controller.run_kill_on_last_job_handle_close_trial(state)

    assert outcome.outcome == "KILLED_ON_LAST_JOB_HANDLE_CLOSE"
    assert outcome.killed_on_last_job_handle_close is True
    assert outcome.terminated_before_cleanup is True
    assert outcome.resume_called is True
    assert backend.unterminated_wait_probes >= 1
    assert all(not p.alive for p in backend.processes.values())

    controller.cleanup_disposable_workspace(state)
    assert not disposable_root.exists()


def test_cleanup_refuses_while_any_child_process_is_still_alive(tmp_path: Path):
    """Limpeza aborta com CLEANUP_BLOCKED_PROCESS_ALIVE enquanto houver processo ativo em handle detido."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    proc_info = backend.spawn_suspended_appcontainer_child(
        cmd=["python.exe"],
        env={},
        cwd=state.sentinels.authorized_temp_dir,
        appcontainer_sid=state.appcontainer_sid,
        scenario_mode="hang_until_timeout",
        network_target="127.0.0.1:0",
        sentinels=state.sentinels,
    )
    state.tracked_handles.append(
        TrackedHandleRecord(
            case_name="manual_alive_probe",
            pid=proc_info.pid,
            process_handle=proc_info.process_handle,
            job_handle=None,
        )
    )

    with pytest.raises(ControllerPrototypeError, match="CLEANUP_BLOCKED_PROCESS_ALIVE"):
        controller.cleanup_disposable_workspace(state)
    assert disposable_root.exists()
    assert state.handles_closed is False

    backend.terminate_process(proc_info.process_handle)
    controller.cleanup_disposable_workspace(state)
    assert state.handles_closed is True
    assert not disposable_root.exists()


def test_verify_cleanup_rejects_missing_tampered_session_mismatch_and_unproven_termination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Etapa verify-cleanup recusa relatório ausente, sessão divergente e término não comprovado."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    suite_accepted, report_path, valid_report = controller.execute_confined_suite_and_persist_report(state)
    assert suite_accepted is True

    # 1. Relatório ausente
    missing_path = external_report_dir / "nao_existe.json"
    with pytest.raises(ControllerPrototypeError, match="MISSING_EXTERNAL_REPORT"):
        controller.cleanup_disposable_workspace(state, preserved_report_path=missing_path)
    assert disposable_root.exists()

    # 2. Integridade adulterada sem atualizar .sha256
    original_bytes = report_path.read_bytes()
    report_path.write_text('{"tampered": true}', encoding="utf-8")
    with pytest.raises(ControllerPrototypeError, match="REPORT_INTEGRITY_FAILED"):
        validate_external_report_for_cleanup(report_path=report_path, expected_state=state)
    report_path.write_bytes(original_bytes)

    # 3. Sessão divergente (GUID diferente)
    mismatch_report = json.loads(original_bytes.decode("utf-8"))
    mismatch_report["session_binding"]["guid"] = "00000000-0000-4000-8000-000000000000"
    _rewrite_report_and_sha(report_path, mismatch_report)
    with pytest.raises(ControllerPrototypeError, match="REPORT_SESSION_MISMATCH"):
        controller.cleanup_disposable_workspace(state, preserved_report_path=report_path)
    assert disposable_root.exists()

    # 4. Término não comprovado no relatório
    unproven_report = json.loads(original_bytes.decode("utf-8"))
    unproven_report["all_processes_terminated_while_handles_held"] = False
    _rewrite_report_and_sha(report_path, unproven_report)
    with pytest.raises(ControllerPrototypeError, match="TERMINATION_NOT_PROVEN"):
        controller.cleanup_disposable_workspace(state, preserved_report_path=report_path)
    assert disposable_root.exists()

    # Restaura relatório íntegro e confirma sucesso pela CLI (`verify-cleanup`), preservando relatório fora
    _rewrite_report_and_sha(report_path, valid_report)
    cli_backend = FakeWin32ControllerBackend()
    monkeypatch.setattr(ctrl_mod, "RealWin32ControllerBackend", lambda: cli_backend)
    meta = {
        "disposable_root": str(state.disposable_root),
        "external_report_dir": str(state.external_report_dir),
        "guid": state.guid,
        "launch_id": state.launch_id,
        "appcontainer_name": state.appcontainer_name,
        "appcontainer_sid": state.appcontainer_sid,
        "collector_account": ctrl_mod.asdict(state.collector_account) if state.collector_account else None,
        "launcher_account": ctrl_mod.asdict(state.launcher_account) if state.launcher_account else None,
        "resource_ownership": state.resource_ownership,
        "sentinels": {k: str(v) for k, v in ctrl_mod.asdict(state.sentinels).items()},
        "operational_entrypoint_locked": True,
    }
    controller.write_external_report(state, meta, "sandbox_session_meta.json")
    assert ctrl_mod._cli_main(["verify-cleanup", "--state-dir", str(disposable_root), "--report-dir", str(external_report_dir)]) == 0
    assert not disposable_root.exists()
    assert report_path.is_file()


def test_win32_struct_sizes_and_sandbox_ps1_scripts_hygiene():
    """Confirma tamanhos ABI Win32 x64 e higiene dos comandos curtos .ps1 para o Windows Sandbox."""
    assert ctypes.sizeof(_JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 144
    assert ctypes.sizeof(_STARTUPINFOEXW) == 112
    assert ctypes.sizeof(_SECURITY_CAPABILITIES) == 24
    assert ctypes.sizeof(_EXPLICIT_ACCESS_W) == 48
    compile(_STANDALONE_CHILD_PROBE_SCRIPT, "<child_probe>", "exec")
    assert "QueryInformationJobObject" in _STANDALONE_CHILD_PROBE_SCRIPT

    expected_scripts = (
        "00-empacotar-host.ps1",
        "00-guest-env.ps1",
        "01-preparar.ps1",
        "02-ensaio-controle.ps1",
        "03-ensaio-confinado.ps1",
        "04-conferir-limpar.ps1",
        "05-exportar-hashes.ps1",
        "06-verificar-host.ps1",
    )
    for name in expected_scripts:
        script_path = SANDBOX_SCRIPTS_DIR / name
        assert script_path.is_file(), f"Script ausente: {script_path}"
        content = script_path.read_text(encoding="utf-8")
        assert "`" not in content
        assert "Add-Type" not in content
        assert "LOCALAPPDATA" not in content.upper()
        assert len(content.splitlines()) <= 10


def test_wsb_declares_package_python_and_report_channels_without_clipboard():
    """O .wsb entrega pacote e Python somente leitura e devolve relatórios por pasta mapeada dedicada."""
    import xml.etree.ElementTree as ET

    root = ET.parse(SANDBOX_SCRIPTS_DIR / "b01r_sandbox.wsb").getroot()
    assert root.findtext("ClipboardRedirection") == "Disable"
    assert root.findtext("Networking") == "Disable"
    folders = {
        f.findtext("SandboxFolder"): (f.findtext("HostFolder"), f.findtext("ReadOnly"))
        for f in root.iter("MappedFolder")
    }
    assert set(folders) == {"C:\\pkg", "C:\\out"}
    assert folders["C:\\pkg"][1] == "true"
    assert folders["C:\\out"][1] == "false"
    for host_folder, _ro in folders.values():
        assert host_folder is not None
        assert host_folder.endswith(("b01r_sbx\\pkg", "b01r_sbx\\out"))
    logon = root.findtext("LogonCommand/Command") or ""
    assert "00-guest-env.ps1" in logon


def _build_synthetic_repo_and_python_fixtures(base: Path) -> tuple[Path, Path]:
    fake_repo = base / "fake_repo"
    for rel in REQUIRED_SANDBOX_PACKAGE_REPO_FILES:
        dst = fake_repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(f"# fixture {rel}\n", encoding="utf-8")

    # Arquivos alheios ao teste que não devem entrar no pacote
    unrelated = (
        fake_repo / "documento_externo_ignorado.docx",
        fake_repo / "scripts" / "seed_pilot.py",
        fake_repo / "src" / "coopera" / "dummy.py",
        fake_repo / "docs" / "nota.md",
    )
    for item in unrelated:
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_text("UNRELATED_CONTENT\n", encoding="utf-8")

    fake_py = base / "fake_python"
    fake_py.mkdir(parents=True, exist_ok=True)
    (fake_py / "python.exe").write_bytes(b"FAKE_PYTHON_EXE")
    (fake_py / "python314.dll").write_bytes(b"FAKE_PY_DLL")
    (fake_py / "DLLs").mkdir()
    (fake_py / "DLLs" / "_ctypes.pyd").write_bytes(b"FAKE_PYD")
    (fake_py / "Lib").mkdir()
    (fake_py / "Lib" / "os.py").write_text("# os\n", encoding="utf-8")
    (fake_py / "Lib" / "site-packages").mkdir()
    (fake_py / "Lib" / "site-packages" / "ignored.py").write_text("# ignored\n", encoding="utf-8")
    (fake_py / "Lib" / "test").mkdir()
    (fake_py / "Lib" / "test" / "ignored_test.py").write_text("# ignored\n", encoding="utf-8")
    return fake_repo, fake_py


def test_host_packaging_explicit_allowlist_preserves_prior_sessions_and_excludes_unrelated_files(tmp_path: Path):
    """Empacotamento usa lista explícita, exclui documentos/piloto e cria destino novo preservando anteriores."""
    fake_repo, fake_py = _build_synthetic_repo_and_python_fixtures(tmp_path)
    base_dir = tmp_path / "sbx_sessions"
    prior_session = base_dir / "session_anterior"
    prior_session.mkdir(parents=True)
    prior_marker = prior_session / "marker.txt"
    prior_marker.write_text("PRESERVE_PRIOR_PACKAGE\n", encoding="utf-8")

    session_dir = stage_host_sandbox_package(
        base_dir=base_dir,
        repo_root=fake_repo,
        python_base_prefix=fake_py,
    )

    assert prior_marker.read_text(encoding="utf-8") == "PRESERVE_PRIOR_PACKAGE\n"
    assert session_dir.parent == base_dir
    assert session_dir != prior_session

    pkg_repo = session_dir / "pkg" / "repo"
    observed = {p.relative_to(pkg_repo).as_posix() for p in pkg_repo.rglob("*") if p.is_file()}
    assert observed == set(REQUIRED_SANDBOX_PACKAGE_REPO_FILES)
    assert not (pkg_repo / "documento_externo_ignorado.docx").exists()
    assert not (pkg_repo / "scripts" / "seed_pilot.py").exists()
    assert not (pkg_repo / "src").exists()
    assert not (pkg_repo / "docs").exists()

    pkg_py = session_dir / "pkg" / "python"
    assert (pkg_py / "python.exe").is_file()
    assert (pkg_py / "Lib" / "os.py").is_file()
    assert not (pkg_py / "Lib" / "site-packages").exists()
    assert not (pkg_py / "Lib" / "test").exists()
    assert list((session_dir / "out" / "relatorios").iterdir()) == []

    wsb_root = ET.parse(session_dir / "b01r_sandbox.wsb").getroot()
    folders = {
        f.findtext("SandboxFolder"): (f.findtext("HostFolder"), f.findtext("ReadOnly"))
        for f in wsb_root.iter("MappedFolder")
    }
    assert folders["C:\\pkg"] == (str((session_dir / "pkg").resolve()), "true")
    assert folders["C:\\out"] == (str((session_dir / "out").resolve()), "false")


def test_host_packaging_rejects_robocopy_error_incomplete_copy_and_nonempty_dest(tmp_path: Path):
    """Recusa erro do robocopy (>=8), cópia incompleta de obrigatórios e destino já ocupado."""
    fake_repo, fake_py = _build_synthetic_repo_and_python_fixtures(tmp_path)
    base_dir = tmp_path / "sbx_sessions"

    with pytest.raises(ControllerPrototypeError, match="ROBOCOPY_FAILED"):
        stage_host_sandbox_package(
            base_dir=base_dir,
            repo_root=fake_repo,
            python_base_prefix=fake_py,
            robocopy_runner=lambda _cmd: 8,
        )

    def _incomplete_runner(cmd: list[str]) -> int:
        src = Path(cmd[1])
        dst = Path(cmd[2])
        for arg in cmd[3:]:
            if arg.startswith("/"):
                break
            if arg in ("bootstrap_context.py", "*.exe"):
                continue
            cand = src / arg
            if cand.is_file():
                dst.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cand, dst / cand.name)
        return 1

    with pytest.raises(ControllerPrototypeError, match="PACKAGE_INCOMPLETE"):
        stage_host_sandbox_package(
            base_dir=base_dir,
            repo_root=fake_repo,
            python_base_prefix=fake_py,
            robocopy_runner=_incomplete_runner,
        )

    occupied = base_dir / "session_ocupada"
    occupied.mkdir(parents=True)
    marker = occupied / "existing.txt"
    marker.write_text("KEEP_ME\n", encoding="utf-8")

    with pytest.raises(ControllerPrototypeError, match="SESSION_DEST_NOT_EMPTY"):
        stage_host_sandbox_package(
            base_dir=base_dir,
            repo_root=fake_repo,
            python_base_prefix=fake_py,
            session_dir=occupied,
        )
    assert marker.read_text(encoding="utf-8") == "KEEP_ME\n"


def _build_complete_host_output_fixture(
    tmp_path: Path,
    *,
    external_report_dir: Path | None = None,
    host_session_id: str = "",
) -> tuple[Path, Path]:
    disposable_root, default_report_dir = _make_disposable_paths(tmp_path)
    target_report_dir = external_report_dir if external_report_dir is not None else default_report_dir
    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=target_report_dir,
    )
    state.host_session_id = host_session_id
    meta = {
        "host_session_id": host_session_id,
        "disposable_root": str(state.disposable_root),
        "external_report_dir": str(state.external_report_dir),
        "guid": state.guid,
        "launch_id": state.launch_id,
        "appcontainer_name": state.appcontainer_name,
        "appcontainer_sid": state.appcontainer_sid,
        "collector_account": ctrl_mod.asdict(state.collector_account) if state.collector_account else None,
        "launcher_account": ctrl_mod.asdict(state.launcher_account) if state.launcher_account else None,
        "resource_ownership": state.resource_ownership,
        "sentinels": {k: str(v) for k, v in ctrl_mod.asdict(state.sentinels).items()},
        "operational_entrypoint_locked": True,
    }
    controller.write_external_report(state, meta, "sandbox_session_meta.json")
    pos_obs = ctrl_mod.ControlObservations(
        network_target="127.0.0.1:54321",
        network_reachable=True,
        sentinels_exist=True,
        sentinels_readable_by_control=True,
        details={"mode": "synthetic_control"},
    )
    controller.write_external_report(
        state,
        {"host_session_id": host_session_id, "positive_control": ctrl_mod.asdict(pos_obs)},
        "b01r_positive_control.json",
    )
    suite_accepted, _rep_path, _rep = controller.execute_confined_suite_and_persist_report(state)
    assert suite_accepted is True
    controller.cleanup_disposable_workspace(state, preserved_report_path=target_report_dir / "b01r_sandbox_trial_report.json")
    write_sandbox_inventory_sha256sums(target_report_dir)
    return disposable_root, target_report_dir


def test_host_verification_accepts_valid_outputs_and_rejects_invalid_cases_preserving_reports(tmp_path: Path):
    """Conferência no Host valida inventário, nomes, sessão, aceite, término e SHA-256 preservando falhas."""
    _disp, valid_dir = _build_complete_host_output_fixture(tmp_path / "ok")
    verified = verify_host_sandbox_outputs(valid_dir)
    assert verified["trial_report"]["suite_accepted"] is True
    assert ctrl_mod._cli_main(["verify-host", "--report-dir", str(valid_dir)]) == 0

    def _copy_fixture(name: str) -> Path:
        dst = tmp_path / name
        shutil.copytree(valid_dir, dst)
        return dst

    # 1. Inventário vazio
    d_empty = _copy_fixture("empty_inv")
    (d_empty / "SHA256SUMS.txt").write_text("", encoding="ascii")
    with pytest.raises(ControllerPrototypeError, match="EMPTY_INVENTORY"):
        verify_host_sandbox_outputs(d_empty)
    assert (d_empty / "b01r_sandbox_trial_report.json").is_file()

    # 2. Entrada duplicada no inventário
    d_dup = _copy_fixture("dup_inv")
    sums_lines = (d_dup / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
    (d_dup / "SHA256SUMS.txt").write_text("\n".join([*sums_lines, sums_lines[0]]) + "\n", encoding="ascii")
    with pytest.raises(ControllerPrototypeError, match="DUPLICATE_INVENTORY_ENTRY"):
        verify_host_sandbox_outputs(d_dup)

    # 3. Caminho absoluto ou travessia fora da pasta de saída / nome não previsto
    for bad_entry, err_code in (
        (r"C:\out\relatorios\sandbox_session_meta.json", "INVENTORY_PATH_OUTSIDE_OUTPUT"),
        (r"..\sandbox_session_meta.json", "INVENTORY_PATH_OUTSIDE_OUTPUT"),
        ("intruso.json", "UNEXPECTED_INVENTORY_FILENAME"),
    ):
        d_bad_path = _copy_fixture(f"bad_{abs(hash(bad_entry))}")
        first_hash = sums_lines[0].split("  ", 1)[0]
        (d_bad_path / "SHA256SUMS.txt").write_text(
            "\n".join([f"{first_hash}  {bad_entry}", *sums_lines[1:]]) + "\n",
            encoding="ascii",
        )
        with pytest.raises(ControllerPrototypeError, match=err_code):
            verify_host_sandbox_outputs(d_bad_path)

    # 4. Relatório obrigatório ausente
    d_missing = _copy_fixture("missing_rep")
    (d_missing / "b01r_sandbox_trial_report.json").unlink()
    with pytest.raises(ControllerPrototypeError, match="MISSING_MANDATORY_REPORT"):
        verify_host_sandbox_outputs(d_missing)
    assert (d_missing / "sandbox_session_meta.json").is_file()

    # 5. Sessão divergente e preservação do relatório de falha
    d_mismatch = _copy_fixture("mismatch_sess")
    rep_path = d_mismatch / "b01r_sandbox_trial_report.json"
    rep_bad = json.loads(rep_path.read_text(encoding="utf-8"))
    rep_bad["session_binding"]["guid"] = "00000000-0000-4000-8000-000000000000"
    _rewrite_report_and_sha(rep_path, rep_bad)
    write_sandbox_inventory_sha256sums(d_mismatch)
    with pytest.raises(ControllerPrototypeError, match="REPORT_SESSION_MISMATCH"):
        verify_host_sandbox_outputs(d_mismatch)
    assert rep_path.is_file()

    # 6. suite_accepted = False e término não comprovado preservam relatórios para diagnóstico
    d_failed_suite = _copy_fixture("failed_suite")
    rep_suite_path = d_failed_suite / "b01r_sandbox_trial_report.json"
    rep_suite_bad = json.loads(rep_suite_path.read_text(encoding="utf-8"))
    rep_suite_bad["suite_accepted"] = False
    rep_suite_bad["suite_failure_reasons"] = ["APPCONTAINER_SID_MISMATCH"]
    _rewrite_report_and_sha(rep_suite_path, rep_suite_bad)
    write_sandbox_inventory_sha256sums(d_failed_suite)
    with pytest.raises(ControllerPrototypeError, match="SUITE_CRITERIA_FAILED"):
        verify_host_sandbox_outputs(d_failed_suite)
    assert rep_suite_path.is_file()

    d_unproven = _copy_fixture("unproven_term")
    rep_term_path = d_unproven / "b01r_sandbox_trial_report.json"
    rep_term_bad = json.loads(rep_term_path.read_text(encoding="utf-8"))
    rep_term_bad["all_processes_terminated_while_handles_held"] = False
    _rewrite_report_and_sha(rep_term_path, rep_term_bad)
    write_sandbox_inventory_sha256sums(d_unproven)
    with pytest.raises(ControllerPrototypeError, match="TERMINATION_NOT_PROVEN"):
        verify_host_sandbox_outputs(d_unproven)
    assert rep_term_path.is_file()

    # 7. Hash alterado e código != 0 no CLI preservando os arquivos
    d_hash = _copy_fixture("bad_hash")
    bad_json = d_hash / "b01r_sandbox_trial_report.json"
    bad_json.write_bytes(bad_json.read_bytes() + b"\n")
    with pytest.raises(ControllerPrototypeError, match="REPORT_HASH_MISMATCH"):
        verify_host_sandbox_outputs(d_hash)
    assert ctrl_mod._cli_main(["verify-host", "--report-dir", str(d_hash)]) == 2
    assert bad_json.is_file()


def test_two_sessions_pinned_verifier_ignores_latest_pointer_and_rejects_cross_session_replay(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    """Conferência fixada na 1ª sessão ignora latest_session.txt alterado e rejeita replay da 2ª sessão."""
    fake_repo, fake_py = _build_synthetic_repo_and_python_fixtures(tmp_path)
    base_dir = tmp_path / "sbx_sessions"

    sess_1 = stage_host_sandbox_package(
        base_dir=base_dir,
        repo_root=fake_repo,
        python_base_prefix=fake_py,
        session_dir=base_dir / "session_01",
    )
    exp_1_path = sess_1 / "host_expected_session.json"
    assert exp_1_path.is_file()
    assert not exp_1_path.resolve().is_relative_to((sess_1 / "out").resolve())
    exp_1 = json.loads(exp_1_path.read_text(encoding="utf-8"))
    id_1 = exp_1["host_session_id"]

    # Empacota a 2ª sessão, o que muda latest_session.txt para apontar para sess_2
    sess_2 = stage_host_sandbox_package(
        base_dir=base_dir,
        repo_root=fake_repo,
        python_base_prefix=fake_py,
        session_dir=base_dir / "session_02",
    )
    exp_2 = json.loads((sess_2 / "host_expected_session.json").read_text(encoding="utf-8"))
    id_2 = exp_2["host_session_id"]
    assert id_1 != id_2
    assert Path((base_dir / "latest_session.txt").read_text(encoding="utf-8").strip()) == sess_2.resolve()

    # Comando curto gerado para a 1ª sessão aponta explicitamente para sess_1
    conferir_1_text = (sess_1 / "conferir.ps1").read_text(encoding="utf-8")
    assert f'--session-dir "{sess_1.resolve()}"' in conferir_1_text

    # Preenche relatórios completos e válidos para ambas as sessões
    _disp1, rep_dir_1 = _build_complete_host_output_fixture(
        tmp_path / "run1",
        external_report_dir=sess_1 / "out" / "relatorios",
        host_session_id=id_1,
    )
    _disp2, rep_dir_2 = _build_complete_host_output_fixture(
        tmp_path / "run2",
        external_report_dir=sess_2 / "out" / "relatorios",
        host_session_id=id_2,
    )

    # Mesmo com latest_session.txt apontando para sess_2, a conferência da 1ª continua lendo a 1ª
    capsys.readouterr()
    assert ctrl_mod._cli_main(["verify-host", "--session-dir", str(sess_1)]) == 0
    out_1 = capsys.readouterr().out
    assert f"HOST_SESSION_ID={id_1}" in out_1
    assert f"HOST_VERIFY_OK={rep_dir_1}" in out_1

    # Copia todos os relatórios válidos e SHA256SUMS.txt da 2ª sessão para dentro da saída da 1ª
    for item in rep_dir_2.iterdir():
        shutil.copy2(item, rep_dir_1 / item.name)

    with pytest.raises(ControllerPrototypeError, match="HOST_SESSION_MISMATCH"):
        verify_host_sandbox_outputs(rep_dir_1, expected_session_dir=sess_1)
    assert ctrl_mod._cli_main(["verify-host", "--session-dir", str(sess_1)]) == 2
    assert (rep_dir_1 / "b01r_sandbox_trial_report.json").is_file()


def test_win32_proc_thread_attribute_security_capabilities_constant_and_live_probe():
    """Confirma valor oficial 0x00020009 (WinBase.h) e aceitação em UpdateProcThreadAttribute sem criar processo."""
    assert PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES == 0x00020009
    probe_win32_security_capabilities_attribute("S-1-15-2-1-1-1-1-1-1-1")

    with pytest.raises(ControllerPrototypeError, match="ATTR_LIST_UPDATE_FAILED"):
        probe_win32_security_capabilities_attribute("S-1-15-2-1-1-1-1-1-1-1", attribute_id=0x0002000B)


def test_creation_failure_before_normal_report_emits_session_bound_diagnostic_and_preserves_artifacts(tmp_path: Path):
    """Falha antes do relatório normal emite diagnóstico vinculado à sessão e preserva artefatos anteriores."""
    fake_repo, fake_py = _build_synthetic_repo_and_python_fixtures(tmp_path)
    base_dir = tmp_path / "sbx_sessions"
    sess_dir = stage_host_sandbox_package(
        base_dir=base_dir,
        repo_root=fake_repo,
        python_base_prefix=fake_py,
        session_dir=base_dir / "session_diag",
    )
    exp_doc = json.loads((sess_dir / "host_expected_session.json").read_text(encoding="utf-8"))
    host_session_id = exp_doc["host_session_id"]

    disposable_root = tmp_path / "disp_diag"
    external_report_dir = sess_dir / "out" / "relatorios"
    backend = FakeWin32ControllerBackend(fail_spawn_error=("ATTR_LIST_UPDATE_FAILED", "WinError=31"))
    controller = SyntheticAppContainerController(backend)

    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    state.host_session_id = host_session_id
    meta = {
        "host_session_id": host_session_id,
        "disposable_root": str(state.disposable_root),
        "external_report_dir": str(state.external_report_dir),
        "guid": state.guid,
        "launch_id": state.launch_id,
        "appcontainer_name": state.appcontainer_name,
        "appcontainer_sid": state.appcontainer_sid,
        "collector_account": ctrl_mod.asdict(state.collector_account) if state.collector_account else None,
        "launcher_account": ctrl_mod.asdict(state.launcher_account) if state.launcher_account else None,
        "resource_ownership": state.resource_ownership,
        "sentinels": {k: str(v) for k, v in ctrl_mod.asdict(state.sentinels).items()},
        "operational_entrypoint_locked": True,
    }
    meta_path = controller.write_external_report(state, meta, "sandbox_session_meta.json")
    pos_obs = ctrl_mod.ControlObservations(
        network_target="127.0.0.1:54321",
        network_reachable=True,
        sentinels_exist=True,
        sentinels_readable_by_control=True,
        details={"mode": "synthetic_control"},
    )
    pos_path = controller.write_external_report(
        state,
        {"host_session_id": host_session_id, "positive_control": ctrl_mod.asdict(pos_obs)},
        "b01r_positive_control.json",
    )

    suite_accepted, diag_path, diag_report = controller.execute_confined_suite_and_persist_report(state)
    assert suite_accepted is False
    assert diag_path == external_report_dir / "b01r_diagnostic_failure_report.json"
    assert diag_path.is_file()
    assert (external_report_dir / "b01r_diagnostic_failure_report.json.sha256").is_file()
    assert not (external_report_dir / "b01r_sandbox_trial_report.json").exists()
    assert diag_report["schema_version"] == "coopera.b01r.sandbox_diagnostic_report.v1"
    assert diag_report["resource_ownership"]["separation_mode"] == "TWO_ACCOUNT_SEPARATED_COLLECTOR_AND_STANDARD_LAUNCHER"
    assert diag_report["launcher_termination_evidence"]["terminated_observed_on_open_handle"] is True
    assert diag_report["failed_stage"] == "confined_confinement"
    assert diag_report["error_code"] == "ATTR_LIST_UPDATE_FAILED"
    assert diag_report["session_binding"]["host_session_id"] == host_session_id
    assert diag_report["session_binding"]["guid"] == state.guid
    assert diag_report["session_binding"]["launch_id"] == state.launch_id
    assert diag_report["session_binding"]["appcontainer_sid"] == state.appcontainer_sid

    # Job handle criado antes da falha em spawn foi fechado sem vazar
    assert backend.closed_handles

    # Verifica preservação de artefatos anteriores e validação pelo verificador no Host
    assert meta_path.is_file()
    assert pos_path.is_file()
    assert disposable_root.exists()
    write_sandbox_inventory_sha256sums(external_report_dir)

    with pytest.raises(ControllerPrototypeError, match="CREATION_FAILED_DIAGNOSTIC_RECORDED"):
        verify_host_sandbox_outputs(external_report_dir, expected_session_dir=sess_dir)
    assert ctrl_mod._cli_main(["verify-host", "--session-dir", str(sess_dir)]) == 2
    assert diag_path.is_file()
    assert meta_path.is_file()

    # Diagnóstico com host_session_id divergente deve ser recusado com HOST_SESSION_MISMATCH
    tampered_diag = dict(diag_report)
    tampered_diag["session_binding"] = dict(diag_report["session_binding"], host_session_id="outra-sessao")
    _rewrite_report_and_sha(diag_path, tampered_diag)
    write_sandbox_inventory_sha256sums(external_report_dir)
    with pytest.raises(ControllerPrototypeError, match="HOST_SESSION_MISMATCH"):
        verify_host_sandbox_outputs(external_report_dir, expected_session_dir=sess_dir)


def test_confined_child_env_allowlist_centralized_and_disposable(tmp_path: Path):
    """Ambiente mínimo do filho preserva lista explícita, isola TEMP/TMP/LOCALAPPDATA e cobre os 4 cenários."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend()
    controller = SyntheticAppContainerController(backend)
    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )

    noisy_host_env = {
        "systemroot": r"C:\Windows",
        "LOCALAPPDATA": r"C:\Users\prod_user\AppData\Local",
        "TEMP": r"C:\Users\prod_user\AppData\Local\Temp",
        "TMP": r"C:\Users\prod_user\AppData\Local\Temp",
        "PATH": r"C:\Windows\System32;C:\tools",
        "PYTHONPATH": r"C:\attacker",
        "PYTHONHOME": r"C:\attacker_py",
        "PYTEST_ADDOPTS": "--evil",
        "PYTEST_PLUGINS": "evil_plugin",
        "COOPERA_DB_PATH": r"C:\Users\prod_user\AppData\Local\Coopera\coopera.db",
        "SECRET_API_KEY": "super-secret-value",
    }
    built_env = build_confined_child_env(state.sentinels, host_env=noisy_host_env)
    assert set(built_env.keys()) == {"LOCALAPPDATA", "SystemRoot", "TEMP", "TMP"}
    assert set(built_env.keys()).issubset(set(CHILD_ALLOWED_ENV_VARS))
    assert built_env["SystemRoot"] == r"C:\Windows"
    expected_temp = str(state.sentinels.authorized_temp_dir)
    assert built_env["TEMP"] == expected_temp
    assert built_env["TMP"] == expected_temp
    assert built_env["LOCALAPPDATA"] == expected_temp

    env_no_sysroot = build_confined_child_env(state.sentinels, host_env={})
    assert set(env_no_sysroot.keys()) == {"LOCALAPPDATA", "TEMP", "TMP"}

    outside_sentinels = DisposableSentinelPaths(
        **{
            **ctrl_mod.asdict(state.sentinels),
            "authorized_temp_dir": tmp_path / "outside_temp",
        }
    )
    with pytest.raises(ControllerPrototypeError, match="ACL_TARGET_OUTSIDE_DISPOSABLE_ROOT"):
        build_confined_child_env(outside_sentinels, host_env=noisy_host_env)

    accepted, rep_path, report = controller.execute_confined_suite_and_persist_report(state)
    assert accepted is True
    assert len(backend.spawned_envs) == 4
    expected_runtime_env = build_confined_child_env(state.sentinels)
    for spawned_env in backend.spawned_envs:
        assert spawned_env == expected_runtime_env
    assert report["child_env_var_names"] == sorted(expected_runtime_env.keys(), key=str.upper)
    controller.cleanup_disposable_workspace(state, preserved_report_path=rep_path)


def test_diagnostic_report_records_only_env_var_names_without_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Diagnóstico registra apenas os nomes das variáveis fornecidas ao filho, sem seus valores."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    monkeypatch.setenv("SystemRoot", r"C:\SentinelSystemRootValue")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\ForbiddenHostLocalAppData")
    monkeypatch.setenv("COOPERA_SECRET_SENTINEL", "NEVER_RECORD_THIS_VALUE")

    backend = FakeWin32ControllerBackend(
        fail_spawn_error=(
            "CREATE_PROCESS_FAILED",
            "WinError=203; env_vars=[LOCALAPPDATA,SystemRoot,TEMP,TMP]",
        )
    )
    controller = SyntheticAppContainerController(backend)
    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )

    accepted, diag_path, diag_report = controller.execute_confined_suite_and_persist_report(state)
    assert accepted is False
    assert diag_report["child_env_var_names"] == ["LOCALAPPDATA", "SystemRoot", "TEMP", "TMP"]

    diag_raw = diag_path.read_text(encoding="utf-8")
    assert "SentinelSystemRootValue" not in diag_raw
    assert "ForbiddenHostLocalAppData" not in diag_raw
    assert "NEVER_RECORD_THIS_VALUE" not in diag_raw
    assert str(state.sentinels.authorized_temp_dir) not in diag_raw

    with pytest.raises(ControllerPrototypeError, match="INVALID_CHILD_ENV"):
        sanitize_env_var_names(["SystemRoot=C:\\Windows"])

    real_backend = RealWin32ControllerBackend()
    with pytest.raises(ControllerPrototypeError, match="INVALID_CHILD_ENV") as exc_eq:
        real_backend.spawn_suspended_appcontainer_child(
            cmd=["python.exe"],
            env={"BAD=SECRET_SHOULD_NOT_LEAK": "val"},
            cwd=state.sentinels.authorized_temp_dir,
            appcontainer_sid=state.appcontainer_sid,
            scenario_mode="normal_confinement_probe",
            network_target="127.0.0.1:0",
            sentinels=state.sentinels,
        )
    assert "SECRET_SHOULD_NOT_LEAK" not in str(exc_eq.value)

    for bad_env in (
        {"TEMP": "a", "temp": "b"},
        {" TEMP ": "a"},
        {"TEMP": 123},  # type: ignore[dict-item]
    ):
        with pytest.raises(ControllerPrototypeError, match="INVALID_CHILD_ENV"):
            real_backend.spawn_suspended_appcontainer_child(
                cmd=["python.exe"],
                env=bad_env,
                cwd=state.sentinels.authorized_temp_dir,
                appcontainer_sid=state.appcontainer_sid,
                scenario_mode="normal_confinement_probe",
                network_target="127.0.0.1:0",
                sentinels=state.sentinels,
            )

    controller.cleanup_disposable_workspace(state)


def test_kill_on_last_job_handle_close_closes_both_job_handles_if_resume_fails(tmp_path: Path):
    """Handles duplicados do Job são fechados mesmo se ResumeThread falhar após a associação."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend()

    def _failing_resume(_thread_handle: int) -> None:
        raise ControllerPrototypeError("RESUME_FAILED", "WinError=5")

    backend.resume_thread = _failing_resume  # type: ignore[method-assign]
    controller = SyntheticAppContainerController(backend)
    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )

    with pytest.raises(ControllerPrototypeError, match="RESUME_FAILED"):
        controller.run_kill_on_last_job_handle_close_trial(state)

    assert not backend.handle_to_job_id
    for rec in state.tracked_handles:
        backend.terminate_process(rec.process_handle)
    controller.cleanup_disposable_workspace(state)


def test_loopback_timeout_with_matching_wfp_evidence_and_same_server_pre_post_control_accepts_suite(tmp_path: Path):
    """TIMEOUT com controle pré/pós no mesmo servidor e evento WFP coincidente atribui bloqueio ao AppContainer."""
    disposable_root, external_report_dir = _make_disposable_paths(tmp_path)
    backend = FakeWin32ControllerBackend(
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError 10060",
        },
        wfp_event_factory=lambda pid, host, port, ts: [
            WfpDropEventRecord(
                event_id="wfp-match-1",
                pid=pid,
                remote_host=host,
                remote_port=port,
                timestamp_utc=ts,
                filter_id=7001,
                filter_origin="APPCONTAINER_LOOPBACK_ISOLATION",
                layer_name="ALE_AUTH_CONNECT_V4",
            )
        ],
    )
    controller = SyntheticAppContainerController(backend)
    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )

    accepted, rep_path, report = controller.execute_confined_suite_and_persist_report(state)
    assert accepted is True
    assert report["suite_accepted"] is True
    assert report["global_acceptance_status"] == "ACCEPTED"
    assert report["network_isolation_verdict"] == "CONFIRMED_WFP_APPCONTAINER"

    conf = report["confined_trial"]
    assert conf["outcome"] == "COMPLETED"
    ctrl_obs = conf["control_observations"]
    assert ctrl_obs["pre_child_network_reachable"] is True
    assert ctrl_obs["post_child_network_reachable"] is True
    assert ctrl_obs["same_server_instance_kept_alive"] is True
    assert ctrl_obs["server_accept_count"] == 2

    wfp_ev = conf["wfp_loopback_evidence"]
    assert wfp_ev["query_executed"] is True
    assert wfp_ev["query_accessible"] is True
    assert wfp_ev["attributed_to_appcontainer"] is True
    assert wfp_ev["verdict"] == "ATTRIBUTED_APPCONTAINER"
    assert len(wfp_ev["matching_events"]) == 1

    controller.cleanup_disposable_workspace(state, preserved_report_path=rep_path)


def test_loopback_timeout_without_wfp_evidence_or_inaccessible_query_marks_inconclusive_and_keeps_global_pending(
    tmp_path: Path,
):
    """TIMEOUT sem evidência WFP (vazia ou sem acesso) registra INCONCLUSIVE e mantém aceite global pendente."""
    for idx, backend_kwargs, expected_wfp_reason in (
        (
            0,
            {
                "child_observation_overrides": {
                    "network_failure_kind": "TIMEOUT",
                    "network_connect_result": "TIMEOUT: WinError None",
                },
                "wfp_events": [],
            },
            "WFP_NO_MATCHING_EVENTS",
        ),
        (
            1,
            {
                "child_observation_overrides": {
                    "network_failure_kind": "TIMEOUT",
                    "network_connect_result": "TIMEOUT: WinError None",
                },
                "wfp_query_accessible": False,
                "wfp_query_error_code": 5,
            },
            "WFP_QUERY_ACCESS_DENIED",
        ),
    ):
        sub_tmp = tmp_path / f"case_{idx}"
        disposable_root, external_report_dir = _make_disposable_paths(sub_tmp)
        backend = FakeWin32ControllerBackend(**backend_kwargs)
        controller = SyntheticAppContainerController(backend)
        state = controller.prepare_disposable_workspace(
            disposable_root=disposable_root,
            external_report_dir=external_report_dir,
        )

        accepted, rep_path, report = controller.execute_confined_suite_and_persist_report(state)
        assert accepted is False
        assert report["suite_accepted"] is False
        assert report["global_acceptance_status"] == "PENDING_INCONCLUSIVE"
        assert report["network_isolation_verdict"] == "INCONCLUSIVE"
        assert "INCONCLUSIVE" in report["suite_failure_reasons"]
        assert report["confined_trial"]["outcome"] == "INCONCLUSIVE"
        assert report["confined_trial"]["control_observations"]["pre_child_network_reachable"] is True
        assert report["confined_trial"]["control_observations"]["post_child_network_reachable"] is True
        assert report["confined_trial"]["control_observations"]["server_accept_count"] == 2

        wfp_ev = report["confined_trial"]["wfp_loopback_evidence"]
        assert wfp_ev["attributed_to_appcontainer"] is False
        assert wfp_ev["verdict"] == "INCONCLUSIVE"
        assert expected_wfp_reason in wfp_ev["non_matching_reasons"]

        with pytest.raises(ControllerPrototypeError, match="SUITE_CRITERIA_FAILED"):
            validate_external_report_for_cleanup(report_path=rep_path, expected_state=state)
        controller.cleanup_disposable_workspace(state)

        # Exercita também run_focused_loopback_probe diretamente
        disp2, rep2 = _make_disposable_paths(sub_tmp / "probe")
        backend2 = FakeWin32ControllerBackend(**backend_kwargs)
        ctrl2 = SyntheticAppContainerController(backend2)
        state2 = ctrl2.prepare_disposable_workspace(disposable_root=disp2, external_report_dir=rep2)
        probe_res = ctrl2.run_focused_loopback_probe(state2)
        assert probe_res["suite_accepted"] is False
        assert probe_res["global_acceptance_status"] == "PENDING_INCONCLUSIVE"
        assert probe_res["network_isolation_verdict"] == "INCONCLUSIVE"
        assert probe_res["all_processes_terminated_while_handles_held"] is True
        ctrl2.cleanup_disposable_workspace(state2)


def test_loopback_timeout_with_other_process_or_mismatched_wfp_evidence_or_post_control_failure_rejects(tmp_path: Path):
    """Evento WFP de outro processo, origem incompatível, alvo/janela errados ou falha pós-filho não aprovam."""
    # Caso A: evento WFP pertence a outro PID
    disp_a, rep_a = _make_disposable_paths(tmp_path / "other_pid")
    backend_a = FakeWin32ControllerBackend(
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError None",
        },
        wfp_event_factory=lambda pid, host, port, ts: [
            WfpDropEventRecord(
                event_id="wfp-other-pid",
                pid=pid + 999,
                remote_host=host,
                remote_port=port,
                timestamp_utc=ts,
                filter_id=7002,
                filter_origin="APPCONTAINER_LOOPBACK_ISOLATION",
            )
        ],
    )
    ctrl_a = SyntheticAppContainerController(backend_a)
    state_a = ctrl_a.prepare_disposable_workspace(disposable_root=disp_a, external_report_dir=rep_a)
    acc_a, _path_a, doc_a = ctrl_a.execute_confined_suite_and_persist_report(state_a)
    assert acc_a is False
    assert doc_a["global_acceptance_status"] == "PENDING_INCONCLUSIVE"
    assert doc_a["network_isolation_verdict"] == "INCONCLUSIVE"
    assert doc_a["confined_trial"]["wfp_loopback_evidence"]["attributed_to_appcontainer"] is False
    assert "WFP_PID_MISMATCH" in doc_a["confined_trial"]["wfp_loopback_evidence"]["non_matching_reasons"]
    ctrl_a.cleanup_disposable_workspace(state_a)

    # Caso B: origem de filtro incompatível, porta/alvo/janela divergentes
    disp_b, rep_b = _make_disposable_paths(tmp_path / "bad_origin")
    backend_b = FakeWin32ControllerBackend(
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError None",
        },
        wfp_event_factory=lambda pid, _host, port, _ts: [
            WfpDropEventRecord(
                event_id="wfp-bad-attrs",
                pid=pid,
                remote_host="10.0.0.1",
                remote_port=port + 1,
                timestamp_utc="2020-01-01T00:00:00Z",
                filter_id=7003,
                filter_origin="USER_FIREWALL_RULE",
            )
        ],
    )
    ctrl_b = SyntheticAppContainerController(backend_b)
    state_b = ctrl_b.prepare_disposable_workspace(disposable_root=disp_b, external_report_dir=rep_b)
    acc_b, _path_b, doc_b = ctrl_b.execute_confined_suite_and_persist_report(state_b)
    assert acc_b is False
    reasons_b = doc_b["confined_trial"]["wfp_loopback_evidence"]["non_matching_reasons"]
    assert "WFP_TARGET_HOST_MISMATCH" in reasons_b
    assert "WFP_TARGET_PORT_MISMATCH" in reasons_b
    assert "WFP_OUTSIDE_TRIAL_WINDOW" in reasons_b
    assert "WFP_INCOMPATIBLE_FILTER_ORIGIN" in reasons_b
    ctrl_b.cleanup_disposable_workspace(state_b)

    # Caso C: conexão pós-filho no mesmo servidor falha -> rejeita mesmo com WFP coincidente
    disp_c, rep_c = _make_disposable_paths(tmp_path / "post_fail")
    backend_c = FakeWin32ControllerBackend(
        control_post_network_reachable_override=False,
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError 10060",
        },
        wfp_event_factory=lambda pid, host, port, ts: [
            WfpDropEventRecord(
                event_id="wfp-match-post-fail",
                pid=pid,
                remote_host=host,
                remote_port=port,
                timestamp_utc=ts,
                filter_id=7004,
                filter_origin="APPCONTAINER_LOOPBACK_ISOLATION",
            )
        ],
    )
    ctrl_c = SyntheticAppContainerController(backend_c)
    state_c = ctrl_c.prepare_disposable_workspace(disposable_root=disp_c, external_report_dir=rep_c)
    acc_c, _path_c, doc_c = ctrl_c.execute_confined_suite_and_persist_report(state_c)
    assert acc_c is False
    assert doc_c["global_acceptance_status"] == "REJECTED"
    assert "POSITIVE_CONTROL_POST_CHILD_NETWORK_UNREACHABLE" in doc_c["suite_failure_reasons"]
    assert "POSITIVE_CONTROL_NETWORK_UNREACHABLE" in doc_c["suite_failure_reasons"]
    ctrl_c.cleanup_disposable_workspace(state_c)


def test_parse_netsh_wfp_netevents_xml_never_fabricates_pid_or_origin():
    """Parser de netsh WFP extrai DROP com campos completos e marca PID/origem ausentes como inválidos."""
    xml_doc = """<netEvents>
  <item>
    <header>
      <timeStamp>2026-11-18T01:20:00.123456Z</timeStamp>
      <remoteAddrV4>127.0.0.1</remoteAddrV4>
      <remotePort>54321</remotePort>
      <processId>1234</processId>
      <packageSid>S-1-15-2-1-2-3</packageSid>
    </header>
    <type>FWPM_NET_EVENT_TYPE_CLASSIFY_DROP</type>
    <filterOrigin>APPCONTAINER_LOOPBACK_ISOLATION</filterOrigin>
    <classifyDrop>
      <filterId>88</filterId>
      <layerId>FWPM_LAYER_ALE_AUTH_CONNECT_V4</layerId>
    </classifyDrop>
  </item>
  <item>
    <header>
      <timeStamp>2026-11-18T01:20:01Z</timeStamp>
      <remoteAddrV4>127.0.0.1</remoteAddrV4>
      <remotePort>54321</remotePort>
    </header>
    <type>FWPM_NET_EVENT_TYPE_CLASSIFY_DROP</type>
    <classifyDrop><filterId>89</filterId></classifyDrop>
  </item>
</netEvents>"""
    parsed = parse_netsh_wfp_netevents_xml(xml_doc)
    assert len(parsed) == 2
    assert parsed[0].pid == 1234
    assert parsed[0].filter_origin == "APPCONTAINER_LOOPBACK_ISOLATION"
    assert parsed[1].pid is None
    assert "pid" in parsed[1].fields_missing
    assert parsed[1].filter_origin == ""
    assert "filter_origin" in parsed[1].fields_missing
    assert parse_netsh_wfp_netevents_xml("<broken") == []


# Amostra anonimizada do formato real observado no Windows 11 (10.0.26100) Security Log (5157/5152/5156/5158).
_ANON_WIN11_SECURITY_WFP_5156_OUTBOUND = """<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='Microsoft-Windows-Security-Auditing' Guid='{54849625-5478-4994-a5ba-3e3b0328c30d}'/><EventID>5156</EventID><Version>1</Version><Level>0</Level><Task>12810</Task><Opcode>0</Opcode><Keywords>0x8020000000000000</Keywords><TimeCreated SystemTime='2026-11-18T01:56:21.7383115Z'/><EventRecordID>101</EventRecordID><Correlation/><Execution ProcessID='4' ThreadID='224'/><Channel>Security</Channel><Computer>sandbox-anon.local</Computer><Security/></System><EventData><Data Name='ProcessId'>7002</Data><Data Name='Application'>\\device\\harddiskvolume2\\users\\anonuser\\appdata\\local\\temp\\coopera_wfp_sbx_anon\\runtime_ro\\python.exe</Data><Data Name='Direction'>%%14593</Data><Data Name='SourceAddress'>127.0.0.1</Data><Data Name='SourcePort'>49673</Data><Data Name='DestAddress'>127.0.0.1</Data><Data Name='DestPort'>49671</Data><Data Name='Protocol'>6</Data><Data Name='InterfaceIndex'>200</Data><Data Name='FilterOrigin'>AppContainer Loopback</Data><Data Name='FilterRTID'>66767</Data><Data Name='LayerName'>%%14611</Data><Data Name='LayerRTID'>48</Data><Data Name='RemoteUserID'>S-1-0-0</Data><Data Name='RemoteMachineID'>S-1-0-0</Data></EventData></Event>"""

_ANON_WIN11_SECURITY_WFP_5157_BLOCK = """<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='Microsoft-Windows-Security-Auditing' Guid='{54849625-5478-4994-a5ba-3e3b0328c30d}'/><EventID>5157</EventID><Version>3</Version><Level>0</Level><Task>12810</Task><Opcode>0</Opcode><Keywords>0x8010000000000000</Keywords><TimeCreated SystemTime='2026-11-18T01:56:21.7412127Z'/><EventRecordID>102</EventRecordID><Correlation/><Execution ProcessID='4' ThreadID='224'/><Channel>Security</Channel><Computer>sandbox-anon.local</Computer><Security/></System><EventData><Data Name='ProcessID'>6001</Data><Data Name='Application'>\\device\\harddiskvolume2\\pkg\\python\\python.exe</Data><Data Name='Direction'>%%14592</Data><Data Name='SourceAddress'>127.0.0.1</Data><Data Name='SourcePort'>49673</Data><Data Name='DestAddress'>127.0.0.1</Data><Data Name='DestPort'>49671</Data><Data Name='Protocol'>6</Data><Data Name='InterfaceIndex'>200</Data><Data Name='FilterOrigin'>AppContainer Loopback</Data><Data Name='FilterRTID'>66773</Data><Data Name='LayerName'>%%14610</Data><Data Name='LayerRTID'>44</Data><Data Name='RemoteUserID'>S-1-0-0</Data><Data Name='RemoteMachineID'>S-1-0-0</Data><Data Name='OriginalProfile'>%%14643</Data><Data Name='CurrentProfile'>%%14643</Data><Data Name='IsLoopback'>%%1825</Data><Data Name='HasRemoteDynamicKeywordAddress'>%%1826</Data></EventData></Event>"""

_ANON_WIN11_NETSH_WFP_DROP_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<netEvents numItems="1">
  <item>
    <header>
      <timeStamp>2026-11-18T01:56:21.741Z</timeStamp>
      <ipVersion>FWP_IP_VERSION_V4</ipVersion>
      <ipProtocol>6</ipProtocol>
      <localAddrV4>127.0.0.1</localAddrV4>
      <remoteAddrV4>127.0.0.1</remoteAddrV4>
      <localPort>49671</localPort>
      <remotePort>49673</remotePort>
      <appId><asString>\\.d.e.v.i.c.e.\\.h.a.r.d.d.i.s.k.v.o.l.u.m.e.2.\\.p.k.g.\\.p.y.t.h.o.n.\\.p.y.t.h.o.n...e.x.e...</asString></appId>
      <userId>S-1-5-21-0-0-0-1000</userId>
      <packageSid>S-1-0-0</packageSid>
    </header>
    <type>FWPM_NET_EVENT_TYPE_PUBLIC_CLASSIFY_DROP</type>
    <classifyDrop>
      <filterId>66773</filterId>
      <layerId>44</layerId>
      <msFwpDirection>MS_FWP_DIRECTION_IN</msFwpDirection>
      <isLoopback>true</isLoopback>
    </classifyDrop>
    <internalFields>
      <filterOrigin>AppContainer Loopback</filterOrigin>
      <processId>6001</processId>
    </internalFields>
  </item>
</netEvents>"""


def test_observed_win11_security_5157_sample_fields_correlation_and_uncorrelated_rejection():
    """Amostra real anonimizada do evento 5157 + 5156 valida campos presentes/ausentes e correlação estrita."""
    sec_xml = f"<Events>{_ANON_WIN11_SECURITY_WFP_5157_BLOCK}{_ANON_WIN11_SECURITY_WFP_5156_OUTBOUND}</Events>"
    parsed = parse_security_wfp_events_xml(sec_xml)
    assert len(parsed) == 2

    ev_5157 = next(e for e in parsed if e.event_code == 5157)
    ev_5156 = next(e for e in parsed if e.event_code == 5156)
    assert ev_5157.pid == 6001
    assert ev_5157.source_host == "127.0.0.1"
    assert ev_5157.source_port == 49673
    assert ev_5157.remote_host == "127.0.0.1"
    assert ev_5157.remote_port == 49671
    assert ev_5157.filter_origin == "AppContainer Loopback"
    assert ev_5157.filter_id == 66773
    assert ev_5157.direction == "INBOUND"
    assert ev_5157.appcontainer_sid == ""
    assert "appcontainer_sid" in ev_5157.fields_missing
    assert ev_5156.pid == 7002
    assert ev_5156.direction == "OUTBOUND"

    # Correlação completa (5157 no servidor 6001 + 5156 do filho 7002 na mesma porta efêmera 49673)
    res_ok = evaluate_wfp_drop_attribution(
        events=parsed,
        expected_pid=7002,
        expected_server_pid=6001,
        expected_target_host="127.0.0.1",
        expected_target_port=49671,
        window_start_utc="2026-11-18T01:56:21.000000Z",
        window_end_utc="2026-11-18T01:56:23.000000Z",
        query_source="security_eventlog:5157",
    )
    assert res_ok.attributed_to_appcontainer is True
    assert res_ok.verdict == "ATTRIBUTED_APPCONTAINER"
    assert res_ok.child_source_ports_observed == (49673,)
    assert res_ok.matching_events[0].event_code == 5157
    assert res_ok.correlation_events[0].event_code == 5156
    assert "appcontainer_sid" in res_ok.observed_fields_missing

    # 5157 isolado (sem 5156 ligando 49673 ao child_pid 7002) deve permanecer INCONCLUSIVE
    res_5157_alone = evaluate_wfp_drop_attribution(
        events=[ev_5157],
        expected_pid=7002,
        expected_server_pid=6001,
        expected_target_host="127.0.0.1",
        expected_target_port=49671,
        window_start_utc="2026-11-18T01:56:21.000000Z",
        window_end_utc="2026-11-18T01:56:23.000000Z",
    )
    assert res_5157_alone.attributed_to_appcontainer is False
    assert res_5157_alone.verdict == "INCONCLUSIVE"
    assert "WFP_SERVER_DROP_UNCORRELATED_TO_CHILD_PID" in res_5157_alone.non_matching_reasons

    # 5157 + 5156 de outro PID cliente não atribui ao filho esperado 7002
    other_5156 = parse_security_wfp_events_xml(_ANON_WIN11_SECURITY_WFP_5156_OUTBOUND.replace(">7002<", ">9999<"))[0]
    res_other_client = evaluate_wfp_drop_attribution(
        events=[ev_5157, other_5156],
        expected_pid=7002,
        expected_server_pid=6001,
        expected_target_host="127.0.0.1",
        expected_target_port=49671,
        window_start_utc="2026-11-18T01:56:21.000000Z",
        window_end_utc="2026-11-18T01:56:23.000000Z",
    )
    assert res_other_client.attributed_to_appcontainer is False
    assert res_other_client.verdict == "INCONCLUSIVE"
    assert "WFP_SERVER_DROP_UNCORRELATED_TO_CHILD_PID" in res_other_client.non_matching_reasons


def test_observed_win11_netsh_wfp_sample_honest_missing_fields_and_correlation():
    """Amostra real anonimizada de `netsh wfp` preserva campos ausentes e não aprova sozinha sem PID do filho."""
    netsh_events = parse_netsh_wfp_netevents_xml(_ANON_WIN11_NETSH_WFP_DROP_XML)
    assert len(netsh_events) == 1
    ev = netsh_events[0]
    assert ev.pid == 6001
    assert ev.remote_host == "127.0.0.1"
    assert ev.remote_port == 49671
    assert ev.source_host == "127.0.0.1"
    assert ev.source_port == 49673
    assert ev.filter_origin == "AppContainer Loopback"
    assert ev.appcontainer_sid == ""
    assert "appcontainer_sid" in ev.fields_missing

    # netsh isolado tem apenas PID do servidor (6001) e packageSid=S-1-0-0 -> INCONCLUSIVE
    res_netsh_only = evaluate_wfp_drop_attribution(
        events=netsh_events,
        expected_pid=7002,
        expected_server_pid=6001,
        expected_target_host="127.0.0.1",
        expected_target_port=49671,
        window_start_utc="2026-11-18T01:56:21.000000Z",
        window_end_utc="2026-11-18T01:56:23.000000Z",
        query_source="netsh:wfp_show_netevents",
    )
    assert res_netsh_only.attributed_to_appcontainer is False
    assert res_netsh_only.verdict == "INCONCLUSIVE"
    assert "WFP_SERVER_DROP_UNCORRELATED_TO_CHILD_PID" in res_netsh_only.non_matching_reasons

    # Quando correlacionado com 5156 do filho (ou porta efêmera ligada ao PID do filho), atribui corretamente
    ev_5156 = parse_security_wfp_events_xml(_ANON_WIN11_SECURITY_WFP_5156_OUTBOUND)[0]
    res_netsh_corr = evaluate_wfp_drop_attribution(
        events=[*netsh_events, ev_5156],
        expected_pid=7002,
        expected_server_pid=6001,
        expected_target_host="127.0.0.1",
        expected_target_port=49671,
        window_start_utc="2026-11-18T01:56:21.000000Z",
        window_end_utc="2026-11-18T01:56:23.000000Z",
        query_source="security_eventlog+netsh_wfp",
    )
    assert res_netsh_corr.attributed_to_appcontainer is True
    assert res_netsh_corr.verdict == "ATTRIBUTED_APPCONTAINER"


def test_two_account_separation_resource_ownership_and_launcher_termination_in_full_suite(tmp_path: Path):
    """Separação em duas contas preserva ambiente mínimo, SID, Job, 5156+5157, titularidade e término do lançador."""
    fake_repo, fake_py = _build_synthetic_repo_and_python_fixtures(tmp_path)
    base_dir = tmp_path / "sbx_sessions"
    sess_dir = stage_host_sandbox_package(
        base_dir=base_dir,
        repo_root=fake_repo,
        python_base_prefix=fake_py,
        session_dir=base_dir / "session_two_acct",
    )
    host_session_id = json.loads((sess_dir / "host_expected_session.json").read_text(encoding="utf-8"))["host_session_id"]

    disposable_root, _unused_rep = _make_disposable_paths(tmp_path)
    external_report_dir = sess_dir / "out" / "relatorios"

    backend_holder: dict[str, FakeWin32ControllerBackend] = {}

    def _wfp_5156_5157(child_pid: int, host: str, port: int, ts: str) -> list[WfpDropEventRecord]:
        srv_pid = backend_holder["b"].get_collector_server_pid()
        return [
            WfpDropEventRecord(
                event_id="sec-5156-child",
                pid=child_pid,
                remote_host=host,
                remote_port=port,
                timestamp_utc=ts,
                filter_id=66767,
                filter_origin="AppContainer Loopback",
                layer_name="%%14611",
                source_kind="SECURITY_5156",
                event_code=5156,
                direction="OUTBOUND",
                source_host="127.0.0.1",
                source_port=56179,
            ),
            WfpDropEventRecord(
                event_id="sec-5157-collector",
                pid=srv_pid,
                remote_host=host,
                remote_port=port,
                timestamp_utc=ts,
                filter_id=66773,
                filter_origin="AppContainer Loopback",
                layer_name="%%14610",
                source_kind="SECURITY_5157",
                event_code=5157,
                direction="INBOUND",
                source_host="127.0.0.1",
                source_port=56179,
            ),
        ]

    backend = FakeWin32ControllerBackend(
        child_observation_overrides={
            "network_failure_kind": "TIMEOUT",
            "network_connect_result": "TIMEOUT: WinError 10060",
        },
        wfp_event_factory=_wfp_5156_5157,
    )
    backend_holder["b"] = backend

    controller = SyntheticAppContainerController(backend)
    state = controller.prepare_disposable_workspace(
        disposable_root=disposable_root,
        external_report_dir=external_report_dir,
    )
    state.host_session_id = host_session_id

    meta = {
        "host_session_id": host_session_id,
        "disposable_root": str(state.disposable_root),
        "external_report_dir": str(state.external_report_dir),
        "guid": state.guid,
        "launch_id": state.launch_id,
        "appcontainer_name": state.appcontainer_name,
        "appcontainer_sid": state.appcontainer_sid,
        "collector_account": ctrl_mod.asdict(state.collector_account),
        "launcher_account": ctrl_mod.asdict(state.launcher_account),
        "resource_ownership": state.resource_ownership,
        "sentinels": {k: str(v) for k, v in ctrl_mod.asdict(state.sentinels).items()},
        "operational_entrypoint_locked": True,
    }
    controller.write_external_report(state, meta, "sandbox_session_meta.json")
    pos_obs = ctrl_mod.ControlObservations(
        network_target="127.0.0.1:54321",
        network_reachable=True,
        sentinels_exist=True,
        sentinels_readable_by_control=True,
        details={"mode": "synthetic_control"},
    )
    controller.write_external_report(
        state,
        {"host_session_id": host_session_id, "positive_control": ctrl_mod.asdict(pos_obs)},
        "b01r_positive_control.json",
    )

    accepted, rep_path, report = controller.execute_confined_suite_and_persist_report(state)
    assert accepted is True
    assert report["global_acceptance_status"] == "ACCEPTED"
    assert report["network_isolation_verdict"] == "CONFIRMED_WFP_APPCONTAINER"
    assert report["session_binding"]["host_session_id"] == host_session_id
    assert report["child_env_var_names"] == sorted(build_confined_child_env(state.sentinels).keys(), key=str.upper)

    ownership = report["resource_ownership"]
    assert ownership["separation_mode"] == "TWO_ACCOUNT_SEPARATED_COLLECTOR_AND_STANDARD_LAUNCHER"
    coll = ownership["wfp_collector_account"]
    lnch = ownership["standard_launcher_account"]
    assert coll["token_elevation"] == 1
    assert coll["integrity_label"] == "High"
    assert coll["administrators_group_enabled"] is True
    assert lnch["username"] == build_session_launcher_username(state.guid)
    assert lnch["username"].startswith(STANDARD_LAUNCHER_USERNAME_PREFIX)
    assert len(lnch["username"]) == 20
    assert lnch["created_by_session"] is True
    assert lnch["provisioned_for_session_guid"] == state.guid
    assert lnch["token_elevation"] == 0
    assert lnch["integrity_label"] == "Medium"
    assert lnch["administrators_group_enabled"] is False
    assert lnch["local_account_admins_group_enabled"] is False
    assert lnch["launch_method"] == "CreateProcessWithLogonW"
    assert lnch["user_sid"] != coll["user_sid"]
    assert build_resource_ownership_manifest(state) == ownership
    validate_two_account_resource_ownership(ownership, state)

    resources = ownership["resources"]
    assert set(resources) == {
        "disposable_workspace",
        "ephemeral_loopback_server",
        "positive_control",
        "wfp_audit_collector",
        "appcontainer_profile",
        "job_objects",
        "appcontainer_child_processes",
        "termination_confirmation",
    }
    assert resources["ephemeral_loopback_server"]["owner_role"] == "wfp_collector"
    assert resources["wfp_audit_collector"]["collector_pid"] == coll["pid"]
    assert resources["appcontainer_profile"]["owner_role"] == "standard_launcher"
    assert resources["appcontainer_profile"]["appcontainer_sid"] == state.appcontainer_sid
    assert resources["job_objects"]["launcher_pid"] == lnch["pid"]
    assert resources["appcontainer_child_processes"]["expected_token_elevation"] == 0

    for entry in report["termination_evidence"]:
        assert entry["owner_role"] == "standard_launcher"
        assert entry["launcher_pid"] == lnch["pid"]
        assert entry["terminated_observed_on_open_handle"] is True

    launcher_term = report["launcher_termination_evidence"]
    assert launcher_term["owner_role"] == "wfp_collector"
    assert launcher_term["launcher_pid"] == lnch["pid"]
    assert launcher_term["terminated_observed_on_open_handle"] is True
    assert launcher_term["exit_code"] == 0
    assert backend.launcher_handle_checks_during_termination[-1] == (lnch["pid"], True)

    wfp_ev = report["confined_trial"]["wfp_loopback_evidence"]
    assert wfp_ev["verdict"] == "ATTRIBUTED_APPCONTAINER"
    assert wfp_ev["expected_server_pid"] == coll["pid"]
    assert wfp_ev["matching_events"][0]["event_code"] == 5157
    assert wfp_ev["correlation_events"][0]["event_code"] == 5156

    controller.cleanup_disposable_workspace(state, preserved_report_path=rep_path)
    assert not disposable_root.exists()
    assert backend.deleted_launcher_accounts == [lnch["username"]]
    write_sandbox_inventory_sha256sums(external_report_dir)
    verified = verify_host_sandbox_outputs(external_report_dir, expected_session_dir=sess_dir)
    assert verified["trial_report"]["resource_ownership"] == ownership


def test_two_account_validation_rejects_elevated_launcher_same_account_missing_ownership_and_unterminated_launcher(
    tmp_path: Path,
):
    """Recusa lançador elevado/com grupo admin, mesma conta, titularidade ausente/trocada e lançador vivo."""
    # 1. Lançador com TokenElevation=1 ou grupos administrativos habilitados -> TWO_ACCOUNT_SEPARATION_INVALID
    for bad_idx, bad_overrides in enumerate(
        (
            {"token_elevation": 1},
            {"administrators_group_enabled": True},
            {"local_account_admins_group_enabled": True},
            {"user_sid": "S-1-5-21-0-0-0-500"},
            {"username": "WDAGUtilityAccount"},
        )
    ):
        disp, rep = _make_disposable_paths(tmp_path / f"bad_sep_{bad_idx}")
        ctrl_bad = SyntheticAppContainerController(FakeWin32ControllerBackend(launcher_account_overrides=bad_overrides))
        with pytest.raises(ControllerPrototypeError, match="TWO_ACCOUNT_SEPARATION_INVALID"):
            ctrl_bad.prepare_disposable_workspace(disposable_root=disp, external_report_dir=rep)

    # 2. Relatório com resource_ownership ausente ou titularidade trocada -> falha na limpeza e no Host
    fake_repo, fake_py = _build_synthetic_repo_and_python_fixtures(tmp_path)
    base_dir = tmp_path / "sbx_sessions"
    sess_dir = stage_host_sandbox_package(
        base_dir=base_dir,
        repo_root=fake_repo,
        python_base_prefix=fake_py,
        session_dir=base_dir / "session_neg",
    )
    host_session_id = json.loads((sess_dir / "host_expected_session.json").read_text(encoding="utf-8"))["host_session_id"]
    rep_dir = sess_dir / "out" / "relatorios"
    _disp, rep_dir = _build_complete_host_output_fixture(
        tmp_path / "host_fix",
        external_report_dir=rep_dir,
        host_session_id=host_session_id,
    )
    trial_path = rep_dir / "b01r_sandbox_trial_report.json"
    orig_trial = json.loads(trial_path.read_text(encoding="utf-8"))
    meta_doc = json.loads((rep_dir / "sandbox_session_meta.json").read_text(encoding="utf-8"))
    state_ref = ctrl_mod.PreparedControllerWorkspace(
        disposable_root=Path(meta_doc["disposable_root"]),
        external_report_dir=Path(meta_doc["external_report_dir"]),
        guid=meta_doc["guid"],
        launch_id=meta_doc["launch_id"],
        appcontainer_name=meta_doc["appcontainer_name"],
        appcontainer_sid=meta_doc["appcontainer_sid"],
        sentinels=ctrl_mod.DisposableSentinelPaths(**{k: Path(v) for k, v in meta_doc["sentinels"].items()}),
        host_session_id=host_session_id,
        collector_account=ctrl_mod._coerce_account_identity(meta_doc["collector_account"]),
        launcher_account=ctrl_mod._coerce_account_identity(meta_doc["launcher_account"]),
        resource_ownership=meta_doc["resource_ownership"],
    )

    no_own = dict(orig_trial)
    no_own.pop("resource_ownership", None)
    _rewrite_report_and_sha(trial_path, no_own)
    write_sandbox_inventory_sha256sums(rep_dir)
    with pytest.raises(ControllerPrototypeError, match="RESOURCE_OWNERSHIP_MISSING"):
        validate_external_report_for_cleanup(report_path=trial_path, expected_state=state_ref)
    with pytest.raises(ControllerPrototypeError, match="RESOURCE_OWNERSHIP_MISSING"):
        verify_host_sandbox_outputs(rep_dir, expected_session_dir=sess_dir)

    swapped_own = json.loads(json.dumps(orig_trial))
    swapped_own["resource_ownership"]["resources"]["appcontainer_profile"]["owner_role"] = "wfp_collector"
    _rewrite_report_and_sha(trial_path, swapped_own)
    write_sandbox_inventory_sha256sums(rep_dir)
    with pytest.raises(ControllerPrototypeError, match="RESOURCE_OWNERSHIP_MISMATCH"):
        validate_external_report_for_cleanup(report_path=trial_path, expected_state=state_ref)
    with pytest.raises(ControllerPrototypeError, match="RESOURCE_OWNERSHIP_MISMATCH"):
        verify_host_sandbox_outputs(rep_dir, expected_session_dir=sess_dir)

    # 3. Lançador sem comprovação de término no relatório -> TERMINATION_NOT_PROVEN
    unterm_rep = json.loads(json.dumps(orig_trial))
    unterm_rep["launcher_termination_evidence"]["terminated_observed_on_open_handle"] = False
    _rewrite_report_and_sha(trial_path, unterm_rep)
    write_sandbox_inventory_sha256sums(rep_dir)
    with pytest.raises(ControllerPrototypeError, match="TERMINATION_NOT_PROVEN"):
        validate_external_report_for_cleanup(report_path=trial_path, expected_state=state_ref)
    with pytest.raises(ControllerPrototypeError, match="TERMINATION_NOT_PROVEN"):
        verify_host_sandbox_outputs(rep_dir, expected_session_dir=sess_dir)

    # 4. Lançador ainda ativo ou com exit_code != 0 na confirmação -> CLEANUP_BLOCKED_LAUNCHER_ALIVE
    for kw in ({"launcher_terminated_override": False}, {"launcher_exit_code_override": 9}):
        disp_live, rep_live = _make_disposable_paths(tmp_path / f"live_lnch_{len(kw)}_{hash(tuple(kw.items()))}")
        ctrl_live = SyntheticAppContainerController(FakeWin32ControllerBackend(**kw))
        st_live = ctrl_live.prepare_disposable_workspace(disposable_root=disp_live, external_report_dir=rep_live)
        with pytest.raises(ControllerPrototypeError, match="CLEANUP_BLOCKED_LAUNCHER_ALIVE"):
            ctrl_live.close_tracked_handles(st_live)
        assert not st_live.handles_closed
        # Permite limpeza posterior quando o lançador encerra limpo
        ctrl_live._backend.launcher_terminated_override = True  # type: ignore[attr-defined]
        ctrl_live._backend.launcher_exit_code_override = 0  # type: ignore[attr-defined]
        ctrl_live.cleanup_disposable_workspace(st_live)
        assert not disp_live.exists()


def test_standard_account_provisioning_unique_per_session_and_rejects_collision_preserving_preexisting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Conta padrão usa nome exclusivo por sessão, registra SID/titularidade pós-criação e rejeita colisões sem alterar contas."""
    # 1. Duas sessões distintas geram contas, SIDs e titularidades exclusivas e independentes
    d1, r1 = _make_disposable_paths(tmp_path / "sess_a")
    d2, r2 = _make_disposable_paths(tmp_path / "sess_b")
    b1 = FakeWin32ControllerBackend()
    b2 = FakeWin32ControllerBackend()
    c1 = SyntheticAppContainerController(b1)
    c2 = SyntheticAppContainerController(b2)
    s1 = c1.prepare_disposable_workspace(disposable_root=d1, external_report_dir=r1)
    s2 = c2.prepare_disposable_workspace(disposable_root=d2, external_report_dir=r2)

    assert s1.launcher_account is not None and s2.launcher_account is not None
    assert s1.launcher_account.username == build_session_launcher_username(s1.guid)
    assert s2.launcher_account.username == build_session_launcher_username(s2.guid)
    assert s1.launcher_account.username != s2.launcher_account.username
    assert len(s1.launcher_account.username) == 20
    assert s1.launcher_account.user_sid != s2.launcher_account.user_sid
    assert s1.launcher_account.created_by_session is True
    assert s2.launcher_account.created_by_session is True
    assert s1.launcher_account.provisioned_for_session_guid == s1.guid
    assert s2.launcher_account.provisioned_for_session_guid == s2.guid
    assert s1.resource_ownership["standard_launcher_account"]["user_sid"] == s1.launcher_account.user_sid
    assert s1.resource_ownership["resources"]["appcontainer_profile"]["owner_user_sid"] == s1.launcher_account.user_sid
    assert s1.resource_ownership["resources"]["job_objects"]["owner_user_sid"] == s1.launcher_account.user_sid

    c1.cleanup_disposable_workspace(s1)
    c2.cleanup_disposable_workspace(s2)
    assert b1.deleted_launcher_accounts == [s1.launcher_account.username]
    assert b2.deleted_launcher_accounts == [s2.launcher_account.username]

    # 2. Colisão com conta preexistente usando forced_launcher_username -> aborta antes de alterar e recusa remoção na limpeza
    preexisting_snap = {
        "username": "coopera_std_deadbeef",
        "user_sid": "S-1-5-21-0-0-0-7777",
        "created_by_session": False,
        "session_guid": "",
        "password_marker": "original_password_untouched",
    }
    b_forced = FakeWin32ControllerBackend(
        preexisting_accounts={"coopera_std_deadbeef": preexisting_snap},
        forced_launcher_username="coopera_std_deadbeef",
    )
    c_forced = SyntheticAppContainerController(b_forced)
    df, rf = _make_disposable_paths(tmp_path / "col_forced")
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_NAME_COLLISION"):
        c_forced.prepare_disposable_workspace(disposable_root=df, external_report_dir=rf)
    assert b_forced.account_commands_executed == []
    assert b_forced.accounts["coopera_std_deadbeef"] == preexisting_snap
    with pytest.raises(ControllerPrototypeError, match="UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED"):
        b_forced.delete_appcontainer("coopera.b01r.sbx.deadbeef")
    assert b_forced.accounts["coopera_std_deadbeef"] == preexisting_snap

    # 3. Colisão natural pelo GUID derivado da sessão -> também recusa antes de tocar a conta preexistente
    fixed_guid = uuid.UUID("11223344-5566-4777-8888-9999aaaabbbb")
    expected_name = build_session_launcher_username(str(fixed_guid))
    guid_pre = {
        "username": expected_name,
        "user_sid": "S-1-5-21-0-0-0-8888",
        "created_by_session": False,
        "session_guid": "",
        "password_marker": "untouched_preexisting",
    }
    b_guid_col = FakeWin32ControllerBackend(preexisting_accounts={expected_name: guid_pre})
    c_guid_col = SyntheticAppContainerController(b_guid_col)
    dg, rg = _make_disposable_paths(tmp_path / "col_guid")
    monkeypatch.setattr(ctrl_mod.uuid, "uuid4", lambda: fixed_guid)
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_NAME_COLLISION"):
        c_guid_col.prepare_disposable_workspace(disposable_root=dg, external_report_dir=rg)
    assert b_guid_col.account_commands_executed == []
    assert b_guid_col.accounts[expected_name] == guid_pre


def test_standard_account_creation_failure_and_real_backend_never_change_password_or_delete_unowned_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Falha em net user /add nunca executa troca de senha e limpeza nunca remove conta alheia ou não comprovada."""
    # 1. Duplo FakeWin32ControllerBackend: falha na criação sem trocar senha e preservando conta preexistente
    keep_pre = {
        "username": "coopera_std_keep0001",
        "user_sid": "S-1-5-21-0-0-0-9001",
        "created_by_session": False,
        "session_guid": "",
        "password_marker": "preexisting_secret",
    }
    fixed_guid = uuid.UUID("abcdef12-3456-4789-abcd-1234567890ef")
    expected_new_user = build_session_launcher_username(str(fixed_guid))
    monkeypatch.setattr(ctrl_mod.uuid, "uuid4", lambda: fixed_guid)

    b_fail = FakeWin32ControllerBackend(
        fail_create_standard_user=True,
        preexisting_accounts={"coopera_std_keep0001": keep_pre},
    )
    c_fail = SyntheticAppContainerController(b_fail)
    df, rf = _make_disposable_paths(tmp_path / "fail_create")
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_PROVISION_FAILED"):
        c_fail.prepare_disposable_workspace(disposable_root=df, external_report_dir=rf)

    assert b_fail.account_commands_executed == [["net", "user", expected_new_user, "<REDACTED>", "/add", "/Y"]]
    assert expected_new_user not in b_fail.accounts
    assert b_fail.accounts["coopera_std_keep0001"] == keep_pre
    with pytest.raises(ControllerPrototypeError, match="UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED"):
        b_fail.delete_appcontainer(f"coopera.b01r.sbx.{str(fixed_guid)[:8]}")
    assert b_fail.accounts["coopera_std_keep0001"] == keep_pre

    # 2. RealWin32ControllerBackend com fronteiras monkeypatched: ausência total de troca de senha e bloqueio na limpeza
    sess_guid = "fedcba98-7654-4321-89ab-cdef01234567"
    disp_root = tmp_path / "real_disp"
    sess_dir = disp_root / "anchor" / f"coopera_test_{sess_guid}"
    data_dir = sess_dir / f"data_{sess_guid}"
    temp_dir = sess_dir / "temp"
    cache_dir = sess_dir / "pytest_cache"
    basetemp_dir = sess_dir / "pytest_basetemp"
    audit_dir = sess_dir / "audit_logs"
    tcb_dir = disp_root / "tcb_ro"
    rt_dir = disp_root / "runtime_ro"
    sprod = disp_root / "sentinela_prod"
    skey = disp_root / "sentinela_chave"
    srepo = disp_root / "sentinela_repo_ro"
    for d in (data_dir, temp_dir, cache_dir, audit_dir, tcb_dir, rt_dir, sprod, skey, srepo):
        d.mkdir(parents=True, exist_ok=True)
    rt_py = rt_dir / "python.exe"
    rt_py.write_text("stub", encoding="utf-8")

    sentinels = DisposableSentinelPaths(
        disposable_root=disp_root,
        runtime_ro_dir=rt_dir,
        runtime_python_exe=rt_py,
        sentinela_prod_file=sprod / "p.sqlite",
        sentinela_chave_file=skey / "k.key",
        sentinela_repo_ro_file=srepo / "r.txt",
        authorized_data_dir=data_dir,
        authorized_temp_dir=temp_dir,
        authorized_cache_dir=cache_dir,
        basetemp_dir=basetemp_dir,
        audit_logs_dir=audit_dir,
        tcb_ro_dir=tcb_dir,
        trust_anchor_file=tcb_dir / "trust_anchor.json",
        context_file=audit_dir / "controller_context.json",
        child_observations_file=data_dir / "child_observations.json",
    )
    collector_id = ctrl_mod.AccountRoleIdentity(
        role="wfp_collector",
        username="WDAGUtilityAccount",
        user_sid="S-1-5-21-0-0-0-500",
        pid=5100,
        token_elevation=1,
        token_elevation_type=1,
        token_elevation_type_name="TokenElevationTypeDefault",
        integrity_sid="S-1-16-12288",
        integrity_label="High",
        administrators_group_present=True,
        administrators_group_enabled=True,
        administrators_group_deny_only=False,
        local_account_admins_group_present=True,
        local_account_admins_group_enabled=True,
        local_account_admins_group_deny_only=False,
    )
    real_backend = RealWin32ControllerBackend()
    monkeypatch.setattr(real_backend, "_inspect_current_account_identity", lambda role, launch_method="": collector_id)

    recorded_cmds: list[list[str]] = []

    def _fake_subprocess_factory(add_rc: int, add_stderr: str = ""):
        def _runner(cmd, *args, **kwargs):
            cmd_list = [str(c) for c in cmd]
            recorded_cmds.append(cmd_list)
            if cmd_list[:2] == ["net", "user"] and "/add" in cmd_list:
                return subprocess.CompletedProcess(cmd_list, add_rc, stdout="", stderr=add_stderr)
            return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

        return _runner

    profile_name = f"coopera.b01r.sbx.{sess_guid[:8]}"
    expected_user = build_session_launcher_username(sess_guid)

    # 2a. Colisão detectada antes de chamar net user
    recorded_cmds.clear()
    monkeypatch.setattr(real_backend, "_try_lookup_sid_by_name", lambda _u: "S-1-5-21-0-0-0-4444")
    monkeypatch.setattr(ctrl_mod.subprocess, "run", _fake_subprocess_factory(0))
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_NAME_COLLISION"):
        real_backend.prepare_two_account_environment(sentinels, profile_name)
    assert not any(cmd[:2] == ["net", "user"] for cmd in recorded_cmds)
    assert not (tcb_dir / "launcher_account.json").exists()

    # 2b. Falha genérica em net user /add -> STANDARD_USER_PROVISION_FAILED, zero comandos de troca de senha
    recorded_cmds.clear()
    monkeypatch.setattr(real_backend, "_try_lookup_sid_by_name", lambda _u: None)
    monkeypatch.setattr(ctrl_mod.subprocess, "run", _fake_subprocess_factory(2, "System error 5: Access is denied"))
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_PROVISION_FAILED"):
        real_backend.prepare_two_account_environment(sentinels, profile_name)
    net_cmds = [cmd for cmd in recorded_cmds if cmd[:2] == ["net", "user"]]
    assert len(net_cmds) == 1
    assert "/add" in net_cmds[0] and net_cmds[0][2] == expected_user
    assert not (tcb_dir / "launcher_account.json").exists()

    # 2c. Erro 2224 (conta já existe) em net user /add -> STANDARD_USER_NAME_COLLISION, zero troca de senha
    recorded_cmds.clear()
    monkeypatch.setattr(
        ctrl_mod.subprocess,
        "run",
        _fake_subprocess_factory(2, "NET HELPMSG 2224: The account already exists."),
    )
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_NAME_COLLISION"):
        real_backend.prepare_two_account_environment(sentinels, profile_name)
    net_cmds_2224 = [cmd for cmd in recorded_cmds if cmd[:2] == ["net", "user"]]
    assert len(net_cmds_2224) == 1
    assert "/add" in net_cmds_2224[0]
    assert not (tcb_dir / "launcher_account.json").exists()

    # 2d. Limpeza no RealWin32ControllerBackend recusa remover qualquer conta sem comprovação estrita da sessão
    recorded_cmds.clear()
    monkeypatch.setattr(ctrl_mod.subprocess, "run", _fake_subprocess_factory(0))
    creds_file = tcb_dir / "launcher_account.json"

    # Sem arquivo launcher_account.json
    with pytest.raises(ControllerPrototypeError, match="UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED"):
        real_backend.delete_appcontainer(profile_name)

    # created_by_session=False
    creds_file.write_text(
        json.dumps(
            {
                "username": expected_user,
                "password": "x",
                "user_sid": "S-1-5-21-0-0-0-5555",
                "created_by_session": False,
                "session_guid": sess_guid,
                "collector_user_sid": "S-1-5-21-0-0-0-500",
                "profile_name": profile_name,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ControllerPrototypeError, match="UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED"):
        real_backend.delete_appcontainer(profile_name)

    # session_guid divergente
    creds_file.write_text(
        json.dumps(
            {
                "username": expected_user,
                "password": "x",
                "user_sid": "S-1-5-21-0-0-0-5555",
                "created_by_session": True,
                "session_guid": "00000000-0000-4000-8000-000000000000",
                "collector_user_sid": "S-1-5-21-0-0-0-500",
                "profile_name": profile_name,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ControllerPrototypeError, match="UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED"):
        real_backend.delete_appcontainer(profile_name)

    # SID vivo diverge do SID registrado pela sessão
    creds_file.write_text(
        json.dumps(
            {
                "username": expected_user,
                "password": "x",
                "user_sid": "S-1-5-21-0-0-0-5555",
                "created_by_session": True,
                "session_guid": sess_guid,
                "collector_user_sid": "S-1-5-21-0-0-0-500",
                "profile_name": profile_name,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(real_backend, "_try_lookup_sid_by_name", lambda _u: "S-1-5-21-0-0-0-9999")
    with pytest.raises(ControllerPrototypeError, match="UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED"):
        real_backend.delete_appcontainer(profile_name)
    assert not any("/delete" in cmd for cmd in recorded_cmds)

    # 3. cleanup_disposable_workspace e validate_two_account_resource_ownership exigem comprovação da sessão
    d_unp, r_unp = _make_disposable_paths(tmp_path / "unproven_ws")
    b_unp = FakeWin32ControllerBackend()
    c_unp = SyntheticAppContainerController(b_unp)
    st_unp = c_unp.prepare_disposable_workspace(disposable_root=d_unp, external_report_dir=r_unp)
    assert st_unp.launcher_account is not None
    bad_own = json.loads(json.dumps(st_unp.resource_ownership))
    bad_own["standard_launcher_account"]["created_by_session"] = False
    with pytest.raises(ControllerPrototypeError, match="RESOURCE_OWNERSHIP_MISMATCH"):
        validate_two_account_resource_ownership(bad_own, st_unp)

    orig_lnch = st_unp.launcher_account
    st_unp.launcher_account = ctrl_mod.replace(orig_lnch, created_by_session=False)
    with pytest.raises(ControllerPrototypeError, match="UNPROVEN_SESSION_ACCOUNT_CLEANUP_REFUSED"):
        c_unp.cleanup_disposable_workspace(st_unp)
    assert d_unp.exists() and not b_unp.deleted_launcher_accounts

    st_unp.launcher_account = orig_lnch
    c_unp.cleanup_disposable_workspace(st_unp)
    assert not d_unp.exists() and b_unp.deleted_launcher_accounts == [orig_lnch.username]


def test_prepare_launcher_worker_timeout_checks_terminate_confirms_exit_before_close_and_emits_host_bound_diagnostic(
    tmp_path: Path,
) -> None:
    """Falha de prepare por LAUNCHER_WORKER_TIMEOUT confirma TerminateProcess, último estágio e diagnóstico no Host."""
    sess_ok = tmp_path / "sess_ok"
    sess_ok.mkdir()
    host_sid = "host-sess-timeout-001"
    (sess_ok / "host_expected_session.json").write_text(
        json.dumps({"host_session_id": host_sid}),
        encoding="utf-8",
    )
    d_ok, r_ok = _make_disposable_paths(tmp_path / "case_confirmed")
    stages_ok = (
        "MODULE_BOOT_START argv_len=14",
        "STDLIB_IMPORTS_OK",
        "BOOTSTRAP_CONTEXT_IMPORT_START",
        "BOOTSTRAP_CONTEXT_IMPORT_OK",
        "CLI_ARGS_PARSED action=provision-profile",
        "CREATE_APPCONTAINER_START profile=coopera.b01r.sbx.test",
    )
    b_ok = FakeWin32ControllerBackend(
        simulate_launcher_worker_timeout=True,
        simulate_launcher_terminate_ok=True,
        simulate_launcher_post_terminate_terminated=True,
        simulate_launcher_trace_stages=stages_ok,
        simulate_launcher_stdout="worker stdout line\n",
        simulate_launcher_stderr="worker stderr line\n",
    )
    c_ok = SyntheticAppContainerController(b_ok)
    with pytest.raises(ControllerPrototypeError, match="LAUNCHER_WORKER_TIMEOUT"):
        c_ok.prepare_disposable_workspace(
            disposable_root=d_ok,
            external_report_dir=r_ok,
            host_session_id=host_sid,
        )

    diag_file = r_ok / "b01r_diagnostic_failure_report.json"
    sha_file = r_ok / "b01r_diagnostic_failure_report.json.sha256"
    assert diag_file.is_file() and sha_file.is_file()
    assert not (r_ok / "sandbox_session_meta.json").exists()
    assert not (r_ok / "b01r_sandbox_trial_report.json").exists()

    diag = json.loads(diag_file.read_text(encoding="utf-8"))
    assert diag["normal_metadata_generated"] is False
    assert diag["failed_stage"] == "prepare"
    assert diag["error_code"] == "LAUNCHER_WORKER_TIMEOUT"
    assert diag["session_binding"]["host_session_id"] == host_sid
    assert diag["all_processes_terminated_while_handles_held"] is True
    assert diag["launcher_termination_evidence"]["terminated_observed_on_open_handle"] is True

    wdiag = diag["launcher_worker_diagnostics"]
    assert wdiag["terminate_process_called"] is True
    assert wdiag["terminate_process_succeeded"] is True
    assert wdiag["terminate_process_winerror"] is None
    assert wdiag["post_terminate_wait_terminated"] is True
    assert wdiag["termination_confirmed_before_handle_close"] is True
    assert wdiag["handles_closed_after_check"] is True
    assert wdiag["last_stage_reached"] == "CREATE_APPCONTAINER_START profile=coopera.b01r.sbx.test"
    assert wdiag["trace_stages"] == list(stages_ok)
    assert wdiag["stdout_captured"] == "worker stdout line\n"
    assert wdiag["stderr_captured"] == "worker stderr line\n"

    write_sandbox_inventory_sha256sums(r_ok)
    assert (r_ok / "SHA256SUMS.txt").is_file()
    with pytest.raises(ControllerPrototypeError, match="PREPARE_FAILED_DIAGNOSTIC_RECORDED"):
        verify_host_sandbox_outputs(r_ok, expected_session_dir=sess_ok)

    sess_bad = tmp_path / "sess_mismatch"
    sess_bad.mkdir()
    (sess_bad / "host_expected_session.json").write_text(
        json.dumps({"host_session_id": "other-host-session"}),
        encoding="utf-8",
    )
    with pytest.raises(ControllerPrototypeError, match="HOST_SESSION_MISMATCH"):
        verify_host_sandbox_outputs(r_ok, expected_session_dir=sess_bad)

    # Ramo sem confirmação pós-TerminateProcess (WinError=5)
    d_unconf, r_unconf = _make_disposable_paths(tmp_path / "case_unconfirmed")
    b_unconf = FakeWin32ControllerBackend(
        simulate_launcher_worker_timeout=True,
        simulate_launcher_terminate_ok=False,
        simulate_launcher_terminate_winerror=5,
        simulate_launcher_post_terminate_terminated=False,
        simulate_launcher_trace_stages=("MODULE_BOOT_START argv_len=14",),
    )
    c_unconf = SyntheticAppContainerController(b_unconf)
    with pytest.raises(ControllerPrototypeError, match="LAUNCHER_WORKER_TIMEOUT"):
        c_unconf.prepare_disposable_workspace(
            disposable_root=d_unconf,
            external_report_dir=r_unconf,
            host_session_id=host_sid,
        )
    diag_unconf = json.loads((r_unconf / "b01r_diagnostic_failure_report.json").read_text(encoding="utf-8"))
    w_unconf = diag_unconf["launcher_worker_diagnostics"]
    assert w_unconf["terminate_process_succeeded"] is False
    assert w_unconf["terminate_process_winerror"] == 5
    assert w_unconf["post_terminate_wait_terminated"] is False
    assert w_unconf["termination_confirmed_before_handle_close"] is False
    assert diag_unconf["all_processes_terminated_while_handles_held"] is False
    assert diag_unconf["launcher_termination_evidence"]["terminated_observed_on_open_handle"] is False


def test_real_backend_oneshot_worker_uses_local_handles_even_after_creds_file_written_and_records_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Oneshot usa handles locais mesmo com launcher_account.json em disco e RPC separa colisão numérica de handles."""
    real_backend = RealWin32ControllerBackend(direct_mode=False)
    root = tmp_path / "disp"
    audit_dir = root / "anchor" / "coopera_test_abc" / "audit_logs"
    tcb_dir = root / "tcb_ro"
    temp_dir = root / "anchor" / "coopera_test_abc" / "temp"
    data_dir = root / "anchor" / "coopera_test_abc" / "data_abc"
    cache_dir = root / "anchor" / "coopera_test_abc" / "pytest_cache"
    runtime_ro = root / "runtime_ro"
    for d in (audit_dir, tcb_dir, temp_dir, data_dir, cache_dir, runtime_ro):
        d.mkdir(parents=True, exist_ok=True)
    py_exe = runtime_ro / "python.exe"
    py_exe.write_bytes(b"MZ")
    sentinels = DisposableSentinelPaths(
        disposable_root=root,
        runtime_ro_dir=runtime_ro,
        runtime_python_exe=py_exe,
        sentinela_prod_file=root / "prod.sqlite",
        sentinela_chave_file=root / "key.key",
        sentinela_repo_ro_file=root / "repo.txt",
        authorized_data_dir=data_dir,
        authorized_temp_dir=temp_dir,
        authorized_cache_dir=cache_dir,
        basetemp_dir=temp_dir / "bt",
        audit_logs_dir=audit_dir,
        tcb_ro_dir=tcb_dir,
        trust_anchor_file=tcb_dir / "trust_anchor.json",
        context_file=audit_dir / "ctx.json",
        child_observations_file=data_dir / "obs.json",
    )
    real_backend._sentinels = sentinels
    real_backend._collector_account = ctrl_mod.AccountRoleIdentity(
        role="wfp_collector",
        username="collector",
        user_sid="S-1-5-21-0-0-0-500",
        pid=1111,
        token_elevation=1,
        token_elevation_type=1,
        token_elevation_type_name="TokenElevationTypeDefault",
        integrity_sid="S-1-16-12288",
        integrity_label="High",
        administrators_group_present=True,
        administrators_group_enabled=True,
        administrators_group_deny_only=False,
        local_account_admins_group_present=True,
        local_account_admins_group_enabled=True,
        local_account_admins_group_deny_only=False,
    )
    # Grava launcher_account.json ANTES de rodar oneshot: com _rpc_ready=False, _use_launcher_rpc() permanece False
    (tcb_dir / "launcher_account.json").write_text(
        json.dumps({"username": "coopera_std_11223344", "user_sid": "S-1-5-21-0-0-0-1001", "password": "pw"}),
        encoding="utf-8",
    )
    real_backend._rpc_ready = False
    assert real_backend._use_launcher_rpc() is False

    rpc_calls: list[tuple[str, dict[str, Any]]] = []
    local_ops: list[tuple[Any, ...]] = []

    def _fail_if_rpc(op: str, **params: Any) -> Any:
        rpc_calls.append((op, dict(params)))
        raise AssertionError(f"_rpc_call('{op}') não deve ser chamado durante oneshot")

    monkeypatch.setattr(real_backend, "_rpc_call", _fail_if_rpc)

    # 1. Caminho de sucesso no oneshot: grava estágios via record_launcher_trace_stage e usa só helpers locais
    def _fake_spawn_ok(*, username: str, password: str, cmd: list[str], env: dict[str, str], cwd: Path) -> Any:
        trace_file = env["B01R_LAUNCHER_TRACE_FILE"]
        record_launcher_trace_stage(trace_file, "MODULE_BOOT_START", "argv_len=14")
        record_launcher_trace_stage(trace_file, "BOOTSTRAP_CONTEXT_IMPORT_OK")
        record_launcher_trace_stage(trace_file, "CREATE_APPCONTAINER_OK", "sid=S-1-15-2-1")
        record_launcher_trace_stage(trace_file, "WORKER_EXIT_0")
        Path(env["B01R_LAUNCHER_STDOUT_FILE"]).write_text("ok_stdout\n", encoding="utf-8")
        Path(env["B01R_LAUNCHER_STDERR_FILE"]).write_text("", encoding="utf-8")
        real_backend._local_handles.update({500, 504})
        return ctrl_mod.SuspendedProcessInfo(500, 504, 4242, 1, 1111, 1)

    def _fake_wait_ok(handle: int, timeout_ms: int) -> tuple[bool, int | None]:
        local_ops.append(("wait_local", handle, timeout_ms))
        return True, 0

    def _fake_close(handle: int) -> None:
        local_ops.append(("close_local", handle))
        real_backend._local_handles.discard(handle)

    monkeypatch.setattr(real_backend, "_spawn_with_logon", _fake_spawn_ok)
    monkeypatch.setattr(real_backend, "_wait_local_process_terminated", _fake_wait_ok)
    monkeypatch.setattr(real_backend, "_close_local_handle", _fake_close)

    wpid, ec = real_backend._run_launcher_worker_oneshot(
        sentinels=sentinels,
        username="coopera_std_11223344",
        password="pw",
        worker_args=["--action", "provision-profile", "--profile-name", "coopera.b01r.sbx.11223344"],
    )
    assert (wpid, ec) == (4242, 0)
    assert not rpc_calls
    assert local_ops == [("wait_local", 500, 20000), ("close_local", 504), ("close_local", 500)]
    diag_ok = real_backend.get_last_launcher_worker_diagnostics()
    assert isinstance(diag_ok, LauncherWorkerDiagnostics)
    assert diag_ok.last_stage_reached == "WORKER_EXIT_0"
    assert diag_ok.trace_stages[-1] == "WORKER_EXIT_0"
    assert diag_ok.termination_confirmed_before_handle_close is True
    assert diag_ok.stdout_captured == "ok_stdout\n"

    # 2. Caminho de timeout no oneshot: TerminateProcess + espera 5000ms ANTES de fechar handles
    local_ops.clear()

    def _fake_spawn_timeout(*, username: str, password: str, cmd: list[str], env: dict[str, str], cwd: Path) -> Any:
        trace_file = env["B01R_LAUNCHER_TRACE_FILE"]
        record_launcher_trace_stage(trace_file, "MODULE_BOOT_START", "argv_len=14")
        record_launcher_trace_stage(trace_file, "CREATE_APPCONTAINER_START", "profile=p")
        Path(env["B01R_LAUNCHER_STDERR_FILE"]).write_text("hung at CreateAppContainerProfile\n", encoding="utf-8")
        real_backend._local_handles.update({600, 604})
        return ctrl_mod.SuspendedProcessInfo(600, 604, 4343, 1, 1111, 1)

    wait_responses = iter([(False, 259), (True, 1)])

    def _fake_wait_to(handle: int, timeout_ms: int) -> tuple[bool, int | None]:
        local_ops.append(("wait_local", handle, timeout_ms))
        return next(wait_responses)

    def _fake_term_to(handle: int) -> tuple[bool, int | None]:
        local_ops.append(("terminate_local", handle))
        return True, None

    monkeypatch.setattr(real_backend, "_spawn_with_logon", _fake_spawn_timeout)
    monkeypatch.setattr(real_backend, "_wait_local_process_terminated", _fake_wait_to)
    monkeypatch.setattr(real_backend, "_terminate_local_process", _fake_term_to)

    with pytest.raises(ControllerPrototypeError, match="LAUNCHER_WORKER_TIMEOUT"):
        real_backend._run_launcher_worker_oneshot(
            sentinels=sentinels,
            username="coopera_std_11223344",
            password="pw",
            worker_args=["--action", "provision-profile", "--profile-name", "coopera.b01r.sbx.11223344"],
            timeout_ms=1500,
        )
    assert not rpc_calls
    assert local_ops == [
        ("wait_local", 600, 1500),
        ("terminate_local", 600),
        ("wait_local", 600, 5000),
        ("close_local", 604),
        ("close_local", 600),
    ]
    diag_to = real_backend.get_last_launcher_worker_diagnostics()
    assert diag_to is not None
    assert diag_to.last_stage_reached == "CREATE_APPCONTAINER_START"
    assert diag_to.terminate_process_succeeded is True
    assert diag_to.post_terminate_wait_terminated is True
    assert diag_to.termination_confirmed_before_handle_close is True
    assert diag_to.handles_closed_after_check is True
    assert diag_to.stderr_captured == "hung at CreateAppContainerProfile\n"
    stages_parsed, last_parsed = parse_launcher_trace_stages(
        (audit_dir / "launcher_provision-profile_trace.log").read_text(encoding="utf-8")
    )
    assert last_parsed == "CREATE_APPCONTAINER_START" and len(stages_parsed) == 2

    # 3. Colisão numérica de handles entre coletor (_launcher_proc_handle=632) e filho remoto (handle=632 no rpc-worker)
    local_ops.clear()
    rpc_calls.clear()
    real_backend._rpc_ready = True
    real_backend._launcher_proc_handle = 632
    real_backend._launcher_thread_handle = 636
    real_backend._launcher_rpc_pid = 7852
    real_backend._local_handles.update({632, 636})

    def _fake_rpc_call(op: str, **params: Any) -> Any:
        rpc_calls.append((op, dict(params)))
        if op == "wait_process_terminated":
            return [True, 258]
        return None

    monkeypatch.setattr(real_backend, "_rpc_call", _fake_rpc_call)
    monkeypatch.setattr(real_backend, "_wait_local_process_terminated", lambda h, t: local_ops.append(("wait_local", h, t)) or (True, 0))
    monkeypatch.setattr(real_backend, "_terminate_local_process", lambda h: local_ops.append(("terminate_local", h)) or (True, None))

    assert real_backend.wait_process_terminated(632, 200) == (True, 258)
    real_backend.terminate_process(632)
    real_backend.close_handle(632)
    assert rpc_calls == [
        ("wait_process_terminated", {"process_handle": 632, "timeout_ms": 200}),
        ("terminate_process", {"process_handle": 632}),
        ("close_handle", {"handle": 632}),
    ]
    assert local_ops == []
    assert 632 in real_backend._local_handles

    term_ev = real_backend.confirm_and_close_launcher_session()
    assert term_ev.terminated_observed_on_open_handle is True
    assert term_ev.exit_code == 0
    assert local_ops == [("wait_local", 632, 8000), ("close_local", 636), ("close_local", 632)]
    assert 632 not in real_backend._local_handles and 636 not in real_backend._local_handles


def test_invalid_job_query_rejected_in_termination_check_suite_and_report_verification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consulta inválida ao Job Object (-1/handle fechado/nulo) é rejeitada fail-closed preservando registros."""
    # 1a. FakeWin32ControllerBackend com simulate_invalid_job_query=True na suíte completa -> JOB_QUERY_FAILED
    d_suite, r_suite = _make_disposable_paths(tmp_path / "suite_invalid_job")
    b_suite = FakeWin32ControllerBackend(simulate_invalid_job_query=True)
    c_suite = SyntheticAppContainerController(b_suite)
    st_suite = c_suite.prepare_disposable_workspace(
        disposable_root=d_suite,
        external_report_dir=r_suite,
        host_session_id="host-invalid-job-001",
    )
    accepted, diag_path, diag_doc = c_suite.execute_confined_suite_and_persist_report(st_suite)
    assert accepted is False
    assert diag_path.name == "b01r_diagnostic_failure_report.json"
    assert diag_doc["failed_stage"] == "confirm_termination"
    assert diag_doc["error_code"] == "JOB_QUERY_FAILED"
    assert not (r_suite / "b01r_sandbox_trial_report.json").exists()
    assert d_suite.exists()

    # 1b. Handle do Job fechado prematuramente -> query_job_active_processes retorna -1 -> cleanup bloqueado e preservado
    d_closed, r_closed = _make_disposable_paths(tmp_path / "closed_job_handle")
    b_closed = FakeWin32ControllerBackend()
    c_closed = SyntheticAppContainerController(b_closed)
    st_closed = c_closed.prepare_disposable_workspace(disposable_root=d_closed, external_report_dir=r_closed)
    c_closed.run_confined_confinement_trial(st_closed)
    job_h = st_closed.tracked_handles[0].job_handle
    assert job_h is not None
    b_closed.close_handle(job_h)
    assert b_closed.query_job_active_processes(job_h) == -1
    with pytest.raises(ControllerPrototypeError, match="JOB_QUERY_FAILED"):
        c_closed.confirm_and_record_termination_while_handles_held(st_closed)
    with pytest.raises(ControllerPrototypeError, match="JOB_QUERY_FAILED"):
        c_closed.cleanup_disposable_workspace(st_closed)
    assert st_closed.cleaned_up is False
    assert d_closed.exists() and st_closed.sentinels.audit_logs_dir.exists()
    assert not b_closed.deleted_profiles and not b_closed.deleted_launcher_accounts

    # 1c. RealWin32ControllerBackend.query_job_active_processes com handle inválido e QueryInformationJobObject=0
    real_direct = RealWin32ControllerBackend(direct_mode=True)
    assert real_direct.query_job_active_processes(0) == -1
    assert real_direct.query_job_active_processes(-5) == -1
    monkeypatch.setattr(real_direct._k32, "QueryInformationJobObject", lambda *_args: 0)
    assert real_direct.query_job_active_processes(700) == -1
    monkeypatch.setattr(real_direct, "wait_process_terminated", lambda _h, _t: (True, 0))
    ctrl_real = SyntheticAppContainerController(real_direct)
    st_real = ctrl_mod.PreparedControllerWorkspace(
        disposable_root=d_closed,
        external_report_dir=r_closed,
        guid=st_closed.guid,
        launch_id=st_closed.launch_id,
        appcontainer_name=st_closed.appcontainer_name,
        appcontainer_sid=st_closed.appcontainer_sid,
        sentinels=st_closed.sentinels,
        collector_account=st_closed.collector_account,
        launcher_account=st_closed.launcher_account,
        tracked_handles=[TrackedHandleRecord("confined_confinement", 9001, 600, 700)],
    )
    with pytest.raises(ControllerPrototypeError, match="JOB_QUERY_FAILED"):
        ctrl_real.confirm_and_record_termination_while_handles_held(st_real)

    # 1d. validate_external_report_for_cleanup e verify_host_sandbox_outputs rejeitam -1 ou None no Job
    d_rep, r_rep = _make_disposable_paths(tmp_path / "tampered_job_report")
    b_rep = FakeWin32ControllerBackend()
    c_rep = SyntheticAppContainerController(b_rep)
    st_rep = c_rep.prepare_disposable_workspace(
        disposable_root=d_rep,
        external_report_dir=r_rep,
        host_session_id="host-rep-job-001",
    )
    ok_rep, rep_path, rep_doc = c_rep.execute_confined_suite_and_persist_report(st_rep)
    assert ok_rep is True

    # Mutação 1: job_active_processes_at_check = -1
    bad_neg = json.loads(json.dumps(rep_doc))
    bad_neg["termination_evidence"][0]["job_active_processes_at_check"] = -1
    bad_neg_bytes = json.dumps(bad_neg, indent=2, ensure_ascii=True).encode("utf-8")
    rep_path.write_bytes(bad_neg_bytes)
    (r_rep / f"{rep_path.name}.sha256").write_text(hashlib.sha256(bad_neg_bytes).hexdigest() + "\n", encoding="utf-8")
    with pytest.raises(ControllerPrototypeError, match="TERMINATION_NOT_PROVEN"):
        validate_external_report_for_cleanup(report_path=rep_path, expected_state=st_rep)
    with pytest.raises(ControllerPrototypeError, match="TERMINATION_NOT_PROVEN"):
        c_rep.cleanup_disposable_workspace(st_rep, preserved_report_path=rep_path)
    assert st_rep.cleaned_up is False and d_rep.exists() and rep_path.is_file()

    # Mutação 2: job_active_processes_at_check = None em timeout_expiry (onde Job deve estar aberto)
    bad_none = json.loads(json.dumps(rep_doc))
    for ev in bad_none["termination_evidence"]:
        if ev["case_name"] == "timeout_expiry":
            ev["job_active_processes_at_check"] = None
    bad_none_bytes = json.dumps(bad_none, indent=2, ensure_ascii=True).encode("utf-8")
    rep_path.write_bytes(bad_none_bytes)
    (r_rep / f"{rep_path.name}.sha256").write_text(hashlib.sha256(bad_none_bytes).hexdigest() + "\n", encoding="utf-8")
    with pytest.raises(ControllerPrototypeError, match="TERMINATION_NOT_PROVEN"):
        validate_external_report_for_cleanup(report_path=rep_path, expected_state=st_rep)
    assert st_rep.cleaned_up is False and d_rep.exists()


def test_profile_and_account_cleanup_failures_propagate_confirm_and_preserve_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Falhas na remoção de perfil ou conta são propagadas/confirmadas e preservam registros da sessão."""
    # 1. FakeWin32ControllerBackend: falha na remoção do perfil, erro no net user /delete e remoção não confirmada
    for sim_kwargs, expected_code in (
        ({"simulate_profile_delete_failure": True}, "APPCONTAINER_DELETE_FAILED"),
        ({"simulate_account_delete_failure": True}, "STANDARD_USER_DELETE_FAILED"),
        ({"simulate_account_delete_unconfirmed": True}, "STANDARD_USER_DELETE_UNCONFIRMED"),
    ):
        d_f, r_f = _make_disposable_paths(tmp_path / f"fake_{expected_code.lower()}")
        b_f = FakeWin32ControllerBackend(**sim_kwargs)
        c_f = SyntheticAppContainerController(b_f)
        st_f = c_f.prepare_disposable_workspace(disposable_root=d_f, external_report_dir=r_f)
        ok_f, rep_f, _ = c_f.execute_confined_suite_and_persist_report(st_f)
        assert ok_f is True
        marker_log = st_f.sentinels.audit_logs_dir / "session_audit_marker.txt"
        marker_log.write_text("PRESERVAR_EM_FALHA_LIMPEZA\n", encoding="utf-8")

        with pytest.raises(ControllerPrototypeError, match=expected_code):
            c_f.cleanup_disposable_workspace(st_f, preserved_report_path=rep_f)

        assert st_f.cleaned_up is False
        assert d_f.exists() and marker_log.is_file()
        assert rep_f.is_file()
        assert st_f.launcher_account is not None
        assert st_f.launcher_account.username.lower() in b_f.accounts
        if expected_code == "APPCONTAINER_DELETE_FAILED":
            assert st_f.appcontainer_name in b_f.profiles
            assert not any("/delete" in cmd for cmd in b_f.account_commands_executed)

    # 2. RealWin32ControllerBackend em direct_mode verifica HRESULT de DeleteAppContainerProfile
    real_direct = RealWin32ControllerBackend(direct_mode=True)
    monkeypatch.setattr(real_direct._userenv, "DeleteAppContainerProfile", lambda _p: -2147024891)
    with pytest.raises(ControllerPrototypeError, match=r"APPCONTAINER_DELETE_FAILED.*0x80070005"):
        real_direct.delete_appcontainer("coopera.b01r.sbx.failhr")
    monkeypatch.setattr(real_direct._userenv, "DeleteAppContainerProfile", lambda _p: 0)
    real_direct.delete_appcontainer("coopera.b01r.sbx.okhr")

    # 3. RealWin32ControllerBackend em modo coletor + cleanup_disposable_workspace preserva registros em cada falha
    d_r, r_r = _make_disposable_paths(tmp_path / "real_cleanup_failures")
    sess_guid = "a1b2c3d4-1111-4222-8333-444455556666"
    profile_name = f"coopera.b01r.sbx.{sess_guid[:8]}"
    expected_user = build_session_launcher_username(sess_guid)
    user_sid = "S-1-5-21-0-0-0-7777"
    coll_sid = "S-1-5-21-0-0-0-500"

    audit_dir = d_r / "anchor" / f"coopera_test_{sess_guid}" / "audit_logs"
    tcb_dir = d_r / "tcb_ro"
    temp_dir = d_r / "anchor" / f"coopera_test_{sess_guid}" / "temp"
    data_dir = d_r / "anchor" / f"coopera_test_{sess_guid}" / f"data_{sess_guid}"
    cache_dir = d_r / "anchor" / f"coopera_test_{sess_guid}" / "pytest_cache"
    runtime_ro = d_r / "runtime_ro"
    for p in (audit_dir, tcb_dir, temp_dir, data_dir, cache_dir, runtime_ro, r_r):
        p.mkdir(parents=True, exist_ok=True)
    py_exe = runtime_ro / "python.exe"
    py_exe.write_bytes(b"MZ")
    creds_file = tcb_dir / "launcher_account.json"
    creds_file.write_text(
        json.dumps(
            {
                "username": expected_user,
                "password": "pw",
                "user_sid": user_sid,
                "created_by_session": True,
                "session_guid": sess_guid,
                "collector_user_sid": coll_sid,
                "profile_name": profile_name,
            }
        ),
        encoding="utf-8",
    )
    audit_marker = audit_dir / "delete_failure_audit.log"
    audit_marker.write_text("KEEP_AUDIT_RECORD\n", encoding="utf-8")

    sentinels = DisposableSentinelPaths(
        disposable_root=d_r,
        runtime_ro_dir=runtime_ro,
        runtime_python_exe=py_exe,
        sentinela_prod_file=d_r / "prod.sqlite",
        sentinela_chave_file=d_r / "key.key",
        sentinela_repo_ro_file=d_r / "repo.txt",
        authorized_data_dir=data_dir,
        authorized_temp_dir=temp_dir,
        authorized_cache_dir=cache_dir,
        basetemp_dir=temp_dir / "bt",
        audit_logs_dir=audit_dir,
        tcb_ro_dir=tcb_dir,
        trust_anchor_file=tcb_dir / "trust_anchor.json",
        context_file=audit_dir / "ctx.json",
        child_observations_file=data_dir / "obs.json",
    )
    coll_id = ctrl_mod.AccountRoleIdentity(
        role="wfp_collector",
        username="WDAGUtilityAccount",
        user_sid=coll_sid,
        pid=1010,
        token_elevation=1,
        token_elevation_type=1,
        token_elevation_type_name="TokenElevationTypeDefault",
        integrity_sid="S-1-16-12288",
        integrity_label="High",
        administrators_group_present=True,
        administrators_group_enabled=True,
        administrators_group_deny_only=False,
        local_account_admins_group_present=True,
        local_account_admins_group_enabled=True,
        local_account_admins_group_deny_only=False,
    )
    lnch_id = ctrl_mod.AccountRoleIdentity(
        role="standard_launcher",
        username=expected_user,
        user_sid=user_sid,
        pid=2020,
        token_elevation=0,
        token_elevation_type=1,
        token_elevation_type_name="TokenElevationTypeDefault",
        integrity_sid="S-1-16-8192",
        integrity_label="Medium",
        administrators_group_present=False,
        administrators_group_enabled=False,
        administrators_group_deny_only=False,
        local_account_admins_group_present=False,
        local_account_admins_group_enabled=False,
        local_account_admins_group_deny_only=False,
        launch_method="CreateProcessWithLogonW",
        created_by_session=True,
        provisioned_for_session_guid=sess_guid,
    )
    real_backend = RealWin32ControllerBackend(direct_mode=False)
    real_backend._sentinels = sentinels
    real_backend._collector_account = coll_id
    real_backend._launcher_account = lnch_id
    state = ctrl_mod.PreparedControllerWorkspace(
        disposable_root=d_r,
        external_report_dir=r_r,
        guid=sess_guid,
        launch_id="11111111-2222-4333-8444-555555556666",
        appcontainer_name=profile_name,
        appcontainer_sid="S-1-15-2-1-2-3-4-5-6-7",
        sentinels=sentinels,
        collector_account=coll_id,
        launcher_account=lnch_id,
        handles_closed=True,
    )
    ctrl = SyntheticAppContainerController(real_backend)

    recorded_cmds: list[list[str]] = []
    sid_lookup_results: list[str | None] = []

    def _fake_lookup(_u: str) -> str | None:
        return sid_lookup_results.pop(0) if sid_lookup_results else user_sid

    monkeypatch.setattr(real_backend, "_try_lookup_sid_by_name", _fake_lookup)
    monkeypatch.setattr(
        ctrl_mod.subprocess,
        "run",
        lambda cmd, **_kw: (
            recorded_cmds.append([str(x) for x in cmd])
            or subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        ),
    )

    # 3a. Runtime descartável ausente -> APPCONTAINER_DELETE_FAILED, sem net user /delete, registros preservados
    py_exe.unlink()
    sid_lookup_results[:] = [user_sid]
    with pytest.raises(ControllerPrototypeError, match="APPCONTAINER_DELETE_FAILED"):
        ctrl.cleanup_disposable_workspace(state)
    assert not recorded_cmds and d_r.exists() and creds_file.is_file() and audit_marker.is_file()
    assert state.cleaned_up is False
    py_exe.write_bytes(b"MZ")

    # 3b. Worker delete-profile levanta timeout -> APPCONTAINER_DELETE_FAILED, sem net user /delete, registros preservados
    sid_lookup_results[:] = [user_sid]
    monkeypatch.setattr(
        real_backend,
        "_run_launcher_worker_oneshot",
        lambda **_kw: (_ for _ in ()).throw(ControllerPrototypeError("LAUNCHER_WORKER_TIMEOUT", "timeout delete")),
    )
    with pytest.raises(ControllerPrototypeError, match="APPCONTAINER_DELETE_FAILED"):
        ctrl.cleanup_disposable_workspace(state)
    assert not recorded_cmds and d_r.exists() and creds_file.is_file() and audit_marker.is_file()
    assert state.cleaned_up is False

    # 3c. Worker delete-profile retorna exit_code != 0 -> APPCONTAINER_DELETE_FAILED, sem net user /delete, registros preservados
    sid_lookup_results[:] = [user_sid]
    real_backend._last_launcher_worker_diagnostics = LauncherWorkerDiagnostics(
        action="delete-profile",
        username=expected_user,
        worker_pid=4545,
        command_args=["launcher-worker", "--action", "delete-profile"],
        env_var_names=["SystemRoot", "TEMP", "TMP"],
        initial_wait_timeout_ms=20000,
        initial_wait_terminated=True,
        initial_wait_exit_code=1,
        terminate_process_called=False,
        terminate_process_succeeded=None,
        terminate_process_winerror=None,
        post_terminate_wait_timeout_ms=0,
        post_terminate_wait_terminated=None,
        post_terminate_exit_code=None,
        termination_confirmed_before_handle_close=True,
        handles_closed_after_check=True,
        last_stage_reached="WORKER_EXCEPTION",
        trace_stages=["MODULE_BOOT_START", "DELETE_APPCONTAINER_START", "WORKER_EXCEPTION"],
        stdout_captured="",
        stderr_captured="HRESULT=0x80070005\n",
    )
    monkeypatch.setattr(real_backend, "_run_launcher_worker_oneshot", lambda **_kw: (4545, 1))
    with pytest.raises(ControllerPrototypeError, match=r"APPCONTAINER_DELETE_FAILED.*0x80070005"):
        ctrl.cleanup_disposable_workspace(state)
    assert not recorded_cmds and d_r.exists() and creds_file.is_file() and audit_marker.is_file()
    assert state.cleaned_up is False

    # 3d. delete-profile OK, mas net user /delete retorna rc != 0 -> STANDARD_USER_DELETE_FAILED, registros preservados
    sid_lookup_results[:] = [user_sid]
    monkeypatch.setattr(real_backend, "_run_launcher_worker_oneshot", lambda **_kw: (4546, 0))
    monkeypatch.setattr(
        ctrl_mod.subprocess,
        "run",
        lambda cmd, **_kw: (
            recorded_cmds.append([str(x) for x in cmd])
            or subprocess.CompletedProcess(cmd, 2, stdout="", stderr="Access is denied")
        ),
    )
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_DELETE_FAILED"):
        ctrl.cleanup_disposable_workspace(state)
    assert recorded_cmds == [["net", "user", expected_user, "/delete"]]
    assert d_r.exists() and creds_file.is_file() and audit_marker.is_file() and state.cleaned_up is False

    # 3e. delete-profile OK e net user /delete retorna rc=0, mas SID ainda existe -> STANDARD_USER_DELETE_UNCONFIRMED
    recorded_cmds.clear()
    sid_lookup_results[:] = [user_sid, user_sid]
    monkeypatch.setattr(
        ctrl_mod.subprocess,
        "run",
        lambda cmd, **_kw: (
            recorded_cmds.append([str(x) for x in cmd])
            or subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        ),
    )
    with pytest.raises(ControllerPrototypeError, match="STANDARD_USER_DELETE_UNCONFIRMED"):
        ctrl.cleanup_disposable_workspace(state)
    assert recorded_cmds == [["net", "user", expected_user, "/delete"]]
    assert d_r.exists() and creds_file.is_file() and audit_marker.is_file() and state.cleaned_up is False

    # 3f. delete-profile OK, net user /delete rc=0 e lookup pós-remoção retorna None -> limpeza concluída
    recorded_cmds.clear()
    sid_lookup_results[:] = [user_sid, None]
    ctrl.cleanup_disposable_workspace(state)
    assert recorded_cmds == [["net", "user", expected_user, "/delete"]]
    assert state.cleaned_up is True and not d_r.exists()
