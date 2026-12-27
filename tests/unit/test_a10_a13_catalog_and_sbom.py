# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A10 e A13 (Inc 124).

A10: a semente de produtos de exemplo (Açaí, Castanha...) não fica mais em ``src/``; o aplicativo
não tem como injetá-la num banco novo. Os testes usam ``tests/synthetic_products.py``.
A13: o SBOM do pacote declara, dentro do próprio arquivo, que descreve o ambiente de build.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from coopera.infrastructure.repositories.product_repo import ProductRepository

ROOT = Path(__file__).resolve().parents[2]


def test_product_repository_has_no_default_catalog_seed():
    assert not hasattr(ProductRepository, "ensure_default_products")
    hits = [
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "src").rglob("*.py")
        if "Açaí (Fruto in natura)" in p.read_text(encoding="utf-8")
    ]
    assert hits == []


def _package_release():
    spec = importlib.util.spec_from_file_location("package_release", ROOT / "scripts" / "package_release.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))  # os scripts importam uns aos outros pela própria pasta
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    return module


def test_sbom_declares_build_environment_scope():
    bom = _package_release().build_environment_bom("0" * 64)
    props = {p["name"]: p["value"] for p in bom["metadata"]["properties"]}
    assert props["nexotiva:bom:scope"] == "build-environment"
    assert "não" in props["nexotiva:bom:scope-note"] and "executável" in props["nexotiva:bom:scope-note"]
    assert "ambiente de build" in bom["metadata"]["component"]["description"]
