# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Rótulos em português dos códigos de domínio, numa só fonte (decisão D1, 5/12/2026).

São os textos que as listas do programa já mostravam, antes espalhados em cada DTO ou tela.
As listas, a tela de recebimentos, o extrato do estoque, o lançamento financeiro e a planilha de
relançamento da sincronização usam este módulo. Código sem rótulo aparece como está.

As caixas de escolha de alguns diálogos (comprador, custo, ajuste de estoque) usam textos mais
longos para ajudar na escolha e não foram trocadas.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from coopera.utils.formatting import format_currency

TRANSACTION_TYPE_LABELS: Mapping[str, str] = {"ENTRADA": "Entrada", "SAIDA": "Saída"}
REFUND_TYPE_LABELS: Mapping[str, str] = {"ENTRADA": "Estorno (entrada)", "SAIDA": "Estorno (saída)"}
CATEGORY_TYPE_LABELS: Mapping[str, str] = {"ENTRADA": "Receita (Entrada)", "SAIDA": "Despesa (Saída)"}
PAYMENT_METHOD_LABELS: Mapping[str, str] = {
    "DINHEIRO": "Dinheiro", "PIX": "Pix", "TRANSFERENCIA": "Transferência", "CHEQUE": "Cheque",
    "BOLETO": "Boleto", "CARTAO": "Cartão", "OUTRO": "Outro",
}
BUYER_TYPE_LABELS: Mapping[str, str] = {
    "INSTITUCIONAL": "Institucional (PAA/PNAE)", "PUBLICO": "Público", "AGROINDUSTRIA": "Agroindústria",
    "DISTRIBUIDOR": "Distribuidor", "MERCADO": "Mercado", "ATACADISTA": "Atacadista", "FEIRANTE": "Feirante",
    "INDUSTRIA_ALIMENTOS": "Indústria Alimentícia", "INDUSTRIA_COSMETICOS": "Indústria de Cosméticos",
    "OUTRO_PRIVADO": "Privado / Outros",
}
SALE_STATUS_LABELS: Mapping[str, str] = {"DRAFT": "Rascunho", "CONFIRMED": "Confirmada", "CANCELLED": "Cancelada"}
PAYMENT_STATUS_LABELS: Mapping[str, str] = {
    "PENDING": "Aguardando", "PARTIALLY_PAID": "Pago Parcialmente", "PAID": "Liquidado",
    "OVERDUE": "Em Atraso", "CANCELLED": "Cancelado",
}
MOVEMENT_TYPE_LABELS: Mapping[str, str] = {
    "ENTRY_PRODUCTION": "Entrada de Produção",
    "ENTRY_RECEIVING_CUSTODY": "Recebimento em Custódia",
    "ENTRY_CUSTODY_RELEASE": "Liberação de Custódia (Entrada Próprio)",
    "ENTRY_INVENTORY_ADJUSTMENT": "Ajuste de Entrada",
    "ENTRY_SALE_REVERSAL": "Estorno de Venda",
    "ENTRY_SALE_RETURN": "Devolução de Venda",
    "EXIT_SALE": "Saída por Venda",
    "EXIT_CUSTODY_RELEASE": "Liberação de Custódia (Saída Custódia)",
    "EXIT_RECEIVING_REVERSAL": "Estorno de Recebimento",
    "EXIT_LOSS": "Perda / Quebra",
    "EXIT_INVENTORY_ADJUSTMENT": "Ajuste de Saída",
}
MOVEMENT_REFERENCE_LABELS: Mapping[str, str] = {
    "MANUAL_ADJUSTMENT": "Lançamento manual",
    "SALE": "Venda",
    "SALE_DELIVERY": "Entrega parcial de venda",
    "SALE_RETURN": "Devolução de venda",
    "SALE_REJECTION": "Retorno de quantidade recusada",
    "SALE_REVERSAL": "Cancelamento de venda",
    "RECEIVING": "Recebimento em custódia",
    "RECEIVING_REVERSAL": "Estorno de recebimento",
    "CUSTODY_AUTHORIZATION": "Autorização comercial de custódia",
    "CUSTODY_AUTHORIZATION_REVOKE": "Revogação de autorização de custódia",
    "PHYSICAL_COUNT": "Contagem física guiada",
}
CUSTODY_REGIME_LABELS: Mapping[str, str] = {"OWN": "Próprio", "CUSTODY": "Custódia"}
TITLE_TYPE_LABELS: Mapping[str, str] = {"RECEIVABLE": "A Receber", "PAYABLE": "A Pagar"}
TITLE_STATUS_LABELS: Mapping[str, str] = {
    "OPEN": "Em Aberto",
    "PARTIALLY_SETTLED": "Baixado Parcialmente",
    "SETTLED": "Liquidado",
    "CANCELLED": "Cancelado",
}
PRICE_FIXATION_STATUS_LABELS: Mapping[str, str] = {
    "CONFIRMED": "Confirmada",
    "CANCELLED": "Cancelada",
}
TITLE_ORIGIN_LABELS: Mapping[str, str] = {
    "SALE": "Venda",
    "MEMBER_SETTLEMENT": "Acerto com Cooperado",
    "CONTRIBUTION": "Contribuição Operacional",
    "SUPPLIER_PURCHASE": "Compra de Fornecedor",
    "MANUAL": "Lançamento Manual",
}
COMMERCIAL_MODALITY_LABELS: Mapping[str, str] = {
    "COOP_LED": "Comercialização pela Cooperativa",
    "MEDIATED_DIRECT": "Negociação Mediada (Entrega Direta)",
    "PRIVATE_MEMBER": "Venda Particular do Cooperado",
}
CONTRIBUTION_STATE_LABELS: Mapping[str, str] = {
    "UNCONFIGURED": "Não configurada",
    "EXEMPT_ZERO": "Isenta (0,00%)",
    "CONFIGURED_RATE": "Percentual configurado",
}
CONTRIBUTION_STATUS_LABELS: Mapping[str, str] = {
    "PENDING_PRICE": "Pendente de preço",
    "CALCULATED": "Calculada",
    "RECOGNIZED": "Reconhecida",
    "RETAINED": "Retida",
    "PAID": "Paga",
    "CANCELLED": "Cancelada",
}
CUSTODY_AUTHORIZATION_STATUS_LABELS: Mapping[str, str] = {
    "ACTIVE": "Ativa",
    "REVOKED": "Revogada",
}
STOCK_RESERVATION_STATUS_LABELS: Mapping[str, str] = {
    "ACTIVE": "Ativa",
    "CONSUMED": "Consumida",
    "RELEASED": "Liberada",
    "EXPIRED": "Expirada",
}
REJECTION_DESTINATION_LABELS: Mapping[str, str] = {
    "PENDING": "Aguardando destinação",
    "RETURNED_TO_STOCK": "Devolvido ao estoque",
    "LOSS_OR_DISCARD": "Perda ou descarte",
    "DESTINED": "Destinação registrada",
}
SALE_DELIVERY_TYPE_LABELS: Mapping[str, str] = {
    "DELIVERY": "Entrega",
    "RETURN": "Devolução",
}
COST_CATEGORY_LABELS: Mapping[str, str] = {
    "INPUTS": "Insumos", "PACKAGING": "Embalagens", "TRANSPORT": "Transporte", "LABOR": "Mão de Obra",
    "OTHER_DIRECT": "Outros Diretos", "INDIRECT": "Custo Indireto",
}
ALLOCATION_METHOD_LABELS: Mapping[str, str] = {"DIRECT": "Direto", "PROPORTIONAL": "Proporcional (Rateio)"}
RECEIVING_STATUS_LABELS: Mapping[str, str] = {
    "PENDING": "A conferir", "ACCEPTED": "Aceito", "PARTIALLY_ACCEPTED": "Aceito em parte",
    "REJECTED": "Recusado", "REVERSED": "Estornado",
}
MEASUREMENT_MODE_LABELS: Mapping[str, str] = {"WEIGHED": "Pesagem com tara", "DIRECT": "Medição direta"}

