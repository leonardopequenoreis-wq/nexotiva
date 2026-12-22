# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para validação de independência arquitetural e ausência de ciclos de importação."""

import subprocess
import sys


def test_import_application_then_repositories_clean_process():
    """Importar application e depois repositories em processo limpo não deve falhar."""
    cmd = [
        sys.executable,
        "-c",
        "import sys; sys.path.insert(0, 'src'); import coopera.application; import coopera.infrastructure.repositories",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"Falha ao importar application -> repositories: {result.stderr}"


def test_import_repositories_then_application_clean_process():
    """Importar repositories e depois application em processo limpo não deve gerar ImportError circular."""
    cmd = [
        sys.executable,
        "-c",
        "import sys; sys.path.insert(0, 'src'); import coopera.infrastructure.repositories; import coopera.application",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"Falha ao importar repositories -> application: {result.stderr}"


def test_direct_import_all_repositories():
    """Todos os repositórios exportados devem poder ser importados sem efeitos colaterais."""
    import coopera.infrastructure.repositories as repos

    expected_repos = [
        "AuditRepository",
        "BaseRepository",
        "BuyerRepository",
        "CooperativeRepository",
        "ProductionCostRepository",
        "FinanceRepository",
        "InventoryRepository",
        "MemberRepository",
        "ProductRepository",
        "ProductionRepository",
        "SaleRepository",
    ]
    for repo_name in expected_repos:
        assert hasattr(repos, repo_name), f"Repositório {repo_name} não encontrado em repositories.__all__"
