# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ensaio descartável do pipe autenticado, diário, entrega e bootstrap real."""

import ctypes
import json
import os
from base64 import urlsafe_b64encode
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

from tests.bootstrap_context import BootstrapValidationError
from tests.controller_provisioning_identity import ProvisioningIdentities
from tests.controller_provisioning_key import disposable_controller_signer, probe_key_visibility
from tests.experimental_creation_guest import (
    _observe_parent_pid,
    _require_independent_controller,
    _retained_launcher_token,
    create_exclusive_profile,
    run_controller_profile_probe,
)
from tests.experimental_creation_probe import run_suspended_creation_probe
from tests.experimental_launcher_creation import create_suspended_appcontainer_from_token
from tests.experimental_pipe_server import serve_experimental_authorization, session_pipe_name
from tests.experimental_process_security import (
    controller_object_security,
    verify_controller_object_security,
)
from tests.launch_consumption import (
    issue_provisioned_consumption_receipt,
    publish_experimental_consumption,
    verify_experimental_consumption_receipt,
    verify_provisioned_consumption_receipt,
)
from tests.launch_journal import LaunchJournal
from tests.synthetic_appcontainer_controller import (
    CONTAINER_INHERIT_ACE,
    EXPERIMENTAL_CONFINED_PYTEST_TARGET,
    FILE_ALL_ACCESS,
    FILE_GENERIC_EXECUTE,
    FILE_GENERIC_READ,
    NO_INHERITANCE,
    OBJECT_INHERIT_ACE,
    JobPolicyLimits,
    SyntheticAppContainerController,
    assert_operational_entrypoint_locked,
    build_confined_bootstrap_child_env,
    evaluate_confined_bootstrap_acceptance,
)


def prepare_chain_access(state, backend, *, controller_sid, fault=None):
    """Provisiona diretórios novos em TCB e limita a escrita ao controlador."""
    assert_operational_entrypoint_locked()
    s = state.sentinels
    identities = ProvisioningIdentities(state.collector_account.user_sid, controller_sid, state.launcher_account.user_sid)
    rx = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
    inherit = CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE
    trusted = [(identities.controller_sid, FILE_ALL_ACCESS), (identities.provisioner_sid, FILE_ALL_ACCESS),
               ("S-1-5-18", FILE_ALL_ACCESS)]
    public = [(identities.launcher_sid, rx), (state.appcontainer_sid, rx)]
    for path in (s.disposable_root, s.authorized_data_dir.parents[1], s.authorized_data_dir.parent,
                 s.authorized_temp_dir, s.authorized_cache_dir, s.audit_logs_dir,
                 s.tcb_ro_dir, s.disposable_root / "repo_ro"):
        backend._apply_dacl_entries(path, s.disposable_root, [(controller_sid, rx)],
                                    inheritance=NO_INHERITANCE, replace_protected=False)
    for path in (s.authorized_data_dir, s.runtime_ro_dir, s.disposable_root / "deps_ro"):
        backend._grant_sid_access_confined(path, s.disposable_root, controller_sid, rx)
    for name, entries in (("independent-journal", trusted), ("independent-delivery", trusted + public)):
        path = s.tcb_ro_dir / name
        path.mkdir()
        backend._apply_dacl_entries(path, s.disposable_root, entries, inheritance=inherit, replace_protected=True)
    if fault == "collision":
        context_path = s.tcb_ro_dir / "independent-delivery" / "context.json"
        with context_path.open("xb") as stream:
            stream.write(b"preexisting-context")


def prove_cng_receipt(journal, context, synthetic_receipt, *, identities, binding):
    with disposable_controller_signer(identities) as (key_id, point, sign):
        public = urlsafe_b64encode(point).decode("ascii").rstrip("=")
        anchor = {
            "purpose": "OPERATIONAL_CONTROLLER", "min_key_epoch": 1, "revoked_key_ids": [],
            "keys": [{"key_id": key_id, "public_key_p256_x962_b64url": public,
                      "status": "ACTIVE", "key_epoch": 1}],
        }
        receipt = issue_provisioned_consumption_receipt(journal, context, key_id=key_id, sign=sign, **binding)
        verify_provisioned_consumption_receipt(receipt, context_bytes=context, anchor=anchor,
                                               context_key_id=key_id, **binding)
        for verify, candidate in ((verify_provisioned_consumption_receipt, synthetic_receipt),
                                  (verify_experimental_consumption_receipt, receipt)):
            try:
                verify(candidate, context_bytes=context, anchor=anchor, context_key_id=key_id, **binding)
            except BootstrapValidationError as exc:
                if exc.code != "CONSUMPTION_BINDING_MISMATCH":
                    raise
            else:
                raise PermissionError("Recibo de outro domínio aceito na prova CNG.")
    if probe_key_visibility(key_id) not in (0x80090011, 0x80090016):
        raise RuntimeError("A exclusão da chave descartável CNG não foi confirmada.")
    return {"non_exportable_policy_checked": True, "receipt_verified": True, "cross_domain_rejected": True,
            "key_deleted": True, "key_id": key_id, "public_key": public, "receipt": json.loads(receipt)}


