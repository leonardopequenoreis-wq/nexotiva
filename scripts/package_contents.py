# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O que pode entrar no pacote do Windows, e sob qual aviso de licença (X-11, 27/12/2026).

O PyInstaller leva junto tudo o que os plugins do Qt pedem. Assim entrou no pacote o teclado virtual do Qt, que só existe
sob a GPL-3.0 ou licença comercial, e com ele mais nove bibliotecas que o programa não usa. Aqui a regra é o contrário: do
Qt só entra o que está na lista, e todo arquivo binário precisa de um componente citado em LICENSES/THIRD_PARTY.txt.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

# Arquivos do Qt que o programa usa. Todos são do PySide6-Essentials e existem sob a LGPL-3.0. Antes de acrescentar um,
# confira a licença do módulo em https://doc.qt.io/qt-6/qtmodules.html: alguns só existem sob a GPL.
QT_FILES = frozenset({
    "PySide6/pyside6.abi3.dll",
    "PySide6/QtCore.pyd", "PySide6/Qt6Core.dll",
    "PySide6/QtGui.pyd", "PySide6/Qt6Gui.dll",
    "PySide6/QtWidgets.pyd", "PySide6/Qt6Widgets.dll",
    "PySide6/QtPrintSupport.pyd", "PySide6/Qt6PrintSupport.dll",
    "PySide6/QtSvg.pyd", "PySide6/Qt6Svg.dll",
    "PySide6/plugins/platforms/qwindows.dll",
    "PySide6/plugins/platforms/qoffscreen.dll",  # abre sem janela, nas conferências do executável
    "PySide6/plugins/styles/qmodernwindowsstyle.dll",
    "PySide6/plugins/iconengines/qsvgicon.dll",
    "PySide6/plugins/imageformats/qico.dll",
    "PySide6/plugins/imageformats/qjpeg.dll",  # o Qt grava com ele as imagens dos relatórios em PDF
    "PySide6/plugins/imageformats/qsvg.dll",
    "PySide6/translations/qtbase_pt_BR.qm",
})

# Importações opcionais das bibliotecas, sem uso no programa: ferramentas de instalação e realce de código.
UNUSED_MODULES = ("_distutils_hack", "packaging", "pkg_resources", "pygments", "setuptools", "tomli", "wheel")

# Pacotes Python que podem ir dentro do .exe, com o nome do componente em THIRD_PARTY.txt.
PYTHON_PACKAGES = {
    "PySide6": "PySide6", "shiboken6": "shiboken6", "sqlalchemy": "SQLAlchemy", "alembic": "alembic",
    "openpyxl": "openpyxl", "et_xmlfile": "et_xmlfile", "defusedxml": "defusedxml", "rfc8785": "rfc8785",
    "mako": "Mako", "markupsafe": "MarkupSafe", "greenlet": "greenlet", "typing_extensions": "typing_extensions",
    "cryptography": "cryptography", "_cffi_backend": "cffi", "_pyi_rth_utils": "PyInstaller",
}

NOTICES = Path(__file__).resolve().parents[1] / "LICENSES" / "THIRD_PARTY.txt"
MICROSOFT = "Microsoft Visual C++ Runtime"
MICROSOFT_FILES = frozenset(
    folder + name for folder in ("", "pyside6/", "shiboken6/")
    for name in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll", "vcruntime140_1.dll")
)
# O primeiro padrão que serve decide. Um binário fora daqui interrompe o build.
BINARY_COMPONENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("pyside6/*", ("PySide6-Essentials", "Qt", "FreeType", "HarfBuzz", "libjpeg-turbo", "libpng", "PCRE2")),
    ("shiboken6/shiboken.pyd", ("shiboken6",)),
    ("shiboken6/shiboken6.abi3.dll", ("shiboken6",)),
    ("libcrypto-3.dll", ("OpenSSL",)),
    ("libssl-3.dll", ("OpenSSL",)),
    ("cryptography/hazmat/bindings/_rust.pyd", ("cryptography", "OpenSSL", "Rust crates")),
    ("_cffi_backend*.pyd", ("cffi", "libffi")),
    ("libffi-8.dll", ("libffi",)),
    ("sqlite3.dll", ("SQLite",)),
    ("_bz2.pyd", ("CPython", "bzip2")),
    ("_lzma.pyd", ("CPython", "liblzma")),
    ("_zstd.pyd", ("CPython", "Zstandard")),
    ("python3.dll", ("CPython",)),
    ("python3[0-9][0-9].dll", ("CPython", "zlib-ng")),
    ("greenlet/_greenlet.*.pyd", ("greenlet",)),
    ("markupsafe/_speedups.*.pyd", ("MarkupSafe",)),
    ("sqlalchemy/cyextension/*.pyd", ("SQLAlchemy",)),
)
# Sem estes o programa não abre ou não grava; os do Qt estão em QT_FILES.
ESSENTIAL_FILES = (
    "python3[0-9][0-9].dll", "base_library.zip", "sqlite3.dll", "_sqlite3.pyd", "libcrypto-3.dll",
    "cryptography/hazmat/bindings/_rust.pyd", "alembic.ini", "coopera/infrastructure/database/migrations/env.py",
    "license", "notice",
)
# O que não é programa: dados, textos e o código Python da biblioteca padrão.
DATA_FILES = (
    "alembic.ini", "base_library.zip", "license", "notice", "licenses/*.txt", "cryptography-*.dist-info/*",
    "markupsafe-*.dist-info/*", "coopera/presentation/assets/*", "coopera/infrastructure/database/migrations/*",
)
DATA_SUFFIXES = ("", ".apache", ".bsd", ".ico", ".ini", ".json", ".mako", ".py", ".svg", ".ttf", ".txt", ".zip")


