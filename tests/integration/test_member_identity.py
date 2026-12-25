# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Dois cooperados com o mesmo nome não se confundem em nenhuma tela (achados 1, 5, 6, 9, 10 e 17)."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QMessageBox

from coopera.application import dtos as d
from coopera.application.bootstrap import build_application_services
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import (
    QualityVerdict,
    TitleOriginType,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.presentation.dialogs.member_dialog import MemberDialog
from coopera.presentation.dialogs.transaction_dialog import TransactionDialog
from coopera.presentation.views import titles_panel
from coopera.presentation.views.contracts_supply_panel import NewMemberCommitmentDialog
from coopera.presentation.views.custody_authorizations_panel import (
    CustodyAuthorizationDialog,
    CustodyAuthorizationsPanel,
)
from coopera.presentation.views.documents_panel import DocumentsPanel
from coopera.presentation.views.finance_view import FinanceView
from coopera.presentation.views.logistics_panel import NewCollectionPointDialog
from coopera.presentation.views.receiving_view import ReceivingView, _ProposalDialog

DAY = date(2026, 12, 20)
NAME = "João da Silva"


def _become(role: UserRole) -> None:
    SessionContext.set_current_user(
        d.UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Pessoa", role=role)
    )


class Twins:
    """Dois homônimos na mesma comunidade; só o CPF os separa."""

    def __init__(self):
        self.svcs = build_application_services()
        members = self.svcs.member_service
        self.first = members.create_member(d.MemberCreateDTO(NAME, community="Vila Rio", cpf="529.982.247-25"))
        self.second = members.create_member(d.MemberCreateDTO(NAME, community="Vila Rio", cpf="111.444.777-35"))
        self.product = self.svcs.product_service.create_product(d.ProductCreateDTO(name="Mel", default_unit="kg"))

    def deliver(self, member, quantity="50.000") -> str:
        svc = self.svcs.receiving_service
        origin = svc.create_origin(member.id, "Apiário")
        receipt = svc.submit_proposal(ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=member.id, origin_id=origin.id,
            product_id=self.product.id, unit="kg", measurement_mode="DIRECT", occurred_on=DAY,
            measured_quantity=Decimal(quantity),
        ))
        svc.confirm(ReceivingDecisionDTO(
            command_id=str(uuid4()), receipt_id=receipt.id,
            expected_version=receipt.version, accepted_quantity=Decimal(quantity),
        ))
        return receipt.id

    @property
    def labels(self) -> dict[str, str]:
        return {m.id: m.label for m in self.svcs.member_service.list_members()}


@pytest.fixture
def twins(test_engine):
    QApplication.instance() or QApplication([])
    _become(UserRole.ADMINISTRADOR)
    return Twins()


def _options(combo: QComboBox) -> dict:
    return {combo.itemData(i): combo.itemText(i) for i in range(combo.count()) if isinstance(combo.itemData(i), str)}


def test_every_choice_list_separates_the_two(twins):
    """A mesma regra em liberação, recebimento, ofertas de contrato, ponto de coleta, caixa e documentos."""
    svcs, labels = twins.svcs, twins.labels
    assert labels[twins.first.id] != labels[twins.second.id]
    assert all(NAME in text and "Vila Rio" in text for text in labels.values())
    members = svcs.member_service.list_members()
    receiving = ReceivingView(svcs.receiving_service, svcs.member_service, svcs.product_service)
    documents = DocumentsPanel(svcs.document_service, svcs.member_service)
    documents.refresh()
    windows = [
        CustodyAuthorizationDialog(svcs.custody_authorization_service, members, [twins.product]),
        _ProposalDialog(receiving),
        NewMemberCommitmentDialog(svcs.contract_supply_service, members, [twins.product]),
        NewCollectionPointDialog(svcs.logistics_service, members),
        TransactionDialog(svcs.finance_service.list_categories(), members),
        titles_panel.TitleDialog(svcs.title_service, members),
    ]
    for window in [*windows, documents]:
        shown = [options for combo in window.findChildren(QComboBox) if twins.first.id in (options := _options(combo))]
        if window is documents and not shown:
            continue  # a lista de cooperados dos documentos só é montada ao escolher essa categoria
        assert shown, type(window).__name__
        for options in shown:
            assert {twins.first.id: options[twins.first.id], twins.second.id: options[twins.second.id]} == labels, (
                type(window).__name__
            )
    for window in [*windows, documents, receiving]:
        window.close()


