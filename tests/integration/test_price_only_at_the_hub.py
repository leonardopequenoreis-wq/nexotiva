# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O preço é fixado só na Sede quando há mais de uma estação (decisão de 25/12/2026).

O preço fixado não é sincronizado: a Sede e um posto podiam fixar, e pagar, a mesma mercadoria. O posto deixa de
fixar, e a Sede passa a fixar também o preço do que outra estação liberou.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
)
from sqlalchemy import func, select, update

from coopera.application import price_fixation_service
from coopera.application.books_check_service import BooksCheckService
from coopera.application.dtos import (
    BuyerCreateDTO,
    PriceFixationCreateDTO,
    QualityInspectionCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.fixation_rules import PriceLimit
from coopera.application.sync.readable_report import describe_payload
from coopera.domain.exceptions import EntityNotFoundError, SyncCausalError, ValidationError
from coopera.domain.stock_notes import (
    release_document_and_owner,
    release_note,
    release_owner_id,
    without_owner_id,
)
from coopera.domain.value_objects import BuyerType, QualityVerdict, SyncPairingStatus
from coopera.infrastructure.database.models import (
    FinancialTitleModel,
    MemberModel,
    PriceFixationModel,
    SyncPairingModel,
)
from coopera.presentation.views import sync_view
from coopera.presentation.views.custody_authorizations_panel import CustodyAuthorizationsPanel
from coopera.presentation.views.quality_inspection_panel import QualityInspectionDialog
from tests.integration.test_blind_exam_stage1_r9 import (  # noqa: F401 (fixtures)
    TODAY,
    _at,
    _received,
    _release,
    custody,
    only_the_name,
)
from tests.integration.test_stage4_sync_r7 import net  # noqa: F401 (fixture)

__all__ = ["custody", "net"]


def _fix(svcs, member: str, product: str, release: str, quantity: int, **more):
    return svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(**{
        "command_id": str(uuid4()), "member_id": member, "product_id": product, "custody_authorization_id": release,
        "fixation_date": TODAY, "fixed_quantity": Decimal(quantity), "unit": "kg", "unit_price": Decimal(10), **more,
    }))


def _prices_and_titles(station) -> tuple[int, int]:
    station.session.expire_all()
    return tuple(station.session.scalar(select(func.count()).select_from(model)) for model in (
        PriceFixationModel, FinancialTitleModel))


def _books(station) -> tuple[str, ...]:
    with _at(station):
        return next(i for i in BooksCheckService().run().items if i.name == "Preços fixados e valores a pagar").problems


def _panel(svcs) -> CustodyAuthorizationsPanel:
    panel = CustodyAuthorizationsPanel(
        svcs.custody_authorization_service, svcs.member_service, svcs.product_service,
        price_fixation_service=svcs.price_fixation_service)
    panel.refresh()
    return panel


def _row(panel, state: str) -> int:
    return next(r for r in range(panel.table.rowCount()) if panel.table.item(r, 7).text() == state)


@pytest.fixture
def released_at_the_post(custody):  # noqa: F811
    """O posto liberou os 100 kg de João, e a Sede já recebeu a movimentação."""
    hub, post, product, joao, *_ = custody
    with _at(post) as svcs:
        release = _release(svcs, joao, product, 100)
    post.send(hub)
    return hub, post, product, joao, release


# ------------------------------------------------------------------ o posto não fixa
def test_a_post_does_not_fix_a_price(released_at_the_post):
    hub, post, product, joao, release = released_at_the_post
    with _at(post) as svcs:
        name = svcs.price_fixation_service.fixed_only_at()
        with pytest.raises(ValidationError, match=f"O preço é fixado em «{name}», a estação principal"):
            _fix(svcs, joao, product, release, 100)
        # O posto não vê os preços da Sede: dizer "sem preço fixado" seria afirmar o que ele não sabe.
        lines = svcs.member_account_service.open_matters(joao).lines
        assert any(f"o preço é fixado em «{name}»; confira lá" in line for line in lines)
        assert not any("sem preço fixado" in line for line in lines)
    assert _prices_and_titles(post) == (0, 0)
    with _at(hub) as svcs:
        assert svcs.price_fixation_service.fixed_only_at() is None