# Campo do lançamento sincronizado → rótulos. ``None`` vale para qualquer tipo de registro; campos
# que mudam de sentido conforme o registro (``status``, ``category``) só valem com o tipo.
# Inc 208: tipos de baixa do livro de vendas (saldo atestado chega no Inc 210).
SALE_PAYMENT_KIND_LABELS: Mapping[str, str] = {"PAYMENT": "Recebimento", "ATTESTED": "Saldo atestado"}
# Inc 210: origem informada ao atestar o saldo de parcelas antigas (decisão D5).
ATTESTATION_ORIGIN_LABELS: Mapping[str, str] = {
    "RECEIPT": "Comprovantes",
    "CASH": "Lançamentos de caixa",
    "OTHER": "Outra origem",
}
# Inc 209: decisão da conferência de possível duplicidade.
SALE_PAYMENT_REVIEW_LABELS: Mapping[str, str] = {"DISTINCT": "Conferido: são pagamentos diferentes"}

CONTRACT_STATUS_LABELS: Mapping[str, str] = {
    "PROPOSAL": "Proposta",
    "ACTIVE": "Ativo",
    "FULFILLED": "Cumprido",
    "CANCELLED": "Cancelado",
}
DOCUMENT_ENTITY_LABELS: Mapping[str, str] = {
    "MEMBER": "Cooperado",
    "SALE": "Venda",
    "COMMERCIAL_OPERATION": "Op. Comercial",
    "COOPERATIVE": "Cooperativa",
}
DOCUMENT_STATUS_LABELS: Mapping[str, str] = {
    "PENDING": "Pendente",
    "PRESENTED": "Apresentado",
    "VALIDATED": "Validado",
    "EXPIRED": "Vencido",
    "WAIVED": "Dispensado",
}
LOGISTICS_DIRECTION_LABELS: Mapping[str, str] = {"COLLECTION": "Coleta", "DISPATCH": "Expedição"}
LOGISTICS_STATUS_LABELS: Mapping[str, str] = {
    "SCHEDULED": "Agendada",
    "IN_PROGRESS": "Em andamento",
    "COMPLETED": "Concluída",
    "CANCELLED": "Cancelada",
}
QUALITY_VERDICT_LABELS: Mapping[str, str] = {
    "PENDING": "Aguardando",
    "APPROVED": "Aprovado",
    "CONDITIONAL": "Condicional",
    "REJECTED": "Reprovado",
}
BANK_RECONCILIATION_STATUS_LABELS: Mapping[str, str] = {
    "UNMATCHED": "Pendente",
    "MATCHED": "Conciliado",
    "IGNORED": "Ignorado",
}
SUPPLY_COMMITMENT_STATUS_LABELS: Mapping[str, str] = {
    "PLANNED": "Prevista",
    "DELIVERED": "Entregue",
    "CANCELLED": "Cancelada",
}
BANK_DIRECTION_LABELS: Mapping[str, str] = {"CREDIT": "Crédito", "DEBIT": "Débito"}