def recheck_cng_receipt(state, chain):
    """O provisionador verifica o recibo contra o arquivo entregue ao filho."""
    context_path = state.sentinels.tcb_ro_dir / "independent-delivery" / "context.json"
    with context_path.open("rb") as stream:
        context = stream.read(65537)
    if len(context) > 65536 or sha256(context).hexdigest() != chain["context_sha256"]:
        raise ValueError("O contexto publicado diverge do contexto do recibo.")
    cng = chain["cng"]
    key_id = cng["key_id"]
    anchor = {"purpose": "OPERATIONAL_CONTROLLER", "min_key_epoch": 1, "revoked_key_ids": [],
              "keys": [{"key_id": key_id, "public_key_p256_x962_b64url": cng["public_key"],
                        "key_epoch": 1, "status": "ACTIVE"}]}
    verify_provisioned_consumption_receipt(
        json.dumps(cng["receipt"], ensure_ascii=True).encode("ascii"),
        context_bytes=context, launch_id=state.launch_id, pid=chain["child_pid"],
        creation_time=chain["child_creation_time"], anchor=anchor, context_key_id=key_id,
    )


def run_integrated_launch(state, backend, *, provisioner_sid, handoff, evidence, fault=None):
    """Exercita o lançamento completo com âncora sintética e processos reais."""
    assert_operational_entrypoint_locked()
    identities = ProvisioningIdentities(provisioner_sid, handoff.controller_sid, state.launcher_account.user_sid)
    _require_independent_controller(backend, identities)
    evidence.update(launch_id=state.launch_id, controller_sid=identities.controller_sid, controller_pid=os.getpid(),
                    launcher_sid=identities.launcher_sid, launcher_pid=handoff.pid, resumed=False,
                    scenario=fault or "valid")
    s = state.sentinels
    repo = s.disposable_root / "repo_ro"
    deps = s.disposable_root / "deps_ro" / "site-packages"
    context_path = s.tcb_ro_dir / "independent-delivery" / "context.json"
    report_path = s.authorized_data_dir / "independent_bootstrap.json"
    state = replace(state, sentinels=replace(s, staged_repo_ro_dir=repo, staged_site_packages_dir=deps))
    journal = LaunchJournal.provision(s.tcb_ro_dir / "independent-journal" / "launches.sqlite")
    controller = SyntheticAppContainerController(backend)
    limits = JobPolicyLimits(job_memory_limit_bytes=1024**3, process_memory_limit_bytes=512*1024**2,
                             wall_timeout_s=45)
    target = EXPERIMENTAL_CONFINED_PYTEST_TARGET
    arguments = ["-I", "-S", "-B", str(repo / "tests/experimental_confined_bootstrap.py"),
                 "--report-out", str(report_path), "--", "--controller-context", str(context_path),
                 "--target", target]

    def create_job(job_limits):
        with controller_object_security(controller_sid=identities.controller_sid,
                                        launcher_sid=identities.launcher_sid) as (attrs, _):
            return backend.create_job(job_limits, local_security_attributes=ctypes.byref(attrs))

    def probe():
        with _retained_launcher_token(backend, handoff=handoff) as (token, require_live_launcher):
            def create():
                require_live_launcher()
                return create_suspended_appcontainer_from_token(
                    token, expected_launcher_sid=identities.launcher_sid, appcontainer_sid=state.appcontainer_sid,
                    executable=str(s.runtime_python_exe), arguments=arguments, working_directory=str(repo),
                    environment=build_confined_bootstrap_child_env(s),
                )

            def authorize(child, job):
                parent_pid = _observe_parent_pid(backend._k32, child.pid)
                if parent_pid != os.getpid():
                    raise PermissionError("O pai observado diverge do controlador.")
                verify_controller_object_security(child, job, controller_sid=identities.controller_sid)
                evidence.update(child_pid=child.pid, child_creation_time=child.creation_time_100ns,
                                parent_pid=parent_pid)

                def sign():
                    evidence["launcher_authenticated"] = True
                    return controller._sign_single_launch_context(
                        state, child, approved_repo_root=repo, approved_interpreter=s.runtime_python_exe,
                        approved_site_packages=[deps], approved_targets=[target], limits_override=limits, ttl_seconds=30,
                    )

                def publish(context, receipt):
                    if fault == "receipt":
                        envelope = json.loads(receipt)
                        signature = envelope["signature"]
                        envelope["signature"] = ("B" if signature[0] == "A" else "A") + signature[1:]
                        receipt = json.dumps(envelope, ensure_ascii=True).encode("ascii")
                    evidence["context_sha256"] = sha256(context).hexdigest()
                    evidence["receipt_sha256"] = sha256(receipt).hexdigest()
                    evidence["consumed"] = journal.confirmed(state.launch_id, evidence["context_sha256"], child.pid,
                                                            child.creation_time_100ns)
                    if not evidence["consumed"]:
                        raise RuntimeError("Consumo não confirmado antes da publicação.")
                    if fault == "cng":
                        evidence["cng"] = prove_cng_receipt(
                            journal, context, receipt, identities=identities,
                            binding={"launch_id": state.launch_id, "pid": child.pid,
                                     "creation_time": child.creation_time_100ns},
                        )
                    publish_experimental_consumption(context_path, context, receipt)

                def resume():
                    backend.resume_thread(child.thread_handle)
                    evidence["resumed"] = True

                try:
                    serve_experimental_authorization(
                        session_pipe_name(state.launch_id), controller_sid=identities.controller_sid,
                        launcher_sid=identities.launcher_sid, launcher_handle=handoff.process_handle, timeout_ms=15000,
                        journal=journal, launch_id=state.launch_id, pid=child.pid, creation_time=child.creation_time_100ns,
                        sign=sign, publish=publish, resume=resume,
                    )
                except FileExistsError:
                    if (fault != "collision" or evidence["resumed"] or not evidence.get("consumed")
                            or context_path.read_bytes() != b"preexisting-context"
                            or context_path.with_name("context.json.consumed.json").exists()):
                        raise
                    evidence["collision_rejected"] = True
                    return
                if fault == "collision":
                    raise RuntimeError("A publicação aceitou um contexto já existente.")
                stopped, code = backend.wait_process_terminated(child.process_handle, limits.wall_timeout_s * 1000)
                report = None
                if stopped and report_path.is_file():
                    with report_path.open("rb") as stream:
                        raw = stream.read(65537)
                    if len(raw) <= 65536:
                        report = json.loads(raw)
                accepted, reasons = evaluate_confined_bootstrap_acceptance(
                    terminated=stopped, exit_code=code, bootstrap_report=report, expected_session_guid=state.guid,
                    expected_launch_id=state.launch_id, expected_appcontainer_sid=state.appcontainer_sid,
                    require_native_inspector=True,
                )
                evidence.update(bootstrap_exit_code=code, bootstrap_accepted=accepted, bootstrap_failure_reasons=reasons)
                receipt_verified = False
                if report is not None:
                    evidence["bootstrap_report"] = report
                    receipt_verified = "durable_consumption_receipt_verified" in (report.get("limits_audit") or {}).get(
                        "measured_limits", [],
                    )
                evidence["receipt_verified"] = receipt_verified
                if fault == "receipt":
                    if (
                        not stopped or code in (None, 0) or not report or accepted or receipt_verified
                        or report.get("failure_code") != "INVALID_CONSUMPTION_SIGNATURE"
                        or report.get("pytest_modules_count") != 0
                    ):
                        raise RuntimeError("Recusa do recibo adulterado antes do pytest não confirmada.")
                    evidence["tamper_rejected"] = True
                    return
                if not accepted or not receipt_verified:
                    raise RuntimeError("Bootstrap independente ou recibo não foi aceito.")

            evidence["containment"] = run_suspended_creation_probe(
                backend, limits=limits, create=create, create_job=create_job, verify_objects=authorize,
            )
            evidence["replay_rejected"] = not journal.reserve(state.launch_id)
            if not evidence["replay_rejected"]:
                raise RuntimeError("Foi possível reservar novamente um lançamento consumido.")

    evidence["controller_profile"] = {}
    run_controller_profile_probe(
        SimpleNamespace(create_exclusive_profile=lambda name: create_exclusive_profile(backend, name),
                        delete_appcontainer=backend.delete_appcontainer),
        profile_name=state.appcontainer_name, expected_sid=state.appcontainer_sid,
        evidence=evidence["controller_profile"], probe=probe,
    )
