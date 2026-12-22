# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""A05 etapa 3 (Inc 127) — R1: o contrato é abatido somente pela quantidade aceita na entrega.

Saldos comerciais do item de contrato (distintos do estoque físico):
    C = contratado; F = cumprido (Σ aceito + cumprimentos manuais);
    V = comprometido pelas vendas vinculadas; P = Σ max(0, compromisso − aceito da venda);
    N = C − F; D = C − F − P.
Exemplo das regras: C=1.000, venda 300, aceitos 200 → F=200, P=100, N=800, D=700.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BuyerCreateDTO,
    CommercialContractCreateDTO,
    ContractItemCreateDTO,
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
    RejectionDestination,
    SaleDeliveryType,
    UserRole,
)

Q = Decimal


def _login(role: UserRole = UserRole.ADMINISTRADOR) -> None:
    SessionContext.set_current_user(
        UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    )


def _setup(qty: str = "1000.000"):
    """Estoque próprio de cacau, comprador e contrato de 1.000 kg."""
    _login()
    svcs = build_application_services()
    member = svcs.member_service.create_member(MemberCreateDTO(name="Produtora Ana", community="Gleba Sul"))
    product = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Seco", default_unit="kg", category="Agrofloresta")
    )
    other_product = svcs.product_service.create_product(
        ProductCreateDTO(name="Açaí", default_unit="kg", category="Extrativismo")
    )
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Comprador Sintético", buyer_type=BuyerType.INSTITUCIONAL)
    )
    origin = svcs.receiving_service.create_origin(member.id, "Secador Gleba Sul")
    rid = str(uuid4())
    prop = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()), receipt_id=rid, member_id=member.id, origin_id=origin.id,
            product_id=product.id, unit="kg", occurred_on=date(2026, 12, 1),
            measurement_mode="DIRECT", measured_quantity=Q(qty),
        )
    )
    svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rid, command_id=str(uuid4()), expected_version=prop.version,
            accepted_quantity=Q(qty), reason="",
        )
    )
    svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=f"auth-{uuid4()}", member_id=member.id, product_id=product.id,
            receiving_id=rid, quantity=Q(qty), authorization_date=date(2026, 12, 2),
            document_reference="Termo sintético 01",
        )
    )
    contract = svcs.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=buyer.id, title="Contrato sintético de cacau", start_date=date(2026, 12, 1),
            items=[ContractItemCreateDTO(product_id=product.id, committed_quantity=Q("1000.000"), unit="kg")],
        )
    )
    return svcs, product, other_product, buyer, contract.items[0]


def _sale(svcs, buyer, product, qty: str, *, deferred: bool = True):
    return svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id, sale_date=date(2026, 12, 3),
            items=[SaleItemCreateDTO(product_id=product.id, quantity=Q(qty), unit="kg", unit_price=Q("10.00"))],
        ),
        defer_stock_exit=deferred,
    )


def _deliver(svcs, sale, qty: str, accepted: str | None, cmd: str | None = None):
    return svcs.sale_delivery_service.record_event(
        SaleDeliveryCreateDTO(
            command_id=cmd or f"del-{uuid4()}", sale_id=sale.id, sale_item_id=sale.items[0].id,
            delivery_type=SaleDeliveryType.DELIVERY, quantity=Q(qty), delivery_date=date(2026, 12, 4),
            accepted_quantity=None if accepted is None else Q(accepted),
        )
    )


def _balances(svcs, item):
    b = svcs.contract_fulfillment_service.get_item_balances(item.id)
    return (b.fulfilled_quantity, b.pending_commitment_quantity, b.unfulfilled_quantity, b.available_quantity)


def _own(svcs, product) -> Decimal:
    return svcs.inventory_service.get_product_balance(product.id).own_balance


def _link(svcs, item, sale, cmd: str | None = None):
    return svcs.contract_fulfillment_service.link_sale_item(
        command_id=cmd or f"link-{uuid4()}", contract_item_id=item.id, sale_item_id=sale.items[0].id
    )


