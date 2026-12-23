# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de cálculo de indicadores econômicos avançados da cooperativa.

Integra dados de vendas, produção e custos para calcular indicadores como
Custo Unitário de Produção, Margem Bruta por produto e Ponto de Equilíbrio.
Todos os cálculos são delegados às funções puras de `calculations.py`.
Nenhum indicador é persistido no banco — são calculados sob demanda.
"""

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import text

from coopera.application.code_labels import COST_CATEGORY_LABELS
from coopera.application.dtos import EconomicIndicatorsDTO, EconomicReportSummaryDTO
from coopera.application.session_context import SessionContext
from coopera.domain import calculations
from coopera.domain.calculations import (
    MonthlyCostFlow,
    _cents_to_decimal,
    calculate_allocated_indirect_costs_global,
    calculate_average_revenue_per_member,
    calculate_break_even,
    calculate_gross_margin,
    calculate_unit_production_cost,
    charge_cost_of_sold,
    validate_exact_cent_amount,
)
from coopera.domain.value_objects import CostCategory, Permission
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository
from coopera.utils.formatting import format_currency


def _join_pt(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} e {names[-1]}"


def describe_break_even_split() -> str:
    """Explica, com os nomes do cadastro de custos, o que conta como fixo e como variável no PE.

    Lida da regra em ``calculations.FIXED_COST_CATEGORIES`` (decisão "Manter e explicar", B3).
    """
    fixed = [COST_CATEGORY_LABELS[c.value] for c in CostCategory if calculations.is_fixed_cost(c)]
    variable = [COST_CATEGORY_LABELS[c.value] for c in CostCategory if not calculations.is_fixed_cost(c)]
    verb_fixed = "conta" if len(fixed) == 1 else "contam"
    verb_variable = "Conta" if len(variable) == 1 else "Contam"
    return (
        f"No Ponto de Equilíbrio, {verb_fixed} como custo fixo: {_join_pt(fixed)}. "
        f"{verb_variable} como custo variável: {_join_pt(variable)}."
    )


@dataclass(frozen=True)
class _ProductCost:
    """Custo direto de um produto separado entre o vendido no período e o que ainda não foi vendido."""

    sold: Decimal
    unsold: Decimal
    without_goods: bool  # sobrou custo, mas tudo o que havia já foi vendido


class EconomicIndicatorsService:
    """Serviço de cálculo de indicadores econômicos por produto e período.

    Fluxo de cálculo centralizado e reconciliado em `_compile_period_economic_data`:
        1. Consulta histórica read-only sem efeitos colaterais (A05).
        2. Segregação de produtos representados, soft-deleted e órfãos.
        3. Validação estrita de precisão de centavos em todas as grandezas monetárias (P03-A / A03).
        4. Rateio global determinístico de custos indiretos pelo Método dos Maiores Restos (FIN-01).
        5. Preservação de custos indiretos não alocados quando não houver receita elegível (P01).
        6. Inclusão de produtos inativos com movimentação histórica identificados como inativos (DN-01).
        7. Garantia matemática de conciliação exata em centavos em todas as invariantes globais.
    """

    def __init__(
        self,
        cost_repo: ProductionCostRepository | None = None,
        product_repo: ProductRepository | None = None,
        production_repo: ProductionRepository | None = None,
        sale_repo: SaleRepository | None = None,
        member_repo: MemberRepository | None = None,
    ):
        self.cost_repo = cost_repo or ProductionCostRepository()
        session = self.cost_repo.session
        self.product_repo = product_repo or ProductRepository(session=session)
        self.production_repo = production_repo or ProductionRepository(session=session)
        self.sale_repo = sale_repo or SaleRepository(session=session)
        self.member_repo = member_repo or MemberRepository(session=session)
        self.inventory_repo = InventoryRepository(session=session)

    def _get_active_sessions(self) -> list:
        """Coleta todas as sessões ativas dos repositórios injetados para controle de transação/autoflush."""
        sessions = []
        for repo in (
            self.cost_repo,
            self.product_repo,
            self.production_repo,
            self.sale_repo,
            self.member_repo,
        ):
            s = getattr(repo, "session", None)
            if s is not None and s not in sessions:
                sessions.append(s)
        return sessions

    # ------------------------------------------------------------------
    # Auxiliares internos
    # ------------------------------------------------------------------

    def _build_revenues_by_product(
        self,
        start_date: date | None,
        end_date: date | None,
    ) -> dict[str, Decimal]:
        """Mapeia receita de vendas confirmadas por produto no período."""
        revenues: dict[str, Decimal] = {}
        with ExitStack() as stack:
            for s in self._get_active_sessions():
                stack.enter_context(s.no_autoflush)
            sales = self.sale_repo.list_confirmed_by_date_range(start_date=start_date, end_date=end_date)
            items_by_sale = self.sale_repo.get_items_by_sale_ids([sale.id for sale in sales])
            for sale in sales:
                for item in items_by_sale.get(sale.id, []):
                    revenues[item.product_id] = (
                        revenues.get(item.product_id, Decimal("0.00")) + item.subtotal
                    )
        return revenues

    def _build_produced_quantity_by_product(
        self,
        start_date: date | None,
        end_date: date | None,
    ) -> dict[str, Decimal]:
        """Mapeia volume físico produzido por produto no período."""
        quantities: dict[str, Decimal] = {}
        with ExitStack() as stack:
            for s in self._get_active_sessions():
                stack.enter_context(s.no_autoflush)
            records = self.production_repo.list_records(start_date=start_date, end_date=end_date)
            for rec in records:
                quantities[rec.product_id] = (
                    quantities.get(rec.product_id, Decimal("0.000")) + rec.quantity
                )
        return quantities

    def _calc_avg_sale_price(
        self, product_id: str, revenue: Decimal, quantity_sold: Decimal
    ) -> Decimal:
        """Preço médio de venda = Receita / Quantidade vendida."""
        if quantity_sold <= Decimal("0.000"):
            return Decimal("0.00")
        return (revenue / quantity_sold).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def _calc_quantity_sold(
        self, product_id: str, start_date: date | None, end_date: date | None
    ) -> Decimal:
        """Quantidade física total vendida de um produto no período (apenas vendas confirmadas)."""
        total = Decimal("0.000")
        with ExitStack() as stack:
            for s in self._get_active_sessions():
                stack.enter_context(s.no_autoflush)
            sales = self.sale_repo.list_confirmed_by_date_range(start_date=start_date, end_date=end_date)
            items_by_sale = self.sale_repo.get_items_by_sale_ids([sale.id for sale in sales])
            for sale in sales:
                for item in items_by_sale.get(sale.id, []):
                    if item.product_id == product_id:
                        total += item.quantity
        return total

    def _verify_raw_cost_precision(
        self,
        session,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> None:
        """Verificação somente leitura de precisão física de custos históricos (FIN04-02 / P03-A).

        Recupera os valores físicos brutos via SQL sem o processador Numeric(12, 2) da ORM
        e valida cada registro pelo critério matemático exato de centavos inteiros (P03-A).

        Limitações de representação SQLite REAL:
            O SQLite armazena tipos reais como float de 64 bits (IEEE-754, 53 bits de mantissa).
            Valores com precisão arbitrária prévia que excederam 53 bits sofreram perda irreversível
            no momento da gravação original no SQLite. Esta verificação recupera o valor físico
            efetivamente persistido no SQLite e comprova se ele representa centavos exatos.
        """
        if session is None or not hasattr(session, "execute"):
            raise ValueError(
                "Falha de integridade: Sessão de banco de dados ausente ou inválida "
                "para a verificação física de precisão de custos (FIN04-02 / P03-A). "
                "A apuração econômica não pode prosseguir sem a validação obrigatória."
            )

        sql = text("""
            SELECT id, description, amount, typeof(amount)
            FROM production_costs
            WHERE deleted_at IS NULL
              AND (:start_date IS NULL OR cost_date >= :start_date)
              AND (:end_date IS NULL OR cost_date <= :end_date)
        """)
        params = {
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
        }
        rows = session.execute(sql, params).fetchall()
        violations = []
        for cid, desc, raw_val, col_type in rows:
            if raw_val is None:
                violations.append(f"ID '{cid}' ({desc}): valor nulo")
                continue
            try:
                # Converte representação física bruta (str, float ou int) para Decimal
                d_val = Decimal(str(raw_val))
                validate_exact_cent_amount(
                    d_val,
                    f"Custo ID '{cid}' ({desc})",
                )
            except (ValueError, TypeError, InvalidOperation) as err:
                violations.append(
                    f"ID '{cid}' ({desc}): valor físico {raw_val!r} (tipo {col_type}) incompatível com P03-A: {err}"
                )

        if violations:
            raise ValueError(
                f"Violação de P03-A: Detectados {len(violations)} custos históricos com frações de centavo "
                f"ou representação física incompatível no banco de dados:\n"
                + "\n".join(f"  • {v}" for v in violations)
            )

    def _split_direct_costs(
        self, start_date: date | None, end_date: date | None, represented: dict, sales, items_by_sale, records, costs
    ) -> tuple[dict[str, _ProductCost], set[str]]:
        """Separa o custo direto de cada produto, mês a mês, do primeiro registro até ``end_date``.

        Devolve também os produtos com unidades misturadas, para os quais não há como separar. A colheita e a
        entrega dela são registros da mesma mercadoria: vale a maior das duas somas, nunca as duas juntas.
        """
        if start_date is not None:  # os meses anteriores dizem quanto custo ainda restava
            sales = self.sale_repo.list_confirmed_by_date_range(start_date=None, end_date=end_date)
            items_by_sale = self.sale_repo.get_items_by_sale_ids([sale.id for sale in sales])
            records = self.production_repo.list_records(start_date=None, end_date=end_date)
            costs = self.cost_repo.list_all(start_date=None, end_date=end_date)

        mixed: set[str] = set()
        flows: dict[str, dict[tuple[int, int], MonthlyCostFlow]] = {}
        harvested: dict[str, dict[tuple[int, int], Decimal]] = {}
        arrived: dict[str, dict[tuple[int, int], Decimal]] = {}
        before_start: dict[str, Decimal] = {}  # vendido no mês do início, mas antes do período

        def flow(p_id: str, day: date) -> MonthlyCostFlow:
            return flows.setdefault(p_id, {}).setdefault((day.year, day.month), MonthlyCostFlow())

        def same_unit(p_id: str, unit: str | None) -> bool:
            product = represented.get(p_id)
            if product and (unit or "").strip().casefold() != product.default_unit.strip().casefold():
                mixed.add(p_id)
                return False
            return True

        def add(target: dict, p_id: str, day: date, quantity: Decimal) -> None:
            flow(p_id, day)
            months = target.setdefault(p_id, {})
            months[day.year, day.month] = months.get((day.year, day.month), Decimal(0)) + quantity

        for sale in sales:
            for item in items_by_sale.get(sale.id, []):
                if same_unit(item.product_id, item.unit):
                    flow(item.product_id, sale.sale_date).sold += item.quantity
                    if start_date and sale.sale_date < start_date and (
                        (sale.sale_date.year, sale.sale_date.month) == (start_date.year, start_date.month)
                    ):
                        before_start[item.product_id] = before_start.get(item.product_id, Decimal(0)) + item.quantity
        for rec in records:
            if same_unit(rec.product_id, rec.unit):
                add(harvested, rec.product_id, rec.production_date, rec.quantity)
        for p_id, unit, day, quantity in self.inventory_repo.list_arrivals(end_date):
            if same_unit(p_id, unit):
                add(arrived, p_id, day, quantity)
        for p_id, unit, day, quantity in self.inventory_repo.list_sale_returns(end_date):
            if same_unit(p_id, unit):  # fica fora do "maior das duas": não é colheita, é produto que voltou
                flow(p_id, day).available += quantity
        for cost in costs:
            method = getattr(cost.allocation_method, "value", cost.allocation_method)
            if method == "DIRECT" and cost.product_id:
                cents = validate_exact_cent_amount(cost.amount, f"Custo direto '{cost.description}'")
                flow(cost.product_id, cost.cost_date).cost += _cents_to_decimal(cents)

        first = (start_date.year, start_date.month) if start_date else (0, 0)
        result: dict[str, _ProductCost] = {}
        for p_id, by_month in flows.items():
            harvest_total = arrival_total = known = Decimal(0)
            for key in sorted(by_month):
                harvest_total += harvested.get(p_id, {}).get(key, Decimal(0))
                arrival_total += arrived.get(p_id, {}).get(key, Decimal(0))
                by_month[key].available += max(harvest_total, arrival_total) - known
                known = max(harvest_total, arrival_total)
            left, quantity = charge_cost_of_sold(by_month[key] for key in sorted(by_month))
            sold = sum((month.charged for key, month in by_month.items() if key >= first), Decimal("0.00"))
            if p_id in before_start:  # período que começa no meio do mês: tira a parte vendida antes dele
                month = by_month[first]
                sold -= (month.charged * before_start[p_id] / month.sold).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            result[p_id] = _ProductCost(
                sold=sold,
                unsold=left,
                without_goods=left > 0 and quantity <= 0 and any(month.sold > 0 for month in by_month.values()),
            )
        return result, mixed

    # ------------------------------------------------------------------
    # Engine Central de Apuração Econômica Reconciliada
    # ------------------------------------------------------------------

    def _compile_period_economic_data(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> EconomicReportSummaryDTO:
        """Engine central de apuração e reconciliação econômica por período.

        Executada de forma estritamente somente leitura (A05) e sem autoflush (FIN04-01).
        """
        with ExitStack() as stack:
            for s in self._get_active_sessions():
                stack.enter_context(s.no_autoflush)

            # FIN04-02: Verificação somente leitura da precisão física de custos no banco (P03-A)
            # Executada antes da leitura ORM para impedir que Numeric(12, 2) quantize/mascare subcentavos
            # e desde o começo: a margem usa o custo acumulado até o fim do período.
            self._verify_raw_cost_precision(self.cost_repo.session, end_date=end_date)

            reconciliation_notes: list[str] = []

            # 1. Catálogo histórico de produtos (consulta read-only, sem semear produtos)
            catalog = self.product_repo.list_all_historical(include_deleted=True)
            represented_products = [p for p in catalog if p.deleted_at is None]
            represented_map = {p.id: p for p in represented_products}
            soft_deleted_map = {p.id: p for p in catalog if p.deleted_at is not None}

            # 2. Vendas confirmadas no período (classificadas em centavos)
            represented_rev_cents: dict[str, int] = dict.fromkeys(represented_map, 0)
            soft_deleted_rev_cents: dict[str, int] = dict.fromkeys(soft_deleted_map, 0)
            orphan_rev_cents: int = 0
            orphan_product_ids: set[str] = set()
            orphan_negative_rev_detected: bool = False
            quantity_sold_by_product: dict[str, Decimal] = {}
            sale_unit_pending: set[str] = set()

            sales = self.sale_repo.list_confirmed_by_date_range(start_date=start_date, end_date=end_date)
            items_by_sale = self.sale_repo.get_items_by_sale_ids([sale.id for sale in sales])
            for sale in sales:
                for item in items_by_sale.get(sale.id, []):
                    p_id = item.product_id
                    subtotal_cents = validate_exact_cent_amount(
                        item.subtotal, f"Subtotal do item de venda '{item.id}'"
                    )
                    product = represented_map.get(p_id)
                    if product and (item.unit or "").strip().casefold() != product.default_unit.strip().casefold():
                        sale_unit_pending.add(p_id)
                    else:
                        quantity_sold_by_product[p_id] = (
                            quantity_sold_by_product.get(p_id, Decimal("0.000")) + item.quantity
                        )

                    if p_id in represented_map:
                        represented_rev_cents[p_id] += subtotal_cents
                    elif p_id in soft_deleted_map:
                        soft_deleted_rev_cents[p_id] += subtotal_cents
                    else:
                        orphan_rev_cents += subtotal_cents
                        orphan_product_ids.add(p_id)
                        if subtotal_cents < 0:
                            orphan_negative_rev_detected = True

            # 3. Custos de produção no período (classificados em centavos com validação P03-A)
            all_costs = self.cost_repo.list_all(start_date=start_date, end_date=end_date)

            represented_direct_cents: dict[str, int] = dict.fromkeys(represented_map, 0)
            # Parte dos custos diretos de cada produto cuja categoria conta como fixa no PE (B3).
            represented_fixed_direct_cents: dict[str, int] = dict.fromkeys(represented_map, 0)
            soft_deleted_direct_by_product: dict[str, int] = dict.fromkeys(soft_deleted_map, 0)
            orphan_direct_cents: int = 0
            indirect_cents_total: int = 0

            for c in all_costs:
                alloc = getattr(c, "allocation_method", "")
                val = alloc.value if hasattr(alloc, "value") else str(alloc)
                if val == "DIRECT":
                    # Cumprir A03: validar centavos exatos de cada custo direto (P03-A)
                    c_cents = validate_exact_cent_amount(
                        c.amount,
                        f"Custo direto '{getattr(c, 'description', getattr(c, 'id', ''))}'",
                    )
                    p_id = c.product_id
                    if p_id and p_id in represented_map:
                        represented_direct_cents[p_id] += c_cents
                        if calculations.is_fixed_cost(c.category):
                            represented_fixed_direct_cents[p_id] += c_cents
                    elif p_id and p_id in soft_deleted_map:
                        soft_deleted_direct_by_product[p_id] += c_cents
                    else:
                        orphan_direct_cents += c_cents
                        if p_id:
                            orphan_product_ids.add(p_id)
                elif val == "PROPORTIONAL":
                    # Cumprir FIN04-02: validar centavos exatos de cada custo indireto (P03-A)
                    c_cents = validate_exact_cent_amount(
                        c.amount,
                        f"Custo indireto '{getattr(c, 'description', getattr(c, 'id', ''))}'",
                    )
                    indirect_cents_total += c_cents

            soft_deleted_direct_cents = sum(soft_deleted_direct_by_product.values())
            total_indirect = _cents_to_decimal(indirect_cents_total)

            # 4. Volume físico produzido no período
            produced_qty_by_product: dict[str, Decimal] = {}
            records = self.production_repo.list_records(start_date=start_date, end_date=end_date)
            production_unit_pending: set[str] = set()
            for rec in records:
                product = represented_map.get(rec.product_id)
                if product and (rec.unit or "").strip().casefold() != product.default_unit.strip().casefold():
                    production_unit_pending.add(rec.product_id)
                    continue
                produced_qty_by_product[rec.product_id] = (
                    produced_qty_by_product.get(rec.product_id, Decimal("0.000")) + rec.quantity
                )

            # 5. Base de rateio global de custos indiretos
            revenues_for_allocation: dict[str, Decimal] = {}
            for p_id, r_cents in represented_rev_cents.items():
                if r_cents != 0:
                    revenues_for_allocation[p_id] = _cents_to_decimal(r_cents)
            for p_id, r_cents in soft_deleted_rev_cents.items():
                if r_cents != 0:
                    revenues_for_allocation[p_id] = _cents_to_decimal(r_cents)

            allocation_result = calculate_allocated_indirect_costs_global(
                total_indirect, revenues_for_allocation
            )

            represented_alloc_indirect_cents: dict[str, int] = {}
            soft_deleted_alloc_indirect_cents = 0

            for p_id, alloc_dec in allocation_result.allocated_by_product.items():
                alloc_cents = validate_exact_cent_amount(alloc_dec)
                if p_id in represented_map:
                    represented_alloc_indirect_cents[p_id] = alloc_cents
                elif p_id in soft_deleted_map:
                    soft_deleted_alloc_indirect_cents += alloc_cents

            unallocated_indirect_cents = validate_exact_cent_amount(
                allocation_result.unallocated_indirect
            )

            # 5b. Custo do que foi vendido: vai com o produto para o mês da venda
            split, mixed_units = self._split_direct_costs(
                start_date, end_date, represented_map, sales, items_by_sale, records, all_costs
            )
            sold_direct_cents: dict[str, int] = {}
            unsold_cents: dict[str, int] = {}
            for p_id in (*represented_map, *soft_deleted_map):
                if p_id in mixed_units:
                    # Sem unidade comparável não dá para separar vendido de guardado: desconta o custo inteiro.
                    sold_direct_cents[p_id] = represented_direct_cents[p_id]
                    unsold_cents[p_id] = 0
                    if represented_direct_cents[p_id] or represented_rev_cents[p_id]:
                        reconciliation_notes.append(
                            f"{represented_map[p_id].name}: há registros em unidades diferentes ou sem unidade. A "
                            "margem descontou o custo lançado no período, vendido ou não, e pode não bater com a dos "
                            "outros meses. Revise as unidades."
                        )
                    continue
                part = split.get(p_id, _ProductCost(Decimal(0), Decimal(0), without_goods=False))
                sold_direct_cents[p_id] = validate_exact_cent_amount(part.sold)
                unsold_cents[p_id] = validate_exact_cent_amount(part.unsold)
                if part.without_goods and p_id in represented_map:
                    reconciliation_notes.append(
                        f"{represented_map[p_id].name}: há {format_currency(part.unsold)} de custo sem produto para "
                        "vender. Se for da próxima safra, está certo. Se for de produto já vendido, corrija a data do "
                        "custo para o mês da venda."
                    )

            # 6. Construção dos indicadores dos produtos representados
            indicators: list[EconomicIndicatorsDTO] = []
            for p_id, product in represented_map.items():
                r_cents = represented_rev_cents.get(p_id, 0)
                d_cents = represented_direct_cents.get(p_id, 0)
                ind_cents = represented_alloc_indirect_cents.get(p_id, 0)
                prod_qty = produced_qty_by_product.get(p_id, Decimal("0.000"))

                # DN-01 (FIN04-05): Produto inativo entra na grade se teve receita de vendas ou custos diretos no período.
                # Produção física isolada não basta.
                if not product.is_active and r_cents == 0 and d_cents == 0:
                    continue

                rev_dec = _cents_to_decimal(r_cents)
                dir_dec = _cents_to_decimal(d_cents)
                ind_dec = _cents_to_decimal(ind_cents)
                tot_cost_dec = _cents_to_decimal(d_cents + ind_cents)

                # Sem colheita não existe custo por unidade: dizer "R$ 0,0000/kg" esconderia o custo.
                no_harvest = prod_qty == 0 and p_id not in production_unit_pending
                cup = (
                    None
                    if no_harvest or p_id in production_unit_pending
                    else calculate_unit_production_cost(tot_cost_dec, prod_qty)
                )
                margin, margin_pct = calculate_gross_margin(
                    rev_dec, _cents_to_decimal(sold_direct_cents[p_id] + ind_cents)
                )

                # Cálculo de Ponto de Equilíbrio (PE)
                # Fixo = custos diretos de categoria fixa + rateio indireto; variável = o resto dos
                # diretos. Cada custo entra num lado só (antes um "Custo Indireto" lançado direto no
                # produto entrava nos dois e inflava o PE).
                fixed_direct_cents = represented_fixed_direct_cents.get(p_id, 0)
                fixed_cost_total = _cents_to_decimal(fixed_direct_cents + ind_cents)
                qty_sold = quantity_sold_by_product.get(p_id, Decimal("0.000"))
                # Preço e custo por unidade entram sem arredondar: arredondar no meio da conta mudava o PE
                # (M8, 22/12/2026: 149.253,731 kg no lugar de 150.000).
                avg_price = rev_dec / qty_sold if qty_sold > 0 else Decimal("0.00")
                variable_cost_total = _cents_to_decimal(d_cents - fixed_direct_cents)
                variable_cup = variable_cost_total / prod_qty if prod_qty > 0 else Decimal("0.00")
                unit_review = p_id in sale_unit_pending or p_id in production_unit_pending
                # Sem preço médio ou sem custo variável por unidade não há conta a fazer, e "Inviável"
                # acusaria um prejuízo que não foi medido.
                pe_note = ""
                if qty_sold == 0:
                    pe_note = "Sem venda"
                elif no_harvest and variable_cost_total > 0:
                    pe_note = "Sem colheita"
                pe = (
                    None
                    if unit_review or pe_note
                    else calculate_break_even(fixed_cost_total, avg_price, variable_cup)
                )

                dto = EconomicIndicatorsDTO(
                    product_id=p_id,
                    product_name=product.name,
                    product_unit=product.default_unit,
                    revenue=rev_dec,
                    direct_cost=dir_dec,
                    allocated_indirect_cost=ind_dec,
                    total_cost=tot_cost_dec,
                    produced_quantity=None if p_id in production_unit_pending else prod_qty,
                    unit_production_cost=cup,
                    gross_margin=margin,
                    gross_margin_pct=margin_pct,
                    break_even=pe,
                    break_even_unit_pending=unit_review,
                    unit_cost_note="Sem colheita" if no_harvest else "",
                    break_even_note=pe_note,
                    unsold_cost=_cents_to_decimal(unsold_cents[p_id]),
                    is_active=product.is_active,
                )
                indicators.append(dto)

            # Ordenação por margem bruta decrescente
            indicators.sort(key=lambda x: x.gross_margin, reverse=True)

            # 7. Consolidação dos Somatórios Globais em Centavos
            rep_rev_total_cents = sum(
                validate_exact_cent_amount(i.revenue) for i in indicators
            )
            soft_rev_total_cents = sum(soft_deleted_rev_cents.values())
            tot_rev_cents = rep_rev_total_cents + soft_rev_total_cents + orphan_rev_cents

            rep_dir_total_cents = sum(
                validate_exact_cent_amount(i.direct_cost) for i in indicators
            )
            tot_dir_cents = rep_dir_total_cents + soft_deleted_direct_cents + orphan_direct_cents

            rep_alloc_total_cents = sum(
                validate_exact_cent_amount(i.allocated_indirect_cost) for i in indicators
            )
            tot_alloc_indirect_cents = (
                rep_alloc_total_cents + soft_deleted_alloc_indirect_cents
            )

            total_economic_costs_cents = (
                tot_dir_cents + tot_alloc_indirect_cents + unallocated_indirect_cents
            )

            # Custo órfão não tem produto nem quantidade: é descontado inteiro, como os indiretos.
            global_margin_cents = tot_rev_cents - (
                sum(sold_direct_cents.values()) + orphan_direct_cents
                + tot_alloc_indirect_cents + unallocated_indirect_cents
            )

            if tot_rev_cents > 0:
                global_margin_pct = (
                    (Decimal(global_margin_cents) / Decimal(tot_rev_cents)) * Decimal(100)
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            else:
                global_margin_pct = Decimal("0.00")

            # Receita média por cooperado ativo
            active_members_count = self.member_repo.count_active()
            avg_rev_member = calculate_average_revenue_per_member(
                _cents_to_decimal(tot_rev_cents), active_members_count
            )

            # 8. Emissão de Notas de Reconciliação (FIN04-06)
            if any(r < 0 for r in represented_rev_cents.values()):
                reconciliation_notes.append(
                    "Aviso Metodológico (P01): Existem produtos na grade com receita líquida negativa no período. "
                    "Conforme homologado, receitas negativas permanecem no total global, mas não absorvem custos indiretos."
                )
            if any(r < 0 for r in soft_deleted_rev_cents.values()):
                reconciliation_notes.append(
                    "Aviso Metodológico (P01): Existem produtos excluídos (soft-deleted) com receita líquida negativa no período. "
                    "Esses valores permanecem no total global, mas não absorvem custos indiretos."
                )
            if orphan_rev_cents < 0 or orphan_negative_rev_detected:
                reconciliation_notes.append(
                    "Aviso Metodológico (P01): Foram identificadas receitas líquidas negativas em referências órfãs no período. "
                    "Esses valores permanecem no total global, mas não absorvem custos indiretos."
                )

            if (
                soft_rev_total_cents != 0
                or soft_deleted_direct_cents != 0
                or soft_deleted_alloc_indirect_cents != 0
            ):
                reconciliation_notes.append(
                    f"Conciliação Histórica: Foram identificados {format_currency(_cents_to_decimal(soft_rev_total_cents))} "
                    f"em receitas, {format_currency(_cents_to_decimal(soft_deleted_direct_cents))} em custos diretos e "
                    f"{format_currency(_cents_to_decimal(soft_deleted_alloc_indirect_cents))} em custos indiretos alocados "
                    "a produtos excluídos (soft-deleted), segregados sem reativação de catálogo."
                )
            if orphan_rev_cents != 0 or orphan_direct_cents != 0:
                orphan_list = (
                    ", ".join(sorted(orphan_product_ids))
                    if orphan_product_ids
                    else "sem identificador"
                )
                reconciliation_notes.append(
                    f"Alerta de Integridade Referencial: Detectados {format_currency(_cents_to_decimal(orphan_rev_cents))} "
                    f"em receitas e {format_currency(_cents_to_decimal(orphan_direct_cents))} em custos diretos "
                    f"vinculados a referências órfãs de produtos ({orphan_list})."
                )
            if unallocated_indirect_cents > 0:
                reconciliation_notes.append(
                    f"Nota Metodológica: Custo indireto de {format_currency(_cents_to_decimal(unallocated_indirect_cents))} "
                    "mantido como não alocado devido à ausência de receitas elegíveis no período."
                )

            return EconomicReportSummaryDTO(
                indicators=indicators,
                total_revenue=_cents_to_decimal(tot_rev_cents),
                represented_revenue=_cents_to_decimal(rep_rev_total_cents),
                soft_deleted_revenue=_cents_to_decimal(soft_rev_total_cents),
                orphan_revenue=_cents_to_decimal(orphan_rev_cents),
                total_direct_costs=_cents_to_decimal(tot_dir_cents),
                represented_direct_costs=_cents_to_decimal(rep_dir_total_cents),
                soft_deleted_direct_costs=_cents_to_decimal(soft_deleted_direct_cents),
                orphan_direct_costs=_cents_to_decimal(orphan_direct_cents),
                total_allocated_indirect=_cents_to_decimal(tot_alloc_indirect_cents),
                represented_allocated_indirect=_cents_to_decimal(rep_alloc_total_cents),
                soft_deleted_allocated_indirect=_cents_to_decimal(
                    soft_deleted_alloc_indirect_cents
                ),
                unallocated_indirect=_cents_to_decimal(unallocated_indirect_cents),
                total_economic_costs=_cents_to_decimal(total_economic_costs_cents),
                global_margin=_cents_to_decimal(global_margin_cents),
                global_margin_pct=global_margin_pct,
                average_revenue_per_member=avg_rev_member,
                reconciliation_notes=reconciliation_notes,
                unsold_cost=_cents_to_decimal(sum(unsold_cents.values())),
            )

    # ------------------------------------------------------------------
    # API Pública
    # ------------------------------------------------------------------

    def _require_economic_read_permission(self) -> None:
        SessionContext.require_any_permission(
            Permission.COSTS_READ,
            Permission.FINANCE_READ,
            Permission.REPORT_VIEW,
        )

    def get_economic_report_summary(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> EconomicReportSummaryDTO:
        """Retorna a consolidação econômica reconciliada do período."""
        self._require_economic_read_permission()
        return self._compile_period_economic_data(start_date=start_date, end_date=end_date)

    def get_indicators_by_product(
        self,
        product_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> EconomicIndicatorsDTO | None:
        """Calcula todos os indicadores econômicos de um produto no período."""
        self._require_economic_read_permission()
        summary = self._compile_period_economic_data(start_date=start_date, end_date=end_date)
        for ind in summary.indicators:
            if ind.product_id == product_id:
                return ind

        with ExitStack() as stack:
            for s in self._get_active_sessions():
                stack.enter_context(s.no_autoflush)
            product = self.product_repo.get_by_id(product_id, include_deleted=False)
            if product:
                return EconomicIndicatorsDTO(
                    product_id=product.id,
                    product_name=product.name,
                    product_unit=product.default_unit,
                    revenue=Decimal("0.00"),
                    direct_cost=Decimal("0.00"),
                    allocated_indirect_cost=Decimal("0.00"),
                    total_cost=Decimal("0.00"),
                    produced_quantity=Decimal("0.000"),
                    unit_production_cost=None,
                    unit_cost_note="Sem colheita",
                    break_even_note="Sem venda",
                    gross_margin=Decimal("0.00"),
                    gross_margin_pct=Decimal("0.00"),
                    break_even=None,
                    is_active=product.is_active,
                )
        return None

    def get_all_products_indicators(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[EconomicIndicatorsDTO]:
        """Calcula indicadores para todos os produtos representados no período."""
        self._require_economic_read_permission()
        summary = self._compile_period_economic_data(start_date=start_date, end_date=end_date)
        return summary.indicators

    def get_average_revenue_per_member(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> Decimal:
        """Calcula a receita média por cooperado ativo no período."""
        self._require_economic_read_permission()
        summary = self._compile_period_economic_data(start_date=start_date, end_date=end_date)
        return summary.average_revenue_per_member

    def get_top_products_by_margin(
        self,
        n: int = 3,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[EconomicIndicatorsDTO]:
        """Retorna os N produtos com maior margem bruta no período."""
        self._require_economic_read_permission()
        all_ind = self.get_all_products_indicators(start_date=start_date, end_date=end_date)
        return all_ind[:n]
