# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 222 — achados do teste de usabilidade de 20/12/2026 (U1, U4, U6, U7 e U12).

Cada mensagem passa a dizer onde resolver o problema, e não só o que falhou.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QSizePolicy

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import BuyerType

ROOT = Path(__file__).resolve().parents[2]


def _sale(svcs, product, buyer, qty: str) -> SaleCreateDTO:
    return SaleCreateDTO(
        buyer_id=buyer.id,
        sale_date=date(2026, 12, 20),
        items=[
            SaleItemCreateDTO(product_id=product.id, quantity=Decimal(qty), unit="kg", unit_price=Decimal("12.00"))
        ],
    )


def _basic(svcs):
    member = svcs.member_service.create_member(MemberCreateDTO(name="Raimundo Teste", community="Santa Maria"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Castanha Teste", default_unit="kg", category="Agroflorestal")
    )
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Mercado Teste", buyer_type=BuyerType.MERCADO))
    return member, product, buyer


# --- U1: mensagem de estoque insuficiente diz onde resolver -------------------------------------


def test_sale_without_any_stock_explains_the_path_through_receiving(db_session):
    svcs = build_application_services()
    _member, product, buyer = _basic(svcs)
    with pytest.raises(ValidationError) as exc:
        svcs.sale_service.create_sale(_sale(svcs, product, buyer, "50"))
    msg = str(exc.value)
    assert "Estoque insuficiente" in msg
    assert "registre a entrega em Recebimentos" in msg
    assert "Estoque → Custódia → Autorizar Liberação" in msg
    assert "O apontamento em Produção não entra no estoque." in msg
    assert "em custódia (guardado" not in msg


def test_sale_with_custody_points_to_the_release_screen(db_session):
    svcs = build_application_services()
    member, product, buyer = _basic(svcs)
    origin = svcs.receiving_service.create_origin(member.id, "Lote 14")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=rid,
            member_id=member.id,
            origin_id=origin.id,
            product_id=product.id,
            unit="kg",
            occurred_on=date(2026, 12, 20),
            measurement_mode="DIRECT",
            measured_quantity=Decimal("128.000"),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid,
            command_id=str(uuid4()),
            expected_version=prop.version,
            accepted_quantity=Decimal("128.000"),
            reason="",
        )
    )
    with pytest.raises(ValidationError) as exc:
        svcs.sale_service.create_sale(_sale(svcs, product, buyer, "50"))
    msg = str(exc.value)
    assert "Há 128,000 kg em custódia (guardado em nome do cooperado)." in msg
    assert "Para vender, libere em Estoque → Custódia → Autorizar Liberação." in msg
    assert "Produção não entra no estoque" not in msg


def test_sale_error_title_is_plain_language():
    src = (ROOT / "src/coopera/presentation/views/sales_view.py").read_text(encoding="utf-8")
    assert "Erro de Negócio" not in src
    assert 'refused="Não foi possível registrar a venda"' in src


# --- U6: Recebimentos ---------------------------------------------------------------------------


def test_missing_proposal_fields_names_each_empty_field():
    from coopera.presentation.views.receiving_view import missing_proposal_fields

    assert missing_proposal_fields("m", "o", ("p", "kg")) == []
    assert missing_proposal_fields("m", None, ("p", "kg")) == [
        "a origem (use \"Nova origem\" se a lista estiver vazia)"
    ]
    assert missing_proposal_fields(None, None, None) == [
        "o cooperado",
        "a origem (use \"Nova origem\" se a lista estiver vazia)",
        "o produto",
    ]


def _receiving_view(svcs):
    from coopera.presentation.views.receiving_view import ReceivingView

    QApplication.instance() or QApplication([])
    view = ReceivingView(svcs.receiving_service, svcs.member_service, svcs.product_service)
    view.refresh()
    return view


def test_proposal_dialog_marks_required_fields_and_says_what_is_missing(db_session, monkeypatch):
    from coopera.presentation.views.receiving_view import _ProposalDialog

    svcs = build_application_services()
    _basic(svcs)
    view = _receiving_view(svcs)
    dlg = _ProposalDialog(view)
    try:
        labels = {
            name: dlg.form.labelForField(widget).text()
            for name, widget in (
                ("member", dlg.member),
                ("origin", dlg.origin),
                ("product", dlg.product),
                ("occurred", dlg.occurred),
                ("gross", dlg.gross),
                ("measured", dlg.measured),
                ("tare", dlg.tare),
                ("notes", dlg.notes),
            )
        }
        assert labels["member"] == "Cooperado *"
        assert labels["origin"] == "Origem *"
        assert labels["product"] == "Produto e unidade *"
        assert labels["occurred"] == "Data da entrega *"
        assert labels["gross"] == "Peso bruto *"
        assert labels["measured"] == "Quantidade medida *"
        assert labels["tare"] == "Tara"
        assert labels["notes"] == "Observação"
        # O nome acessível continua sem asterisco (usado em "Informe peso bruto.").
        assert dlg.gross.accessibleName() == "Peso bruto"
        assert dlg.origin.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding

        warnings: list[str] = []
        monkeypatch.setattr(
            QMessageBox, "warning", staticmethod(lambda _p, _t, text, *a, **k: warnings.append(text))
        )
        dlg.gross.setText("130")
        dlg._submit()  # 25/12/2026: o cooperado também precisa ser escolhido
        assert len(warnings) == 1 and "o cooperado" in warnings.pop()
        dlg.member.setCurrentIndex(1)
        dlg._submit()  # cooperado sem origem cadastrada
        assert warnings == ["Falta escolher a origem (use \"Nova origem\" se a lista estiver vazia)."]
    finally:
        dlg.deleteLater()
        view.deleteLater()


