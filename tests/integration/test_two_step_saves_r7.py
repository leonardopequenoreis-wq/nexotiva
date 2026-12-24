# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ações que gravam em duas etapas dizem o que ficou gravado (parecer do juiz, 23/12/2026)."""

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from sqlalchemy import func, select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import BuyerCreateDTO, MemberCreateDTO, ProductCreateDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType, CommercialModality
from coopera.infrastructure.database import models as m
from coopera.presentation.dialogs.cooperative_settings_dialog import CooperativeSettingsDialog
from coopera.presentation.views.commercial_operations_panel import CommercialOperationDialog

YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No


@pytest.fixture
def svcs(db_session):
    app = QApplication.instance() or QApplication([])
    yield build_application_services()
    app.processEvents()


@pytest.mark.parametrize("error", [ValidationError("Sem política vigente."), RuntimeError("database is locked")])
def test_operation_is_saved_once_even_if_the_contribution_fails(svcs, db_session, monkeypatch, error):
    svcs.member_service.create_member(MemberCreateDTO(name="Ana Fictícia"))
    svcs.product_service.create_product(ProductCreateDTO(name="Cacau"))
    svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Feira", buyer_type=next(iter(BuyerType))))
    dialog = CommercialOperationDialog(
        svcs.commercial_operation_service, svcs.member_service.list_members(), svcs.product_service.list_products(),
        svcs.buyer_service.list_buyers(), contribution_service=svcs.contribution_service,
    )
    dialog.modality_combo.setCurrentIndex(dialog.modality_combo.findData(CommercialModality.MEDIATED_DIRECT))
    for combo in (dialog.member_combo, dialog.product_combo, dialog.buyer_combo):
        combo.setCurrentIndex(next(i for i in range(combo.count()) if combo.itemData(i)))
    dialog.qty_input.setText("5")
    dialog.gross_input.setText("10,00")
    dialog.assess_check.setChecked(True)
    commands, asked, answers = [], [], [YES, NO]

    def fail(**kwargs):
        commands.append(kwargs["command_id"])
        raise error

    monkeypatch.setattr(svcs.contribution_service, "assess_contribution", fail)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or answers.pop(0))
    dialog._on_save()

    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.created_operation is not None
    assert db_session.scalar(select(func.count()).select_from(m.CommercialOperationModel)) == 1
    assert len(commands) == 2 and len(set(commands)) == 1
    assert "A operação foi gravada, mas a contribuição não" in asked[0]
    assert "locked" not in asked[0]


@pytest.mark.parametrize("first_fails", [False, True])
def test_cooperative_settings_say_what_was_saved(svcs, monkeypatch, first_fails):
    dialog = CooperativeSettingsDialog(svcs.cooperative_service, profile_service=svcs.cooperative_profile_service)
    dialog.input_trade_name.setText("Cooperativa Nova")
    dialog.chk_mod_docs.setChecked(not dialog.chk_mod_docs.isChecked())
    said = []

    def fail(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    if first_fails:
        monkeypatch.setattr(svcs.cooperative_service, "update_cooperative", fail)
    else:
        monkeypatch.setattr(svcs.cooperative_profile_service, "save_profile", fail)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    dialog._on_save()

    saved = svcs.cooperative_service.get_current().trade_name == "Cooperativa Nova"
    assert saved is not first_fails
    assert ("Nada foi gravado" in said[0]) is first_fails
    assert "locked" not in said[0]
