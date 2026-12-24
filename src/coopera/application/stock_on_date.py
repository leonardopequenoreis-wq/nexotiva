# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Saída de estoque com data antiga (L-05; decisão do responsável pelo produto em 24/12/2026).

A saída só era conferida com o saldo de hoje. Vender com a data de um dia em que não havia produto deixava o
livro negativo naquele dia, e contar aquele dia depois criava produto que não existe.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.utils.formatting import format_date, format_quantity


def refuse_exit_before_the_goods(
    repo: InventoryRepository,
    session: Session,
    *,
    product_id: str,
    product_name: str,
    unit: str,
    quantity: Decimal,
    day: date,
    custody_regime: str = "OWN",
) -> None:
    """Recusa a saída que deixaria o estoque negativo em algum dia entre ``day`` e hoje.

    Fórmula: quantidade <= menor saldo de fim de dia desde ``day``. A saída de hoje já é conferida com o
    saldo atual por quem chama.
    """
    if day >= date.today():
        return
    lowest, when = repo.lowest_balance_since(
        product_id, day, unit=unit, custody_regime=custody_regime, session=session
    )
    if quantity <= lowest:
        return
    where = "em custódia" if custody_regime == "CUSTODY" else "no estoque da cooperativa"
    release = "" if custody_regime == "CUSTODY" else " ou uma liberação de custódia"
    raise ValidationError(
        f"Não é possível registrar esta saída com a data de {format_date(day)}: em {format_date(when)} havia "
        f"{format_quantity(lowest, unit)} de {product_name} {where}, menos que os {format_quantity(quantity, unit)} "
        f"da saída. Confira a data da saída. Se o produto já estava lá, falta uma entrada{release}: registre-a antes, "
        "com a data em que ela aconteceu."
    )
