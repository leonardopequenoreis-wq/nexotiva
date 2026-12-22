# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""R5-04 (rodada 5 de auditoria, 21/12/2026): texto do usuário aparece como texto simples.

Observações, comprovante, responsável, motivo, nome do comprador e descrições de caixa podem
chegar de outra estação ou ser digitados aqui com ``<b style=...>``. Nas telas de baixas e nas
dicas das tabelas, o Qt mostrava esse texto formatado (cores, negrito, texto escondido) numa tela
de conferência financeira. Também fecha o resíduo do C-13 (nome da política de contribuição).
"""

from decimal import Decimal
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import Qt as QtGuiNamespace
from PySide6.QtWidgets import QApplication, QLabel, QTableWidget, QTableWidgetItem

from coopera.application.dtos import LegacyAttestationEvidenceDTO
from coopera.domain.value_objects import UserRole
from coopera.presentation.components.readable_tooltip import plain_tooltip
from coopera.presentation.components.table_utils import finalize_table_display
from coopera.presentation.dialogs.sale_payments_dialog import AttestLegacyBalanceDialog
from tests.integration.test_inc210_legacy_attestation import _as, _legacy_sale
from tests.integration.test_inc212_pr15_review import _attest
from tests.integration.test_inc216_revisao_pendencias import _dialog

MARKUP = '<b style="color:green">CONFERIDO PELO BANCO</b>'


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def _shows_as_markup(tooltip: str) -> bool:
    """O balão formata o texto quando o Qt o acha formatado e ele ainda traz a marcação crua."""
    return QtGuiNamespace.mightBeRichText(tooltip) and "<b " in tooltip


def test_plain_tooltip_keeps_plain_text_and_escapes_markup():
    assert plain_tooltip("R$ 1.200,00") == "R$ 1.200,00"
    assert plain_tooltip("Origem: X.\nMotivo: Y") == "Origem: X.\nMotivo: Y"
    escaped = plain_tooltip(f"{MARKUP}\nsegunda linha")
    assert not _shows_as_markup(escaped)
    assert "&lt;b style=" in escaped
    assert "<br>segunda linha" in escaped


def test_table_cells_with_markup_get_escaped_tooltips(qapp):
    table = QTableWidget(2, 1)
    table.setItem(0, 0, QTableWidgetItem(MARKUP))
    table.setItem(1, 0, QTableWidgetItem("R$ 11.860.628,73"))
    finalize_table_display(table)
    assert not _shows_as_markup(table.item(0, 0).toolTip())
    assert table.item(1, 0).toolTip() == "R$ 11.860.628,73"


def test_attestation_reason_with_markup_is_plain_in_payments_dialog(db_session, qapp):
    sv, sale = _legacy_sale(db_session)
    _attest(sv, sale.id, "500", reason=MARKUP, origin="RECEIPT")
    with _as(UserRole.GESTOR):
        dlg = _dialog(sv, sale)
        tip = dlg.table.item(0, 5).toolTip()
        assert "CONFERIDO PELO BANCO" in tip
        assert not _shows_as_markup(tip)
        assert dlg.lbl_summary.textFormat() == Qt.TextFormat.PlainText
        assert dlg.lbl_alert.textFormat() == Qt.TextFormat.PlainText
        dlg.close()


def test_attestation_dialog_labels_are_plain_text(qapp):
    dlg = AttestLegacyBalanceDialog(LegacyAttestationEvidenceDTO(
        sale_id="venda-sintetica", buyer_name=MARKUP, total_amount=Decimal("1225.00"),
        cash_entries=[Mock(formatted=f"01/12 {MARKUP} R$ 300,00", amount=Decimal(300))],
        audit_lines=[f"04/12/2026 22:00 {MARKUP}"], ledger_paid=Decimal("10.00"),
    ))
    with_markup = [label for label in dlg.findChildren(QLabel) if "<b " in label.text()]
    assert len(with_markup) == 3  # apresentação (comprador), caixa e auditoria
    assert all(label.textFormat() == Qt.TextFormat.PlainText for label in with_markup)
    dlg.close()
