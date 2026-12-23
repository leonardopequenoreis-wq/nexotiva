# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Comando recusado não deixa rastro: a mensagem explica o motivo e nada é gravado no banco.

Um cenário completo (cooperado, estoque liberado, venda, contrato, acerto) recebe, um a um, comandos
com dado ausente, fora da faixa, de registro inexistente ou em situação que não permite a operação.
Depois de cada recusa, todas as tabelas precisam ter exatamente as mesmas linhas de antes.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from coopera.application import dtos as d
from coopera.application.bootstrap import build_application_services
from coopera.application.receiving_contracts import ReceivingDecisionDTO, ReceivingProposalDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import CooperaDomainError
from coopera.domain.value_objects import (
    BuyerType,
    CommercialModality,
    DocumentEntityType,
    MovementType,
    RejectionDestination,
    SaleDeliveryType,
    TitleOriginType,
    TitleType,
    UserRole,
)
from coopera.infrastructure.database.connection import Base, get_db_session

D = Decimal
DAY = date(2026, 12, 10)
NONE = "00000000-0000-4000-8000-000000000000"


def cmd() -> str:
    return str(uuid4())


def _counts() -> dict[str, int]:
    with get_db_session() as session:
        return {t.name: session.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}


def _receipt(svcs, member, product, origin, qty="1000"):
    proposal = ReceivingProposalDTO(
        command_id=cmd(), receipt_id=cmd(), member_id=member.id, origin_id=origin.id, product_id=product.id,
        unit="kg", occurred_on=DAY, measurement_mode="DIRECT", measured_quantity=D(qty),
    )
    sent = svcs.receiving_service.submit_proposal(proposal)
    svcs.receiving_service.confirm(ReceivingDecisionDTO(sent.id, cmd(), sent.version, D(qty)))
    return proposal


@pytest.fixture
def w(test_engine):
    """Cenário sintético com um registro válido de cada tipo."""
    SessionContext.set_current_user(
        d.UserDTO(id=cmd(), username="admin.cenario", full_name="Admin", role=UserRole.ADMINISTRADOR)
    )
    s = build_application_services()
    member = s.member_service.create_member(d.MemberCreateDTO(name="Produtora Ana", community="Gleba Sul"))
    other = s.member_service.create_member(d.MemberCreateDTO(name="Produtor Beto"))
    cocoa = s.product_service.create_product(d.ProductCreateDTO(name="Cacau Seco"))
    acai = s.product_service.create_product(d.ProductCreateDTO(name="Açaí"))
    retired = s.product_service.create_product(d.ProductCreateDTO(name="Fora de linha"))
    s.product_service.deactivate_product(retired.id)
    buyer = s.buyer_service.create_buyer(d.BuyerCreateDTO("Comprador Sintético", BuyerType.INSTITUCIONAL))
    origin = s.receiving_service.create_origin(member.id, "Secador")
    receipt = _receipt(s, member, cocoa, origin)
    auth = d.CustodyAuthorizationCreateDTO(cmd(), member.id, cocoa.id, D("600"), DAY, "Termo 1", receiving_id=receipt.receipt_id)
    active_auth = s.custody_authorization_service.authorize_release(auth)
    revoked = s.custody_authorization_service.authorize_release(
        dataclasses.replace(auth, command_id=cmd(), quantity=D("10"), document_reference="Termo 2")
    )
    s.custody_authorization_service.revoke_authorization(revoked.id, reason="Termo errado")

    def sell(defer=True):
        return s.sale_service.create_sale(
            d.SaleCreateDTO(buyer.id, DAY, [d.SaleItemCreateDTO(cocoa.id, D("100"), "kg", D("10"))]), defer_stock_exit=defer
        )

    sale, cancelled = sell(), sell(defer=False)
    s.sale_service.cancel_sale(cancelled.id)
    contract_dto = d.CommercialContractCreateDTO(
        buyer.id, "Contrato de cacau", DAY, [d.ContractItemCreateDTO(cocoa.id, D("500"))], end_date=date(2026, 12, 31)
    )
    contract = s.contract_supply_service.create_contract(contract_dto)
    mediated = d.CommercialOperationCreateDTO(
        cmd(), CommercialModality.MEDIATED_DIRECT, DAY, member.id, "Feirante", "Cacau", D("50"), "kg", D("400")
    )
    operation = s.commercial_operation_service.record_operation(mediated)
    delivery_dto = d.SaleDeliveryCreateDTO(cmd(), sale.id, sale.items[0].id, SaleDeliveryType.DELIVERY, D("20"), DAY)
    delivery = s.sale_delivery_service.record_event(delivery_dto)
    title_dto = d.FinancialTitleCreateDTO(TitleType.PAYABLE, DAY, DAY, D("100"), TitleOriginType.MANUAL, "Frete")
    title = s.title_service.create_title(title_dto)[0]
    dead_title = s.title_service.create_title(title_dto)[0]
    s.title_service.cancel_title(dead_title.id, reason="Duplicado")
    settle_dto = d.FinancialTitleSettlementCreateDTO(title.id, cmd(), DAY, D("30"))
    settlement = s.title_service.settle_title(settle_dto)
    point = s.logistics_service.create_collection_point(d.CollectionPointCreateDTO("Porto", "Gleba Sul"))
    schedule_dto = d.CollectionScheduleCreateDTO(point.id, DAY, D("40"), "kg", product_id=cocoa.id)
    schedule = s.logistics_service.create_schedule(schedule_dto)
    off_schedule = s.logistics_service.create_schedule(schedule_dto)
    s.logistics_service.cancel_schedule(off_schedule.id, "Chuva")
    fixation_dto = d.PriceFixationCreateDTO(cmd(), member.id, cocoa.id, DAY, D("10"), D("9"), receiving_id=receipt.receipt_id)
    fixation = s.price_fixation_service.create_fixation(fixation_dto)
    reservation_dto = d.StockReservationCreateDTO(cmd(), cocoa.id, D("5"))
    reservation = s.stock_reservation_service.create_reservation(reservation_dto)
    document_dto = d.OperationalDocumentCreateDTO(DocumentEntityType.COOPERATIVE, "CND", "Certidão")
    inspection_dto = d.QualityInspectionCreateDTO(cocoa.id, DAY)
    policy_dto = d.ContributionPolicyCreateDTO("Contribuição", "COOP_LED", D("5"), date(2026, 1, 1))
    policy = s.contribution_service.create_policy(policy_dto)
    assess = {
        "command_id": cmd(), "modality": CommercialModality.COOP_LED, "operation_type": "SaleDelivery",
        "operation_id": cmd(), "member_id": member.id, "operation_date": DAY, "base_amount": D("200"),
    }
    assessment = s.contribution_service.assess_contribution(**assess)
    s.product_service.product_repo.session.rollback()
    return SimpleNamespace(**{k: v for k, v in locals().items() if k != "test_engine"})


