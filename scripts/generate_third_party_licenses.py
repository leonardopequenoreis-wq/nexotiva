# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Gera o inventário completo de licenças de terceiros a partir do ambiente Python de build.

Lê as versões exatas e os textos integrais de licença/copyright diretamente dos
metadados instalados (`importlib.metadata` + `LICENSE.txt` do CPython) no
interpretador `sys.executable` usado pelo empacotamento Windows (`--onedir`).

As bibliotecas nativas embutidas (OpenSSL, SQLite, FreeType...) não têm metadados Python: os textos
oficiais delas ficam em ``LICENSES/components/`` e as versões vêm do próprio interpretador (X-11, 27/12/2026).
O que pode ir no pacote, e sob qual componente, está em ``scripts/package_contents.py``.
"""

from __future__ import annotations

import importlib.metadata as im
import json
import sqlite3
import ssl
import sys
import zlib
from pathlib import Path

RUNTIME_PACKAGES: tuple[str, ...] = (
    "PySide6",
    "PySide6-Essentials",
    "shiboken6",
    "SQLAlchemy",
    "alembic",
    "openpyxl",
    "et_xmlfile",
    "rfc8785",
    "Mako",
    "MarkupSafe",
    "greenlet",
    "typing_extensions",
    # S02 (Inc 159): criptografia dos pacotes de intercâmbio e suas dependências de runtime.
    "cryptography",
    "cffi",
    "pycparser",
    # Lido pelo openpyxl quando está instalado, para recusar XML malicioso.
    "defusedxml",
    # O carregador do .exe e os ganchos de abertura são do PyInstaller.
    "PyInstaller",
)

QT_LGPL_PACKAGES = frozenset({"PySide6", "PySide6-Essentials", "shiboken6"})

LICENSE_EXPRESSION_OVERRIDES: dict[str, str] = {
    "PySide6": "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
    "PySide6-Essentials": "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
    "shiboken6": "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
    "rfc8785": "Apache-2.0",
    "cryptography": "Apache-2.0 OR BSD-3-Clause",
    "defusedxml": "PSF-2.0",
    "PyInstaller": "GPL-2.0-or-later WITH Bootloader-exception",
}

QT_SOURCE_OFFER_URL = "https://download.qt.io/official_releases/QtForPython/pyside6/"
QT_LIBRARIES_SOURCE_URL = "https://download.qt.io/official_releases/qt/"
# O que o Qt declara embutir em Core e Gui no Windows, além do que tem seção própria:
# https://doc.qt.io/qt-6/licenses-used-in-qt.html (lida em 27/12/2026). (nome, licença, página de atribuição)
QT_OTHER_ATTRIBUTIONS = (
    ("Adobe Glyph List For New Fonts", "BSD-3-Clause", "qtgui-attribution-aglfn.html"),
    ("Anti-aliasing rasterizer from FreeType 2", "FTL", "qtgui-attribution-grayraster.html"),
    ("Apache Tika MimeType Definitions", "Apache-2.0", "qtcore-attribution-tika-mimetypes.html"),
    ("BLAKE2 (reference implementation)", "CC0-1.0 OR Apache-2.0", "qtcore-attribution-blake2.html"),
    ("D3D12 Memory Allocator, Copyright (c) Advanced Micro Devices, Inc.", "MIT",
     "qtgui-attribution-d3d12memoryallocator.html"),
    ("Easing Equations by Robert Penner", "BSD-3-Clause", "qtcore-attribution-easing.html"),
    ("Emoji Segmenter", "Apache-2.0", "qtgui-attribution-emoji-segmenter.html"),
    ("FreeType 2: BDF support", "MIT", "qtgui-attribution-freetype-bdf.html"),
    ("FreeType 2: PCF support", "MIT AND MIT-open-group", "qtgui-attribution-freetype-pcf.html"),
    ("MD4, MD5 and SHA-1", "Public domain", "qtcore-attribution-md4.html"),
    ("Mipmap generator for D3D12", "MIT", "qtgui-attribution-rhi-miniengine-d3d12-mipmap.html"),
    ("OpenGL Headers and OpenGL ES 2 Headers", "MIT", "qtgui-attribution-opengl-headers.html"),
    ("Pixman", "MIT", "qtgui-attribution-pixman.html"),
    ("SHA-3 Keccak", "CC0-1.0", "qtcore-attribution-sha3-keccak.html"),
    ("SHA-3 brg_endian", "BSD-2-Clause", "qtcore-attribution-sha3-endian.html"),
    ("SHA-384 and SHA-512", "BSD-3-Clause", "qtcore-attribution-rfc6234.html"),
    ("SipHash", "CC0-1.0", "qtcore-attribution-siphash.html"),
    ("Smooth Scaling Algorithm", "BSD-2-Clause AND Imlib2", "qtgui-attribution-smooth-scaling-algorithm.html"),
    ("sRGB color profile ICC file", "International Color Consortium License",
     "qtgui-attribution-icc-srgb-color-profile.html"),
    ("TinyCBOR", "MIT", "qtcore-attribution-tinycbor.html"),
    ("tl::expected", "CC0-1.0", "qtcore-attribution-tlexpected.html"),
    ("Unicode Character Database", "Unicode License Agreement - Data Files and Software (2016)",
     "qtcore-attribution-unicode-character-database.html"),
    ("Unicode CLDR", "Unicode-3.0", "qtcore-attribution-unicode-cldr.html"),
    ("Vulkan API Registry", "Apache-2.0 OR MIT", "qtgui-attribution-vulkan-xml-spec.html"),
    ("Vulkan Memory Allocator, Copyright (c) Advanced Micro Devices, Inc.", "MIT",
     "qtgui-attribution-vulkanmemoryallocator.html"),
    ("WebGradients", "MIT", "qtgui-attribution-webgradients.html"),
    ("Wintab API", "LCS-Telegraphics", "qtgui-attribution-wintab.html"),
)
COMPONENT_TEXTS = Path(__file__).resolve().parent.parent / "LICENSES" / "components"


def _read_dist_license_texts(dist: im.Distribution) -> list[tuple[str, str]]:
    """Extrai textos integrais de licença/aviso dos arquivos .dist-info da distribuição."""
    results: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    for rel_file in dist.files or []:
        name_upper = rel_file.name.upper()
        if not any(token in name_upper for token in ("LICEN", "COPYING", "NOTICE")):
            continue
        # Ignora termos estritamente comerciais em pacotes dual-licensed usados sob LGPLv3/GPLv3
        if "COMMERCIAL" in name_upper:
            continue
        rel_str = str(rel_file).replace("\\", "/")
        if rel_str in seen_names:
            continue
        seen_names.add(rel_str)
        try:
            abs_path = Path(dist.locate_file(rel_file))
            if abs_path.is_file():
                text = abs_path.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    results.append((rel_file.name, text))
        except OSError:
            continue
    return results


def _resolve_license_label(pkg_name: str, dist: im.Distribution) -> str:
    if pkg_name in LICENSE_EXPRESSION_OVERRIDES:
        return LICENSE_EXPRESSION_OVERRIDES[pkg_name]
    meta = dist.metadata
    expr = (meta.get("License-Expression") or "").strip()
    if expr:
        return expr
    lic = (meta.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) <= 120:
        return lic
    classifiers = [c for c in meta.get_all("Classifier", []) if c.startswith("License ::")]
    if classifiers:
        return "; ".join(c.split("::")[-1].strip() for c in classifiers)
    return "See license text below"


def _resolve_homepage(dist: im.Distribution) -> str:
    meta = dist.metadata
    home = (meta.get("Home-page") or "").strip()
    if home:
        return home
    for entry in meta.get_all("Project-URL", []):
        if "," in entry:
            _, url = entry.split(",", 1)
            if url.strip().startswith(("http://", "https://")):
                return url.strip()
    return "N/A"


def _section(component: str, license_label: str, homepage: str, body: str) -> str:
    rule = "-" * 80
    return f"{rule}\nComponent: {component}\nLicense:   {license_label}\nHomepage:  {homepage}\n{rule}\n{body.strip()}\n"


def _component_text(name: str) -> str:
    text = (COMPONENT_TEXTS / name).read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError(f"Texto de licença vazio: {COMPONENT_TEXTS / name}")
    return text


def _rust_crates() -> str:
    """Bibliotecas Rust compiladas dentro da ``cryptography``, pelo inventário que a própria roda traz."""
    dist = im.distribution("cryptography")
    inventory = next((f for f in dist.files or [] if f.name == "cryptography-rust.cyclonedx.json"), None)
    if inventory is None:
        raise RuntimeError("A cryptography instalada não traz o inventário das bibliotecas Rust (sboms/).")
    crates = json.loads(Path(dist.locate_file(inventory)).read_text(encoding="utf-8"))["components"]
    lines = []
    for crate in sorted(crates, key=lambda item: (item["name"], item["version"])):
        terms = " AND ".join(
            entry.get("expression") or entry.get("license", {}).get("id") or entry.get("license", {}).get("name", "")
            for entry in crate.get("licenses", [])
        )
        if not terms:
            raise RuntimeError(f"Biblioteca Rust sem licença no inventário: {crate['name']}")
        lines.append(f"  - {crate['name']} {crate['version']} | {terms} | {crate.get('author') or 'crate contributors'}")
    return "\n".join(lines)


def _native_sections() -> list[tuple[str, str, str]]:
    """``(componente, licença, seção)`` das bibliotecas nativas que vão dentro dos arquivos do pacote."""
    from _zstd import zstd_version
    from cryptography.hazmat.backends.openssl.backend import backend

    qt = im.version("PySide6")
    in_cryptography = backend.openssl_version_text().split()[1]
    in_python = ssl.OPENSSL_VERSION.split()[1]
    items = [
        ("Software incorporated in CPython", "various (texts below)", "https://docs.python.org/3/license.html",
         _component_text("cpython-incorporated-software.txt")),
        (f"OpenSSL {in_python} (CPython) and {in_cryptography} (cryptography)", "Apache-2.0", "https://www.openssl.org/",
         ("Copyright (c) The OpenSSL Project Authors. All rights reserved.\n"
         "Copyright (c) 1995-1998 Eric A. Young, Tim J. Hudson. All rights reserved.\n\n"
         "Files: libcrypto-3.dll and libssl-3.dll; the cryptography extension module has its own copy, linked statically.\n"
         + _component_text("openssl.txt"))),
        ("Rust crates compiled into cryptography", "see each entry", "https://crates.io/",
         ("Inventory shipped by the cryptography project with its Windows wheel. Some entries are used only to compile it.\n"
         "Where a choice is offered, Nexotiva uses the crate under the Apache License 2.0, reproduced in full in the\n"
         "OpenSSL section above. The MIT and BSD-3-Clause terms are reproduced in full in the alembic and cryptography\n"
         "sections above and apply with the authors named below as copyright holders. The Unicode-3.0 license and the\n"
         "LLVM exception are reproduced after the list.\n\n" + _rust_crates()
         + "\n\n" + _component_text("unicode-3.0.txt") + "\n\n" + _component_text("llvm-exception.txt"))),
        ("libffi", "MIT", "https://sourceware.org/libffi/",
         ("Files: libffi-8.dll and the cffi extension module. The full text is under 'libffi' in the section\n"
         "'Software incorporated in CPython' above.")),
        (f"SQLite {sqlite3.sqlite_version}", "Public domain", "https://www.sqlite.org/", _component_text("sqlite.txt")),
        ("bzip2", "bzip2-1.0.6", "https://sourceware.org/bzip2/", _component_text("bzip2.txt")),
        ("liblzma (XZ Utils)", "0BSD", "https://tukaani.org/xz/", _component_text("xz.txt")),
        (f"Zstandard {'.'.join(map(str, zstd_version)) if isinstance(zstd_version, tuple) else zstd_version}",
         "BSD-3-Clause", "https://facebook.github.io/zstd/", _component_text("zstd.txt")),
        (f"zlib-ng {getattr(zlib, 'ZLIBNG_VERSION', '') or zlib.ZLIB_RUNTIME_VERSION}", "Zlib",
         "https://github.com/zlib-ng/zlib-ng", _component_text("zlib-ng.txt")),
        ("Microsoft Visual C++ Runtime", "Microsoft Software License Terms (Distributable Code)",
         "https://visualstudio.microsoft.com/license-terms/",
         ("Files: MSVCP140*.dll and VCRUNTIME140*.dll, redistributed unmodified as they come with CPython and PySide6.\n"
         "The terms are those published by Microsoft at the address above; they are not reproduced here.\n"
         "Copyright (c) Microsoft Corporation. All rights reserved.")),
        ("Feather icons", "MIT", "https://feathericons.com/",
         ("Files: the alert, check and close icons in coopera/presentation/assets/icons follow Feather drawings.\n\n"
         + _component_text("feather.txt"))),
        (f"PCRE2 (inside Qt {qt})", "BSD-3-Clause WITH PCRE2-exception", "https://www.pcre.org/", _component_text("pcre2.txt")),
        (f"FreeType (inside Qt {qt})", "FTL", "https://www.freetype.org/", _component_text("freetype.txt")),
        (f"HarfBuzz (inside Qt {qt})", "MIT-Modern-Variant (Old MIT)", "https://harfbuzz.github.io/",
         _component_text("harfbuzz.txt")),
        (f"libjpeg-turbo (inside Qt {qt})", "IJG AND BSD-3-Clause", "https://libjpeg-turbo.org/",
         _component_text("libjpeg-turbo.txt")),
        (f"libpng (inside Qt {qt})", "libpng-2.0", "http://www.libpng.org/pub/png/libpng.html", _component_text("libpng.txt")),
    ]
    return [(name, terms, _section(name, terms, home, body)) for name, terms, home, body in items]


def generate_third_party_licenses(output_path: Path) -> Path:
    """Gera LICENSES/THIRD_PARTY.txt sincronizado com o ambiente `sys.executable`."""
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    lines: list[str] = [
        "================================================================================",
        "NEXOTIVA (anteriormente denominado COOPERA) — THIRD-PARTY SOFTWARE LICENSES",
        "================================================================================",
        "",
        "This file is automatically generated from the exact Python build environment",
        "used to package the Nexotiva Windows (--onedir) distribution.",
        "",
        "Nexotiva itself is licensed under the Apache License, Version 2.0 (see LICENSE",
        "and NOTICE in the root of this distribution).",
        "",
        "Qt / PySide6 LGPLv3 / GPLv3 Redistribution & Relinking Notice:",
        "  Nexotiva is packaged in PyInstaller --onedir mode so Qt/PySide6 shared",
        "  libraries (.dll / .pyd) remain dynamically linked and replaceable by the user",
        "  with compatible versions in accordance with the GNU LGPL v3.0.",
        "  Full license texts are shipped alongside this file in:",
        "    - LICENSES/LGPL-3.0.txt",
        "    - LICENSES/GPL-3.0.txt",
        f"  Corresponding Qt for Python source code: {QT_SOURCE_OFFER_URL}",
        f"  Corresponding Qt libraries source code:  {QT_LIBRARIES_SOURCE_URL}",
        "  Only modules available under the LGPL v3.0 are shipped (Core, Gui, Widgets, PrintSupport, Svg and",
        "  their plugins). Modules offered only under the GPL, such as Qt Virtual Keyboard, are not included.",
        "",
        "================================================================================",
        "COMPONENT SUMMARY",
        "================================================================================",
        f"  - CPython {py_ver} | PSF-2.0",
    ]

    package_sections: list[str] = []

    # 1. CPython full license text (fail-closed)
    cpython_license_file = Path(sys.base_prefix) / "LICENSE.txt"
    if not cpython_license_file.is_file():
        raise RuntimeError(
            f"Texto obrigatório de licença PSF-2.0 do CPython não encontrado em '{cpython_license_file}'."
        )
    cpython_license_text = cpython_license_file.read_text(encoding="utf-8", errors="replace").strip()
    if not cpython_license_text:
        raise RuntimeError(
            f"Arquivo de licença PSF-2.0 do CPython está vazio em '{cpython_license_file}'."
        )

    package_sections.append(
        "\n".join(
            [
                "--------------------------------------------------------------------------------",
                f"Component: CPython {py_ver}",
                "License:   PSF-2.0 (Python Software Foundation License Version 2)",
                "Homepage:  https://www.python.org/",
                "--------------------------------------------------------------------------------",
                cpython_license_text,
                "",
            ]
        )
    )

    # 2. Installed runtime packages
    for pkg in RUNTIME_PACKAGES:
        try:
            dist = im.distribution(pkg)
        except im.PackageNotFoundError as exc:
            raise RuntimeError(
                f"Dependência obrigatória de runtime ausente no ambiente de build: {pkg}"
            ) from exc

        ver = dist.version
        lic_label = _resolve_license_label(pkg, dist)
        homepage = _resolve_homepage(dist)
        lines.append(f"  - {pkg} {ver} | {lic_label}")

        section_lines = [
            "--------------------------------------------------------------------------------",
            f"Component: {pkg} {ver}",
            f"License:   {lic_label}",
            f"Homepage:  {homepage}",
            "--------------------------------------------------------------------------------",
        ]

        if pkg in QT_LGPL_PACKAGES:
            section_lines.extend(
                [
                    f"{pkg} {ver} is used and redistributed under the GNU Lesser General Public",
                    "License version 3 (LGPL-3.0-only) / GNU General Public License version 3",
                    "(GPL-3.0-only). Copyright (C) The Qt Company Ltd. and contributors.",
                    "",
                    "Full license texts are bundled verbatim in:",
                    "  - LICENSES/LGPL-3.0.txt",
                    "  - LICENSES/GPL-3.0.txt",
                    f"Corresponding source code: {QT_SOURCE_OFFER_URL}",
                    "",
                    "Dynamic relinking: in the Nexotiva --onedir distribution, the PySide6/Qt",
                    "shared libraries are distributed as separate dynamic files so users can",
                    "replace them with ABI-compatible builds.",
                    "See the consolidated 'Qt 6 Bundled Third-Party Components' section below for",
                    "third-party license texts embedded in Qt shared libraries.",
                ]
            )
        else:
            lic_texts = _read_dist_license_texts(dist)
            if not lic_texts:
                raise RuntimeError(
                    f"Texto de licença não encontrado nos metadados instalados do pacote '{pkg}=={ver}'."
                )
            for fname, text in lic_texts:
                section_lines.append(f"[{fname}]")
                section_lines.append(text)
                section_lines.append("")

        package_sections.append("\n".join(section_lines).rstrip() + "\n")

    # 3. Consolidated Qt 6 bundled third-party component attributions (emitted once)
    qt_version = im.version("PySide6")
    package_sections.append(
        "\n".join(
            [
                "--------------------------------------------------------------------------------",
                f"Component: Qt {qt_version} Bundled Third-Party Components (QtCore/QtGui/QtWidgets/ImageFormats)",
                "Reference: https://doc.qt.io/qt-6/licenses-used-in-qt.html",
                "SBOM:      https://doc.qt.io/qt-6.11/sbom.html",
                "--------------------------------------------------------------------------------",
                f"The Qt {qt_version} shared libraries redistributed in Nexotiva (--onedir) bundle",
                "third-party open-source components with the following required notices:",
                "",
                "[FreeType — FreeType License (FTL)]",
                "Portions of this software are copyright (C) The FreeType Project (www.freetype.org).",
                "All rights reserved.",
                "",
                "[Independent JPEG Group / libjpeg-turbo — IJG & BSD-3-Clause]",
                "This software is based in part on the work of the Independent JPEG Group.",
                "Portions copyright (C) The libjpeg-turbo Project (BSD-3-Clause; full BSD-3-Clause",
                "terms reproduced verbatim in the MarkupSafe section above).",
                "",
                "[zlib — zlib License]",
                "Copyright (C) Jean-loup Gailly and Mark Adler.",
                "Distributed under the zlib License (see https://zlib.net/zlib_license.html and",
                "the official Qt 6 third-party attribution table referenced above).",
                "",
                "[libpng — libpng License]",
                "Copyright (C) The PNG Reference Library Authors.",
                "Distributed under the libpng License (see http://www.libpng.org/pub/png/src/libpng-LICENSE.txt",
                "and the official Qt 6 third-party attribution table referenced above).",
                "",
                "[HarfBuzz — Old MIT License]",
                "Full text in the HarfBuzz section below, as are those of FreeType, libpng and libjpeg-turbo.",
                "",
                "[MD4C — MIT License]",
                "MD4C: Copyright (C) Martin Mitáš.",
                "Full verbatim MIT License text (including disclaimer) is reproduced in the",
                "SQLAlchemy, alembic, openpyxl and Mako sections above.",
                "",
                "[PCRE2 — BSD-3-Clause License with Binary Library-Like Package Exemption]",
                "Written by: Philip Hazel (University of Cambridge), with contributions by",
                "Zoltán Herczeg (SLJIT JIT compiler) and other PCRE2 contributors.",
                "Copyright (C) University of Cambridge; Copyright (C) Zoltán Herczeg.",
                "Distributed under the BSD-3-Clause License including PCRE2's 'EXEMPTION FOR",
                "BINARY LIBRARY-LIKE PACKAGES' clause. Full text in the PCRE2 section below.",
                "Notice in the Qt documentation: https://doc.qt.io/qt-6.11/qtcore-attribution-pcre2.html",
                "",
                "[Double-Conversion — BSD-3-Clause License]",
                "Copyright (C) Google Inc.",
                "Full verbatim BSD-3-Clause License text (including disclaimer) is reproduced",
                "in the MarkupSafe section above.",
                "",
                "[Other code that Qt declares as incorporated in Qt Core and Qt Gui]",
                "The list below comes from the Qt documentation. For these smaller pieces this file gives the name,",
                "the license and the address of the official notice; it does not reproduce every copyright notice and",
                "license text. The page also lists code used only on other systems, which is left out here.",
                *(f"  - {name} | {terms} | https://doc.qt.io/qt-6/{page}" for name, terms, page in QT_OTHER_ATTRIBUTIONS),
                "",
            ]
        )
    )

    # 4. Bibliotecas nativas embutidas (X-11, 27/12/2026)
    for name, terms, section in _native_sections():
        lines.append(f"  - {name} | {terms}")
        package_sections.append(section)

    lines.extend(
        [
            "",
            "================================================================================",
            "FULL LICENSE TEXTS AND COPYRIGHT NOTICES",
            "================================================================================",
            "",
        ]
    )
    lines.extend(package_sections)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")
    return output_path


def main() -> None:
    root_dir = Path(__file__).resolve().parent.parent
    out = generate_third_party_licenses(root_dir / "LICENSES" / "THIRD_PARTY.txt")
    print(f"Inventário de licenças gerado com sucesso: {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
