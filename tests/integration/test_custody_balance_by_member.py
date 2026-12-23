# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Saldo em custódia por cooperado (rodada 6 de qualidade, 22/12/2026).

C1: ninguém libera produto guardado em nome de outro cooperado. C2: entrega já liberada não é estornada
antes da revogação. C3: posição, lista e comprovante descontam as liberações. C4: o atalho da Produção
não escolhe outra origem em silêncio. C17: o estorno de recebimento aparece como saída.
"""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import update

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.receiving_service import ReceivingService
from coopera.application.session_context import SessionContext
from coopera.domain.entities import InventoryMovement
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType, MovementType, UserRole
from coopera.infrastructure.database.models import CustodyAuthorizationModel, ReceivingModel
from coopera.infrastructure.repositories.inventory_repo import InventoryRepository

TODAY = date.today()


@pytest.fixture(autouse=True)
def _application():
    return QApplication.instance() or QApplication([])


def _user(role=UserRole.GESTOR, user_id=None):
    user = UserDTO(id=user_id or str(uuid4()), username="sessao.custodia", full_name="Sessão Custódia", role=role)
    SessionContext.set_current_user(user)
    return user


@pytest.fixture
def coop(db_session):
    _user(UserRole.ADMINISTRADOR)
    svcs = build_application_services()
    product = svcs.product_service.create_product(ProductCreateDTO(name="Castanha Teste", default_unit="kg"))
    people = {}
    for name in ("Ana", "Beto"):
        member = svcs.member_service.create_member(MemberCreateDTO(name=f"{name} Fictícia", community="Vila"))
        people[name] = SimpleNamespace(
            id=member.id, name=member.name, origin=svcs.receiving_service.create_origin(member.id, f"Ramal {name}").id
        )
    _user()
    return SimpleNamespace(svcs=svcs, product=product, **people)


def _deliver(coop, person, quantity, accepted=None, *, days_ago=0):
    service = coop.svcs.receiving_service
    pending = service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=person.id, origin_id=person.origin,
            product_id=coop.product.id, unit="kg", measurement_mode="DIRECT",
            occurred_on=TODAY - timedelta(days=days_ago), measured_quantity=Decimal(quantity),
        )
    )
    return service.confirm(
        ReceivingDecisionDTO(
            pending.id, str(uuid4()), pending.version, Decimal(accepted or quantity), "Umidade" if accepted else ""
        )
    )


def _release(coop, person, quantity, receipt=None):
    return coop.svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=str(uuid4()), member_id=person.id, product_id=coop.product.id, quantity=Decimal(quantity),
            authorization_date=TODAY, document_reference="Termo de teste",
            receiving_id=receipt.id if receipt else None,
        )
    )


def _reverse(coop, receipt):
    return coop.svcs.receiving_service.reverse(receipt.id, str(uuid4()), receipt.version, "Pesagem errada")


def _stock(coop):
    row = next(p for p in coop.svcs.inventory_service.get_stock_position() if p.product_id == coop.product.id)
    return row.own_balance, row.custody_balance


def _position(coop):
    return {p.member_id: p.quantity for p in coop.svcs.receiving_service.custody_position()}


# --- C1 -------------------------------------------------------------------------------------------


def test_member_cannot_release_product_kept_for_another_member(coop):
    _deliver(coop, coop.Ana, "10")
    _deliver(coop, coop.Beto, "90")
    with pytest.raises(ValidationError, match=r"Ana Fictícia.*10,0 kg") as error:
        _release(coop, coop.Ana, "70")
    assert "custódia insuficiente" in str(error.value)
    assert _stock(coop) == (Decimal("0.000"), Decimal("100.000"))
    assert coop.svcs.custody_authorization_service.list_authorizations() == []
    _release(coop, coop.Ana, "10")
    with pytest.raises(ValidationError, match="custódia insuficiente"):
        _release(coop, coop.Ana, "0.001")
    assert _position(coop) == {coop.Ana.id: Decimal("0.000"), coop.Beto.id: Decimal("90.000")}


def test_release_tied_to_a_delivery_stops_at_that_delivery(coop):
    small = _deliver(coop, coop.Ana, "10")
    _deliver(coop, coop.Ana, "40")
    with pytest.raises(ValidationError, match="custódia insuficiente"):
        _release(coop, coop.Ana, "11", small)
    _release(coop, coop.Ana, "10", small)
    with pytest.raises(ValidationError, match="custódia insuficiente"):
        _release(coop, coop.Ana, "1", small)
    _release(coop, coop.Ana, "40")
    assert _stock(coop) == (Decimal("50.000"), Decimal("0.000"))


def test_refused_or_pending_delivery_gives_nothing_to_release(coop):
    _deliver(coop, coop.Beto, "50")
    refused = _deliver(coop, coop.Ana, "20", "0")
    for receipt in (None, refused):
        with pytest.raises(ValidationError, match="custódia insuficiente"):
            _release(coop, coop.Ana, "1", receipt)


# --- C2 -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("tied", [True, False])
def test_released_delivery_is_reversed_only_after_revoking(coop, tied):
    receipt = _deliver(coop, coop.Beto, "50")
    release = _release(coop, coop.Beto, "30", receipt if tied else None)
    with pytest.raises(ValidationError, match=r"30,0 kg.*Revog"):
        _reverse(coop, receipt)
    assert _stock(coop) == (Decimal("30.000"), Decimal("20.000"))
    coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Engano")
    assert _reverse(coop, receipt).status == "REVERSED"
    assert _stock(coop) == (Decimal("0.000"), Decimal("0.000"))


def test_reversal_is_allowed_while_other_deliveries_cover_the_release(coop):
    first = _deliver(coop, coop.Ana, "30", days_ago=2)
    _deliver(coop, coop.Ana, "50", days_ago=1)
    _release(coop, coop.Ana, "50")
    assert _reverse(coop, first).status == "REVERSED"
    assert _stock(coop) == (Decimal("50.000"), Decimal("0.000"))
    assert _position(coop) == {coop.Ana.id: Decimal("0.000")}


def test_reversal_never_uses_the_product_of_another_member(coop):
    receipt = _deliver(coop, coop.Ana, "30")
    _deliver(coop, coop.Beto, "500")
    _release(coop, coop.Ana, "5")
    with pytest.raises(ValidationError, match=r"5,0 kg.*Revog"):
        _reverse(coop, receipt)


def test_release_made_elsewhere_still_blocks_the_reversal(coop, db_session):
    """A autorização não é sincronizada: aqui só chegam os movimentos de estoque."""
    receipt = _deliver(coop, coop.Beto, "50")
    release = _release(coop, coop.Beto, "50")
    hidden = update(CustodyAuthorizationModel).where(CustodyAuthorizationModel.id == release.id)
    db_session.execute(hidden.values(status="REVOKED"))
    # Sem a autorização visível, resta a trava pelo saldo do estoque.
    db_session.commit()
    with pytest.raises(ValidationError, match="estoque em custódia"):
        _reverse(coop, receipt)
    notes = coop.svcs.receiving_service.custody_differences()
    assert [(n.product_name, n.unit, n.members_quantity, n.stock_quantity) for n in notes] == [
        ("Castanha Teste", "kg", Decimal("50.000"), Decimal("0.000"))
    ]
    db_session.execute(hidden.values(status="ACTIVE"))
    db_session.commit()
    assert coop.svcs.receiving_service.custody_differences() == []


def test_revoking_repairs_a_base_that_already_has_negative_custody(coop, db_session):
    """Base anterior à correção (−50 kg): a tela avisa e a revogação conserta, sem mexer no banco."""
    receipt = _deliver(coop, coop.Beto, "50")
    release = _release(coop, coop.Beto, "50")
    db_session.execute(update(ReceivingModel).where(ReceivingModel.id == receipt.id).values(status="REVERSED"))
    db_session.commit()
    InventoryRepository(session=db_session).add_movement(
        InventoryMovement(
            product_id=coop.product.id, movement_type=MovementType.EXIT_RECEIVING_REVERSAL, quantity=Decimal(50),
            unit="kg", movement_date=TODAY, reference_type="RECEIVING_REVERSAL", reference_id=receipt.id,
            custody_regime="CUSTODY", receiving_id=receipt.id,
        )
    )
    assert _stock(coop) == (Decimal("50.000"), Decimal("-50.000"))
    service = coop.svcs.receiving_service
    assert [(d.members_quantity, d.stock_quantity) for d in service.custody_differences()] == [(0, Decimal(-50))]
    with pytest.raises(ValidationError, match="custódia insuficiente"):
        _release(coop, coop.Beto, "1")
    coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Entrega estornada")
    assert _stock(coop) == (Decimal("0.000"), Decimal("0.000"))
    assert service.custody_differences() == []


# --- C3 -------------------------------------------------------------------------------------------


def test_position_list_and_stock_agree_after_release_and_revocation(coop):
    receipt = _deliver(coop, coop.Ana, "100", "85")
    release = _release(coop, coop.Ana, "60")
    service = coop.svcs.receiving_service
    row = service.custody_position()[0]
    assert (row.accepted, row.released, row.quantity) == (Decimal("85.000"), Decimal("60.000"), Decimal("25.000"))
    assert service.get(receipt.id).custody_balance == Decimal("25.000")
    assert [r.custody_balance for r in service.list_receipts()] == [Decimal("25.000")]
    assert _stock(coop)[1] == Decimal("25.000")
    assert service.custody_differences() == []
    coop.svcs.custody_authorization_service.revoke_authorization(release.id, reason="Engano")
    assert _position(coop) == {coop.Ana.id: Decimal("85.000")}


def test_sale_of_released_product_keeps_the_custody_balance(coop):
    _deliver(coop, coop.Ana, "85")
    _release(coop, coop.Ana, "60")
    buyer = coop.svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Feira", buyer_type=BuyerType.INSTITUCIONAL))
    coop.svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id, sale_date=TODAY,
            items=[SaleItemCreateDTO(coop.product.id, Decimal(50), "kg", Decimal("20.00"))],
        )
    )
    assert _position(coop) == {coop.Ana.id: Decimal("25.000")}


def test_oldest_delivery_leaves_first_and_filters_do_not_change_the_balance(coop):
    old = _deliver(coop, coop.Ana, "30", days_ago=20)
    new = _deliver(coop, coop.Ana, "40", days_ago=1)
    _release(coop, coop.Ana, "35")
    service = coop.svcs.receiving_service
    assert service.get(old.id).custody_balance == Decimal("0.000")
    assert service.get(new.id).custody_balance == Decimal("35.000")
    only_new = service.custody_position(start=TODAY - timedelta(days=5))
    assert [p.quantity for p in only_new] == [Decimal("35.000")]


def test_technician_sees_own_deliveries_with_the_release_discounted(coop):
    technician = str(uuid4())
    _deliver(coop, coop.Ana, "30", days_ago=9)
    service = coop.svcs.receiving_service
    _user(UserRole.TECNICO, technician)
    pending = service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=str(uuid4()), member_id=coop.Ana.id, origin_id=coop.Ana.origin,
            product_id=coop.product.id, unit="kg", measurement_mode="DIRECT", occurred_on=TODAY,
            measured_quantity=Decimal(40),
        )
    )
    _user()
    service.confirm(ReceivingDecisionDTO(pending.id, str(uuid4()), pending.version, Decimal(40), ""))
    _release(coop, coop.Ana, "35")
    _user(UserRole.TECNICO, technician)
    assert [p.quantity for p in service.custody_position()] == [Decimal("35.000")]
    assert service.custody_differences() == []  # o técnico só vê as próprias entregas: não compara com o estoque


def test_receipt_and_spreadsheet_show_the_released_quantity(coop, tmp_path):
    from openpyxl import load_workbook

    pages = []
    renderer = SimpleNamespace(render_html_to_pdf=lambda html, path: pages.append(html) or path)
    service = ReceivingService(pdf_renderer=renderer)
    receipt = _deliver(coop, coop.Ana, "100", "85")
    service.export_receipt(receipt.id, tmp_path / "antes.pdf")
    _release(coop, coop.Ana, "60")
    service.export_receipt(receipt.id, tmp_path / "depois.pdf")
    before, after = pages
    assert "85,000 kg" in before and "Liberado para venda" not in before
    assert "60,000 kg" in after and "25,000 kg" in after and "Liberado para venda" in after
    assert f"Saldo em custódia em {TODAY:%d/%m/%Y}" in after

    book = load_workbook(service.export_custody_position(tmp_path / "custodia.xlsx"))
    for name in ("Por produto", "Por cooperado e origem", "Lotes"):
        rows = [[c.value for c in r] for r in book[name].iter_rows()]
        header = next(i for i, r in enumerate(rows) if "Saldo em custódia" in r)
        line = dict(zip(rows[header], rows[header + 1], strict=True))
        assert (line["Aceito"], line["Liberado"], line["Saldo em custódia"]) == (85, 60, 25)


# --- Telas ----------------------------------------------------------------------------------------


def _receiving_view(coop):
    from coopera.presentation.views.receiving_view import ReceivingView

    return ReceivingView(coop.svcs.receiving_service, coop.svcs.member_service, coop.svcs.product_service)


def test_position_tab_warns_when_stock_and_members_disagree(coop, db_session):
    _deliver(coop, coop.Beto, "50")
    release = _release(coop, coop.Beto, "20")
    view = _receiving_view(coop)
    try:
        view.refresh_position()
        assert view.position_table.item(0, 4).text() == "30,0 kg"
        assert "50,0 kg" in view.position_table.item(0, 4).toolTip()
        assert view.position_warning.isHidden()
        db_session.execute(
            update(CustodyAuthorizationModel).where(CustodyAuthorizationModel.id == release.id).values(status="REVOKED")
        )
        db_session.commit()
        view.refresh_position()
        assert not view.position_warning.isHidden()
        assert "Castanha Teste" in view.position_warning.text() and "30,0 kg" in view.position_warning.text()
        view.reset_session()
        assert view.position_warning.isHidden() and view.position_warning.text() == ""
    finally:
        view.deleteLater()


def _prefilled(coop, hint):
    from coopera.presentation.views.receiving_view import ReceivingPrefill, _ProposalDialog

    view = _receiving_view(coop)
    prefill = ReceivingPrefill(coop.Ana.id, coop.product.id, TODAY, hint, "Colheita apontada.")
    return view, _ProposalDialog(view, prefill=prefill)


def test_unregistered_origin_is_never_replaced_by_another(coop, monkeypatch):
    from coopera.presentation.views import receiving_view as module

    warnings = []
    monkeypatch.setattr(module.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    view, dialog = _prefilled(coop, "Várzea <b>Nova</b>")
    try:
        assert dialog.origin.currentIndex() == -1
        assert not dialog.origin_hint.isHidden() and "Várzea <b>Nova</b>" in dialog.origin_hint.text()
        dialog.gross.setText("5")
        dialog._submit()
        assert len(warnings) == 1 and "a origem" in warnings[0]
        assert coop.svcs.receiving_service.list_receipts() == []

        asked = []
        monkeypatch.setattr(
            module.QInputDialog, "getText", lambda *a, **k: asked.append(k.get("text")) or (k.get("text"), True)
        )
        dialog._new_origin()
        assert asked == ["Várzea <b>Nova</b>"]
        assert dialog.origin.currentText() == "Várzea <b>Nova</b>" and dialog.origin_hint.isHidden()
    finally:
        dialog.deleteLater()
        view.deleteLater()


def test_changing_the_member_and_back_never_picks_an_origin(coop):
    view, dialog = _prefilled(coop, "Várzea")
    try:
        ana = dialog.member.currentIndex()
        dialog.member.setCurrentIndex(1 - ana if dialog.member.count() == 2 else (ana + 1) % dialog.member.count())
        assert dialog.origin.currentIndex() == -1 and not dialog.origin_hint.isHidden()
        dialog.member.setCurrentIndex(ana)
        assert dialog.origin.currentIndex() == -1 and "Várzea" in dialog.origin_hint.text()
    finally:
        dialog.deleteLater()
        view.deleteLater()


def test_a_correction_starts_from_the_original_delivery(coop):
    from coopera.presentation.views.receiving_view import _ProposalDialog

    coop.svcs.receiving_service.create_origin(coop.Ana.id, "Açude")
    receipt = _deliver(coop, coop.Ana, "10")
    view = _receiving_view(coop)
    dialog = _ProposalDialog(view, previous=coop.svcs.receiving_service.get(receipt.id))
    try:
        assert dialog.origin.currentText() == receipt.origin_description
        assert dialog.product.currentText() == f"{receipt.product_name} ({receipt.unit})"
        assert dialog.occurred.date().toPython() == receipt.occurred_on
    finally:
        dialog.deleteLater()
        view.deleteLater()


def test_old_own_stock_exit_without_unit_does_not_block_a_reversal(coop, db_session):
    from sqlalchemy import text

    receipt = _deliver(coop, coop.Ana, "10")
    db_session.execute(text(
        "INSERT INTO inventory_movements (id, product_id, movement_type, quantity, custody_regime, created_at, "
        "updated_at, version, device_id, sync_status) SELECT lower(hex(randomblob(16))), product_id, 'EXIT_LOSS', 1, "
        "'OWN', created_at, updated_at, 1, device_id, sync_status FROM inventory_movements LIMIT 1"
    ))
    db_session.commit()
    _reverse(coop, receipt)
    assert coop.svcs.receiving_service.get(receipt.id).status.value == "REVERSED"


def test_matching_origin_is_still_filled_in(coop):
    view, dialog = _prefilled(coop, "  ramal ANA ")
    try:
        assert dialog.origin.currentText() == "Ramal Ana" and dialog.origin_hint.isHidden()
    finally:
        dialog.deleteLater()
        view.deleteLater()


def test_harvest_without_origin_asks_when_there_is_more_than_one(coop):
    view, dialog = _prefilled(coop, None)
    try:
        assert dialog.origin.currentText() == "Ramal Ana"  # só existe uma: não há o que confundir
    finally:
        dialog.deleteLater()
        view.deleteLater()
    coop.svcs.receiving_service.create_origin(coop.Ana.id, "Açude")
    view, dialog = _prefilled(coop, None)
    try:
        assert dialog.origin.currentIndex() == -1 and not dialog.origin_hint.isHidden()
    finally:
        dialog.deleteLater()
        view.deleteLater()


def test_delivery_reversal_is_shown_as_an_exit(coop):
    from coopera.presentation.views.inventory_view import InventoryView

    receipt = _deliver(coop, coop.Ana, "50")
    _reverse(coop, receipt)
    view = InventoryView(coop.svcs.inventory_service, coop.svcs.product_service)
    try:
        view._populate_kardex(coop.svcs.inventory_service.list_movements())
        colors = {
            view.table_kardex.item(r, 2).text(): view.table_kardex.item(r, 3).foreground().color().name().upper()
            for r in range(view.table_kardex.rowCount())
        }
        assert colors == {"Estorno de Recebimento": "#DC2626", "Recebimento em Custódia": "#059669"}
    finally:
        view.deleteLater()
