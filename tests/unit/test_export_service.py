# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes unitários para ExportService e PseudonymizationService (v0.5)."""

import csv
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from coopera.application.export_service import ExportService
from coopera.application.pseudonymization_service import PseudonymizationService


class TestExportService:
    def test_export_to_csv_pt_br_formatting(self, tmp_path: Path):
        """Valida que o CSV exporta com delimitador ';' e decimais com vírgula."""
        output_file = tmp_path / "teste_export.csv"
        headers = ["Codigo", "Produto", "Quantidade", "Valor_Total"]
        rows = [
            ["PRD-01", "Açaí em Lata", 10, Decimal("150.75")],
            ["PRD-02", "Castanha-do-Brasil", 5, Decimal("80.00")],
        ]

        result_path = ExportService.export_to_csv(headers, rows, output_file)
        assert result_path.exists()

        with open(result_path, encoding="utf-8-sig") as f:
            reader = list(csv.reader(f, delimiter=";"))
            assert reader[0] == ["Codigo", "Produto", "Quantidade", "Valor_Total"]
            assert reader[1] == ["PRD-01", "Açaí em Lata", "10", "150,75"]
            assert reader[2] == ["PRD-02", "Castanha-do-Brasil", "5", "80,00"]

    def test_export_to_xlsx_openpyxl(self, tmp_path: Path):
        """Valida geração correta de planilha Excel (.xlsx) com aba customizada."""
        output_file = tmp_path / "planilha_teste.xlsx"
        headers = ["ID", "Nome", "Preço"]
        rows = [
            [1, "Cacau Fermentado", Decimal("35.50")],
            [2, "Cupuaçu Polpa", Decimal("18.00")],
        ]

        result_path = ExportService.export_to_xlsx("Precos_SAF", headers, rows, output_file)
        assert result_path.exists()

        wb = load_workbook(result_path)
        assert "Precos_SAF" in wb.sheetnames
        ws = wb["Precos_SAF"]
        assert ws.cell(row=1, column=1).value == "ID"
        assert ws.cell(row=1, column=2).value == "Nome"
        assert ws.cell(row=2, column=2).value == "Cacau Fermentado"
        assert ws.cell(row=2, column=3).value == 35.50

    def test_export_multisheet_xlsx(self, tmp_path: Path):
        """Valida geração de pasta de trabalho com múltiplas abas."""
        output_file = tmp_path / "multi_abas.xlsx"
        sheets = {
            "Aba_1": (["Item", "Qtd"], [["A", 10], ["B", 20]]),
            "Aba_2": (["Cultura", "Preco"], [["Mel", 45.0]]),
        }

        result_path = ExportService.export_multisheet_xlsx(sheets, output_file)
        assert result_path.exists()

        wb = load_workbook(result_path)
        assert "Aba_1" in wb.sheetnames
        assert "Aba_2" in wb.sheetnames


class TestPseudonymizationService:
    def test_anonymous_member_id_deterministic(self):
        """O mesmo member_id deve gerar rigorosamente o mesmo ID anônimo."""
        service = PseudonymizationService()
        id1 = service.get_anonymous_member_id("uuid-membro-1234")
        id2 = service.get_anonymous_member_id("uuid-membro-1234")
        assert id1 == id2
        assert id1.startswith("COOP-")

    def test_different_members_generate_different_anonymous_ids(self):
        service = PseudonymizationService()
        id1 = service.get_anonymous_member_id("uuid-membro-1111")
        id2 = service.get_anonymous_member_id("uuid-membro-2222")
        assert id1 != id2

    def test_anonymous_community_mapping(self):
        service = PseudonymizationService()
        c1 = service.get_anonymous_community("Ilha das Onças")
        c2 = service.get_anonymous_community("Ilha das Onças")
        c3 = service.get_anonymous_community("Rio Moju")

        assert c1 == c2 == "COMUNIDADE-01"
        assert c3 == "COMUNIDADE-02"

    def test_anonymous_community_empty_fallback(self):
        service = PseudonymizationService()
        assert service.get_anonymous_community(None) == "COMUNIDADE-INDETERMINADA"
        assert service.get_anonymous_community("") == "COMUNIDADE-INDETERMINADA"
