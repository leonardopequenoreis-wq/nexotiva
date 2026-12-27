# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Planilhas legíveis do recomeço e da readesão, para conferir e relançar à mão.

Decisão do responsável pelo produto (5/12/2026, "Sim, faça a planilha"): situação e operação em
português, data na hora local, nome e conteúdo em colunas próprias, sem JSON. As colunas de
suporte (identidades, sequência, identificador do registro) ficam no fim, para rastrear o
lançamento no histórico de sincronização, que continua guardado na base e no backup.

Todo texto passa pela proteção contra fórmulas de planilha (CWE-1236): nomes e observações vêm de
digitação e de outras estações.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application import code_labels
from coopera.application.dtos import audit_entity_label
from coopera.application.export_service import _sanitize_spreadsheet_text
from coopera.domain.stock_notes import without_owner_id
from coopera.infrastructure.database.models import (
    BuyerModel,
    FinancialCategoryModel,
    MemberModel,
    ProductionOriginModel,
    ProductModel,
    SaleModel,
    SyncPeerModel,
    UserModel,
)
from coopera.utils import formatting

SITUATION_LABELS = {
    "NAO_CHEGOU_A_PRINCIPAL": "Não chegou à estação principal",
    "PRINCIPAL_TEM_OUTRA_VERSAO": "A estação principal tem outra versão deste registro",
    "NAO_VALE_NA_PRINCIPAL": "A estação principal recebeu, mas não está valendo lá (por exemplo, cadastro repetido)",
    "ESPERA_DECISAO_NA_PRINCIPAL": "Já está na estação principal, à espera de uma decisão: não lance de novo",
    "ESPERAVA_DECISAO_AQUI": "Recebido aqui e à espera de uma decisão; a estação principal não tem mais",
    "NAO_VALIA_AQUI": "Recebido aqui e não valia (recusado ou substituído); a estação principal também não tem",
    "REGISTRO_NAO_ESTA_NA_PRINCIPAL": "Registro como está nesta estação; a estação principal não o tem assim",
}
OPERATION_LABELS = {"CREATE": "Criação", "UPDATE": "Alteração", "DELETE": "Exclusão"}

COMMON_COLUMNS = (
    "O que é", "Operação", "Data do lançamento (hora local)", "Resumo", "Detalhes", "Estação de origem",
)
SUPPORT_COLUMNS = (
    "Identidade da estação de origem (suporte)", "Sequência (suporte)", "Identificador do registro (suporte)",
)
REJOIN_COLUMNS = ("Situação", *COMMON_COLUMNS, *SUPPORT_COLUMNS)
ROTATION_COLUMNS = (*COMMON_COLUMNS, "Devolvido por", *SUPPORT_COLUMNS, "Identidade de quem devolveu (suporte)")

