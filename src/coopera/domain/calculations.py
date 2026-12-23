# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Cálculos econômico-financeiros puros do domínio COOPERA.

Todas as funções operam estritamente sobre tipos `Decimal` para garantir
impossibilidade de erros de arredondamento de ponto flutuante IEEE-754.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Protocol

from coopera.domain.value_objects import CostCategory, MovementType


class HasAmountAndType(Protocol):
    """Protocolo estrutural para transações ou itens que possuem valor e tipo."""
    amount: Decimal
    transaction_type: str


def sum_income(transactions: Iterable[HasAmountAndType]) -> Decimal:
    """Calcula o somatório de todas as receitas/entradas em uma coleção.

    Fórmula:
        Receitas = \\sum_{i \\in Entradas} valor_i
    
    Retorna:
        Decimal com precisão de 2 casas decimais.
    """
    total = Decimal("0.00")
    for tx in transactions:
        t_type = getattr(tx, "transaction_type", "")
        # Suporta tanto Enum quanto string pura
        val = t_type.value if hasattr(t_type, "value") else str(t_type)
        if val == "ENTRADA":
            total += tx.amount
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def sum_expenses(transactions: Iterable[HasAmountAndType]) -> Decimal:
    """Calcula o somatório de todas as despesas/saídas em uma coleção.

    Fórmula:
        Despesas = \\sum_{i \\in Saídas} valor_i
    
    Retorna:
        Decimal com precisão de 2 casas decimais.
    """
    total = Decimal("0.00")
    for tx in transactions:
        t_type = getattr(tx, "transaction_type", "")
        val = t_type.value if hasattr(t_type, "value") else str(t_type)
        if val == "SAIDA":
            total += tx.amount
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calculate_balance(income: Decimal, expenses: Decimal) -> Decimal:
    """Calcula o saldo financeiro líquido do período.

    Fórmula:
        Saldo = Receitas - Despesas

    Documentação:
        Representa o superávit (se positivo) ou déficit (se negativo) do fluxo
        de caixa no intervalo analisado.
    """
    return (income - expenses).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CashTotals:
    """Totais do caixa com os estornos à parte (decisão do responsável pelo produto, 23/12/2026).

    Fórmula:
        Saldo = Entradas + Estornos recebidos - Saídas - Estornos devolvidos

    Estornar um pagamento traz o dinheiro de volta, mas não é receita; estornar um recebimento leva o
    dinheiro embora, mas não é despesa. Os dois contam no saldo e ficam fora de Entradas e Saídas.
    """

    income: Decimal = Decimal("0.00")
    expenses: Decimal = Decimal("0.00")
    refunds_in: Decimal = Decimal("0.00")
    refunds_out: Decimal = Decimal("0.00")

    @property
    def balance(self) -> Decimal:
        return calculate_balance(self.income + self.refunds_in, self.expenses + self.refunds_out)


def summarize_cash(rows: Iterable[tuple[str, Decimal, bool]]) -> CashTotals:
    """Soma o caixa a partir de (tipo, valor, é estorno?). Fórmula em ``CashTotals``."""
    totals = {(kind, refund): Decimal("0.00") for kind in ("ENTRADA", "SAIDA") for refund in (False, True)}
    for kind, amount, refund in rows:
        totals[getattr(kind, "value", kind), bool(refund)] += amount
    return CashTotals(
        income=totals["ENTRADA", False],
        expenses=totals["SAIDA", False],
        refunds_in=totals["ENTRADA", True],
        refunds_out=totals["SAIDA", True],
    )