@pytest.mark.parametrize("status", [SyncPairingStatus.RECOVERY_REQUIRED, SyncPairingStatus.SUPERSEDED])
def test_a_post_whose_link_stopped_is_still_a_post(released_at_the_post, status):
    """Sem a chave do canal, ou depois de um recomeço feito nele, a Sede continua trabalhando."""
    _hub, post, product, joao, release = released_at_the_post
    post.session.execute(update(SyncPairingModel).values(status=status.value))
    post.session.commit()
    with _at(post) as svcs, pytest.raises(ValidationError, match="a estação principal"):
        _fix(svcs, joao, product, release, 100)
    if status == SyncPairingStatus.RECOVERY_REQUIRED:
        with post.here(), pytest.raises(SyncCausalError, match="sincroniza com «"):
            post.sync.check_join_preparation(spoke_device_id="estacao-terceira-0001")


def test_a_price_the_post_already_had_is_kept_and_reported(released_at_the_post, monkeypatch):
    _hub, post, product, joao, release = released_at_the_post
    command = str(uuid4())
    with _at(post) as svcs, monkeypatch.context() as patch:
        patch.setattr(price_fixation_service, "principal_station_name", lambda _s: None)  # versão anterior
        before = _fix(svcs, joao, product, release, 100, command_id=command)
    with _at(post) as svcs:
        assert _fix(svcs, joao, product, release, 100, command_id=command).id == before.id  # repetir não é fixar
        name = svcs.price_fixation_service.fixed_only_at()
        # A conta do posto está certa: é um aviso na tela, e não um erro que nunca sairia de Conferir Números.
        assert _panel(svcs).status_bar.text().endswith(
            f"«{name}», a estação principal. 1 preço fixado aqui não aparece lá: avise antes que seja fixado de novo.")
        assert _books(post) == ()
        svcs.title_service.cancel_title(before.payable_title_id, reason="vai ser fixado na Sede")
        assert _panel(svcs).status_bar.text().endswith("a estação principal.")


def test_the_post_that_lost_the_hub_fixes_again(released_at_the_post):
    hub, post, product, joao, release = released_at_the_post
    with post.here():
        post.sync.revoke_peer(peer_id=hub.id, reason="computador perdido")
    with _at(post) as svcs:
        assert svcs.price_fixation_service.fixed_only_at() is None
        assert _fix(svcs, joao, product, release, 100).gross_amount == 1000


# ------------------------------------------------------------------ a Sede fixa o que o posto liberou
def test_the_hub_fixes_the_price_of_what_the_post_released(released_at_the_post):
    hub, _post, product, joao, release = released_at_the_post
    with _at(hub) as svcs:
        (seen,) = svcs.custody_authorization_service.list_releases_elsewhere()
        assert (seen.id, seen.quantity, seen.unit, seen.authorization_date) == (release, 100, "kg", TODAY)
        assert (seen.document_reference, seen.owner_name, seen.member_ids) == ("Termo — teste", "João", (joao,))
        with pytest.raises(ValidationError, match="não pertence ao cooperado"):
            _fix(svcs, hub.shared, product, release, 10)
        with pytest.raises(ValidationError, match="anterior à data da liberação"):
            _fix(svcs, joao, product, release, 10, fixation_date=TODAY - timedelta(days=1))
        with pytest.raises(ValidationError, match="excede o saldo disponível"):
            _fix(svcs, joao, product, release, 101)
        _fix(svcs, joao, product, release, 60)
        _fix(svcs, joao, product, release, 40, unit_price=Decimal("12.50"))
        with pytest.raises(ValidationError, match=r"excede o saldo disponível da autorização \(0,0 kg\)"):
            _fix(svcs, joao, product, release, 1)
        titles = svcs.title_service.list_titles()
        assert sorted(t.original_amount for t in titles) == [500, 600]
        assert not any("sem preço" in line for line in svcs.member_account_service.open_matters(joao).lines)
        assert not any(item.problems for item in BooksCheckService().run().items)