def _change(dto, **changes):
    return dataclasses.replace(dto, **changes)


# (nome do caso, comando, trecho da mensagem)
CASES: dict[str, list] = {
    "titulos": [
        ("sem descrição", lambda w: w.s.title_service.create_title(_change(w.title_dto, description=" ")), "A descrição do título financeiro é obrigatória."),
        ("valor zero", lambda w: w.s.title_service.create_title(_change(w.title_dto, total_amount=D("0"))), "O valor do título financeiro deve ser maior que zero."),
        ("parcelas demais", lambda w: w.s.title_service.create_title(_change(w.title_dto, installments=121)), "O número de parcelas deve estar entre 1 e 120."),
        ("intervalo negativo", lambda w: w.s.title_service.create_title(_change(w.title_dto, installment_interval_days=-1)), "O intervalo entre parcelas deve estar entre 0 e 365 dias."),
        ("data em texto", lambda w: w.s.title_service.create_title(_change(w.title_dto, issue_date="2026-12-10")), "Informe datas válidas de emissão e vencimento."),
        ("baixa sem comando", lambda w: w.s.title_service.settle_title(_change(w.settle_dto, command_id=" ")), "O identificador do comando de baixa é obrigatório."),
        ("baixa zero", lambda w: w.s.title_service.settle_title(_change(w.settle_dto, command_id=cmd(), amount=D("0"))), "O valor da baixa deve ser maior que zero."),
        ("baixa com data em texto", lambda w: w.s.title_service.settle_title(_change(w.settle_dto, command_id=cmd(), settlement_date="x")), "Informe uma data válida para a baixa."),
        ("baixa em título cancelado", lambda w: w.s.title_service.settle_title(_change(w.settle_dto, command_id=cmd(), title_id=w.dead_title.id)), "Não é possível baixar um título cancelado."),
        ("mesma baixa com outro valor", lambda w: w.s.title_service.settle_title(_change(w.settle_dto, amount=D("31"))), "O identificador do comando de baixa já foi utilizado com outros dados."),
        ("estorno sem comando", lambda w: w.s.title_service.reverse_settlement(w.settlement.id, command_id="", reason="Erro"), "O identificador do comando de estorno é obrigatório."),
        ("estorno sem motivo", lambda w: w.s.title_service.reverse_settlement(w.settlement.id, command_id=cmd(), reason=" "), "Informe o motivo do estorno da baixa."),
        ("cancelar sem motivo", lambda w: w.s.title_service.cancel_title(w.title.id, reason=""), "Informe o motivo do cancelamento do título."),
        ("cancelar com baixa", lambda w: w.s.title_service.cancel_title(w.title.id, reason="Erro"), "Não é possível cancelar um título que já possui baixa registrada. Esto"),
        ("horizonte zero", lambda w: w.s.title_service.get_projected_cash_flow(as_of=DAY, horizon_days=0), "Informe um horizonte entre 1 e 3.650 dias."),
        ("título inexistente", lambda w: w.s.title_service.settle_title(_change(w.settle_dto, command_id=cmd(), title_id=NONE)), "Título financeiro não encontrado."),
    ],
    "contratos": [
        ("sem itens", lambda w: w.s.contract_supply_service.create_contract(_change(w.contract_dto, items=[])), "Inclua ao menos um produto e meta de quantidade no contrato."),
        ("fim antes do início", lambda w: w.s.contract_supply_service.create_contract(_change(w.contract_dto, end_date=date(2026, 1, 1))), "A data final do contrato não pode ser anterior à data inicial."),
        ("comprador inexistente", lambda w: w.s.contract_supply_service.create_contract(_change(w.contract_dto, buyer_id=NONE)), "Comprador não encontrado para o contrato."),
        ("produto inexistente", lambda w: w.s.contract_supply_service.create_contract(_change(w.contract_dto, items=[d.ContractItemCreateDTO(NONE, D("1"))])), "Produto não encontrado para item do contrato."),
        ("quantidade zero", lambda w: w.s.contract_supply_service.create_contract(_change(w.contract_dto, items=[d.ContractItemCreateDTO(w.cocoa.id, D("0"))])), "A quantidade contratada deve ser maior que zero."),
        ("preço negativo", lambda w: w.s.contract_supply_service.create_contract(_change(w.contract_dto, items=[d.ContractItemCreateDTO(w.cocoa.id, D("1"), agreed_unit_price=D("-1"))])), "O preço unitário acordado não pode ser negativo."),
        ("entrega zero", lambda w: w.s.contract_supply_service.record_item_delivery(w.contract.items[0].id, D("0")), "A quantidade entregue no contrato deve ser maior que zero."),
        ("entrega acima da meta", lambda w: w.s.contract_supply_service.record_item_delivery(w.contract.items[0].id, D("1500")), "A entrega acumulada (1.500,0 kg) excede a meta contratada (500,0 kg)."),
        ("item inexistente", lambda w: w.s.contract_supply_service.record_item_delivery(NONE, D("1")), "Item de contrato não encontrado."),
        ("compromisso zero", lambda w: w.s.contract_supply_service.create_member_commitment(d.MemberSupplyCommitmentCreateDTO(w.member.id, w.cocoa.id, DAY, D("0"))), "A quantidade prevista pelo cooperado deve ser maior que zero."),
        ("compromisso sem cooperado", lambda w: w.s.contract_supply_service.create_member_commitment(d.MemberSupplyCommitmentCreateDTO(NONE, w.cocoa.id, DAY, D("1"))), "Cooperado não encontrado."),
        ("compromisso sem produto", lambda w: w.s.contract_supply_service.create_member_commitment(d.MemberSupplyCommitmentCreateDTO(w.member.id, NONE, DAY, D("1"))), "Produto não encontrado."),
        ("compromisso sem contrato", lambda w: w.s.contract_supply_service.create_member_commitment(d.MemberSupplyCommitmentCreateDTO(w.member.id, w.cocoa.id, DAY, D("1"), contract_id=NONE)), "Contrato vinculado não encontrado."),
        ("vínculo sem comando", lambda w: w.s.contract_fulfillment_service.link_sale_item(command_id="", contract_item_id=w.contract.items[0].id, sale_item_id=w.sale.items[0].id), "O identificador do comando de vínculo é obrigatório."),
        ("vínculo com item inexistente", lambda w: w.s.contract_fulfillment_service.link_sale_item(command_id=cmd(), contract_item_id=NONE, sale_item_id=w.sale.items[0].id), "Item de contrato não encontrado."),
        ("vínculo com venda inexistente", lambda w: w.s.contract_fulfillment_service.link_sale_item(command_id=cmd(), contract_item_id=w.contract.items[0].id, sale_item_id=NONE), "Item de venda não encontrado."),
        ("vínculo com venda cancelada", lambda w: w.s.contract_fulfillment_service.link_sale_item(command_id=cmd(), contract_item_id=w.contract.items[0].id, sale_item_id=w.cancelled.items[0].id), "Não é possível vincular uma venda cancelada ao contrato."),
        ("saldo de item inexistente", lambda w: w.s.contract_fulfillment_service.get_item_balances(NONE), "Item de contrato não encontrado."),
    ],
    "contribuicoes": [
        ("política sem nome", lambda w: w.s.contribution_service.create_policy(_change(w.policy_dto, name="")), "O nome da política de contribuição é obrigatório."),
        ("modalidade inválida", lambda w: w.s.contribution_service.create_policy(_change(w.policy_dto, applicable_modality="X")), "Modalidade aplicável inválida para a política de contribuição."),
        ("percentual acima de 100", lambda w: w.s.contribution_service.create_policy(_change(w.policy_dto, rate_percent=D("100.01"))), "O percentual de contribuição deve estar entre 0,00% e 100,00%."),
        ("início em texto", lambda w: w.s.contribution_service.create_policy(_change(w.policy_dto, effective_from="x")), "Informe uma data válida de início de vigência."),
        ("fim antes do início", lambda w: w.s.contribution_service.create_policy(_change(w.policy_dto, effective_to=date(2025, 1, 1))), "A data final de vigência deve ser igual ou posterior à inicial."),
        ("encerrar com data em texto", lambda w: w.s.contribution_service.close_policy(w.policy.id, effective_to="x"), "Informe uma data válida de encerramento de vigência."),
        ("encerrar inexistente", lambda w: w.s.contribution_service.close_policy(NONE, effective_to=DAY), "Política de contribuição não encontrada."),
        ("encerrar antes do início", lambda w: w.s.contribution_service.close_policy(w.policy.id, effective_to=date(2025, 1, 1)), "A data de encerramento não pode ser anterior ao início da vigência."),
        ("resolver com data em texto", lambda w: w.s.contribution_service.resolve_policy(CommercialModality.COOP_LED, "x"), "Informe uma data de operação válida."),
        ("apurar sem comando", lambda w: w.s.contribution_service.assess_contribution(**{**w.assess, "command_id": ""}), "O identificador do comando de apuração é obrigatório."),
        ("apurar base negativa", lambda w: w.s.contribution_service.assess_contribution(**{**w.assess, "command_id": cmd(), "base_amount": D("-1")}), "A base de cálculo da contribuição não pode ser negativa."),
        ("apurar com data em texto", lambda w: w.s.contribution_service.assess_contribution(**{**w.assess, "command_id": cmd(), "operation_date": "x"}), "Informe uma data válida para a apuração."),
        ("reter sem comando", lambda w: w.s.contribution_service.retain_in_settlement(command_id="", assessment_id=w.assessment.id, payable_title_id=w.title.id, retention_date=DAY), "O identificador do comando de retenção é obrigatório."),
        ("reter com data em texto", lambda w: w.s.contribution_service.retain_in_settlement(command_id=cmd(), assessment_id=w.assessment.id, payable_title_id=w.title.id, retention_date="x"), "Informe uma data válida para a retenção."),
        ("reter em título cancelado", lambda w: w.s.contribution_service.retain_in_settlement(command_id=cmd(), assessment_id=w.assessment.id, payable_title_id=w.dead_title.id, retention_date=DAY), "Escolha um título de acerto a pagar ao cooperado."),
        ("estornar com data em texto", lambda w: w.s.contribution_service.reverse_retention(command_id=cmd(), assessment_id=w.assessment.id, reason="Erro", reversal_date="x"), "Informe uma data válida para o estorno."),
        ("estornar o que não foi retido", lambda w: w.s.contribution_service.reverse_retention(command_id=cmd(), assessment_id=w.assessment.id, reason="Erro", reversal_date=DAY), "Esta contribuição não está retida em um acerto; não há o que estornar."),
        ("período invertido", lambda w: w.s.contribution_service.build_accountability_report(DAY, date(2026, 1, 1)), "A data final não pode ser anterior à data inicial."),
    ],
    "liberacao, reserva e fixacao": [
        ("liberar sem comando", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id="")), "O identificador do comando de autorização é obrigatório."),
        ("liberar sem termo", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id=cmd(), document_reference=" ")), "Informe o documento de referência da autorização comercial de custódia"),
        ("liberar com data em texto", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id=cmd(), authorization_date="x")), "Informe uma data válida da liberação."),
        ("liberar zero", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id=cmd(), quantity=D("0"))), "A quantidade autorizada deve ser maior que zero."),
        ("repetir com outra quantidade", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, quantity=D("1"))), "O identificador da autorização já foi usado com outros dados."),
        ("liberar de cooperado inexistente", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id=cmd(), member_id=NONE)), "Cooperado não encontrado para autorização de custódia."),
        ("liberar produto inexistente", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id=cmd(), product_id=NONE)), "Produto não encontrado para autorização de custódia."),
        ("liberar em outra unidade", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id=cmd(), unit="saca")), "A unidade da autorização deve corresponder à unidade padrão do produto"),
        ("liberar lote de outra pessoa", lambda w: w.s.custody_authorization_service.authorize_release(_change(w.auth, command_id=cmd(), member_id=w.other.id)), "Recebimento informado não pertence ao cooperado/produto da autorização"),
        ("revogar sem motivo", lambda w: w.s.custody_authorization_service.revoke_authorization(w.active_auth.id, reason=""), "Informe o motivo da revogação da autorização de custódia."),
        ("revogar inexistente", lambda w: w.s.custody_authorization_service.revoke_authorization(NONE, reason="Erro"), "Autorização comercial de custódia não encontrada."),
        ("revogar de novo", lambda w: w.s.custody_authorization_service.revoke_authorization(w.revoked.id, reason="Erro"), "Esta autorização comercial de custódia já foi revogada."),
        ("reservar sem comando", lambda w: w.s.stock_reservation_service.create_reservation(_change(w.reservation_dto, command_id="")), "O identificador do comando de reserva é obrigatório."),
        ("reservar zero", lambda w: w.s.stock_reservation_service.create_reservation(_change(w.reservation_dto, command_id=cmd(), quantity=D("0"))), "A quantidade reservada deve ser maior que zero."),
        ("repetir reserva com outra quantidade", lambda w: w.s.stock_reservation_service.create_reservation(_change(w.reservation_dto, quantity=D("6"))), "O identificador da reserva já foi utilizado com outros dados."),
        ("reservar produto inexistente", lambda w: w.s.stock_reservation_service.create_reservation(_change(w.reservation_dto, command_id=cmd(), product_id=NONE)), "Produto não encontrado para reserva de estoque."),
        ("reservar produto fora de linha", lambda w: w.s.stock_reservation_service.create_reservation(_change(w.reservation_dto, command_id=cmd(), product_id=w.retired.id)), "Produto inativo não pode receber novas reservas de estoque."),
        ("reservar em outra unidade", lambda w: w.s.stock_reservation_service.create_reservation(_change(w.reservation_dto, command_id=cmd(), unit="saca")), "A unidade da reserva deve corresponder à unidade padrão do produto."),
        ("liberar reserva inexistente", lambda w: w.s.stock_reservation_service.release_reservation(NONE), "Reserva de estoque não encontrada."),
        ("fixar sem comando", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id="")), "O identificador do comando de fixação é obrigatório."),
        ("fixar zero", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), fixed_quantity=D("0"))), "A quantidade fixada deve ser maior que zero."),
        ("fixar preço zero", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), unit_price=D("0"))), "O preço unitário fixado deve ser maior que zero."),
        ("fixar para cooperado inexistente", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), member_id=NONE)), "Cooperado não encontrado para fixação de preço."),
        ("fixar produto inexistente", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), product_id=NONE)), "Produto não encontrado para fixação de preço."),
        ("fixar sem entrega nem liberação", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), receiving_id=None)), "Informe a liberação de custódia ou a entrega que terá o preço fixado."),
        ("fixar acima da liberação", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), fixed_quantity=D("1500"), receiving_id=None, custody_authorization_id=w.active_auth.id)), "A quantidade fixada (1.500,0 kg) excede o saldo disponível da autorização (600,0 kg)."),
        ("fixar com liberação inexistente", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), custody_authorization_id=NONE)), "Autorização de custódia não encontrada."),
        ("fixar com liberação revogada", lambda w: w.s.price_fixation_service.create_fixation(_change(w.fixation_dto, command_id=cmd(), custody_authorization_id=w.revoked.id)), "A autorização de custódia não está ativa."),
        ("cancelar fixação sem motivo", lambda w: w.s.price_fixation_service.cancel_fixation(w.fixation.id, "x"), "Informe um motivo com pelo menos 3 caracteres para cancelar a fixação."),
        ("cancelar fixação inexistente", lambda w: w.s.price_fixation_service.cancel_fixation(NONE, "Erro de preço"), "Fixação de preço não encontrada."),
    ],
    "operacoes e entregas": [
        ("modalidade da cooperativa", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, command_id=cmd(), modality=CommercialModality.COOP_LED)), "Use SaleService para comercialização conduzida pela cooperativa (COOP_"),
        ("operação sem comando", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, command_id="")), "O identificador do comando da operação comercial é obrigatório."),
        ("operação com data em texto", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, command_id=cmd(), operation_date="x")), "Informe uma data válida da operação comercial."),
        ("operação sem comprador", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, command_id=cmd(), buyer_name="")), "Informe comprador, produto e unidade da operação comercial."),
        ("operação com quantidade zero", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, command_id=cmd(), quantity=D("0"))), "A quantidade da operação deve ser maior que zero."),
        ("operação com valor zero", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, command_id=cmd(), gross_amount=D("0"))), "O valor bruto da operação deve ser maior que zero."),
        ("operação repetida com outro valor", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, gross_amount=D("1"))), "O identificador da operação comercial já foi utilizado com outros dado"),
        ("operação de cooperado inexistente", lambda w: w.s.commercial_operation_service.record_operation(_change(w.mediated, command_id=cmd(), member_id=NONE)), "Cooperado não encontrado para a operação comercial."),
        ("entrega da operação sem comando", lambda w: w.s.automatic_contribution_service.register_operation_delivery(d.CommercialOperationDeliveryCreateDTO("", w.operation.id, DAY, D("1"), D("1"))), "O identificador do comando da entrega é obrigatório."),
        ("entrega da operação com data em texto", lambda w: w.s.automatic_contribution_service.register_operation_delivery(d.CommercialOperationDeliveryCreateDTO(cmd(), w.operation.id, "x", D("1"), D("1"))), "Informe uma data válida da entrega."),
        ("entrega da operação zero", lambda w: w.s.automatic_contribution_service.register_operation_delivery(d.CommercialOperationDeliveryCreateDTO(cmd(), w.operation.id, DAY, D("0"), D("0"))), "A quantidade entregue deve ser maior que zero."),
        ("entrega de operação inexistente", lambda w: w.s.automatic_contribution_service.register_operation_delivery(d.CommercialOperationDeliveryCreateDTO(cmd(), NONE, DAY, D("1"), D("1"))), "Operação comercial não encontrada."),
        ("prévia com data em texto", lambda w: w.s.automatic_contribution_service.preview_contribution(CommercialModality.COOP_LED, "x", D("1")), "Informe uma data válida para a previsão."),
        ("origem sem comando", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id="", sale_item_id=w.sale.items[0].id, member_id=w.member.id, quantity=D("1")), "O identificador do comando de origem é obrigatório."),
        ("origem zero", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.sale.items[0].id, member_id=w.member.id, quantity=D("0")), "A quantidade da origem deve ser maior que zero."),
        ("origem de item inexistente", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=NONE, member_id=w.member.id, quantity=D("1"), custody_authorization_id=w.active_auth.id), "Item de venda não encontrado."),
        ("origem de venda cancelada", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.cancelled.items[0].id, member_id=w.member.id, quantity=D("1"), custody_authorization_id=w.active_auth.id), "Não é possível registrar origem em venda cancelada."),
        ("origem de cooperado inexistente", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.sale.items[0].id, member_id=NONE, quantity=D("1"), custody_authorization_id=w.active_auth.id), "Cooperado não encontrado."),
        ("origem com liberação inexistente", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.sale.items[0].id, member_id=w.member.id, quantity=D("1"), custody_authorization_id=NONE), "Autorização de custódia não encontrada."),
        ("origem com liberação revogada", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.sale.items[0].id, member_id=w.member.id, quantity=D("1"), custody_authorization_id=w.revoked.id), "A autorização de custódia não está ativa."),
        ("origem com liberação de outra pessoa", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.sale.items[0].id, member_id=w.other.id, quantity=D("1"), custody_authorization_id=w.active_auth.id), "A autorização de custódia pertence a outro cooperado."),
        ("origem com fixação inexistente", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.sale.items[0].id, member_id=w.member.id, quantity=D("1"), price_fixation_id=NONE), "Fixação de preço não encontrada."),
        ("origem com fixação de outra pessoa", lambda w: w.s.automatic_contribution_service.register_sale_item_origin(command_id=cmd(), sale_item_id=w.sale.items[0].id, member_id=w.other.id, quantity=D("1"), price_fixation_id=w.fixation.id), "A fixação de preço pertence a outro cooperado."),
        ("preço de entrega inexistente", lambda w: w.s.automatic_contribution_service.confirm_operation_delivery_price(NONE, D("1")), "Entrega da operação não encontrada."),
        ("preço de entrega zero", lambda w: w.s.automatic_contribution_service.confirm_operation_delivery_price(NONE, D("0")), "O preço confirmado deve ser maior que zero."),
        ("entrega sem comando", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id="")), "O identificador do comando de entrega/devolução é obrigatório."),
        ("entrega com data em texto", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), delivery_date="x")), "Informe uma data válida da entrega ou devolução."),
        ("entrega zero", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), quantity=D("0"))), "A quantidade deve ser maior que zero."),
        ("entrega repetida com outra quantidade", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, quantity=D("21"))), "O identificador do comando já foi usado com outros dados."),
        ("entrega de venda inexistente", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), sale_id=NONE)), "Venda não encontrada para entrega/devolução."),
        ("entrega de venda cancelada", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), sale_id=w.cancelled.id, sale_item_id=w.cancelled.items[0].id)), "Não é possível registrar entrega ou devolução em venda cancelada."),
        ("entrega de item de outra venda", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), sale_item_id=w.cancelled.items[0].id)), "Item de venda não encontrado para entrega/devolução."),
        ("entrega com reserva inexistente", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), reservation_id=NONE)), "Reserva informada não está ativa para este produto."),
        ("entrega maior que a reserva", lambda w: w.s.sale_delivery_service.record_event(_change(w.delivery_dto, command_id=cmd(), reservation_id=w.reservation.id)), "A quantidade da entrega excede a quantidade da reserva informada."),
        ("aceite de entrega inexistente", lambda w: w.s.sale_delivery_service.register_acceptance(NONE, D("1")), "Entrega não encontrada."),
        ("destino sem comando", lambda w: w.s.sale_delivery_service.register_rejection_destination(command_id="", delivery_id=w.delivery.id, destination=RejectionDestination.LOSS_OR_DISCARD, quantity=D("1"), destination_date=DAY), "O identificador do comando de destinação é obrigatório."),
        ("destino com data em texto", lambda w: w.s.sale_delivery_service.register_rejection_destination(command_id=cmd(), delivery_id=w.delivery.id, destination=RejectionDestination.LOSS_OR_DISCARD, quantity=D("1"), destination_date="x"), "Informe uma data válida da destinação."),
        ("destino zero", lambda w: w.s.sale_delivery_service.register_rejection_destination(command_id=cmd(), delivery_id=w.delivery.id, destination=RejectionDestination.LOSS_OR_DISCARD, quantity=D("0"), destination_date=DAY), "A quantidade da destinação deve ser maior que zero."),
        ("destino de entrega inexistente", lambda w: w.s.sale_delivery_service.register_rejection_destination(command_id=cmd(), delivery_id=NONE, destination=RejectionDestination.LOSS_OR_DISCARD, quantity=D("1"), destination_date=DAY), "Entrega não encontrada."),
    ],
    "vendas e estoque": [
        ("venda sem itens", lambda w: w.s.sale_service.create_sale(d.SaleCreateDTO(w.buyer.id, DAY, [])), "A venda deve conter pelo menos um item."),
        ("venda sem comprador", lambda w: w.s.sale_service.create_sale(d.SaleCreateDTO(NONE, DAY, [d.SaleItemCreateDTO(w.cocoa.id, D("1"), "kg", D("1"))])), "Comprador com ID"),
        ("venda de produto inexistente", lambda w: w.s.sale_service.create_sale(d.SaleCreateDTO(w.buyer.id, DAY, [d.SaleItemCreateDTO(NONE, D("1"), "kg", D("1"))])), "não encontrado."),
        ("venda de quantidade zero", lambda w: w.s.sale_service.create_sale(d.SaleCreateDTO(w.buyer.id, DAY, [d.SaleItemCreateDTO(w.cocoa.id, D("0"), "kg", D("1"))])), "A quantidade do produto 'Cacau Seco' deve ser estritamente maior que z"),
        ("venda com preço negativo", lambda w: w.s.sale_service.create_sale(d.SaleCreateDTO(w.buyer.id, DAY, [d.SaleItemCreateDTO(w.cocoa.id, D("1"), "kg", D("-1"))])), "O preço unitário do produto 'Cacau Seco' não pode ser negativo."),
        ("venda acima do teto", lambda w: w.s.sale_service.create_sale(d.SaleCreateDTO(w.buyer.id, DAY, [d.SaleItemCreateDTO(w.cocoa.id, D("500"), "kg", D("9999999999"))])), "O subtotal do produto 'Cacau Seco' excede o limite máximo suportado (R"),
        ("cancelar venda inexistente", lambda w: w.s.sale_service.cancel_sale(NONE), "não encontrada."),
        ("baixas de venda inexistente", lambda w: w.s.sale_service.get_payment_ledger(NONE), "não encontrada."),
        ("evidência de venda inexistente", lambda w: w.s.sale_service.get_legacy_attestation_evidence(NONE), "não encontrada."),
        ("estornar baixa inexistente", lambda w: w.s.sale_service.reverse_sale_payment(NONE, reason="Erro"), "Baixa de venda não encontrada."),
        ("estornar com motivo longo", lambda w: w.s.sale_service.reverse_sale_payment(NONE, reason="x" * 501), "O motivo pode ter no máximo 500 caracteres."),
        ("compensar baixa inexistente", lambda w: w.s.sale_service.compensate_duplicate_reversal(NONE, reason="Erro"), "Baixa de venda não encontrada."),
        ("conferir baixas inexistentes", lambda w: w.s.sale_service.confirm_distinct_payments(NONE, cmd(), reason="São duas"), "Baixa de venda não encontrada."),
        ("movimento de produto inexistente", lambda w: w.s.inventory_service.register_movement(d.InventoryMovementCreateDTO(NONE, MovementType.ENTRY_PRODUCTION, D("1"), "kg")), "não encontrado."),
        ("movimento zero", lambda w: w.s.inventory_service.register_movement(d.InventoryMovementCreateDTO(w.cocoa.id, MovementType.ENTRY_PRODUCTION, D("0"), "kg")), "A quantidade movimentada deve ser estritamente maior que zero."),
        ("movimento em outra unidade", lambda w: w.s.inventory_service.register_movement(d.InventoryMovementCreateDTO(w.cocoa.id, MovementType.ENTRY_PRODUCTION, D("1"), "saca")), "A unidade da movimentação deve corresponder à unidade do produto."),
        ("saldo de produto inexistente", lambda w: w.s.inventory_service.get_product_balance(NONE), "não encontrado."),
        ("unidade antiga sem motivo", lambda w: w.s.inventory_service.regularize_legacy_unit(NONE, "kg", ""), "Informe a unidade conferida e a sua evidência em até 500 caracteres."),
        ("unidade antiga em número", lambda w: w.s.inventory_service.regularize_legacy_unit(NONE, 5, "Nota"), "Informe a unidade conferida e a sua evidência."),
        ("unidade antiga sem contagem", lambda w: w.s.inventory_service.regularize_legacy_units_for_product(w.cocoa.id, "kg", "Nota", expected_count=0), "Confira a quantidade de registros antes de regularizar."),
        ("unidade antiga de produto inexistente", lambda w: w.s.inventory_service.regularize_legacy_units_for_product(NONE, "kg", "Nota", expected_count=1), "não encontrado."),
    ],
    "recebimento, coleta, documentos e qualidade": [
        ("proposta com data em texto", lambda w: w.s.receiving_service.submit_proposal(_change(w.receipt, command_id=cmd(), receipt_id=cmd(), occurred_on="x")), "Informe a data da entrega."),
        ("proposta repetida com outra quantidade", lambda w: w.s.receiving_service.submit_proposal(_change(w.receipt, measured_quantity=D("1"))), "O identificador da proposta já foi utilizado."),
        ("proposta com número já usado", lambda w: w.s.receiving_service.submit_proposal(_change(w.receipt, command_id=cmd())), "Já existe um recebimento com esse identificador."),
        ("proposta de produto fora de linha", lambda w: w.s.receiving_service.submit_proposal(_change(w.receipt, command_id=cmd(), receipt_id=cmd(), product_id=w.retired.id)), "Selecione um produto ativo."),
        ("proposta com origem de outra pessoa", lambda w: w.s.receiving_service.submit_proposal(_change(w.receipt, command_id=cmd(), receipt_id=cmd(), member_id=w.other.id)), "Selecione uma origem cadastrada para esse cooperado."),
        ("conferir sem versão", lambda w: w.s.receiving_service.confirm(ReceivingDecisionDTO(w.receipt.receipt_id, cmd(), 0, D("1"))), "A versão para conferência é inválida."),
        ("conferir inexistente", lambda w: w.s.receiving_service.confirm(ReceivingDecisionDTO(NONE, cmd(), 1, D("1"))), "Recebimento não encontrado."),
        ("estornar sem versão", lambda w: w.s.receiving_service.reverse(w.receipt.receipt_id, cmd(), 0, "Erro"), "A versão para estorno é inválida."),
        ("estornar versão antiga", lambda w: w.s.receiving_service.reverse(w.receipt.receipt_id, cmd(), 1, "Erro"), "A entrega não tem saldo integral disponível para estorno."),
        ("período em texto", lambda w: w.s.receiving_service.custody_position(start="x"), "Informe datas válidas para o período."),
        ("ponto sem comunidade", lambda w: w.s.logistics_service.create_collection_point(d.CollectionPointCreateDTO("Porto", " ")), "Informe a comunidade ou localidade do ponto de coleta."),
        ("ponto com responsável inexistente", lambda w: w.s.logistics_service.create_collection_point(d.CollectionPointCreateDTO("Porto", "Gleba", responsible_member_id=NONE)), "Cooperado responsável não encontrado."),
        ("coleta zero", lambda w: w.s.logistics_service.create_schedule(_change(w.schedule_dto, planned_quantity=D("0"))), "O volume previsto na programação deve ser maior que zero."),
        ("coleta sem unidade", lambda w: w.s.logistics_service.create_schedule(_change(w.schedule_dto, unit=" ")), "Informe a unidade de medida da programação."),
        ("coleta em ponto inexistente", lambda w: w.s.logistics_service.create_schedule(_change(w.schedule_dto, collection_point_id=NONE)), "Ponto de coleta não encontrado."),
        ("concluir com quantidade negativa", lambda w: w.s.logistics_service.complete_schedule(w.schedule.id, D("-1")), "A quantidade efetiva não pode ser negativa."),
        ("concluir inexistente", lambda w: w.s.logistics_service.complete_schedule(NONE, D("1")), "Programação de coleta/expedição não encontrada."),
        ("concluir cancelada", lambda w: w.s.logistics_service.complete_schedule(w.off_schedule.id, D("1")), "Não é possível concluir uma programação cancelada."),
        ("receber de coleta inexistente", lambda w: w.s.logistics_service.create_receiving_from_collection(NONE, member_id=w.member.id), "Programação de coleta não encontrada."),
        ("cancelar coleta inexistente", lambda w: w.s.logistics_service.cancel_schedule(NONE, "Chuva"), "Programação de coleta/expedição não encontrada."),
        ("documento sem tipo", lambda w: w.s.document_service.create_document(_change(w.document_dto, doc_type="")), "Informe o tipo do documento (ex.: CAF/DAP, Nota Fiscal)."),
        ("documento sem título", lambda w: w.s.document_service.create_document(_change(w.document_dto, title="")), "Informe o título ou descrição do documento."),
        ("documento de cooperado sem dono", lambda w: w.s.document_service.create_document(_change(w.document_dto, entity_type=DocumentEntityType.MEMBER)), "Selecione o registro vinculado ao documento."),
        ("documento de cooperado inexistente", lambda w: w.s.document_service.create_document(_change(w.document_dto, entity_type=DocumentEntityType.MEMBER, entity_id=NONE)), "Cooperado não encontrado."),
        ("documento de venda inexistente", lambda w: w.s.document_service.create_document(_change(w.document_dto, entity_type=DocumentEntityType.SALE, entity_id=NONE)), "Venda não encontrada."),
        ("documento de operação inexistente", lambda w: w.s.document_service.create_document(_change(w.document_dto, entity_type=DocumentEntityType.COMMERCIAL_OPERATION, entity_id=NONE)), "Operação comercial não encontrada."),
        ("documento vencido antes de emitido", lambda w: w.s.document_service.create_document(_change(w.document_dto, issue_date=DAY, expires_on=date(2026, 1, 1))), "A data de validade não pode ser anterior à data de emissão."),
        ("impureza acima de 100", lambda w: w.s.quality_inspection_service.record_inspection(_change(w.inspection_dto, impurity_pct=D("101"))), "A impureza (%) deve estar entre 0,00 e 100,00."),
        ("amostra zero", lambda w: w.s.quality_inspection_service.record_inspection(_change(w.inspection_dto, sample_quantity=D("0"))), "A quantidade de amostra deve ser maior que zero."),
        ("inspeção de produto inexistente", lambda w: w.s.quality_inspection_service.record_inspection(_change(w.inspection_dto, product_id=NONE)), "Produto não encontrado para inspeção de qualidade."),
        ("parecer de inspeção inexistente", lambda w: w.s.quality_inspection_service.update_verdict(NONE, "APPROVED"), "Inspeção de qualidade não encontrada."),
        ("conciliar sem lançamento", lambda w: w.s.bank_reconciliation_service.reconcile_entry(NONE), "Selecione um lançamento financeiro ou baixa de título para conciliar."),
        ("conciliar extrato inexistente", lambda w: w.s.bank_reconciliation_service.reconcile_entry(NONE, transaction_id=NONE), "Lançamento de extrato não encontrado."),
        ("sugestão para extrato inexistente", lambda w: w.s.bank_reconciliation_service.suggest_matches(NONE), "Lançamento de extrato não encontrado."),
        ("ignorar extrato sem motivo", lambda w: w.s.bank_reconciliation_service.ignore_entry(NONE, "x"), "Informe uma justificativa com pelo menos 3 caracteres para ignorar o i"),
        ("ignorar extrato inexistente", lambda w: w.s.bank_reconciliation_service.ignore_entry(NONE, "Tarifa"), "Lançamento de extrato não encontrado."),
        ("desfazer extrato inexistente", lambda w: w.s.bank_reconciliation_service.unmatch_entry(NONE, "Errado"), "Lançamento de extrato não encontrado."),
    ],
}


