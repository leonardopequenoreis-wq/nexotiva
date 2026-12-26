# -*- mode: python ; coding: utf-8 -*-
# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

# Especificação PyInstaller do Nexotiva, versionada (Inc 162, decisão de 12/12/2026).
#
# Todos os caminhos são relativos à pasta deste arquivo (SPECPATH): nada de caminho da máquina.
# Espelha o comando de scripts/build_exe.py; tests/unit/test_build_spec_and_lock_inc162.py confere.
# Antes de usar, gere LICENSES/THIRD_PARTY.txt (scripts/generate_third_party_licenses.py). Como o
# build_exe.py, este arquivo recusa ambiente fora do requirements.lock e apaga os __pycache__ de
# migrations (A-N13, Inc 187). Uso:
#     python -m PyInstaller --noconfirm --clean COOPERA.spec
# O --clean faz compilar do zero. Ele age antes de este arquivo rodar, por isso precisa vir no comando.
import importlib.util
import os
import shutil
import sys

ROOT = SPECPATH  # noqa: F821 - definido pelo PyInstaller
SRC = os.path.join(ROOT, "src")
ASSETS = os.path.join(SRC, "coopera", "presentation", "assets")
MIGRATIONS = os.path.join(SRC, "coopera", "infrastructure", "database", "migrations")
LICENSES = os.path.join(ROOT, "LICENSES")


# A-N13 (Inc 187): rodar este arquivo direto passa pelas mesmas travas do scripts/build_exe.py.
def _locked_environment_problems():
    """Diferenças entre o ambiente e o requirements.lock, conferidas pelo próprio build_exe.py."""
    scripts = os.path.join(ROOT, "scripts")
    sys.path.insert(0, scripts)
    try:
        loader = importlib.util.spec_from_file_location("coopera_build_exe", os.path.join(scripts, "build_exe.py"))
        build_exe = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(build_exe)
    finally:
        sys.path.remove(scripts)
    with open(os.path.join(ROOT, build_exe.LOCK_FILE), encoding="utf-8") as handle:
        return build_exe.locked_environment_problems(handle.read())


_problems = _locked_environment_problems()
if _problems:
    raise SystemExit(
        "O ambiente de build não é o do requirements.lock. Crie um ambiente novo e instale pelo lock\n"
        "  python -m pip install --require-hashes -r requirements.lock\n" + "\n".join(_problems)
    )
# Como o build_exe.py: nada de .pyc obsoleto das migrations dentro do executável.
for _folder, _subfolders, _files in os.walk(MIGRATIONS):
    for _name in _subfolders:
        if _name == "__pycache__":
            shutil.rmtree(os.path.join(_folder, _name), ignore_errors=True)

a = Analysis(  # noqa: F821
    [os.path.join(SRC, "coopera", "main.py")],
    pathex=[SRC],
    binaries=[],
    datas=[
        (os.path.join(ROOT, "alembic.ini"), "."),
        (MIGRATIONS, "coopera/infrastructure/database/migrations"),
        (ASSETS, "coopera/presentation/assets"),
        (os.path.join(ROOT, "LICENSE"), "."),
        (os.path.join(ROOT, "NOTICE"), "."),
        (os.path.join(LICENSES, "LGPL-3.0.txt"), "LICENSES"),
        (os.path.join(LICENSES, "GPL-3.0.txt"), "LICENSES"),
        (os.path.join(LICENSES, "OFL-1.1-Montserrat.txt"), "LICENSES"),
        (os.path.join(LICENSES, "THIRD_PARTY.txt"), "LICENSES"),
    ],
    hiddenimports=[
        "PySide6.QtSvg",
        "PySide6.QtSvgWidgets",
        "rfc8785",
        "openpyxl",
        "logging.config",
        "logging.handlers",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Nexotiva",
    icon=os.path.join(ASSETS, "brand", "nexotiva_app.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="Nexotiva",
)
