# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Catálogo sintético de produtos usado só por testes e pelo script de demonstração (A10, Inc 124).

Saiu de ``ProductRepository.ensure_default_products`` para que o aplicativo não tenha como
injetar produtos de uma cooperativa específica num banco novo.
"""

from __future__ import annotations

from coopera.domain.entities import Product
from coopera.infrastructure.database.models import ProductModel
from coopera.infrastructure.repositories.product_repo import ProductRepository

SYNTHETIC_PRODUCTS = (
    ("PRD-001", "Açaí (Fruto in natura)", "Fruticultura / Extrativismo", "lata", "Lata de 14 kg padrão regional amazônico."),
    ("PRD-002", "Castanha-do-Brasil (com casca)", "Produtos Não Madeireiros", "kg", "Castanha coletada em castanhais nativos."),
    ("PRD-003", "Cacau (Amêndoa seca fermentada)", "Sistemas Agroflorestais", "kg", "Cacau de várzea e terra firme fermentado."),
    ("PRD-004", "Cupuaçu (Polpa congelada)", "Agroindústria / Fruticultura", "kg", "Polpa pasteurizada e congelada."),
    ("PRD-005", "Andiroba (Semente in natura)", "Óleos e Resinas", "kg", "Para extração de óleo medicinal."),
    ("PRD-006", "Mel de Abelha Nativa (Sem ferrão)", "Meliponicultura", "litro", "Mel de tiúba, uruçu ou jandaíra."),
    ("PRD-007", "Mudas Agroflorestais Nativas", "Viveiro / Restauração", "muda", "Mudas diversas para implantação de SAFs."),
)


def seed_synthetic_products(repo: ProductRepository) -> None:
    """Cria os produtos sintéticos se o catálogo estiver vazio (mesmo comportamento da semente antiga)."""
    from sqlalchemy import func, select

    if repo.session.execute(select(func.count(ProductModel.id))).scalar_one() > 0:
        return
    for code, name, category, unit, notes in SYNTHETIC_PRODUCTS:
        repo.session.add(repo._to_model(
            Product(code=code, name=name, category=category, default_unit=unit, notes=notes)
        ))
    repo.session.commit()