# "20.000 kg" ou "R$ 999.00": ponto como vírgula decimal. "1.500,0 kg" é o formato certo.
RAW_NUMBER = re.compile(r"(?<![\d.,])\d+\.\d{2,3}(?![\d.,]*\d)(?= ?(kg|sc|un|t|\)|%|$))|R\$ ?\d+\.\d{2}(?!\d)")


@pytest.mark.parametrize("group", sorted(CASES))
def test_refused_command_explains_and_writes_nothing(w, group):
    before = _counts()
    problems = []
    for name, command, expected in CASES[group]:
        try:
            result = command(w)
        except CooperaDomainError as exc:
            if not expected or expected not in str(exc):
                problems.append(f"{name}|{exc!s}")
            if RAW_NUMBER.search(str(exc)):
                problems.append(f"{name}|NÚMERO CRU {exc!s}")
        except Exception as exc:  # erro técnico no lugar da mensagem
            problems.append(f"{name}|ERRO {type(exc).__name__}: {str(exc)[:200]}")
        else:
            problems.append(f"{name}|ACEITO {result!r:.100}")
        after = _counts()
        if after != before:
            problems.append(f"{name}|GRAVOU { {k: after[k] - before[k] for k in after if after[k] != before[k]} }")
            before = after
    assert problems == []
