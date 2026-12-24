# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ligações entre os registros de um retrato que entra de uma vez só (S-02, 24/12/2026).

O pacote de adesão traz todos os registros da Sede, mas não na ordem em que um depende do outro: a
correção de uma entrega pode vir antes da entrega corrigida. Com a conferência registro a registro, a
estação nova recebia um erro técnico e não conseguia entrar. Aqui a conferência das ligações espera o
retrato inteiro.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from coopera.application.sync.activation_service import SYNCABLE_ENTITY_MODELS
from coopera.domain.exceptions import ValidationError

TABLE_LABELS = {
    "members": "cooperados", "products": "produtos", "production_records": "colheitas",
    "production_origins": "origens", "receivings": "recebimentos", "buyers": "compradores", "sales": "vendas",
    "sale_items": "itens de venda", "sale_payments": "baixas", "sale_payment_reversals": "estornos de baixas",
    "sale_payment_reviews": "conferências de baixas", "production_costs": "custos de produção",
    "financial_categories": "categorias financeiras", "financial_transactions": "lançamentos financeiros",
    "inventory_movements": "movimentações de estoque",
}


def check_links_at_the_end(session: Session) -> None:
    """Adia a conferência das chaves estrangeiras até o fim desta transação (o SQLite religa sozinho)."""
    session.execute(text("PRAGMA defer_foreign_keys = ON"))


def require_complete_links(session: Session) -> None:
    """Recusa o retrato em que um registro aponta para outro que não veio."""
    session.flush()
    loaded = {model.__tablename__ for _name, model in SYNCABLE_ENTITY_MODELS}
    broken = {str(row[0]) for row in session.execute(text("PRAGMA foreign_key_check"))} & loaded
    if broken:
        tables = ", ".join(sorted(TABLE_LABELS.get(name, name) for name in broken))
        raise ValidationError(
            f"O pacote de adesão está incompleto: há registros que apontam para outros que não vieram ({tables}). "
            "Gere outro pacote na Sede. Se o erro continuar, procure o responsável técnico. Nada foi gravado."
        )
