# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Diálogo de visualização detalhada de um evento da trilha de auditoria."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from coopera.application import code_labels
from coopera.application.dtos import AuditLogDTO
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.responsive_layout import make_dialog_scrollable
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import format_currency, format_local_datetime, format_quantity

_AUDIT_FIELD_LABELS: dict[str, str] = {
    "name": "Nome",
    "full_name": "Nome completo",
    "community": "Comunidade",
    "phone": "Telefone",
    "address": "Endereço",
    "internal_code": "Código interno",
    "code": "Código",
    "category": "Categoria",
    "default_unit": "Unidade padrão",
    "unit": "Unidade",
    "quantity": "Quantidade",
    "previous_quantity": "Quantidade anterior",
    "unit_price": "Preço unitário",
    "total_value": "Valor total",
    "total_amount": "Valor total",
    "gross_amount": "Valor bruto",
    "net_amount": "Valor líquido",
    "amount": "Valor",
    "computed_amount": "Valor apurado",
    "description": "Descrição",
    "notes": "Observações",
    "reason": "Motivo",
    "status": "Situação",
    "is_active": "Situação",
    "modality": "Modalidade",
    "buyer_name": "Comprador",
    "product_name": "Produto",
    "member_name": "Cooperado",
    "transaction_type": "Tipo de lançamento",
    "payment_method": "Forma de pagamento",
    "movement_type": "Tipo de movimentação",
    "allocation_method": "Método de rateio",
    "operation_date": "Data da operação",
    "sale_date": "Data da venda",
    "production_date": "Data da produção",
    "transaction_date": "Data do lançamento",
    "cost_date": "Data do custo",
    "due_date": "Vencimento",
    "username": "Operador",
    "role": "Perfil",
    "event": "Evento",
    "peer_id": "Estação",
    "device_name": "Estação",
    "hub_device_name": "Estação principal",
    "spoke_device_name": "Estação",
    "policy_state": "Política",
    "rate_percent": "Percentual",
    "applied_rate_percent": "Percentual aplicado",
    "contribution_status": "Situação da contribuição",
    "contribution_policy_state": "Política de contribuição",
    "contribution_amount": "Valor da contribuição",
    "net_member_amount": "Valor líquido do cooperado",
    "gross_value": "Valor bruto",
    "net_value": "Valor líquido",
    "type": "Tipo",
    "previous_payment_status": "Situação de pagamento anterior",
    "payment_status": "Situação de pagamento",
    "new_payment_status": "Nova situação de pagamento",
    "buyer": "Comprador",
    "verdict": "Parecer",
    "grade_or_class": "Classificação / grau",
    "moisture_pct": "Umidade (%)",
    "impurity_pct": "Impureza (%)",
    "gross_weight": "Peso bruto",
    "tare_weight": "Tara",
    "net_weight": "Peso líquido",
    "accepted_quantity": "Quantidade aceita",
    "rejected_quantity": "Quantidade recusada",
    "origin_name": "Origem",
    "origin_type": "Tipo de origem",
    "receiving_status": "Situação do recebimento",
    "inspection_date": "Data da inspeção",
    "delivery_date": "Data da entrega",
    "reference": "Referência",
    "source": "Origem",
    "target": "Destino",
    "backup_file": "Arquivo de cópia",
    "restore_source": "Origem da restauração",
    "items_count": "Itens",
    "total_items": "Total de itens",
    "old_status": "Situação anterior",
    "new_status": "Nova situação",
    "members_count": "Cooperados",
    "events_count": "Lançamentos",
    "backup_path": "Arquivo de cópia",
    "file_path": "Arquivo",
    "filename": "Arquivo",
    "file_size": "Tamanho",
    "sha256": "Assinatura SHA-256",
    "members": "Cooperados",
    "detalhes": "Detalhes",
    "changes": "O que mudou",
    "operation": "Operação",
    "member": "Cooperado",
    "product": "Produto",
    "lot_or_location": "Origem / SAF / talhão",
    "personal_notes": "Observações",
    "admission_date": "Data de ingresso",
    "document": "CPF/CNPJ",
    "email": "E-mail",
    "action": "Ação",
    "actual_quantity": "Quantidade realizada",
    "added_quantity": "Quantidade acrescentada",
    "attested_amount": "Valor confirmado",
    "backup_date": "Data da cópia",
    "base_amount": "Base de cálculo",
    "buyer_id": "Identificador do comprador",
    "city": "Cidade",
    "cnpj": "CNPJ",
    "committed_quantity": "Quantidade comprometida",
    "contract_code": "Código do contrato",
    "contract_id": "Identificador do contrato",
    "contract_status": "Situação do contrato",
    "cooperative_segment": "Segmento da cooperativa",
    "count_date": "Data da contagem",
    "decision": "Decisão",
    "delivered_quantity": "Quantidade entregue",
    "delivery_type": "Tipo",
    "destination": "Destino",
    "direction": "Sentido",
    "doc_type": "Tipo de documento",
    "document_reference": "Documento de referência",
    "effective_from": "Vale desde",
    "effective_to": "Vale até",
    "enable_bank_reconciliation": "Conciliação bancária",
    "enable_contracts_supply": "Contratos e oferta",
    "enable_custody_fixation": "Fixação de preço",
    "enable_documents": "Documentos",
    "enable_logistics": "Coleta e expedição",
    "enable_quality_inspection": "Laudos de qualidade",
    "entity_type": "Tipo de registro",
    "expected_quantity": "Quantidade prevista",
    "expires_on": "Validade",
    "fixed_quantity": "Quantidade fixada",
    "imported_count": "Lançamentos novos",
    "in_backup": "Na cópia",
    "informed_total": "Total informado",
    "installment": "Parcela",
    "installment_count": "Número de recebimentos",
    "items_checked": "Produtos conferidos",
    "counted_product_ids": "Códigos dos produtos contados",
    "kind": "Tipo",
    "ledger_already": "Já registrado em Baixas",
    "legal_name": "Razão social",
    "linked_entity_type": "Vínculo",
    "linked_to": "Vinculado a",
    "member_id": "Identificador do cooperado",
    "movements_created": "Ajustes gravados",
    "new_delivered_quantity": "Total entregue agora",
    "new_fulfilled_quantity": "Total cumprido agora",
    "new_settled": "Total baixado agora",
    "opened_with_recovery_sheet": "Aberta com a folha",
    "origin": "Origem",
    "origin_verified": "Feita neste computador",
    "original_amount": "Valor original",
    "paid_amount": "Total recebido",
    "paid_on_creation": "Paga ao registrar",
    "payment_id": "Identificador da baixa",
    "payment_recorded_by": "Baixa registrada por",
    "planned_quantity": "Quantidade planejada",
    "previous_sheet": "Folha anterior",
    "previous_status": "Situação anterior",
    "previous_trade_name": "Nome anterior",
    "product_id": "Identificador do produto",
    "receipt_reference": "Comprovante",
    "received_amount": "Valor recebido",
    "reconciliation_status": "Situação da conciliação",
    "recorded_in_finance": "Lançado no caixa",
    "recovery_quarantine": "Itens separados na restauração",
    "recovery_sheet": "Folha de recuperação",
    "reference_type": "Tipo de referência",
    "rejection_code": "Código da recusa",
    "rejection_reason": "Motivo da recusa",
    "retained_amount": "Valor retido",
    "retention_date": "Data da retenção",
    "retention_reversed": "Retenção estornada",
    "reversal_date": "Data do estorno",
    "reversed_amount": "Valor estornado",
    "safety_snapshot": "Cópia de emergência",
    "sale_id": "Identificador da venda",
    "sale_item_id": "Identificador do item da venda",
    "scheduled_date": "Data agendada",
    "schema_version": "Versão do banco",
    "sequence": "Sequência",
    "skipped_duplicates": "Repetidos ignorados",
    "request_digest": "Código de conferência",
    "source_filename": "Arquivo",
    "source_format": "Formato",
    "state": "UF",
    "strategy": "Escolha",
    "target_entity_type": "Tipo de registro",
    "title": "Título",
    "title_id": "Identificador do título",
    "title_type": "Tipo do título",
    "total_parsed": "Lançamentos lidos",
    "trade_name": "Nome da cooperativa",
    "transaction_id": "Identificador do lançamento",
    "user_id": "Identificador do operador",
    "version": "Versão",
    # Sincronização, recuperação e vínculos (teste de 25/12/2026: apareciam em inglês).
    "already_present": "Já estavam na base",
    "already_present_ranges": "Lançamentos que já estavam na base",
    "applied_at_utc": "Aplicado em",
    "applied_other": "Aplicados de outras estações",
    "applied_own_ranges": "Lançamentos próprios aplicados",
    "before": "Antes",
    "after": "Depois",
    "baseline_entities": "Registros na base inicial",
    "baseline_state_hash": "Código de conferência da base inicial",
    "captured_at_utc": "Situação registrada em",
    "categories": "Categorias",
    "challenge_id": "Identificador do pedido",
    "channel_epoch": "Número do vínculo entre as estações",
    "collection_point_id": "Identificador do ponto de coleta",
    "confirmed_peers": "Estações que confirmaram",
    "contract_item_id": "Identificador do item do contrato",
    "count": "Quantidade de registros",
    "counter_after": "Último lançamento numerado depois",
    "counter_before": "Último lançamento numerado antes",
    "dataset_id": "Identificador da base de dados",
    "device_id": "Identidade da estação",
    "discarded_quarantine": "Lançamentos devolvidos que ficaram de fora",
    "discarded_slots": "Lançamentos descartados",
    "discarded_versions": "Versões descartadas",
    "dispensed_peers": "Estações dispensadas de confirmar",
    "divergence_codes": "Diferenças encontradas",
    "divergent_count": "Lançamentos com conteúdo diferente",
    "divergent_ranges": "Lançamentos com conteúdo diferente",
    "during_recovery": "Durante a recuperação",
    "entities_count": "Registros",
    "entity_id": "Identificador do registro",
    "event_id": "Identificador do lançamento",
    "event_ids": "Identificadores dos lançamentos",
    "excluded_divergent": "Diferentes, deixados de fora",
    "financial_transaction_id": "Identificador do lançamento no caixa",
    "freshness": "Resposta ao pedido desta estação",
    "generation_id": "Identificador da rodada de sincronização",
    "sync_generation_id": "Identificador da rodada de sincronização",
    "generation_number": "Rodada de sincronização",
    "generation_status": "Situação da rodada",
    "highest_known_sequence": "Último lançamento conhecido",
    "hub_device_id": "Identificador da estação principal",
    "id": "Identificador",
    "inventory_movement_id": "Identificador do movimento de estoque",
    "issued_at_utc": "Emitido em",
    "join_id": "Identificador da adesão",
    "last_acknowledged": "Último confirmado",
    "last_sent": "Último enviado",
    "last_sent_sequence": "Último enviado",
    "previous_last_sent_sequence": "Último enviado antes",
    "unopened_quarantine_packages": "Cópias devolvidas que não se abrem mais",
    "legacy_sequence": "Numeração da versão antiga",
    "linked_entity_id": "Identificador do registro vinculado",
    "local_counter": "Último lançamento desta estação",
    "local_origin_counter": "Último lançamento desta estação",
    "local_device_id": "Identificador desta estação",
    "matched_title_settlement_id": "Identificador da baixa conciliada",
    "matched_transaction_id": "Identificador do lançamento conciliado",
    "matching_count": "Lançamentos iguais",
    "new_generation_id": "Identificador da nova rodada",
    "new_generation_number": "Nova rodada de sincronização",
    "no_peer_declaration": "Declaração de que não há outra estação",
    "nonce": "Código de uso único",
    "only_local_count": "Só nesta estação",
    "only_remote_count": "Só na outra estação",
    "only_remote_other_origins": "Só na outra estação, feitos em outras",
    "only_remote_other_origins_count": "Só na outra estação, feitos em outras",
    "origin_device_id": "Identificador da estação de origem",
    "origin_frontiers": "Último lançamento de cada estação",
    "other_already_present_count": "De outras estações, já na base",
    "other_divergent": "De outras estações, diferentes",
    "other_recovered": "De outras estações, recuperados",
    "own_created_records": "Registros criados neste computador",
    "own_stock": "Do estoque próprio",
    "package_path": "Arquivo",
    "package_sha256": "Assinatura SHA-256 do arquivo",
    "packages_sha256": "Assinaturas SHA-256 dos arquivos",
    "payable_settlement_id": "Identificador da baixa a pagar",
    "payable_title_id": "Identificador do título a pagar",
    "peer_device_id": "Identificador da outra estação",
    "peer_divergences": "Diferenças por estação",
    "peers_to_rejoin": "Estações que precisam aderir de novo",
    "placed": "Colocados",
    "hub_knowledge": "Lançamentos que a estação principal tinha",
    "previous_device_id": "Identidade anterior da estação",
    "previous_device_ids": "Identidades anteriores da estação",
    "previous_generation_id": "Identificador da rodada anterior",
    "previous_join_id": "Identificador da adesão anterior",
    "previous_local_counter": "Último lançamento desta estação antes",
    "previous_pairing_id": "Identificador do vínculo anterior",
    "previously_revoked_pairing_ids": "Vínculos revogados antes",
    "quarantine_file": "Arquivo separado",
    "quarantine_packages": "Arquivos separados",
    "receiving_id": "Identificador do recebimento",
    "recovered_ranges": "Lançamentos recuperados",
    "reference_id": "Identificador da referência",
    "release_id": "Identificador da liberação",
    "released_by_declaration": "Liberada por declaração",
    "remote_captured_at_utc": "Situação da outra estação em",
    "remote_highest_local_origin_sequence": "Último lançamento desta estação conhecido na outra",
    "repaired": "Refeitos",
    "report_path": "Relatório",
    "report_sha256": "Assinatura SHA-256 do relatório",
    "requester_device_id": "Identificador da estação que pediu",
    "resolution_event_id": "Identificador do lançamento da decisão",
    "resolved_by_event_id": "Resolvido pelo lançamento",
    "restored_at_utc": "Restaurada em",
    "resulting_version": "Versão resultante",
    "reversal_id": "Identificador do estorno",
    "reversed_payment_id": "Identificador da baixa estornada",
    "reversed_settlement_id": "Identificador da baixa estornada",
    "revoked_pairing_ids": "Vínculos revogados",
    "rotation_id": "Identificador da troca de rodada",
    "sale_delivery_id": "Identificador da entrega da venda",
    "sequence_reuse_risk": "Risco de repetir numeração",
    "settlement_id": "Identificador da baixa",
    "slots_by_origin": "Lançamentos por estação",
    "snapshot_state_hash": "Código de conferência da cópia inicial",
    "spoke_device_id": "Identificador da estação",
    "state_difference_count": "Registros com diferença",
    "target_entity_id": "Identificador do registro",
    "unacknowledged_deliveries": "Envios sem confirmação",
    "uninvolved_peers": "Estações sem relação com esta base",
    "waiting_other": "De outras estações, aguardando",
    "operation_id": "Identificador da operação",
    "previous_member_id": "Identificador do cooperado anterior",
    "new_member_id": "Identificador do novo cooperado",
    "previous_unit": "Unidade anterior",
    "regularization_batch": "Identificador da regularização",
    "quantity_before": "Quantidade antes",
    "product_before": "Identificador do produto anterior",
    "replacement_reason": "Motivo da reposição",
    "lost_elsewhere": "Perdido em outra estação",
    "lost_own_ranges": "Lançamentos desta estação que ninguém devolveu",
    "payment_ids": "Identificadores das baixas",
    "not_returned": "Não voltou ao estoque",
    "current_generation_id": "Identificador da rodada atual",
    "generations_count": "Rodadas de sincronização",
    "entity_heads_count": "Registros recebidos",
    "recovery_mode": "Forma de recuperação",
    "batch_id": "Identificador do envio",
    "ack_id": "Identificador da confirmação",
    "previous_last_acknowledged_custody_sequence": "Último confirmado antes",
    "last_acknowledged_custody_sequence": "Último confirmado",
    "previous_event_id": "Identificador do lançamento anterior",
    "previous_version": "Versão anterior",
}

