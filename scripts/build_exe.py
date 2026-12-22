# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Script para automação da compilação do executável Windows (Nexotiva.exe) via PyInstaller."""

import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

from generate_third_party_licenses import generate_third_party_licenses

# N05 (Inc 170): o executável só é montado com as versões exatas do requirements.lock (as da CI).
LOCK_FILE = "requirements.lock"
_PIN = re.compile(r"^([A-Za-z0-9_.\-]+)==([^\s\\;]+)", re.MULTILINE)


def _installed_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def locked_environment_problems(lock_text: str, installed=None) -> list[str]:
    """Diferenças entre os pacotes instalados e os pinos do lock; lista vazia quando batem."""
    lookup = installed or _installed_version
    pins = _PIN.findall(lock_text)
    if not pins:
        return ["requirements.lock sem versões travadas"]
    problems = []
    for name, version in pins:
        current = lookup(name)
        if current is None:
            problems.append(f"{name}: não instalado (travado em {version})")
        elif current != version:
            problems.append(f"{name}: instalado {current}, travado em {version}")
    return problems


def build():
    root_dir = Path(__file__).resolve().parent.parent
    lock_problems = locked_environment_problems((root_dir / LOCK_FILE).read_text(encoding="utf-8"))
    if lock_problems:
        print("O ambiente de build não é o do requirements.lock. Crie um ambiente novo e instale com:")
        print("  python -m pip install --require-hashes -r requirements.lock")
        print("Diferenças encontradas:")
        for problem in lock_problems:
            print(f"  - {problem}")
        sys.exit(1)
    src_dir = root_dir / "src"
    entry_point = src_dir / "coopera" / "main.py"
    assets_dir = src_dir / "coopera" / "presentation" / "assets"
    app_icon = assets_dir / "brand" / "nexotiva_app.ico"

    # Regenera LICENSES/THIRD_PARTY.txt a partir das versões exatas do ambiente sys.executable
    third_party_path = generate_third_party_licenses(root_dir / "LICENSES" / "THIRD_PARTY.txt")

    # Validação fail-closed dos artefatos de licença e identidade obrigatórios antes de empacotar
    required_files = (
        root_dir / "LICENSE",
        root_dir / "NOTICE",
        root_dir / "LICENSES" / "LGPL-3.0.txt",
        root_dir / "LICENSES" / "GPL-3.0.txt",
        root_dir / "LICENSES" / "OFL-1.1-Montserrat.txt",
        third_party_path,
        app_icon,
    )
    for req_file in required_files:
        if not req_file.is_file() or req_file.stat().st_size == 0:
            raise FileNotFoundError(f"Arquivo obrigatório ausente ou vazio: {req_file}")

    # Remove caches __pycache__ dentro de migrations para evitar empacotar .pyc obsoleto
    migrations_dir = src_dir / "coopera" / "infrastructure" / "database" / "migrations"
    for pycache_dir in migrations_dir.rglob("__pycache__"):
        shutil.rmtree(pycache_dir, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--windowed",
        "--name=Nexotiva",
        f"--icon={app_icon}",
        f"--paths={src_dir}",
        f"--add-data={root_dir / 'alembic.ini'};.",
        f"--add-data={migrations_dir};coopera/infrastructure/database/migrations",
        f"--add-data={assets_dir};coopera/presentation/assets",
        f"--add-data={root_dir / 'LICENSE'};.",
        f"--add-data={root_dir / 'NOTICE'};.",
        f"--add-data={root_dir / 'LICENSES' / 'LGPL-3.0.txt'};LICENSES",
        f"--add-data={root_dir / 'LICENSES' / 'GPL-3.0.txt'};LICENSES",
        f"--add-data={root_dir / 'LICENSES' / 'OFL-1.1-Montserrat.txt'};LICENSES",
        f"--add-data={third_party_path};LICENSES",
        "--hidden-import=PySide6.QtSvg",
        "--hidden-import=PySide6.QtSvgWidgets",
        "--hidden-import=rfc8785",
        "--hidden-import=openpyxl",
        "--hidden-import=logging.config",
        "--hidden-import=logging.handlers",
        str(entry_point),
    ]

    print("Iniciando build Nexotiva com PyInstaller...")
    print("Comando:", " ".join(cmd))
    result = subprocess.run(cmd, cwd=root_dir, check=False)  # noqa: S603 - comando montado no próprio script
    if result.returncode == 0:
        print("\nBuild concluído com sucesso!")
        print(f"Executável gerado em: {root_dir / 'dist' / 'Nexotiva' / 'Nexotiva.exe'}")
    else:
        print(f"\nFalha no build. Código de retorno: {result.returncode}")
        sys.exit(result.returncode)


if __name__ == "__main__":
    build()
