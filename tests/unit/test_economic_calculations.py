# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para as 6 fórmulas econômicas de calculations.py (v0.4)."""

from decimal import Decimal

import pytest

from coopera.domain.calculations import (
    calculate_allocated_indirect_cost,
    calculate_allocated_indirect_costs_global,
    calculate_average_revenue_per_member,
    calculate_break_even,
    calculate_direct_costs_by_product,
    calculate_gross_margin,
    calculate_unit_production_cost,
    validate_exact_cent_amount,
)
from coopera.domain.value_objects import AllocationMethod, CostCategory

# ---------------------------------------------------------------------------
# Helpers de fixture
# ---------------------------------------------------------------------------

def _make_cost(
    product_id: str | None,
    amount: str,
    allocation_method: AllocationMethod,
    category: CostCategory = CostCategory.INPUTS,
):
    """Constrói objeto mínimo com interface HasCost para as funções de cálculo."""
    from datetime import date

    from coopera.domain.entities import ProductionCost

    return ProductionCost(
        product_id=product_id,
        cost_date=date.today(),
        category=category,
        description="Teste",
        amount=Decimal(amount),
        allocation_method=allocation_method,
    )


# ---------------------------------------------------------------------------
# calculate_direct_costs_by_product
# ---------------------------------------------------------------------------

class TestDirectCostsByProduct:
    def test_soma_custos_diretos_do_produto(self):
        costs = [
            _make_cost("P1", "100.00", AllocationMethod.DIRECT),
            _make_cost("P1", "50.00", AllocationMethod.DIRECT),
            _make_cost("P2", "200.00", AllocationMethod.DIRECT),
            _make_cost(None, "80.00", AllocationMethod.PROPORTIONAL),
        ]
        result = calculate_direct_costs_by_product(costs, "P1")
        assert result == Decimal("150.00")

    def test_produto_sem_custos_retorna_zero(self):
        costs = [_make_cost("P2", "100.00", AllocationMethod.DIRECT)]
        assert calculate_direct_costs_by_product(costs, "P_NOVO") == Decimal("0.00")

    def test_lista_vazia_retorna_zero(self):
        assert calculate_direct_costs_by_product([], "P1") == Decimal("0.00")

    def test_nao_conta_custos_indiretos(self):
        costs = [
            _make_cost("P1", "100.00", AllocationMethod.DIRECT),
            _make_cost(None, "999.00", AllocationMethod.PROPORTIONAL),
        ]
        assert calculate_direct_costs_by_product(costs, "P1") == Decimal("100.00")

    def test_custo_direto_fracao_centavo_rejeitado_a03(self):
        """A03: Custo direto com frações de centavo rejeitado com ValueError sem arredondamento silencioso."""
        costs = [_make_cost("P1", "100.555", AllocationMethod.DIRECT)]
        with pytest.raises(ValueError, match="frações de centavo"):
            calculate_direct_costs_by_product(costs, "P1")


# ---------------------------------------------------------------------------
# calculate_allocated_indirect_cost
# ---------------------------------------------------------------------------

