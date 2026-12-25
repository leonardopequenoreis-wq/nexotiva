# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O laudo reprovado diz de qual entrega é (25/12/2026).

A tela não perguntava a entrega. O laudo reprovado ficava sem dono, e a trava da liberação e do preço, que procura
por entrega ou por cooperado, nunca o encontrava.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox, QWidget

from coopera.application.dtos import (
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import QualityVerdict, UserRole
from coopera.infrastructure.database.models import AuditLogModel
from coopera.presentation.views.quality_inspection_panel import (
    DeliveryCombo,
    QualityInspectionDialog,
    QualityInspectionPanel,
    RejectedDeliveryDialog,
)
from coopera.presentation.views.receiving_view import ReceivingView, _DecisionDialog
from tests.integration.test_quality_rejection_blocks_custody import (
    _authorize,
    _inspect,
    _receive,
    _setup,
)

REJECTED, APPROVED = QualityVerdict.REJECTED, QualityVerdict.APPROVED


def _reverse(svcs, receipt: str) -> None:
    svcs.receiving_service.reverse(receipt, str(uuid4()), svcs.receiving_service.get(receipt).version, "devolvido")


def _accept(svcs, receipt: str) -> None:
    row = svcs.receiving_service.get(receipt)
    svcs.receiving_service.confirm(ReceivingDecisionDTO(
        receipt_id=receipt, command_id=str(uuid4()), expected_version=row.version, accepted_quantity=row.net_quantity,
        reason=""))


def _price(svcs, member, product, quantity: int, **what):
    return svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
        command_id=str(uuid4()), member_id=member.id, product_id=product.id, fixation_date=date(2026, 12, 3),
        fixed_quantity=Decimal(quantity), unit="kg", unit_price=Decimal(10), **what))


def _propose(svcs, member, product, quantity: str, *, day: int = 1, previous: str | None = None) -> str:
    origin = svcs.receiving_service.create_origin(member.id, f"Origem {uuid4().hex[:6]}")
    receipt = str(uuid4())
    svcs.receiving_service.submit_proposal(ReceivingProposalDTO(
        command_id=str(uuid4()), receipt_id=receipt, member_id=member.id, origin_id=origin.id, product_id=product.id,
        unit="kg", occurred_on=date(2026, 12, day), measurement_mode="DIRECT", measured_quantity=Decimal(quantity),
        previous_receipt_id=previous))
    return receipt


def _panel(svcs) -> QualityInspectionPanel:
    panel = QualityInspectionPanel(svcs.quality_inspection_service, svcs.product_service, svcs.member_service)
    panel.refresh()
    return panel


@pytest.fixture(scope="module", autouse=True)
def qt():
    """As telas exigem o Qt iniciado: sem isso ele encerra o processo inteiro."""
    return QApplication.instance() or QApplication([])


@pytest.fixture
def warned(monkeypatch):
    texts: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *_a: texts.append(text))
    monkeypatch.setattr(QMessageBox, "information", lambda *_a: None)
    return texts


# ------------------------------------------------------------------ a tela
def test_the_rejected_report_typed_on_the_screen_blocks_release_and_price(db_session, warned):
    svcs, member, product = _setup()
    receipt = _receive(svcs, member, product)
    dialog = QualityInspectionDialog(svcs.quality_inspection_service, [product])
    assert [dialog.combo_d.itemText(n) for n in range(dialog.combo_d.count())] == [
        "— Selecione a entrega —", "Produto da cooperativa, sem entrega", "01/12/2026 · Produtora A06 · 50,0 kg"]
    dialog.combo_v.setCurrentIndex(dialog.combo_v.findData(REJECTED))
    dialog._on_save()
    assert "Informe a entrega reprovada" in warned[0]
    dialog.combo_d.setEditText("entrega que não existe")
    dialog._on_save()
    assert "não está na lista" in warned[1] and svcs.quality_inspection_service.list_inspections() == []
    dialog.combo_d.setCurrentIndex(2)
    dialog._on_save()
    assert len(warned) == 2 and dialog.result() == QDialog.DialogCode.Accepted

    with pytest.raises(ValidationError, match=r"reprovado \(entrega de 01/12/2026, 50,0 kg\): a liberação da custódia"):
        _authorize(svcs, member, product)
    with pytest.raises(ValidationError, match=r"reprovado .*a fixação de preço está bloqueada"):
        _price(svcs, member, product, 10, receiving_id=receipt)
    panel = _panel(svcs)
    assert panel.table.item(0, 2).text() == "Produtora A06 · 01/12/2026"
    assert panel.table.item(0, 7).text() == "Reprovado"
    panel.table.selectRow(0)
    assert not panel.btn_reject.isEnabled()