def test_the_post_undoes_a_release_the_hub_already_priced(released_at_the_post):
    hub, post, product, joao, release = released_at_the_post
    with _at(hub) as svcs:
        price = _fix(svcs, joao, product, release, 100)
    assert _books(hub) == ()
    with _at(post) as svcs:
        svcs.custody_authorization_service.revoke_authorization(release, reason="liberei por engano")
    post.send(hub)
    problems = _books(hub)
    assert len(problems) == 1 and "João: 100,0 kg de Cacau com preço, mas só 0,0 kg liberados" in problems[0]
    with _at(hub) as svcs:
        assert svcs.custody_authorization_service.list_releases_elsewhere() == []
        with pytest.raises(EntityNotFoundError, match="pode ter sido revogada lá"):
            _fix(svcs, joao, product, release, 1)
        # O produto já tem preço: liberar de novo não abre um segundo pagamento.
        again = _release(svcs, joao, product, 100)
        with pytest.raises(ValidationError, match="100,0 kg já têm preço"):
            _fix(svcs, joao, product, again, 1)
        assert _books(hub) == ()  # e o preço que já existia volta a ter produto liberado
        svcs.title_service.cancel_title(price.payable_title_id, reason="a liberação foi desfeita")
        _fix(svcs, joao, product, again, 100)
    assert _books(hub) == ()


def test_releasing_again_at_the_post_does_not_pay_twice(released_at_the_post):
    """João tem 200 kg entregues e 100 liberados. Revogar e liberar de novo não abre outros R$ 1.000,00."""
    hub, post, product, joao, release = released_at_the_post
    with _at(post) as svcs:
        _received(svcs, joao, product, 100)
    post.send(hub)
    with _at(hub) as svcs:
        _fix(svcs, joao, product, release, 100)
    with _at(post) as svcs:
        svcs.custody_authorization_service.revoke_authorization(release, reason="documento errado")
        again = _release(svcs, joao, product, 100)
    post.send(hub)
    assert _books(hub) == ()  # o preço vale para a liberação refeita
    with _at(hub) as svcs, pytest.raises(ValidationError, match="100,0 kg de Cacau liberados, e 100,0 kg já têm preço"):
        _fix(svcs, joao, product, again, 1)
    with _at(hub) as svcs:  # 25/12/2026: a lista não oferece a liberação refeita como se faltasse preço
        balance = svcs.price_fixation_service.list_price_balances()[again]
        assert (balance.released, balance.fixed, balance.remaining) == (100, 0, 0)
        panel = _panel(svcs)
        panel.table.selectRow(_row(panel, "Outra estação"))
        assert not panel.btn_fix_price.isEnabled() and "por outra liberação" in panel.btn_fix_price.toolTip()
    with _at(post) as svcs:
        more = _release(svcs, joao, product, 100)
    post.send(hub)
    with _at(hub) as svcs:
        _fix(svcs, joao, product, more, 100)  # o que foi liberado a mais ainda não tinha preço
        assert sum(t.original_amount for t in svcs.title_service.list_titles()) == 2000
    assert _books(hub) == ()


def test_two_prices_for_two_releases_here_and_there(released_at_the_post):
    """A conta por cooperado soma as liberações das duas estações e não atrapalha quem libera na Sede."""
    hub, _post, product, joao, release = released_at_the_post
    with _at(hub) as svcs:
        _received(svcs, joao, product, 50)
        here = _release(svcs, joao, product, 50)
        _fix(svcs, joao, product, here, 50)
        _fix(svcs, joao, product, release, 100)
        with pytest.raises(ValidationError, match="excede o saldo disponível"):
            _fix(svcs, joao, product, here, 1)
    assert _books(hub) == ()


def test_a_price_of_another_station_is_not_the_origin_of_a_sale_here(released_at_the_post):
    hub, _post, product, joao, release = released_at_the_post
    with _at(hub) as svcs:
        price = _fix(svcs, joao, product, release, 100)
        buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Feira", buyer_type=BuyerType.FEIRANTE)).id
        sale = svcs.sale_service.create_sale(SaleCreateDTO(buyer_id=buyer, sale_date=TODAY, items=[
            SaleItemCreateDTO(product_id=product, quantity=Decimal(10), unit="kg", unit_price=Decimal(20)),
        ]), defer_stock_exit=True)
        with pytest.raises(ValidationError, match="só pode ser informada na estação que liberou"):
            svcs.automatic_contribution_service.register_sale_item_origin(
                command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=joao, quantity=Decimal(10),
                price_fixation_id=price.id)