def calculate_margin(revenue: Decimal, costs: Decimal) -> Decimal:
    """Calcula a margem bruta absoluta.

    Fórmula:
        Margem Bruta = Receita - Custos
    """
    return (revenue - costs).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calculate_line_amount(quantity: Decimal, unit_price: Decimal) -> Decimal:
    """Única conta de quantidade × preço do programa, arredondada ao centavo (meio centavo sobe).

    Fórmula:
        Valor = Quantidade \\times Preço Unitário

    Tela, gravação e conferência usam esta função para nunca mostrarem centavos diferentes.
    """
    return (quantity * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class HasQuantityAndUnit(Protocol):
    """Protocolo estrutural para itens de produção física."""
    quantity: Decimal
    unit: str


class HasTotalValue(Protocol):
    """Protocolo estrutural para itens com valor total avaliado."""
    total_value: Decimal | None


def calculate_production_value(quantity: Decimal, unit_price: Decimal) -> Decimal:
    """Calcula o valor econômico total de um lote de produção.

    Fórmula:
        Valor Total = Quantidade \\times Preço Unitário
    """
    return calculate_line_amount(quantity, unit_price)


def sum_production_by_unit(records: Iterable[HasQuantityAndUnit]) -> dict[str, Decimal]:
    """Totaliza as quantidades físicas de produção agrupadas por unidade de medida."""
    totals: dict[str, Decimal] = {}
    for rec in records:
        unit_key = rec.unit.strip().lower()
        totals[unit_key] = totals.get(unit_key, Decimal("0.000")) + rec.quantity
    return totals


def sum_production_total_value(records: Iterable[HasTotalValue]) -> Decimal:
    """Calcula o montante econômico total gerado pela produção no período."""
    total = Decimal("0.00")
    for rec in records:
        if rec.total_value is not None:
            total += rec.total_value
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class HasSubtotal(Protocol):
    """Protocolo estrutural para itens de venda que possuem subtotal."""
    subtotal: Decimal


class HasMovement(Protocol):
    """Protocolo estrutural para movimentações de estoque."""
    product_id: str
    movement_type: str
    quantity: Decimal
    unit: str


def calculate_sale_item_total(quantity: Decimal, unit_price: Decimal) -> Decimal:
    """Calcula o subtotal de um item de venda.

    Fórmula:
        Subtotal = Quantidade \\times Preço Unitário
    """
    return calculate_line_amount(quantity, unit_price)


def calculate_sale_total(items: Iterable[HasSubtotal]) -> Decimal:
    """Calcula o valor total da venda a partir da soma estrita de seus itens.

    Fórmula:
        Total = \\sum_{i \\in Itens} subtotal_i
    """
    total = Decimal("0.00")
    for it in items:
        total += it.subtotal
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


ENTRY_TYPES = {t.value for t in MovementType if t.is_entry}
EXIT_TYPES = {t.value for t in MovementType if t.is_exit}


def calculate_stock_balance(movements: Iterable[HasMovement]) -> Decimal:
    """Calcula o saldo de estoque físico a partir do histórico de movimentações (Kardex).

    Fórmula:
        Saldo = \\sum Entradas - \\sum Saídas
    """
    entries = Decimal("0.000")
    exits = Decimal("0.000")
    for m in movements:
        m_type = getattr(m, "movement_type", "")
        val = m_type.value if hasattr(m_type, "value") else str(m_type)
        if val in ENTRY_TYPES:
            entries += m.quantity
        elif val in EXIT_TYPES:
            exits += m.quantity
    return (entries - exits).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def calculate_available_stock(product_id: str, movements: Iterable[HasMovement]) -> Decimal:
    """Calcula o saldo em estoque disponível de um produto específico."""
    product_movements = [m for m in movements if m.product_id == product_id]
    return calculate_stock_balance(product_movements)


def calculate_stock_summary_by_product(
    movements: Iterable[HasMovement],
) -> dict[str, dict[str, Decimal]]:
    """Gera resumo consolidado de entradas, saídas e saldo agrupado por produto_id."""
    summary: dict[str, dict[str, Decimal]] = {}
    for m in movements:
        pid = m.product_id
        if pid not in summary:
            summary[pid] = {
                "entries": Decimal("0.000"),
                "exits": Decimal("0.000"),
                "balance": Decimal("0.000"),
            }
        m_type = getattr(m, "movement_type", "")
        val = m_type.value if hasattr(m_type, "value") else str(m_type)
        if val in ENTRY_TYPES:
            summary[pid]["entries"] += m.quantity
        elif val in EXIT_TYPES:
            summary[pid]["exits"] += m.quantity

    for data in summary.values():
        data["balance"] = (data["entries"] - data["exits"]).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )
        data["entries"] = data["entries"].quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        data["exits"] = data["exits"].quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    return summary