_AUDIT_VALUE_LABELS: dict[str, str] = {
    "MEDIATED_DIRECT": "Venda mediada",
    "PRIVATE_MEMBER": "Venda particular do cooperado",
    "COOPERATIVE_OWN": "Venda própria da cooperativa",
    "acceptance_undone": "Aceite desfeito",
    "undone_acceptance": "Aceite desfeito",
    "ENTRADA": "Entrada",
    "SAIDA": "Saída",
    "ACTIVE": "Ativo",
    "INACTIVE": "Inativo",
    "OPEN": "Em aberto",
    "PARTIAL": "Parcial",
    "PAID": "Pago",
    "CANCELLED": "Cancelado",
    "CONFIRMED": "Confirmado",
    "PENDING": "Pendente",
    "CONFIGURED": "Configurada",
    "UNCONFIGURED": "Não configurada",
    "CALCULATED": "Calculada",
    "EXEMPT": "Isenta",
    "NOT_APPLICABLE": "Não aplicável",
    "ZERO": "Zero (isenta)",
    "UNSET": "Não definida",
    "ENTRY_PRODUCTION": "Entrada direta de produção",
    "ENTRY_PURCHASE": "Entrada por compra",
    "ENTRY_ADJUSTMENT": "Ajuste de entrada",
    "EXIT_SALE": "Saída por venda",
    "EXIT_LOSS": "Saída por perda",
    "EXIT_ADJUSTMENT": "Ajuste de saída",
    "APPROVED": "Aprovado",
    "REJECTED": "Recusado",
    "ACCEPTED": "Aceito",
    "PARTIALLY_ACCEPTED": "Aceito parcialmente",
    "REVERSED": "Estornado",
    "IN_CUSTODY": "Em custódia",
    "OWN_STOCK": "Estoque próprio",
    "RESERVED": "Reservado",
    "RELEASED": "Liberado",
    "CONSUMED": "Consumido",
    "EXPIRED": "Prazo vencido",
    "PENDENTE": "Pendente",
    "PARCIAL": "Parcial",
    "PAGO": "Pago",
    "CANCELADA": "Cancelada",
    "CANCELADO": "Cancelado",
    "PIX": "PIX",
    "DINHEIRO": "Dinheiro",
    "TRANSFERENCIA": "Transferência",
    "BOLETO": "Boleto",
    "CARTAO": "Cartão",
    "CHEQUE": "Cheque",
    "OUTROS": "Outros",
    "DIRECT": "Direto",
    "INDIRECT": "Indireto",
    "ADMINISTRADOR": "Administrador",
    "GESTOR": "Gestor",
    "FINANCEIRO": "Financeiro",
    "TECNICO": "Técnico",
    "CONSULTA": "Consulta",
    "CANCEL_SALE": "Cancelamento da venda",
    "DISTINCT": "Pagamentos diferentes",
    "IGNORED": "Ignorado",
    "MATCHED": "Conciliado",
    "UNMATCHED": "Pendente",
    "PHYSICAL_COUNT": "Contagem física",
    "RETURN": "Devolução",
    "DELIVERY": "Entrega",
    "RETURNED_TO_STOCK": "Devolvido ao estoque",
    "LOSS_OR_DISCARD": "Perda ou descarte",
    "accepted_delivery": "Entrega aceita",
    "admin_reset": "Senha redefinida pelo administrador",
    "own_password_change": "Senha trocada pelo próprio operador",
    "invalid_credentials": "Usuário ou senha incorretos",
    "initial_bootstrap": "Primeiro acesso",
    "backup_protection_enabled": "Proteção das cópias ligada",
    "backup_protection_disabled": "Proteção das cópias desligada",
    "INITIAL_HUB_ACTIVATION": "Sincronização ligada na estação principal",
    "JOIN_PACKAGE_ISSUED": "Adesão de estação preparada",
    "JOIN_PACKAGE_ACCEPTED": "Adesão concluída nesta estação",
    "JOIN_PACKAGE_REISSUED": "Adesão preparada de novo",
    "ack_applied": "Confirmação de recebimento aplicada",
    "batch_exported": "Lançamentos enviados em arquivo",
    "default_categories": "Categorias padrão criadas",
    "duplicate_reversal_compensation": "Compensação de estorno repetido",
    "not_applied_at_hub": "Não aplicado na estação principal",
    "spoke_bootstrap": "Base inicial recebida da estação principal",
    "backup_protection_phrase_changed": "Frase das cópias trocada",
    "sync_remote_apply": "Recebido de outra estação",
    "sync_recovery_apply": "Recuperado de outra estação",
    "sync_recovery_rejected": "Devolvido por outra estação e recusado",
    "IDENTITY_RENEWED_FOR_REJOIN": "Identidade nova criada para a readesão",
    "RESTARTED_ON_NEW_COMPUTER": "Recomeço em outro computador",
    "COMPUTADOR_SUBSTITUIDO": "Computador substituído por outro",
    "REPLACED_BY_REJOIN": "Encerrado pela readesão",
    "sync_conflict_closed_by_later_version": "Conflito encerrado por versão mais nova",
    "sync_hub_version_followed": "Seguiu a versão da estação principal",
    "sync_pending_dependency_explicit_reject": "Pendência recusada pelo operador",
    "sync_remote_rejected_domain": "Recusado: contraria uma regra do programa",
    "sync_remote_rejected_forbidden": "Recusado: a outra estação não pode fazer esta alteração",
    "receiving_decision": "Decisão do recebimento",
    "CREATE": "Criação",
    "UPDATE": "Alteração",
    "DELETE": "Exclusão",
    "RESOLUTION_UPDATE": "Decisão de conflito",
    "COMPROVADA": "Comprovada",
    "NAO_SOLICITADA": "Sem pedido desta estação",
    "PEDIDO_DESCONHECIDO": "Pedido desconhecido",
    "PEDIDO_JA_UTILIZADO": "Pedido já utilizado",
    "RECEIVED": "Recebido",
    "PENDING_DEPENDENCY": "Aguardando outro registro",
    "CONFLICT": "Em conflito",
    "APPLIED": "Aplicado",
    "SUPERSEDED": "Substituído",
    "SUSPENDED": "Suspenso",
    "RETIRED": "Encerrado",
    "HUB": "Estação principal",
    "SPOKE": "Posto",
    "REGISTERED": "Cadastrada",
    "PAIRED": "Vinculada",
    "RECOVERY_REQUIRED": "Precisa de recuperação",
    "RESOLVED": "Resolvido",
    "KEEP_REMOTE": "Aceitar o registro recebido",
    "MANUAL_MERGE": "Juntar os dois registros",
    "BASELINE": "Base inicial",
    "EVENT": "Lançamento",
    "QR_PLUS_SAS": "Conferência presencial",
    "JOIN_CODE": "Código de adesão",
    "LOCAL_ONLY": "Só nesta estação",
    "SYNCED": "Sincronizado",
    "RECOVERY_INCOMPLETE": "Em recuperação",
    "CLOSED": "Encerrada",
    "KEEP_LOCAL": "Manter o registro daqui",
    "ALL": "Todas",
    "CONTRATO": "Contrato",
    "SALE_ORDER": "Pedido de venda",
    "CODIGO_PERDIDO": "Código perdido",
    "GERAL": "Geral",
    "PFNM": "Produto florestal não madeireiro (PFNM)",
    "CSV": "CSV",
    "OFX": "OFX",
    "pairing_pending_created": "Vínculo entre estações iniciado",
    "pairing_pending_cancelled": "Vínculo entre estações cancelado",
    "pairing_activated": "Vínculo entre estações confirmado",
    "pairing_missing_key_recovery_required": "Vínculo precisa ser refeito: chave não encontrada",
    "pairing_pending_restart_recovery_required": "Vínculo interrompido: comece de novo",
    "wrong_current_password": "Senha atual incorreta",
    "wrong_operator_password": "Senha do operador incorreta",
    "unverified_restore": "Restauração de cópia sem confirmação de origem",
    "RESET_AND_REVOKE_FOR_REPAIRING": "Identidade refeita, vínculos revogados",
    "RESTORED_EXISTING_ID": "Identidade anterior mantida",
}

