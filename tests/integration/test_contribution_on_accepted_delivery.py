# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 etapa 5 (Inc 129) — R2: a contribuição é apurada na entrega aceita.

- Operação mediada (Q2): cada entrega aceita apura a contribuição do cooperado.
- Venda da cooperativa (Q1): só apura a parte com origem identificada (custódia ou fixação do cooperado).
- Base = quantidade aceita × preço confirmado; contribuição = base × percentual (2 casas, meio para cima).
- 0% → R$ 0,00 (EXEMPT_ZERO); sem política → UNCONFIGURED (nunca "zero escolhido");
  sem preço → pendente de preço. A versão da política fica gravada em cada apuração.
- Apuração ≠ exigibilidade ≠ pagamento: nada nasce recebido, nem título.
- Repetir comandos não duplica contribuição.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CommercialOperationCreateDTO,
    CommercialOperationDeliveryCreateDTO,
    ContributionPolicyCreateDTO,
    CustodyAuthorizationCreateDTO,
    MemberCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleDeliveryCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import PermissionDeniedError, ValidationError
from coopera.domain.value_objects import (
    BuyerType,
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    SaleDeliveryType,
    UserRole,
)

Q = Decimal


def _login(role: UserRole = UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    )


def _svcs():
    _login()
    return build_application_services()


def _policy(svcs, modality: str, rate: str, start: date, name: str = "Política sintética"):
    return svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(
            name=name, applicable_modality=modality, rate_percent=Q(rate), effective_from=start,
            reference_document="Ata sintética",
        )
    )


def _member(svcs, name: str = "Produtora Dora"):
    return svcs.member_service.create_member(MemberCreateDTO(name=name, community="Ramal 5"))


def _operation(svcs, member, qty: str = "300.000"):
    return svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()), modality=CommercialModality.MEDIATED_DIRECT,
            operation_date=date(2026, 12, 2), member_id=member.id, buyer_name="Comprador Sintético",
            product_name="Cacau", quantity=Q(qty), unit="kg", gross_amount=Q("3000.00"),
        )
    )


def _op_delivery(svcs, op, delivered: str, accepted: str, price: str | None, *, cmd: str | None = None,
                 day: int = 4):
    return svcs.automatic_contribution_service.register_operation_delivery(
        CommercialOperationDeliveryCreateDTO(
            command_id=cmd or str(uuid4()), operation_id=op.id, delivery_date=date(2026, 12, day),
            delivered_quantity=Q(delivered), accepted_quantity=Q(accepted),
            unit_price=None if price is None else Q(price),
        )
    )


def _assessments(svcs, member_id=None):
    return svcs.contribution_service.list_assessments(member_id=member_id)


# ---------------------------------------------------------------------------
# Operação mediada
# ---------------------------------------------------------------------------


def test_rule_example_150_is_assessed_not_received_and_repeat_does_not_duplicate(db_session):
    svcs = _svcs()
    _policy(svcs, "MEDIATED_DIRECT", "7.50", date(2026, 1, 1))
    member = _member(svcs)
    op = _operation(svcs, member)
    cmd = str(uuid4())
    d = _op_delivery(svcs, op, "200.000", "200.000", "10.00", cmd=cmd)
    _op_delivery(svcs, op, "200.000", "200.000", "10.00", cmd=cmd)

    rows = _assessments(svcs, member.id)
    assert len(rows) == 1
    a = rows[0]
    assert (a.base_amount, a.computed_amount) == (Q("2000.00"), Q("150.00"))
    assert a.policy_state == ContributionPolicyState.CONFIGURED_RATE
    assert a.applied_rate_percent == Q("7.50") and a.policy_name == "Política sintética"
    assert a.status == ContributionAssessmentStatus.CALCULATED and a.title_id is None
    assert a.operation_id == d.id and a.member_id == member.id
    with pytest.raises(ValidationError):
        _op_delivery(svcs, op, "200.000", "150.000", "10.00", cmd=cmd)