# ---------------------------------------------------------------------------
# Módulo de Custos e Indicadores Econômicos v0.4
# ---------------------------------------------------------------------------


class HasCost(Protocol):
    """Protocolo para registros de custo de produção."""
    product_id: str | None
    amount: Decimal
    allocation_method: str


def _cents_to_decimal(cents: int) -> Decimal:
    """Converte centavos inteiros para Decimal exato com 2 casas decimais sem arredondamento de contexto."""
    q, r = divmod(abs(cents), 100)
    sign = "-" if cents < 0 else ""
    return Decimal(f"{sign}{q}.{r:02d}")


def validate_exact_cent_amount(val: Decimal, field_name: str = "Valor") -> int:
    """Valida se o montante monetário é estritamente representável em centavos BRL (P03-A).

    Retorna o valor convertido em centavos inteiros (int).
    Lança TypeError se não for instância de Decimal.
    Lança ValueError se for não-finito (NaN, sNaN, Infinity) ou se possuir frações de centavo.
    Utiliza aritmética inteira exata independente da precisão do contexto Decimal (FIN01-A02).
    """
    if not isinstance(val, Decimal):
        raise TypeError(f"{field_name} deve ser Decimal, recebido {type(val).__name__}")
    if not val.is_finite():
        raise ValueError(f"{field_name} deve ser um valor numérico finito (recebido: {val})")
    num, den = val.as_integer_ratio()
    cents, rem = divmod(num * 100, den)
    if rem != 0:
        raise ValueError(
            f"{field_name} ({val}) possui frações de centavo não representáveis em centavos exatos. "
            "A política de precisão estrita (P03-A) rejeita quantizações automáticas."
        )
    return cents


def calculate_direct_costs_by_product(
    costs: Iterable[HasCost],
    product_id: str,
) -> Decimal:
    r"""Soma os custos diretos de um produto específico com validação estrita (A03).

    Fórmula:
        C_direto(p) = \sum_{i: product_id == p, allocation == DIRECT} amount_i

    Args:
        costs: Coleção de registros de custo.
        product_id: UUID do produto de interesse.

    Returns:
        Decimal com precisão exata de 2 casas decimais (R$).
    """
    total_cents = 0
    for c in costs:
        alloc = getattr(c, "allocation_method", "")
        val = alloc.value if hasattr(alloc, "value") else str(alloc)
        if c.product_id == product_id and val == "DIRECT":
            cents = validate_exact_cent_amount(
                c.amount,
                f"Custo direto '{getattr(c, 'description', getattr(c, 'id', ''))}'",
            )
            total_cents += cents
    return _cents_to_decimal(total_cents)


@dataclass(frozen=True)
class IndirectCostAllocationResult:
    """Resultado da distribuição global determinística de custos indiretos."""

    allocated_by_product: dict[str, Decimal]
    unallocated_indirect: Decimal
    total_indirect: Decimal
    total_eligible_revenue: Decimal