class TestAllocatedIndirectCost:
    def test_rateio_proporcional_pela_receita(self):
        revenues = {"P1": Decimal("600.00"), "P2": Decimal("400.00")}
        total_indirect = Decimal("200.00")
        # P1 = 60% da receita → 120,00 de indireto
        result = calculate_allocated_indirect_cost("P1", total_indirect, revenues)
        assert result == Decimal("120.00")

    def test_produto_sem_receita_recebe_zero(self):
        revenues = {"P1": Decimal("1000.00")}
        result = calculate_allocated_indirect_cost("P2", Decimal("500.00"), revenues)
        assert result == Decimal("0.00")

    def test_receita_total_zero_nao_divide_por_zero(self):
        revenues = {"P1": Decimal("0.00")}
        result = calculate_allocated_indirect_cost("P1", Decimal("100.00"), revenues)
        assert result == Decimal("0.00")

    def test_rateio_100_porcento(self):
        revenues = {"P1": Decimal("500.00")}
        result = calculate_allocated_indirect_cost("P1", Decimal("300.00"), revenues)
        assert result == Decimal("300.00")

    def test_fin01_a_tres_receitas_iguais_cinco_centavos(self):
        """FIN01-A: 0,05 entre 3 receitas iguais P1/P2/P3 -> 0,02 / 0,02 / 0,01. Soma = 0,05."""
        revenues = {
            "P1": Decimal("100.00"),
            "P2": Decimal("100.00"),
            "P3": Decimal("100.00"),
        }
        res = calculate_allocated_indirect_costs_global(Decimal("0.05"), revenues)
        assert res.allocated_by_product["P1"] == Decimal("0.02")
        assert res.allocated_by_product["P2"] == Decimal("0.02")
        assert res.allocated_by_product["P3"] == Decimal("0.01")
        assert sum(res.allocated_by_product.values()) == Decimal("0.05")
        assert res.unallocated_indirect == Decimal("0.00")
        assert (
            sum(res.allocated_by_product.values()) + res.unallocated_indirect
            == res.total_indirect
        )

    def test_fin01_b_ordens_de_iteracao_permutadas_id_deterministico(self):
        """FIN01-B: Mesmo conjunto em 3 ordens de iteração -> Alocação idêntica por ID."""
        r1 = {"P1": Decimal("100.00"), "P2": Decimal("100.00"), "P3": Decimal("100.00")}
        r2 = {"P3": Decimal("100.00"), "P1": Decimal("100.00"), "P2": Decimal("100.00")}
        r3 = {"P2": Decimal("100.00"), "P3": Decimal("100.00"), "P1": Decimal("100.00")}
        res1 = calculate_allocated_indirect_costs_global(Decimal("0.05"), r1)
        res2 = calculate_allocated_indirect_costs_global(Decimal("0.05"), r2)
        res3 = calculate_allocated_indirect_costs_global(Decimal("0.05"), r3)
        assert res1.allocated_by_product == res2.allocated_by_product == res3.allocated_by_product

    def test_fin01_c_sem_receita_elegivel_retencao_nao_alocado(self):
        """FIN01-C: 0,04 sem receita elegível -> Alocado=0,00, Não alocado=0,04."""
        revenues = {"P1": Decimal("0.00"), "P2": Decimal("0.00")}
        res = calculate_allocated_indirect_costs_global(Decimal("0.04"), revenues)
        assert res.allocated_by_product["P1"] == Decimal("0.00")
        assert res.allocated_by_product["P2"] == Decimal("0.00")
        assert res.unallocated_indirect == Decimal("0.04")
        assert sum(res.allocated_by_product.values()) + res.unallocated_indirect == Decimal("0.04")

    def test_fin01_d_cem_produtos_conservacao_exata(self):
        """FIN01-D: Centenas de produtos e custos de centavos -> Soma exata, nenhuma parcela negativa."""
        revenues = {f"PROD_{i:03d}": Decimal(f"{10 + (i % 7)}.00") for i in range(100)}
        total_indirect = Decimal("17.83")
        res = calculate_allocated_indirect_costs_global(total_indirect, revenues)
        assert sum(res.allocated_by_product.values()) == total_indirect
        assert res.unallocated_indirect == Decimal("0.00")
        for v in res.allocated_by_product.values():
            assert v >= Decimal("0.00")

    def test_fin01_e_precisao_estrita_p03a(self):
        """FIN01-E: P03-A - Rejeição de subcentavos e não-finitos; aceitação de centavos inteiros."""
        # Aceita centavos inteiros
        assert validate_exact_cent_amount(Decimal("100.55")) == 10055
        assert validate_exact_cent_amount(Decimal("100.550")) == 10055
        assert validate_exact_cent_amount(Decimal("0.00")) == 0

        # Rejeita frações de centavo
        with pytest.raises(ValueError, match="frações de centavo"):
            validate_exact_cent_amount(Decimal("100.555"))
        with pytest.raises(ValueError, match="frações de centavo"):
            validate_exact_cent_amount(Decimal("0.005"))

        # Rejeita não finitos
        with pytest.raises(ValueError, match="finito"):
            validate_exact_cent_amount(Decimal("NaN"))
        with pytest.raises(ValueError, match="finito"):
            validate_exact_cent_amount(Decimal("Infinity"))

        # Na função de rateio:
        with pytest.raises(ValueError, match="frações de centavo"):
            calculate_allocated_indirect_costs_global(Decimal("10.555"), {"P1": Decimal("100.00")})
        with pytest.raises(ValueError, match="frações de centavo"):
            calculate_allocated_indirect_costs_global(Decimal("10.00"), {"P1": Decimal("100.555")})

    def test_fin01_f_custo_indireto_negativo_rejeitado_p02(self):
        """FIN01-F: P02 - Custo indireto negativo rejeitado com ValueError."""
        with pytest.raises(ValueError, match="não pode ser negativo"):
            calculate_allocated_indirect_costs_global(Decimal("-50.00"), {"P1": Decimal("100.00")})

    def test_fin01_g_dicionario_vazio_total_nao_alocado(self):
        """FIN01-G: revenues={} -> unallocated=total, allocated={}, conciliação exata."""
        res = calculate_allocated_indirect_costs_global(Decimal("100.00"), {})
        assert res.allocated_by_product == {}
        assert res.unallocated_indirect == Decimal("100.00")
        assert res.total_indirect == Decimal("100.00")

    def test_fin01_h_receita_positiva_e_negativa_p01(self):
        """FIN01-H: P01 - Receita positiva e negativa no mesmo período -> negativa não absorve custo."""
        revenues = {
            "P1": Decimal("200.00"),
            "P2": Decimal("-50.00"),
        }
        res = calculate_allocated_indirect_costs_global(Decimal("100.00"), revenues)
        assert res.allocated_by_product["P1"] == Decimal("100.00")
        assert res.allocated_by_product["P2"] == Decimal("0.00")
        assert res.unallocated_indirect == Decimal("0.00")
        assert sum(res.allocated_by_product.values()) == Decimal("100.00")

    def test_fin01_i_rejeicao_nan_e_snan_funcao_publica(self):
        """FIN01-A01: Chamadas públicas com NaN e sNaN produzem ValueError controlado."""
        # NaN e sNaN como total_indirect
        with pytest.raises(ValueError, match="numérico finito"):
            calculate_allocated_indirect_costs_global(
                Decimal("NaN"), {"P1": Decimal("100.00")}
            )
        with pytest.raises(ValueError, match="numérico finito"):
            calculate_allocated_indirect_costs_global(
                Decimal("sNaN"), {"P1": Decimal("100.00")}
            )
        # NaN e sNaN nas receitas por produto
        with pytest.raises(ValueError, match="numérico finito"):
            calculate_allocated_indirect_costs_global(
                Decimal("100.00"), {"P1": Decimal("NaN")}
            )
        with pytest.raises(ValueError, match="numérico finito"):
            calculate_allocated_indirect_costs_global(
                Decimal("100.00"), {"P1": Decimal("sNaN")}
            )
        # Na função wrapper retrocompatível
        with pytest.raises(ValueError, match="numérico finito"):
            calculate_allocated_indirect_cost(
                "P1", Decimal("NaN"), {"P1": Decimal("100.00")}
            )
        with pytest.raises(ValueError, match="numérico finito"):
            calculate_allocated_indirect_cost(
                "P1", Decimal("sNaN"), {"P1": Decimal("100.00")}
            )
        with pytest.raises(ValueError, match="numérico finito"):
            calculate_allocated_indirect_cost(
                "P1", Decimal("100.00"), {"P1": Decimal("sNaN")}
            )

    def test_fin01_j_arbitrary_precision_cents_as_integer_ratio(self):
        """FIN01-A02: Rejeição de subcentavos e aceitação de centavos exatos além da precisão padrão."""
        val_subcent = Decimal("1234567890123456789012345678.0001")
        # Rejeição em validate_exact_cent_amount
        with pytest.raises(ValueError, match="frações de centavo"):
            validate_exact_cent_amount(val_subcent)
        # Rejeição como total_indirect
        with pytest.raises(ValueError, match="frações de centavo"):
            calculate_allocated_indirect_costs_global(
                val_subcent, {"P1": Decimal("100.00")}
            )
        # Rejeição como receita
        with pytest.raises(ValueError, match="frações de centavo"):
            calculate_allocated_indirect_costs_global(
                Decimal("100.00"), {"P1": val_subcent}
            )

        # Aceitação de centavos exatos com 28+ dígitos
        val_exact = Decimal("1234567890123456789012345678.01")
        cents = validate_exact_cent_amount(val_exact)
        assert cents == 123456789012345678901234567801

        # Rateio com total_indirect de precisão arbitrária
        res = calculate_allocated_indirect_costs_global(
            val_exact, {"P1": Decimal("500.00")}
        )
        assert res.allocated_by_product["P1"] == val_exact
        assert res.unallocated_indirect == Decimal("0.00")
        assert res.total_indirect == val_exact

    def test_fin01_k_aritmetica_inteira_maiores_restos_conservacao(self):
        """FIN01-A02: Distribuição inteira de restos com desempate determinístico e conservação."""
        revenues = {
            "P1": Decimal("10.00"),
            "P2": Decimal("20.00"),
            "P3": Decimal("30.00"),
        }
        res = calculate_allocated_indirect_costs_global(Decimal("10.00"), revenues)
        assert res.allocated_by_product["P1"] == Decimal("1.67")
        assert res.allocated_by_product["P2"] == Decimal("3.33")
        assert res.allocated_by_product["P3"] == Decimal("5.00")
        assert sum(res.allocated_by_product.values()) == Decimal("10.00")
        assert res.unallocated_indirect == Decimal("0.00")