def test_receiving_view_confirms_each_action_on_screen(db_session, monkeypatch):
    from coopera.presentation.views import receiving_view as module

    svcs = build_application_services()
    _basic(svcs)
    view = _receiving_view(svcs)
    try:
        assert not view.feedback_label.isVisible() and view.feedback_label.text() == ""
        monkeypatch.setattr(module._ProposalDialog, "exec", lambda self: int(QDialog.DialogCode.Accepted))
        view.open_new_dialog()
        assert view.feedback_label.text() == 'Entrega registrada. Ela aparece em "A conferir" até ser conferida.'
        assert not view.feedback_label.isHidden()

        monkeypatch.setattr(module._ProposalDialog, "exec", lambda self: int(QDialog.DialogCode.Rejected))
        view.feedback_label.setText("")
        view.open_new_dialog()
        assert view.feedback_label.text() == ""  # cancelar não mostra confirmação
    finally:
        view.deleteLater()


def test_receiving_legend_points_to_the_release_screen():
    src = (ROOT / "src/coopera/presentation/views/receiving_view.py").read_text(encoding="utf-8")
    assert "Para vender, libere em Estoque → Custódia → Autorizar Liberação." in src
    assert "Selecione cooperado, origem e produto." not in src


# --- U7 e U1 na Produção ------------------------------------------------------------------------


def _production_view(svcs):
    from coopera.presentation.views.production_view import ProductionView

    QApplication.instance() or QApplication([])
    view = ProductionView(svcs.production_service, svcs.member_service, svcs.product_service)
    view.refresh()
    return view


@pytest.mark.parametrize(("answer", "opened"), [(QMessageBox.StandardButton.Yes, 1), (QMessageBox.StandardButton.No, 0)])
def test_production_without_products_offers_to_open_the_catalog(db_session, monkeypatch, answer, opened):
    from coopera.presentation.views import production_view as module

    svcs = build_application_services()
    svcs.member_service.create_member(MemberCreateDTO(name="Raimundo Teste", community="Santa Maria"))
    view = _production_view(svcs)
    try:
        asked: list[str] = []
        monkeypatch.setattr(
            QMessageBox,
            "question",
            staticmethod(lambda _p, _t, text, *a, **k: asked.append(text) or answer),
        )
        calls: list[bool] = []
        monkeypatch.setattr(module.ProductionView, "open_products_catalog_modal", lambda self: calls.append(True))
        view.open_new_production_dialog()
        assert len(asked) == 1 and "Deseja abrir o Catálogo de Produtos agora?" in asked[0]
        assert len(calls) == opened
    finally:
        view.deleteLater()


def test_production_says_it_does_not_feed_stock(db_session, monkeypatch):
    from coopera.presentation.dialogs.production_dialog import ProductionDialog
    from coopera.presentation.views import production_view as module

    svcs = build_application_services()
    _basic(svcs)
    view = _production_view(svcs)
    try:
        assert view.btn_new.toolTip() == module.PRODUCTION_NOT_STOCK_HINT
        assert "não entra no estoque" in module.PRODUCTION_NOT_STOCK_HINT
        assert "Recebimentos" in module.PRODUCTION_NOT_STOCK_HINT

        def _fill(dlg) -> int:
            dlg.member_combo.setCurrentIndex(0)
            dlg.product_combo.setCurrentIndex(0)
            dlg.quantity_input.setText("120,500")
            dlg._on_save()
            return int(QDialog.DialogCode.Accepted)

        infos: list[str] = []
        monkeypatch.setattr(ProductionDialog, "exec", _fill)
        monkeypatch.setattr(
            QMessageBox, "information", staticmethod(lambda _p, _t, text, *a, **k: infos.append(text))
        )
        view.open_new_production_dialog()
        assert infos and infos[0].endswith(module.PRODUCTION_NOT_STOCK_HINT)
    finally:
        view.deleteLater()


# --- U4: texto da liberação de custódia ---------------------------------------------------------


def test_custody_release_hint_has_no_jargon():
    src = (ROOT / "src/coopera/presentation/views/custody_authorizations_panel.py").read_text(encoding="utf-8")
    assert "mantendo o saldo físico total invariante" not in src
    assert "trilha documental auditada" not in src
    assert "O total no armazém não muda" in src


def test_manual_explains_the_way_from_receiving_to_sale():
    manual = (ROOT / "docs/manual_do_usuario.md").read_text(encoding="utf-8")
    assert "\n## 5. Do recebimento à venda\n" in manual
    assert "Ele não coloca produto no estoque." in manual
    assert "Não copie os arquivos da pasta de dados à mão." in manual