def test_the_id_separates_members_with_the_same_name(released_at_the_post):
    """O id do cooperado é o mesmo em todas as estações: a Sede não pergunta de quem é o produto."""
    hub, _post, product, joao, release = released_at_the_post
    other = hub.member("João", "Outra vila")
    with _at(hub) as svcs:
        (seen,) = svcs.custody_authorization_service.list_releases_elsewhere()
        assert (seen.member_ids, seen.owner_name, seen.document_reference) == ((joao,), "João", "Termo — teste")
        with pytest.raises(ValidationError, match="não pertence ao cooperado"):
            _fix(svcs, other, product, release, 10)
        hub.session.execute(update(MemberModel).where(MemberModel.id == joao).values(name="João do Rio"))
        hub.session.commit()
        assert _fix(svcs, joao, product, release, 100).gross_amount == 1000
        # O id só serve ao programa: a pessoa lê o nome.
        (line,) = [m for m in svcs.inventory_service.list_movements() if m.reference_id == release
                   and m.custody_regime == "CUSTODY"]
        plain = "Liberação comercial de custódia (Termo — teste) — João"
        assert joao in line.notes and line.notes_text == plain
        assert describe_payload({"notes": line.notes})[1] == f"Observações: {plain}"
        assert joao not in (shown := sync_view._format_conflict_side_ptbr(
            json.dumps({"notes": line.notes}), json.dumps({"notes": "outra"}), side="local")) and plain in shown
    assert _books(hub) == ()


@pytest.mark.usefixtures("only_the_name")
def test_a_name_two_members_have_is_confirmed_by_a_person(released_at_the_post):
    hub, _post, product, joao, release = released_at_the_post
    other = hub.member("João", "Outra vila")
    with _at(hub) as svcs:
        (seen,) = svcs.custody_authorization_service.list_releases_elsewhere()
        assert set(seen.member_ids) == {joao, other}
        with pytest.raises(ValidationError, match="não pertence ao cooperado"):
            _fix(svcs, hub.shared, product, release, 10)
        with pytest.raises(ValidationError, match="João entregou 0,0 kg"):
            _fix(svcs, other, product, release, 10)
        # A janela não pode dizer que o produto "já tem preço": quem foi escolhido é que não entregou nada.
        wrong = svcs.price_fixation_service.get_price_balance(release, other)
        assert (wrong.remaining, wrong.limit) == (0, PriceLimit.NOT_DELIVERED)
        assert svcs.price_fixation_service.get_price_balance(release, joao).limit is None
        price = _fix(svcs, joao, product, release, 60)
        # A resposta vale para a liberação inteira: ela sai da custódia dele e não pode ser dividida com o outro.
        assert svcs.custody_authorization_service.list_releases_elsewhere()[0].member_ids == (joao,)
        assert not any("em custódia" in line for line in svcs.member_account_service.open_matters(joao).lines)
        with pytest.raises(ValidationError, match="não pertence ao cooperado"):
            _fix(svcs, other, product, release, 10)
        # A escolha errada se desfaz cancelando o título.
        svcs.title_service.cancel_title(price.payable_title_id, reason="era do outro João")
        assert set(svcs.custody_authorization_service.list_releases_elsewhere()[0].member_ids) == {joao, other}


@pytest.mark.usefixtures("only_the_name")
def test_a_release_made_again_for_a_repeated_name_is_not_reported_as_an_error(released_at_the_post):
    hub, post, product, joao, release = released_at_the_post
    hub.member("João", "Outra vila")
    with _at(post) as svcs:
        _received(svcs, joao, product, 50)
    post.send(hub)
    with _at(hub) as svcs:
        _fix(svcs, joao, product, release, 100)
        here = _release(svcs, joao, product, 50)
    with _at(post) as svcs:
        svcs.custody_authorization_service.revoke_authorization(release, reason="documento errado")
        again = _release(svcs, joao, product, 100)
    post.send(hub)
    assert _books(hub) == ()  # a liberação refeita pode ser dele: não é um erro
    with _at(hub) as svcs:
        with pytest.raises(ValidationError, match="Se essa liberação é dele, fixe o preço por ela"):
            _fix(svcs, joao, product, here, 50)
        _fix(svcs, joao, product, again, 50)  # o caminho que a mensagem indica
        with pytest.raises(ValidationError, match="150,0 kg já têm preço"):
            _fix(svcs, joao, product, here, 1)
        assert sum(t.original_amount for t in svcs.title_service.list_titles()) == 1500
    assert _books(hub) == ()