def test_rate_change_keeps_history_and_new_operation_uses_12_percent(db_session):
    svcs = _svcs()
    old = _policy(svcs, "MEDIATED_DIRECT", "7.50", date(2026, 1, 1), "Política 2026")
    member = _member(svcs)
    op = _operation(svcs, member)
    _op_delivery(svcs, op, "200.000", "200.000", "10.00", day=4)
    svcs.contribution_service.close_policy(old.id, effective_to=date(2026, 12, 4))
    _policy(svcs, "MEDIATED_DIRECT", "12.00", date(2026, 12, 5), "Política dezembro")
    _op_delivery(svcs, op, "100.000", "100.000", "10.00", day=6)

    by_amount = sorted(_assessments(svcs, member.id), key=lambda a: a.operation_date)
    assert [(a.computed_amount, a.applied_rate_percent, a.policy_name) for a in by_amount] == [
        (Q("150.00"), Q("7.50"), "Política 2026"),
        (Q("120.00"), Q("12.00"), "Política dezembro"),
    ]


def test_zero_percent_is_a_zero_contribution_by_choice(db_session):
    svcs = _svcs()
    _policy(svcs, "MEDIATED_DIRECT", "0.00", date(2026, 1, 1))
    op = _operation(svcs, _member(svcs))
    _op_delivery(svcs, op, "200.000", "200.000", "10.00")
    (a,) = _assessments(svcs)
    assert a.policy_state == ContributionPolicyState.EXEMPT_ZERO
    assert (a.base_amount, a.computed_amount) == (Q("2000.00"), Q("0.00"))


def test_missing_policy_is_recorded_explicitly_never_as_zero_choice(db_session):
    svcs = _svcs()
    op = _operation(svcs, _member(svcs))
    _op_delivery(svcs, op, "200.000", "200.000", "10.00")
    (a,) = _assessments(svcs)
    assert a.policy_state == ContributionPolicyState.UNCONFIGURED
    assert a.policy_id is None and a.applied_rate_percent is None
    with pytest.raises(ValidationError):
        svcs.contribution_service.recognize_assessment(a.id)


def test_missing_price_keeps_assessment_pending_until_price_is_confirmed(db_session):
    svcs = _svcs()
    _policy(svcs, "MEDIATED_DIRECT", "7.50", date(2026, 1, 1))
    op = _operation(svcs, _member(svcs))
    d = _op_delivery(svcs, op, "200.000", "200.000", None)
    (a,) = _assessments(svcs)
    assert a.status == ContributionAssessmentStatus.PENDING_PRICE
    assert a.applied_rate_percent == Q("7.50")
    with pytest.raises(ValidationError):
        svcs.contribution_service.recognize_assessment(a.id)

    svcs.automatic_contribution_service.confirm_operation_delivery_price(d.id, Q("10.00"))
    svcs.automatic_contribution_service.confirm_operation_delivery_price(d.id, Q("10.00"))
    (a,) = _assessments(svcs)
    assert a.status == ContributionAssessmentStatus.CALCULATED
    assert (a.base_amount, a.computed_amount) == (Q("2000.00"), Q("150.00"))
    with pytest.raises(ValidationError):
        svcs.automatic_contribution_service.confirm_operation_delivery_price(d.id, Q("11.00"))


def test_partial_acceptance_and_refusal(db_session):
    svcs = _svcs()
    _policy(svcs, "MEDIATED_DIRECT", "7.50", date(2026, 1, 1))
    op = _operation(svcs, _member(svcs))
    d = _op_delivery(svcs, op, "200.000", "180.000", "10.00")
    assert d.rejected_quantity == Q("20.000")
    _op_delivery(svcs, op, "50.000", "0.000", "10.00")  # recusa total: nada a apurar
    (a,) = _assessments(svcs)
    assert (a.base_amount, a.computed_amount) == (Q("1800.00"), Q("135.00"))
    with pytest.raises(ValidationError):  # passa da quantidade da operação (300)
        _op_delivery(svcs, op, "60.000", "60.000", "10.00")
    with pytest.raises(ValidationError):
        _op_delivery(svcs, op, "10.000", "11.000", "10.00")


def test_manual_and_automatic_assessment_never_both_count(db_session):
    svcs = _svcs()
    _policy(svcs, "MEDIATED_DIRECT", "7.50", date(2026, 1, 1))
    member = _member(svcs)
    op_manual = _operation(svcs, member)
    svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()), modality=CommercialModality.MEDIATED_DIRECT,
        operation_type="CommercialOperation", operation_id=op_manual.id, member_id=member.id,
        operation_date=date(2026, 12, 2), base_amount=Q("3000.00"),
    )
    with pytest.raises(ValidationError, match="já tem contribuição"):
        _op_delivery(svcs, op_manual, "200.000", "200.000", "10.00")

    op_auto = _operation(svcs, member)
    _op_delivery(svcs, op_auto, "200.000", "200.000", "10.00")
    with pytest.raises(ValidationError, match="entregas aceitas"):
        svcs.contribution_service.assess_contribution(
            command_id=str(uuid4()), modality=CommercialModality.MEDIATED_DIRECT,
            operation_type="CommercialOperation", operation_id=op_auto.id, member_id=member.id,
            operation_date=date(2026, 12, 2), base_amount=Q("3000.00"),
        )
    assert len(_assessments(svcs, member.id)) == 2