def calculate_allocated_indirect_costs_global(
    total_indirect: Decimal,
    revenues_by_product: dict[str, Decimal],
) -> IndirectCostAllocationResult:
    """Distribui custos indiretos proporcionalmente às receitas pelo Método dos Maiores Restos.

    Aplica rigorosamente as políticas P01, P02 e P03-A:
    - FIN01-A01: Valida tipo e finitude de total_indirect antes de qualquer comparação numérica.
                 Rejeita NaN, sNaN e infinitos com ValueError controlado.
    - P01: Apenas produtos com receita estritamente positiva (> 0) absorvem custos indiretos.
           Produtos com receita <= 0 recebem cota R$ 0,00.
    - P02: Rejeita total_indirect < 0 com ValueError. Custo zero (0.00) produz cotas e saldo não alocado iguais a zero.
    - P03-A / FIN01-A02: Validação de precisão estrita em centavos exatos via aritmética inteira
                         (as_integer_ratio e divmod) e quotas proporcionais exatas sem arredondamento intermediário.
    - Conservação exata em centavos: sum(allocated.values()) + unallocated_indirect == total_indirect.
    """
    # 1. FIN01-A01: Validação antecipada de tipo e finitude antes de qualquer comparação numérica
    if not isinstance(total_indirect, Decimal):
        raise TypeError(
            f"Custo indireto total deve ser Decimal, recebido {type(total_indirect).__name__}"
        )
    if not total_indirect.is_finite():
        raise ValueError(
            f"Custo indireto total deve ser um valor numérico finito (recebido: {total_indirect})"
        )

    # 2. P02: Rejeição estrita de custos indiretos negativos
    if total_indirect < Decimal("0.00"):
        raise ValueError(
            f"Custo indireto total não pode ser negativo para fins de rateio (recebido: {total_indirect})."
        )

    # 3. P03-A / FIN01-A02: Validação de precisão de centavos do total indireto via aritmética inteira
    total_cents = validate_exact_cent_amount(total_indirect, "Custo indireto total")

    # 4. P03-A / FIN01-A02: Validação de precisão de centavos de cada receita (e tipo/finitude)
    revenue_cents: dict[str, int] = {}
    for p_id, rev in revenues_by_product.items():
        revenue_cents[p_id] = validate_exact_cent_amount(
            rev, f"Receita do produto '{p_id}'"
        )

    # 5. Caso legítimo de custo zero
    if total_cents == 0:
        eligible_positive_cents = sum(c for c in revenue_cents.values() if c > 0)
        return IndirectCostAllocationResult(
            allocated_by_product={p: Decimal("0.00") for p in revenues_by_product},
            unallocated_indirect=Decimal("0.00"),
            total_indirect=total_indirect,
            total_eligible_revenue=_cents_to_decimal(eligible_positive_cents),
        )

    # 6. P01: Apenas produtos com receita estritamente positiva (> 0) são elegíveis
    eligible_revenues = {p: c for p, c in revenue_cents.items() if c > 0}
    total_eligible_cents = sum(eligible_revenues.values())

    # 7. Sem receitas elegíveis positivas: 100% do custo indireto fica não alocado
    if total_eligible_cents <= 0:
        return IndirectCostAllocationResult(
            allocated_by_product={p: Decimal("0.00") for p in revenues_by_product},
            unallocated_indirect=total_indirect,
            total_indirect=total_indirect,
            total_eligible_revenue=Decimal("0.00"),
        )

    # 8. FIN01-A02: Distribuição dos Maiores Restos (Hare-Niemeyer) exclusivamente em aritmética inteira
    int_parts: dict[str, int] = {}
    remainders: list[tuple[int, str]] = []

    for p_id, r_cents in eligible_revenues.items():
        # Quota exata em centavos: (total_cents * r_cents) / total_eligible_cents
        exact_num = total_cents * r_cents
        int_part, remainder = divmod(exact_num, total_eligible_cents)
        int_parts[p_id] = int_part
        remainders.append((remainder, p_id))

    remaining_cents = total_cents - sum(int_parts.values())

    # Desempate determinístico estável:
    # 1º: Maior resto inteiro decrescente (-item[0])
    # 2º: product_id crescente (ordenação lexicográfica estável)
    remainders.sort(key=lambda item: (-item[0], item[1]))

    allocated_cents = dict(int_parts)
    for i in range(remaining_cents):
        p_id = remainders[i][1]
        allocated_cents[p_id] += 1

    allocated_result: dict[str, Decimal] = {
        p_id: _cents_to_decimal(allocated_cents[p_id]) for p_id in eligible_revenues
    }
    # Produtos sem receita elegível (incluindo receitas <= 0) recebem 0.00
    for p_id in revenues_by_product:
        if p_id not in allocated_result:
            allocated_result[p_id] = Decimal("0.00")

    return IndirectCostAllocationResult(
        allocated_by_product=allocated_result,
        unallocated_indirect=Decimal("0.00"),
        total_indirect=total_indirect,
        total_eligible_revenue=_cents_to_decimal(total_eligible_cents),
    )