# Campos técnicos que não ajudam a relançar (continuam no histórico de sincronização).
HIDDEN_FIELDS = {
    "id", "version", "created_at", "updated_at", "deleted_at", "proposal_command_id", "proposal_digest",
    "decision_command_id", "decision_base_version", "reverse_command_id", "reversal_base_version",
    "reference_id", "financial_transaction_id", "previous_receipt_id", "receiving_id",
}
SUMMARY_FIELDS = ("name", "description", "product_name", "member_name")
MONEY_FIELDS = {"amount", "total_amount", "paid_amount", "unit_price", "subtotal", "total_value", "unit_cost", "total_cost"}
QUANTITY_FIELDS = {"quantity", "gross_quantity", "tare_quantity", "net_quantity", "accepted_quantity"}
FIELD_LABELS = {
    "name": "Nome", "internal_code": "Código interno", "cpf": "CPF", "phone": "Telefone", "address": "Endereço",
    "community": "Comunidade", "admission_date": "Data de admissão", "is_active": "Ativo", "notes": "Observações",
    "code": "Código", "category": "Categoria", "default_unit": "Unidade padrão", "member_id": "Cooperado",
    "description": "Descrição", "origin_id": "Origem", "product_id": "Produto", "member_name": "Cooperado (nome)",
    "origin_description": "Origem (descrição)", "product_name": "Produto (nome)", "unit": "Unidade",
    "occurred_on": "Data", "measurement_mode": "Forma de medir", "status": "Situação do registro",
    "gross_quantity": "Peso bruto", "tare_quantity": "Tara", "net_quantity": "Peso líquido",
    "accepted_quantity": "Quantidade aceita", "collected_by_id": "Coletado por", "decision_by": "Decidido por",
    "decision_at": "Decidido em", "decision_reason": "Motivo da decisão", "reversed_by": "Estornado por",
    "reversed_at": "Estornado em", "reversal_reason": "Motivo do estorno", "production_date": "Data da produção",
    "quantity": "Quantidade", "lot_or_location": "Lote ou local", "unit_price": "Preço unitário",
    "total_value": "Valor total", "buyer_type": "Tipo de comprador", "document": "Documento", "email": "E-mail",
    "paid_amount": "Valor recebido", "installment_count": "Parcelas recebidas",
    "last_payment_id": "Identificador da última baixa",
    "payment_date": "Data do recebimento", "kind": "Tipo de baixa",
    "financial_transaction_id": "Lançamento de caixa", "recorded_by": "Registrada por",
    "payment_id": "Baixa estornada", "reversal_date": "Data do estorno", "reason": "Motivo",
    "receipt_reference": "Comprovante", "first_payment_id": "Primeira baixa",
    "second_payment_id": "Segunda baixa", "decision": "Decisão", "reviewed_by": "Conferida por",
    "buyer_id": "Comprador", "sale_date": "Data da venda", "payment_status": "Situação do pagamento",
    "total_amount": "Valor total", "sale_id": "Venda", "subtotal": "Subtotal",
    "allocation_method": "Forma de rateio", "amount": "Valor", "cost_date": "Data do custo",
    "category_type": "Tipo de categoria", "transaction_date": "Data do lançamento",
    "transaction_type": "Tipo de lançamento", "category_id": "Categoria", "payment_method": "Forma de pagamento",
    "movement_type": "Tipo de movimento", "unit_cost": "Custo unitário", "total_cost": "Custo total",
    "reference_type": "Referência", "movement_date": "Data do movimento", "batch_or_lot": "Lote",
    "responsible_user": "Responsável", "custody_regime": "De quem é o produto",
}
# Identificadores de outros cadastros mostrados pelo nome, quando esta base conhece o cadastro.
REFERENCE_MODELS = {
    "member_id": (MemberModel, "name"), "product_id": (ProductModel, "name"), "buyer_id": (BuyerModel, "name"),
    "category_id": (FinancialCategoryModel, "name"), "origin_id": (ProductionOriginModel, "description"),
}
# Também trocados por nome, com regra própria (incremento 60): operador pelo nome completo e venda
# pelo comprador e data.
REFERENCE_FIELDS = frozenset({*REFERENCE_MODELS, "collected_by_id", "sale_id"})
UNKNOWN_REFERENCE_TEXT = {
    "collected_by_id": "operador não cadastrado nesta estação ({value})",
    "sale_id": "venda não encontrada nesta estação ({value})",
}
# Nome gravado no próprio lançamento ao lado do identificador do cadastro: um campo só, com o nome
# gravado; o nome de hoje só aparece se o cadastro mudou de nome (incremento 60).
RECORDED_NAMES = {"member_id": "member_name", "origin_id": "origin_description", "product_id": "product_name"}
# Cadastros que outras linhas da mesma planilha podem citar: (campo que os cita, atributo do nome).
LEARNABLE_ENTITIES = {
    "Member": ("member_id", "name"), "Product": ("product_id", "name"), "Buyer": ("buyer_id", "name"),
    "FinancialCategory": ("category_id", "name"), "ProductionOrigin": ("origin_id", "description"),
}
# Datas de calendário gravadas como data e hora (meia-noite, sem fuso): o lançamento sincronizado
# as leva marcadas como UTC, mas não são um instante. Mostradas como a tela mostra (só a data
# gravada, sem converter para a hora local), para não voltar um dia (incremento 53).
CALENDAR_DATETIME_FIELDS = frozenset({"sale_date"})
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def _text(value: Any) -> str:
    return _sanitize_spreadsheet_text(value)