# R14: o resto dos códigos vem dos rótulos das telas; os de cima valem primeiro.
_AUDIT_VALUE_LABELS = {**code_labels.all_code_labels(), **_AUDIT_VALUE_LABELS}

_AUDIT_SUMMARY_SKIP_KEYS = frozenset({
    "command_id",
    "member_id",
    "product_id",
    "buyer_id",
    "sale_id",
    "user_id",
    "sync_generation_id",
    "origin_device_id",
    "sha256",
    "sha256_hash",
    "file_sha256",
})


def _format_audit_number(key: str, number: Decimal) -> str:
    """Número da auditoria em pt-BR (A3, 22/12/2026): "500.250" kg era lido como 500 mil."""
    if re.search(r"amount|price|cost|total|value|settled|received$|balance_due", key):
        return format_currency(number)
    if re.search(r"pct|percent|rate", key):
        return f"{number:.2f}%".replace(".", ",")
    return format_quantity(number)


def _format_audit_value(key: str, value: object) -> str:
    if value is None or value == "":
        return "Não informado"
    if isinstance(value, bool):
        if key == "is_active":
            return "Ativo" if value else "Inativo"
        return "Sim" if value else "Não"
    if isinstance(value, str):
        text = value.strip()
        if text in _AUDIT_VALUE_LABELS:
            return _AUDIT_VALUE_LABELS[text]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            try:
                return date.fromisoformat(text).strftime("%d/%m/%Y")
            except ValueError:
                return text
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}.*", text):
            raw = text[:-1] + "+00:00" if text.endswith("Z") else text
            try:
                return format_local_datetime(datetime.fromisoformat(raw))
            except ValueError:
                return text
        if re.fullmatch(r"-?\d+\.\d+", text) and "version" not in key:
            return _format_audit_number(key, Decimal(text))
        return text
    if isinstance(value, int) and abs(value) >= 10_000:  # abaixo disso pode ser um ano
        return f"{value:,}".replace(",", ".")
    if isinstance(value, float) and "version" not in key:
        return _format_audit_number(key, Decimal(str(value)))
    if isinstance(value, list):
        if not value:
            return "Nenhum"
        if len(value) == 2 and all(type(edge) is int for edge in value) and value[0] <= value[1]:
            first, last = (_format_audit_value(key, edge) for edge in value)  # intervalo de numeração
            return first if first == last else f"{first} a {last}"
        shown = ", ".join(_format_audit_value(key, item) for item in value[:5])
        return f"{shown} e mais {len(value) - 5}" if len(value) > 5 else shown
    if isinstance(value, dict) and set(value) == {"before", "after"}:
        return f"antes {_format_audit_value(key, value['before'])}, agora {_format_audit_value(key, value['after'])}"
    if isinstance(value, dict):
        parts = [
            f"{_AUDIT_FIELD_LABELS.get(str(k), str(k).replace('_', ' ').capitalize())}: {_format_audit_value(str(k), v)}"
            for k, v in value.items()
        ]
        return "; ".join(parts) if parts else "Nenhum"
    return str(value)