def test_only_mediated_operations_take_accepted_deliveries(db_session):
    svcs = _svcs()
    member = _member(svcs)
    private = svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()), modality=CommercialModality.PRIVATE_MEMBER,
            operation_date=date(2026, 12, 2), member_id=member.id, buyer_name="Feira",
            product_name="Cacau", quantity=Q("10.000"), unit="kg", gross_amount=Q("100.00"),
        )
    )
    with pytest.raises(ValidationError, match="mediada"):
        _op_delivery(svcs, private, "10.000", "10.000", "10.00")


def test_preview_is_not_recorded(db_session):
    svcs = _svcs()
    _policy(svcs, "MEDIATED_DIRECT", "7.50", date(2026, 1, 1))
    p = svcs.automatic_contribution_service.preview_contribution(
        CommercialModality.MEDIATED_DIRECT, date(2026, 12, 4), Q("2000.00")
    )
    assert (p.policy_state, p.applied_rate_percent, p.estimated_amount) == (
        ContributionPolicyState.CONFIGURED_RATE, Q("7.50"), Q("150.00"),
    )
    none = svcs.automatic_contribution_service.preview_contribution(
        CommercialModality.COOP_LED, date(2026, 12, 4), Q("2000.00")
    )
    assert none.policy_state == ContributionPolicyState.UNCONFIGURED and none.estimated_amount is None
    assert _assessments(svcs) == []


# ---------------------------------------------------------------------------
# Venda da cooperativa (COOP_LED): só com origem identificada
# ---------------------------------------------------------------------------


def _coop_setup(svcs):
    member = _member(svcs, "Produtor Elias")
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Seco", default_unit="kg", category="Agrofloresta")
    )
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Comprador", buyer_type=BuyerType.MERCADO))
    origin = svcs.receiving_service.create_origin(member.id, "Lote do Elias")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=rid, member_id=member.id, origin_id=origin.id,
            product_id=product.id, unit="kg", occurred_on=date(2026, 12, 1),
            measurement_mode="DIRECT", measured_quantity=Q("500.000"),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(receipt_id=rid, command_id=str(uuid4()), expected_version=prop.version,
                             accepted_quantity=Q("500.000"))
    )
    auth = svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=str(uuid4()), member_id=member.id, product_id=product.id, receiving_id=rid,
            quantity=Q("500.000"), authorization_date=date(2026, 12, 2), document_reference="Termo 07",
        )
    )
    sale = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id, sale_date=date(2026, 12, 3),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=Q("300.000"), unit="kg",
                                     unit_price=Q("10.00"))],
        ),
        defer_stock_exit=True,
    )
    return member, product, auth, sale


def _sale_delivery(svcs, sale, qty, accepted, cmd=None):
    return svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=cmd or str(uuid4()), sale_id=sale.id, sale_item_id=sale.items[0].id,
            delivery_type=SaleDeliveryType.DELIVERY, quantity=Q(qty), delivery_date=date(2026, 12, 4),
            accepted_quantity=None if accepted is None else Q(accepted),
        )
    )


