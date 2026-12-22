# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Entrada experimental exclusiva para sessão já preparada no convidado."""

import argparse
import json
import os
import sys
import threading
from functools import partial
from pathlib import Path
from uuid import UUID

from tests.controller_provisioning_identity import ProvisioningIdentities
from tests.experimental_creation_guest import (
    LauncherHandoff,
    ProfileCleanupUnconfirmed,
    run_guest_probe_lifecycle,
    run_guest_probe_with_diagnostic,
    run_independent_pipe,
    run_independent_t1,
)
from tests.experimental_creation_probe import ProbeContainmentError
from tests.synthetic_appcontainer_controller import (
    JobPolicyLimits,
    PreparedControllerWorkspace,
    RealWin32ControllerBackend,
    SyntheticAppContainerController,
    _coerce_account_identity,
    _sentinels_from_dict,
    assert_no_external_authority_override_env,
    assert_operational_entrypoint_locked,
    assert_path_within_disposable_root,
    build_session_launcher_username,
    validate_confined_bootstrap_report_for_cleanup,
    validate_two_account_resource_ownership,
)


def validate_guest_binding(meta, binding):
    """Recusa sessão divergente antes de acessar contas ou iniciar processos."""
    for key in ("guid", "launch_id"):
        value = meta[key]
        if str(UUID(value)) != value or UUID(value).version != 4:
            raise ValueError("Identificador de sessão inválido.")
    if not binding.get("host_session_id") or meta.get("host_session_id") != binding["host_session_id"]:
        raise ValueError("Vínculo com o Host divergente.")
    if binding.get("expected_mode") != "experimental_isolated" or meta.get("operational_entrypoint_locked") is not True:
        raise ValueError("Modo experimental ou trava inválidos.")
    if str(meta.get("disposable_root", "")).replace("/", "\\").lower() != "c:\\coopera_b01r_sbx":
        raise ValueError("Raiz descartável inesperada.")
    if str(meta.get("external_report_dir", "")).replace("/", "\\").lower() != "c:\\out\\relatorios":
        raise ValueError("Destino de relatórios inesperado.")
    if meta["launcher_account"]["username"] != build_session_launcher_username(meta["guid"]):
        raise ValueError("Conta não pertence à sessão.")
    if meta["appcontainer_name"] != f"coopera.b01r.sbx.{meta['guid'][:8]}":
        raise ValueError("Perfil não pertence à sessão.")
    for value in meta["sentinels"].values():
        if value is not None:
            assert_path_within_disposable_root(Path(value), Path(meta["disposable_root"]))


def validate_independent_handoff(meta, raw):
    binding_keys = ("host_session_id", "guid", "launch_id")
    numbers = ("launcher_process_handle", "launcher_pid", "launcher_creation_time_100ns")
    expected = {*binding_keys, *numbers, "controller_sid"}
    if not isinstance(raw, dict) or raw.keys() != expected or any(raw[k] != meta[k] for k in binding_keys):
        raise ValueError("Handoff da criação independente não pertence à sessão.")
    if not isinstance(raw["controller_sid"], str) or any(
        type(raw[k]) is not int or not 0 < raw[k] < ceiling
        for k, ceiling in zip(numbers, (2**63, 2**32, 2**63), strict=True)
    ):
        raise ValueError("Identidade ou referência de processo inválida no handoff.")
    identities = ProvisioningIdentities(
        meta["collector_account"]["user_sid"], raw["controller_sid"], meta["launcher_account"]["user_sid"],
    )
    return LauncherHandoff(identities.controller_sid, *(raw[key] for key in numbers))


def _read_independent_handoff(meta):
    if sys.stdin.isatty():
        raise ValueError("A etapa independente exige a entrada privada do provisionador.")
    line = sys.stdin.buffer.readline(4097)
    if len(line) > 4096:
        raise ValueError("Handoff excede o limite da etapa independente.")
    try:
        doc = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("Handoff ausente ou inválido.") from None
    return validate_independent_handoff(meta, doc)