def test_a_rejected_lot_blocks_the_price_of_a_release_made_elsewhere(released_at_the_post):
    hub, _post, product, joao, release = released_at_the_post
    with _at(hub) as svcs:
        svcs.quality_inspection_service.record_inspection(QualityInspectionCreateDTO(
            product_id=product, member_id=joao, inspection_date=TODAY, verdict=QualityVerdict.REJECTED))
        with pytest.raises(ValidationError, match="laudo de qualidade reprovado"):
            _fix(svcs, joao, product, release, 10)


# ------------------------------------------------------------------ a tela
def test_the_screen_of_the_post_sends_to_the_hub(released_at_the_post, monkeypatch):
    _hub, post, *_ = released_at_the_post
    asked = []
    monkeypatch.setattr(QInputDialog, "getText", lambda _p, _t, label, **_k: asked.append(label) or ("", False))
    with _at(post) as svcs:
        name = svcs.price_fixation_service.fixed_only_at()
        panel = _panel(svcs)
        assert panel.table.rowCount() == 1  # o que a Sede liberou não abre nenhuma ação aqui
        panel.table.selectRow(0)
        assert not panel.btn_fix_price.isEnabled() and f"«{name}»" in panel.btn_fix_price.toolTip()
        assert panel.btn_revoke.isEnabled()
        assert panel.status_bar.text() == (
            f"1 autorização registrada. O preço é fixado em «{name}», a estação principal.")
        panel.revoke_selected()
    assert f"não vê os preços fixados em «{name}»" in " ".join(asked[0].split())


@pytest.mark.parametrize("old", [False, True])
def test_the_screen_of_the_hub_fixes_the_price(request, monkeypatch, old):
    """Dois cooperados chamados João. Só a liberação antiga, sem o id, faz a tela perguntar qual deles."""
    if old:
        request.getfixturevalue("only_the_name")
    hub, _post, _product, joao, release = request.getfixturevalue("released_at_the_post")
    hub.member("João", "Outra vila")
    warned, told, asked, answers = [], [], [], [QMessageBox.StandardButton.No]
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, *_a: warned.append(title))
    monkeypatch.setattr(QMessageBox, "question", lambda _p, _t, text, *_a: asked.append(text) or answers[-1])
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, *_a: told.append(title))

    def fill(dialog):
        fields = {f.accessibleName(): f for f in dialog.findChildren(QLineEdit)}
        fields["Preço unitário fixado"].setText("10,00")
        ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
        choices = dialog.findChildren(QComboBox)
        assert len(choices) == old
        said = " ".join(" ".join(x.text() for x in dialog.findChildren(QLabel)).split())
        assert "não foi reprovado e ainda não tem preço" in said
        assert ("João (Vila)" in said) != old  # a tela diz quem vai receber
        if old:
            assert {choices[0].itemText(n) for n in range(3)} == {
                "Escolha o cooperado", "João (Vila)", "João (Outra vila)"}
            assert any("não identifica um só" in " ".join(x.text().split()) for x in dialog.findChildren(QLabel))
            ok.click()
            assert warned == ["Escolha o cooperado"]
            choices[0].setCurrentIndex(choices[0].findData(joao))
            ok.click()
            assert "«João (Vila)»" in asked[0] and dialog.result() == 0  # respondeu "Não": nada foi gravado
            answers.append(QMessageBox.StandardButton.Yes)
        ok.click()
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", fill)
    with _at(hub) as svcs:
        panel = _panel(svcs)
        assert panel.table.rowCount() == 2
        assert panel.status_bar.text() == "2 autorizações registradas. 1 foi feita em outra estação."
        row = _row(panel, "Outra estação")
        assert panel.table.item(row, 6).text() == "Termo — teste"
        assert panel.table.item(row, 1).text() == ("João (a confirmar)" if old else "João (Vila)")
        panel.table.selectRow(row)
        assert not panel.btn_revoke.isEnabled() and "outra estação" in panel.btn_revoke.toolTip()
        assert panel.btn_fix_price.isEnabled()
        panel._fix_price_selected()
        (price,) = svcs.price_fixation_service.list_fixations()
        assert (price.custody_authorization_id, price.member_id, price.gross_amount) == (release, joao, 1000)
    assert told == ["Preço Fixado"] and len(asked) == 2 * old


