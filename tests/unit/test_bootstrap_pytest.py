# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Regressão focada do verificador v2 e bootstrap pré-pytest (B0.1-R, §§ 7.3–7.5, 8.2, 10.1, 10.3, 11.1)."""

from __future__ import annotations

import base64
import json
import msvcrt
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from tests.bootstrap_context import (
    CONTEXT_DOMAIN_PREFIX,
    CONTROLLER_CONTRACT_DEPENDENCY,
    MAX_ANCHOR_BYTES,
    MAX_CONTEXT_BYTES,
    RFC7515_ES256_TEST_VECTOR,
    TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED,
    BootstrapValidationError,
    SyntheticOSProcessDouble,
    Win32SingleHandleReader,
    _canonical_json_bytes,
    _win32_kernel32,
    issue_synthetic_controller_session,
    load_and_verify_fixed_trust_anchor,
    sign_es256_bytes,
    validate_controller_context_and_policy,
    verify_es256_signature,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_VENV_SP = REPO_ROOT / ".venv" / "Lib" / "site-packages"
VENV_SITE_PACKAGES = (
    _DEFAULT_VENV_SP
    if _DEFAULT_VENV_SP.is_dir()
    else next(
        (Path(p).resolve() for p in sys.path if Path(p).name == "site-packages" and (Path(p) / "pytest").is_dir()),
        _DEFAULT_VENV_SP,
    )
)
PROBE_SCRIPT = REPO_ROOT / "tests" / "bootstrap_probe.py"
BOOTSTRAP_SCRIPT = REPO_ROOT / "tests" / "bootstrap_pytest.py"


def _hex_coords_to_b64url(x_hex: str, y_hex: str, d_hex: str) -> tuple[str, str, str]:
    """Converte coordenadas hex sintéticas para Base64URL sem padding."""
    return tuple(
        base64.urlsafe_b64encode(bytes.fromhex(h)).rstrip(b"=").decode("ascii")
        for h in (x_hex, y_hex, d_hex)
    )


GRACE_KEY_COORDS = (
    "9WO4loBgfjSlJ6eHjD9muyyOA2ubDcWM3-3tj3yY3gg",
    "envb4HpsGO_O74OmmasuDu7fE3xh0JOc8yTW45LLqtk",
    "IfclUeOpirmKxInJalbzBXB7NIII_7xw_65kLL1hm4Q",
)
REVOKED_KEY_COORDS = _hex_coords_to_b64url(
    "ff91dbb63706ba5c2a69aac5bf17ad55e48666e8e001c2d3157cc367a9f57d05",
    "8b74a41eeaaae40bf7f9921e78047d74853f3ed1daaea6909ec6f129f59fc078",
    "770d404b501f9b01b0415e1623b7b6331dbe36331b67b5e688184a7ec4dfd278",
)
UNTRUSTED_KEY_COORDS = _hex_coords_to_b64url(
    "0dc3726e8d531835f6f41217d18a9590f263c20a53340e3e63c990194c735d23",
    "16538d67910faa4a0feebd0dcc3adafae39ac659ba2716dee4b231685fc76fd7",
    "0b527813486decdda8d0de3c5b682a660ec3cfda7a3a0005cd962a39f91925c1",
)


def _parse_probe_stdout(stdout: str) -> dict:
    """Extrai o JSON emitido por `tests/bootstrap_probe.py`."""
    marker = "[BOOTSTRAP_PROBE_RESULT] "
    for line in stdout.splitlines():
        if line.startswith(marker):
            return json.loads(line[len(marker) :])
    raise AssertionError(f"Marcador {marker!r} não encontrado na saída:\n{stdout}")


def _clean_child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Constrói ambiente controlado para subprocesso, removendo opções externas herdadas."""
    env = dict(os.environ)
    for key in (
        "PYTEST_ADDOPTS",
        "PYTEST_PLUGINS",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
        "PYTHONPATH",
        "PYTHONHOME",
        "COOPERA_TEST_ANCHOR",
        "COOPERA_DATA_DIR",
        "COOPERA_DB_PATH",
        "COOPERA_DEVICE_ID",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_probe(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    python_flags: list[str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict]:
    """Executa a sonda externa fora do pytest em subprocesso isolado."""
    flags = python_flags if python_flags is not None else ["-I", "-S", "-B"]
    cmd = [sys.executable, *flags, str(PROBE_SCRIPT), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=_clean_child_env(env),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    report = _parse_probe_stdout(proc.stdout)
    return proc, report


def _create_isolated_anchor(base_temp: Path) -> Path:
    """Cria âncora temporária curta em %TEMP% (ou na raiz descartável da sessão externa)."""
    root = (
        base_temp.parents[1]
        if (base_temp.name == "temp" and base_temp.parent.name.startswith("coopera_test_"))
        else base_temp
    )
    anchor = root / f"a_{uuid.uuid4().hex[:8]}"
    anchor.mkdir()
    return anchor


def _write_double_file(anchor: Path, double: SyntheticOSProcessDouble) -> Path:
    """Grava arquivo de duplo sintético de SO para uso exclusivo pela sonda."""
    double_path = anchor / f"dbl_{uuid.uuid4().hex[:8]}.json"
    double_path.write_text(json.dumps(double.to_dict(), indent=2, ensure_ascii=True), encoding="utf-8")
    return double_path


def _assert_zero_pytest_and_coopera_imports(report: dict, *, require_no_site: bool = True) -> None:
    """Comprova que nenhuma importação de pytest, pluggy, plugins ou coopera.* ocorreu."""
    assert report["pytest_modules_count"] == 0
    assert report["pluggy_modules_count"] == 0
    assert report["external_plugin_modules_count"] == 0
    assert report["coopera_modules_count"] == 0
    if require_no_site:
        assert report["site_modules"] == []


def _resign_envelope(
    artifacts,
    *,
    key_id: str | None = None,
    coords: tuple[str, str, str] | None = None,
    mutator=None,
) -> None:
    """Reassina payload sintético após mutação controlada para isolar testes de política/controles."""
    payload = json.loads(json.dumps(artifacts.payload))
    if mutator is not None:
        mutator(payload)
    x_b, y_b, d_b = coords or (
        RFC7515_ES256_TEST_VECTOR["x_b64url"],
        RFC7515_ES256_TEST_VECTOR["y_b64url"],
        RFC7515_ES256_TEST_VECTOR["d_b64url"],
    )
    sig_b64 = sign_es256_bytes(
        signing_input=CONTEXT_DOMAIN_PREFIX + _canonical_json_bytes(payload),
        x_b64url=x_b,
        y_b64url=y_b,
        d_b64url=d_b,
    )
    envelope = {
        "schema_version": artifacts.envelope["schema_version"],
        "payload": payload,
        "signature": {
            "alg": "ES256",
            "key_id": key_id or artifacts.envelope["signature"]["key_id"],
            "value_b64url": sig_b64,
        },
    }
    artifacts.context_path.write_text(json.dumps(envelope, indent=2, ensure_ascii=True), encoding="utf-8")


def test_dependency_declaration_and_real_gate_remain_locked():
    """Confirma que a entrada real segue bloqueada e a dependência registrada."""
    assert TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED is False
    assert "OPEN_DEPENDENCY" in CONTROLLER_CONTRACT_DEPENDENCY


def test_es256_cng_verifier_accepts_known_rfc7515_vector_and_rejects_tampering():
    """Valida a verificação CNG ES256 contra vetor sintético conhecido (RFC 7515 A.3.1)."""
    pub = RFC7515_ES256_TEST_VECTOR["public_key_p256_x962_b64url"]
    msg = RFC7515_ES256_TEST_VECTOR["signing_input"]
    sig = RFC7515_ES256_TEST_VECTOR["signature_b64url"]

    assert verify_es256_signature(signing_input=msg, signature_b64url=sig, public_key_x962_b64url=pub) is True

    raw_sig = bytearray(base64.urlsafe_b64decode(sig + "=="))
    raw_sig[0] ^= 0x01
    bad_sig = base64.urlsafe_b64encode(bytes(raw_sig)).rstrip(b"=").decode("ascii")
    assert verify_es256_signature(signing_input=msg, signature_b64url=bad_sig, public_key_x962_b64url=pub) is False
    assert verify_es256_signature(signing_input=msg + b"!", signature_b64url=sig, public_key_x962_b64url=pub) is False


def test_probe_rejects_missing_context_and_caller_authority_selection():
    """Contexto ausente e tentativa do chamador de escolher chave/âncora encerram antes do pytest."""
    proc_missing, report_missing = _run_probe([])
    assert proc_missing.returncode == 2
    _assert_zero_pytest_and_coopera_imports(report_missing)
    assert "BOOTSTRAP_NAO_APROVADO" in proc_missing.stderr

    for forbidden_flag in ("--controller-key-file", "--trust-anchor"):
        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--",
                "--controller-context",
                "C:\\temp\\ctx.json",
                forbidden_flag,
                "C:\\temp\\rogue_key.json",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert "FORBIDDEN_CLI_ARGUMENT" in proc.stderr


def test_probe_rejects_self_asserted_env_vars_only_with_zero_pytest_imports():
    """Variáveis COOPERA_* isoladas sem contexto verificável são rejeitadas antes do pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    rogue_dir = system_temp / f"coopera_test_{uuid.uuid4()}"
    rogue_dir.mkdir()
    try:
        proc, report = _run_probe(
            [],
            env={
                "COOPERA_TEST_ANCHOR": str(system_temp),
                "COOPERA_DATA_DIR": str(rogue_dir),
                "COOPERA_DB_PATH": str(rogue_dir / "test.db"),
                "COOPERA_DEVICE_ID": "self-asserted-process",
            },
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert "BOOTSTRAP_NAO_APROVADO" in proc.stderr
    finally:
        shutil.rmtree(rogue_dir, ignore_errors=True)


def test_probe_valid_v2_session_enforces_strict_order_blocks_pth_and_records_limits():
    """Caso positivo v2: âncora fixa, ES256 válido, ordem estrita, .pth inerte e registro de limites."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        synth_sp = anchor / "synthetic_site_packages"
        synth_sp.mkdir()
        pth_canary = anchor / "pth_executed.canary"
        site_canary = anchor / "sitecustomize_executed.canary"
        user_canary = anchor / "usercustomize_executed.canary"

        (synth_sp / "malicious_probe.pth").write_text(
            f"import pathlib; pathlib.Path({str(pth_canary)!r}).write_text('EXECUTED', encoding='utf-8')\n",
            encoding="utf-8",
        )
        (synth_sp / "sitecustomize.py").write_text(
            f"import pathlib; pathlib.Path({str(site_canary)!r}).write_text('EXECUTED', encoding='utf-8')\n",
            encoding="utf-8",
        )
        (synth_sp / "usercustomize.py").write_text(
            f"import pathlib; pathlib.Path({str(user_canary)!r}).write_text('EXECUTED', encoding='utf-8')\n",
            encoding="utf-8",
        )

        double = SyntheticOSProcessDouble()
        double_path = _write_double_file(anchor, double)
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES, synth_sp],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
        )
        assert not artifacts.basetemp.exists()

        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )

        assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
        assert report["synthetic_order_probe"] is True
        assert report["exit_code"] == 0
        assert report["site_modules"] == []
        assert report["external_plugin_modules_count"] == 0
        assert report["env_snapshot"]["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
        assert report["env_snapshot"]["COOPERA_DATA_DIR"] == str(artifacts.data_dir)
        assert report["env_snapshot"]["COOPERA_DB_PATH"] == str(artifacts.db_path)

        assert not pth_canary.exists()
        assert not site_canary.exists()
        assert not user_canary.exists()
        assert artifacts.basetemp.is_dir()

        limits_audit = report["limits_audit"]
        assert limits_audit is not None
        assert "job_associated" in limits_audit["measured_limits"]
        assert "job_active_process_limit" in limits_audit["measured_limits"]
        assert "job_job_memory_limit_bytes" in limits_audit["measured_limits"]
        assert "job_process_memory_limit_bytes" in limits_audit["measured_limits"]
        assert limits_audit["declared_only_obligations"] == {
            "wall_timeout_s": "DECLARED_CONTROLLER_OBLIGATION",
            "fs_acl_confinement": "DECLARED_AWAITING_CONFINED_TRIAL",
            "network_isolation": "DECLARED_AWAITING_CONFINED_TRIAL",
        }

        events = report["ordered_events"]
        assert (
            events.index("stage:pre_helper_isolation_ok")
            < events.index("stage:helpers_loaded")
            < events.index("stage:context_validated")
            < events.index("stage:sys_path_and_policy_configured")
            < events.index("import:pytest")
            < events.index("stage:pytest_imported")
            < events.index("stage:conftest_entered")
            < events.index("stage:conftest_second_barrier_ok")
            < next(i for i, e in enumerate(events) if e == "import:coopera" or e.startswith("import:coopera."))
        )
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.parametrize(
    ("mode", "expected_code"),
    [
        ("duplicate_top", "DUPLICATE_JSON_KEY"),
        ("duplicate_nested", "DUPLICATE_JSON_KEY"),
        ("unknown_envelope_field", "UNKNOWN_FIELD"),
        ("unknown_payload_field", "UNKNOWN_FIELD"),
        ("utf8_bom", "BOM_PROHIBITED"),
        ("float_value", "FLOAT_PROHIBITED"),
    ],
)
def test_probe_rejects_closed_parser_violations_before_pytest(mode: str, expected_code: str):
    """Parser fechado rejeita duplicatas, campos extras, BOM e floats antes do pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double = SyntheticOSProcessDouble()
        double_path = _write_double_file(anchor, double)
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
        )

        if mode == "duplicate_top":
            raw_text = artifacts.context_path.read_text(encoding="utf-8")
            injected = raw_text[:-1] + ',\n  "schema_version": "coopera.b01r.session_context.v2"\n}'
            artifacts.context_path.write_text(injected, encoding="utf-8")
        elif mode == "duplicate_nested":
            raw_text = artifacts.context_path.read_text(encoding="utf-8")
            injected = raw_text.replace('"alg": "ES256",', '"alg": "ES256", "alg": "ES256",', 1)
            artifacts.context_path.write_text(injected, encoding="utf-8")
        elif mode == "unknown_envelope_field":
            env_obj = dict(artifacts.envelope)
            env_obj["unexpected_top_key"] = True
            artifacts.context_path.write_text(json.dumps(env_obj), encoding="utf-8")
        elif mode == "unknown_payload_field":
            _resign_envelope(artifacts, mutator=lambda p: p.__setitem__("unexpected_payload_key", "x"))
        elif mode == "utf8_bom":
            artifacts.context_path.write_bytes(b"\xef\xbb\xbf" + artifacts.context_path.read_bytes())
        elif mode == "float_value":
            _resign_envelope(
                artifacts,
                mutator=lambda p: p["confinement"]["execution_deadline"].__setitem__("wall_timeout_s", 30.5),
            )

        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert expected_code in proc.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_probe_rejects_altered_signature_and_payload_tampering_before_pytest():
    """Assinatura ES256 alterada ou payload adulterado falham antes do pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double = SyntheticOSProcessDouble()
        double_path = _write_double_file(anchor, double)
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
        )

        # 1) Alteração na própria assinatura ES256
        altered = json.loads(artifacts.context_path.read_text(encoding="utf-8"))
        sig_val = altered["signature"]["value_b64url"]
        flipped_char = "A" if sig_val[0] != "A" else "B"
        altered["signature"]["value_b64url"] = flipped_char + sig_val[1:]
        artifacts.context_path.write_text(json.dumps(altered), encoding="utf-8")

        proc_sig, rep_sig = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc_sig.returncode == 2
        _assert_zero_pytest_and_coopera_imports(rep_sig)
        assert "INVALID_ATTESTATION" in proc_sig.stderr

        # 2) Assinatura original restaurada, payload adulterado depois
        tampered = dict(artifacts.envelope)
        tampered_payload = json.loads(json.dumps(artifacts.payload))
        tampered_payload["session_state"] = "CLOSED"
        tampered["payload"] = tampered_payload
        artifacts.context_path.write_text(json.dumps(tampered), encoding="utf-8")

        proc_pay, rep_pay = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc_pay.returncode == 2
        _assert_zero_pytest_and_coopera_imports(rep_pay)
        assert "INVALID_ATTESTATION" in proc_pay.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.parametrize(
    ("key_id", "coords", "expected_code"),
    [
        ("synthetic-es256-revoked-v1", REVOKED_KEY_COORDS, "KEY_REVOKED"),
        ("synthetic-es256-grace-v1", GRACE_KEY_COORDS, "KEY_NOT_ACTIVE_FOR_LAUNCH"),
        ("untrusted-external-key-v99", UNTRUSTED_KEY_COORDS, "UNKNOWN_KEY_ID"),
    ],
)
def test_probe_rejects_revoked_grace_and_untrusted_keys_before_pytest(
    key_id: str,
    coords: tuple[str, str, str],
    expected_code: str,
):
    """Chaves revogadas, apenas de graça ou desconhecidas na âncora fixa são recusadas antes do pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double = SyntheticOSProcessDouble()
        double_path = _write_double_file(anchor, double)
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
            key_id=key_id,
            signing_key_coords=coords,
        )
        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert expected_code in proc.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.parametrize(
    ("mutator", "expected_code"),
    [
        (lambda p: p["policy"].__setitem__("pinned_policy_digest_sha256", "0" * 64), "POLICY_DIVERGENCE"),
        (lambda p: p["policy"].__setitem__("allowed_plugins", "ALLOW_ALL"), "INVALID_PLUGIN_POLICY"),
        (
            lambda p: p["policy"].__setitem__("approved_targets", ["tests/unit/test_validators.py"]),
            "UNAUTHORIZED_TARGET",
        ),
        (lambda p: p["confinement"]["job_limits"].__setitem__("active_process_limit", 4), "CONFINEMENT_POLICY_MISMATCH"),
    ],
)
def test_probe_rejects_policy_divergence_before_pytest(mutator, expected_code: str):
    """Divergências de política assinada contra a âncora fixa falham antes de importar pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double = SyntheticOSProcessDouble()
        double_path = _write_double_file(anchor, double)
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
            payload_mutator=mutator,
        )
        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert expected_code in proc.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_probe_verifies_launch_binding_and_rejects_second_presentation_before_pytest():
    """Duplo comprova vínculo único de lançamento e recusa segunda apresentação antes do pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double = SyntheticOSProcessDouble()
        double_path = _write_double_file(anchor, double)
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
        )

        # 1) Primeira apresentação válida
        proc1, rep1 = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc1.returncode == 0
        assert rep1["exit_code"] == 0

        # 2a) Reapresentação imediata com pytest_basetemp existente -> BASETEMP_PRECREATED (0 imports)
        proc2a, rep2a = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc2a.returncode == 2
        _assert_zero_pytest_and_coopera_imports(rep2a)
        assert "BASETEMP_PRECREATED" in proc2a.stderr

        # 2b) Mesmo removendo basetemp, marca launch_<id>.claim bloqueia segunda apresentação -> SECOND_PRESENTATION_REJECTED
        shutil.rmtree(artifacts.basetemp)
        proc2b, rep2b = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc2b.returncode == 2
        _assert_zero_pytest_and_coopera_imports(rep2b)
        assert "SECOND_PRESENTATION_REJECTED" in proc2b.stderr

        # 2c) Novo processo filho (PID/CreationTime distintos no duplo) -> LAUNCH_BINDING_MISMATCH
        mismatched_double = _write_double_file(
            anchor,
            replace(double, child_pid=double.child_pid + 1, child_creation_time_100ns=double.child_creation_time_100ns + 99),
        )
        proc2c, rep2c = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(mismatched_double),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc2c.returncode == 2
        _assert_zero_pytest_and_coopera_imports(rep2c)
        assert "LAUNCH_BINDING_MISMATCH" in proc2c.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.parametrize(
    ("double_override", "payload_mutator", "expected_code"),
    [
        ({"now_utc": "2026-11-15T12:02:00Z"}, None, "LAUNCH_EXPIRED"),
        ({"is_in_job": False}, None, "CONFINEMENT_CONTROL_FAILED"),
        ({"job_kill_on_close": False}, None, "CONFINEMENT_CONTROL_FAILED"),
        ({"job_breakaway_allowed": True}, None, "CONFINEMENT_CONTROL_FAILED"),
        ({"job_active_process_limit": None}, None, "CONFINEMENT_CONTROL_FAILED"),
        ({"job_job_memory_limit_bytes": None}, None, "CONFINEMENT_CONTROL_FAILED"),
        ({"token_elevation": 1}, None, "CONFINEMENT_CONTROL_FAILED"),
        ({"has_admin_group": True}, None, "CONFINEMENT_CONTROL_FAILED"),
        ({"network_capabilities": ["internetClient"]}, None, "CONFINEMENT_CONTROL_FAILED"),
        (None, lambda p: p["confinement"].pop("execution_deadline"), "MISSING_REQUIRED_FIELD"),
        (None, lambda p: p["confinement"].pop("fs_acl_attestation"), "MISSING_REQUIRED_FIELD"),
        (None, lambda p: p["confinement"].pop("network_attestation"), "MISSING_REQUIRED_FIELD"),
    ],
)
def test_probe_rejects_missing_or_failing_mandatory_controls_before_pytest(
    double_override: dict | None,
    payload_mutator,
    expected_code: str,
):
    """Controles obrigatórios ausentes ou reprovados no duplo encerram antes de importar pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        base_double = SyntheticOSProcessDouble()
        test_double = replace(base_double, **double_override) if double_override else base_double
        if double_override and "network_capabilities" in double_override:
            test_double = replace(test_double, network_capabilities=tuple(double_override["network_capabilities"]))
        double_path = _write_double_file(anchor, test_double)

        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=base_double,
            payload_mutator=payload_mutator,
        )

        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert expected_code in proc.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.parametrize(
    ("env_key", "env_val"),
    [
        ("PYTEST_ADDOPTS", "--basetemp=C:\\rogue_basetemp"),
        ("PYTEST_PLUGINS", "rogue_plugin"),
        ("PYTHONPATH", "C:\\rogue_pythonpath"),
        ("PYTHONHOME", "C:\\rogue_pythonhome"),
    ],
)
def test_probe_rejects_forbidden_external_env_and_missing_isb_before_pytest(env_key: str, env_val: str):
    """Opções externas e ausência de `-I -S -B` são bloqueadas com zero imports."""
    proc_env, rep_env = _run_probe(["--", "--controller-context", "C:\\temp\\ctx.json"], env={env_key: env_val})
    assert proc_env.returncode == 2
    _assert_zero_pytest_and_coopera_imports(rep_env)
    assert "FORBIDDEN_EXTERNAL_ENV_OPTION" in proc_env.stderr

    proc_no_isb, rep_no_isb = _run_probe([], python_flags=["-B"])
    assert proc_no_isb.returncode == 2
    _assert_zero_pytest_and_coopera_imports(rep_no_isb, require_no_site=False)
    assert "BOOTSTRAP_NAO_APROVADO" in proc_no_isb.stderr

    for probe_only_flag in ("--synthetic-order-probe", "--synthetic-os-double=C:\\temp\\double.json"):
        proc_real_flag = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(BOOTSTRAP_SCRIPT), probe_only_flag],
            cwd=str(REPO_ROOT),
            env=_clean_child_env(),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc_real_flag.returncode == 2
        assert "FORBIDDEN_CLI_ARGUMENT" in proc_real_flag.stderr


def test_real_entrypoint_remains_blocked_for_valid_v2_synthetic_context():
    """O ponto de entrada real rejeita também contexto v2 sintético válido com zero imports."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
        )
        cli_args = [
            "--controller-context",
            str(artifacts.context_path),
            "--target",
            "tests/unit/test_device_identity.py",
        ]

        proc_probe, report = _run_probe(["--", *cli_args])
        assert proc_probe.returncode == 2
        assert report["synthetic_order_probe"] is False
        assert report["exit_code"] == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert "BOOTSTRAP_NAO_APROVADO" in proc_probe.stderr
        assert not artifacts.basetemp.exists()

        proc_real = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(BOOTSTRAP_SCRIPT), *cli_args],
            cwd=str(REPO_ROOT),
            env=_clean_child_env(),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc_real.returncode == 2
        assert "BOOTSTRAP_NAO_APROVADO" in proc_real.stderr
        assert not artifacts.basetemp.exists()
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_direct_pytest_without_bootstrap_blocked_by_conftest_second_barrier():
    """Segunda barreira (conftest.py § 7.5) bloqueia pytest direto antes de importar coopera.*."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    rogue_dir = system_temp / f"coopera_test_{uuid.uuid4()}"
    rogue_dir.mkdir()
    try:
        cmd = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            (
                "import builtins, json, sys\n"
                f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
                "coopera_mods = []\n"
                "orig = builtins.__import__\n"
                "def spy(name, *a, **kw):\n"
                "    if name == 'coopera' or name.startswith('coopera.'):\n"
                "        coopera_mods.append(name)\n"
                "    return orig(name, *a, **kw)\n"
                "builtins.__import__ = spy\n"
                "try:\n"
                "    import tests.conftest\n"
                "except BaseException as exc:\n"
                "    print(json.dumps({'error': str(exc), 'coopera_mods': coopera_mods}))\n"
                "    raise SystemExit(2)\n"
                "raise SystemExit(0)"
            ),
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=_clean_child_env(
                {
                    "COOPERA_DATA_DIR": str(rogue_dir),
                    "COOPERA_DB_PATH": str(rogue_dir / "test.db"),
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc.returncode == 2
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        assert result["coopera_mods"] == []
        assert "BOOTSTRAP_NAO_APROVADO" in result["error"]
    finally:
        shutil.rmtree(rogue_dir, ignore_errors=True)


def test_unit_validate_controller_context_rejects_env_tampering_and_authority_override(tmp_path: Path):
    """Confirma recusa em modo real, adulteração de env e proibição de troca de autoridade."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double = SyntheticOSProcessDouble()
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
        )
        with pytest.raises(BootstrapValidationError, match="BOOTSTRAP_NAO_APROVADO"):
            validate_controller_context_and_policy(
                context_path_raw=str(artifacts.context_path),
                runtime_repo_root=REPO_ROOT,
                allow_synthetic_controller=False,
                os_inspector=double,
            )
        with pytest.raises(BootstrapValidationError, match="FORBIDDEN_AUTHORITY_OVERRIDE"):
            validate_controller_context_and_policy(
                context_path_raw=str(artifacts.context_path),
                key_file_raw=str(tmp_path / "caller.key"),
                runtime_repo_root=REPO_ROOT,
                allow_synthetic_controller=True,
                os_inspector=double,
            )
        with pytest.raises(BootstrapValidationError, match="ENV_TAMPERING_DETECTED"):
            validate_controller_context_and_policy(
                context_path_raw=str(artifacts.context_path),
                runtime_repo_root=REPO_ROOT,
                env={"COOPERA_DATA_DIR": str(tmp_path / "hijacked")},
                allow_synthetic_controller=True,
                os_inspector=double,
            )
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_lexical_validation_runs_before_physical_access_for_anchor_and_context():
    """Validação lexical prévia bloqueia caminhos inválidos com zero chamadas físicas."""
    lstat_calls: list[str] = []

    def _spy_lstat(path_str: str) -> os.stat_result:
        lstat_calls.append(path_str)
        return os.lstat(path_str)

    spy_reader = Win32SingleHandleReader(lstat_fn=_spy_lstat)

    with pytest.raises(BootstrapValidationError, match="INVALID_TRUST_ANCHOR"):
        load_and_verify_fixed_trust_anchor(
            Path("C:\\temp\\..\\evil_anchor.json"),
            handle_reader=spy_reader,
        )
    assert lstat_calls == []

    with pytest.raises(BootstrapValidationError, match="INVALID_CONTEXT_PATH"):
        validate_controller_context_and_policy(
            context_path_raw="C:\\temp\\..\\evil_context.json",
            runtime_repo_root=REPO_ROOT,
            allow_synthetic_controller=True,
            os_inspector=SyntheticOSProcessDouble(),
            handle_reader=spy_reader,
        )
    assert lstat_calls == []

    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double_path = _write_double_file(anchor, SyntheticOSProcessDouble())
        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                "C:\\temp\\..\\evil_context.json",
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert "INVALID_CONTEXT_PATH" in proc.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_bounded_handle_reader_consumes_at_most_limit_plus_one_byte_on_oversize_files():
    """Arquivos de âncora e contexto acima do limite consomem no máximo limite + 1 byte antes do pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        # 1) Âncora acima do limite (limite = 16 KiB -> consome exatamente 16385 bytes)
        oversize_anchor = anchor / "oversize_anchor.json"
        oversize_anchor.write_bytes(b"{" + (b" " * (MAX_ANCHOR_BYTES + 2048)) + b"}")
        anchor_reader = Win32SingleHandleReader()
        with pytest.raises(BootstrapValidationError, match="JSON_SIZE_EXCEEDED"):
            load_and_verify_fixed_trust_anchor(oversize_anchor, handle_reader=anchor_reader)
        assert anchor_reader.last_bytes_consumed == MAX_ANCHOR_BYTES + 1

        # 2) Contexto acima do limite (limite = 64 KiB -> consome exatamente 65537 bytes)
        double = SyntheticOSProcessDouble()
        double_path = _write_double_file(anchor, double)
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
        )
        base_bytes = artifacts.context_path.read_bytes()
        pad_needed = (MAX_CONTEXT_BYTES + 2048) - len(base_bytes)
        oversize_ctx_bytes = base_bytes[:-1] + (b" " * pad_needed) + b"}"
        assert len(oversize_ctx_bytes) == MAX_CONTEXT_BYTES + 2048
        artifacts.context_path.write_bytes(oversize_ctx_bytes)

        ctx_reader = Win32SingleHandleReader()
        with pytest.raises(BootstrapValidationError, match="JSON_SIZE_EXCEEDED"):
            validate_controller_context_and_policy(
                context_path_raw=str(artifacts.context_path),
                runtime_repo_root=REPO_ROOT,
                allow_synthetic_controller=True,
                os_inspector=double,
                handle_reader=ctx_reader,
            )
        assert ctx_reader.last_bytes_consumed == MAX_CONTEXT_BYTES + 1

        # 3) Sonda em subprocesso comprova rejeição com zero imports no limite + 1 exato
        exact_excess_bytes = base_bytes[:-1] + (b" " * ((MAX_CONTEXT_BYTES + 1) - len(base_bytes))) + b"}"
        assert len(exact_excess_bytes) == MAX_CONTEXT_BYTES + 1
        artifacts.context_path.write_bytes(exact_excess_bytes)
        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert "JSON_SIZE_EXCEEDED" in proc.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_real_ntfs_file_swap_between_pre_inspection_and_handle_open_is_rejected():
    """Substituição real de arquivo entre pré-inspeção e abertura do handle é detectada pelo mesmo handle."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        double = SyntheticOSProcessDouble()
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=double,
        )
        replacement = artifacts.audit_logs_dir / "replacement_ctx.json"
        replacement.write_bytes(artifacts.context_path.read_bytes())

        def _swap_on_open(canonical_str: str, label: str) -> None:
            if label == "controller_context":
                os.replace(str(replacement), canonical_str)

        swap_reader = Win32SingleHandleReader(on_before_open=_swap_on_open)
        with pytest.raises(BootstrapValidationError, match="TOCTOU_REPLACEMENT_DETECTED"):
            validate_controller_context_and_policy(
                context_path_raw=str(artifacts.context_path),
                runtime_repo_root=REPO_ROOT,
                allow_synthetic_controller=True,
                os_inspector=double,
                handle_reader=swap_reader,
            )
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.parametrize(
    ("toctou_mode", "expected_code"),
    [
        ("trust_anchor_swap_before_open", "TOCTOU_REPLACEMENT_DETECTED"),
        ("trust_anchor_swap_before_read", "TOCTOU_REPLACEMENT_DETECTED"),
        ("trust_anchor_reparse_handle", "REPARSE_POINT_DETECTED"),
        ("controller_context_swap_before_open", "TOCTOU_REPLACEMENT_DETECTED"),
        ("controller_context_swap_before_read", "TOCTOU_REPLACEMENT_DETECTED"),
        ("controller_context_reparse_handle", "REPARSE_POINT_DETECTED"),
    ],
)
def test_probe_rejects_simulated_toctou_replacement_before_pytest(toctou_mode: str, expected_code: str):
    """Substituição simulada em âncora e contexto falha pelo mesmo handle antes de importar pytest."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        base_double = SyntheticOSProcessDouble()
        artifacts = issue_synthetic_controller_session(
            anchor,
            approved_repo_root=REPO_ROOT,
            approved_interpreter=sys.executable,
            approved_site_packages=[VENV_SITE_PACKAGES],
            approved_targets=["tests/unit/test_device_identity.py"],
            os_double=base_double,
        )
        toctou_double = replace(base_double, simulate_toctou_on=toctou_mode)
        double_path = _write_double_file(anchor, toctou_double)

        proc, report = _run_probe(
            [
                "--synthetic-order-probe",
                "--synthetic-os-double",
                str(double_path),
                "--",
                "--controller-context",
                str(artifacts.context_path),
                "--target",
                "tests/unit/test_device_identity.py",
            ]
        )
        assert proc.returncode == 2
        _assert_zero_pytest_and_coopera_imports(report)
        assert expected_code in proc.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_single_handle_reader_uses_binary_mode_preserving_crlf_and_ctrl_z():
    """Leitura pelo mesmo handle usa os.O_RDONLY | os.O_BINARY sem traduzir CRLF nem cortar em 0x1A."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        raw_payload = b'{"crlf":"\r\n","ctrlz":"\x1a","tail":123}\r\n'
        sample = anchor / "binary_sample.json"
        sample.write_bytes(raw_payload)

        seen_flags: list[int] = []

        def _spy_open_osfhandle(handle_val: int, flags: int) -> int:
            seen_flags.append(flags)
            return msvcrt.open_osfhandle(handle_val, flags)

        reader = Win32SingleHandleReader(open_osfhandle_fn=_spy_open_osfhandle)
        res = reader.read_verified_bounded_file(
            str(sample),
            max_bytes=128,
            label="controller_context",
        )
        assert seen_flags == [os.O_RDONLY | os.O_BINARY]
        assert res.raw_bytes == raw_payload
        assert res.bytes_consumed == len(raw_payload)

        # Mesmo com CRLF e 0x1A no início, excesso é contabilizado em bytes brutos até limite + 1
        oversize_bin = b"\r\n\x1a" + (b"X" * 70)
        oversize_sample = anchor / "binary_oversize.json"
        oversize_sample.write_bytes(oversize_bin)
        reader_over = Win32SingleHandleReader(open_osfhandle_fn=_spy_open_osfhandle)
        with pytest.raises(BootstrapValidationError, match="JSON_SIZE_EXCEEDED"):
            reader_over.read_verified_bounded_file(
                str(oversize_sample),
                max_bytes=32,
                label="controller_context",
            )
        assert reader_over.last_bytes_consumed == 33
        assert seen_flags[-1] == (os.O_RDONLY | os.O_BINARY)
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


