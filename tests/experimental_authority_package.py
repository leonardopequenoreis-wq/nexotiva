# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Preparação e conferência no Host do pacote de revisão da autoridade B0.1-R."""

import argparse
import hashlib
import json
import re
import stat
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from tests.synthetic_appcontainer_controller import stage_host_confined_bootstrap_package

CONFIG = "b01r_sandbox.wsb"
MANIFEST = "authority-review-manifest.json"
PLAN = "docs/superpowers/plans/2026-11-21-ensaio-criacao-autoridade-b01r.md"
GUIDE = "docs/pacote_revisao_autoridade_b01r.md"
MODE = "review_only"


def _require_regular(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if reparse or not kind(info.st_mode):
        raise ValueError(f"Caminho inesperado no pacote: {path.name}")


def _require_directory_chain(path):
    for directory in (*reversed(path.parents), path):
        _require_regular(directory, directory=True)


def _validate_layout(session, *, sealed):
    _require_directory_chain(session)
    for path in (session / "pkg", session / "out", session / "out/relatorios"):
        _require_regular(path, directory=True)
    if sorted(p.name for p in (session / "out").iterdir()) != ["relatorios"] or any(
        (session / "out/relatorios").iterdir()
    ):
        raise ValueError("O diretório de saída para revisão deve estar vazio.")

    config_path = session / CONFIG
    _require_regular(config_path)
    config = ET.parse(config_path)
    top = config.getroot()
    if top.tag != "Configuration" or [n.text for n in top.findall("Networking")] != ["Disable"]:
        raise ValueError("A rede deve estar desativada no Sandbox.")
    folders = top.findall("MappedFolders")
    if len(folders) != 1 or len(folders[0]) != 2:
        raise ValueError("Mapeamentos inesperados.")
    expected = {
        ("MappedFolder", str(session / name), "C:\\" + name, readonly)
        for name, readonly in (("pkg", "true"), ("out", "false"))
    }
    observed = {
        (item.tag, item.findtext("HostFolder"), item.findtext("SandboxFolder"), item.findtext("ReadOnly"))
        for item in folders[0]
        if sorted(child.tag for child in item) == ["HostFolder", "ReadOnly", "SandboxFolder"]
    }
    if observed != expected:
        raise ValueError("Os mapeamentos não correspondem à sessão dedicada para revisão.")
    allowed = {
        "VGpu", "Networking", "AudioInput", "VideoInput", "PrinterRedirection",
        "ClipboardRedirection", "ProtectedClient", "MappedFolders", "LogonCommand",
    }
    if any(node.tag not in allowed for node in top):
        raise ValueError("Opção inesperada na configuração.")
    for control in ("AudioInput", "VideoInput", "PrinterRedirection", "ClipboardRedirection"):
        values = [n.text for n in top.findall(control)]
        if values not in ([], ["Disable"]):
            raise ValueError(f"Redirecionamento ativo: {control}")
    startup = top.findall("LogonCommand")
    if sealed and startup:
        raise ValueError("O pacote de revisão proíbe comandos automáticos de logon.")
    for command in startup:
        top.remove(command)
    return config


def _inventory(session):
    files = {}

    def include(path):
        _require_regular(path)
        with path.open("rb") as stream:
            files[path.relative_to(session).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()

    pending = [session / "pkg"]
    while pending:
        directory = pending.pop()
        for entry in directory.iterdir():
            if stat.S_ISDIR(entry.lstat().st_mode):
                _require_regular(entry, directory=True)
                pending.append(entry)
            else:
                include(entry)
    for entry in session.iterdir():
        if entry.name not in {"pkg", "out", MANIFEST}:
            include(entry)
    return files


def seal_review_package(session, *, revision):
    """Remove o comando de logon e congela hashes para revisão, sem lançar o convidado."""
    session = session.absolute()
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise ValueError("Revisão Git inválida.")
    manifest = session / MANIFEST
    if manifest.exists() or manifest.is_symlink():
        raise FileExistsError(manifest)
    config = _validate_layout(session, sealed=False)
    config.write(session / CONFIG, encoding="utf-8", xml_declaration=True)
    doc = {"mode": MODE, "revision": revision, "sha256": _inventory(session)}
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump(doc, stream, indent=2, sort_keys=True)
        stream.write("\n")


def verify_review_package(session):
    session = session.absolute()
    _validate_layout(session, sealed=True)
    manifest = session / MANIFEST
    _require_regular(manifest)
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    if doc.get("mode") != MODE or re.fullmatch(r"[0-9a-f]{40}", doc.get("revision", "")) is None:
        raise ValueError("Manifesto de revisão inválido.")
    if doc.get("sha256") != _inventory(session):
        raise ValueError("O inventário diverge dos bytes do pacote.")
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    pack = commands.add_parser("package")
    pack.add_argument("--base-dir", required=True, type=Path)
    pack.add_argument("--site-packages", required=True, type=Path)
    commands.add_parser("verify").add_argument("session", type=Path)
    args = parser.parse_args()
    if args.action == "package":
        root = Path(__file__).resolve().parents[1]
        git = ["git", "-C", str(root)]
        if subprocess.check_output([*git, "status", "--porcelain", "--untracked-files=all"]):
            parser.error("Empacote a partir de um checkout limpo.")
        revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        base = args.base_dir.absolute()
        _require_directory_chain(base)
        session = stage_host_confined_bootstrap_package(
            base_dir=base, repo_root=root, source_site_packages=args.site_packages,
        )
        for name in (PLAN, GUIDE):
            target = session / "pkg/review" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write((root / name).read_bytes())
        seal_review_package(session, revision=revision)
    else:
        session = args.session
    doc = verify_review_package(session)
    print(f"{session.resolve()} | {doc['revision']} | {len(doc['sha256'])} arquivos conferidos")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
