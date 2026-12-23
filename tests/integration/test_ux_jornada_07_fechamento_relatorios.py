# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação de UX — Jornada 07: Fechamento e relatórios.

Percorre de ponta a ponta a Central de Relatórios e Documentos (`ReportsView`,
`DocumentsPanel`, `ReportService`, `ExportService`), abrindo e inspecionando
os arquivos reais gerados (PDF, CSV e XLSX) com dados sintéticos, desvios
realistas, privacidade/RBAC e testes vermelhos que documentam cada atrito
reproduzido (`J7-01` a `J7-06`).
"""

from __future__ import annotations

import codecs
import csv
import os
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import openpyxl
import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
)

from coopera.application.bootstrap import build_application_services
from coopera.application.cooperative_service import CooperativeUpdateDTO
from coopera.application.dtos import (
    BuyerCreateDTO,
    CommercialOperationCreateDTO,
    ContributionPolicyCreateDTO,
    EconomicIndicatorsDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    OperationalDocumentCreateDTO,
    ProductCreateDTO,
    ProductionCostCreateDTO,
    ProductionRecordCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    TransactionCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import (
    ReceivingDecisionDTO,
    ReceivingProposalDTO,
)
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import (
    AllocationMethod,
    BuyerType,
    CommercialModality,
    CostCategory,
    DocumentEntityType,
    MovementType,
    TransactionType,
    UserRole,
)
from coopera.infrastructure.reports.pyside_pdf_renderer import PySidePdfRenderer
from coopera.presentation.views.documents_panel import DocumentsPanel
from coopera.presentation.views.economic_view import EconomicView
from coopera.presentation.views.reports_view import ReportsView

D = Decimal


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _login(role: UserRole = UserRole.ADMINISTRADOR, username: str | None = None) -> None:
    SessionContext.set_current_user(
        UserDTO(
            id=str(uuid4()),
            username=username or f"ux.j7.{role.value.lower()}",
            full_name=f"Operador {role.value}",
            role=role,
        )
    )


def _valid_cpf(seed: int) -> str:
    """Gera CPF sintético válido (11 dígitos) determinístico e único para testes."""
    raw = f"{100_000_000 + seed * 123_457:09d}"
    base = [int(ch) for ch in raw]
    if len(set(base)) == 1:
        base[-1] = (base[-1] % 9) + 1
    s1 = sum(d * w for d, w in zip(base, range(10, 1, -1), strict=True))
    d1 = 0 if (s1 % 11) < 2 else 11 - (s1 % 11)
    base.append(d1)
    s2 = sum(d * w for d, w in zip(base, range(11, 1, -1), strict=True))
    d2 = 0 if (s2 % 11) < 2 else 11 - (s2 % 11)
    base.append(d2)
    return "".join(str(d) for d in base)


def _valid_cnpj() -> str:
    """Gera CNPJ sintético válido (14 dígitos) para testes."""
    base = [1, 2, 3, 4, 5, 6, 7, 8, 0, 0, 0, 1]
    w1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    s1 = sum(d * w for d, w in zip(base, w1, strict=True))
    d1 = 0 if (s1 % 11) < 2 else 11 - (s1 % 11)
    base.append(d1)
    w2 = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    s2 = sum(d * w for d, w in zip(base, w2, strict=True))
    d2 = 0 if (s2 % 11) < 2 else 11 - (s2 % 11)
    base.append(d2)
    return "".join(str(d) for d in base)


class _CapturingPdfRenderer:
    """Captura o HTML exato gerado e, quando solicitado, renderiza o PDF real via PySidePdfRenderer."""

    def __init__(self, *, render_real: bool = True) -> None:
        self._render_real = render_real
        self._real = PySidePdfRenderer() if render_real else None
        self.captured_html: list[str] = []

    def render_html_to_pdf(self, html_content: str, output_path: str | Path) -> Path:
        self.captured_html.append(html_content)
        if self._render_real and self._real is not None:
            return self._real.render_html_to_pdf(html_content, output_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4\n%%EOF\n")
        return out


def _set_period(view: ReportsView, start: date, end: date) -> None:
    view.radio_custom.setChecked(True)
    view.date_start.setDate(QDate(start.year, start.month, start.day))
    view.date_end.setDate(QDate(end.year, end.month, end.day))


def _seed_closing_world(svcs):
    """Cria cenário sintético rico de fechamento mensal (dez/2026)."""
    svcs.cooperative_service.update_cooperative(
        CooperativeUpdateDTO(
            trade_name="Cooperativa Agroextrativista São João do Igarapé",
            legal_name="Cooperativa Agroextrativista São João do Igarapé Ltda.",
            cnpj=_valid_cnpj(),
            city="Santarém",
            state="PA",
        )
    )

    joao_cpf = _valid_cpf(11)
    joao = svcs.member_service.create_member(
        MemberCreateDTO(
            name="João Conceição da Silva — Produtor Agroextrativista de Base Familiar",
            cpf=joao_cpf,
            internal_code="00123",
            community="Comunidade São José do Tapajós",
            admission_date=date(2024, 5, 10),
        )
    )
    # Mais 4 cooperados na mesma comunidade (com variações de caixa/acento) -> >= 5
    other_members = []
    for idx, comm in enumerate(
        [
            "comunidade sao jose do tapajos",
            "Comunidade São José do Tapajós ",
            "COMUNIDADE SÃO JOSÉ DO TAPAJÓS",
            "Comunidade Sao José do Tapajós",
        ],
        start=2,
    ):
        other_members.append(
            svcs.member_service.create_member(
                MemberCreateDTO(
                    name=f"Maria Produtora {idx}",
                    cpf=_valid_cpf(20 + idx),
                    internal_code=f"00{idx:03d}",
                    community=comm,
                    admission_date=date(2024, 6, idx),
                )
            )
        )
    # 2 cooperados em comunidade pequena (<5 -> COMUNIDADE-OUTRAS no extrator LGPD)
    small_comm_members = []
    for idx in range(2):
        small_comm_members.append(
            svcs.member_service.create_member(
                MemberCreateDTO(
                    name=f"Pedro Pequeno {idx + 1}",
                    cpf=_valid_cpf(40 + idx),
                    community="Comunidade Igarapé Pequeno",
                    admission_date=date(2025, 1, 15),
                )
            )
        )

    acai = svcs.product_service.create_product(
        ProductCreateDTO(name="Açaí (Fruto)", default_unit="kg", category="Fruto")
    )
    andiroba = svcs.product_service.create_product(
        ProductCreateDTO(name="Óleo de Andiroba", default_unit="L", category="Óleo")
    )
    castanha = svcs.product_service.create_product(
        ProductCreateDTO(name="Castanha Histórica", default_unit="kg", category="Castanha")
    )

    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Associação Mercantil Tapajós Ltda.", buyer_type=BuyerType.ATACADISTA)
    )

    # Produções (dez/2026): uma valorada com 3 casas + centavos, uma sem valor e outra em L
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=joao.id,
            product_id=acai.id,
            quantity=D("125.375"),
            unit="kg",
            production_date=date(2026, 12, 3),
            unit_price=D("8.00"),
            total_value=D("1003.00"),
            notes="Lote SAF-01",
        )
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=joao.id,
            product_id=andiroba.id,
            quantity=D("12.500"),
            unit="L",
            production_date=date(2026, 12, 6),
            unit_price=None,
            total_value=None,
            notes="Extração artesanal pendente de preço",
        )
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=other_members[0].id,
            product_id=castanha.id,
            quantity=D("50.000"),
            unit="kg",
            production_date=date(2026, 12, 8),
            unit_price=D("10.00"),
            total_value=D("500.00"),
        )
    )

    # Estoque e vendas: uma confirmada e uma cancelada
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=acai.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=D("200.000"),
            unit="kg",
            notes="Entrada safra dezembro",
            movement_date=date(2026, 12, 4),
        )
    )
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=castanha.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=D("50.000"),
            unit="kg",
            notes="Entrada castanha",
            movement_date=date(2026, 12, 8),
        )
    )

    sale_ok = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 12, 10),
            items=[
                SaleItemCreateDTO(
                    product_id=acai.id,
                    quantity=D("100.000"),
                    unit="kg",
                    unit_price=D("15.75"),
                ),
                SaleItemCreateDTO(
                    product_id=castanha.id,
                    quantity=D("10.000"),
                    unit="kg",
                    unit_price=D("20.00"),
                ),
            ],
            notes="Venda institucional dez/2026",
        )
    )
    sale_cancelled = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 12, 11),
            items=[
                SaleItemCreateDTO(
                    product_id=acai.id,
                    quantity=D("50.000"),
                    unit="kg",
                    unit_price=D("15.75"),
                )
            ],
            notes="Venda cancelada por desistência",
        )
    )
    svcs.sale_service.cancel_sale(sale_cancelled.id)

    # Inativa produto histórico depois de ter produção e venda no período
    svcs.product_service.deactivate_product(castanha.id)

    # Lançamentos financeiros (incluindo centavos, estorno e payloads de injeção de fórmula)
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)

    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
            amount=D("1575.00"),
            description="Recebimento venda açaí dez/2026",
            transaction_date=date(2026, 12, 12),
            member_id=joao.id,
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
            amount=D("100.33"),
            description="=SUM(A1:A2) Aporte extraordinário",
            transaction_date=date(2026, 12, 13),
            member_id=joao.id,
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            amount=D("420.17"),
            description="Repasse ao cooperado João",
            transaction_date=date(2026, 12, 14),
            member_id=joao.id,
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            amount=D("55.16"),
            description="-100 Estorno tarifa bancária",
            transaction_date=date(2026, 12, 15),
            member_id=None,
        )
    )

    # Custos diretos e indiretos no período
    svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            category=CostCategory.LABOR,
            allocation_method=AllocationMethod.DIRECT,
            description="Coleta comunitária açaí",
            amount=D("450.00"),
            cost_date=date(2026, 12, 9),
            product_id=acai.id,
        )
    )
    svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            category=CostCategory.INDIRECT,
            allocation_method=AllocationMethod.PROPORTIONAL,
            description="Energia e manutenção da sede",
            amount=D("125.50"),
            cost_date=date(2026, 12, 16),
            product_id=None,
        )
    )

    # Recebimento físico em custódia aceito para aparecer no Extrato Individual
    origin = svcs.receiving_service.create_origin(joao.id, "Porto Comunitário São José")
    rec_id = str(uuid4())
    rec = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rec_id,
            member_id=joao.id,
            origin_id=origin.id,
            product_id=acai.id,
            unit="kg",
            measurement_mode="DIRECT",
            occurred_on=date(2026, 12, 5),
            measured_quantity=D("40.000"),
            notes="Entrega em custódia dez/2026",
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rec.id,
            command_id=str(uuid4()),
            expected_version=rec.version,
            accepted_quantity=D("40.000"),
            reason="Conferência de peso aprovada",
        )
    )

    return {
        "joao": joao,
        "joao_cpf": joao_cpf,
        "other_members": other_members,
        "small_comm_members": small_comm_members,
        "acai": acai,
        "andiroba": andiroba,
        "castanha": castanha,
        "buyer": buyer,
        "sale_ok": sale_ok,
        "sale_cancelled": sale_cancelled,
    }


def _make_reports_view(svcs, renderer: _CapturingPdfRenderer) -> ReportsView:
    svcs.report_service.pdf_renderer = renderer
    view = ReportsView(
        report_service=svcs.report_service,
        member_service=svcs.member_service,
        document_service=svcs.document_service,
        contribution_service=svcs.contribution_service,
    )
    view.refresh()
    return view


def _cleanup_widget(widget) -> None:
    widget.close()
    widget.deleteLater()
    QApplication.processEvents()


# ---------------------------------------------------------------------------
# 1. Caminho feliz: integridade financeira, padrão BR, filtros, PDF/CSV/XLSX
# ---------------------------------------------------------------------------


def test_j7_happy_path_integridade_financeira_pdf_csv_xlsx(
    db_session, tmp_path: Path, monkeypatch
):
    """Confere valores, totais, filtros, acentos, fórmulas e LGPD abrindo cada arquivo gerado."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    world = _seed_closing_world(svcs)
    renderer = _CapturingPdfRenderer()
    view = _make_reports_view(svcs, renderer)

    start_d = date(2026, 12, 1)
    end_d = date(2026, 12, 31)
    _set_period(view, start_d, end_d)

    info_msgs: list[tuple[str, str]] = []
    err_msgs: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, title, text, *_a: info_msgs.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, title, text, *_a: err_msgs.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, title, text, *_a: err_msgs.append((title, text))),
    )

    def _run_save(handler, out_file: Path) -> None:
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *_a, **_kw: (str(out_file), "")),
        )
        handler()

    # 1) Financeiro PDF + XLSX
    fin_pdf = tmp_path / "fin_dez_2026.pdf"
    fin_xlsx = tmp_path / "fin_dez_2026.xlsx"
    _run_save(view._generate_financial_pdf, fin_pdf)
    fin_html = renderer.captured_html[-1]
    _run_save(view._export_financial_xlsx, fin_xlsx)

    assert not err_msgs, f"Erros inesperados na exportação financeira: {err_msgs}"
    assert fin_pdf.exists() and fin_pdf.read_bytes().startswith(b"%PDF-")
    assert str(fin_pdf) in info_msgs[-2][1]
    assert str(fin_xlsx) in info_msgs[-1][1]

    # Confere coincidência exata com FinanceService (centavos e estorno)
    fin_summary = svcs.finance_service.get_period_summary(start_date=start_d, end_date=end_d)
    assert fin_summary.total_income == D("1675.33")
    assert fin_summary.total_expenses == D("475.33")
    assert fin_summary.net_balance == D("1200.00")

    assert "Cooperativa Agroextrativista São João do Igarapé" in fin_html
    assert "Santarém/PA" in fin_html
    assert "Período: 01/12/2026 até 31/12/2026" in fin_html
    assert "R$ 1.675,33" in fin_html
    assert "R$ 475,33" in fin_html
    assert "R$ 1.200,00" in fin_html
    assert "12/12/2026" in fin_html

    wb_fin = openpyxl.load_workbook(fin_xlsx, data_only=False)
    ws_fin = wb_fin["Financeiro"]
    # Linha 1 = cabeçalho institucional, linha 2 = cabeçalho da tabela, dados nas linhas 3..6, resumo nas linhas 7..9
    fin_all_rows = list(ws_fin.iter_rows(min_row=3, values_only=False))
    fin_rows = [r for r in fin_all_rows if str(r[1].value) != "Resumo"]
    fin_summary_rows = [r for r in fin_all_rows if str(r[1].value) == "Resumo"]
    assert len(fin_rows) == 4
    assert len(fin_summary_rows) == 3
    xlsx_in = sum(
        (D(str(r[5].value)) for r in fin_rows if str(r[1].value) == "Entrada"),
        D("0.00"),
    )
    xlsx_out = sum(
        (D(str(r[5].value)) for r in fin_rows if str(r[1].value) == "Saída"),
        D("0.00"),
    )
    assert xlsx_in == fin_summary.total_income
    assert xlsx_out == fin_summary.total_expenses
    assert (xlsx_in - xlsx_out) == fin_summary.net_balance
    # Datas nativas do Excel com formato dd/mm/yyyy
    assert all(r[0].is_date and r[0].number_format == "dd/mm/yyyy" for r in fin_rows)
    # Linhas de resumo no rodapé coincidem ao centavo com FinanceService
    summary_map = {str(r[3].value): D(str(r[5].value)) for r in fin_summary_rows}
    assert summary_map == {
        "Total de Entradas": fin_summary.total_income,
        "Total de Saídas": fin_summary.total_expenses,
        "Saldo Operacional": fin_summary.net_balance,
    }
    # Valor monetário sai como número formatado, não texto
    assert all(r[5].data_type == "n" for r in fin_rows)
    assert all("#,##0.00" in str(r[5].number_format) for r in fin_rows)
    # Proteção contra injeção de fórmulas em XLSX
    descs = [str(r[3].value) for r in fin_rows]
    assert any(d.startswith("'=SUM(A1:A2)") for d in descs)
    assert any(d.startswith("'-100 Estorno") for d in descs)
    # Zeros à esquerda preservados no código interno exibido do cooperado
    member_cells = [r[4] for r in fin_rows if r[4].value]
    assert any("00123" in str(c.value) and c.data_type == "s" for c in member_cells)
    wb_fin.close()

    # 2) Produção PDF + XLSX (todos e filtrado por cooperado)
    prod_all_pdf = tmp_path / "prod_all.pdf"
    prod_joao_pdf = tmp_path / "prod_joao.pdf"
    prod_joao_xlsx = tmp_path / "prod_joao.xlsx"

    view.member_combo.setCurrentIndex(0)  # Todos os Cooperados
    _run_save(view._generate_production_pdf, prod_all_pdf)
    prod_all_html = renderer.captured_html[-1]
    assert prod_all_pdf.read_bytes().startswith(b"%PDF-")
    assert "3 colheitas" in prod_all_html
    assert "175,375 kg" in prod_all_html
    assert "12,50 L" in prod_all_html
    assert "R$ 1.503,00" in prod_all_html
    assert "1 registro sem avaliação econômica pendente" in prod_all_html

    joao_idx = view.member_combo.findData(world["joao"].id)
    assert joao_idx > 0
    view.member_combo.setCurrentIndex(joao_idx)
    _run_save(view._generate_production_pdf, prod_joao_pdf)
    prod_joao_html = renderer.captured_html[-1]
    _run_save(view._export_production_xlsx, prod_joao_xlsx)

    assert "2 colheitas" in prod_joao_html
    assert "Maria Produtora 2" not in prod_joao_html
    assert "R$ 1.003,00" in prod_joao_html

    wb_prod = openpyxl.load_workbook(prod_joao_xlsx, data_only=False)
    ws_prod = wb_prod["Produção"]
    prod_all_rows = list(ws_prod.iter_rows(min_row=3, values_only=True))
    prod_rows = prod_all_rows[:-1]
    prod_total_row = prod_all_rows[-1]
    assert len(prod_rows) == 2
    assert all("Maria Produtora 2" not in str(r[1]) for r in prod_rows)
    assert sum((D(str(r[6])) for r in prod_rows if r[6] is not None), D("0.00")) == D("1003.00")
    # Unidades mistas (kg + L) não são somadas; preço unitário não é somado; valor parcial somado
    assert prod_total_row[3] in (None, "")
    assert prod_total_row[4] == "Unidades mistas"
    assert prod_total_row[5] in (None, "")
    assert D(str(prod_total_row[6])) == D("1003.00")
    wb_prod.close()

    # 3) Econômico PDF + XLSX (venda cancelada de R$ 787,50 NÃO pode entrar)
    econ_pdf = tmp_path / "econ_dez_2026.pdf"
    econ_xlsx = tmp_path / "econ_dez_2026.xlsx"
    _run_save(view._generate_economic_pdf, econ_pdf)
    econ_html = renderer.captured_html[-1]
    _run_save(view._export_economic_xlsx, econ_xlsx)

    econ_summary = svcs.economic_service.get_economic_report_summary(
        start_date=start_d, end_date=end_d
    )
    assert econ_summary.total_revenue == D("1775.00")  # 1575,00 + 200,00 (exclui cancelada 787,50)
    assert econ_summary.total_economic_costs == D("575.50")
    # Açaí: vendeu 100 dos 240 kg que chegaram (200 + 40), com custo de R$ 450 → 187,50 do vendido.
    assert (econ_summary.global_margin, econ_summary.unsold_cost) == (D("1462.00"), D("262.50"))
    assert econ_pdf.read_bytes().startswith(b"%PDF-")
    assert "R$ 1.775,00" in econ_html
    assert "R$ 575,50" in econ_html
    assert "R$ 1.462,00" in econ_html
    assert "Castanha Histórica (Inativo)" in econ_html

    wb_econ = openpyxl.load_workbook(econ_xlsx, data_only=False)
    ws_econ = wb_econ["Indicadores_Economicos"]
    econ_all_rows = list(ws_econ.iter_rows(min_row=3, values_only=True))
    econ_rows = econ_all_rows[:-1]
    econ_total_row = econ_all_rows[-1]
    total_rev_xlsx = sum((D(str(r[2])) for r in econ_rows), D("0.00"))
    total_cost_xlsx = sum((D(str(r[3])) for r in econ_rows), D("0.00"))
    assert total_rev_xlsx == econ_summary.total_revenue
    assert total_cost_xlsx == econ_summary.total_economic_costs
    assert econ_total_row[0] == "Total Consolidado"
    assert D(str(econ_total_row[2])) == econ_summary.total_revenue
    assert D(str(econ_total_row[3])) == econ_summary.total_economic_costs
    assert D(str(econ_total_row[5])) == econ_summary.cost_of_sold == D("313.00")
    assert D(str(econ_total_row[6])) == econ_summary.global_margin
    assert econ_total_row[4] in (None, "")  # CUP nunca somado
    assert econ_total_row[7] in (None, "")  # Margem (%) nunca somada
    assert econ_total_row[8] in (None, "")  # Ponto de equilíbrio nunca somado
    wb_econ.close()

    # 4) Extrato Individual do Cooperado PDF
    indiv_pdf = tmp_path / "extrato_joao.pdf"
    indiv_idx = view.individual_member_combo.findData(world["joao"].id)
    assert indiv_idx > 0
    view.individual_member_combo.setCurrentIndex(indiv_idx)
    _run_save(view._generate_member_statement_pdf, indiv_pdf)
    indiv_html = renderer.captured_html[-1]
    assert indiv_pdf.read_bytes().startswith(b"%PDF-")
    assert "João Conceição da Silva — Produtor Agroextrativista de Base Familiar" in indiv_html
    assert "Porto Comunitário São José" in indiv_html
    assert "40,00 kg" in indiv_html
    # Nota sobre lançamento sem vínculo sem vazar descrição nem valor da tarifa
    assert "Nota sobre lançamentos sem vínculo" in indiv_html
    assert "Estorno tarifa bancária" not in indiv_html
    assert "55,16" not in indiv_html

    # 5) Prestação de Contas das Contribuições PDF
    contrib_pdf = tmp_path / "prestacao_contribuicoes.pdf"
    _run_save(view._generate_contribution_accountability_pdf, contrib_pdf)
    contrib_html = renderer.captured_html[-1]
    assert contrib_pdf.read_bytes().startswith(b"%PDF-")
    assert "R$ 475,33" in contrib_html

    # 6) Base Analítica LGPD (XLSX multi-aba e CSV)
    lgpd_xlsx = tmp_path / "base_lgpd.xlsx"
    lgpd_csv = tmp_path / "base_lgpd.csv"
    _run_save(view._export_research_xlsx, lgpd_xlsx)
    _run_save(view._export_research_csv, lgpd_csv)

    wb_lgpd = openpyxl.load_workbook(lgpd_xlsx, data_only=False)
    assert set(wb_lgpd.sheetnames) == {
        "Cooperados_Anonimizados",
        "Entregas_Producao",
        "Comercializacao_Vendas",
        "Custos_Producao",
    }
    all_lgpd_text = "\n".join(
        str(val)
        for name in wb_lgpd.sheetnames
        for row in wb_lgpd[name].iter_rows(values_only=True)
        for val in row
        if val is not None
    )
    assert "João Conceição" not in all_lgpd_text
    assert world["joao_cpf"] not in all_lgpd_text
    assert "COMUNIDADE-OUTRAS" in all_lgpd_text
    assert "COMUNIDADE-01" in all_lgpd_text
    # Venda cancelada (50 kg / R$ 787,50) não aparece na aba Comercializacao_Vendas
    sales_rows = list(wb_lgpd["Comercializacao_Vendas"].iter_rows(min_row=3, values_only=True))
    assert len(sales_rows) == 2
    assert sum((D(str(r[6])) for r in sales_rows), D("0.00")) == D("1775.00")
    # Todas as datas saem como AAAA-MM (sem dia)
    for row in sales_rows:
        assert len(str(row[0])) == 7 and str(row[0]) == "2026-12"
    wb_lgpd.close()

    # Confere CSV: UTF-8 BOM, separador ';', acentos preservados, sem nomes civis
    raw_csv = lgpd_csv.read_bytes()
    assert raw_csv.startswith(codecs.BOM_UTF8)
    decoded = raw_csv.decode("utf-8-sig")
    assert "João Conceição" not in decoded
    assert "Açaí (Fruto)" in decoded
    parsed_csv = list(csv.reader(decoded.splitlines(), delimiter=";"))
    assert parsed_csv[0][0] == "Data_Colheita"
    assert len(parsed_csv) == 4  # cabeçalho + 3 produções
    _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 2. Fechamento: período sem movimento, negativo, cancelamento e sobrescrita