# ---------------------------------------------------------------------------
# calculate_unit_production_cost
# ---------------------------------------------------------------------------

class TestUnitProductionCost:
    def test_cup_basico(self):
        """CUP = 600 / 30 = 20,0000"""
        result = calculate_unit_production_cost(Decimal("600.00"), Decimal("30.000"))
        assert result == Decimal("20.0000")

    def test_quantidade_zero_retorna_zero(self):
        result = calculate_unit_production_cost(Decimal("500.00"), Decimal("0.000"))
        assert result == Decimal("0.0000")

    def test_precisao_quatro_casas(self):
        """CUP = 100 / 3 = 33,3333"""
        result = calculate_unit_production_cost(Decimal("100.00"), Decimal("3.000"))
        assert result == Decimal("33.3333")


# ---------------------------------------------------------------------------
# calculate_gross_margin
# ---------------------------------------------------------------------------

class TestGrossMargin:
    def test_margem_positiva(self):
        margin, pct = calculate_gross_margin(Decimal("1000.00"), Decimal("600.00"))
        assert margin == Decimal("400.00")
        assert pct == Decimal("40.00")

    def test_margem_negativa_prejuizo(self):
        margin, pct = calculate_gross_margin(Decimal("500.00"), Decimal("700.00"))
        assert margin == Decimal("-200.00")
        assert pct == Decimal("-40.00")

    def test_receita_zero_nao_divide_por_zero(self):
        margin, pct = calculate_gross_margin(Decimal("0.00"), Decimal("100.00"))
        assert margin == Decimal("-100.00")
        assert pct == Decimal("0.00")

    def test_sem_custos_margem_100_porcento(self):
        margin, pct = calculate_gross_margin(Decimal("200.00"), Decimal("0.00"))
        assert margin == Decimal("200.00")
        assert pct == Decimal("100.00")

    def test_usa_apenas_decimal(self):
        margin, pct = calculate_gross_margin(Decimal("1000.00"), Decimal("1000.00"))
        assert isinstance(margin, Decimal)
        assert isinstance(pct, Decimal)