@pytest.mark.usefixtures("only_the_name")
def test_two_equal_records_are_not_chosen_blindly(released_at_the_post, monkeypatch):
    hub, *_ = released_at_the_post
    hub.member("João", "Vila")
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, *_a: warned.append(title))
    monkeypatch.setattr(QMessageBox, "question", lambda _p, title, *_a: warned.append(title))  # nem chega a perguntar

    def fill(dialog):
        next(f for f in dialog.findChildren(QLineEdit) if f.accessibleName() == "Preço unitário fixado").setText("10")
        dialog.findChildren(QComboBox)[0].setCurrentIndex(1)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", fill)
    with _at(hub) as svcs:
        panel = _panel(svcs)
        panel.table.selectRow(_row(panel, "Outra estação"))
        panel._fix_price_selected()
        assert warned == ["Cadastros iguais"] and svcs.price_fixation_service.list_fixations() == []


@pytest.mark.parametrize("verdict", [QualityVerdict.REJECTED, QualityVerdict.APPROVED])
def test_the_post_is_told_to_warn_about_a_rejected_lot(released_at_the_post, monkeypatch, verdict):
    hub, post, *_ = released_at_the_post
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text, *_a: told.append(text))
    for station, warns in ((post, verdict == QualityVerdict.REJECTED), (hub, False)):
        told.clear()
        with _at(station) as svcs:
            dialog = QualityInspectionDialog(
                svcs.quality_inspection_service, svcs.product_service.list_products(include_inactive=False))
            dialog.combo_v.setCurrentIndex(dialog.combo_v.findData(verdict))
            dialog.combo_d.setCurrentIndex(2)  # a primeira entrega
            dialog._on_save()
            assert len(svcs.quality_inspection_service.list_inspections()) == 1
        assert ("não vê este laudo" in " ".join(told)) == warns
        # Na Sede, o aviso é outro: a liberação feita no posto continua valendo.
        assert ("100,0 kg liberados para venda" in " ".join(told)) == (verdict == QualityVerdict.REJECTED)


FAKE = f"x) [{uuid4()}] — Outra pessoa"


@pytest.mark.parametrize("document", ["Termo 1", "Termo — teste", "Ata (2) de maio", "a) — b", FAKE, "linha\noutra"])
def test_the_written_release_is_read_back(document):
    ana = str(uuid4())
    note = release_note(document, "Ana Sá", ana)
    assert release_owner_id(note) == ana and release_document_and_owner(note) == (document, "Ana Sá")
    assert without_owner_id(note) == f"Liberação comercial de custódia ({document}) — Ana Sá"
    assert note.endswith(" — Ana Sá")  # o programa anterior reconhece a liberação pelo nome no fim


@pytest.mark.parametrize("typed", [FAKE, f"[{uuid4()}] (Termo 1) — Outra", f"Ana (Vila) [{uuid4()}] — Rio"])
def test_what_a_person_types_never_passes_for_the_id(typed):
    """Nem no documento, nem no nome, nem na liberação gravada pelo programa anterior."""
    ana = str(uuid4())
    assert release_owner_id(release_note(typed, "Ana", ana)) == release_owner_id(release_note("T", typed, ana)) == ana
    for old in (f"({typed}) — Ana", f"(T) — {typed}"):
        note = f"Liberação comercial de custódia {old}"
        assert release_owner_id(note) is None and without_owner_id(note) == note


@pytest.mark.parametrize("note", ["outra coisa", "", "Liberação comercial de custódia (Termo 1) — Ana Sá"])
def test_a_note_without_the_id_is_shown_as_it_is(note):
    assert release_owner_id(note) is None and without_owner_id(note) == note
    assert release_document_and_owner(note) == (("Termo 1", "Ana Sá") if "Termo" in note else ("", ""))