# ---------------------------------------------------------------------------


def test_j7_fechamento_sem_movimento_negativo_cancelamento_e_sobrescrita(
    db_session, tmp_path: Path, monkeypatch
):
    """Confere períodos vazios, resultado negativo, cancelamento do diálogo e sobrescrita atômica."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    prod = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Nativo", default_unit="kg", category="Amêndoa")
    )
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Regional", buyer_type=BuyerType.ATACADISTA)
    )
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=prod.id,
            movement_type=MovementType.ENTRY_PRODUCTION,
            quantity=D("20.000"),
            unit="kg",
            notes="Entrada fev/2026",
            movement_date=date(2026, 2, 1),
        )
    )
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 2, 10),
            items=[
                SaleItemCreateDTO(
                    product_id=prod.id, quantity=D("10.000"), unit="kg", unit_price=D("10.00")
                )
            ],
        )
    )
    svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            category=CostCategory.TRANSPORT,
            allocation_method=AllocationMethod.DIRECT,
            description="Frete fluvial extraordinário",
            amount=D("500.00"),
            cost_date=date(2026, 2, 12),
            product_id=prod.id,
        )
    )
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
            amount=D("200.15"),
            description="Entrada parcial",
            transaction_date=date(2026, 2, 5),
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            amount=D("850.40"),
            description="Despesa operacional elevada",
            transaction_date=date(2026, 2, 15),
        )
    )

    renderer = _CapturingPdfRenderer()
    view = _make_reports_view(svcs, renderer)
    warnings: list[tuple[str, str]] = []
    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, title, text, *_a: warnings.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, title, text, *_a: infos.append((title, text))),
    )

    # A) Período inválido (início > fim) não abre diálogo de arquivo
    _set_period(view, date(2026, 12, 31), date(2026, 12, 1))
    dialog_opened = False

    def _fail_if_opened(*_a, **_kw):
        nonlocal dialog_opened
        dialog_opened = True
        return ("", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(_fail_if_opened))
    view._generate_financial_pdf()
    assert not dialog_opened
    assert warnings and "Período inválido" in warnings[-1][0]

    # B) Cancelar diálogo de salvar não cria arquivo nem exibe erro
    _set_period(view, date(2025, 1, 1), date(2025, 1, 31))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *_a, **_kw: ("", "")))
    before_infos = len(infos)
    before_warnings = len(warnings)
    view._generate_financial_pdf()
    assert len(infos) == before_infos
    assert len(warnings) == before_warnings

    # C) Período sem movimento (jan/2025): PDFs e XLSX íntegros e sem quebras
    empty_fin_pdf = tmp_path / "vazio_fin.pdf"
    empty_prod_pdf = tmp_path / "vazio_prod.pdf"
    empty_econ_pdf = tmp_path / "vazio_econ.pdf"
    empty_fin_xlsx = tmp_path / "vazio_fin.xlsx"
    for handler, target in [
        (view._generate_financial_pdf, empty_fin_pdf),
        (view._generate_production_pdf, empty_prod_pdf),
        (view._generate_economic_pdf, empty_econ_pdf),
        (view._export_financial_xlsx, empty_fin_xlsx),
    ]:
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *_a, _t=target, **_kw: (str(_t), "")),
        )
        handler()

    assert "Nenhum lançamento no período selecionado." in renderer.captured_html[-3]
    assert "R$ 0,00" in renderer.captured_html[-3]
    assert "Nenhum registro de produção encontrado." in renderer.captured_html[-2]
    assert "0,00 un." in renderer.captured_html[-2]
    assert "Cacau Nativo" in renderer.captured_html[-1]  # produto ativo sem movimento no período

    wb_empty = openpyxl.load_workbook(empty_fin_xlsx, data_only=False)
    ws_empty = wb_empty["Financeiro"]
    empty_rows = list(ws_empty.iter_rows(min_row=3, values_only=True))
    assert [r for r in empty_rows if r[1] != "Resumo"] == []
    empty_summary = {r[3]: D(str(r[5])) for r in empty_rows if r[1] == "Resumo"}
    assert empty_summary == {
        "Total de Entradas": D("0.00"),
        "Total de Saídas": D("0.00"),
        "Saldo Operacional": D("0.00"),
    }
    wb_empty.close()

    # D) Período com resultado negativo (fev/2026) + sobrescrita atômica de arquivo existente
    _set_period(view, date(2026, 2, 1), date(2026, 2, 28))
    neg_fin_pdf = tmp_path / "neg_fin.pdf"
    neg_fin_pdf.write_bytes(b"conteudo-antigo-a-sobrescrever")
    neg_econ_xlsx = tmp_path / "neg_econ.xlsx"
    neg_econ_xlsx.write_bytes(b"conteudo-antigo")

    for handler, target in [
        (view._generate_financial_pdf, neg_fin_pdf),
        (view._export_economic_xlsx, neg_econ_xlsx),
    ]:
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *_a, _t=target, **_kw: (str(_t), "")),
        )
        handler()

    assert neg_fin_pdf.read_bytes().startswith(b"%PDF-")
    assert "R$ -650,25" in renderer.captured_html[-1]
    wb_neg = openpyxl.load_workbook(neg_econ_xlsx, data_only=False)
    ws_neg = wb_neg["Indicadores_Economicos"]
    neg_row = next(ws_neg.iter_rows(min_row=3, values_only=True))
    assert D(str(neg_row[2])) == D("100.00")
    assert D(str(neg_row[3])) == D("500.00")
    # Metade do produto foi vendida: desconta metade do custo de R$ 500.
    assert (D(str(neg_row[6])), D(str(neg_row[10]))) == (D("-150.00"), D("250.00"))
    wb_neg.close()

    # E) Tentativa de salvar dentro da pasta interna de dados (data_dir) é bloqueada
    protected_target = config.data_dir / "tentativa_indevida.xlsx"
    with pytest.raises(ValueError):
        svcs.report_service.export_financial_xlsx(
            date(2026, 2, 1), date(2026, 2, 28), protected_target
        )
    _cleanup_widget(view)


# ---------------------------------------------------------------------------
# 3. Privacidade (vendas particulares) e RBAC nos serviços
# ---------------------------------------------------------------------------


def test_j7_privacidade_vendas_particulares_e_rbac(db_session, tmp_path: Path):
    """Garante ocultação de vendas particulares sem PRIVATE_MEMBER_READ e bloqueios de RBAC."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    member = svcs.member_service.create_member(
        MemberCreateDTO(name="Carlos Reservado", community="Comunidade Tapari")
    )
    prod = svcs.product_service.create_product(
        ProductCreateDTO(name="Mel Nativo", default_unit="L", category="Mel")
    )

    # Cria política e venda particular como ADMINISTRADOR
    svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(
            name="Política Privada Interna",
            applicable_modality=CommercialModality.PRIVATE_MEMBER.value,
            rate_percent=D("5.00"),
            effective_from=date(2026, 1, 1),
            reference_document="ATA-SIGILOSA-99",
        )
    )
    op = svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=f"cmd-priv-{uuid4()}",
            modality=CommercialModality.PRIVATE_MEMBER,
            operation_date=date(2026, 12, 10),
            member_id=member.id,
            buyer_name="Comprador Sigiloso Particular",
            product_id=prod.id,
            product_name=prod.name,
            quantity=D("100.000"),
            unit="L",
            gross_amount=D("2000.00"),
        )
    )
    svcs.contribution_service.assess_contribution(
        command_id=f"assess-priv-{uuid4()}",
        modality=CommercialModality.PRIVATE_MEMBER,
        operation_type="COMMERCIAL_OPERATION",
        operation_id=op.id,
        member_id=member.id,
        operation_date=date(2026, 12, 10),
        base_amount=D("2000.00"),
    )
    svcs.document_service.create_document(
        OperationalDocumentCreateDTO(
            entity_type=DocumentEntityType.COMMERCIAL_OPERATION.value,
            entity_id=op.id,
            doc_type="Nota Fiscal",
            title="Recibo Sigiloso Particular",
        )
    )

    renderer = _CapturingPdfRenderer(render_real=False)
    svcs.report_service.pdf_renderer = renderer

    # Como FINANCEIRO (sem PRIVATE_MEMBER_READ): nada particular pode vazar
    _login(UserRole.FINANCEIRO)
    svcs.report_service.generate_contribution_accountability_pdf(
        date(2026, 12, 1),
        date(2026, 12, 31),
        tmp_path / "contrib_fin.pdf",
        contribution_service=svcs.contribution_service,
    )
    contrib_html = renderer.captured_html[-1]
    assert "Vendas particulares (total, sem detalhe)" in contrib_html
    assert "Política Privada Interna" not in contrib_html
    assert "ATA-SIGILOSA-99" not in contrib_html
    assert "R$ 100,00" in contrib_html

    svcs.report_service.generate_member_statement_pdf(
        member.id, date(2026, 12, 1), date(2026, 12, 31), tmp_path / "extrato_fin.pdf"
    )
    assert "Comprador Sigiloso Particular" not in renderer.captured_html[-1]
    assert "Política Privada Interna" not in renderer.captured_html[-1]

    # Documentos ligados à venda particular ficam fora da lista sem PRIVATE_MEMBER_READ
    docs_fin = svcs.document_service.list_documents()
    assert all("Recibo Sigiloso Particular" not in d.title for d in docs_fin)

    # Como CONSULTA: pode ler/exportar financeiro, mas não pode criar documento
    _login(UserRole.CONSULTA)
    out_consulta = svcs.report_service.export_financial_xlsx(
        date(2026, 12, 1), date(2026, 12, 31), tmp_path / "fin_consulta.xlsx"
    )
    assert out_consulta.exists()
    with pytest.raises(PermissionDeniedError):
        svcs.document_service.create_document(
            OperationalDocumentCreateDTO(
                entity_type=DocumentEntityType.COOPERATIVE.value,
                doc_type="Outro",
                title="Tentativa Consulta",
            )
        )

    # Como TECNICO (sem REPORT_VIEW, REPORT_EXPORT, FINANCE_READ): bloqueado nos serviços
    _login(UserRole.TECNICO)
    with pytest.raises(PermissionDeniedError):
        svcs.report_service.generate_financial_statement_pdf(
            date(2026, 12, 1), date(2026, 12, 31), tmp_path / "fin_tec.pdf"
        )
    with pytest.raises(PermissionDeniedError):
        svcs.report_service.export_financial_xlsx(
            date(2026, 12, 1), date(2026, 12, 31), tmp_path / "fin_tec.xlsx"
        )
    with pytest.raises(PermissionDeniedError):
        svcs.report_service.export_anonymized_research_dataset(tmp_path / "lgpd_tec.xlsx")