def test_a_report_that_does_not_reject_may_leave_the_delivery_out(db_session, warned):
    svcs, _member, product = _setup()
    dialog = QualityInspectionDialog(svcs.quality_inspection_service, [product])
    dialog.combo_v.setCurrentIndex(dialog.combo_v.findData(APPROVED))
    dialog._on_save()
    assert warned == [] and _panel(svcs).table.item(0, 2).text() == "—"


def test_rejecting_an_existing_report_asks_for_the_delivery(db_session, warned, monkeypatch):
    svcs, member, product = _setup()
    receipt = _receive(svcs, member, product)
    _inspect(svcs, product, APPROVED)
    answers = [None, 0, 2]
    seen = []

    def answer(dialog):
        assert isinstance(dialog, RejectedDeliveryDialog)
        seen.append(answers[0])
        if (index := answers.pop(0)) is None:
            return QDialog.DialogCode.Rejected
        dialog.combo_d.setCurrentIndex(index)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(RejectedDeliveryDialog, "exec", answer)
    panel = _panel(svcs)
    for verdict in (APPROVED, APPROVED, REJECTED):  # desistiu; não informou; informou
        panel.table.selectRow(0)
        panel._on_set_verdict(REJECTED)
        (report,) = svcs.quality_inspection_service.list_inspections()
        assert report.verdict == verdict.value
    assert report.receiving_id == receipt and seen == [None, 0, 2]
    assert len(warned) == 1 and "Informe a entrega reprovada" in warned[0]
    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, product)
    # Aprovar de novo não pergunta nada, e o produto fica livre.
    panel.table.selectRow(0)
    panel._on_set_verdict(APPROVED)
    assert answers == [] and _authorize(svcs, member, product)


def test_a_product_of_the_cooperative_is_rejected_without_blocking_anyone(db_session, warned, monkeypatch):
    """Decisão de 11/12/2026: o estoque próprio reprovado não bloqueia. A tela diz isso em vez de esconder."""
    svcs, member, product = _setup()
    receipt = _receive(svcs, member, product)
    dialog = QualityInspectionDialog(svcs.quality_inspection_service, [product])
    dialog.combo_v.setCurrentIndex(dialog.combo_v.findData(REJECTED))
    dialog.combo_d.setCurrentIndex(1)
    dialog._on_save()
    assert warned == [] and _authorize(svcs, member, product)
    log = db_session.query(AuditLogModel).filter_by(entity_name="QualityInspection").one()
    assert '"own_stock": true' in log.details_json
    # Também serve para o laudo reprovado antes desta regra: dá para dizer depois de qual entrega ele é.
    panel = _panel(svcs)
    assert panel.table.item(0, 2).text() == "Sem entrega: não bloqueia"
    panel.table.selectRow(0)
    assert panel.btn_reject.isEnabled()
    monkeypatch.setattr(RejectedDeliveryDialog, "exec", lambda d: d.combo_d.setCurrentIndex(2) or d.DialogCode.Accepted)
    panel._on_set_verdict(REJECTED)
    assert svcs.quality_inspection_service.list_inspections()[0].receiving_id == receipt
    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, product)


def test_the_list_follows_the_product_and_tells_equal_deliveries_apart(db_session):
    svcs, member, product = _setup()
    honey = svcs.product_service.create_product(ProductCreateDTO(name="Mel", default_unit="kg"))
    twins = {_receive(svcs, member, product), _receive(svcs, member, product)}
    namesake = svcs.member_service.create_member(MemberCreateDTO(name="Produtora A06", community="Rio"))
    _receive(svcs, namesake, product, "7.000", day=2)
    _propose(svcs, member, product, "3", day=3)
    _reverse(svcs, _receive(svcs, member, product, "9.000"))
    dialog = QualityInspectionDialog(svcs.quality_inspection_service, [product, honey])
    texts = [dialog.combo_d.itemText(n) for n in range(2, dialog.combo_d.count())]
    # 25/12/2026: a homônima sem comunidade nem código também se distingue, pelo começo do identificador.
    first = f"Produtora A06 · {member.id[:8]}"
    assert texts[:2] == [f"03/12/2026 · {first} · 3,0 kg · a conferir", "02/12/2026 · Produtora A06 (Rio) · 7,0 kg"]
    assert set(texts[2:]) == {f"01/12/2026 · {first} · 50,0 kg · nº {one[:8].upper()}" for one in twins}
    dialog.combo_d.setCurrentIndex(3)
    dialog.combo_p.setCurrentIndex(1)
    assert dialog.combo_d.count() == 2 and dialog.combo_d.choice() == (None, False)  # a de antes não fica escolhida


