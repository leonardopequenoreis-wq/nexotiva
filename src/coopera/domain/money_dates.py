# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Limites de data para baixas, estornos e lançamentos de caixa (R5-06, 21/12/2026).

Um clique errado no calendário (2025 em vez de 2026, ou 2030) mandava a baixa e a entrada de
caixa para um mês já entregue ou para o futuro, e o relatório daquele mês mudava sem aviso.

Regras:

- a data não pode ser anterior a ``EARLIEST_DATE``: ano ``0026`` ou ``1026`` é erro de digitação
  (A8, 22/12/2026);
- a data não pode passar de hoje mais ``FUTURE_TOLERANCE_DAYS`` dia. É a mesma folga da data
  da entrega (``receiving_service``), por causa do relógio e do fuso das estações;
- quando há uma data de origem (a venda, a baixa estornada), a data não pode ser anterior a ela;
- data num mês anterior ao corrente é aceita, mas a tela avisa (``is_previous_month``).

Trava de mês fechado, decisão D2 (21/12/2026): "Manter o aviso no piloto". Recusar baixas e
lançamentos num mês já fechado exige definir quem fecha o mês, onde isso fica gravado (revisão do
esquema) e como a trava chega às outras estações. Ela entra depois do piloto, quando houver rotina
de fechamento; até lá vale o aviso na tela.
"""

from calendar import monthrange
from datetime import date, timedelta

from coopera.domain.exceptions import ValidationError

FUTURE_TOLERANCE_DAYS = 1
EARLIEST_DATE = date(2000, 1, 1)


def add_months(start: date, months: int) -> date:
    """Mesmo dia, ``months`` meses depois; se o mês não tem esse dia, o último dia dele.

    Conte sempre a partir da primeira data: 31/01 → 28/02 → 31/03. Somar mês a mês prenderia no dia 28.
    """
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    return date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))


def check_sensible_year(when: object, *, what: str) -> date:
    """Confere só o limite inferior; serve a datas que podem ser futuras (vencimento, vigência)."""
    if type(when) is not date:
        raise ValidationError(f"Informe uma data válida {what}.")
    if when < EARLIEST_DATE:
        # ``strftime`` escreveria "26" para o ano 26 em alguns sistemas; aqui sai sempre "0026".
        shown = f"{when.day:02d}/{when.month:02d}/{when.year:04d}"
        raise ValidationError(f"A data {what} ({shown}) é antiga demais. Confira o ano.")
    return when


def check_money_date(
    when: object,
    today: date,
    *,
    what: str,
    not_before: date | None = None,
    not_before_label: str = "",
) -> date:
    """Confere a data de uma operação de dinheiro e a devolve.

    ``what`` completa as mensagens ("A data {what} ..."), por exemplo "do recebimento".
    ``not_before_label`` diz de onde vem o limite inferior, por exemplo "da venda".
    """
    when = check_sensible_year(when, what=what)
    if when > today + timedelta(days=FUTURE_TOLERANCE_DAYS):
        raise ValidationError(f"A data {what} não pode estar no futuro. Confira o ano.")
    if not_before is not None and when < not_before:
        raise ValidationError(
            f"A data {what} ({when.strftime('%d/%m/%Y')}) não pode ser anterior à data "
            f"{not_before_label} ({not_before.strftime('%d/%m/%Y')}). Confira o ano."
        )
    return when


def is_previous_month(when: date, today: date) -> bool:
    """Verdadeiro quando ``when`` cai num mês anterior ao de ``today`` (o relatório dele muda)."""
    return (when.year, when.month) < (today.year, today.month)
