# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de geração e renderização de relatórios gerenciais formais em PDF.

Produz documentos no formato A4 com padrão visual institucional, sumários executivos,
tabelas detalhadas e seções para assinaturas de dirigentes e membros do conselho fiscal.
"""

import html
from collections import Counter
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

from coopera.application import code_labels
from coopera.application.dtos import cash_type_label, classify_economic_status, refunds_note
from coopera.application.economic_indicators_service import EconomicIndicatorsService
from coopera.application.export_service import ExportService, validate_safe_export_path
from coopera.application.member_account_service import MemberAccountService
from coopera.application.member_privacy import one_cpf_check, visible_cpf
from coopera.application.ports.pdf_renderer import KEEP_TOGETHER_HTML, PdfRendererProtocol
from coopera.application.pseudonymization_service import PseudonymizationService, community_key
from coopera.application.receiving_service import ReceivingService
from coopera.application.session_context import SessionContext
from coopera.application.title_service import mask_private_cash
from coopera.config import config
from coopera.domain.calculations import _cents_to_decimal, validate_exact_cent_amount
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import ContributionAssessmentStatus, Permission, TransactionType
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.infrastructure.repositories.cost_repo import ProductionCostRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.infrastructure.repositories.product_repo import ProductRepository
from coopera.infrastructure.repositories.production_repo import ProductionRepository
from coopera.infrastructure.repositories.sale_repo import SaleRepository
from coopera.utils.formatting import (
    NO_CATEGORY_LABEL,
    format_cpf,
    format_currency,
    format_date,
    format_local_datetime,
    format_member_display,
    plural,
)

# Inc 173: comunidade com menos cooperados que isto sai agrupada no extrator científico.
MIN_COMMUNITY_MEMBERS = 5
SMALL_COMMUNITIES_LABEL = "COMUNIDADE-OUTRAS"


def _format_ptbr_decimal(value: Decimal, decimals: int) -> str:
    """Formata apenas o valor numérico no padrão pt-BR (milhar '.' e decimal ',')."""
    formatted = f"{value:,.{decimals}f}"
    integer_part, decimal_part = formatted.split(".")
    return f"{integer_part.replace(',', '.')},{decimal_part}"


def _unit_name(unit: str | None) -> str:
    """Unidade como na tela Produção (sum_production_by_unit): "KG" e "kg" são a mesma (B5)."""
    return (unit or "").strip().lower() or "un."


def _add_scaled_quantity(
    acc: tuple[int, int], val: Decimal | str | float
) -> tuple[int, int]:
    """Soma duas grandezas decimais em aritmética inteira exata sem depender do contexto decimal."""
    if not isinstance(val, Decimal):
        val = Decimal(str(val))
    if not val.is_finite():
        raise ValueError(f"Quantidade deve ser um valor numérico finito (recebido: {val})")

    t = val.as_tuple()
    exp = t.exponent
    if not isinstance(exp, int):
        raise ValueError(f"Quantidade deve ser um valor numérico finito (recebido: {val})")
    digits = t.digits
    v_mantissa = int("".join(str(d) for d in digits)) if digits else 0
    if t.sign:
        v_mantissa = -v_mantissa
    if exp >= 0:
        v_mantissa *= 10**exp
        v_scale = 0
    else:
        v_scale = -exp

    m_acc, s_acc = acc
    common_scale = max(s_acc, v_scale)
    scaled_m_acc = m_acc * (10 ** (common_scale - s_acc))
    scaled_v_m = v_mantissa * (10 ** (common_scale - v_scale))
    return (scaled_m_acc + scaled_v_m, common_scale)


def _format_quantity(val: Decimal | tuple[int, int] | float | str | None) -> str:
    """Formata quantidade física no padrão pt-BR sem arredondamentos ou dependência de contexto Decimal."""
    if val is None:
        return "0,00"

    if isinstance(val, tuple):
        mantissa, scale = val
    else:
        if not isinstance(val, Decimal):
            val = Decimal(str(val))
        if not val.is_finite():
            raise ValueError(f"Quantidade deve ser um valor numérico finito (recebido: {val})")

        t = val.as_tuple()
        exp = t.exponent
        if not isinstance(exp, int):
            raise ValueError(f"Quantidade deve ser um valor numérico finito (recebido: {val})")
        digits = t.digits
        mantissa = int("".join(str(d) for d in digits)) if digits else 0
        if t.sign:
            mantissa = -mantissa
        if exp >= 0:
            mantissa *= 10**exp
            scale = 0
        else:
            scale = -exp

    sign = "-" if mantissa < 0 else ""
    abs_m = abs(mantissa)
    if scale > 0:
        q, r = divmod(abs_m, 10**scale)
        frac_str = f"{r:0{scale}d}"
    else:
        q = abs_m
        frac_str = ""

    trimmed = frac_str.rstrip("0")
    if len(trimmed) < 2:
        trimmed = frac_str[:2].ljust(2, "0")

    int_fmt = f"{q:,}".replace(",", ".")
    return f"{sign}{int_fmt},{trimmed}"


def _neutral_row_order(row: list[object]) -> tuple[str, ...]:
    """Chave de ordenação feita só com o que já está na linha da base analítica (Inc 165).

    N01 da 3ª auditoria independente: a ordem das linhas não pode carregar o que a planilha
    esconde (ordem alfabética do nome civil, dia exato do registro).
    """
    return tuple("" if cell is None else str(cell) for cell in row)


MAX_TABLE_ROWS = 400


def _long_table_html(columns: Sequence[tuple[str, str, int]], rows: Sequence[str], empty_text: str) -> str:
    """Tabela de lançamentos do PDF, em blocos seguidos de até ``MAX_TABLE_ROWS`` linhas.

    O Qt percorre a tabela inteira ao desenhar cada página: num ano com 6.000 lançamentos, o relatório
    levava 13 s. ``columns``: título, alinhamento e largura (%). A largura só é fixada quando há mais de um
    bloco, para as colunas de todos eles ficarem alinhadas.
    """
    split = len(rows) > MAX_TABLE_ROWS
    headers = "".join(
        f'<th align="{align}"{f' width="{width}%"' if split else ""} style="padding: 6px; font-size: 8.5pt;">{label}</th>'
        for label, align, width in columns
    )
    nothing = (
        f'<tr><td colspan="{len(columns)}" align="center" style="padding: 12px; font-size: 9pt; color: #64748B;">'
        f"{empty_text}</td></tr>"
    )
    blocks = [
        "".join(rows[start:start + MAX_TABLE_ROWS]) for start in range(0, len(rows), MAX_TABLE_ROWS)
    ] or [nothing]
    return "".join(
        '<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif;">'
        f'<thead><tr style="background-color: #075E3B; color: #FFFFFF;">{headers}</tr></thead><tbody>{block}</tbody></table>'
        for block in blocks
    )


class ReportService:
    """Consolida e renderiza relatórios gerenciais formais em PDF e exportações de dados."""

    def __init__(
        self,
        coop_repo: CooperativeRepository | None = None,
        member_repo: MemberRepository | None = None,
        finance_repo: FinanceRepository | None = None,
        production_repo: ProductionRepository | None = None,
        sale_repo: SaleRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        cost_repo: ProductionCostRepository | None = None,
        product_repo: ProductRepository | None = None,
        buyer_repo: BuyerRepository | None = None,
        pdf_renderer: PdfRendererProtocol | None = None,
    ):
        self._coop_repo = coop_repo or CooperativeRepository()
        session = self._coop_repo.session
        self._member_repo = member_repo or MemberRepository(session=session)
        self._finance_repo = finance_repo or FinanceRepository(session=session)
        self._production_repo = production_repo or ProductionRepository(session=session)
        self._sale_repo = sale_repo or SaleRepository(session=session)
        self._inventory_repo = inventory_repo or InventoryRepository(session=session)
        self._cost_repo = cost_repo or ProductionCostRepository(session=session)
        self._product_repo = product_repo or ProductRepository(session=session)
        self._buyer_repo = buyer_repo or BuyerRepository(session=session)

        if pdf_renderer is not None:
            self.pdf_renderer = pdf_renderer
        else:
            try:
                from coopera.infrastructure.reports.pyside_pdf_renderer import PySidePdfRenderer
                self.pdf_renderer = PySidePdfRenderer()
            except ImportError:
                self.pdf_renderer = None

        self._economic_service = EconomicIndicatorsService(
            cost_repo=self._cost_repo,
            product_repo=self._product_repo,
            production_repo=self._production_repo,
            sale_repo=self._sale_repo,
            member_repo=self._member_repo,
        )

    # ------------------------------------------------------------------
    # Renderizador Base PDF
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_safe_output_path(output_path: str | Path, *, allowed_base_dir: Path | None = None) -> Path:
        """Bloqueia Path Traversal, bytes nulos e sobrescrita de arquivos internos do COOPERA."""
        return validate_safe_export_path(output_path, allowed_base_dir=allowed_base_dir)

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        """Renderiza conteúdo HTML estilizado em arquivo PDF nativo através do adapter configurado."""
        safe_path = self._validate_safe_output_path(output_path)
        if self.pdf_renderer is not None:
            return self.pdf_renderer.render_html_to_pdf(html_content, safe_path)

        try:
            from coopera.infrastructure.reports.pyside_pdf_renderer import PySidePdfRenderer
            return PySidePdfRenderer().render_html_to_pdf(html_content, safe_path)
        except ImportError as exc:
            raise RuntimeError(
                "Nenhum motor de renderização de PDF (PdfRendererProtocol) está disponível ou configurado."
            ) from exc

    @one_cpf_check()
    def _build_member_display_map(self) -> dict[str, str]:
        """Constrói mapa member_id -> nome formatado diferenciando homônimos e exibindo [código interno]."""
        all_members = self._member_repo.list_all(include_inactive=True)
        name_counts: dict[str, int] = {}
        for m in all_members:
            key = (m.name or "").strip().lower()
            name_counts[key] = name_counts.get(key, 0) + 1
        return {
            m.id: format_member_display(
                m.name,
                m.internal_code,
                visible_cpf(m.cpf),
                m.community,
                is_homonym=name_counts.get((m.name or "").strip().lower(), 0) > 1,
            )
            for m in all_members
        }

    def _get_coop_header_html(self, title: str, subtitle: str) -> str:
        coop = self._coop_repo.get_current()
        coop_name = coop.trade_name or coop.legal_name if coop else config.default_cooperative_name
        doc_num = f"CNPJ: {coop.cnpj}" if coop and coop.cnpj else "Cooperativa de Trabalho Agroextrativista"
        if coop and coop.city and coop.state:
            city = f"{coop.city}/{coop.state}"
        elif coop and coop.city:
            city = coop.city
        elif coop and coop.state:
            city = coop.state
        else:
            city = "Localidade não configurada"

        safe_coop_name = html.escape(str(coop_name), quote=True)
        safe_doc_num = html.escape(str(doc_num), quote=True)
        safe_city = html.escape(str(city), quote=True)
        safe_title = html.escape(str(title), quote=True)
        safe_subtitle = html.escape(str(subtitle), quote=True)
        safe_app_name = html.escape(config.app_name, quote=True)
        safe_version = html.escape(config.version, quote=True)

        return f"""
        <title>{safe_title} — {safe_app_name}</title>
        <table width="100%" cellpadding="0" cellspacing="0" style="border-bottom: 2px solid #075E3B; padding-bottom: 8px; margin-bottom: 14px;">
            <tr>
                <td width="65%" valign="top">
                    <div style="font-size: 16pt; font-weight: bold; color: #075E3B; font-family: sans-serif;">{safe_coop_name}</div>
                    <div style="font-size: 9pt; color: #334155; font-family: sans-serif;">{safe_doc_num} • {safe_city}</div>
                </td>
                <td width="35%" align="right" valign="top">
                    <!-- NEXOTIVA_LOGO -->
                    <div style="font-size: 8.5pt; color: #475569; font-family: sans-serif;">Emitido em: {date.today().strftime('%d/%m/%Y')}</div>
                    <div style="font-size: 8.5pt; color: #475569; font-family: sans-serif;">Sistema {safe_app_name} v{safe_version}</div>
                </td>
            </tr>
        </table>
        <div style="text-align: center; margin-bottom: 16px;">
            <div style="font-size: 14pt; font-weight: bold; color: #0F172A; font-family: sans-serif; text-transform: uppercase;">{safe_title}</div>
            <div style="font-size: 10pt; color: #334155; font-family: sans-serif; margin-top: 3px;">{safe_subtitle}</div>
        </div>
        """

    def _get_footer_signatures_html(self) -> str:
        safe_brand_footer = html.escape(
            f"{config.app_name} — {config.app_subtitle} · Documento gerado offline",
            quote=True,
        )
        return f"""
        <div style="margin-top: 43px;">
            {KEEP_TOGETHER_HTML}
            <table width="100%" cellpadding="0" cellspacing="0" style="font-family: sans-serif; font-size: 9pt; color: #334155;">
                <tr>
                    <td width="45%" align="center">
                        <div style="color: #64748B; letter-spacing: 0px;">______________________________</div>
                        <div style="padding-top: 4px;">
                            <b>Diretoria Executiva / Presidente</b><br>
                            Assinatura do Representante Legal
                        </div>
                    </td>
                    <td width="10%"></td>
                    <td width="45%" align="center">
                        <div style="color: #64748B; letter-spacing: 0px;">______________________________</div>
                        <div style="padding-top: 4px;">
                            <b>Conselho Fiscal / Administrativo</b><br>
                            Membro do Conselho Fiscal
                        </div>
                    </td>
                </tr>
            </table>
            <div style="text-align: center; font-size: 8.5pt; color: #475569; margin-top: 18px; font-family: sans-serif;">
                {safe_brand_footer}<br>
                Documento de prestação de contas interna da cooperativa gerado automaticamente para arquivamento e assembleia.
            </div>
        </div>
        """

    # ------------------------------------------------------------------
    # 1. Demonstrativo Financeiro em PDF
    # ------------------------------------------------------------------

    def generate_financial_statement_pdf(
        self,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
    ) -> Path:
        """Gera relatório de prestação de contas financeiras com entradas, saídas e saldo."""
        SessionContext.require_permission(Permission.REPORT_VIEW)
        transactions = mask_private_cash(  # C-03 (Inc 180)
            self._finance_repo.session,
            self._finance_repo.list_transactions(start_date=start_date, end_date=end_date),
        )
        period_label = (
            f"Período: {format_date(start_date)} até {format_date(end_date)}"
            if start_date and end_date
            else "Período: Histórico Consolidado"
        )

        totals = self._finance_repo.summarize(transactions)
        total_income, total_expense, balance = totals.income, totals.expenses, totals.balance
        refund_ids = self._finance_repo.reversal_ids()
        note = refunds_note(totals.refunds_in, totals.refunds_out)
        refunds_html = f'<div style="font-size: 8pt; margin-top: 3px;">{note}</div>' if note else ""

        if balance > Decimal("0.00"):
            bal_bg, bal_border, bal_title_color, bal_val_color = "#DCFCE7", "#15803D", "#166534", "#14532D"
        elif balance < Decimal("0.00"):
            bal_bg, bal_border, bal_title_color, bal_val_color = "#FEE2E2", "#B91C1C", "#991B1B", "#7F1D1D"
        else:
            bal_bg, bal_border, bal_title_color, bal_val_color = "#F8FAFC", "#64748B", "#334155", "#0F172A"

        header = self._get_coop_header_html("Demonstrativo Financeiro do Período", period_label)

        cards_html = f"""
        <table width="100%" cellpadding="6" cellspacing="0" style="margin-bottom: 16px; font-family: sans-serif;">
            <tr>
                <td width="33%" style="background-color: #DCFCE7; border-left: 4px solid #15803D; padding: 10px;">
                    <div style="font-size: 8pt; color: #166534; font-weight: bold;">TOTAL DE ENTRADAS</div>
                    <div style="font-size: 13pt; color: #14532D; font-weight: bold; margin-top: 4px;">{format_currency(total_income)}</div>
                </td>
                <td width="33%" style="background-color: #FEE2E2; border-left: 4px solid #B91C1C; padding: 10px;">
                    <div style="font-size: 8pt; color: #991B1B; font-weight: bold;">TOTAL DE SAÍDAS</div>
                    <div style="font-size: 13pt; color: #7F1D1D; font-weight: bold; margin-top: 4px;">{format_currency(total_expense)}</div>
                </td>
                <td width="34%" style="background-color: {bal_bg}; border-left: 4px solid {bal_border}; padding: 10px;">
                    <div style="font-size: 8pt; color: {bal_title_color}; font-weight: bold;">SALDO OPERACIONAL</div>
                    <div style="font-size: 13pt; color: {bal_val_color}; font-weight: bold; margin-top: 4px;">{format_currency(balance)}</div>
                    {refunds_html}
                </td>
            </tr>
        </table>
        """

        rows_html: list[str] = []
        categories = {c.id: c.name for c in self._finance_repo.list_categories()}
        members = self._build_member_display_map()

        for tx in transactions:
            cat_name = html.escape(str(categories.get(tx.category_id, NO_CATEGORY_LABEL)), quote=True)
            mem_name = html.escape(str(members.get(tx.member_id, "—") if tx.member_id else "—"), quote=True)
            safe_description = html.escape(str(tx.description or ""), quote=True)
            type_str = cash_type_label(tx.transaction_type, tx.id in refund_ids)
            type_color = "#15803D" if tx.transaction_type == TransactionType.ENTRADA else "#B91C1C"

            rows_html.append(f"""
            <tr style="page-break-inside: avoid;">
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; white-space: nowrap;">{format_date(tx.transaction_date)}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; color: {type_color}; font-weight: bold; white-space: nowrap;">{type_str}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{cat_name}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{safe_description}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{mem_name}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold; white-space: nowrap;">{format_currency(tx.amount)}</td>
            </tr>
            """)

        table_html = _long_table_html((
            ("Data", "left", 10),
            ("Tipo", "left", 11),
            ("Categoria", "left", 17),
            ("Descrição", "left", 28),
            ("Cooperado", "left", 18),
            ("Valor (R$)", "right", 16),
        ), rows_html, "Nenhum lançamento no período selecionado.")

        full_html = header + cards_html + table_html + self._get_footer_signatures_html()
        return self.render_html_to_pdf(full_html, output_path)

    # ------------------------------------------------------------------
    # 2. Relatório de Colheitas em PDF
    # ------------------------------------------------------------------

    def generate_production_report_pdf(
        self,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
        member_id: str | None = None,
    ) -> Path:
        """Gera relatório de produção por cooperado e volumes dos SAFs."""
        SessionContext.require_permission(Permission.REPORT_VIEW)
        records = self._production_repo.list_records(
            start_date=start_date, end_date=end_date, member_id=member_id
        )

        members = self._build_member_display_map()
        member_name = None
        if member_id:
            if member_id in members:
                member_name = members[member_id]
            else:
                m = self._member_repo.get_by_id(member_id)
                if m:
                    member_name = format_member_display(m.name, m.internal_code, visible_cpf(m.cpf), m.community)

        title = "Relatório de Colheitas por Cooperado"
        sub = f"Produtor: {member_name} • " if member_name else "Todos os Cooperados • "
        sub += (
            f"Período: {format_date(start_date)} até {format_date(end_date)}"
            if start_date and end_date
            else "Histórico Geral"
        )

        header = self._get_coop_header_html(title, sub)

        total_records = len(records)
        known_cents: list[int] = []
        unvalued_count = 0

        for r in records:
            if r.total_value is not None:
                d_val = (
                    Decimal(str(r.total_value))
                    if not isinstance(r.total_value, Decimal)
                    else r.total_value
                )
                cents = validate_exact_cent_amount(d_val, f"Valor total da produção '{r.id}'")
                known_cents.append(cents)
            else:
                unvalued_count += 1

        known_count = len(known_cents)
        known_total_cents = sum(known_cents)
        known_total = _cents_to_decimal(known_total_cents)
        # Agrupamento físico por unidade original em aritmética inteira exata (REP-02 / REP02-G)
        volumes_by_unit: dict[str, tuple[int, int]] = {}
        for r in records:
            u = _unit_name(r.unit)
            volumes_by_unit[u] = _add_scaled_quantity(
                volumes_by_unit.get(u, (0, 0)), r.quantity
            )

        if len(volumes_by_unit) == 0:
            vol_card_title = "VOLUME FÍSICO TOTAL"
            vol_card_data_title = "Volume físico total"
            vol_card_value = "0,00 un."
            vol_card_style = "font-size: 13pt; color: #10331F; font-weight: bold; margin-top: 4px;"
        elif len(volumes_by_unit) == 1:
            unit_name, total_scaled = next(iter(volumes_by_unit.items()))
            vol_card_title = "VOLUME FÍSICO TOTAL"
            vol_card_data_title = "Volume físico total"
            vol_card_value = f"{_format_quantity(total_scaled)} {html.escape(unit_name)}"
            vol_card_style = "font-size: 13pt; color: #10331F; font-weight: bold; margin-top: 4px;"
        else:
            vol_card_title = "VOLUME FÍSICO POR UNIDADE"
            vol_card_data_title = "Volume físico por unidade"
            sorted_units = sorted(volumes_by_unit.items(), key=lambda x: x[0])
            items = [
                f"{_format_quantity(total_scaled)} {html.escape(u)}"
                for u, total_scaled in sorted_units
            ]
            vol_card_value = "<br/>".join(items)
            vol_card_style = (
                "font-size: 10pt; color: #10331F; font-weight: bold; margin-top: 4px; line-height: 1.3;"
            )

        if total_records == 0 or unvalued_count == 0:
            val_card_title = "VALOR ECONÔMICO TOTAL"
            val_card_data_title = "Valor econômico total"
            val_card_value = format_currency(known_total)
            val_card_sub = ""
        elif known_count == 0:
            val_card_title = "VALOR ECONÔMICO (NÃO INFORMADO)"
            val_card_data_title = "Valor não informado"
            val_card_value = "Valor não informado"
            val_card_sub = (
                f'<div style="font-size: 7.5pt; color: #64748B; margin-top: 2px;">'
                f'({unvalued_count} registro{"s" if unvalued_count > 1 else ""} sem avaliação econômica)</div>'
            )
        else:
            val_card_title = "VALOR ECONÔMICO CONHECIDO (PARCIAL)"
            val_card_data_title = "Valor econômico conhecido (parcial)"
            val_card_value = format_currency(known_total)
            val_card_sub = (
                f'<div style="font-size: 7.5pt; color: #16472C; margin-top: 2px;">'
                f'Valor econômico conhecido (parcial): {unvalued_count} registro{"s" if unvalued_count > 1 else ""} sem avaliação econômica</div>'
            )

        summary_html = f"""
        <table width="100%" cellpadding="6" cellspacing="0" style="margin-bottom: 14px; font-family: sans-serif;">
            <tr>
                <td width="33%" style="background-color: #E6F4EE; border-left: 4px solid #075E3B; padding: 10px;">
                    <div style="font-size: 8pt; color: #16472C; font-weight: bold;">TOTAL DE REGISTROS</div>
                    <div style="font-size: 13pt; color: #10331F; font-weight: bold; margin-top: 4px;">{total_records} {plural(total_records, 'colheita', 'colheitas')}</div>
                </td>
                <td width="33%" style="background-color: #E6F4EE; border-left: 4px solid #075E3B; padding: 10px;">
                    <div style="font-size: 8pt; color: #16472C; font-weight: bold;" data-title="{vol_card_data_title}">{vol_card_title}</div>
                    <div style="{vol_card_style}">{vol_card_value}</div>
                </td>
                <td width="34%" style="background-color: #E6F4EE; border-left: 4px solid #075E3B; padding: 10px;">
                    <div style="font-size: 8pt; color: #16472C; font-weight: bold;" data-title="{val_card_data_title}">{val_card_title}</div>
                    <div style="font-size: 13pt; color: #10331F; font-weight: bold; margin-top: 4px;">{val_card_value}</div>
                    {val_card_sub}
                </td>
            </tr>
        </table>
        """

        products = {p.id: p.name for p in self._product_repo.list_all(include_inactive=True)}

        rows_html: list[str] = []
        for r in records:
            p_name = html.escape(str(products.get(r.product_id, "Produto")), quote=True)
            m_name = html.escape(str(members.get(r.member_id, "Cooperado")), quote=True)
            unit_price_str = format_currency(r.unit_price) if r.unit_price is not None else "—"
            total_value_str = (
                format_currency(r.total_value) if r.total_value is not None else "Não informado"
            )
            r_unit_display = html.escape(r.unit, quote=True) if r.unit else "un."
            rows_html.append(f"""
            <tr>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{format_date(r.production_date)}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{m_name}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold;">{p_name}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{_format_quantity(r.quantity)} {r_unit_display}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{unit_price_str}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold;">{total_value_str}</td>
            </tr>
            """)

        table_html = _long_table_html((
            ("Data", "left", 10),
            ("Cooperado", "left", 28),
            ("Produto", "left", 18),
            ("Quantidade", "right", 15),
            ("Preço Unit.", "right", 13),
            ("Total (R$)", "right", 16),
        ), rows_html, "Nenhum registro de produção encontrado.")

        full_html = header + summary_html + table_html + self._get_footer_signatures_html()
        return self.render_html_to_pdf(full_html, output_path)

    # ------------------------------------------------------------------
    # 3. Demonstrativo de Viabilidade e Indicadores Econômicos em PDF
    # ------------------------------------------------------------------

    def generate_economic_indicators_pdf(
        self,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
    ) -> Path:
        """Gera boletim analítico com CUP, Margem Bruta e Ponto de Equilíbrio."""
        SessionContext.require_permission(Permission.REPORT_VIEW)
        summary = self._economic_service.get_economic_report_summary(
            start_date=start_date, end_date=end_date
        )
        indicators = summary.indicators
        avg_revenue = summary.average_revenue_per_member

        period_label = (
            f"Período de Referência: {format_date(start_date)} até {format_date(end_date)}"
            if start_date and end_date
            else "Período Consolidado da Safra"
        )
        header = self._get_coop_header_html("Boletim de Indicadores Econômicos & Viabilidade", period_label)

        total_rev = summary.total_revenue
        total_costs = summary.total_economic_costs
        total_margin = summary.global_margin
        margin_pct = summary.global_margin_pct

        # B8: valor de cem milhões para cima não quebra de linha e espremia as últimas colunas até uma
        # letra por linha; nesse caso o quadro inteiro sai com letra menor.
        amounts = [total_rev, total_costs, total_margin, avg_revenue]
        amounts += [v for ind in indicators for v in (ind.revenue, ind.total_cost, ind.cost_of_sold, ind.gross_margin)]
        longest = max(len(format_currency(v)) for v in amounts)
        cell_size, card_size = (
            ("6pt", "8pt") if longest > 16 else ("6.5pt", "11pt") if longest > 13 else ("7.5pt", "11pt")
        )

        summary_html = f"""
        <table width="100%" cellpadding="6" cellspacing="0" style="margin-bottom: 14px; font-family: sans-serif;">
            <tr>
                <td width="25%" style="background-color: #E6F4EE; border-left: 4px solid #075E3B; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #16472C; font-weight: bold;">RECEITA TOTAL</div>
                    <div style="font-size: {card_size}; color: #10331F; font-weight: bold; margin-top: 2px;">{format_currency(total_rev)}</div>
                </td>
                <td width="25%" style="background-color: #FEE2E2; border-left: 4px solid #B91C1C; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #991B1B; font-weight: bold;">CUSTOS TOTAIS</div>
                    <div style="font-size: {card_size}; color: #7F1D1D; font-weight: bold; margin-top: 2px;">{format_currency(total_costs)}</div>
                </td>
                <td width="25%" style="background-color: #FEF3C7; border-left: 4px solid #D97706; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #92400E; font-weight: bold;">MARGEM GLOBAL</div>
                    <div style="font-size: {card_size}; color: #78350F; font-weight: bold; margin-top: 2px;">{format_currency(total_margin)} ({_format_ptbr_decimal(margin_pct, 2)}%)</div>
                </td>
                <td width="25%" style="background-color: #DBEAFE; border-left: 4px solid #1D4ED8; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #1E40AF; font-weight: bold;">MÉDIA/COOP. ATIVO HOJE</div>
                    <div style="font-size: {card_size}; color: #1E3A8A; font-weight: bold; margin-top: 2px;">{format_currency(avg_revenue)}</div>
                </td>
            </tr>
        </table>
        """

        status_colors = {
            "SEM_MOVIMENTO": "#475569",
            "SEM_VENDA": "#475569",
            "EQUILIBRIO": "#475569",
            "LUCRATIVO": "#15803D",
            "PREJUIZO": "#B91C1C",
        }

        rows_html = ""
        for ind in indicators:
            lucro_cor = status_colors[ind.status_code]
            lucro_label = ind.status_label
            # Os mesmos textos da tela Indicadores: o papel e a tela não podem mostrar casas diferentes.
            pe_str = html.escape(ind.formatted_break_even, quote=True)
            cup = html.escape(ind.formatted_cup, quote=True)
            product_label = html.escape(ind.display_name, quote=True)

            rows_html += f"""
            <tr>
                <td style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; font-weight: bold;">{product_label}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; white-space: nowrap;">{format_currency(ind.revenue)}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; white-space: nowrap;">{format_currency(ind.total_cost)}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; white-space: nowrap;">{cup}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; white-space: nowrap;">{ind.formatted_cost_of_sold}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; font-weight: bold; white-space: nowrap;">{format_currency(ind.gross_margin)}<br/>{ind.formatted_gross_margin_pct}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; white-space: nowrap;">{pe_str}</td>
                <td align="center" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: {cell_size}; color: {lucro_cor}; font-weight: bold; white-space: nowrap;">{lucro_label}</td>
            </tr>
            """

        table_html = f"""
        <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif;">
            <thead>
                <tr style="background-color: #075E3B; color: #FFFFFF;">
                    <th width="17%" align="left" style="padding: 6px 3px; font-size: {cell_size};">Produto / Cultura</th>
                    <th width="11%" align="right" style="padding: 6px 3px; font-size: {cell_size};">Receita</th>
                    <th width="11%" align="right" style="padding: 6px 3px; font-size: {cell_size};">Custo Total</th>
                    <th width="11%" align="right" style="padding: 6px 3px; font-size: {cell_size};">CUP</th>
                    <th width="11%" align="right" style="padding: 6px 3px; font-size: {cell_size};">Custo Vendido</th>
                    <th width="11%" align="right" style="padding: 6px 3px; font-size: {cell_size};">Margem</th>
                    <th width="14%" align="right" style="padding: 6px 3px; font-size: {cell_size};">Pto. Equilíbrio</th>
                    <th width="14%" align="center" style="padding: 6px 3px; font-size: {cell_size};">Situação</th>
                </tr>
            </thead>
            <tbody>
                {rows_html or '<tr><td colspan="8" align="center" style="padding: 12px; font-size: 8.5pt; color: #64748B;">Nenhum produto com movimentação registrada.</td></tr>'}
            </tbody>
        </table>
        """

        notes_html = ""
        if summary.reconciliation_notes:
            notes_items = "".join(
                f'<div style="font-size: 8pt; color: #475569; margin-bottom: 3px;">• {html.escape(note)}</div>'
                for note in summary.reconciliation_notes
            )
            notes_html = f"""
            <div style="margin-top: 14px; padding: 10px; background-color: #F8FAFC; border-left: 3px solid #64748B; font-family: sans-serif;">
                <div style="font-size: 8.5pt; font-weight: bold; color: #334155; margin-bottom: 4px;">NOTAS METODOLÓGICAS E CONCILIAÇÃO HISTÓRICA (FIN-04)</div>
                {notes_items}
            </div>
            """

        rule_html = f"""
        <div style="margin-top: 8px; font-size: 8pt; color: #475569; font-family: sans-serif;">
            Margem = Receita − Custo Vendido (custo direto médio por unidade no mês da venda × quantidade vendida,
            mais a parte dos custos indiretos). Custo do que ainda não foi vendido: <b>{format_currency(summary.unsold_cost)}</b>.
        </div>
        """

        full_html = header + summary_html + table_html + rule_html + notes_html + self._get_footer_signatures_html()
        return self.render_html_to_pdf(full_html, output_path)

    # ------------------------------------------------------------------
    # 3.5. Comprovante / Extrato Individual do Cooperado em PDF
    # ------------------------------------------------------------------

    def _get_member_statement_footer_html(self, safe_member_name: str) -> str:
        safe_brand_footer = html.escape(
            f"{config.app_name} — {config.app_subtitle} · Documento gerado offline",
            quote=True,
        )
        return f"""
        <div style="margin-top: 42px;">
            {KEEP_TOGETHER_HTML}
            <table width="100%" cellpadding="0" cellspacing="0" style="font-family: sans-serif; font-size: 9pt; color: #334155;">
                <tr>
                    <td width="45%" align="center">
                        <div style="color: #64748B; letter-spacing: 0px;">______________________________</div>
                        <div style="padding-top: 4px;">
                            <b>Assinatura do Cooperado</b><br>
                            {safe_member_name}
                        </div>
                    </td>
                    <td width="10%"></td>
                    <td width="45%" align="center">
                        <div style="color: #64748B; letter-spacing: 0px;">______________________________</div>
                        <div style="padding-top: 4px;">
                            <b>Responsável pela Cooperativa</b><br>
                            Diretoria Executiva / Tesouraria
                        </div>
                    </td>
                </tr>
            </table>
            <div style="text-align: center; font-size: 8.5pt; color: #475569; margin-top: 18px; font-family: sans-serif;">
                {safe_brand_footer}<br>
                Comprovante individual de colheitas, entregas e movimentações financeiras vinculadas ao cooperado.
            </div>
        </div>
        """

    def _member_custody_section_html(self, member_id: str, start_date: date | None, end_date: date | None) -> str:
        """Entregas do período com o que veio, o recusado, o aceito, o liberado e o saldo de hoje.

        C6 (22/12/2026): o extrato mostrava só o aceito, e o cooperado não via o que já tinha sido
        liberado para venda. Os números vêm da conta única de ``domain/custody.py``.
        """
        lots = ReceivingService.decided_lots_of_member(self._member_repo.session, member_id)
        cell = "padding: 4px; border-bottom: 1px solid #E2E8F0; font-size: 8pt;"
        rows_html = ""
        for lot in lots:
            if (start_date and lot.occurred_on < start_date) or (end_date and lot.occurred_on > end_date):
                continue
            unit = html.escape(str(lot.unit or "un."), quote=True)
            accepted = lot.accepted_quantity or Decimal("0.000")
            refused = lot.net_quantity - accepted
            why = (
                f'<br/><span style="font-weight: normal; color: #475569;">Recusado: '
                f"{html.escape(lot.decision_reason, quote=True)}</span>"
                if refused and lot.decision_reason
                else ""
            )
            balance = "Em conciliação" if lot.requires_review else f"{_format_quantity(lot.custody_balance)} {unit}"
            rows_html += f"""
            <tr>
                <td style="{cell}">{format_date(lot.occurred_on)}</td>
                <td style="{cell} font-weight: bold;">{html.escape(str(lot.product_name), quote=True)}{why}</td>
                <td style="{cell}">{html.escape(str(lot.origin_description or "—"), quote=True)}</td>
                <td style="{cell}">{html.escape(lot.id[:8].upper(), quote=True)}</td>
                <td align="right" style="{cell}">{_format_quantity(lot.net_quantity)} {unit}</td>
                <td align="right" style="{cell}">{_format_quantity(refused)} {unit}</td>
                <td align="right" style="{cell}">{_format_quantity(accepted)} {unit}</td>
                <td align="right" style="{cell}">{_format_quantity(lot.released_quantity)} {unit}</td>
                <td align="right" style="{cell} font-weight: bold;">{balance}</td>
            </tr>
            """
        rows_html = rows_html or (
            '<tr><td colspan="9" align="center" style="padding: 10px; color: #475569; font-size: 8.5pt;">'
            "Nenhuma entrega conferida neste período.</td></tr>"
        )
        # Chave sem diferenciar maiúsculas na unidade; o nome exibido é o da entrega mais recente.
        totals: dict[tuple[str, str], tuple[str, str, Decimal]] = {}
        for lot in lots:
            if lot.requires_review:
                continue
            key = (lot.product_id, lot.unit.strip().casefold())
            name, unit, total = totals.get(key, (lot.product_name, lot.unit, Decimal("0.000")))
            totals[key] = (name, unit, total + lot.custody_balance)
        balances = "; ".join(
            f"{html.escape(name, quote=True)}: <b>{_format_quantity(total)} {html.escape(unit, quote=True)}</b>"
            for name, unit, total in sorted(totals.values(), key=lambda item: (item[0].casefold(), item[1]))
            if total
        )
        header_style = "padding: 5px 4px; font-size: 8pt;"
        return f"""
        <div style="font-family: sans-serif; font-size: 10pt; font-weight: bold; color: #075E3B; margin: 14px 0 6px 0;">
            3. Entregas à Cooperativa e Saldo em Custódia
        </div>
        <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif; margin-bottom: 6px;">
            <thead>
                <tr style="background-color: #075E3B; color: #FFFFFF;">
                    <th align="left" style="{header_style}">Data</th>
                    <th align="left" style="{header_style}">Produto</th>
                    <th align="left" style="{header_style}">Origem</th>
                    <th align="left" style="{header_style}">Lote</th>
                    <th align="right" style="{header_style}">Trouxe</th>
                    <th align="right" style="{header_style}">Recusado</th>
                    <th align="right" style="{header_style}">Aceito</th>
                    <th align="right" style="{header_style}">Liberado</th>
                    <th align="right" style="{header_style}">Em Custódia</th>
                </tr>
            </thead>
            <tbody>{rows_html}</tbody>
        </table>
        <div style="font-family: sans-serif; font-size: 8.5pt; color: #334155; margin-bottom: 10px;">
            Guardado em nome do cooperado em {date.today():%d/%m/%Y}, somando todas as entregas: {balances or "nenhum produto"}.
            "Liberado" é o que já passou para o estoque da cooperativa, para venda.
        </div>
        """

    def generate_member_statement_pdf(
        self,
        member_id: str,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
    ) -> Path:
        """Gera comprovante/extrato individual em PDF com colheitas, entregas e lançamentos do cooperado."""
        SessionContext.require_permission(Permission.REPORT_VIEW)

        normalized_member_id = (member_id or "").strip()
        member = self._member_repo.get_by_id(normalized_member_id) if normalized_member_id else None
        if member is None:
            raise ValidationError("Cooperado não encontrado para emissão do extrato individual.")

        period_label = (
            f"Período: {format_date(start_date)} até {format_date(end_date)}"
            if start_date and end_date
            else "Período: Histórico Consolidado"
        )
        header = self._get_coop_header_html("Extrato Individual do Cooperado", period_label)

        cpf_display = format_cpf(visible_cpf(member.cpf)) or "Não informado"

        safe_member_name = html.escape(str(member.name), quote=True)
        safe_code = html.escape(str(member.internal_code or "—"), quote=True)
        safe_cpf = html.escape(str(cpf_display), quote=True)
        safe_community = html.escape(str(member.community or "Não informada"), quote=True)
        admission_str = format_date(member.admission_date) if member.admission_date else "Não informada"
        status_str = "Ativo" if member.is_active else "Inativo"

        member_card_html = f"""
        <table width="100%" cellpadding="6" cellspacing="0" style="border: 1px solid #CBD5E1; background-color: #F8FAFC; margin-bottom: 14px; font-family: sans-serif; font-size: 9pt;">
            <tr>
                <td width="55%"><b>Cooperado:</b> {safe_member_name}</td>
                <td width="25%"><b>Código:</b> {safe_code}</td>
                <td width="20%"><b>Situação:</b> {status_str}</td>
            </tr>
            <tr>
                <td><b>Comunidade:</b> {safe_community}</td>
                <td><b>CPF:</b> {safe_cpf}</td>
                <td><b>Admissão:</b> {admission_str}</td>
            </tr>
        </table>
        """

        records = self._production_repo.list_records(
            start_date=start_date, end_date=end_date, member_id=member.id
        )
        known_cents: list[int] = []
        unvalued_count = 0
        volumes_by_unit: dict[str, tuple[int, int]] = {}
        for r in records:
            unit_key = _unit_name(r.unit)
            volumes_by_unit[unit_key] = _add_scaled_quantity(
                volumes_by_unit.get(unit_key, (0, 0)), r.quantity
            )
            if r.total_value is not None:
                d_val = (
                    Decimal(str(r.total_value))
                    if not isinstance(r.total_value, Decimal)
                    else r.total_value
                )
                known_cents.append(
                    validate_exact_cent_amount(d_val, f"Valor total da produção '{r.id}'")
                )
            else:
                unvalued_count += 1

        known_total = _cents_to_decimal(sum(known_cents))
        if not volumes_by_unit:
            volume_summary = "0,00 un."
        else:
            volume_summary = "<br/>".join(
                f"{_format_quantity(scaled)} {html.escape(u, quote=True)}"
                for u, scaled in sorted(volumes_by_unit.items(), key=lambda x: x[0])
            )

        unvalued_label = plural(unvalued_count, "colheita", "colheitas")
        if unvalued_count > 0 and len(known_cents) == 0:
            prod_value_display = "Não informado"
            prod_value_note = (
                f'<div style="font-size: 7.5pt; color: #475569; margin-top: 2px;">'
                f"{unvalued_count} {unvalued_label} sem avaliação</div>"
            )
        elif unvalued_count > 0:
            prod_value_display = format_currency(known_total)
            prod_value_note = (
                f'<div style="font-size: 7.5pt; color: #16472C; margin-top: 2px;">'
                f"Parcial ({unvalued_count} {unvalued_label} sem avaliação)</div>"
            )
        else:
            prod_value_display = format_currency(known_total)
            prod_value_note = ""

        # C-03 (Inc 180): o extrato sai sem particulares (como as seções de títulos, C-01); o caixa das
        # baixas particulares fica sem cooperado e sai da lista dele para todos os perfis.
        all_txs = mask_private_cash(
            self._finance_repo.session,
            self._finance_repo.list_transactions(start_date=start_date, end_date=end_date),
            hide_all=True,
        )
        member_txs = [t for t in all_txs if t.member_id == member.id]
        unlinked_count = sum(1 for t in all_txs if t.member_id is None)
        member_cash = self._finance_repo.summarize(member_txs)
        total_outflows, total_inflows = member_cash.expenses, member_cash.income
        refund_ids = self._finance_repo.reversal_ids()
        note_style = '<div style="font-size: 7.5pt; margin-top: 3px;">'
        paid_back = (  # o repasse estornado voltou ao caixa: o cooperado não ficou com ele
            f"{note_style}Estornado: {format_currency(member_cash.refunds_in)}</div>" if member_cash.refunds_in else ""
        )
        given_back = (
            f"{note_style}Estornado: {format_currency(member_cash.refunds_out)}</div>" if member_cash.refunds_out else ""
        )

        summary_html = f"""
        <table width="100%" cellpadding="6" cellspacing="0" style="margin-bottom: 14px; font-family: sans-serif;">
            <tr>
                <td width="25%" valign="top" style="background-color: #E6F4EE; border-left: 4px solid #075E3B; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #16472C; font-weight: bold;">COLHEITAS ({len(records)})</div>
                    <div style="font-size: 9.5pt; color: #10331F; font-weight: bold; margin-top: 4px; line-height: 1.3;">{volume_summary}</div>
                </td>
                <td width="25%" valign="top" style="background-color: #E6F4EE; border-left: 4px solid #075E3B; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #16472C; font-weight: bold;">PRODUÇÃO ESTIMADA</div>
                    <div style="font-size: 11.5pt; color: #10331F; font-weight: bold; margin-top: 4px;">{prod_value_display}</div>
                    {prod_value_note}
                </td>
                <td width="25%" valign="top" style="background-color: #FEF2F2; border-left: 4px solid #B91C1C; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #991B1B; font-weight: bold;">REPASSES / SAÍDAS</div>
                    <div style="font-size: 11.5pt; color: #7F1D1D; font-weight: bold; margin-top: 4px;">{format_currency(total_outflows)}</div>
                    {paid_back}
                </td>
                <td width="25%" valign="top" style="background-color: #EFF6FF; border-left: 4px solid #1D4ED8; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #1E40AF; font-weight: bold;">ENTRADAS VINCULADAS</div>
                    <div style="font-size: 11.5pt; color: #1E3A8A; font-weight: bold; margin-top: 4px;">{format_currency(total_inflows)}</div>
                    {given_back}
                </td>
            </tr>
        </table>
        """

        products = {p.id: p.name for p in self._product_repo.list_all(include_inactive=True)}
        prod_rows_html = ""
        for r in records:
            p_name = html.escape(str(products.get(r.product_id, "Produto")), quote=True)
            lot_str = html.escape(str(r.lot_or_location or "—"), quote=True)
            r_unit = html.escape(r.unit, quote=True) if r.unit else "un."
            unit_price_str = format_currency(r.unit_price) if r.unit_price is not None else "—"
            total_val_str = format_currency(r.total_value) if r.total_value is not None else "Não informado"
            prod_rows_html += f"""
            <tr>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{format_date(r.production_date)}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold;">{p_name}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{lot_str}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{_format_quantity(r.quantity)} {r_unit}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{unit_price_str}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold;">{total_val_str}</td>
            </tr>
            """
        if not prod_rows_html:
            prod_rows_html = (
                '<tr><td colspan="6" align="center" style="padding: 10px; color: #475569; font-size: 8.5pt;">'
                "Nenhuma colheita registrada neste período.</td></tr>"
            )

        prod_section_html = f"""
        <div style="font-family: sans-serif; font-size: 10pt; font-weight: bold; color: #075E3B; margin: 10px 0 6px 0;">
            1. Colheitas Registradas
        </div>
        <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif; margin-bottom: 14px;">
            <thead>
                <tr style="background-color: #075E3B; color: #FFFFFF;">
                    <th align="left" style="padding: 6px; font-size: 8.5pt;">Data</th>
                    <th align="left" style="padding: 6px; font-size: 8.5pt;">Produto</th>
                    <th align="left" style="padding: 6px; font-size: 8.5pt;">Lote / Local</th>
                    <th align="right" style="padding: 6px; font-size: 8.5pt;">Quantidade</th>
                    <th align="right" style="padding: 6px; font-size: 8.5pt;">Preço Unit.</th>
                    <th align="right" style="padding: 6px; font-size: 8.5pt;">Total</th>
                </tr>
            </thead>
            <tbody>{prod_rows_html}</tbody>
        </table>
        """

        categories = {c.id: c.name for c in self._finance_repo.list_categories()}
        fin_rows_html = ""
        for t in member_txs:
            is_in = t.transaction_type == TransactionType.ENTRADA
            type_label = (
                cash_type_label(t.transaction_type, True) if t.id in refund_ids else "Entrada" if is_in else "Saída / Repasse"
            )
            color = "#15803D" if is_in else "#B91C1C"
            cat_name = html.escape(str(categories.get(t.category_id, NO_CATEGORY_LABEL)), quote=True)
            desc = html.escape(str(t.description), quote=True)
            fin_rows_html += f"""
            <tr>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{format_date(t.transaction_date)}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; color: {color}; font-weight: bold;">{type_label}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{cat_name}</td>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{desc}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; color: {color}; font-weight: bold;">{format_currency(t.amount)}</td>
            </tr>
            """
        if not fin_rows_html:
            fin_rows_html = (
                '<tr><td colspan="5" align="center" style="padding: 10px; color: #475569; font-size: 8.5pt;">'
                "Nenhuma movimentação financeira vinculada a este cooperado neste período.</td></tr>"
            )

        fin_section_html = f"""
        <div style="font-family: sans-serif; font-size: 10pt; font-weight: bold; color: #075E3B; margin: 10px 0 6px 0;">
            2. Movimentações Financeiras Vinculadas
        </div>
        <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif;">
            <thead>
                <tr style="background-color: #075E3B; color: #FFFFFF;">
                    <th align="left" style="padding: 6px; font-size: 8.5pt;">Data</th>
                    <th align="left" style="padding: 6px; font-size: 8.5pt;">Tipo</th>
                    <th align="left" style="padding: 6px; font-size: 8.5pt;">Categoria</th>
                    <th align="left" style="padding: 6px; font-size: 8.5pt;">Descrição</th>
                    <th align="right" style="padding: 6px; font-size: 8.5pt;">Valor</th>
                </tr>
            </thead>
            <tbody>{fin_rows_html}</tbody>
        </table>
        """

        unlinked_note_html = ""
        if unlinked_count > 0:
            verb = plural(unlinked_count, "existe", "existem")
            tx_noun = plural(
                unlinked_count,
                "lançamento financeiro geral",
                "lançamentos financeiros gerais",
            )
            unlinked_note_html = f"""
            <div style="margin-top: 10px; padding: 8px 10px; background-color: #F8FAFC; border-left: 3px solid #64748B; font-family: sans-serif; font-size: 8.5pt; color: #334155;">
                <b>Nota sobre lançamentos sem vínculo:</b> {verb} {unlinked_count} {tx_noun} no período sem cooperado vinculado (movimentos próprios da cooperativa ou lançamentos sem vínculo). Caso algum repasse ou entrada deste cooperado não conste acima, vincule-o na tela Financeiro e emita o extrato novamente.
            </div>
            """

        custody_section_html = self._member_custody_section_html(member.id, start_date, end_date)

        account_section_html = ""
        acct = MemberAccountService().get_member_account_statement(
            member.id,
            start_date=start_date,
            end_date=end_date,
            include_private=False,
            session=self._member_repo.session,
        )
        if acct.payable_titles or acct.receivable_titles or acct.contributions or acct.price_fixations:
            contrib_rows_html = ""
            for c in acct.contributions:
                rate_txt = (
                    f"{c.applied_rate_percent:.2f}%".replace(".", ",")
                    if c.applied_rate_percent is not None
                    else "Não configurada"
                )
                pol_txt = html.escape(str(c.policy_name or "Sem política ativa"), quote=True)
                # R6 (23/12/2026): a cancelada continua no papel, riscada, para não parecer cobrança.
                cancelled = c.status == ContributionAssessmentStatus.CANCELLED
                tone = "color: #64748B; text-decoration: line-through;" if cancelled else ""
                status_txt = html.escape(code_labels.label(code_labels.CONTRIBUTION_STATUS_LABELS, c.status), quote=True)
                contrib_rows_html += (
                    f"<tr>"
                    f'<td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{format_date(c.operation_date)}</td>'
                    f'<td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{pol_txt}</td>'
                    f'<td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{rate_txt}</td>'
                    f'<td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; {tone}">{format_currency(c.base_amount)}</td>'
                    f'<td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold; {tone}">{format_currency(c.computed_amount)}</td>'
                    f'<td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{status_txt}</td>'
                    f"</tr>"
                )
            contrib_table_html = (
                f"""
                <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif; margin-top: 6px;">
                    <thead>
                        <tr style="background-color: #334155; color: #FFFFFF;">
                            <th align="left" style="padding: 5px; font-size: 8pt;">Data</th>
                            <th align="left" style="padding: 5px; font-size: 8pt;">Política Aplicada</th>
                            <th align="right" style="padding: 5px; font-size: 8pt;">Percentual</th>
                            <th align="right" style="padding: 5px; font-size: 8pt;">Base</th>
                            <th align="right" style="padding: 5px; font-size: 8pt;">Contribuição</th>
                            <th align="left" style="padding: 5px; font-size: 8pt;">Situação</th>
                        </tr>
                    </thead>
                    <tbody>{contrib_rows_html}</tbody>
                </table>
                <div style="font-family: sans-serif; font-size: 8.5pt; color: #334155; margin: 4px 0 6px 0;">
                    Total das contribuições que valem: <b>{format_currency(acct.total_contributions_assessed)}</b>.
                </div>
                """
                if contrib_rows_html
                else ""
            )
            fix_rows_html = ""
            for f in acct.price_fixations:
                status_txt = code_labels.label(code_labels.PRICE_FIXATION_STATUS_LABELS, f.status)
                qty_txt = f"{_format_quantity(f.fixed_quantity)} {f.unit}"
                fix_rows_html += (
                    f"<tr>"
                    f'<td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{format_date(f.fixation_date)}</td>'
                    f'<td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{html.escape(str(f.product_name), quote=True)}</td>'
                    f'<td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{html.escape(qty_txt, quote=True)}</td>'
                    f'<td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{format_currency(f.unit_price)}</td>'
                    f'<td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold;">{format_currency(f.gross_amount)}</td>'
                    f'<td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{html.escape(status_txt, quote=True)}</td>'
                    f"</tr>"
                )
            fix_table_html = (
                f"""
                <div style="font-family: sans-serif; font-size: 9pt; font-weight: bold; color: #334155; margin: 10px 0 4px 0;">
                    Fixações de Preço (Total fixado no período: {format_currency(acct.total_fixed_amount)})
                </div>
                <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif;">
                    <thead>
                        <tr style="background-color: #334155; color: #FFFFFF;">
                            <th align="left" style="padding: 5px; font-size: 8pt;">Data</th>
                            <th align="left" style="padding: 5px; font-size: 8pt;">Produto</th>
                            <th align="right" style="padding: 5px; font-size: 8pt;">Quantidade</th>
                            <th align="right" style="padding: 5px; font-size: 8pt;">Preço Unitário</th>
                            <th align="right" style="padding: 5px; font-size: 8pt;">Valor</th>
                            <th align="left" style="padding: 5px; font-size: 8pt;">Situação</th>
                        </tr>
                    </thead>
                    <tbody>{fix_rows_html}</tbody>
                </table>
                """
                if fix_rows_html
                else ""
            )
            # C3: a posição é a do fim do período, e inclui o que já estava em aberto antes dele ou se moveu nele.
            position_label = (
                f"Posição em {format_date(end_date)}, com os títulos anteriores em aberto ou com movimento no período."
                if end_date is not None and end_date < date.today()
                else f"Posição em {date.today():%d/%m/%Y}, com os títulos anteriores em aberto ou com movimento no período."
            )
            later_html = ""
            if acct.later_cancellations:
                listed = html.escape("; ".join(acct.later_cancellations), quote=True)
                later_html = f"""
                <div style="font-family: sans-serif; font-size: 8.5pt; color: #334155; margin: 6px 0;">
                    <b>Cancelado depois desta data, e por isso fora da soma:</b> {listed}.
                </div>
                """
            account_section_html = f"""
            <div style="font-family: sans-serif; font-size: 10pt; font-weight: bold; color: #075E3B; margin: 14px 0 6px 0;">
                4. Conta Operacional Individual (Obrigações e Contribuições)
            </div>
            <table width="100%" cellpadding="6" cellspacing="0" style="border: 1px solid #CBD5E1; background-color: #F8FAFC; font-family: sans-serif; font-size: 8.5pt;">
                <tr>
                    <td colspan="3">{position_label}</td>
                </tr>
                <tr>
                    <td><b>A Pagar (Original):</b> {format_currency(acct.total_payable_original)}</td>
                    <td><b>Já Adiantado/Baixado:</b> {format_currency(acct.total_payable_settled)}</td>
                    <td><b>A Pagar em Aberto:</b> {format_currency(acct.total_payable_open)}</td>
                </tr>
                <tr>
                    <td><b>Contribuições / A Receber Aberto:</b> {format_currency(acct.total_receivable_open)}</td>
                    <td colspan="2"><b>Saldo Líquido a Repassar:</b> <span style="color: #075E3B; font-weight: bold;">{format_currency(acct.net_payable_balance)}</span></td>
                </tr>
            </table>
            {later_html}
            {contrib_table_html}
            {fix_table_html}
            """

        footer = self._get_member_statement_footer_html(safe_member_name)
        full_html = (
            f"<html><body>{header}{member_card_html}{summary_html}"
            f"{prod_section_html}{fin_section_html}{unlinked_note_html}{custody_section_html}{account_section_html}{footer}</body></html>"
        )
        return self.render_html_to_pdf(full_html, output_path)

    # ------------------------------------------------------------------
    # 4. Extrator de Base Analítica Pseudonimizada (LGPD)
    # ------------------------------------------------------------------

    def export_anonymized_research_dataset(
        self,
        output_path: str | Path,
        format_type: str = "xlsx",
    ) -> Path:
        """Extrai base analítica anonimizada em conformidade com a LGPD.

        Decisão do responsável pelo produto em 12/12/2026 ("Pseudônimo maior e mês", Inc 161): todas
        as datas saem como ano-mês (AAAA-MM), para não permitir cruzar um registro com um dia.
        """
        SessionContext.require_permission(Permission.REPORT_EXPORT)
        pseudo = PseudonymizationService()
        month = "%Y-%m"
        path = self._validate_safe_output_path(output_path)

        # 1. Base de Cooperados (anonimizada)
        members = self._member_repo.list_all(include_inactive=True)
        # Decisão do responsável pelo produto em 6/12/2026 ("As duas, separadas"):
        # "Data_Ingresso" é a data de admissão informada no cadastro (vazia quando não informada,
        # nunca preenchida com outra data); "Data_Cadastro_Sistema" é o dia do cadastro no Nexotiva.
        m_headers = [
            "ID_Anonimo", "Comunidade_Anonima", "Situacao_Cadastral", "Data_Ingresso", "Data_Cadastro_Sistema",
        ]
        m_rows = []
        # N01 da 3ª auditoria (Inc 165): a ordem das linhas não pode seguir o nome civil. Os
        # cooperados saem na ordem do pseudônimo (que muda a cada exportação, com o sal) e as
        # comunidades são numeradas pela primeira aparição nessa ordem.
        by_pseudonym = sorted(
            ((pseudo.get_anonymous_member_id(m.id), m) for m in members), key=lambda pair: pair[0]
        )
        # Inc 173. DECISÃO (13/12/2026, responsável pelo produto: "Agrupar abaixo de 5"): comunidade
        # com menos de MIN_COMMUNITY_MEMBERS cooperados na base é quase-identificador; sai como
        # COMUNIDADE-OUTRAS e não gasta número. Conta todos os cooperados exportados.
        # Inc 183. DECISÕES (14/12/2026): grafias que diferem só em maiúscula, espaço ou acento contam
        # juntas ("Maiúscula, espaço e acento", C-12); menos de MIN_COMMUNITY_MEMBERS cooperados sem
        # comunidade também saem como COMUNIDADE-OUTRAS ("Juntar com OUTRAS").
        community_sizes = Counter(community_key(m.community) for m in members)
        for anon_id, m in by_pseudonym:
            if community_sizes[community_key(m.community)] < MIN_COMMUNITY_MEMBERS:
                anon_comm = SMALL_COMMUNITIES_LABEL
            else:
                anon_comm = pseudo.get_anonymous_community(m.community)
            status = "ATIVO" if m.is_active else "INATIVO"
            admitted = m.admission_date.strftime(month) if m.admission_date else ""
            # Mês local do cadastro (gravado em UTC): 22h de 31/12 em Belém ainda é dezembro.
            created = (
                format_local_datetime(m.created_at, month)
                if hasattr(m, "created_at") and m.created_at
                else ""
            )
            m_rows.append([anon_id, anon_comm, status, admitted, created])

        # 2. Base de Produção (anonimizada)
        productions = self._production_repo.list_records()
        products_map = {p.id: (p.name, p.category, p.default_unit) for p in self._product_repo.list_all(include_inactive=True)}

        p_headers = ["Data_Colheita", "Produtor_Anonimo", "Cultura", "Categoria_SAF", "Quantidade", "Unidade", "Preco_Unitario", "Valor_Total"]
        p_rows = []
        for r in productions:
            anon_m = pseudo.get_anonymous_member_id(r.member_id)
            p_info = products_map.get(r.product_id, ("Outros", "SAF", r.unit))
            p_rows.append([
                r.production_date.strftime(month),
                anon_m,
                p_info[0],
                p_info[1],
                r.quantity,
                r.unit,
                r.unit_price,
                r.total_value,
            ])

        # 3. Base de Vendas
        sales = self._sale_repo.list_all(include_cancelled=False)
        buyers_map = {b.id: b.buyer_type.value for b in self._buyer_repo.list_all(include_inactive=True)}

        s_headers = ["Data_Venda", "Tipo_Comprador", "Cultura", "Quantidade", "Unidade", "Preco_Unitario", "Subtotal_Item"]
        s_rows = []
        items_by_sale = self._sale_repo.get_items_by_sale_ids([s.id for s in sales])
        for s in sales:
            b_type = buyers_map.get(s.buyer_id, "OUTRO")
            for item in items_by_sale[s.id]:
                prod_name = products_map.get(item.product_id, ("Outros", "", item.unit))[0]
                s_rows.append([
                    s.sale_date.strftime(month),
                    b_type,
                    prod_name,
                    item.quantity,
                    item.unit,
                    item.unit_price,
                    item.subtotal,
                ])

        # 4. Base de Custos de Produção
        costs = self._cost_repo.list_all()
        c_headers = ["Data_Custo", "Categoria_Custo", "Metodo_Alocacao", "Cultura_Alvo", "Valor_Custo_R$"]
        c_rows = []
        for c in costs:
            prod_name = products_map.get(c.product_id, ("Geral / Indireto", "", ""))[0] if c.product_id else "Geral / Indireto"
            c_rows.append([
                c.cost_date.strftime(month),
                c.category.value,
                c.allocation_method.value,
                prod_name,
                c.amount,
            ])

        # Inc 165: produção, vendas e custos saem ordenados pelas próprias colunas (mês primeiro),
        # nunca pelo dia do registro.
        for rows in (p_rows, s_rows, c_rows):
            rows.sort(key=_neutral_row_order)

        if format_type.lower() == "xlsx":
            sheets = {
                "Cooperados_Anonimizados": (m_headers, m_rows),
                "Entregas_Producao": (p_headers, p_rows),
                "Comercializacao_Vendas": (s_headers, s_rows),
                "Custos_Producao": (c_headers, c_rows),
            }
            return ExportService.export_multisheet_xlsx(
                sheets,
                path,
                title=f"Base Analítica Pseudonimizada (LGPD) — {config.app_name}",
                institutional_header=(
                    f"{config.app_name} — {config.app_subtitle} | "
                    f"Base Analítica Pseudonimizada (LGPD) · v{config.version}"
                ),
            )
        # Fallback CSV: exporta a visão integrada de produção
        return ExportService.export_to_csv(p_headers, p_rows, path)

    # ------------------------------------------------------------------
    # 5. Exportações Tabulares XLSX Protegidas por RBAC (RBAC-01)
    # ------------------------------------------------------------------

    def export_financial_xlsx(
        self,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
    ) -> Path:
        """Exporta movimentações financeiras em XLSX exigindo REPORT_EXPORT e FINANCE_READ."""
        SessionContext.require_permission(Permission.REPORT_EXPORT)
        SessionContext.require_permission(Permission.FINANCE_READ)
        path = self._validate_safe_output_path(output_path)

        txs = mask_private_cash(  # C-03 (Inc 180)
            self._finance_repo.session,
            self._finance_repo.list_transactions(start_date=start_date, end_date=end_date),
        )
        categories = {c.id: c.name for c in self._finance_repo.list_categories()}
        members = self._build_member_display_map()

        totals = self._finance_repo.summarize(txs)
        refund_ids = self._finance_repo.reversal_ids()
        headers = ["Data", "Tipo", "Categoria", "Descrição", "Cooperado", "Valor (R$)"]
        rows = [
            [
                t.transaction_date,
                cash_type_label(t.transaction_type, t.id in refund_ids),
                categories.get(t.category_id, NO_CATEGORY_LABEL),
                t.description,
                members.get(t.member_id, "") if t.member_id else "",
                t.amount,
            ]
            for t in txs
        ]
        summary_rows = [
            ["", "Resumo", "", "Total de Entradas", "", totals.income],
            ["", "Resumo", "", "Total de Saídas", "", totals.expenses],
            ["", "Resumo", "", "Saldo Operacional", "", totals.balance],
        ]
        refund_rows = [
            ["", "Resumo", "", label, "", amount]
            for label, amount in (
                ("Estornos que entraram", totals.refunds_in), ("Estornos que saíram", totals.refunds_out)
            )
            if amount
        ]
        summary_rows[2:2] = refund_rows
        return ExportService.export_to_xlsx(
            "Financeiro",
            headers,
            rows,
            path,
            title=f"Movimentações Financeiras — {config.app_name}",
            institutional_header=(
                f"{config.app_name} — {config.app_subtitle} | "
                f"Demonstrativo Financeiro · v{config.version}"
            ),
            summary_rows=summary_rows,
        )

    def export_production_xlsx(
        self,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
        member_id: str | None = None,
    ) -> Path:
        """Exporta colheitas em XLSX exigindo REPORT_EXPORT e PRODUCTION_READ."""
        SessionContext.require_permission(Permission.REPORT_EXPORT)
        SessionContext.require_permission(Permission.PRODUCTION_READ)
        path = self._validate_safe_output_path(output_path)

        records = self._production_repo.list_records(
            start_date=start_date, end_date=end_date, member_id=member_id
        )
        members = self._build_member_display_map()
        products = {p.id: p.name for p in self._product_repo.list_all(include_inactive=True)}

        headers = ["Data", "Cooperado", "Produto", "Quantidade", "Unidade", "Preço Unit. (R$)", "Total (R$)"]
        rows = [
            [
                r.production_date,
                members.get(r.member_id, ""),
                products.get(r.product_id, ""),
                r.quantity,
                r.unit,
                r.unit_price,
                r.total_value,
            ]
            for r in records
        ]

        distinct_units = sorted({_unit_name(r.unit) for r in records if (r.unit or "").strip()})
        if len(distinct_units) == 1:
            total_qty: Decimal | str = sum(
                (Decimal(str(r.quantity)) for r in records),
                Decimal("0.000"),
            ).quantize(Decimal("0.001"))
            unit_label = distinct_units[0]
        elif len(distinct_units) > 1:
            total_qty = ""
            unit_label = "Unidades mistas"
        else:
            total_qty = Decimal("0.000")
            unit_label = ""

        valued = [r.total_value for r in records if r.total_value is not None]
        unvalued_count = len(records) - len(valued)
        if not records or unvalued_count == 0:
            total_label = "Total"
            total_val: Decimal | str = sum(
                (Decimal(str(v)) for v in valued), Decimal("0.00")
            ).quantize(Decimal("0.01"))
        elif not valued:
            total_label = "Total (valores não informados)"
            total_val = ""
        else:
            total_label = "Total (valor conhecido parcial)"
            total_val = sum(
                (Decimal(str(v)) for v in valued), Decimal("0.00")
            ).quantize(Decimal("0.01"))

        summary_rows = [[total_label, "", "", total_qty, unit_label, "", total_val]]
        return ExportService.export_to_xlsx(
            "Produção",
            headers,
            rows,
            path,
            title=f"Colheitas Registradas — {config.app_name}",
            institutional_header=(
                f"{config.app_name} — {config.app_subtitle} | "
                f"Colheitas Registradas · v{config.version}"
            ),
            summary_rows=summary_rows,
        )

    def export_economic_indicators_xlsx(
        self,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
    ) -> Path:
        """Exporta indicadores econômicos em XLSX exigindo REPORT_EXPORT e permissão de leitura econômica."""
        SessionContext.require_permission(Permission.REPORT_EXPORT)
        SessionContext.require_any_permission(
            Permission.COSTS_READ,
            Permission.FINANCE_READ,
            Permission.REPORT_VIEW,
        )
        path = self._validate_safe_output_path(output_path)

        summary = self._economic_service.get_economic_report_summary(
            start_date=start_date, end_date=end_date
        )
        inds = summary.indicators
        headers = [
            "Produto",
            "Unidade",
            "Receita (R$)",
            "Custo Total (R$)",
            "CUP (R$)",
            "Custo do Vendido (R$)",
            "Margem Bruta (R$)",
            "Margem (%)",
            "Ponto de Equilíbrio",
            "Situação",
            "Custo Ainda Não Vendido (R$)",
        ]
        rows = [
            [
                i.display_name,
                i.product_unit,
                i.revenue,
                i.total_cost,
                i.unit_production_cost if i.unit_production_cost is not None else i.formatted_cup,
                i.cost_of_sold,
                i.gross_margin,
                i.gross_margin_pct if i.revenue else "—",
                i.break_even if i.break_even is not None else i.formatted_break_even,
                i.status_label,
                i.unsold_cost,
            ]
            for i in inds
        ]
        _, global_status_label = classify_economic_status(
            summary.total_revenue,
            summary.total_economic_costs,
            summary.global_margin,
        )
        # O total inclui o que não pertence a nenhuma linha; sem dizer isso, a soma "não fecha" (M9).
        outside_revenue = summary.total_revenue - sum((i.revenue for i in inds), Decimal("0.00"))
        outside_costs = summary.total_economic_costs - sum((i.total_cost for i in inds), Decimal("0.00"))
        outside_margin = summary.global_margin - sum((i.gross_margin for i in inds), Decimal("0.00"))
        outside_unsold = summary.unsold_cost - sum((i.unsold_cost for i in inds), Decimal("0.00"))
        if outside_revenue or outside_costs or outside_margin or outside_unsold:
            rows.append(
                [
                    "Fora das linhas acima (custo indireto não rateado, produto excluído ou inativo)",
                    "", outside_revenue, outside_costs, "", outside_revenue - outside_margin, outside_margin, "", "", "",
                    outside_unsold,
                ]
            )
        summary_rows = [
            [
                "Total Consolidado",
                "",
                summary.total_revenue,
                summary.total_economic_costs,
                "",
                summary.cost_of_sold,
                summary.global_margin,
                "",
                "",
                global_status_label,
                summary.unsold_cost,
            ]
        ]
        return ExportService.export_to_xlsx(
            "Indicadores_Economicos",
            headers,
            rows,
            path,
            title=f"Indicadores Econômicos — {config.app_name}",
            institutional_header=(
                f"{config.app_name} — {config.app_subtitle} | "
                f"Indicadores Econômicos · v{config.version}"
            ),
            summary_rows=summary_rows,
        )

    def generate_contribution_accountability_pdf(
        self,
        start_date: date | None,
        end_date: date | None,
        output_path: str | Path,
        *,
        contribution_service=None,
    ) -> Path:
        """Emite PDF A4 formal de Prestação de Contas das Contribuições e Despesas (CND12)."""
        from coopera.application.contribution_service import (
            PRIVATE_AGGREGATE_LABEL,
            ContributionService,
        )

        SessionContext.require_permission(Permission.REPORT_VIEW)
        SessionContext.require_any_permission(Permission.FINANCE_READ, Permission.REPORT_EXPORT)
        path = self._validate_safe_output_path(output_path)

        d_start = start_date or date(2000, 1, 1)
        d_end = end_date or date.max  # sem período, até o último lançamento, como no Financeiro
        svc = contribution_service or ContributionService()
        report = svc.build_accountability_report(d_start, d_end)

        period_label = (
            f"Período: {format_date(start_date)} até {format_date(end_date)}"
            if start_date and end_date
            else "Período: Histórico Consolidado"
        )
        header = self._get_coop_header_html(
            "Prestação de Contas — Contribuições Operacionais",
            period_label,
        )

        modality_labels = {
            "COOP_LED": "Conduzida pela Cooperativa",
            "MEDIATED_DIRECT": "Negociação Mediada / Direta",
            "PRIVATE_MEMBER": "Venda Particular Declarada",
        }

        summary_html = f"""
        <div style="background-color: #F0FDF4; border-left: 4px solid #075E3B; padding: 8px 10px;
                    margin-bottom: 12px; font-family: sans-serif; font-size: 8.5pt; color: #16472C;">
            <b>Configuração de políticas:</b> {html.escape(report.policy_configuration_note, quote=True)}
        </div>
        <table width="100%" cellpadding="6" cellspacing="0" style="margin-bottom: 14px; font-family: sans-serif;">
            <tr>
                <td width="25%" valign="top" style="background-color: #E6F4EE; border-left: 4px solid #075E3B; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #16472C; font-weight: bold;">ARRECADADO (RETIDO + PAGO)</div>
                    <div style="font-size: 11.5pt; color: #10331F; font-weight: bold; margin-top: 4px;">{format_currency(report.total_collected)}</div>
                </td>
                <td width="25%" valign="top" style="background-color: #FEF3C7; border-left: 4px solid #D97706; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #92400E; font-weight: bold;">PENDENTE (APURADO + RECONHECIDO)</div>
                    <div style="font-size: 11.5pt; color: #78350F; font-weight: bold; margin-top: 4px;">{format_currency(report.total_pending)}</div>
                </td>
                <td width="25%" valign="top" style="background-color: #F1F5F9; border-left: 4px solid #64748B; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #334155; font-weight: bold;">CANCELADO</div>
                    <div style="font-size: 11.5pt; color: #1E293B; font-weight: bold; margin-top: 4px;">{format_currency(report.total_cancelled)}</div>
                </td>
                <td width="25%" valign="top" style="background-color: #FEF2F2; border-left: 4px solid #B91C1C; padding: 8px;">
                    <div style="font-size: 7.5pt; color: #991B1B; font-weight: bold;">DESPESAS OPERACIONAIS</div>
                    <div style="font-size: 11.5pt; color: #7F1D1D; font-weight: bold; margin-top: 4px;">{format_currency(report.total_operational_expenses)}</div>
                    <div style="font-size: 7.5pt; margin-top: 3px;">{html.escape(report.refunds_note)}</div>
                </td>
            </tr>
        </table>
        """

        policy_rows = ""
        for item in report.by_policy:
            rate_str = (
                f"{item.applied_rate_percent:.2f}%".replace(".", ",")
                if item.applied_rate_percent is not None
                else "—" if item.policy_name == PRIVATE_AGGREGATE_LABEL  # Inc 160: linha agregada
                else "Não config."
            )
            mod_str = html.escape(modality_labels.get(item.modality, item.modality), quote=True)
            ref_str = html.escape(item.reference_document or "—", quote=True)
            policy_rows += f"""
            <tr>
                <td style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt; font-weight: bold;">{html.escape(item.policy_name, quote=True)}</td>
                <td style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt;">{mod_str}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt;">{rate_str}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt;">{item.assessments_count}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt;">{format_currency(item.total_base_amount)}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt; font-weight: bold; color: #075E3B;">{format_currency(item.total_collected_amount)}</td>
                <td align="right" style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt;">{format_currency(item.total_pending_amount)}</td>
                <td style="padding: 5px 3px; border-bottom: 1px solid #E2E8F0; font-size: 7.5pt; color: #475569;">{ref_str}</td>
            </tr>
            """
        if not policy_rows:
            policy_rows = (
                '<tr><td colspan="8" align="center" style="padding: 10px; color: #475569; font-size: 8.5pt;">'
                "Nenhuma contribuição apurada no período selecionado.</td></tr>"
            )

        exp_rows = ""
        for cat in report.expenses_by_category:
            exp_rows += f"""
            <tr>
                <td style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold;">{html.escape(cat.category_name, quote=True)}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt;">{cat.transactions_count}</td>
                <td align="right" style="padding: 5px; border-bottom: 1px solid #E2E8F0; font-size: 8.5pt; font-weight: bold; color: #991B1B;">{format_currency(cat.total_amount)}</td>
            </tr>
            """
        if not exp_rows:
            exp_rows = (
                '<tr><td colspan="3" align="center" style="padding: 10px; color: #475569; font-size: 8.5pt;">'
                "Nenhuma saída operacional registrada no período.</td></tr>"
            )

        body_html = f"""
        {header}
        {summary_html}
        <h3 style="font-family: sans-serif; color: #075E3B; font-size: 10.5pt; margin: 12px 0 6px 0;">
            1. Contribuições por Política e Modalidade
        </h3>
        <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif;">
            <thead>
                <tr style="background-color: #F1F5F9;">
                    <th width="19%" align="left" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Política</th>
                    <th width="15%" align="left" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Modalidade</th>
                    <th width="8%" align="right" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Taxa</th>
                    <th width="6%" align="right" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Qtd.</th>
                    <th width="14%" align="right" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Base</th>
                    <th width="14%" align="right" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Arrecadado</th>
                    <th width="13%" align="right" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Pendente</th>
                    <th width="11%" align="left" style="padding: 6px 3px; font-size: 7.5pt; border-bottom: 2px solid #CBD5E1;">Referência</th>
                </tr>
            </thead>
            <tbody>{policy_rows}</tbody>
        </table>

        <h3 style="font-family: sans-serif; color: #075E3B; font-size: 10.5pt; margin: 16px 0 6px 0;">
            2. Despesas Operacionais do Período por Categoria
        </h3>
        <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse; font-family: sans-serif;">
            <thead>
                <tr style="background-color: #F1F5F9;">
                    <th align="left" style="padding: 6px 5px; font-size: 8pt; border-bottom: 2px solid #CBD5E1;">Categoria de Despesa</th>
                    <th align="right" style="padding: 6px 5px; font-size: 8pt; border-bottom: 2px solid #CBD5E1;">Lançamentos</th>
                    <th align="right" style="padding: 6px 5px; font-size: 8pt; border-bottom: 2px solid #CBD5E1;">Total (R$)</th>
                </tr>
            </thead>
            <tbody>{exp_rows}</tbody>
        </table>

        <div style="margin-top: 14px; padding: 8px 10px; background-color: #F8FAFC; border: 1px solid #CBD5E1;
                    font-family: sans-serif; font-size: 8pt; color: #334155;">
            {html.escape(report.transparency_note, quote=True)}
        </div>
        {self._get_footer_signatures_html()}
        """
        return self.render_html_to_pdf(f"<html><body>{body_html}</body></html>", path)