# ---------------------------------------------------------------------------
# 4. Atritos reproduzidos (testes vermelhos — J7-01 a J7-06)
# ---------------------------------------------------------------------------


def test_j7_01_pdf_economico_quatro_estados_e_padrao_brasileiro(db_session, tmp_path: Path):
    """J7-01: PDF econômico diverge dos 4 estados do Inc 194 e usa ponto decimal americano."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Teste", buyer_type=BuyerType.ATACADISTA)
    )

    p_zero = svcs.product_service.create_product(
        ProductCreateDTO(name="Produto Parado", default_unit="kg", category="Fruto")
    )
    p_eq = svcs.product_service.create_product(
        ProductCreateDTO(name="Produto Equilibrado", default_unit="kg", category="Fruto")
    )
    p_loss = svcs.product_service.create_product(
        ProductCreateDTO(name="Produto Deficitário", default_unit="kg", category="Fruto")
    )
    p_profit = svcs.product_service.create_product(
        ProductCreateDTO(name="Produto Lucrativo", default_unit="kg", category="Fruto")
    )
    _ = p_zero

    for prod, qty, unit_price, cost_amt in [
        (p_eq, D("10.000"), D("10.00"), D("100.00")),
        (p_loss, D("10.000"), D("10.00"), D("250.00")),
        (p_profit, D("1000.000"), D("15.00"), D("4500.00")),
    ]:
        svcs.inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=prod.id,
                movement_type=MovementType.ENTRY_PRODUCTION,
                quantity=qty,
                unit="kg",
                notes="Entrada",
                movement_date=date(2026, 12, 1),
            )
        )
        svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date(2026, 12, 5),
                items=[
                    SaleItemCreateDTO(
                        product_id=prod.id, quantity=qty, unit="kg", unit_price=unit_price
                    )
                ],
            )
        )
        svcs.cost_service.create_cost(
            ProductionCostCreateDTO(
                category=CostCategory.LABOR,
                allocation_method=AllocationMethod.DIRECT,
                description=f"Custo {prod.name}",
                amount=cost_amt,
                cost_date=date(2026, 12, 6),
                product_id=prod.id,
            )
        )

    # Custo indireto alto para forçar ponto de equilíbrio >= 1000 kg no produto lucrativo
    svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            category=CostCategory.INDIRECT,
            allocation_method=AllocationMethod.PROPORTIONAL,
            description="Estrutura sede",
            amount=D("12000.00"),
            cost_date=date(2026, 12, 7),
            product_id=None,
        )
    )

    renderer = _CapturingPdfRenderer(render_real=False)
    svcs.report_service.pdf_renderer = renderer
    svcs.report_service.generate_economic_indicators_pdf(
        date(2026, 12, 1), date(2026, 12, 31), tmp_path / "econ_estados.pdf"
    )
    html_out = renderer.captured_html[-1]

    # Alinhamento aos 4 estados da decisão do Inc 194 (sem rotular parado/equilíbrio como "Déficit")
    assert "Sem movimento" in html_out
    assert "Equilíbrio" in html_out
    assert "Prejuízo" in html_out
    assert "Déficit" not in html_out

    # Formatação brasileira: vírgula decimal e ponto de milhar em %, CUP e Ponto de Equilíbrio
    assert "R$ 4,50/kg" in html_out or "R$ 4.50/kg" not in html_out
    assert ".0%" not in html_out
    assert ".00%)" not in html_out


def test_j7_02_xlsx_padrao_br_datas_rotulos_e_inativo(db_session, tmp_path: Path):
    """J7-02: XLSX exporta datas ISO, enums crus ENTRADA/SAIDA e omite (Inativo)/Situação."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    _seed_closing_world(svcs)

    fin_xlsx = tmp_path / "j7_02_fin.xlsx"
    prod_xlsx = tmp_path / "j7_02_prod.xlsx"
    econ_xlsx = tmp_path / "j7_02_econ.xlsx"

    svcs.report_service.export_financial_xlsx(date(2026, 12, 1), date(2026, 12, 31), fin_xlsx)
    svcs.report_service.export_production_xlsx(date(2026, 12, 1), date(2026, 12, 31), prod_xlsx)
    svcs.report_service.export_economic_indicators_xlsx(
        date(2026, 12, 1), date(2026, 12, 31), econ_xlsx
    )

    wb_fin = openpyxl.load_workbook(fin_xlsx)
    ws_fin = wb_fin["Financeiro"]
    fin_headers = [c.value for c in ws_fin[2]]
    fin_all = list(ws_fin.iter_rows(min_row=3, values_only=False))
    fin_rows = [r for r in fin_all if str(r[1].value) != "Resumo"]
    wb_fin.close()
    assert fin_headers == ["Data", "Tipo", "Categoria", "Descrição", "Cooperado", "Valor (R$)"]
    assert all(
        r[0].is_date and isinstance(r[0].value, (date, datetime)) and r[0].number_format == "dd/mm/yyyy"
        for r in fin_rows
    ), "Datas financeiras XLSX devem ser nativas do Excel com formato dd/mm/yyyy"
    assert {str(r[1].value) for r in fin_rows} == {"Entrada", "Saída"}

    wb_prod = openpyxl.load_workbook(prod_xlsx)
    ws_prod = wb_prod["Produção"]
    prod_headers = [c.value for c in ws_prod[2]]
    prod_all = list(ws_prod.iter_rows(min_row=3, values_only=False))
    prod_rows = prod_all[:-1]
    wb_prod.close()
    assert prod_headers == [
        "Data",
        "Cooperado",
        "Produto",
        "Quantidade",
        "Unidade",
        "Preço Unit. (R$)",
        "Total (R$)",
    ]
    assert all(
        r[0].is_date and isinstance(r[0].value, (date, datetime)) and r[0].number_format == "dd/mm/yyyy"
        for r in prod_rows
    ), "Datas produção XLSX devem ser nativas do Excel com formato dd/mm/yyyy"

    wb_econ = openpyxl.load_workbook(econ_xlsx)
    ws_econ = wb_econ["Indicadores_Economicos"]
    econ_headers = [c.value for c in ws_econ[2]]
    econ_names = [str(r[0]) for r in list(ws_econ.iter_rows(min_row=3, values_only=True))[:-1]]
    wb_econ.close()
    assert econ_headers == [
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
    assert any(n == "Castanha Histórica (Inativo)" for n in econ_names)


def test_j7_03_reports_view_rbac_set_action_state_warning_e_busy_csv(
    db_session, tmp_path: Path, monkeypatch
):
    """J7-03: ReportsView habilita botões sem permissão, usa critical para erro de domínio e omite busy no CSV."""
    _qapp()
    _login(UserRole.TECNICO)
    svcs = build_application_services()
    renderer = _CapturingPdfRenderer()
    view = _make_reports_view(svcs, renderer)

    # TECNICO não tem REPORT_VIEW nem REPORT_EXPORT: todos os 10 botões vêm desabilitados com explicação
    report_buttons = [
        view.btn_financial_pdf,
        view.btn_financial_xlsx,
        view.btn_production_pdf,
        view.btn_production_xlsx,
        view.btn_economic_pdf,
        view.btn_economic_xlsx,
        view.btn_research_xlsx,
        view.btn_research_csv,
        view.btn_individual_pdf,
        view.btn_contrib_pdf,
    ]
    assert all(b is not None for b in report_buttons)
    assert all(not b.isEnabled() for b in report_buttons)
    assert all(bool(b.toolTip().strip()) for b in report_buttons)

    # Como ADMINISTRADOR, erro de caminho protegido deve gerar warning (não critical)
    _login(UserRole.ADMINISTRADOR)
    view.refresh()
    warnings: list[str] = []
    criticals: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda _p, t, m, *_a: warnings.append(f"{t}: {m}"))
    )
    monkeypatch.setattr(
        QMessageBox, "critical", staticmethod(lambda _p, t, m, *_a: criticals.append(f"{t}: {m}"))
    )
    protected = config.data_dir / "bloqueado.xlsx"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", staticmethod(lambda *_a, **_kw: (str(protected), ""))
    )
    view._export_financial_xlsx()
    assert warnings and not criticals

    # _export_research_csv deve usar _run_with_busy_feedback como os demais exportadores
    busy_called = False
    orig_busy = view._run_with_busy_feedback

    def _spy_busy(msg, op):
        nonlocal busy_called
        busy_called = True
        return orig_busy(msg, op)

    monkeypatch.setattr(view, "_run_with_busy_feedback", _spy_busy)
    csv_out = tmp_path / "busy_check.csv"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", staticmethod(lambda *_a, **_kw: (str(csv_out), ""))
    )
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *_a: None))
    view._export_research_csv()
    assert busy_called
    _cleanup_widget(view)