# ---------------------------------------------------------------------------
# calculate_average_revenue_per_member
# ---------------------------------------------------------------------------

class TestAverageRevenuePerMember:
    def test_media_basica(self):
        result = calculate_average_revenue_per_member(Decimal("6900.00"), 69)
        assert result == Decimal("100.00")

    def test_zero_cooperados_retorna_zero(self):
        result = calculate_average_revenue_per_member(Decimal("5000.00"), 0)
        assert result == Decimal("0.00")

    def test_receita_zero_retorna_zero(self):
        result = calculate_average_revenue_per_member(Decimal("0.00"), 10)
        assert result == Decimal("0.00")


# ---------------------------------------------------------------------------
# calculate_break_even
# ---------------------------------------------------------------------------

class TestBreakEven:
    def test_pe_basico(self):
        """PE = 1000 / (50 - 30) = 50 unidades"""
        result = calculate_break_even(
            fixed_cost=Decimal("1000.00"),
            avg_sale_price=Decimal("50.00"),
            variable_unit_cost=Decimal("30.00"),
        )
        assert result == Decimal("50.0000")

    def test_preco_igual_custo_variavel_inviavel(self):
        """Margem de contribuição = 0 → PE inviável → None"""
        result = calculate_break_even(
            fixed_cost=Decimal("500.00"),
            avg_sale_price=Decimal("20.00"),
            variable_unit_cost=Decimal("20.00"),
        )
        assert result is None

    def test_preco_menor_que_custo_inviavel(self):
        result = calculate_break_even(
            fixed_cost=Decimal("500.00"),
            avg_sale_price=Decimal("15.00"),
            variable_unit_cost=Decimal("20.00"),
        )
        assert result is None

    def test_custo_fixo_zero_retorna_zero(self):
        result = calculate_break_even(
            fixed_cost=Decimal("0.00"),
            avg_sale_price=Decimal("50.00"),
            variable_unit_cost=Decimal("30.00"),
        )
        assert result == Decimal("0.0000")