def format_audit_details_summary(details_json: str | None, *, max_chars: int = 110) -> str:
    """Resumo curto em português dos detalhes já autorizados e mascarados pelo AuditService."""
    if not details_json or not details_json.strip():
        return "—"
    try:
        parsed = json.loads(details_json)
    except ValueError:
        text = details_json.replace("\n", " ").strip()
        return text[:max_chars] + "..." if len(text) > max_chars else text

    if isinstance(parsed, dict):
        if list(parsed.keys()) == ["detalhes"] and isinstance(parsed["detalhes"], str):
            text = parsed["detalhes"].strip()
            return text[:max_chars] + "..." if len(text) > max_chars else text
        parts: list[str] = []
        for key, val in parsed.items():
            if key in _AUDIT_SUMMARY_SKIP_KEYS or str(key).endswith(("_id", "_ids")):
                continue
            label = _AUDIT_FIELD_LABELS.get(key, key.replace("_", " ").capitalize())
            parts.append(f"{label}: {_format_audit_value(key, val)}")
            if len(parts) >= 4:
                break
        if not parts:
            for key, val in parsed.items():
                label = _AUDIT_FIELD_LABELS.get(key, key.replace("_", " ").capitalize())
                parts.append(f"{label}: {_format_audit_value(key, val)}")
                if len(parts) >= 3:
                    break
        summary = " · ".join(parts) if parts else "—"
        return summary[:max_chars] + "..." if len(summary) > max_chars else summary

    text = _format_audit_value("", parsed)
    return text[:max_chars] + "..." if len(text) > max_chars else text