def test_j7_04_reports_view_busca_cooperado_sem_acento(db_session):
    """J7-04: Seletores de cooperado em ReportsView devem permitir busca digitada sem acento."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    svcs.member_service.create_member(
        MemberCreateDTO(name="João Conceição", community="Comunidade São José")
    )
    renderer = _CapturingPdfRenderer()
    view = _make_reports_view(svcs, renderer)

    for combo in (view.member_combo, view.individual_member_combo):
        assert combo.isEditable(), "Combo de cooperado deve permitir busca digitada"
        completer = combo.completer()
        assert completer is not None
        assert completer.completionMode() is not None
        le = combo.lineEdit()
        assert le is not None
        le.setText("joao")
        completer.setCompletionPrefix("joao")
        assert completer.completionCount() >= 1
        assert "João Conceição" in completer.currentCompletion()
    _cleanup_widget(view)


def test_j7_05_pdf_producao_singular_entrega_e_fixacao_unidade(db_session, tmp_path: Path):
    """J7-05: PDF de produção escreve '1 entregas' e fixação de preço corrompe unidade com ponto."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    member = svcs.member_service.create_member(
        MemberCreateDTO(name="Ana Singular", community="Comunidade Clara")
    )
    prod = svcs.product_service.create_product(
        ProductCreateDTO(name="Óleo de Copaíba", default_unit="un.", category="Óleo")
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=member.id,
            product_id=prod.id,
            quantity=D("10.000"),
            unit="un.",
            production_date=date(2026, 12, 4),
            unit_price=D("25.00"),
            total_value=D("250.00"),
        )
    )
    renderer = _CapturingPdfRenderer(render_real=False)
    svcs.report_service.pdf_renderer = renderer
    svcs.report_service.generate_production_report_pdf(
        date(2026, 12, 1), date(2026, 12, 31), tmp_path / "prod_singular.pdf"
    )
    html_out = renderer.captured_html[-1]
    assert "1 colheita<" in html_out
    assert "1 colheitas" not in html_out


