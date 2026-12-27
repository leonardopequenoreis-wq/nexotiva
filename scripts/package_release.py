# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Gera ZIP, SBOM do ambiente de build e manifesto SHA-256 para Nexotiva --onedir."""

import argparse
import hashlib
import json
import platform
import stat
import tempfile
import tomllib
import uuid
import zipfile
from datetime import UTC, datetime
from importlib.metadata import distributions
from pathlib import Path
from urllib.parse import quote

import package_contents
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ZIP_NAME = "Nexotiva-Windows.zip"
BOM_NAME = "Nexotiva-build.cdx.json"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build_environment_bom(exe_hash: str) -> dict:
    """Inventaria distribuições do interpretador usado para compilar e empacotar."""
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    installed = {}
    for dist in distributions():
        name = canonicalize_name(dist.metadata["Name"])
        installed.setdefault(name, dist)
    refs = {name: f"pkg:pypi/{name}@{quote(dist.version, safe='')}" for name, dist in sorted(installed.items())}
    python_ref = f"cpe:2.3:a:python:python:{platform.python_version()}:*:*:*:*:*:*:*"
    root_ref = f"nexotiva-build-{project['version']}"
    components = [
        {"type": "platform", "name": "Python", "version": platform.python_version(), "bom-ref": python_ref},
        *(
            {"type": "library", "name": name, "version": installed[name].version, "purl": ref, "bom-ref": ref}
            for name, ref in refs.items()
        ),
    ]
    dependencies = []
    for name, ref in refs.items():
        targets = set()
        for text in installed[name].requires or ():
            requirement = Requirement(text)
            target = canonicalize_name(requirement.name)
            if target in refs and (requirement.marker is None or requirement.marker.evaluate({"extra": ""})):
                targets.add(refs[target])
        dependencies.append({"ref": ref, "dependsOn": sorted(targets)})
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "component": {
                "type": "application",
                "name": "Nexotiva build environment",
                "version": project["version"],
                "bom-ref": root_ref,
                "description": "Inventário do ambiente de build (interpretador e pacotes instalados), não do conteúdo do executável.",
            },
            "properties": [
                {"name": "nexotiva:build:platform", "value": platform.system()},
                {"name": "nexotiva:build:architecture", "value": platform.machine()},
                {"name": "nexotiva:release:executable-sha256", "value": exe_hash},
                {"name": "nexotiva:bom:scope", "value": "build-environment"},
                {
                    "name": "nexotiva:bom:scope-note",
                    "value": "Lista pacotes do ambiente de build; alguns (ex.: requests) não entram no executável.",
                },
            ],
        },
        "components": components,
        "dependencies": [
            {"ref": root_ref, "dependsOn": [python_ref, *refs.values()]},
            {"ref": python_ref, "dependsOn": []},
            *dependencies,
        ],
    }


def package_release(source: Path, output: Path) -> None:
    source = source.resolve(strict=True)
    output = output.resolve()
    if output == source or output.is_relative_to(source):
        raise ValueError("O destino precisa ficar fora da pasta empacotada.")
    if output.exists():
        raise FileExistsError(output)
    executable = source / "Nexotiva.exe"
    licenses = source / "_internal" / "LICENSES"
    required = [
        executable,
        source / "_internal" / "LICENSE",
        source / "_internal" / "NOTICE",
        *(
            licenses / name
            for name in ("LGPL-3.0.txt", "GPL-3.0.txt", "OFL-1.1-Montserrat.txt", "THIRD_PARTY.txt")
        ),
    ]
    if any(not path.is_file() or path.stat().st_size == 0 for path in required):
        raise ValueError("Distribuição incompleta: verifique o executável e as licenças obrigatórias.")
    if found := package_contents.problems(source / "_internal"):
        raise ValueError("O pacote tem arquivos que não podem ser distribuídos assim:\n  " + "\n  ".join(found))
    entries = sorted(source.rglob("*"))
    if any(
        path.is_symlink()
        or getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        for path in entries
    ):
        raise ValueError("A distribuição contém links ou junções.")
    files = [path for path in entries if path.is_file()]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nexotiva-release-", dir=output.parent) as work:
        staging = Path(work) / "payload"
        staging.mkdir()
        zip_path = staging / ZIP_NAME
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, (Path("Nexotiva") / path.relative_to(source)).as_posix())
        with zipfile.ZipFile(zip_path) as archive:
            if (bad_entry := archive.testzip()) is not None:
                raise ValueError(f"Falha ao verificar ZIP: {bad_entry}")
            with archive.open("Nexotiva/Nexotiva.exe") as stream:
                exe_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        bom_path = staging / BOM_NAME
        bom_path.write_text(json.dumps(build_environment_bom(exe_hash), indent=2) + "\n", encoding="utf-8")
        sums = (
            "".join(f"{sha256(path)}  {path.name}\n" for path in (zip_path, bom_path))
            + f"{exe_hash}  Nexotiva/Nexotiva.exe\n"
        )
        (staging / "SHA256SUMS.txt").write_text(sums, encoding="ascii")
        staging.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="Nova pasta de saída.")
    parser.add_argument("--dist-dir", type=Path, default=PROJECT_ROOT / "dist" / "Nexotiva")
    args = parser.parse_args()
    package_release(args.dist_dir, args.output_dir)
    print(args.output_dir.resolve())


if __name__ == "__main__":
    main()