def test_an_inactive_namesake_still_counts(twins):
    alone = twins.svcs.member_service.create_member(d.MemberCreateDTO("Rita Souza", community="Moju"))
    gone = twins.svcs.member_service.create_member(d.MemberCreateDTO("Rita Souza", community="Acará"))
    twins.svcs.member_service.deactivate_member(gone.id)
    active = {m.id: m.label for m in twins.svcs.member_service.list_members(include_inactive=False)}
    assert gone.id not in active and "Moju" in active[alone.id]
    assert "Moju" in twins.svcs.member_service.member_labels()[alone.id]


def test_the_profile_without_the_cpf_gets_distinct_labels_and_no_new_digits(twins):
    _become(UserRole.CONSULTA)  # o único perfil sem CPF_READ
    for labels in (twins.labels, twins.svcs.member_service.member_labels()):
        first, second = labels[twins.first.id], labels[twins.second.id]
        assert first != second
        assert "CPF" not in first + second and "*" not in first + second
        # Nenhum pedaço de três algarismos do CPF aparece, nem os do meio, que a máscara do cadastro mostra.
        for label, digits in ((first, ("529", "982", "247")), (second, ("111", "444", "777"))):
            shown = label.replace(twins.first.id[:8], "").replace(twins.second.id[:8], "")
            assert not any(part in shown for part in digits)


def test_reports_do_not_show_the_cpf_to_who_cannot_read_it(twins):
    quality = twins.svcs.quality_inspection_service
    for member in (twins.first, twins.second):
        quality.record_inspection(d.QualityInspectionCreateDTO(
            product_id=twins.product.id, receiving_id=twins.deliver(member), member_id=member.id, inspection_date=DAY))
    assert all("[CPF •••" in row.member_name for row in quality.list_inspections())
    _become(UserRole.CONSULTA)
    names = [row.member_name for row in quality.list_inspections()]
    assert len(set(names)) == 2 and not any("CPF" in name for name in names)


def test_new_release_and_new_delivery_start_without_a_member(twins, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *a: said.append(text))
    svcs = twins.svcs
    twins.deliver(twins.first)
    release = CustodyAuthorizationDialog(
        svcs.custody_authorization_service, svcs.member_service.list_members(), [twins.product]
    )
    assert release.member_combo.currentData() is None
    release.qty_input.setText("5")
    release.doc_input.setText("Termo 1")
    release._on_save()
    assert release.created_authorization is None and len(said) == 1 and "cooperado" in said[0]
    release.close()
    delivery = _ProposalDialog(ReceivingView(svcs.receiving_service, svcs.member_service, svcs.product_service))
    assert delivery.member.currentData() is None
    delivery.close()