def test_single_handle_reader_retries_small_buffer_and_does_zero_reads_on_final_path_failures():
    """GetFinalPathNameByHandleW repete em buffer insuficiente e bloqueia antes de os.read em falha/divergência."""
    system_temp = Path(tempfile.gettempdir()).resolve()
    anchor = _create_isolated_anchor(system_temp)
    try:
        sample = anchor / "final_path_sample.json"
        sample.write_bytes(b'{"ok":true}')

        # 1) Buffer inicial menor que o caminho real -> repetição nativa com buffer adequado e leitura bem-sucedida
        read_calls_retry: list[int] = []

        def _spy_read_retry(fd: int, n: int) -> bytes:
            read_calls_retry.append(n)
            return os.read(fd, n)

        reader_retry = Win32SingleHandleReader(initial_path_buf_chars=12, read_fn=_spy_read_retry)
        res_retry = reader_retry.read_verified_bounded_file(
            str(sample),
            max_bytes=128,
            label="controller_context",
        )
        assert res_retry.raw_bytes == b'{"ok":true}'
        assert len(read_calls_retry) >= 1

        # 2) Casos de falha/incompletude/divergência da API -> ZERO chamadas a os.read
        real_k32 = _win32_kernel32()

        class _FakeK32Proxy:
            def __init__(self, final_path_handler) -> None:
                self._handler = final_path_handler

            def __getattr__(self, name: str):
                if name == "GetFinalPathNameByHandleW":
                    return self._handler
                return getattr(real_k32, name)

        def _make_handler(mode: str):
            def _handler(h, buf, buf_chars, flags):
                if mode == "api_zero":
                    return 0
                if mode == "still_insufficient":
                    return buf_chars + 16
                if mode == "truncated_after_small":
                    if buf_chars <= 16:
                        return 64
                    partial = "\\\\?\\C:\\trunc"
                    buf[: len(partial)] = partial
                    return len(partial)
                if mode == "no_extended_prefix":
                    fake_path = str(sample)
                    buf[: len(fake_path)] = fake_path
                    return len(fake_path)
                if mode == "divergent_target":
                    fake_path = "\\\\?\\" + str(anchor / "other_target.json")
                    buf[: len(fake_path)] = fake_path
                    return len(fake_path)
                raise AssertionError(f"Modo desconhecido: {mode}")

            return _handler

        scenarios = [
            ("api_zero", "HANDLE_FINAL_PATH_FAILED", 1024),
            ("still_insufficient", "HANDLE_FINAL_PATH_INCOMPLETE", 16),
            ("truncated_after_small", "TOCTOU_REPLACEMENT_DETECTED", 16),
            ("no_extended_prefix", "TOCTOU_REPLACEMENT_DETECTED", 1024),
            ("divergent_target", "TOCTOU_REPLACEMENT_DETECTED", 1024),
        ]
        for mode, expected_code, init_chars in scenarios:
            read_calls: list[int] = []

            def _forbidden_read(fd: int, n: int, *, _calls=read_calls) -> bytes:
                _calls.append(n)
                return os.read(fd, n)

            reader_fail = Win32SingleHandleReader(
                k32_factory=lambda m=mode: _FakeK32Proxy(_make_handler(m)),
                read_fn=_forbidden_read,
                initial_path_buf_chars=init_chars,
            )
            with pytest.raises(BootstrapValidationError, match=expected_code):
                reader_fail.read_verified_bounded_file(
                    str(sample),
                    max_bytes=128,
                    label="controller_context",
                )
            assert read_calls == [], f"os.read foi chamado indevidamente no cenário {mode!r}"
    finally:
        shutil.rmtree(anchor, ignore_errors=True)