def test_j7_06_documents_panel_ux_validacao_acessibilidade_e_exclusao_segura(
    db_session, monkeypatch
):
    """J7-06: DocumentsPanel não usa set_action_state, fecha diálogo antes de validar e confirma exclusão sem padrão Não."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    svcs.member_service.create_member(
        MemberCreateDTO(name="João Conceição", community="Comunidade São José")
    )
    panel = DocumentsPanel(
        document_service=svcs.document_service,
        member_service=svcs.member_service,
    )
    panel.refresh()

    # Sem linha selecionada, botões desabilitados devem explicar o motivo no tooltip
    assert not panel.btn_validate.isEnabled()
    assert bool(panel.btn_validate.toolTip().strip())
    assert not panel.btn_delete.isEnabled()
    assert bool(panel.btn_delete.toolTip().strip())

    # Novo documento: sem QDialogButtonBox cru, validação mantém diálogo aberto,
    # combo de cooperado com busca sem acento e botões em pt-BR sem default acidental
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda _p, t, m, *_a: warnings.append(f"{t}: {m}"))
    )

    inspected: dict[str, object] = {}

    def _inspect_new_dialog(dlg: QDialog) -> int:
        inspected["has_raw_button_box"] = bool(dlg.findChildren(QDialogButtonBox))
        combos = dlg.findChildren(QComboBox)
        member_combos = [
            c for c in combos if any("João Conceição" in c.itemText(i) for i in range(c.count()))
        ]
        inspected["member_combo_editable"] = bool(member_combos and member_combos[0].isEditable())
        edits = dlg.findChildren(QLineEdit)
        inspected["edits_have_accessible_name"] = all(bool(e.accessibleName()) for e in edits)
        btns = dlg.findChildren(QPushButton)
        save_btns = [b for b in btns if "Salvar" in b.text()]
        inspected["has_ptbr_save_btn"] = bool(save_btns)
        if save_btns:
            # Tenta salvar com título em branco -> deve avisar e manter diálogo aberto
            save_btns[0].click()
            inspected["kept_open_on_empty_title"] = dlg.result() == 0
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _inspect_new_dialog)
    panel._on_new_document()

    assert not inspected.get("has_raw_button_box")
    assert inspected.get("has_ptbr_save_btn")
    assert inspected.get("member_combo_editable")
    assert inspected.get("edits_have_accessible_name")
    assert inspected.get("kept_open_on_empty_title")
    assert warnings

    # Exclusão deve passar defaultButton=No no QMessageBox.question
    svcs.document_service.create_document(
        OperationalDocumentCreateDTO(
            entity_type=DocumentEntityType.COOPERATIVE.value,
            doc_type="Estatuto / Ata de Assembleia",
            title="Ata Teste",
        )
    )
    panel.refresh()
    panel.table.selectRow(0)
    captured_default = []

    def _spy_question(_parent, _title, _text, _buttons=None, default_button=None):
        captured_default.append(default_button)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", staticmethod(_spy_question))
    panel._on_delete()
    assert captured_default == [QMessageBox.StandardButton.No]
    _cleanup_widget(panel)


# ---------------------------------------------------------------------------
# 5. Cobertura adicional Inc 195: melhorias opcionais, consistência e PDF multipágina
# ---------------------------------------------------------------------------


def test_j7_melhorias_saldo_pdf_nomes_sugeridos_e_totais_xlsx(
    db_session, tmp_path: Path, monkeypatch
):
    """Valida destaque de saldo no PDF, nomes sugeridos sem dados pessoais e totais em XLSX."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    member = svcs.member_service.create_member(
        MemberCreateDTO(
            name="Maria Clara Ribeiro",
            cpf=_valid_cpf(77),
            community="Comunidade Rio Azul",
        )
    )
    prod = svcs.product_service.create_product(
        ProductCreateDTO(name="Farinha d'Água", default_unit="kg", category="Farinha")
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=member.id,
            product_id=prod.id,
            quantity=D("30.500"),
            unit="kg",
            production_date=date(2026, 12, 2),
            unit_price=D("10.00"),
            total_value=D("305.00"),
        )
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            member_id=member.id,
            product_id=prod.id,
            quantity=D("19.500"),
            unit="kg",
            production_date=date(2026, 12, 8),
            unit_price=D("12.00"),
            total_value=D("234.00"),
        )
    )

    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)
    # Dez/2026 -> saldo positivo (+150,00)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.ENTRADA,
            category_id=in_cat.id,
            amount=D("250.00"),
            description="Venda positiva",
            transaction_date=date(2026, 12, 10),
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            amount=D("100.00"),
            description="Despesa menor",
            transaction_date=date(2026, 12, 11),
        )
    )
    # Nov/2026 -> saldo negativo (-80,00)
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_type=TransactionType.SAIDA,
            category_id=out_cat.id,
            amount=D("80.00"),
            description="Despesa novembro",
            transaction_date=date(2026, 11, 5),
        )
    )

    renderer = _CapturingPdfRenderer(render_real=False)
    view = _make_reports_view(svcs, renderer)

    # 1) Destaque do saldo operacional no PDF: positivo verde, negativo vermelho, zero neutro
    svcs.report_service.generate_financial_statement_pdf(
        date(2026, 12, 1), date(2026, 12, 31), tmp_path / "saldo_pos.pdf"
    )
    pos_card = renderer.captured_html[-1].split("SALDO OPERACIONAL")[0].rsplit("<td", 1)[-1]
    assert "#15803D" in pos_card
    assert "R$ 150,00" in renderer.captured_html[-1]

    svcs.report_service.generate_financial_statement_pdf(
        date(2026, 11, 1), date(2026, 11, 30), tmp_path / "saldo_neg.pdf"
    )
    neg_card = renderer.captured_html[-1].split("SALDO OPERACIONAL")[0].rsplit("<td", 1)[-1]
    assert "#B91C1C" in neg_card
    assert "R$ -80,00" in renderer.captured_html[-1]

    svcs.report_service.generate_financial_statement_pdf(
        date(2025, 3, 1), date(2025, 3, 31), tmp_path / "saldo_zero.pdf"
    )
    zero_card = renderer.captured_html[-1].split("SALDO OPERACIONAL")[0].rsplit("<td", 1)[-1]
    assert "#64748B" in zero_card

    # 2) Nomes sugeridos no diálogo de salvar (mês fechado, personalizado e histórico, sem PII)
    suggested: list[str] = []

    def _capture_suggested(_p, _title, default_name, _filt):
        suggested.append(default_name)
        return ("", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(_capture_suggested))

    _set_period(view, date(2026, 12, 1), date(2026, 12, 31))
    view._generate_financial_pdf()
    view._export_production_xlsx()
    view._generate_economic_pdf()
    view.individual_member_combo.setCurrentIndex(view.individual_member_combo.findData(member.id))
    view._generate_member_statement_pdf()

    _set_period(view, date(2026, 12, 1), date(2026, 12, 15))
    view._generate_financial_pdf()

    view.radio_all.setChecked(True)
    view._generate_financial_pdf()

    assert [Path(name).name for name in suggested] == [
        "Financeiro_2026-12.pdf",
        "Producao_2026-12.xlsx",
        "Boletim_Economico_2026-12.pdf",
        "Extrato_Cooperado_2026-12.pdf",
        "Financeiro_2026-12-01_a_2026-12-15.pdf",
        "Financeiro_Historico.pdf",
    ]
    assert all(Path(name).is_absolute() for name in suggested)
    assert all("Maria" not in Path(name).name and "Ribeiro" not in Path(name).name for name in suggested)

    # 3) Produção XLSX com unidade única soma quantidade corretamente e nunca soma preço unitário
    single_unit_xlsx = tmp_path / "prod_kg.xlsx"
    svcs.report_service.export_production_xlsx(
        date(2026, 12, 1), date(2026, 12, 31), single_unit_xlsx
    )
    wb = openpyxl.load_workbook(single_unit_xlsx, data_only=False)
    ws = wb["Produção"]
    total_row = list(ws.iter_rows(min_row=3, values_only=False))[-1]
    assert total_row[0].value == "Total"
    assert D(str(total_row[3].value)) == D("50.000")
    assert total_row[3].number_format == "#,##0.000"
    assert total_row[4].value == "kg"
    assert total_row[5].value in (None, "")
    assert D(str(total_row[6].value)) == D("539.00")
    assert total_row[0].font.bold is True
    wb.close()
    _cleanup_widget(view)