def _normal(name: str | Path) -> str:
    return str(name).replace("\\", "/")


def belongs(name: str | Path) -> bool:
    """O arquivo pode entrar? Do Qt, só o que está na lista; o resto passa e é conferido por ``problems``."""
    path = _normal(name)
    return not path.lower().startswith("pyside6/") or path in QT_FILES or path.lower() in MICROSOFT_FILES


def missing_qt_files(names: Iterable[str]) -> list[str]:
    """Arquivos da lista que o PyInstaller não trouxe: sem eles o programa abriria com defeito, ou nem abriria."""
    return sorted(QT_FILES - {_normal(name) for name in names})


def unlisted_packages(modules: Iterable[str]) -> list[str]:
    """Pacotes Python de terceiros que iriam no .exe sem aviso de licença."""
    tops = {module.split(".")[0] for module in modules}
    return sorted(tops - set(sys.stdlib_module_names) - set(PYTHON_PACKAGES) - {"coopera"})


def components_of(name: str | Path) -> tuple[str, ...] | None:
    """Componentes de um binário; ``None`` se ninguém o reconhece."""
    path = _normal(name)
    if path.lower() in MICROSOFT_FILES:
        return (MICROSOFT,)
    for pattern, components in BINARY_COMPONENTS:
        if fnmatchcase(path.lower(), pattern):
            return components
    stem = path.split(".")[0]
    # Os módulos compilados da biblioteca padrão ficam na raiz do pacote.
    return ("CPython",) if path.endswith(".pyd") and stem in sys.stdlib_module_names else None


def _is_program(path: Path) -> bool:
    """Arquivo executável do Windows, pela extensão ou, com outro nome, pelo começo do conteúdo."""
    if path.suffix.lower() in (".dll", ".pyd", ".exe"):
        return True
    with path.open("rb") as stream:
        return stream.read(2) == b"MZ"


def problems(internal: Path, notices: Path = NOTICES) -> list[str]:
    """O que impede distribuir a pasta do programa, vista pela ``_internal`` dela.

    A lista é fechada: vale para o que sobra, o que falta e o que está sem aviso de licença, em toda a pasta.
    """
    files = {path.relative_to(internal).as_posix(): path for path in sorted(internal.rglob("*")) if path.is_file()}
    found = [f"{name}: falta este arquivo do Qt" for name in missing_qt_files(files)]
    found += [
        f"{item}: falta este arquivo, sem o qual o programa não funciona"
        for item in ESSENTIAL_FILES if not any(fnmatchcase(name.lower(), item) for name in files)
    ]
    found += [
        f"{path.name}: não faz parte do programa"
        for path in sorted(internal.parent.iterdir()) if path != internal and path.name != "Nexotiva.exe"
    ]
    shipped = internal / "LICENSES" / "THIRD_PARTY.txt"
    listed = shipped.read_text(encoding="utf-8") if shipped.is_file() else ""
    if listed != notices.read_text(encoding="utf-8"):
        found.append("LICENSES/THIRD_PARTY.txt: não é o que o gerador de avisos gravou no projeto; gere o pacote de novo")
    for name, path in files.items():
        if not belongs(name):
            found.append(f"{name}: não está na lista do que o programa usa do Qt")
        elif _is_program(path):
            components = components_of(name)
            if components is None:
                found.append(f"{name}: sem componente nem aviso de licença")
            else:
                found += [
                    f"{name}: falta o aviso de {component} em THIRD_PARTY.txt"
                    for component in components if f"\nComponent: {component}" not in listed
                ]
        elif name not in QT_FILES and not (
            path.suffix.lower() in DATA_SUFFIXES and any(fnmatchcase(name.lower(), item) for item in DATA_FILES)
        ):
            found.append(f"{name}: arquivo desconhecido")
    return found