def test_partial_accepted_deliveries_abate_once_and_match_the_rule_example(db_session):
    svcs, product, _p2, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    link_cmd = f"link-{uuid4()}"
    _link(svcs, item, sale, link_cmd)
    assert _balances(svcs, item) == (Q("0.000"), Q("300.000"), Q("1000.000"), Q("700.000"))

    cmd = f"del-{uuid4()}"
    _deliver(svcs, sale, "120.000", "120.000", cmd)
    _deliver(svcs, sale, "80.000", "80.000")
    assert _balances(svcs, item) == (Q("200.000"), Q("100.000"), Q("800.000"), Q("700.000"))

    # Repetir o comando da entrega e o do vínculo não abate nem compromete de novo.
    _deliver(svcs, sale, "120.000", "120.000", cmd)
    _link(svcs, item, sale, link_cmd)
    assert _balances(svcs, item) == (Q("200.000"), Q("100.000"), Q("800.000"), Q("700.000"))
    contract = svcs.contract_supply_service.list_contracts()[0]
    assert contract.items[0].delivered_quantity == Q("200.000")
    assert _own(svcs, product) == Q("800.000")


def test_rejection_keeps_commitment_and_does_not_return_stock(db_session):
    svcs, product, _p2, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    _link(svcs, item, sale)
    d = _deliver(svcs, sale, "200.000", "180.000")

    assert d.accepted_quantity == Q("180.000") and d.rejected_quantity == Q("20.000")
    assert d.rejection_destination == RejectionDestination.PENDING
    assert _balances(svcs, item) == (Q("180.000"), Q("120.000"), Q("820.000"), Q("700.000"))
    b = svcs.contract_fulfillment_service.get_item_balances(item.id)
    assert b.rejected_awaiting_destination_quantity == Q("20.000")
    # Sem retorno automático ao estoque: os 200 kg saíram e continuam fora.
    assert _own(svcs, product) == Q("800.000")
    # O compromisso da venda não foi cancelado: ainda faltam 120 kg a entregar.
    summary = svcs.sale_delivery_service.get_delivery_summary(sale.id)[0]
    assert summary.pending_quantity == Q("120.000") and summary.rejected_quantity == Q("20.000")
    _deliver(svcs, sale, "120.000", "120.000")
    assert _balances(svcs, item) == (Q("300.000"), Q("0.000"), Q("700.000"), Q("700.000"))


def test_rejected_quantity_destination_is_recorded_once(db_session):
    svcs, product, _p2, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    _link(svcs, item, sale)
    d = _deliver(svcs, sale, "200.000", "180.000")
    ret_cmd = f"dest-{uuid4()}"

    def _dest(cmd, destination, qty):
        return svcs.sale_delivery_service.register_rejection_destination(
            command_id=cmd, delivery_id=d.id, destination=destination, quantity=Q(qty),
            destination_date=date(2026, 12, 5),
        )

    _dest(ret_cmd, RejectionDestination.RETURNED_TO_STOCK, "15.000")
    _dest(ret_cmd, RejectionDestination.RETURNED_TO_STOCK, "15.000")  # repetição: uma só entrada
    assert _own(svcs, product) == Q("815.000")
    with pytest.raises(ValidationError):
        _dest(ret_cmd, RejectionDestination.RETURNED_TO_STOCK, "5.000")  # mesmo comando, outros dados
    with pytest.raises(ValidationError):
        _dest(f"dest-{uuid4()}", RejectionDestination.LOSS_OR_DISCARD, "6.000")  # excede o recusado
    with pytest.raises(ValidationError):
        _dest(f"dest-{uuid4()}", RejectionDestination.PENDING, "1.000")
    _dest(f"dest-{uuid4()}", RejectionDestination.LOSS_OR_DISCARD, "5.000")
    assert _own(svcs, product) == Q("815.000")  # perda não volta ao estoque

    b = svcs.contract_fulfillment_service.get_item_balances(item.id)
    assert b.rejected_awaiting_destination_quantity == Q("0.000")
    assert b.fulfilled_quantity == Q("180.000")
    row = next(x for x in svcs.sale_delivery_service.list_deliveries(sale.id) if x.id == d.id)
    assert row.rejection_destination == RejectionDestination.DESTINED


def test_acceptance_registered_later_abates_once(db_session):
    svcs, product, _p2, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    _link(svcs, item, sale)
    d = _deliver(svcs, sale, "200.000", None)
    assert d.accepted_quantity is None
    # Aceite não registrado: nada cumprido ainda.
    assert _balances(svcs, item) == (Q("0.000"), Q("300.000"), Q("1000.000"), Q("700.000"))

    svcs.sale_delivery_service.register_acceptance(d.id, Q("200.000"))
    svcs.sale_delivery_service.register_acceptance(d.id, Q("200.000"))  # repetição idêntica
    assert _balances(svcs, item) == (Q("200.000"), Q("100.000"), Q("800.000"), Q("700.000"))
    with pytest.raises(ValidationError):
        svcs.sale_delivery_service.register_acceptance(d.id, Q("150.000"))


