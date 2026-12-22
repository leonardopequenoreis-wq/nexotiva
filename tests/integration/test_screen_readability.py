# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Leitura das telas: nomes em português na Auditoria e títulos inteiros na conferência.

Achados do ensaio de atualização pelas telas (4/12/2026):
- a tela de Auditoria mostrava nomes técnicos em inglês para as ações de
  sincronização e recebimento (ex.: ``SyncGenerationRotation``), na tabela e no
  filtro de entidades;
- a janela "Conferir unidade do histórico" cortava os títulos das colunas
  ("idade do cadas", "istros sem unid") e os nomes de produto.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from coopera.application.dtos import LegacyUnitPendingDTO, audit_entity_label
from coopera.application.sync.projections import SYNCABLE_PROJECTIONS

SRC = Path(__file__).resolve().parents[2] / "src" / "coopera"

_PATTERNS = (
    re.compile(r'entity_name="([A-Za-z]+)"'),
    re.compile(r'^[A-Z_]+_ENTITY = "([A-Za-z]+)"', re.MULTILINE),
    re.compile(r'_audit\(\s*repo,\s*"([A-Za-z]+)"'),
)


def _audited_entity_names() -> set[str]:
    """Todos os nomes de entidade que o código grava em audit_logs."""
    names: set[str] = set()
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern in _PATTERNS:
            names.update(pattern.findall(text))
    # recovery_apply e reconciliação gravam o tipo da entidade sincronizada
    names.update(SYNCABLE_PROJECTIONS)
    return names


def test_scan_finds_the_known_entity_names():
    names = _audited_entity_names()
    for expected in ("Member", "SyncGenerationActivation", "SyncGenerationRotation", "Receiving", "SyncPairing"):
        assert expected in names


@pytest.mark.parametrize("name", sorted(_audited_entity_names()))
def test_every_audited_entity_has_a_portuguese_name(name):
    label = audit_entity_label(name)
    assert label and label != name, f"{name} aparece com o nome técnico na tela de Auditoria"


def test_unknown_entity_falls_back_to_its_own_name():
    assert audit_entity_label("EntidadeFutura") == "EntidadeFutura"


def test_audit_filter_lists_portuguese_names_and_still_filters_by_the_real_name(db_session):
    from PySide6.QtWidgets import QApplication

    from coopera.application.audit_service import AuditService
    from coopera.domain.value_objects import AuditAction
    from coopera.infrastructure.repositories.audit_repo import AuditRepository
    from coopera.presentation.views.audit_view import AuditLogView

    app = QApplication.instance() or QApplication([])
    assert app is not None
    repo = AuditRepository(session=db_session)
    repo.log(action=AuditAction.CREATE, entity_name="SyncGenerationRotation", entity_id="g2", user="t")
    repo.log(action=AuditAction.CREATE, entity_name="Member", entity_id="m1", user="t")

    view = AuditLogView(audit_service=AuditService(audit_repo=repo))
    try:
        view.refresh()
        combo = view.combo_entity
        items = {combo.itemText(i): combo.itemData(i) for i in range(combo.count())}
        assert items.get("Nova Geração de Sincronização") == "SyncGenerationRotation"
        assert items.get("Cooperado") == "Member"
        assert "SyncGenerationRotation" not in items

        combo.setCurrentIndex(combo.findText("Nova Geração de Sincronização"))
        view.refresh()
        assert combo.currentData() == "SyncGenerationRotation"
        assert view.table.rowCount() == 1
        assert view.table.item(0, 3).text() == "Nova Geração de Sincronização"
    finally:
        view.close()
        view.deleteLater()


class _StubInventory:
    def __init__(self, pending):
        self._pending = pending

    def legacy_unit_report(self):
        return list(self._pending)


def test_legacy_unit_dialog_shows_whole_headers_and_product_names():
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.dialogs.legacy_unit_dialog import LegacyUnitDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None
    now = datetime(2026, 9, 30, 12, tzinfo=UTC)
    long_name = "Castanha-do-Brasil (com casca) — lote comunitário"
    dialog = LegacyUnitDialog(
        service=_StubInventory([
            LegacyUnitPendingDTO("p1", long_name, "kg", 2, now, now, ("kg",)),
        ])
    )
    try:
        table = dialog.table
        header_fm = table.horizontalHeader().fontMetrics()
        content_fm = table.fontMetrics()
        for col in range(table.columnCount()):
            text = table.horizontalHeaderItem(col).text()
            assert table.columnWidth(col) >= header_fm.horizontalAdvance(text), (
                f"título '{text}' cortado: coluna com {table.columnWidth(col)} px"
            )
        assert table.columnWidth(0) >= content_fm.horizontalAdvance(long_name)
        assert table.item(0, 0).toolTip() == long_name
    finally:
        dialog.close()
        dialog.deleteLater()