SYNC_FIELD_LABELS: Mapping[tuple[str | None, str], Mapping[str, str]] = {
    ("FinancialTransaction", "transaction_type"): TRANSACTION_TYPE_LABELS,
    ("FinancialCategory", "category_type"): CATEGORY_TYPE_LABELS,
    (None, "payment_method"): PAYMENT_METHOD_LABELS,
    ("SalePayment", "kind"): SALE_PAYMENT_KIND_LABELS,
    ("SalePaymentReview", "decision"): SALE_PAYMENT_REVIEW_LABELS,
    (None, "buyer_type"): BUYER_TYPE_LABELS,
    ("Sale", "status"): SALE_STATUS_LABELS,
    (None, "payment_status"): PAYMENT_STATUS_LABELS,
    (None, "movement_type"): MOVEMENT_TYPE_LABELS,
    (None, "custody_regime"): CUSTODY_REGIME_LABELS,
    ("InventoryMovement", "reference_type"): MOVEMENT_REFERENCE_LABELS,
    ("ProductionCost", "category"): COST_CATEGORY_LABELS,
    (None, "allocation_method"): ALLOCATION_METHOD_LABELS,
    ("Receiving", "status"): RECEIVING_STATUS_LABELS,
    (None, "measurement_mode"): MEASUREMENT_MODE_LABELS,
}


def code_value(code: Any) -> str:
    """Texto do código, seja enum ou texto."""
    return str(code.value if hasattr(code, "value") else code)


def label(labels: Mapping[str, str], code: Any) -> str:
    """Rótulo do código, ou o próprio código quando não há rótulo."""
    value = code_value(code)
    return labels.get(value, value)


def all_code_labels() -> dict[str, str]:
    """Todos os códigos deste módulo num só mapa, para textos que não sabem de que campo vieram."""
    merged: dict[str, str] = {}
    for name, labels in globals().items():
        if name.endswith("_LABELS") and labels is not SYNC_FIELD_LABELS:
            merged.update({code_value(code): text for code, text in labels.items()})
    return merged


def sync_field_label(entity_type: str | None, field: str, code: Any) -> str | None:
    """Rótulo de um código de campo sincronizado, ou ``None`` se o campo não é de código."""
    labels = SYNC_FIELD_LABELS.get((entity_type, field)) or SYNC_FIELD_LABELS.get((None, field))
    return label(labels, code) if labels is not None else None


def sale_payment_alert(flags: tuple[str, ...], overpaid: Any = None) -> str | None:
    """Texto pt-BR dos alertas de conferência de uma venda (Inc 209), ou None sem alertas."""
    texts = []
    if "CANCELLED_WITH_PAYMENT" in flags:
        texts.append("Venda cancelada com recebimento registrado — estorne a baixa em \"Baixas\"")
    if "OVERPAID" in flags:
        texts.append(f"Recebido a mais: {format_currency(overpaid)} — conferir")
    if "POSSIBLE_DUPLICATE" in flags:
        texts.append("Possível duplicidade — conferir")
    if "DUPLICATE_REVERSAL" in flags:
        texts.append('Baixa estornada mais de uma vez — compense em "Baixas"')
    if "LEGACY_UNVERIFIED" in flags:
        texts.append("Parcelas antigas sem saldo confirmado — atestar o recebido")
    if "DUPLICATE_ATTESTATION" in flags:
        texts.append("Saldo atestado mais de uma vez — estorne um dos atestados")
    return "; ".join(texts) or None