def calculate_allocated_indirect_cost(
    product_id: str,
    total_indirect: Decimal,
    revenues_by_product: dict[str, Decimal],
) -> Decimal:
    """Calcula a parcela do custo indireto rateada para um produto.

    Wrapper retrocompatível que delega para calculate_allocated_indirect_costs_global.
    Preserva rigorosamente a assinatura pública (product_id, total_indirect, revenues_by_product).
    """
    result = calculate_allocated_indirect_costs_global(total_indirect, revenues_by_product)
    return result.allocated_by_product.get(product_id, Decimal("0.00"))


def calculate_unit_production_cost(
    total_cost: Decimal,
    produced_quantity: Decimal,
) -> Decimal:
    """Calcula o Custo Unitário de Produção (CUP) de um produto.

    Fórmula:
        CUP(p) = C_total(p) / Q_produzida(p)

    Casos de borda:
        - Se Q_produzida for zero, retorna Decimal("0.00") para evitar
          divisão por zero (sem registro de produção no período).

    Args:
        total_cost: Custo total (direto + rateado indireto) em R$.
        produced_quantity: Volume físico produzido (kg, lata, litro etc.).

    Returns:
        Decimal com precisão de 4 casas decimais (R$/unidade).
    """
    if produced_quantity <= Decimal("0.000"):
        return Decimal("0.0000")
    cup = total_cost / produced_quantity
    return cup.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


@dataclass
class MonthlyCostFlow:
    """Custo direto, quantidade disponível e vendida de um produto num mês; ``charged`` é o resultado.

    ``returned`` é o que o comprador devolveu, menos o que ele recebeu de novo.
    """

    cost: Decimal = Decimal(0)
    available: Decimal = Decimal(0)
    returned: Decimal = Decimal(0)
    sold: Decimal = Decimal(0)
    charged: Decimal = Decimal(0)


def charge_cost_of_sold(months: Iterable[MonthlyCostFlow]) -> tuple[Decimal, Decimal]:
    """Leva o custo direto para o mês em que o produto é vendido (decisão de 23/12/2026).

    Fórmula (média ponderada mensal), em ordem de mês, com o que restou do mês anterior:
        custo disponível = custo que restou + custo do mês
        unidades = max(quantidade que restou + quantidade nova do mês, vendido no mês)
        custo do vendido = custo disponível × vendido no mês / unidades

    O devolvido só entra na quantidade depois da conta do mês: a venda continua com a receita e o custo dela, e o
    produto que voltou pode ser vendido de novo, sem custo novo. Quando a reentrega supera a devolução do mês, a
    diferença sai antes da conta: aquele produto já tem dono e não divide o custo da safra nova.

    O resto passa para o mês seguinte. Por construção, a soma do que os meses descontam mais o que resta é
    sempre o custo total: nada some nem conta duas vezes. Dentro do mês, a ordem dos lançamentos não importa
    (o frete pago dois dias depois da venda entra no custo dela).

    Casos de borda:
        - Mês sem venda: nada é descontado, o custo inteiro passa adiante.
        - Vendido mais do que havia (colheita ainda não lançada): desconta todo o custo
          disponível, e a quantidade que chegar depois cobre primeiro a que faltou.

    Preenche ``charged`` (2 casas, meio centavo para cima) e devolve ``(custo que restou, quantidade que restou)``.
    """
    cost, quantity = Decimal(0), Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 60
        for month in months:
            cost += month.cost
            quantity += month.available + min(month.returned, Decimal(0))
            month.charged = Decimal("0.00")
            if month.sold > 0:
                units = max(quantity, month.sold)
                month.charged = (cost * month.sold / units).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            cost -= month.charged
            quantity += max(month.returned, Decimal(0)) - month.sold
    return cost, quantity