def local_datetime_text(value: datetime | str | None) -> str:
    """Horário gravado em UTC mostrado na hora local (``dd/mm/aaaa hh:mm``); vazio se não houver."""
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    return formatting.format_local_datetime(value, "%d/%m/%Y %H:%M")


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _reference_text(field: str, value: Any, resolve: Callable[[str, Any], str | None], recorded: Any) -> str:
    """Cadastro citado: o nome gravado no lançamento (com o de hoje, se mudou) ou o nome desta base."""
    name = resolve(field, value)
    if recorded not in (None, ""):
        recorded = str(recorded)
        return recorded if name in (None, recorded) else f"{recorded} (hoje: {name})"
    if name:
        return name
    return UNKNOWN_REFERENCE_TEXT.get(field, "{value}").format(value=value)


def field_value_text(field: str, value: Any, resolve: Callable[[str, Any], str | None],
                entity_type: str | None = None, recorded: Any = None) -> str:
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    if isinstance(value, str) and (coded := code_labels.sync_field_label(entity_type, field, value)) is not None:
        return coded
    if field in REFERENCE_FIELDS:
        return _reference_text(field, value, resolve, recorded)
    if field in MONEY_FIELDS and (number := _decimal(value)) is not None:
        return formatting.format_currency(number)
    if field in QUANTITY_FIELDS and (number := _decimal(value)) is not None:
        return formatting.format_quantity(number)
    if isinstance(value, str) and _ISO_DATE.match(value):
        return date.fromisoformat(value).strftime("%d/%m/%Y")
    if field in CALENDAR_DATETIME_FIELDS and isinstance(value, str) and _ISO_DATETIME.match(value):
        return formatting.format_date(value)
    if isinstance(value, str) and _ISO_DATETIME.match(value):
        return local_datetime_text(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return without_owner_id(str(value)) if field == "notes" else str(value)


def describe_payload(
    payload: Mapping[str, Any] | str | None, resolve: Callable[[str, Any], str | None] = lambda _f, _v: None,
    *, entity_type: str | None = None,
) -> tuple[str, str]:
    """``(resumo, detalhes)`` de um lançamento: o nome ou a descrição e os campos como "Campo: valor".

    Campos vazios e técnicos ficam de fora; campos desconhecidos aparecem com o nome original.
    Códigos aparecem com o rótulo das listas do programa (``code_labels``), conforme o tipo do
    registro (decisão D1); código sem rótulo aparece como está.
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return "", payload
    if not isinstance(payload, Mapping):
        return "", ""
    summary = next((str(payload[f]) for f in SUMMARY_FIELDS if payload.get(f) not in (None, "")), "")
    parts = []
    order = {field: index for index, field in enumerate(FIELD_LABELS)}
    # O nome gravado vai junto do identificador; sozinho (sem identificador) continua aparecendo.
    merged = {name for ref, name in RECORDED_NAMES.items() if payload.get(ref) not in (None, "")}
    for field in sorted(payload, key=lambda f: (f not in order, order.get(f, 0), f)):
        value = payload[field]
        if field in HIDDEN_FIELDS or field in merged or value is None or value == "":
            continue
        recorded = payload.get(RECORDED_NAMES[field]) if field in RECORDED_NAMES else None
        parts.append(f"{FIELD_LABELS.get(field, field)}: {field_value_text(field, value, resolve, entity_type, recorded)}")
    return summary, "; ".join(parts)


class NameBook:
    """Nomes de estações e de cadastros vistos por esta base, para trocar identificadores por nomes."""

    def __init__(self, session: Session, local_device_id: str, extra_devices: Mapping[str, str] | None = None):
        self._session = session
        self._devices = {peer.peer_id: peer.device_name for peer in session.scalars(select(SyncPeerModel))}
        self._devices.update(extra_devices or {})
        self._devices[local_device_id] = "Esta estação"
        self._cache: dict[tuple[str, str], str | None] = {}
        # Cadastros e vendas vistos nas linhas da própria planilha (lançados só na outra estação).
        self._learned: dict[tuple[str, str], str] = {}
        self._learned_sales: dict[str, Mapping[str, Any]] = {}

    def device(self, device_id: str) -> str:
        return self._devices.get(device_id, device_id)

    def learn(self, entity_type: str, entity_id: Any, payload: Mapping[str, Any] | str | None) -> None:
        """Guarda o nome de um cadastro (ou a venda) de uma linha, para as linhas que o citam."""
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                return
        if not isinstance(payload, Mapping):
            return
        if entity_type == "Sale":
            self._learned_sales[str(entity_id)] = payload
        elif entity_type in LEARNABLE_ENTITIES:
            field, attr = LEARNABLE_ENTITIES[entity_type]
            if payload.get(attr) not in (None, ""):
                self._learned[(field, str(entity_id))] = str(payload[attr])

    def reference(self, field: str, value: Any) -> str | None:
        """Nome do cadastro citado: primeiro nesta base, depois nas linhas da planilha; ``None`` se nenhum."""
        key = (field, str(value))
        if key not in self._cache:
            self._cache[key] = self._lookup(field, str(value)) or self._learned.get(key)
        return self._cache[key]

    def _lookup(self, field: str, value: str) -> str | None:
        if field == "sale_id":
            sale = self._session.get(SaleModel, value)
            if sale is not None:
                return _sale_label(self.reference("buyer_id", sale.buyer_id), sale.sale_date)
            learned = self._learned_sales.get(value)
            if learned is None:
                return None
            buyer_id = learned.get("buyer_id")
            return _sale_label(self.reference("buyer_id", buyer_id) if buyer_id else None, learned.get("sale_date"))
        if field == "collected_by_id":
            user = self._session.get(UserModel, value)
            return (user.full_name or user.username) if user is not None else None
        model, attr = REFERENCE_MODELS[field]
        row = self._session.get(model, value)
        name = getattr(row, attr, None) if row is not None else None
        return f"{name}" if name else None


def _sale_label(buyer_name: str | None, sale_date: Any) -> str:
    """Venda citada por um item: "comprador, data" (data de calendário, sem converter fuso)."""
    return ", ".join(part for part in (buyer_name or "comprador não identificado",
                                       formatting.format_date(sale_date)) if part)


def _common(names: NameBook, *, entity_type: str, operation: str, created_at: datetime | str | None,
            payload: Mapping[str, Any] | str | None, origin: str) -> list[str]:
    summary, details = describe_payload(payload, names.reference, entity_type=entity_type)
    return [
        _text(audit_entity_label(entity_type)), _text(OPERATION_LABELS.get(operation, operation)),
        _text(local_datetime_text(created_at)), _text(summary), _text(details), _text(names.device(origin)),
    ]


def rejoin_rows(names: NameBook, items: Iterable[Any]) -> list[list[str]]:
    """Linhas da planilha da readesão (itens com os campos de ``LocalOnlyEvent``)."""
    items = list(items)
    for item in items:
        names.learn(item.entity_type, item.entity_id, item.payload_json)
    return [[
        _text(SITUATION_LABELS.get(item.situation, item.situation)),
        *_common(names, entity_type=item.entity_type, operation=item.operation, created_at=item.created_at_utc,
                 payload=item.payload_json, origin=item.origin_device_id),
        _text(item.origin_device_id), str(item.sequence or ""), _text(item.entity_id),
    ] for item in items]


def rotation_rows(names: NameBook, versions: Iterable[Any]) -> list[list[str]]:
    """Linhas da planilha das versões descartadas no recomeço (itens ``DiscardedVersion``)."""
    versions = list(versions)
    for item in versions:
        names.learn(item.event.entity_type, item.event.entity_id, item.event.payload)
    rows = []
    for item in versions:
        event = item.event
        operation = getattr(event.operation, "value", str(event.operation))
        rows.append([
            *_common(names, entity_type=event.entity_type, operation=operation, created_at=event.created_at_utc,
                     payload=event.payload, origin=event.origin_device_id),
            _text(names.device(item.returned_by)), _text(event.origin_device_id), str(event.sequence),
            _text(event.entity_id), _text(item.returned_by),
        ])
    return rows