def _run_independent(
    state, handoff, *, t1=False, controller_profile=False, measure_environment=False, measure_access=False,
    measure_pipe=False,
    measure_chain=False,
    chain_fault=None,
):
    backend = RealWin32ControllerBackend(direct_mode=True)
    try:
        if t1 or measure_pipe or measure_chain:
            from tests.experimental_integrated_launch import run_integrated_launch

            name = "t1" if t1 else "pipe"
            runner = run_independent_t1 if t1 else run_independent_pipe
            if measure_chain:
                name, runner = "chain", partial(run_integrated_launch, fault=chain_fault)
            path = Path(f"C:/out/independent-{name}.json")
            report = {"host_session_id": state.host_session_id, "session_guid": state.guid,
                      "operational_entrypoint_locked": True, "status": "IN_PROGRESS", name: {}}
            with path.open("x", encoding="utf-8") as output:
                failure = None
                try:
                    runner(state, backend, provisioner_sid=state.collector_account.user_sid,
                           handoff=handoff, evidence=report[name])
                    report["status"] = "COMPLETED"
                except BaseException as exc:
                    report.update(status="FAILED", failure_type=type(exc).__name__,
                                  winerror=getattr(exc, "winerror", None))
                    failure = exc
                json.dump(report, output, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
                if failure is not None:
                    raise failure
            return 0
        run_guest_probe_with_diagnostic(
            state, backend, limits=JobPolicyLimits(), report_path=Path("C:/out/independent-creation-probe.json"),
            provisioner_sid=state.collector_account.user_sid, handoff=handoff, controller_profile=controller_profile,
            measure_environment=measure_environment,
            measure_access=measure_access,
        )
    except (ProbeContainmentError, ProfileCleanupUnconfirmed):
        print("CONTAINMENT_UNCONFIRMED: mantenha este processo aberto; limpeza bloqueada.", flush=True)
        threading.Event().wait()
        return 2
    print("INDEPENDENT_CREATION_PROBE_COMPLETED", flush=True)
    return 0


def load_prepared_guest_session(*, staged_only=False):
    report_dir = Path("C:/out/relatorios")
    meta = json.loads((report_dir / "sandbox_session_meta.json").read_text(encoding="utf-8"))
    binding = json.loads(Path("C:/pkg/host_session_binding.json").read_text(encoding="utf-8"))
    validate_guest_binding(meta, binding)
    state = PreparedControllerWorkspace(
        disposable_root=Path(meta["disposable_root"]), external_report_dir=report_dir,
        guid=meta["guid"], launch_id=meta["launch_id"], appcontainer_name=meta["appcontainer_name"],
        appcontainer_sid=meta["appcontainer_sid"], sentinels=_sentinels_from_dict(meta["sentinels"]),
        host_session_id=meta["host_session_id"], collector_account=_coerce_account_identity(meta["collector_account"]),
        launcher_account=_coerce_account_identity(meta["launcher_account"]), resource_ownership=meta["resource_ownership"],
    )
    validate_two_account_resource_ownership(state.resource_ownership, state)
    bootstrap_report = report_dir / "b01r_confined_bootstrap_report.json"
    if staged_only:
        staged = json.loads((report_dir / "independent_assets.json").read_text(encoding="utf-8"))
        if staged.get("host_session_id") != state.host_session_id or staged.get("guid") != state.guid:
            raise PermissionError("O staging do ensaio integrado não pertence à sessão.")
    else:
        validate_confined_bootstrap_report_for_cleanup(report_path=bootstrap_report, expected_state=state)
    return meta, state, bootstrap_report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--independent", action="store_true")
    parser.add_argument("--t1", action="store_true")
    parser.add_argument("--controller-profile", action="store_true")
    parser.add_argument("--measure-environment", action="store_true")
    parser.add_argument("--measure-access", action="store_true")
    parser.add_argument("--measure-pipe", action="store_true")
    parser.add_argument("--measure-chain", action="store_true")
    parser.add_argument("--chain-fault", choices=("collision", "receipt", "cng"))
    opts = parser.parse_args(argv)
    if (opts.t1 or opts.controller_profile or opts.measure_pipe or opts.measure_chain) and not opts.independent:
        parser.error("O modo de teste exige --independent")
    if opts.t1 and opts.controller_profile:
        parser.error("O modo T1 não cria perfil.")
    if opts.measure_pipe and (opts.t1 or opts.controller_profile):
        parser.error("A prova do pipe usa uma sessão separada.")
    if opts.measure_chain and (opts.t1 or opts.controller_profile or opts.measure_pipe):
        parser.error("A prova integrada usa uma sessão separada.")
    if opts.chain_fault and not opts.measure_chain:
        parser.error("A injeção de falha exige --measure-chain.")
    if (opts.measure_environment or opts.measure_access) and not opts.controller_profile:
        parser.error("A prova exige --controller-profile")
    if opts.measure_environment and opts.measure_access:
        parser.error("As provas de ambiente e de abertura usam sessões separadas.")
    assert_operational_entrypoint_locked()
    assert_no_external_authority_override_env()
    if os.name != "nt" or (not opts.independent and os.environ.get("USERNAME", "").lower() != "wdagutilityaccount"):
        raise RuntimeError("Entrada restrita ao convidado de ensaio.")
    meta, state, bootstrap_report = load_prepared_guest_session(staged_only=opts.measure_chain)
    if opts.independent:
        if opts.t1:
            return _run_independent(state, _read_independent_handoff(meta), t1=True)
        if opts.measure_pipe:
            return _run_independent(state, _read_independent_handoff(meta), measure_pipe=True)
        if opts.measure_chain:
            return _run_independent(state, _read_independent_handoff(meta), measure_chain=True,
                                    chain_fault=opts.chain_fault)
        if opts.controller_profile:
            return _run_independent(state, _read_independent_handoff(meta), controller_profile=True,
                                    measure_environment=opts.measure_environment, measure_access=opts.measure_access)
        return _run_independent(state, _read_independent_handoff(meta))
    backend = RealWin32ControllerBackend()
    backend.bind_session_workspace(state)
    controller = SyntheticAppContainerController(backend)

    def cleanup():
        controller.cleanup_disposable_workspace(
            state, preserved_bootstrap_report_path=bootstrap_report, mode="experimental_isolated",
        )

    try:
        run_guest_probe_lifecycle(
            state, backend, limits=JobPolicyLimits(), report_path=Path("C:/out/controller-creation-probe.json"),
            cleanup=cleanup,
        )
    except ProbeContainmentError:
        print("CONTAINMENT_UNCONFIRMED: mantenha este processo aberto; limpeza bloqueada.", flush=True)
        threading.Event().wait()
        return 2
    except Exception:
        backend.confirm_and_close_launcher_session()
        raise
    if state.disposable_root.exists():
        raise RuntimeError("Remoção da área descartável não confirmada.")
    print("CONTROLLER_CREATION_PROBE_COMPLETED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