# ------------------------------------------------------------------ a regra
def test_the_service_refuses_a_rejection_that_blocks_nothing(db_session):
    svcs, member, product = _setup()
    receipt, other = _receive(svcs, member, product), _receive(svcs, member, product, day=2)
    quality = svcs.quality_inspection_service
    with pytest.raises(ValidationError, match="Informe a entrega reprovada"):
        _inspect(svcs, product, REJECTED)
    loose = _inspect(svcs, product, APPROVED)
    with pytest.raises(ValidationError, match="Informe a entrega reprovada"):
        quality.update_verdict(loose.id, REJECTED)
    with pytest.raises(ValidationError, match="não dos dois"):
        quality.update_verdict(loose.id, REJECTED, receiving_id=receipt, own_stock=True)
    assert quality.list_inspections()[0].receiving_id is None  # a recusa não deixou nada gravado
    linked = quality.update_verdict(loose.id, REJECTED, receiving_id=receipt)
    assert linked.receiving_id == receipt and linked.delivered_on == date(2026, 12, 1)
    with pytest.raises(ValidationError, match="já é de outra entrega"):
        quality.update_verdict(loose.id, REJECTED, receiving_id=other)
    _reverse(svcs, other)
    with pytest.raises(ValidationError, match="recusada ou estornada"):
        _inspect(svcs, product, REJECTED, receiving_id=other)


def test_what_went_back_to_the_member_stops_blocking_the_rest(db_session):
    """O lote ruim é devolvido (entrega estornada), e o bom do mesmo cooperado pode ser vendido."""
    svcs, member, product = _setup()
    bad = _receive(svcs, member, product, "30.000")
    _receive(svcs, member, product, "50.000", day=2)
    _inspect(svcs, product, REJECTED, receiving_id=bad)
    with pytest.raises(ValidationError, match="Se o produto voltou para o cooperado, estorne a entrega"):
        _authorize(svcs, member, product)
    _reverse(svcs, bad)
    assert _authorize(svcs, member, product, "50.000")


def test_correcting_the_delivery_does_not_escape_the_report(db_session):
    """Corrigir o peso troca a entrega por outra: o laudo vale para a que ficou."""
    svcs, member, product = _setup()
    first = _receive(svcs, member, product, "30.000")
    _inspect(svcs, product, REJECTED, receiving_id=first)
    _reverse(svcs, first)
    second = _propose(svcs, member, product, "31", previous=first)
    _accept(svcs, second)
    for receiving_id in (None, second):
        with pytest.raises(ValidationError, match=r"entrega de 01/12/2026, 31,0 kg"):
            _authorize(svcs, member, product, receiving_id=receiving_id)
    _inspect(svcs, product, APPROVED, receiving_id=second, day=3)  # o laudo mais novo da entrega corrigida decide
    _receive(svcs, member, product, "50.000", day=2)
    assert _authorize(svcs, member, product)


def test_changing_the_product_in_the_correction_does_not_escape_the_report(db_session):
    """O produto tinha sido digitado errado: a mercadoria reprovada é a mesma."""
    svcs, member, product = _setup()
    acai = svcs.product_service.create_product(ProductCreateDTO(name="Açaí", default_unit="kg"))
    first = _receive(svcs, member, product)
    _inspect(svcs, product, REJECTED, receiving_id=first)
    _reverse(svcs, first)
    _accept(svcs, _propose(svcs, member, acai, "50", previous=first))
    _receive(svcs, member, product, "20.000", day=2)
    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, acai)
    assert _authorize(svcs, member, product)  # o Cacau que ficou não tem nada com isso


def test_a_rejected_delivery_not_yet_checked_does_not_stop_the_others(db_session):
    """O que está a conferir ainda não entrou na custódia: não há como sair dela."""
    svcs, member, product = _setup()
    _receive(svcs, member, product)
    waiting = _propose(svcs, member, product, "5", day=2)
    _inspect(svcs, product, REJECTED, receiving_id=waiting)
    assert _authorize(svcs, member, product)
    _accept(svcs, waiting)
    with pytest.raises(ValidationError, match="entrega de 02/12/2026, 5,0 kg"):
        _authorize(svcs, member, product)


# ------------------------------------------------------------------ o que a reprovação não alcança
def test_rejecting_an_older_report_tells_that_the_newer_one_rules(db_session, monkeypatch):
    svcs, member, product = _setup()
    receipt = _receive(svcs, member, product)
    old = _inspect(svcs, product, APPROVED, receiving_id=receipt, day=2)
    new = _inspect(svcs, product, APPROVED, receiving_id=receipt, day=4)
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text, *_a: told.append(text))
    panel = _panel(svcs)
    for report, says in ((old, True), (new, False)):
        told.clear()
        panel.table.selectRow(next(n for n, it in enumerate(panel._items) if it.id == report.id))
        panel._on_set_verdict(REJECTED)
        assert [("não bloqueia nada" in t and "de 04/12/2026, com o veredito Aprovado" in t) for t in told] == [True] * says
    with pytest.raises(ValidationError, match="reprovado"):
        _authorize(svcs, member, product)


