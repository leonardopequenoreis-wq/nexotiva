# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 etapa 1 (Inc 125): fixações de preço na conta operacional, no Extrato em PDF e na tela.

Total fixado = soma de ``gross_amount`` das fixações CONFIRMED do período (canceladas aparecem na
lista, mas não somam). Período filtra por ``fixation_date``.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    MemberCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    UserDTO,
)
from coopera.application.report_service import ReportService
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import UserRole
from tests.integration.goods import delivered


class _CaptureHtml:
    def __init__(self) -> None:
        self.last_html = ""

    def render_html_to_pdf(self, html_content: str, output_path: Path) -> Path:
        self.last_html = html_content
        out = Path(output_path)
        out.write_bytes(b"%PDF-1.4\n%fake\n")
        return out


def _setup():
    SessionContext.set_current_user(UserDTO(
        id=str(uuid4()), username="admin.a05", full_name="Administrador A05", role=UserRole.ADMINISTRADOR,
    ))
    svcs = build_application_services()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Joana Fixação"))
    product = svcs.product_service.create_product(ProductCreateDTO(name="Cacau Fixado", default_unit="kg"))

    other = svcs.member_service.create_member(MemberCreateDTO(name="Outro Cooperado A05"))

    def fix(day: date, qty: str, price: str, who=None):
        return svcs.price_fixation_service.create_fixation(PriceFixationCreateDTO(
            command_id=str(uuid4()), member_id=(who or member).id, product_id=product.id, fixation_date=day,
            fixed_quantity=Decimal(qty), unit_price=Decimal(price), unit="kg",
            reference_document="Termo A05", receiving_id=delivered(svcs, (who or member).id, product.id, qty, day),
        ))

    in_period = fix(date(2026, 11, 10), "40.000", "12.50")      # 500,00
    cancelled = fix(date(2026, 11, 12), "10.000", "13.00")      # 130,00 (cancelada)
    svcs.title_service.cancel_title(cancelled.payable_title_id, reason="Fixação lançada em duplicidade")
    fix(date(2026, 10, 5), "5.000", "11.00")                    # antes do período
    fix(date(2026, 12, 3), "2.000", "20.00")                    # depois do período (40,00)
    fix(date(2026, 11, 15), "7.000", "99.00", who=other)        # outro cooperado
    return svcs, member, in_period, cancelled


def test_statement_lists_period_fixations_and_sums_only_confirmed(db_session):
    svcs, member, in_period, cancelled = _setup()
    st = svcs.member_account_service.get_member_account_statement(
        member.id, date(2026, 11, 1), date(2026, 11, 30),
    )
    assert {f.id for f in st.price_fixations} == {in_period.id, cancelled.id}
    assert st.total_fixed_amount == Decimal("500.00")
    assert len(st.later_cancellations) == 1 and "R$ 130,00" in st.later_cancellations[0]
    full = svcs.member_account_service.get_member_account_statement(member.id)
    assert len(full.price_fixations) == 4
    assert full.total_fixed_amount == Decimal("595.00")


def test_pdf_statement_has_price_fixation_section(db_session, tmp_path):
    _svcs, member, _in, _cancelled = _setup()
    renderer = _CaptureHtml()
    ReportService(pdf_renderer=renderer).generate_member_statement_pdf(
        member.id, date(2026, 11, 1), date(2026, 11, 30), tmp_path / "extrato.pdf",
    )
    html = renderer.last_html
    assert "Fixações de Preço" in html
    assert "Cacau Fixado" in html
    assert "R$ 12,50" in html and "R$ 500,00" in html
    assert "Cancelada" in html
    assert "Cancelado depois desta data" in html and "R$ 130,00" in html
    assert "Total fixado no período" in html
    assert "R$ 11,00" not in html  # fixação de outubro fica fora
    assert "R$ 20,00" not in html  # fixação de dezembro fica fora
    assert "R$ 99,00" not in html  # fixação de outro cooperado nunca aparece


def test_member_account_dialog_has_fixations_tab(db_session):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog

    QApplication.instance() or QApplication([])
    svcs, member, _in, _cancelled = _setup()
    dialog = MemberAccountDialog(svcs.member_account_service, member)
    try:
        dialog.refresh()
        tabs = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
        assert "Fixações de Preço" in tabs
        assert dialog.fixations_table.rowCount() == 4
        assert dialog.fixations_table.accessibleName() == "Tabela de fixações de preço do cooperado"
        assert "já inclui" not in dialog.lbl_note.text()
    finally:
        dialog.close()
