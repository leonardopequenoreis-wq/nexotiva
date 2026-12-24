# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 157 — achados S11 e S12 da auditoria de segurança (11/12/2026).

S11: extrato bancário grande demais é recusado antes de ler/interpretar (tela e serviço), e a consulta
     de lançamentos já importados vai em fatias (o SQLite limita variáveis por comando).
S12: o gerador de PDF não carrega recurso externo (arquivo, rede, endereço UNC) citado no HTML; a data
     do relatório legível de sincronização também passa pela proteção contra fórmula em planilha.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QColor, QImage, QTextDocument  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from coopera.application import bank_reconciliation_service as recon_module  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.domain.exceptions import ValidationError  # noqa: E402


def _csv(rows: int) -> str:
    lines = ["Data;Descrição;Valor;Documento"]
    lines += [f"08/12/2026;Lançamento {i};{i + 1},00;DOC-{i}" for i in range(rows)]
    return "\n".join(lines) + "\n"


# --- S11: serviço ---------------------------------------------------------------------------------

def test_oversized_statement_is_refused_before_parsing(db_session, monkeypatch):
    service = build_application_services().bank_reconciliation_service
    monkeypatch.setattr(recon_module, "MAX_STATEMENT_CHARS", 200)
    parsed = []
    monkeypatch.setattr(recon_module, "read_csv_statement", lambda c: parsed.append(c) or [])
    with pytest.raises(ValidationError, match="grande demais"):
        service.import_statement(_csv(20), source_format="CSV", source_filename="grande.csv")
    assert parsed == []


def test_existing_hash_lookup_goes_in_slices(db_session, monkeypatch):
    service = build_application_services().bank_reconciliation_service
    monkeypatch.setattr(recon_module, "_HASH_LOOKUP_SLICE", 2)
    widest = []

    def spy(conn, cursor, statement, parameters, context, executemany):
        if "bank_statement_entries" in statement and " IN " in statement.upper() and "entry_hash" in statement:
            widest.append(len(parameters) if isinstance(parameters, (list, tuple)) else len(parameters or {}))

    event.listen(Engine, "before_cursor_execute", spy)
    try:
        first = service.import_statement(_csv(5), source_format="CSV", source_filename="a.csv")
        again = service.import_statement(_csv(5), source_format="CSV", source_filename="a.csv")
    finally:
        event.remove(Engine, "before_cursor_execute", spy)
    assert (first.imported_count, again.imported_count, again.skipped_duplicates) == (5, 0, 5)
    assert widest and max(widest) <= 2, widest


# --- S11: tela ------------------------------------------------------------------------------------

def test_panel_refuses_oversized_file_without_reading_it(db_session, monkeypatch, tmp_path):
    from coopera.presentation.views.bank_reconciliation_panel import BankReconciliationPanel

    _ = QApplication.instance() or QApplication([])
    big = tmp_path / "extrato.csv"
    big.write_text(_csv(50), encoding="utf-8")
    monkeypatch.setattr(recon_module, "MAX_STATEMENT_BYTES", 100)
    warnings, calls = [], []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(big), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[1:3]))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: warnings.append(("crítico",) + a[1:3]))
    service = build_application_services().bank_reconciliation_service
    monkeypatch.setattr(service, "import_statement", lambda *a, **k: calls.append(a))
    panel = BankReconciliationPanel(service)
    try:
        panel._on_import()
    finally:
        panel.close()
    assert calls == []
    assert len(warnings) == 1 and "grande demais" in warnings[0][1], warnings


# --- S12: PDF -------------------------------------------------------------------------------------

def test_pdf_document_never_loads_external_resources(tmp_path):
    from coopera.infrastructure.reports import pyside_pdf_renderer as module

    _ = QApplication.instance() or QApplication([])
    image = tmp_path / "local.png"
    pic = QImage(4, 4, QImage.Format.Format_ARGB32)
    pic.fill(QColor("red"))
    assert pic.save(str(image))
    url = QUrl.fromLocalFile(str(image))
    assert QTextDocument().loadResource(QTextDocument.ResourceType.ImageResource, url) is not None  # sanidade

    safe = module.SafeTextDocument()
    for target in (url, QUrl("http://exemplo.invalid/x.png"), QUrl("file://servidor/compartilhado/x.png")):
        blank = safe.loadResource(QTextDocument.ResourceType.ImageResource.value, target)
        assert (blank.width(), blank.height(), blank.pixelColor(0, 0).alpha()) == (1, 1, 0)
        assert safe.loadResource(QTextDocument.ResourceType.StyleSheetResource.value, target) is None


def test_pdf_renderer_uses_the_safe_document(tmp_path, monkeypatch):
    from coopera.infrastructure.reports import pyside_pdf_renderer as module

    asked = []
    original = module.SafeTextDocument.loadResource

    def spy(self, kind, url):
        asked.append(url.toString())
        return original(self, kind, url)

    monkeypatch.setattr(module.SafeTextDocument, "loadResource", spy)
    html = f'<html><body><p>Relatório</p><img src="{QUrl.fromLocalFile(str(tmp_path / "x.png")).toString()}"></body></html>'
    out = module.PySidePdfRenderer().render_html_to_pdf(html, tmp_path / "r.pdf")
    assert Path(out).is_file()
    assert any("x.png" in u for u in asked), asked


# --- S12: relatório legível -----------------------------------------------------------------------

def test_readable_report_date_column_is_formula_safe(db_session):
    from coopera.application.sync.readable_report import NameBook, _common

    row = _common(
        NameBook(db_session, "dev"), entity_type="member", operation="CREATE", created_at='=HYPERLINK("http://x","y")',
        payload=None, origin="dev",
    )
    assert not row[2].lstrip().startswith("="), row[2]
    assert "HYPERLINK" in row[2]