def test_payment_shows_who_receives_and_reaches_that_person(twins, monkeypatch):
    svcs = twins.svcs
    svcs.finance_service.record_transaction(d.TransactionCreateDTO(DAY, "Saldo inicial", "200", TransactionType.ENTRADA))
    for member, amount in ((twins.first, "300"), (twins.second, "200")):
        svcs.title_service.create_title(d.FinancialTitleCreateDTO(
            TitleType.PAYABLE, DAY, DAY, Decimal(amount), TitleOriginType.MANUAL, "Mel", member_id=member.id
        ))
    panel = titles_panel.TitlesPanel(svcs.title_service, svcs.member_service)
    panel.refresh()
    labels = svcs.member_service.member_labels()
    row = next(i for i, title in enumerate(panel.current_titles) if title.member_id == twins.second.id)
    in_table = [panel.table.item(row, column).text() for column in range(panel.table.columnCount())
                if panel.table.item(row, column)]
    assert any(labels[twins.second.id] in text for text in in_table)
    panel.table.selectRow(row)

    def pay(dialog):
        assert labels[twins.second.id] in dialog.party_label.text() and "Quem recebe" in dialog.party_label.text()
        assert labels[twins.first.id] not in dialog.party_label.text()
        dialog._on_confirm()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(titles_panel.SettleTitleDialog, "exec", pay)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    panel.open_settle_dialog()
    (paid,) = svcs.finance_service.list_transactions(tx_type=TransactionType.SAIDA)
    assert (paid.member_id, paid.amount, paid.transaction_type) == (twins.second.id, Decimal("200.00"), TransactionType.SAIDA)
    cash = FinanceView(svcs.finance_service, svcs.member_service)
    cash.refresh()
    cells = [cash.table.item(0, column).text() for column in range(cash.table.columnCount()) if cash.table.item(0, column)]
    assert any(labels[twins.second.id] in text for text in cells)
    cash.close()
    panel.close()


def test_a_title_without_a_member_says_so(twins):
    (title,) = twins.svcs.title_service.create_title(d.FinancialTitleCreateDTO(
        TitleType.PAYABLE, DAY, DAY, Decimal(10), TitleOriginType.MANUAL, "Frete"
    ))
    dialog = titles_panel.SettleTitleDialog(twins.svcs.title_service, title)
    assert "nenhum cooperado vinculado" in dialog.party_label.text()
    dialog.close()


def test_reports_deliveries_and_releases_say_which_one(twins):
    svcs = twins.svcs
    receipts = {member.id: twins.deliver(member) for member in (twins.first, twins.second)}
    labels = svcs.member_service.member_labels()
    quality = svcs.quality_inspection_service
    for member_id, receipt in receipts.items():
        quality.record_inspection(d.QualityInspectionCreateDTO(
            twins.product.id, DAY, receiving_id=receipt, verdict=QualityVerdict.APPROVED
        ))
        svcs.custody_authorization_service.authorize_release(d.CustodyAuthorizationCreateDTO(
            str(uuid4()), member_id, twins.product.id, Decimal(5), DAY, "Termo"
        ))
    assert {x.member_name for x in quality.list_inspections()} == set(labels.values())
    assert {x.member_label for x in quality.list_deliveries(twins.product.id)} == set(labels.values())
    panel = CustodyAuthorizationsPanel(
        svcs.custody_authorization_service, svcs.member_service, svcs.product_service,
        price_fixation_service=svcs.price_fixation_service,
    )
    panel.refresh()
    assert {panel.table.item(row, 1).text() for row in range(2)} == set(labels.values())
    panel.close()
    receiving = ReceivingView(svcs.receiving_service, svcs.member_service, svcs.product_service)
    receiving.filter.setCurrentIndex(1)
    receiving.refresh()
    assert {receiving.table.item(row, 1).text() for row in range(2)} == set(labels.values())
    receiving.close()


@pytest.mark.parametrize("go_on", [False, True])
def test_a_repeated_name_is_shown_before_saving(twins, monkeypatch, go_on):
    asked = []

    def answer(box):
        asked.append(box.text())
        button = next(b for b in box.buttons() if b.text() == ("É outra pessoa" if go_on else "Voltar"))
        monkeypatch.setattr(box, "clickedButton", lambda: button)
        return 0

    monkeypatch.setattr(QMessageBox, "exec", answer)
    dialog = MemberDialog(namesakes=twins.svcs.member_service.list_namesakes)
    dialog.name_input.setText("joao  da silva")
    dialog._on_save()
    assert len(asked) == 1 and all(label in asked[0] for label in twins.labels.values())
    assert (dialog.result() == QDialog.DialogCode.Accepted) is go_on
    dialog.close()
