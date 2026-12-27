# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""X-11 da auditoria independente (27/12/2026): o que vai no pacote do Windows, e sob qual licença.

O pacote da 0.10.1 levava o teclado virtual do Qt, que só existe sob a GPL-3.0 ou licença comercial, e não citava
OpenSSL, Mesa nem PDFium.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
THIRD_PARTY = ROOT / "LICENSES" / "THIRD_PARTY.txt"
NOTICES = THIRD_PARTY.read_text(encoding="utf-8")


def _load(name: str, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.delitem(sys.modules, "package_contents", raising=False)
    spec = importlib.util.spec_from_file_location(f"x11_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def contents(monkeypatch):
    return _load("package_contents", monkeypatch)


@pytest.fixture
def package(contents, tmp_path):
    """Pasta ``_internal`` como a que o build monta, com arquivos de mentira."""
    internal = tmp_path / "Nexotiva" / "_internal"
    names = [
        *contents.QT_FILES, "python3.dll", "python314.dll", "_ssl.pyd", "libcrypto-3.dll", "sqlite3.dll", "_sqlite3.pyd", "VCRUNTIME140.dll",
        "PySide6/MSVCP140_1.dll", "shiboken6/Shiboken.pyd", "cryptography/hazmat/bindings/_rust.pyd", "base_library.zip",
        "_cffi_backend.cp314-win_amd64.pyd", "greenlet/_greenlet.cp314-win_amd64.pyd", "NOTICE", "LICENSE", "alembic.ini",
        "coopera/presentation/assets/icons/x.svg", "coopera/infrastructure/database/migrations/versions/001.py",
        "coopera/infrastructure/database/migrations/env.py",
        "cryptography-51.0.1.dist-info/licenses/LICENSE.APACHE",
    ]
    for name in names:
        (internal / name).parent.mkdir(parents=True, exist_ok=True)
        (internal / name).write_bytes(b"x")
    (internal / "LICENSES").mkdir()
    (internal / "LICENSES" / "THIRD_PARTY.txt").write_text(NOTICES, encoding="utf-8")
    (internal.parent / "Nexotiva.exe").write_bytes(b"MZ")
    return internal


# O que a 0.10.1 levava sem precisar.
LEFT_OUT = (
    "PySide6/Qt6VirtualKeyboard.dll", "PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll",
    "PySide6/Qt6Pdf.dll", "PySide6/plugins/imageformats/qpdf.dll", "PySide6/opengl32sw.dll", "PySide6/Qt6Qml.dll",
    "PySide6/Qt6QmlMeta.dll", "PySide6/Qt6QmlModels.dll", "PySide6/Qt6QmlWorkerScript.dll", "PySide6/Qt6Quick.dll",
    "PySide6/Qt6Network.dll", "PySide6/QtNetwork.pyd", "PySide6/Qt6OpenGL.dll", "PySide6/translations/qt_help_de.qm",
)


@pytest.mark.parametrize("name", LEFT_OUT)
def test_what_the_program_does_not_use_from_qt_stays_out(contents, package, name):
    assert not contents.belongs(name) and not contents.belongs(name.replace("/", "\\"))
    assert contents.problems(package) == []
    (package / name).parent.mkdir(parents=True, exist_ok=True)
    (package / name).write_bytes(b"x")
    assert [name in problem for problem in contents.problems(package)] == [True]


def test_every_qt_module_the_code_imports_is_in_the_list(contents):
    imported = set()
    for path in (ROOT / "src").rglob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("from PySide6."):
                imported.add(line.split()[1].removeprefix("PySide6."))
    assert imported and {f"PySide6/{module}.pyd" for module in imported} <= contents.QT_FILES


def test_the_translation_and_the_icons_the_screens_need_are_in_the_list(contents):
    from coopera.presentation import i18n

    assert "qtbase_pt_BR" in Path(i18n.__file__).read_text(encoding="utf-8")
    assert {"PySide6/translations/qtbase_pt_BR.qm", "PySide6/plugins/platforms/qwindows.dll",
            "PySide6/plugins/iconengines/qsvgicon.dll", "PySide6/plugins/imageformats/qsvg.dll",
            "PySide6/plugins/imageformats/qjpeg.dll"} <= contents.QT_FILES


# O juiz da correção fez o ZIP sair com cada um destes.
SMUGGLED = (
    "../Qt6VirtualKeyboard.dll", "../outro.exe", "../leia.txt", "cryptography/Qt6VirtualKeyboard.dll",
    "shiboken6/Qt6Pdf.dll", "PYSIDE6/QT6PDF.DLL", "pythoncom314.dll", "sqlalchemy/Qt6Quick.dll", "libx.so", "pacote.whl",
    "outro/VCRUNTIME140.dll", "coopera/presentation/assets/icons/Qt6Pdf.dll", "coopera/presentation/assets/x.bin",
    "coopera/dados.db", "leia.txt", "coopera/dados.json",
)


@pytest.mark.parametrize("name", SMUGGLED)
def test_nothing_unknown_goes_along_wherever_it_is(contents, package, name):
    path = (package / name).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    assert len(contents.problems(package)) == 1


def test_a_program_with_another_name_is_recognized(contents, package):
    (package / "coopera/presentation/assets/icons/x.svg").write_bytes(b"MZ\x90")
    assert contents.problems(package) == ["coopera/presentation/assets/icons/x.svg: sem componente nem aviso de licença"]


def test_a_missing_qt_file_is_refused(contents, package):
    (package / "PySide6" / "Qt6Svg.dll").unlink()
    (problem,) = contents.problems(package)
    assert problem.startswith("PySide6/Qt6Svg.dll")
    (package / "PySide6" / "Qt6Quick.dll").write_bytes(b"x")
    assert [found.split(":")[0] for found in contents.problems(package)] == [
        "PySide6/Qt6Svg.dll", "PySide6/Qt6Quick.dll",
    ]


@pytest.mark.parametrize("name", [
    "python314.dll", "sqlite3.dll", "_sqlite3.pyd", "cryptography/hazmat/bindings/_rust.pyd", "alembic.ini",
    "coopera/infrastructure/database/migrations/env.py", "NOTICE",
])
def test_a_package_that_would_not_open_is_refused(contents, package, name):
    (package / name).unlink()
    (problem,) = contents.problems(package)
    assert "falta este arquivo, sem o qual o programa não funciona" in problem


def test_an_unknown_binary_or_a_missing_notice_is_refused(contents, package):
    (package / "novidade.dll").write_bytes(b"x")
    assert contents.problems(package) == ["novidade.dll: sem componente nem aviso de licença"]
    (package / "novidade.dll").unlink()
    notices = package / "LICENSES" / "THIRD_PARTY.txt"
    notices.write_text(NOTICES.replace("\nComponent: OpenSSL", "\nComponente: OpenSSL"), encoding="utf-8")
    changed, *found = contents.problems(package)
    assert changed.startswith("LICENSES/THIRD_PARTY.txt: não é o que o gerador")
    assert len(found) == 2 and all("falta o aviso de OpenSSL" in problem for problem in found)
    notices.write_text(NOTICES.replace("OpenSSL Project Authors", ""), encoding="utf-8")  # só os títulos não bastam
    assert contents.problems(package) == [changed]
    notices.unlink()
    assert contents.problems(package)


def test_every_component_has_its_notice(contents):
    named = {component for _pattern, components in contents.BINARY_COMPONENTS for component in components}
    named |= set(contents.PYTHON_PACKAGES.values()) | {"CPython"}
    assert [component for component in sorted(named) if f"\nComponent: {component}" not in NOTICES] == []


def test_the_notices_carry_the_texts_and_drop_what_is_not_shipped():
    for path in (ROOT / "LICENSES" / "components").glob("*.txt"):
        assert path.read_text(encoding="utf-8").strip() in NOTICES, path.name
    for text in ("OpenSSL Project Authors", "Julian R Seward", "Facebook, Inc.", "MIT-Modern-Variant", "openssl-sys",
                 "PCRE2-exception", "UNICODE LICENSE V3", "LLVM Exceptions", "Cole Bemis", "D3D12 Memory Allocator"):
        assert text in NOTICES, text
    summary = NOTICES[: NOTICES.index("FULL LICENSE TEXTS")]
    assert "PySide6-Addons" not in summary and "Qt Virtual Keyboard, are not included" in summary
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "OpenSSL" in notice and "LICENSES/THIRD_PARTY.txt" in notice
    # O que é parcial está dito como parcial, nos dois arquivos.
    assert "without reproducing it" in notice and "every component are in" not in notice
    assert "it does not reproduce every copyright notice" in NOTICES


def test_a_python_package_without_notice_is_named(contents):
    assert contents.unlisted_packages(["json.decoder", "coopera.main", "sqlalchemy.orm", "PySide6.QtCore"]) == []
    assert contents.unlisted_packages(["requests.api", "json", "abc", "numpy"]) == ["numpy", "requests"]




def _run_spec(monkeypatch, *, binaries=(), datas=(), pure=()) -> dict:
    build_exe = _load("build_exe", monkeypatch)
    import importlib.metadata
    import shutil

    pins = {n.lower(): v for n, v in build_exe._PIN.findall((ROOT / "requirements.lock").read_text(encoding="utf-8"))}
    monkeypatch.setattr(importlib.metadata, "version", lambda name: pins[name.lower()])
    monkeypatch.setattr(shutil, "rmtree", lambda *_a, **_k: None)
    calls: dict = {}

    def factory(kind):
        def make(*args, **kwargs):
            calls[kind] = (args, kwargs)
            return type(kind, (), {"pure": list(pure), "scripts": [], "binaries": list(binaries), "datas": list(datas)})()
        return make

    namespace = {"SPECPATH": str(ROOT), **{kind: factory(kind) for kind in ("Analysis", "PYZ", "EXE", "COLLECT")}}
    exec(compile((ROOT / "COOPERA.spec").read_text(encoding="utf-8"), "COOPERA.spec", "exec"), namespace)  # noqa: S102
    return calls


def test_the_recipe_filters_what_pyinstaller_collected(monkeypatch):
    kept = ("PySide6\\Qt6Core.dll", "C:/x", "BINARY")
    calls = _run_spec(
        monkeypatch, binaries=[kept, ("PySide6\\Qt6VirtualKeyboard.dll", "C:/x", "BINARY")],
        datas=[("PySide6\\translations\\qt_ar.qm", "C:/x", "DATA"), ("alembic.ini", "C:/x", "DATA")],
        pure=[("alembic.op", "C:/x", "PYMODULE")],
    )
    _exe, binaries, datas = calls["COLLECT"][0]
    assert binaries == [kept] and [entry[0] for entry in datas] == ["alembic.ini"]
    assert {"setuptools", "pygments", "wheel"} <= set(calls["Analysis"][1]["excludes"])


def test_the_recipe_refuses_a_python_package_without_notice(monkeypatch):
    with pytest.raises(SystemExit, match="numpy"):
        _run_spec(monkeypatch, pure=[("numpy.core", "C:/x", "PYMODULE")])


def test_the_zip_is_not_made_with_a_forbidden_file(monkeypatch, package, tmp_path):
    release = _load("package_release", monkeypatch)
    for name in ("LICENSES/LGPL-3.0.txt", "LICENSES/GPL-3.0.txt", "LICENSES/OFL-1.1-Montserrat.txt"):
        (package / name).write_text("x", encoding="utf-8")
    (package / "PySide6" / "Qt6VirtualKeyboard.dll").write_bytes(b"x")
    with pytest.raises(ValueError, match="Qt6VirtualKeyboard"):
        release.package_release(package.parent, tmp_path / "saida")
    (package / "PySide6" / "plugins" / "platforms" / "qwindows.dll").rename(tmp_path / "qwindows.dll")
    with pytest.raises(ValueError, match=r"qwindows\.dll: falta"):
        release.package_release(package.parent, tmp_path / "saida")
    (tmp_path / "qwindows.dll").rename(package / "PySide6" / "plugins" / "platforms" / "qwindows.dll")
    assert not (tmp_path / "saida").exists()
    (package / "PySide6" / "Qt6VirtualKeyboard.dll").unlink()
    release.package_release(package.parent, tmp_path / "saida")
    assert (tmp_path / "saida" / "Nexotiva-Windows.zip").is_file()


def test_the_rust_inventory_needs_a_licence_for_every_crate(monkeypatch, tmp_path):
    generator = _load("generate_third_party_licenses", monkeypatch)
    inventory = tmp_path / "cryptography-rust.cyclonedx.json"
    crate = {"name": "pem", "version": "3.0", "author": "Autor", "licenses": [{"expression": "MIT"}]}

    class Dist:
        files = (Path(inventory.name),)

        def locate_file(self, name):
            return tmp_path / name

    monkeypatch.setattr(generator.im, "distribution", lambda _name: Dist())
    inventory.write_text(json.dumps({"components": [crate]}), encoding="utf-8")
    assert generator._rust_crates() == "  - pem 3.0 | MIT | Autor"
    inventory.write_text(json.dumps({"components": [{**crate, "licenses": []}]}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pem"):
        generator._rust_crates()
    Dist.files = ()
    with pytest.raises(RuntimeError, match="inventário"):
        generator._rust_crates()


@pytest.mark.parametrize(("found", "code"), [([], None), (["PySide6/Qt6Pdf.dll: não está na lista"], 1)])
def test_the_build_fails_when_the_folder_has_a_problem(monkeypatch, capsys, found, code):
    build_exe = _load("build_exe", monkeypatch)
    monkeypatch.setattr(build_exe, "locked_environment_problems", lambda _lock: [])
    monkeypatch.setattr(build_exe, "generate_third_party_licenses", lambda *_a, **_k: THIRD_PARTY)  # não regrava o arquivo
    monkeypatch.setattr(build_exe.subprocess, "run", lambda *_a, **_k: type("R", (), {"returncode": 0})())
    checked = []
    monkeypatch.setattr(build_exe.package_contents, "problems", lambda internal: checked.append(internal) or found)
    try:
        build_exe.build()
        result = None
    except SystemExit as stop:
        result = stop.code
    assert result == code and checked == [ROOT / "dist" / "Nexotiva" / "_internal"]
    assert all(problem in capsys.readouterr().out for problem in found)