def calculate_gross_margin(
    revenue: Decimal,
    total_cost: Decimal,
) -> tuple[Decimal, Decimal]:
    """Calcula a Margem Bruta absoluta e percentual por produto.

    Fórmula:
        MB(p) = R_p - C_vendido(p)
        MB%(p) = (MB(p) / R_p) × 100

    Casos de borda:
        - Se receita for zero, MB% retorna Decimal("0.00") (sem divisão por zero).
        - MB pode ser negativa (produto com prejuízo).

    Args:
        revenue: Receita de vendas do produto no período.
        total_cost: Custo do que foi vendido (direto dos vendidos + indireto rateado).

    Returns:
        Tupla (margem_absoluta: Decimal 2dp, margem_percentual: Decimal 2dp).
    """
    margin = (revenue - total_cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if revenue <= Decimal("0.00"):
        return margin, Decimal("0.00")
    margin_pct = (margin / revenue * Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return margin, margin_pct


def calculate_average_revenue_per_member(
    total_revenue: Decimal,
    active_members_count: int,
) -> Decimal:
    """Calcula a Receita Média por Cooperado no período.

    Fórmula:
        R_medio = \\sum_p R_p / N_cooperados_ativos

    Casos de borda:
        - Se N_cooperados_ativos for zero, retorna Decimal("0.00").

    Args:
        total_revenue: Somatório das receitas de todas as vendas do período.
        active_members_count: Número de cooperados ativos na cooperativa.

    Returns:
        Decimal com precisão de 2 casas decimais (R$/cooperado).
    """
    if active_members_count <= 0:
        return Decimal("0.00")
    avg = total_revenue / Decimal(active_members_count)
    return avg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# Decisão do responsável pelo produto em 6/12/2026 ("Manter e explicar"): no Ponto de Equilíbrio só a
# categoria INDIRECT (Custo Indireto) conta como custo fixo; as demais (Insumos, Embalagens,
# Transporte, Mão de Obra, Outros Diretos) contam como variáveis. A tela de Indicadores explica a
# regra a partir deste conjunto. Marcar cada custo como fixo ou variável exigiria coluna nova (migração).
FIXED_COST_CATEGORIES: frozenset[CostCategory] = frozenset({CostCategory.INDIRECT})


def is_fixed_cost(category: CostCategory | str) -> bool:
    """Verdadeiro se a categoria (enum ou código gravado) conta como custo fixo no PE."""
    code = getattr(category, "value", category)
    return any(code == fixed.value for fixed in FIXED_COST_CATEGORIES)


def calculate_break_even(
    fixed_cost: Decimal,
    avg_sale_price: Decimal,
    variable_unit_cost: Decimal,
) -> Decimal | None:
    """Calcula o Ponto de Equilíbrio Operacional (PE) de um produto.

    Fórmula:
        PE(p) = C_fixo(p) / (Preço_médio_venda(p) - CUP_variável(p))

    O que é fixo e o que é variável está em ``FIXED_COST_CATEGORIES`` (o serviço chamador soma).

    Casos de borda:
        - Margem de contribuição unitária (preço - custo_variável) negativa: cada unidade vendida
          aumenta o prejuízo e nenhuma quantidade equilibra. Retorna None, mesmo sem custo fixo
          (C5, 22/12/2026: antes, sem custo fixo, o produto com prejuízo aparecia com PE 0,000).
        - Margem zero: com custo fixo, None; sem custo fixo, zero (não há lucro nem prejuízo).
        - Margem positiva e fixed_cost zero: Decimal("0.000") (dá lucro desde a primeira unidade).

    Args:
        fixed_cost: Total de custos fixos alocados ao produto.
        avg_sale_price: Preço médio de venda por unidade física.
        variable_unit_cost: Custo variável por unidade física produzida.

    Returns:
        Decimal com precisão de 3 casas decimais (unidades físicas) ou None se inviável.
    """
    contribution_margin = avg_sale_price - variable_unit_cost
    if contribution_margin >= Decimal("0.00") and fixed_cost <= Decimal("0.00"):
        return Decimal("0.000")
    if contribution_margin <= Decimal("0.00"):
        return None  # Produto inviável: custo variável ≥ preço de venda
    pe = fixed_cost / contribution_margin
    return pe.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