def test_coop_sale_assesses_only_identified_origin(db_session):
    svcs = _svcs()
    _policy(svcs, "COOP_LED", "7.50", date(2026, 1, 1))
    member, _product, auth, sale = _coop_setup(svcs)
    origin_cmd = str(uuid4())
    svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=origin_cmd, sale_item_id=sale.items[0].id, member_id=member.id,
        quantity=Q("200.000"), custody_authorization_id=auth.id,
    )
    svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=origin_cmd, sale_item_id=sale.items[0].id, member_id=member.id,
        quantity=Q("200.000"), custody_authorization_id=auth.id,
    )
    cmd = str(uuid4())
    _sale_delivery(svcs, sale, "250.000", "250.000", cmd)
    _sale_delivery(svcs, sale, "250.000", "250.000", cmd)

    (a,) = _assessments(svcs, member.id)
    assert a.modality == CommercialModality.COOP_LED
    assert (a.base_amount, a.computed_amount) == (Q("2000.00"), Q("150.00"))
    st = svcs.automatic_contribution_service.get_sale_item_origin_status(sale.items[0].id)
    assert (st.accepted_quantity, st.identified_quantity, st.unidentified_quantity) == (
        Q("250.000"), Q("200.000"), Q("50.000"),
    )
    # Mais 50 aceitos: a origem já foi toda usada, então tudo fica sem origem identificada.
    _sale_delivery(svcs, sale, "50.000", "50.000")
    assert len(_assessments(svcs, member.id)) == 1
    st = svcs.automatic_contribution_service.get_sale_item_origin_status(sale.items[0].id)
    assert st.unidentified_quantity == Q("100.000")


def test_coop_sale_without_origin_assesses_nothing_and_origin_cannot_come_later(db_session):
    svcs = _svcs()
    _policy(svcs, "COOP_LED", "7.50", date(2026, 1, 1))
    member, _product, auth, sale = _coop_setup(svcs)
    _sale_delivery(svcs, sale, "100.000", "100.000")
    assert _assessments(svcs) == []
    st = svcs.automatic_contribution_service.get_sale_item_origin_status(sale.items[0].id)
    assert (st.identified_quantity, st.unidentified_quantity) == (Q("0.000"), Q("100.000"))
    with pytest.raises(ValidationError, match="antes da primeira entrega"):
        svcs.automatic_contribution_service.register_sale_item_origin(
            command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=member.id,
            quantity=Q("200.000"), custody_authorization_id=auth.id,
        )


def test_coop_sale_late_acceptance_assesses_once(db_session):
    svcs = _svcs()
    _policy(svcs, "COOP_LED", "7.50", date(2026, 1, 1))
    member, _product, auth, sale = _coop_setup(svcs)
    svcs.automatic_contribution_service.register_sale_item_origin(
        command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=member.id,
        quantity=Q("200.000"), custody_authorization_id=auth.id,
    )
    d = _sale_delivery(svcs, sale, "120.000", None)
    assert _assessments(svcs) == []  # aceite ainda não registrado: só previsão
    svcs.sale_delivery_service.register_acceptance(d.id, Q("120.000"))
    svcs.sale_delivery_service.register_acceptance(d.id, Q("120.000"))
    (a,) = _assessments(svcs, member.id)
    assert (a.base_amount, a.computed_amount) == (Q("1200.00"), Q("90.00"))


def test_origin_requires_evidence_of_the_same_member_and_fits_the_item(db_session):
    svcs = _svcs()
    member, _product, auth, sale = _coop_setup(svcs)
    other = _member(svcs, "Outro")
    item_id = sale.items[0].id
    with pytest.raises(ValidationError, match="autorização de custódia ou fixação"):
        svcs.automatic_contribution_service.register_sale_item_origin(
            command_id=str(uuid4()), sale_item_id=item_id, member_id=member.id, quantity=Q("10.000"),
        )
    with pytest.raises(ValidationError, match="outro cooperado"):
        svcs.automatic_contribution_service.register_sale_item_origin(
            command_id=str(uuid4()), sale_item_id=item_id, member_id=other.id, quantity=Q("10.000"),
            custody_authorization_id=auth.id,
        )
    with pytest.raises(ValidationError, match="excede"):
        svcs.automatic_contribution_service.register_sale_item_origin(
            command_id=str(uuid4()), sale_item_id=item_id, member_id=member.id, quantity=Q("301.000"),
            custody_authorization_id=auth.id,
        )


def test_consulta_cannot_register_deliveries_or_origins(db_session):
    svcs = _svcs()
    member, _product, auth, sale = _coop_setup(svcs)
    op = _operation(svcs, member)
    _login(UserRole.CONSULTA)
    with pytest.raises(PermissionDeniedError):
        _op_delivery(svcs, op, "10.000", "10.000", "10.00")
    with pytest.raises(PermissionDeniedError):
        svcs.automatic_contribution_service.register_sale_item_origin(
            command_id=str(uuid4()), sale_item_id=sale.items[0].id, member_id=member.id,
            quantity=Q("10.000"), custody_authorization_id=auth.id,
        )