def test_sale_payment_does_not_abate_the_contract_again(db_session):
    svcs, product, _p2, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    _link(svcs, item, sale)
    _deliver(svcs, sale, "200.000", "200.000")
    svcs.sale_service.register_sale_payment(sale.id, payment_date=date(2026, 12, 6), record_in_finance=False)
    assert _balances(svcs, item) == (Q("200.000"), Q("100.000"), Q("800.000"), Q("700.000"))


def test_link_validations(db_session):
    svcs, product, other_product, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    cmd = f"link-{uuid4()}"
    _link(svcs, item, sale, cmd)

    with pytest.raises(ValidationError, match="disponíveis"):  # excede o disponível (700)
        _link(svcs, item, _sale(svcs, buyer, product, "800.000"))
    with pytest.raises(ValidationError, match="produto"):  # produto diferente
        _link(svcs, item, _sale(svcs, buyer, other_product, "10.000"))
    with pytest.raises(ValidationError, match="já está vinculado"):  # item de venda já vinculado
        _link(svcs, item, sale)
    with pytest.raises(ValidationError, match="outros dados"):  # comando reaproveitado com outros dados
        _link(svcs, item, _sale(svcs, buyer, product, "5.000"), cmd)
    with pytest.raises(ValidationError, match="entrega fracionada"):  # baixa imediata: nada a aceitar
        _link(svcs, item, _sale(svcs, buyer, product, "5.000", deferred=False))
    other_buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Outro", buyer_type=BuyerType.MERCADO))
    with pytest.raises(ValidationError, match="outro comprador"):  # comprador diferente do contrato
        _link(svcs, item, _sale(svcs, other_buyer, product, "5.000"))
    # Venda com entrega fracionada ainda não pode ser cancelada; a cancelada aqui é de baixa imediata.
    cancelled = _sale(svcs, buyer, product, "5.000", deferred=False)
    svcs.sale_service.cancel_sale(cancelled.id)
    with pytest.raises(ValidationError, match="cancelada"):
        _link(svcs, item, cancelled)
    assert _balances(svcs, item) == (Q("0.000"), Q("300.000"), Q("1000.000"), Q("700.000"))


def test_acceptance_bounds_and_return_on_linked_item(db_session):
    svcs, product, _p2, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    _link(svcs, item, sale)
    with pytest.raises(ValidationError):
        _deliver(svcs, sale, "50.000", "60.000")
    with pytest.raises(ValidationError):
        _deliver(svcs, sale, "50.000", "-1.000")
    _deliver(svcs, sale, "50.000", "50.000")
    # DECISÃO (11/12/2026, responsável pelo produto: "Manter bloqueado"): devolução depois do aceite em
    # item vinculado a contrato fica bloqueada (sale_delivery_service.py).
    with pytest.raises(ValidationError):
        svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                command_id=f"ret-{uuid4()}", sale_id=sale.id, sale_item_id=sale.items[0].id,
                delivery_type=SaleDeliveryType.RETURN, quantity=Q("10.000"), delivery_date=date(2026, 12, 5),
            )
        )
    with pytest.raises(ValidationError):  # aceite não cabe em devolução
        svcs.sale_delivery_service.record_event(
            SaleDeliveryCreateDTO(
                command_id=f"ret-{uuid4()}", sale_id=sale.id, sale_item_id=sale.items[0].id,
                delivery_type=SaleDeliveryType.RETURN, quantity=Q("10.000"), delivery_date=date(2026, 12, 5),
                accepted_quantity=Q("10.000"),
            )
        )
    assert _balances(svcs, item) == (Q("50.000"), Q("250.000"), Q("950.000"), Q("700.000"))


def test_consulta_cannot_link_or_record_acceptance(db_session):
    svcs, product, _p2, buyer, item = _setup()
    sale = _sale(svcs, buyer, product, "300.000")
    d = _deliver(svcs, sale, "10.000", None)
    _login(UserRole.CONSULTA)
    with pytest.raises(PermissionDeniedError):
        _link(svcs, item, sale)
    with pytest.raises(PermissionDeniedError):
        svcs.sale_delivery_service.register_acceptance(d.id, Q("10.000"))
    with pytest.raises(PermissionDeniedError):
        svcs.sale_delivery_service.register_rejection_destination(
            command_id="x", delivery_id=d.id, destination=RejectionDestination.LOSS_OR_DISCARD,
            quantity=Q("1.000"), destination_date=date(2026, 12, 5),
        )
