# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 184 — higiene (rodada 4 de auditoria, onda 4): C-13, C-16 e C-17.

C-13: rótulos Qt em ``AutoText`` interpretam como HTML um texto que parece marcação. A descrição de
um extrato CSV vem de fora (o OFX bloqueia ``<``, o CSV não) e podia disfarçar o que o operador lê
antes de conciliar. Os rótulos com descrição de extrato ou de lançamento passam a ``PlainText``.

C-16: a tela media o arquivo com ``stat()`` e depois lia tudo com ``read_text()``; entre as duas
chamadas o arquivo podia crescer. A leitura agora para no limite.

C-17: ``Path.is_junction()`` só existe no Python 3.12+, e o ``pyproject.toml`` aceita 3.11. A junção
é reconhecida pela marca de redirecionamento (``st_reparse_tag``) do ``os.lstat``, que o 3.11 já tem.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QMessageBox  # noqa: E402

from coopera.application import bank_reconciliation_service as recon_module  # noqa: E402
from coopera.application.bootstrap import build_application_services  # noqa: E402
from coopera.application.dtos import BankReconciliationSuggestionDTO, UserDTO  # noqa: E402
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.domain.exceptions import ValidationError  # noqa: E402
from coopera.domain.value_objects import UserRole  # noqa: E402
from coopera.utils import private_storage as ps  # noqa: E402
from tests.integration.test_security_s11_s12_inc157 import _csv  # noqa: E402
from tests.integration.test_storage_diagnostics_inc177 import _junction  # noqa: E402
from tests.integration.test_storage_privacy_s09_inc163 import WINDOWS  # noqa: E402

DISGUISE = '<b style="color:green">PIX CONFIRMADO</b> devolução'


@pytest.fixture(autouse=True)
def _admin():
    QApplication.instance() or QApplication([])
    SessionContext.set_current_user(
        UserDTO(id="adm-i184", username="adm.i184", full_name="Adm", role=UserRole.ADMINISTRADOR)
    )
    yield
    SessionContext.clear()


def _capture_labels(monkeypatch) -> list[tuple[str, Qt.TextFormat]]:
    seen: list[tuple[str, Qt.TextFormat]] = []

    def fake_exec(dialog):
        seen.extend((label.text(), label.textFormat()) for label in dialog.findChildren(QLabel))
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    return seen


# --- C-13: texto externo não vira HTML ---------------------------------------------------------------


def test_reconcile_dialog_shows_the_statement_description_as_plain_text(monkeypatch):
    from coopera.presentation.views.bank_reconciliation_panel import BankReconciliationPanel

    service = build_application_services().bank_reconciliation_service
    entry = SimpleNamespace(
        id="e1", occurred_on=date(2026, 12, 1), amount=Decimal("10.00"), description=DISGUISE
    )
    suggestion = BankReconciliationSuggestionDTO(
        target_kind="TRANSACTION",
        target_id="t1",
        occurred_on=date(2026, 12, 1),
        amount=Decimal("10.00"),
        description="Venda",
        days_diff=0,
    )
    monkeypatch.setattr(service, "suggest_matches", lambda entry_id: [suggestion])
    panel = BankReconciliationPanel(service)
    monkeypatch.setattr(panel, "_selected_entry", lambda: entry)
    seen = _capture_labels(monkeypatch)
    try:
        panel._on_reconcile()
    finally:
        panel.close()
    shown = [fmt for text, fmt in seen if DISGUISE in text]
    assert shown == [Qt.TextFormat.PlainText], seen


def test_link_member_dialog_shows_the_transaction_description_as_plain_text(db_session, monkeypatch):
    from coopera.presentation.views.finance_view import FinanceView

    svcs = build_application_services()
    view = FinanceView(svcs.finance_service, svcs.member_service)
    tx = SimpleNamespace(
        id="t1", formatted_date="01/12/2026", description=DISGUISE, formatted_amount="R$ 10,00", member_id=None
    )
    view.current_transactions = [tx]
    monkeypatch.setattr(view.table, "currentRow", lambda: 0)
    seen = _capture_labels(monkeypatch)
    try:
        view.open_link_member_dialog()
    finally:
        view.close()
    shown = [fmt for text, fmt in seen if DISGUISE in text]
    assert shown == [Qt.TextFormat.PlainText], seen


# --- C-16: a leitura para no limite ------------------------------------------------------------------


def test_statement_file_is_read_up_to_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(recon_module, "MAX_STATEMENT_BYTES", 100)
    exact = tmp_path / "exato.csv"
    exact.write_bytes(b"a" * 100)
    assert recon_module.read_statement_file(exact) == "a" * 100
    big = tmp_path / "grande.csv"
    big.write_bytes(b"a" * 101)
    with pytest.raises(ValidationError, match="grande demais"):
        recon_module.read_statement_file(big)


def test_statement_file_keeps_invalid_bytes_replaced(tmp_path):
    path = tmp_path / "latin1.csv"
    path.write_bytes("Data;Descrição".encode("latin-1"))
    assert recon_module.read_statement_file(path).startswith("Data;Descri")


def test_statement_file_line_breaks_read_like_before(tmp_path):
    path = tmp_path / "quebras.csv"
    path.write_bytes(b"a\r\nb\rc\nd")
    assert recon_module.read_statement_file(path) == path.read_text(encoding="utf-8") == "a\nb\nc\nd"


def test_panel_refuses_a_file_that_grew_after_being_measured(tmp_path, monkeypatch):
    from coopera.presentation.views.bank_reconciliation_panel import BankReconciliationPanel

    big = tmp_path / "extrato.csv"
    big.write_text(_csv(50), encoding="utf-8")
    monkeypatch.setattr(recon_module, "MAX_STATEMENT_BYTES", 100)
    real_stat = Path.stat

    def stat_when_it_was_small(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self == big:  # medido antes de crescer
            return SimpleNamespace(st_size=10, st_mode=result.st_mode)
        return result

    monkeypatch.setattr(Path, "stat", stat_when_it_was_small)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(big), ""))
    warnings, calls = [], []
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


# --- C-17: junção reconhecida sem Path.is_junction ---------------------------------------------------


def _no_is_junction(self):
    raise AttributeError("'WindowsPath' object has no attribute 'is_junction'")  # como no Python 3.11


@WINDOWS
def test_junction_is_found_without_path_is_junction(tmp_path, monkeypatch):
    link = _junction(tmp_path / "destino", tmp_path / "dados")
    plain = tmp_path / "comum"
    plain.mkdir()
    monkeypatch.setattr(Path, "is_junction", _no_is_junction, raising=False)
    assert ps._redirected(link)
    assert ps._redirected(link / "sub")
    assert not ps._redirected(plain)


@WINDOWS
def test_junction_check_agrees_with_python(tmp_path):
    link = _junction(tmp_path / "destino", tmp_path / "dados")
    for path in (link, tmp_path / "destino", tmp_path):
        assert ps.is_junction(path) == path.is_junction(), path
