# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Modelo de referência do dinheiro: o programa contra uma conta feita à parte (22/12/2026).

Cerca de 150 passos sorteados com semente fixa: vendas, recebimentos, títulos, baixas, estornos,
cancelamentos, lançamentos, correções e anulações, com datas de virada de mês e valores de um centavo a
dez milhões. A cada passo, tudo o que as telas mostram é comparado com um modelo que só usa ``Decimal`` e
listas. O modelo NÃO importa nenhuma função de cálculo do programa: se as duas contas usassem o mesmo
código, um erro nele passaria despercebido. Ele também decide quais comandos devem ser recusados.

Quando falha, a mensagem diz a semente, o passo e o comando; a mesma semente repete a mesma sequência no
mesmo dia.
"""

import random
from collections import Counter
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import ClassVar
from uuid import uuid4

import pytest

from coopera.application.dtos import (
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    TransactionCreateDTO,
)
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import PaymentMethod, TitleOriginType, TitleType, TransactionType
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
ZERO, CENT = D("0.00"), D("0.01")
IN, OUT = TransactionType.ENTRADA, TransactionType.SAIDA
STEPS = 150
TODAY = date.today()
_FIRST = TODAY.replace(day=1)
DATES = [
    date(2024, 2, 29), date(2025, 12, 31), date(2026, 1, 1), date(2026, 1, 31), date(2026, 3, 1),
    _FIRST - timedelta(days=1), _FIRST, TODAY - timedelta(days=31), TODAY - timedelta(days=30),
    TODAY - timedelta(days=1), TODAY, TODAY, TODAY, TODAY + timedelta(days=1),
]
AMOUNTS = ["100.00", "0.01", "9999999.99", "33.33", "0.03", "1234.56", "999.99", "0.10", "19.99", "250.50"]
QUANTITIES = ["0.001", "0.333", "1", "2.5", "3.333", "1000", "12.345", "0.5"]
PRICES = ["0.01", "3.33", "5.01", "0.99", "9999.99", "1.50", "19.90"]


def _month(day):
    first = day.replace(day=1)
    return first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)


class _Debt:
    """Uma venda ou um título: um total e os pagamentos ainda válidos."""

    def __init__(self, total, day, *, income=True, due=None):
        self.total, self.day, self.income, self.due = total, day, income, due
        self.cancelled = False
        self.payments = {}  # id -> (valor, data, passou pelo caixa)

    @property
    def paid(self):
        return sum((amount for amount, _, _ in self.payments.values()), ZERO)

    @property
    def left(self):
        return self.total - self.paid


class _Model:
    """Aplica cada comando no programa e na conta à parte, e compara os dois."""

    def __init__(self, seed):
        self.seed, self.step, self.command = seed, 0, "início"
        self.random = random.Random(seed)  # noqa: S311 - sorteio repetível de teste, não é segurança
        self.coop = _Coop()
        self.svcs = self.coop.svcs
        self.svcs.finance_service.ensure_default_categories()
        self.products = [self.coop.product(name) for name in ("Castanha", "Açaí", "Farinha")]
        self.sales, self.titles = {}, {}
        self.cash = []  # (data, tipo, valor, é estorno?) do que nasceu de venda ou título
        self.loose = {}  # lançamentos avulsos, que podem ser corrigidos e anulados
        self.done = Counter()

    # --- conferência ---------------------------------------------------------------------------
    def same(self, what, program, model):
        if program != model:
            pytest.fail(
                f"Semente {self.seed}, passo {self.step} ({self.command}): {what}: "
                f"programa = {program}; conta à parte = {model}",
                pytrace=False,
            )

    def attempt(self, allowed, command):
        """Executa o comando e confere se o programa aceitou exatamente o que o modelo permite."""
        try:
            result, reason = command(), ""
        except CooperaDomainError as exc:
            result, reason = None, f" ({exc})"
        accepted = not reason
        self.same(f"comando aceito?{reason}", accepted, allowed)
        self.done[self.command, "feito" if accepted else "recusado"] += 1
        return result

    def moved(self, kind, start=date.min, end=date.max):
        """Tudo o que se moveu no caixa, com os estornos."""
        entries = [*(row[:3] for row in self.cash), *self.loose.values()]
        return sum((v for day, k, v in entries if k == kind and start <= day <= end), ZERO)

    def undone(self, kind, start, end):
        return sum((v for day, k, v, refund in self.cash if refund and k == kind and start <= day <= end), ZERO)

    def cash_totals(self, start, end):
        """(entradas, saídas, saldo): o estorno conta só no saldo."""
        moved_in, moved_out = self.moved(IN, start, end), self.moved(OUT, start, end)
        return moved_in - self.undone(IN, start, end), moved_out - self.undone(OUT, start, end), moved_in - moved_out

    def sold(self, start, end):
        return sum((s.total for s in self.sales.values() if not s.cancelled and start <= s.day <= end), ZERO)

    def check(self):
        self.check_projection()
        ref = self.random.choice([*DATES, TODAY, TODAY])
        for day in {ref, TODAY}:
            start, end = _month(day)
            income, expenses, balance = self.cash_totals(start, end)
            s = self.svcs.finance_service.get_monthly_summary(day.year, day.month)
            month = f"{day:%m/%Y}"
            self.same(f"resumo de {month}", (s.total_income, s.total_expenses, s.net_balance),
                      (income, expenses, balance))
            self.same(f"vendas de {month}", self.svcs.sale_service.get_monthly_total(day.year, day.month),
                      self.sold(start, end))
            r = self.svcs.management_service.analyze(start, end)
            self.same(f"análise gerencial de {month}", (r.income, r.expenses, r.net_cash, r.sales),
                      (income, expenses, balance, self.sold(start, end)))
        self.check_dashboard(ref)
        self.check_titles()
        for sale_id in self.random.sample(list(self.sales), min(4, len(self.sales))):
            self.check_sale(sale_id)

    def check_projection(self):
        horizon = self.random.choice([1, 30, 90, 365])
        last = TODAY + timedelta(days=horizon)
        realized = self.moved(IN, end=TODAY) - self.moved(OUT, end=TODAY)
        late = {IN: ZERO, OUT: ZERO}
        soon = {kind: self.moved(kind, TODAY + timedelta(days=1), last) for kind in (IN, OUT)}
        for title in self.titles.values():
            if not title.cancelled and title.due <= last:
                (late if title.due < TODAY else soon)[IN if title.income else OUT] += title.left
        p = self.svcs.title_service.get_projected_cash_flow(horizon_days=horizon)
        self.same("caixa realizado", p.realized_balance, realized)
        self.same(
            f"projeção de {horizon} dias (a receber e a pagar, vencidos e a vencer)",
            (p.overdue_receivables, p.upcoming_receivables, p.overdue_payables, p.upcoming_payables),
            (late[IN], soon[IN], late[OUT], soon[OUT]),
        )
        self.same("caixa projetado", p.projected_balance, realized + late[IN] + soon[IN] - late[OUT] - soon[OUT])

    def check_dashboard(self, ref):
        start, end = _month(ref)
        m = self.svcs.dashboard_service.get_metrics(ref)
        income, expenses, balance = self.cash_totals(start, end)
        self.same(
            f"painel em {ref:%d/%m/%Y}",
            (m.current_month_income, m.current_month_expenses, m.current_month_balance, m.current_month_sales),
            (income, expenses, balance, self.sold(start, end)),
        )
        unpaid = {i: s for i, s in self.sales.items() if not s.cancelled and s.left > 0}
        self.same("painel, vendas em aberto", {a.sale_id: a.total_amount for a in m.receivable_alerts},
                  {i: s.left for i, s in unpaid.items()})
        self.same("painel, total a receber", m.total_receivable_amount, sum((s.left for s in unpaid.values()), ZERO))
        self.same("painel, vendas em atraso", m.overdue_receivables_count,
                  sum(1 for s in unpaid.values() if (ref - s.day).days > 30))
        self.same(
            "vendas a receber em Títulos",
            {r.sale_id: r.remaining_amount for r in self.svcs.title_service.list_sale_receivables()},
            {i: s.left for i, s in unpaid.items()},
        )

    def check_titles(self):
        service = self.svcs.title_service
        self.same(
            "títulos vencidos",
            {t.id: t.remaining_amount for t in service.list_titles(overdue_as_of=TODAY)},
            {i: t.left for i, t in self.titles.items() if not t.cancelled and t.left > 0 and t.due < TODAY},
        )
        self.same(
            "títulos (baixado, em aberto, situação)",
            {t.id: (t.settled_amount, t.remaining_amount, t.status.value) for t in service.list_titles()},
            {i: (t.paid, t.left, self.situation(t, "SETTLED", "PARTIALLY_SETTLED", "OPEN"))
             for i, t in self.titles.items()},
        )

    def check_sale(self, sale_id):
        sale = self.sales[sale_id]
        ledger = self.svcs.sale_service.get_payment_ledger(sale_id)
        self.same("baixas da venda (recebido, em aberto)", (ledger.received_amount, ledger.remaining_amount),
                  (sale.paid, sale.left))
        shown = self.svcs.sale_service.get_sale(sale_id)
        if sale.total == 0:  # nada a receber: a situação gravada é a escolhida na tela
            return
        self.same("venda (total, situação)", (shown.total_amount, shown.payment_status.value),
                  (sale.total, self.situation(sale, "PAID", "PARTIALLY_PAID", "PENDING")))

    @staticmethod
    def situation(debt, full, part, none):
        if debt.cancelled:
            return "CANCELLED"
        if debt.left == 0:
            return full
        return part if debt.paid else none

    # --- comandos ------------------------------------------------------------------------------
    def amount(self, left):
        """Quase sempre um valor possível; às vezes zero ou um centavo a mais, que deve ser recusado."""
        chance = self.random.random()
        if chance < 0.35:
            return left
        if chance < 0.48:
            return left + CENT
        if chance < 0.53:
            return ZERO
        return max(CENT, (left * self.random.randint(1, 99) / 100).quantize(CENT, ROUND_HALF_UP))

    def day(self):
        return self.random.choice(DATES)

    def pay(self, debt, key, amount, day, in_cash):
        debt.payments[key] = (amount, day, in_cash)
        if in_cash:
            self.cash.append((day, IN if debt.income else OUT, amount, False))

    def undo(self, debt, key, day):
        amount, _, in_cash = debt.payments.pop(key)
        if in_cash:
            self.cash.append((day, OUT if debt.income else IN, amount, True))

    def sell(self):
        lines = [
            (self.random.choice(self.products), D(self.random.choice(QUANTITIES)), D(self.random.choice(PRICES)))
            for _ in range(self.random.randint(1, 3))
        ]
        day, paid = self.day(), self.random.random() < 0.25
        total = sum(((q * p).quantize(CENT, ROUND_HALF_UP) for _, q, p in lines), ZERO)
        items = [SaleItemCreateDTO(product_id=i, quantity=q, unit_price=p, unit="kg") for i, q, p in lines]
        dto = SaleCreateDTO(buyer_id=self.coop.buyer, sale_date=day, items=items)
        if paid:
            dto.payment_status = type(dto.payment_status)("PAID")
        created = self.attempt(True, lambda: self.svcs.sale_service.create_sale(dto, allow_negative_stock=True))
        sale = self.sales[created.id] = _Debt(total, day)
        if paid and total > 0:
            [entry] = self.svcs.sale_service.get_payment_ledger(created.id).entries
            self.pay(sale, entry.id, total, day, in_cash=False)
        self.check_sale(created.id)

    def receive(self):
        if not self.sales:
            return
        sale_id, sale = self.random.choice(list(self.sales.items()))
        amount, day, in_cash = self.amount(sale.left), self.day(), self.random.random() < 0.8
        allowed = ZERO < amount <= sale.left and not sale.cancelled and day >= sale.day
        service = self.svcs.sale_service
        if self.attempt(allowed, lambda: service.register_sale_payment(
            sale_id, payment_date=day, payment_method=PaymentMethod.PIX, record_in_finance=in_cash,
            received_amount=amount,
        )):
            [new] = [e.id for e in service.get_payment_ledger(sale_id).entries
                     if not e.reversed and e.id not in sale.payments]
            self.pay(sale, new, amount, day, in_cash)
        self.check_sale(sale_id)

    def reverse_receipt(self):
        found = [(i, s, key) for i, s in self.sales.items() for key in s.payments]
        if not found:
            return
        sale_id, sale, key = self.random.choice(found)
        day = self.day()
        if self.attempt(day >= sale.payments[key][1], lambda: self.svcs.sale_service.reverse_sale_payment(
            key, reason="Ensaio", reversal_date=day
        )):
            self.undo(sale, key, day)
        self.check_sale(sale_id)

    def cancel_sale(self):
        if not self.sales:
            return
        sale_id, sale = self.random.choice(list(self.sales.items()))
        if self.attempt(not sale.cancelled and not sale.payments, lambda: self.svcs.sale_service.cancel_sale(sale_id)):
            sale.cancelled = True
        self.check_sale(sale_id)

    def issue(self):
        income, day = self.random.random() < 0.5, self.day()
        due = day + timedelta(days=self.random.choice([-1, 0, 1, 30, 31, 365]))
        total, parts = D(self.random.choice(AMOUNTS)), self.random.choice([1, 1, 2, 3, 7])
        gap, cents = self.random.choice([1, 15, 30]), int(total * 100)
        created = self.attempt(due >= day and parts <= cents, lambda: self.svcs.title_service.create_title(
            FinancialTitleCreateDTO(
                title_type=TitleType.RECEIVABLE if income else TitleType.PAYABLE, issue_date=day,
                first_due_date=due, total_amount=total, origin_type=TitleOriginType.MANUAL, description="Ensaio",
                installments=parts, installment_interval_days=gap,
            )
        ))
        for n, title in enumerate(created or []):
            value = D(cents // parts + (1 if n < cents % parts else 0)) / 100
            self.titles[title.id] = _Debt(value, day, income=income, due=due + timedelta(days=gap * n))
            self.same("parcela (valor, vencimento)", (title.original_amount, title.due_date),
                      (value, self.titles[title.id].due))

    def settle(self):
        if not self.titles:
            return
        title_id, title = self.random.choice(list(self.titles.items()))
        amount, day, in_cash = self.amount(title.left), self.day(), self.random.random() < 0.85
        dto = FinancialTitleSettlementCreateDTO(
            title_id=title_id, command_id=str(uuid4()), settlement_date=day, amount=amount,
            payment_method=PaymentMethod.DINHEIRO, record_in_finance=in_cash,
        )
        # Título com emissão de amanhã (folga entre estações) já pode ser baixado hoje.
        allowed = ZERO < amount <= title.left and not title.cancelled and day >= min(title.day, TODAY)
        if done := self.attempt(allowed, lambda: self.svcs.title_service.settle_title(dto)):
            self.pay(title, done.id, amount, day, in_cash)
            again = self.svcs.title_service.settle_title(dto)  # o mesmo comando não baixa duas vezes
            self.same("baixa repetida com o mesmo comando", again.id, done.id)

    def reverse_settlement(self):
        found = [(t, key) for t in self.titles.values() for key in t.payments]
        if not found:
            return
        title, key = self.random.choice(found)
        day = self.day()
        if self.attempt(day >= title.payments[key][1], lambda: self.svcs.title_service.reverse_settlement(
            key, command_id=str(uuid4()), reason="Ensaio", reversal_date=day
        )):
            self.undo(title, key, day)

    def cancel_title(self):
        if not self.titles:
            return
        title_id, title = self.random.choice(list(self.titles.items()))
        if self.attempt(not title.payments, lambda: self.svcs.title_service.cancel_title(title_id, reason="Ensaio")):
            title.cancelled = True

    def entry(self):
        return self.day(), self.random.choice([IN, OUT]), D(self.random.choice(AMOUNTS))

    def record(self):
        day, kind, amount = self.entry()
        dto = TransactionCreateDTO(day, "Avulso", amount, kind)
        self.loose[self.attempt(True, lambda: self.svcs.finance_service.record_transaction(dto)).id] = (day, kind, amount)

    def correct(self):
        if not self.loose:
            return
        key = self.random.choice(list(self.loose))
        day, kind, amount = new = self.entry()
        if self.attempt(new != self.loose[key], lambda: self.svcs.finance_service.correct_transaction(
            key, TransactionCreateDTO(day, "Avulso", amount, kind), reason="Digitado errado"
        )):
            self.loose[key] = new

    def annul(self):
        if not self.loose:
            return
        key = self.random.choice(list(self.loose))
        self.attempt(True, lambda: self.svcs.finance_service.annul_transaction(key, reason="Lançado em dobro"))
        del self.loose[key]

    COMMANDS: ClassVar[dict] = {
        "vender": (sell, 13), "receber": (receive, 20), "estornar recebimento": (reverse_receipt, 9),
        "cancelar venda": (cancel_sale, 5), "emitir título": (issue, 9), "baixar título": (settle, 22),
        "estornar baixa": (reverse_settlement, 9), "cancelar título": (cancel_title, 4),
        "lançar no caixa": (record, 8), "corrigir lançamento": (correct, 5), "anular lançamento": (annul, 3),
    }

    def run(self, steps):
        names, weights = list(self.COMMANDS), [weight for _, weight in self.COMMANDS.values()]
        try:
            for self.step in range(1, steps + 1):
                self.command = self.random.choices(names, weights)[0]
                self.COMMANDS[self.command][0](self)
                self.check()
        except Exception as exc:
            exc.add_note(f"Semente {self.seed}, passo {self.step} ({self.command}).")
            raise


@pytest.mark.parametrize("seed", [1, 8])
def test_program_agrees_with_an_independent_calculation(db_session, seed):
    model = _Model(seed)
    model.run(STEPS)
    done = {command for command, result in model.done if result == "feito"}
    assert done == set(_Model.COMMANDS)  # a semente exercita todos os comandos
    assert sum(n for (_, result), n in model.done.items() if result == "recusado") >= 10