def format_audit_details_ptbr(details_json: str | None) -> str:
    """Formatação legível em português dos detalhes já autorizados e mascarados pelo AuditService."""
    if not details_json or not details_json.strip():
        return "Nenhum detalhe adicional registrado."
    try:
        parsed = json.loads(details_json)
    except ValueError:
        return details_json.strip()

    if isinstance(parsed, dict):
        if list(parsed.keys()) == ["detalhes"] and isinstance(parsed["detalhes"], str):
            return parsed["detalhes"].strip()
        lines: list[str] = []
        for key, val in parsed.items():
            label = _AUDIT_FIELD_LABELS.get(key, key.replace("_", " ").capitalize())
            lines.append(f"{label}: {_format_audit_value(key, val)}")
        return "\n".join(lines) if lines else "Nenhum detalhe adicional registrado."

    return _format_audit_value("", parsed)


class AuditDetailsDialog(QDialog):
    """Exibe os dados legíveis em português e a seção recolhível de detalhes técnicos de um log."""

    def __init__(self, log: AuditLogDTO, parent=None) -> None:
        super().__init__(parent)
        self.log = log
        self._copy_feedback_timer = QTimer(self)
        self._copy_feedback_timer.setSingleShot(True)
        self._copy_feedback_timer.timeout.connect(self._clear_copy_feedback)

        self.setWindowTitle("Detalhes do Evento de Auditoria")
        self.setStyleSheet(f"QDialog {{ background-color: {palette.bg_card}; }}")

        layout = QVBoxLayout()
        layout.setSpacing(12)
        layout.setContentsMargins(0, 0, 0, 0)

        # Cabeçalho
        title_box = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setStyleSheet("background: transparent;")
        icon_lbl.setPixmap(load_sidebar_icon("audit", color=palette.primary, size=20).pixmap(20, 20))
        title_lbl = QLabel(f"Evento: {log.action_label} em {log.entity_label}")
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet(
            f"font-size: 15px; font-weight: bold; color: {palette.primary_green}; background: transparent;"
        )
        title_box.addWidget(icon_lbl)
        title_box.addWidget(title_lbl, 1)
        layout.addLayout(title_box)

        # Tabela de Propriedades Gerais (mantendo horários local e UTC, sem códigos internos em inglês)
        table = QTableWidget()
        table.setTabKeyNavigation(False)
        table.setAccessibleName("Metadados do evento de auditoria")
        table.setColumnCount(2)
        table.setRowCount(6)
        table.setHorizontalHeaderLabels(["Campo", "Valor"])
        tbl_header = table.horizontalHeader()
        tbl_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        tbl_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.setMinimumHeight(210)
        table.setStyleSheet(
            f"QTableWidget {{ border: 1px solid {palette.border_control}; border-radius: 6px; }}"
        )

        short_id = log.entity_id[:16] + "..." if len(log.entity_id) > 16 else log.entity_id
        rows = [
            ("Data e Hora (horário local)", log.formatted_timestamp, log.formatted_timestamp),
            ("Data e Hora (UTC)", log.formatted_timestamp_utc, log.formatted_timestamp_utc),
            ("Operador Responsável", log.user, log.user),
            ("Ação Realizada", log.action_label, log.action_label),
            ("Entidade do Sistema", log.entity_label, log.entity_label),
            ("Identificador do Registro", short_id, log.entity_id),
        ]

        for r_idx, (campo, valor, tip) in enumerate(rows):
            item_c = QTableWidgetItem(campo)
            item_c.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            item_c.setForeground(Qt.GlobalColor.black)
            item_c.setToolTip(campo)
            item_v = QTableWidgetItem(str(valor))
            item_v.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            item_v.setForeground(Qt.GlobalColor.black)
            item_v.setToolTip(str(tip))
            table.setItem(r_idx, 0, item_c)
            table.setItem(r_idx, 1, item_v)

        layout.addWidget(table)

        # Resumo legível em português (usa somente os dados já autorizados e mascarados pelo AuditService)
        lbl_summary = QLabel("Detalhes do Evento:")
        lbl_summary.setStyleSheet(
            f"font-size: 12px; font-weight: bold; color: {palette.text_primary}; background: transparent;"
        )
        layout.addWidget(lbl_summary)

        self.text_summary = QTextEdit()
        self.text_summary.setAccessibleName("Resumo legível dos detalhes do evento")
        self.text_summary.setTabChangesFocus(True)
        self.text_summary.setReadOnly(True)
        self.text_summary.setMaximumHeight(130)
        self.text_summary.setStyleSheet(
            f"QTextEdit {{ background-color: #F8FAFC; border: 1px solid {palette.border_control}; "
            "border-radius: 6px; padding: 8px; color: #0F172A; font-size: 12px; }"
            f"QTextEdit:focus {{ border: 2px solid {palette.border_focus}; }}"
        )
        lbl_summary.setBuddy(self.text_summary)
        self._readable_details = format_audit_details_ptbr(log.details_json)
        self.text_summary.setPlainText(self._readable_details)
        layout.addWidget(self.text_summary)

        # Seção recolhível de Detalhes Técnicos (oculta por padrão)
        tech_toggle_row = QHBoxLayout()
        self.btn_toggle_technical = QPushButton("Mostrar detalhes técnicos")
        self.btn_toggle_technical.setObjectName("secondaryBtn")
        self.btn_toggle_technical.setCheckable(True)
        self.btn_toggle_technical.setAccessibleName("Mostrar ou ocultar detalhes técnicos do evento")
        self.btn_toggle_technical.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_technical.toggled.connect(self._set_technical_visible)
        tech_toggle_row.addWidget(self.btn_toggle_technical)
        tech_toggle_row.addStretch()
        layout.addLayout(tech_toggle_row)

        self.technical_box = QWidget()
        tech_layout = QVBoxLayout(self.technical_box)
        tech_layout.setContentsMargins(0, 0, 0, 0)
        tech_layout.setSpacing(6)

        self.text_details = QTextEdit()
        self.text_details.setAccessibleName("Detalhes técnicos do evento em JSON")
        self.text_details.setTabChangesFocus(True)
        self.text_details.setReadOnly(True)
        self.text_details.setMaximumHeight(150)
        self.text_details.setFont(QFont("Courier New", 10))
        self.text_details.setStyleSheet(
            f"QTextEdit {{ background-color: #F8FAFC; border: 1px solid {palette.border_control}; "
            "border-radius: 6px; padding: 8px; color: #0F172A; }"
            f"QTextEdit:focus {{ border: 2px solid {palette.border_focus}; }}"
        )
        self._technical_text = self._build_technical_text(log)
        self.text_details.setPlainText(self._technical_text)
        tech_layout.addWidget(self.text_details)
        self.technical_box.setVisible(False)
        layout.addWidget(self.technical_box)

        # Barra de ações (Copiar detalhes + Fechar)
        btn_box = QHBoxLayout()
        btn_box.setSpacing(8)

        self.btn_copy_details = QPushButton("Copiar detalhes")
        self.btn_copy_details.setObjectName("secondaryBtn")
        self.btn_copy_details.setAccessibleName("Copiar detalhes autorizados do evento")
        self.btn_copy_details.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_details.setDefault(False)
        self.btn_copy_details.setAutoDefault(False)
        self.btn_copy_details.clicked.connect(self._on_copy_details)
        btn_box.addWidget(self.btn_copy_details)

        self.lbl_copy_feedback = QLabel("")
        self.lbl_copy_feedback.setAccessibleName("Confirmação de cópia dos detalhes")
        self.lbl_copy_feedback.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {palette.primary_dark}; background: transparent;"
        )
        self.lbl_copy_feedback.setVisible(False)
        btn_box.addWidget(self.lbl_copy_feedback)

        btn_box.addStretch()

        self.btn_close = QPushButton("Fechar")
        self.btn_close.setObjectName("secondaryBtn")
        self.btn_close.setAccessibleName("Fechar janela de detalhes do evento")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setDefault(False)
        self.btn_close.setAutoDefault(False)
        self.btn_close.clicked.connect(self.accept)
        btn_box.addWidget(self.btn_close)

        self.scroll_area = make_dialog_scrollable(
            self,
            layout,
            btn_box,
            preferred_width=640,
            preferred_height=540,
            min_width=480,
            min_height=340,
            body_margins=(22, 16, 22, 12),
            footer_margins=(22, 10, 22, 16),
        )

    @staticmethod
    def _build_technical_text(log: AuditLogDTO) -> str:
        """Monta bloco técnico usando exclusivamente os dados já autorizados e mascarados do DTO."""
        formatted_json = "Nenhum detalhe adicional registrado."
        if log.details_json:
            try:
                parsed = json.loads(log.details_json)
                formatted_json = json.dumps(parsed, indent=2, ensure_ascii=False)
            except Exception:
                formatted_json = log.details_json
        return (
            f"ID do evento: {log.id}\n"
            f"Código da ação: {log.action.value}\n"
            f"Nome interno da entidade: {log.entity_name}\n"
            f"ID completo do registro: {log.entity_id}\n"
            f"ID do operador: {log.user_id or '—'}\n\n"
            f"JSON dos detalhes:\n{formatted_json}"
        )

    def _set_technical_visible(self, visible: bool) -> None:
        self.technical_box.setVisible(visible)
        self.btn_toggle_technical.setText(
            "Ocultar detalhes técnicos" if visible else "Mostrar detalhes técnicos"
        )
        self.btn_toggle_technical.setAccessibleName(self.btn_toggle_technical.text())

    def _on_copy_details(self) -> None:
        """Copia o resumo autorizado (e já mascarado pelo serviço) para a área de transferência."""
        lines = [
            f"Evento: {self.log.action_label} em {self.log.entity_label}",
            f"Data e Hora (horário local): {self.log.formatted_timestamp}",
            f"Data e Hora (UTC): {self.log.formatted_timestamp_utc}",
            f"Operador Responsável: {self.log.user}",
            f"Identificador do Registro: {self.log.entity_id}",
            "",
            "Detalhes:",
            self._readable_details,
        ]
        if self.btn_toggle_technical.isChecked():
            lines.extend(["", "Detalhes técnicos:", self._technical_text])
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText("\n".join(lines))
        self.lbl_copy_feedback.setText("Detalhes copiados")
        self.lbl_copy_feedback.setVisible(True)
        self._copy_feedback_timer.start(3000)

    def _clear_copy_feedback(self) -> None:
        self.lbl_copy_feedback.setVisible(False)
        self.lbl_copy_feedback.setText("")