def test_j7_consistencia_quatro_estados_tela_pdf_e_xlsx(db_session, tmp_path: Path):
    """Confirma que os 4 estados (e caso de borda +0,01) coincidem em tela, PDF e XLSX e preservam 'un.'."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Consistência", buyer_type=BuyerType.ATACADISTA)
    )

    p_zero = svcs.product_service.create_product(
        ProductCreateDTO(name="Item Sem Movimento", default_unit="un.", category="Outros")
    )
    p_eq = svcs.product_service.create_product(
        ProductCreateDTO(name="Item Equilíbrio", default_unit="kg", category="Fruto")
    )
    p_loss = svcs.product_service.create_product(
        ProductCreateDTO(name="Item Prejuízo", default_unit="kg", category="Fruto")
    )
    p_border = svcs.product_service.create_product(
        ProductCreateDTO(name="Item Margem Mínima", default_unit="un.", category="Fruto")
    )
    _ = p_zero

    # Item Margem Mínima: receita 10000,00 - custo 9999,99 = +0,01 (MB% arredondado 0,00%, mas é Lucrativo!)
    for prod, unit, qty, unit_price, cost_amt in [
        (p_eq, "kg", D("10.000"), D("10.00"), D("100.00")),
        (p_loss, "kg", D("10.000"), D("10.00"), D("180.00")),
        (p_border, "un.", D("100.000"), D("100.00"), D("9999.99")),
    ]:
        svcs.inventory_service.register_movement(
            InventoryMovementCreateDTO(
                product_id=prod.id,
                movement_type=MovementType.ENTRY_PRODUCTION,
                quantity=qty,
                unit=unit,
                notes="Entrada consistência",
                movement_date=date(2026, 12, 1),
            )
        )
        svcs.sale_service.create_sale(
            SaleCreateDTO(
                buyer_id=buyer.id,
                sale_date=date(2026, 12, 5),
                items=[
                    SaleItemCreateDTO(
                        product_id=prod.id, quantity=qty, unit=unit, unit_price=unit_price
                    )
                ],
            )
        )
        svcs.cost_service.create_cost(
            ProductionCostCreateDTO(
                category=CostCategory.LABOR,
                allocation_method=AllocationMethod.DIRECT,
                description=f"Custo {prod.name}",
                amount=cost_amt,
                cost_date=date(2026, 12, 6),
                product_id=prod.id,
            )
        )

    expected = {
        "Item Sem Movimento": "Sem movimento",
        "Item Equilíbrio": "Equilíbrio",
        "Item Prejuízo": "Prejuízo",
        "Item Margem Mínima": "Lucrativo",
    }

    # 1) Interface EconomicView
    econ_view = EconomicView(svcs.economic_service)
    econ_view.refresh()
    ui_statuses = {
        econ_view.table.item(r, 0).text(): econ_view.table.item(r, 8).text()
        for r in range(econ_view.table.rowCount())
    }
    _cleanup_widget(econ_view)
    assert ui_statuses == expected

    # 2) PDF Econômico
    renderer = _CapturingPdfRenderer(render_real=False)
    svcs.report_service.pdf_renderer = renderer
    svcs.report_service.generate_economic_indicators_pdf(
        date(2026, 12, 1), date(2026, 12, 31), tmp_path / "consistencia.pdf"
    )
    pdf_html = renderer.captured_html[-1]
    for name, status in expected.items():
        row_html = pdf_html.split(name)[1].split("</tr>")[0]
        assert status in row_html
    assert "un," not in pdf_html  # unidade "un." nunca corrompida

    # 3) XLSX Econômico
    xlsx_path = tmp_path / "consistencia.xlsx"
    svcs.report_service.export_economic_indicators_xlsx(
        date(2026, 12, 1), date(2026, 12, 31), xlsx_path
    )
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb["Indicadores_Economicos"]
    xlsx_rows = list(ws.iter_rows(min_row=3, values_only=True))[:-1]
    xlsx_statuses = {str(r[0]): str(r[9]) for r in xlsx_rows}
    wb.close()
    assert xlsx_statuses == expected

    # 4) DTO preserva unidade "un." em formatted_cup e formatted_break_even
    dto_un = EconomicIndicatorsDTO(
        product_id="p-un",
        product_name="Pote Artesanal",
        product_unit="un.",
        revenue=D("2000.00"),
        direct_cost=D("450.00"),
        allocated_indirect_cost=D("0.00"),
        total_cost=D("450.00"),
        produced_quantity=D("100.000"),
        unit_production_cost=D("4.5000"),
        gross_margin=D("1550.00"),
        gross_margin_pct=D("77.50"),
        break_even=D("1234.500"),
    )
    assert dto_un.formatted_cup == "R$ 4,5000/un."
    assert dto_un.formatted_break_even == "1.234,5 un."


def test_j7_pdf_multipagina_nomes_extensos_acentos_e_renderizacao(db_session, tmp_path: Path):
    """Renderiza PDF multipágina real com nomes longos e acentos e valida páginas via QPdfDocument."""
    _qapp()
    _login(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    svcs.cooperative_service.update_cooperative(
        CooperativeUpdateDTO(
            trade_name="Cooperativa Agroextrativista São Sebastião do Baixo Amazonas",
            legal_name="Cooperativa Agroextrativista São Sebastião Ltda.",
            cnpj=_valid_cnpj(),
            city="Óbidos",
            state="PA",
        )
    )
    member = svcs.member_service.create_member(
        MemberCreateDTO(
            name="Sebastião Conceição das Dores Gonçalves — Produtor Agroextrativista Familiar",
            cpf=_valid_cpf(91),
            internal_code="00991",
            community="Comunidade Ribeirinha São Cristóvão da Cachoeira Alta",
        )
    )
    svcs.finance_service.ensure_default_categories()  # R5-05: a consulta não cria mais
    cats = svcs.finance_service.list_categories()
    in_cat = next(c for c in cats if c.category_type == TransactionType.ENTRADA)
    out_cat = next(c for c in cats if c.category_type == TransactionType.SAIDA)

    for idx in range(55):
        is_in = idx % 2 == 0
        svcs.finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_type=TransactionType.ENTRADA if is_in else TransactionType.SAIDA,
                category_id=in_cat.id if is_in else out_cat.id,
                amount=D("125.35") if is_in else D("42.10"),
                description=(
                    f"Lançamento #{idx + 1:02d} — Comercialização institucional de polpa "
                    "de açaí e óleo de andiroba com entrega certificada na comunidade"
                ),
                # R5-06: lançamento não pode ser futuro; novembro inteiro já passou.
                transaction_date=date(2026, 11, (idx % 28) + 1),
                member_id=member.id,
            )
        )

    renderer = _CapturingPdfRenderer()
    svcs.report_service.pdf_renderer = renderer
    out_pdf = tmp_path / "financeiro_multipagina.pdf"
    svcs.report_service.generate_financial_statement_pdf(
        date(2026, 11, 1), date(2026, 11, 30), out_pdf
    )
    raw_pdf = out_pdf.read_bytes()
    assert raw_pdf.startswith(b"%PDF-")
    assert b"%%EOF" in raw_pdf
    assert b"/Title" in raw_pdf and b"/Creator" in raw_pdf
    assert b"/Subtype /Image" in raw_pdf
    page_objs = re.findall(rb"/Type\s*/Page\b(?!s)", raw_pdf)
    assert len(page_objs) >= 2, f"Esperado PDF multipágina, obtido {len(page_objs)} página(s)"

    html_multi = renderer.captured_html[-1]
    assert "Óbidos/PA" in html_multi
    assert "Sebastião Conceição das Dores Gonçalves — Produtor Agroextrativista Familiar" in html_multi
    assert "Lançamento #01" in html_multi
    assert "Lançamento #55" in html_multi
    assert "Diretoria Executiva" in html_multi
