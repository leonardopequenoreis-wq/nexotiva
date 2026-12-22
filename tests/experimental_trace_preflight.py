# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Pré-teste descartável de captura Procmon. Não executa o ensaio P2."""

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

PROC_MON_SHA256 = "aa0b10e936feea464348695f8a85a2dcafd2cb3dabd1d47d8a57e7594783b27b"


def run_preflight(backend, *, session_id, out):
    """Testa armazenamento local, fechamento e exportação; validação de eventos é separada."""
    local = backend.create_local_dir()
    process = backend.start(local)
    if not backend.ready(process):
        backend.stop(process)
        raise RuntimeError("Inicialização da captura não confirmada.")
    try:
        controls = backend.workload()
    finally:
        if not backend.stop(process):
            raise RuntimeError("O término da captura não foi confirmado.")
    if not backend.export(local):
        raise RuntimeError("Exportação do arquivo local não confirmada.")
    backend.copy_evidence(local)
    return {"session_id": session_id, "status": "EXPORTED_UNVERIFIED", "controls": controls}


class LocalSandboxCapture:
    def __init__(self, executable, out, python):
        self.executable = executable
        self.out = out
        self.python = python

    def create_local_dir(self):
        return Path(tempfile.mkdtemp(prefix="coopera_procmon_"))

    def start(self, local):
        return subprocess.Popen([
            str(self.executable), "/AcceptEula", "/Quiet", "/Minimized",
            "/BackingFile", str(local / "capture.pml"),
        ])

    def ready(self, process):
        result = subprocess.run([str(self.executable), "/WaitForIdle"], timeout=40, check=False)
        return result.returncode == 0 and process.poll() is None

    def workload(self):
        from tests.experimental_profile_diagnostic import trace_controls

        return trace_controls()

    def stop(self, process):
        result = subprocess.run([str(self.executable), "/Terminate"], timeout=40, check=False)
        try:
            code = process.wait(timeout=40)
        except subprocess.TimeoutExpired:
            return False
        # O código de saída é evidência; o arquivo só será aceito após conversão e conferência.
        self.process_exit = code
        return result.returncode == 0

    def export(self, local):
        pml = local / "capture.pml"
        csv_path = local / "capture.csv"
        if not pml.is_file() or not pml.stat().st_size:
            return False
        result = subprocess.run(
            [str(self.executable), "/AcceptEula", "/Quiet", "/OpenLog", str(pml), "/SaveAs", str(csv_path)],
            timeout=120, check=False,
        )
        return result.returncode == 0 and csv_path.is_file() and csv_path.stat().st_size > 0

    def copy_evidence(self, local):
        for name in ("capture.pml", "capture.csv"):
            with (local / name).open("rb") as source, (self.out / name).open("xb") as target:
                shutil.copyfileobj(source, target)


def verify_controls(csv_path, controls):
    """Busca eventos do PID e controles positivos e negativos no CSV exportado."""
    found = dict.fromkeys(("file_exists", "file_missing", "registry_exists", "registry_missing"), False)
    marker = controls["marker"].lower()
    with csv_path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"PID", "Operation", "Path", "Result"}
        if not reader.fieldnames or not required <= set(reader.fieldnames):
            raise ValueError("CSV sem colunas esperadas.")
        for row in reader:
            if row["PID"] != str(controls["pid"]):
                continue
            operation, path, result = row["Operation"], row["Path"].lower(), row["Result"]
            if operation == "CreateFile" and result == "SUCCESS" and path.endswith("python.exe"):
                found["file_exists"] = True
            if operation == "CreateFile" and marker in path and result in ("NAME NOT FOUND", "PATH NOT FOUND"):
                found["file_missing"] = True
            if operation == "RegOpenKey" and result == "SUCCESS" and path.endswith("\\software"):
                found["registry_exists"] = True
            if operation == "RegOpenKey" and marker in path and result == "NAME NOT FOUND":
                found["registry_missing"] = True
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if os.name != "nt" or Path(__file__).absolute() != Path("C:/pkg/repo/tests/experimental_trace_preflight.py"):
        raise PermissionError("Pré-teste permitido somente no pacote fixo do convidado.")
    executable = Path("C:/control/Procmon64.exe")
    out = Path("C:/out")
    binding = json.loads(Path("C:/pkg/host_session_binding.json").read_text(encoding="utf-8"))
    if binding.get("expected_mode") != "experimental_isolated" or not binding.get("host_session_id"):
        raise ValueError("Sessão experimental ausente.")
    if hashlib.sha256(executable.read_bytes()).hexdigest() != PROC_MON_SHA256:
        raise ValueError("Hash do instrumento divergente.")
    if any((out / name).exists() for name in ("capture.pml", "capture.csv", "trace-preflight.json")):
        raise FileExistsError("Saída do pré-teste já existe.")
    backend = LocalSandboxCapture(executable, out, Path(sys.executable))
    report = {"session_id": binding["host_session_id"], "started_utc_ns": time.time_ns(),
              "preflight_id": str(uuid.uuid4())}
    error = None
    try:
        report.update(run_preflight(backend, session_id=binding["host_session_id"], out=out))
        report["coverage"] = verify_controls(out / "capture.csv", report["controls"])
        report["status"] = "PASSED" if all(report["coverage"].values()) else "INCONCLUSIVE"
    except Exception as exc:
        report.update(status="INCONCLUSIVE", failure_type=type(exc).__name__)
        error = exc
    report["procmon_process_exit"] = getattr(backend, "process_exit", None)
    report["finished_utc_ns"] = time.time_ns()
    with (out / "trace-preflight.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    if error:
        raise error
    return 0 if report["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
