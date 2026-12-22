# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 160: decisões do responsável pelo produto de 12/12/2026 sobre vendas particulares.

* Decisão 3 ("Só Admin e Gestor"): registrar venda particular exige PRIVATE_MEMBER_READ, a mesma
  permissão de quem pode vê-la. O Financeiro continua registrando operação mediada.
* Decisão 4 ("Uma linha com o total", "Sempre mostrar"): na prestação de contas, quem não tem
  PRIVATE_MEMBER_READ vê as apurações de venda particular numa única linha agregada, sem política,
  taxa nem documento; os totais do relatório passam a fechar com o detalhado.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from coopera.application.contribution_service import PRIVATE_AGGREGATE_LABEL
from coopera.application.dtos import CommercialOperationCreateDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError
from coopera.domain.value_objects import CommercialModality, UserRole
from coopera.infrastructure.database.models import (
    CommercialOperationModel,
    ContributionAssessmentModel,
)
from tests.integration.test_security_s01_s10_inc152 import PERIOD, _seed, _user


def _operation(member_id: str, product, modality: CommercialModality) -> CommercialOperationCreateDTO:
    return CommercialOperationCreateDTO(
        command_id=str(uuid4()), modality=modality, operation_date=date(2026, 12, 6),
        member_id=member_id, buyer_name="Comprador Inc160", product_id=product.id,
        product_name=product.name, quantity=Decimal("1.000"), unit="kg", gross_amount=Decimal("50.00"),
    )


def _product(svcs):
    return svcs.product_service.list_products()[0]


# --- Decisão 3 ------------------------------------------------------------------------------


def test_financeiro_cannot_record_private_sale_but_records_mediated(db_session):
    svcs, member, _mediated, _private = _seed()
    product = _product(svcs)
    SessionContext.set_current_user(_user(UserRole.FINANCEIRO))
    before = db_session.scalar(select(func.count()).select_from(CommercialOperationModel))

    with pytest.raises(PermissionDeniedError):
        svcs.commercial_operation_service.record_operation(
            _operation(member.id, product, CommercialModality.PRIVATE_MEMBER))
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(CommercialOperationModel)) == before

    created = svcs.commercial_operation_service.record_operation(
        _operation(member.id, product, CommercialModality.MEDIATED_DIRECT))
    assert created.modality == CommercialModality.MEDIATED_DIRECT


@pytest.mark.parametrize("role", [UserRole.ADMINISTRADOR, UserRole.GESTOR])
def test_admin_and_gestor_record_private_sale(db_session, role):
    svcs, member, _mediated, _private = _seed()
    product = _product(svcs)
    SessionContext.set_current_user(_user(role))
    created = svcs.commercial_operation_service.record_operation(
        _operation(member.id, product, CommercialModality.PRIVATE_MEMBER))
    assert created.modality == CommercialModality.PRIVATE_MEMBER


@pytest.mark.parametrize(("role", "offered"), [
    (UserRole.FINANCEIRO, False), (UserRole.ADMINISTRADOR, True), (UserRole.GESTOR, True),
])
def test_dialog_offers_private_sale_only_to_who_may_record_it(db_session, role, offered):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from coopera.presentation.views.commercial_operations_panel import CommercialOperationDialog

    _app = QApplication.instance() or QApplication([])
    svcs, member, _mediated, _private = _seed()
    SessionContext.set_current_user(_user(role))
    dialog = CommercialOperationDialog(
        svcs.commercial_operation_service, [member], [_product(svcs)], [],
        contribution_service=svcs.contribution_service,
    )
    try:
        has_private = dialog.modality_combo.findData(CommercialModality.PRIVATE_MEMBER) >= 0
        assert has_private is offered
        assert dialog.modality_combo.findData(CommercialModality.MEDIATED_DIRECT) >= 0
    finally:
        dialog.deleteLater()


# --- Decisão 4 ------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [UserRole.CONSULTA, UserRole.FINANCEIRO])
def test_accountability_shows_one_aggregate_line_for_private_sales(db_session, role):
    svcs, _member, _mediated, private = _seed()
    # Documento de referência que poderia identificar a venda particular: não pode vazar na linha.
    db_session.get(ContributionAssessmentModel, private.id).reference_document = "Recibo particular 77"
    db_session.commit()
    SessionContext.set_current_user(_user(role))
    report = svcs.contribution_service.build_accountability_report(*PERIOD)

    private_rows = [row for row in report.by_policy if row.modality == CommercialModality.PRIVATE_MEMBER.value]
    assert len(private_rows) == 1
    row = private_rows[0]
    assert row.policy_name == PRIVATE_AGGREGATE_LABEL
    assert row.applied_rate_percent is None and row.reference_document is None
    assert row.assessments_count == 1
    assert row.total_base_amount == Decimal("80.00")
    assert row.total_computed_amount == Decimal("4.00")
    assert row.total_pending_amount == Decimal("4.00") and row.total_collected_amount == Decimal("0.00")

    mediated = [row for row in report.by_policy if row.modality == CommercialModality.MEDIATED_DIRECT.value]
    assert [m.policy_name for m in mediated] == ["Taxa S01"]
    # Os totais fecham com o detalhado: mediada R$ 10,00 + particular R$ 4,00.
    assert report.total_recognized == Decimal("14.00")
    assert report.total_pending == Decimal("14.00")


def test_aggregate_line_and_totals_match_the_detailed_report(db_session):
    svcs, _member, _mediated, _private = _seed()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR))
    detailed = svcs.contribution_service.build_accountability_report(*PERIOD)
    SessionContext.set_current_user(_user(UserRole.CONSULTA))
    aggregated = svcs.contribution_service.build_accountability_report(*PERIOD)

    detailed_private = [r for r in detailed.by_policy if r.modality == CommercialModality.PRIVATE_MEMBER.value]
    assert [r.policy_name for r in detailed_private] == ["Taxa S01"]
    assert detailed_private[0].applied_rate_percent == Decimal("5.00")
    (line,) = [r for r in aggregated.by_policy if r.modality == CommercialModality.PRIVATE_MEMBER.value]
    for field in ("assessments_count", "total_base_amount", "total_computed_amount",
                  "total_collected_amount", "total_pending_amount"):
        assert getattr(line, field) == sum(getattr(r, field) for r in detailed_private), field
    for field in ("total_calculated", "total_recognized", "total_retained", "total_paid",
                  "total_cancelled", "total_collected", "total_pending"):
        assert getattr(aggregated, field) == getattr(detailed, field), field


def test_pdf_shows_aggregate_line_without_a_misleading_rate(db_session, tmp_path, monkeypatch):
    svcs, _member, _mediated, _private = _seed()
    SessionContext.set_current_user(_user(UserRole.FINANCEIRO))
    captured: dict[str, str] = {}

    def capture(html_content, output_path):
        captured["html"] = html_content
        return output_path

    monkeypatch.setattr(svcs.report_service, "render_html_to_pdf", capture)
    svcs.report_service.generate_contribution_accountability_pdf(
        *PERIOD, tmp_path / "prestacao.pdf", contribution_service=svcs.contribution_service,
    )
    html_text = captured["html"]
    assert PRIVATE_AGGREGATE_LABEL in html_text
    assert "Não config." not in html_text  # a linha agregada não tem taxa, não "taxa não configurada"
    assert "Taxa S01" in html_text