def test_the_rejection_tells_what_was_already_released_and_priced(db_session):
    svcs, member, product = _setup()
    receipt = _receive(svcs, member, product)
    quality = svcs.quality_inspection_service
    first = _inspect(svcs, product, REJECTED, receiving_id=receipt)
    assert quality.what_the_rejection_leaves(first.id) == []
    quality.update_verdict(first.id, APPROVED)
    assert quality.what_the_rejection_leaves(first.id) == []
    _authorize(svcs, member, product, "10.000")
    _price(svcs, member, product, 30, receiving_id=receipt)
    quality.update_verdict(first.id, REJECTED)
    (said,) = quality.what_the_rejection_leaves(first.id)
    assert "já tem 10,0 kg liberados para venda e 30,0 kg com preço fixado" in said and "cancele o título" in said
    loose = _inspect(svcs, product, APPROVED)
    quality.update_verdict(loose.id, REJECTED, own_stock=True)
    assert quality.what_the_rejection_leaves(loose.id) == []


@pytest.mark.parametrize("verdict", [REJECTED, APPROVED])
def test_reversing_a_rejected_delivery_explains_how_to_keep_the_report(db_session, verdict):
    svcs, member, product = _setup()
    receipt = _receive(svcs, member, product)
    _inspect(svcs, product, verdict, receiving_id=receipt)
    view = QWidget()
    view.quality_inspection_service = svcs.quality_inspection_service
    view.member_labels = lambda _records=(): {}
    dialogs = [_DecisionDialog(view, svcs.receiving_service.get(receipt), reverse=reverse) for reverse in (True, False)]
    said = [any("depois use Corrigir" in " ".join(x.text().split()) for x in d.findChildren(QLabel)) for d in dialogs]
    assert said == [verdict == REJECTED, False]


@pytest.mark.parametrize("failure", [ValidationError("sem permissão"), RuntimeError("disco")])
def test_a_failed_read_warns_instead_of_breaking_the_screen(db_session, warned, monkeypatch, failure):
    svcs, member, product = _setup()
    honey = svcs.product_service.create_product(ProductCreateDTO(name="Mel", default_unit="kg"))
    receipt = _receive(svcs, member, product)
    quality = svcs.quality_inspection_service
    dialog = QualityInspectionDialog(quality, [product, honey])
    dialog.combo_d.setCurrentIndex(2)
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text, *_a: told.append(text))

    def fails(*_a, **_k):
        raise failure

    for name in ("list_deliveries", "is_rejected", "what_the_rejection_leaves"):
        monkeypatch.setattr(quality, name, fails)
    dialog.combo_p.setCurrentIndex(1)  # troca de produto: a entrega do anterior sai da lista
    assert dialog.combo_d.count() == 2 and len(warned) == 1
    panel = _panel(svcs)
    panel._on_new()
    assert len(warned) == 2
    view = ReceivingView(svcs.receiving_service, svcs.member_service, svcs.product_service,
                         quality_inspection_service=quality)
    monkeypatch.setattr(view, "_selected", lambda: svcs.receiving_service.get(receipt))
    view._reverse()
    assert len(warned) == 3 and svcs.receiving_service.get(receipt).status == "ACCEPTED"
    # O laudo já gravado não pode parecer recusado.
    report = _inspect(svcs, product, APPROVED, receiving_id=receipt)
    panel.refresh()
    panel.table.selectRow(0)
    panel._on_set_verdict(REJECTED)
    assert len(warned) == 3 and "O laudo foi gravado, mas" in told[0]
    assert [r.verdict for r in quality.list_inspections()] == ["REJECTED"] and report.id


def test_who_only_collects_sees_the_own_deliveries(db_session):
    """O Técnico vê as entregas que registrou, como na aba Entregas."""
    svcs, member, product = _setup()
    receipt = _receive(svcs, member, product)
    _inspect(svcs, product, REJECTED, receiving_id=receipt)
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username="tecnico", full_name="Técnico", role=UserRole.TECNICO))
    quality = svcs.quality_inspection_service
    assert quality.list_deliveries(product.id) == []
    assert _panel(svcs).table.item(0, 2).text() == "De outro coletor"
    with pytest.raises(ValidationError, match="Você só vê as entregas que registrou"):
        _inspect(svcs, product, REJECTED)
    own = _propose(svcs, member, product, "5", day=2)
    assert [d.id for d in quality.list_deliveries(product.id)] == [own]
    combo = DeliveryCombo()
    combo.load(quality.list_deliveries(product.id))
    combo.setCurrentIndex(2)
    assert combo.choice() == (own, False)
