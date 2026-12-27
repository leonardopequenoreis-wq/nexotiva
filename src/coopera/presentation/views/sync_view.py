# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Tela PySide6 de Sincronização Local e Resolução de Conflitos (COOPERA v0.9).

Comunica-se exclusivamente com SyncManagementService através de DTOs imutáveis,
sem qualquer acesso direto a SQLAlchemy ou banco de dados.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coopera.application.code_labels import sync_field_label
from coopera.application.session_context import SessionContext
from coopera.application.sync.management_service import (
    GenerationRotationResultDTO,
    JoinAcceptedDTO,
    JoinPackageIssuedDTO,
    PeerRevocationResultDTO,
    RecoveryApplyResultDTO,
    RecoveryComparisonDTO,
    RecoveryCoverageDTO,
    RecoveryInventoryDTO,
    RecoveryQuarantineResultDTO,
    RecoveryReadinessDTO,
    RecoveryReleaseResultDTO,
    RejoinPreviewDTO,
    SyncConflictDTO,
    SyncManagementService,
    SyncPeerSummaryDTO,
    SyncPendingEventDTO,
    guarded_loss_text,
)
from coopera.application.sync.readable_report import (
    CALENDAR_DATETIME_FIELDS,
    FIELD_LABELS,
    HIDDEN_FIELDS,
    MONEY_FIELDS,
    QUANTITY_FIELDS,
    REFERENCE_FIELDS,
    field_value_text,
)
from coopera.application.sync.recovery_guidance import (
    BTN_ANSWER,
    BTN_APPLY,
    BTN_COMPARE,
    BTN_KEEP_EVENTS,
    BTN_PREPARE_JOIN,
    BTN_READINESS,
    BTN_REJOIN,
    BTN_RELEASE,
    BTN_REQUEST,
    BTN_REVOKE,
    BTN_ROTATE,
    BTN_SEND_EVENTS,
    next_recovery_step,
)
from coopera.application.sync.recovery_quarantine import sequence_ranges
from coopera.application.sync.recovery_readiness import (
    MISSING_SEQUENCES,
    NEW_COMPUTER,
    restart_leaves_something_out,
    restart_overrides,
)
from coopera.application.sync.refusal_messages import (
    GENERATION_HELP,
    READINESS_TEXT,
    describe_blocker,
    describe_sync_refusal,
    plain_error_text,
)
from coopera.application.sync.station_local import STATION_LOCAL_NOTICE
from coopera.domain.backup_exceptions import DatabaseUnderMaintenanceError
from coopera.domain.exceptions import (
    CooperaDomainError,
    SyncCausalError,
    SyncJoinReissueRequiredError,
    SyncOperationAlreadyDoneError,
    SyncPeersDisagreeError,
    SyncQuarantineNotAppliedError,
    ValidationError,
)
from coopera.domain.stock_notes import without_owner_id
from coopera.domain.value_objects import (
    Permission,
    SyncOperation,
    SyncPeerRole,
    SyncPeerStatus,
    SyncResolutionStrategy,
)
from coopera.presentation.components.action_state import set_action_state
from coopera.presentation.components.brand_logo import load_sidebar_icon
from coopera.presentation.components.correction import in_lines
from coopera.presentation.components.export_paths import default_export_path
from coopera.presentation.components.readable_tooltip import as_wrapped_tooltip
from coopera.presentation.components.table_utils import (
    configure_responsive_table,
    finalize_table_display,
)
from coopera.presentation.styles.palette import palette
from coopera.utils.formatting import distinct_labels, format_count, format_cpf, plural
from coopera.utils.storage_failure import storage_advice

logger = logging.getLogger(__name__)

ENTITY_LABELS = {
    "Member": "Cooperado",
    "Product": "Produto",
    "ProductionRecord": "Registro de produção",
    "Buyer": "Comprador",
    "Sale": "Venda",
    "SaleItem": "Item de venda",
    "SalePayment": "Baixa de venda",
    "SalePaymentReversal": "Estorno de baixa",
    "SalePaymentReview": "Conferência de baixas",
    "ProductionCost": "Custo de produção",
    "FinancialCategory": "Categoria financeira",
    "FinancialTransaction": "Lançamento financeiro",
    "InventoryMovement": "Movimentação de estoque",
    "ProductionOrigin": "Origem da produção",
    "Receiving": "Recebimento",
}

# Rótulos femininos de ENTITY_LABELS (concordância de "recusada" na coluna "Por que espera")
FEMININE_ENTITIES = frozenset({
    "Sale", "SalePayment", "SalePaymentReview", "FinancialCategory", "InventoryMovement", "ProductionOrigin",
})


def _entity_text(entity_type: str | None) -> str:
    """Nome do tipo de registro. O que não está na lista só pode ter vindo de uma versão mais nova."""
    return ENTITY_LABELS.get(entity_type or "", "Registro de uma versão mais nova")


def _station_text(names: Mapping[str, str], device_id: str) -> str:
    """Nome da estação. A que não é par desta (veio pela Sede) aparece com o começo da identidade."""
    return names.get(device_id) or f"Outra estação ({device_id[:8]})"


PENDING_EXPLANATION_PLACEHOLDER = "Selecione uma alteração na tabela para ver por que ela espera e o que fazer."

OPERATION_LABELS = {
    SyncOperation.CREATE.value: "Criação",
    SyncOperation.UPDATE.value: "Alteração",
    SyncOperation.DELETE.value: "Exclusão",
    SyncOperation.RESOLUTION_UPDATE.value: "Resolução de conflito",
}

GENERATION_STATUS_LABELS = {
    "ACTIVE": "Ativa",
    "RECOVERY_INCOMPLETE": "Em recuperação",
    "RETIRED": "Encerrada",
}

_EXPECTED_REFUSAL_ERRORS = (CooperaDomainError, DatabaseUnderMaintenanceError)

_TECHNICAL_PAYLOAD_KEYS = frozenset({
    "id",
    "version",
    "device_id",
    "sync_status",
    "created_at",
    "updated_at",
    "deleted_at",
    "sync_generation_id",
    "event_id",
    "is_deleted",
}) | HIDDEN_FIELDS

_CONFLICT_FIELD_LABELS = {
    **FIELD_LABELS,
    "name": "Nome",
    "full_name": "Nome completo",
    "community": "Comunidade",
    "cpf": "CPF",
    "cnpj": "CNPJ",
    "cpf_cnpj": "CPF/CNPJ",
    "phone": "Telefone",
    "address": "Endereço",
    "internal_code": "Código interno",
    "admission_date": "Data de admissão",
    "notes": "Observações",
    "observations": "Observações",
    "is_active": "Situação",
    "active": "Situação",
    "unit": "Unidade",
    "unit_of_measure": "Unidade",
    "category": "Categoria",
    "category_name": "Categoria",
    "reference_price": "Preço de referência",
    "unit_price": "Preço unitário",
    "total_value": "Valor total",
    "total_amount": "Valor total",
    "amount": "Valor",
    "quantity": "Quantidade",
    "description": "Descrição",
    "sale_date": "Data da venda",
    "production_date": "Data da produção",
    "transaction_date": "Data do lançamento",
    "transaction_type": "Tipo de lançamento",
    "status": "Situação",
    "payment_method": "Forma de pagamento",
    "movement_type": "Tipo de movimentação",
    "harvest_date": "Data da coleta",
    "reason": "Motivo",
}

_VALUE_LABELS = {
    "ENTRADA": "Entrada",
    "SAIDA": "Saída",
    "ACTIVE": "Ativo",
    "INACTIVE": "Inativo",
    "PENDING": "Pendente",
    "CONFIRMED": "Confirmada",
    "CANCELLED": "Cancelada",
    "PAID": "Pago",
    "OPEN": "Em aberto",
    "PARTIAL": "Parcial",
}


def _format_local_datetime(value: datetime | str | None) -> str:
    """Formata data/hora UTC para o horário local do computador em dd/MM/yyyy HH:mm:ss."""
    if value is None or value == "":
        return "—"
    parsed: datetime | None = None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return value
    if parsed is None:
        return "—"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone().strftime("%d/%m/%Y %H:%M:%S")


def _slugify_filename_part(text: str) -> str:
    """Converte nome de dispositivo em trecho seguro para sugestão de nome de arquivo."""
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_only).strip("-")
    return slug[:32] or "estacao"


def _suggested_package_name(prefix: str, peer_name: str) -> str:
    today = date.today().isoformat()
    return f"{prefix}_{_slugify_filename_part(peer_name)}_{today}.coopera-data"


def _parse_payload_dict(raw: str) -> dict | None:
    try:
        parsed = json.loads(raw)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_payload_summary(
    local_raw: str, remote_raw: str, entity_id: str, names: Mapping[str, str] | None = None
) -> str:
    """Identificação amigável do registro em conflito para exibição principal."""
    for raw in (local_raw, remote_raw):
        data = _parse_payload_dict(raw)
        if not data:
            continue
        for key in ("name", "full_name", "description", "member_name", "internal_code"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return f"{val.strip()} ({entity_id[:8]})"
        for key in ("sale_id", "buyer_id", "member_id", "product_id"):
            if name := (names or {}).get(str(data.get(key))):
                return f"{name} ({entity_id[:8]})"
    return entity_id[:8]


def _format_ptbr_field_value(
    key: str, value: object, entity_type: str | None = None, names: Mapping[str, str] | None = None
) -> str:
    if value is None or value == "":
        return "Não informado"
    if isinstance(value, bool):
        if key in ("is_active", "active"):
            return "Ativo" if value else "Inativo"
        return "Sim" if value else "Não"
    if isinstance(value, str):
        text = value.strip()
        if key == "cpf":
            digits = re.sub(r"\D", "", text)
            if len(digits) == 11:
                return format_cpf(digits)
        if (coded := sync_field_label(entity_type, key, text)) is not None:
            return coded
        if key in CALENDAR_DATETIME_FIELDS | MONEY_FIELDS | QUANTITY_FIELDS | REFERENCE_FIELDS:
            # Dinheiro, quantidade, data da venda e cadastro citado: como nas outras telas (R39).
            return field_value_text(key, text, lambda _field, cited: (names or {}).get(str(cited)))
        if key == "notes":
            return without_owner_id(text)
        if text in _VALUE_LABELS:
            return _VALUE_LABELS[text]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            try:
                return date.fromisoformat(text).strftime("%d/%m/%Y")
            except ValueError:
                return text
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}.*", text):
            return _format_local_datetime(text)
        return text
    return str(value)


def _format_conflict_side_ptbr(
    local_raw: str, remote_raw: str, *, side: str, entity_type: str | None = None,
    names: Mapping[str, str] | None = None,
) -> str:
    """Formata um lado do conflito em português legível, ocultando campos técnicos."""
    local_data = _parse_payload_dict(local_raw)
    remote_data = _parse_payload_dict(remote_raw)
    current = local_data if side == "local" else remote_data
    other = remote_data if side == "local" else local_data
    if current is None:
        return local_raw if side == "local" else remote_raw

    all_keys = list(current.keys())
    if other is not None:
        for key in other:
            if key not in current:
                all_keys.append(key)

    visible_keys = [k for k in all_keys if k not in _TECHNICAL_PAYLOAD_KEYS]
    if not visible_keys:
        return "Sem campos de cadastro para exibir."

    # Prioriza os campos que divergem entre local e remoto no topo
    differing: list[str] = []
    same: list[str] = []
    if other is not None and bool(current.get("deleted_at")) != bool(other.get("deleted_at")):
        # Escolher o lado excluído apaga o registro aqui: tem de aparecer antes de tudo.
        differing.append(f"• REGISTRO {'EXCLUÍDO' if current.get('deleted_at') else 'NÃO EXCLUÍDO'} neste lado  [diferente]")
    for key in visible_keys:
        label = _CONFLICT_FIELD_LABELS.get(key, key.replace("_", " ").capitalize())
        cur_val = current.get(key)
        rendered = _format_ptbr_field_value(key, cur_val, entity_type, names)
        is_diff = other is not None and other.get(key) != cur_val
        if is_diff:
            differing.append(f"• {label}: {rendered}  [diferente]")
        else:
            same.append(f"{label}: {rendered}")

    lines: list[str] = []
    if differing:
        lines.append("Campos com diferença:")
        lines.extend(differing)
    if same:
        if lines:
            lines.append("")
        lines.append("Demais campos:")
        lines.extend(same)
    return "\n".join(lines)


def _format_conflict_technical(conf: SyncConflictDTO, device_names: Mapping[str, str]) -> str:
    """Detalhes técnicos e identificadores completos para a seção recolhível."""
    origin_id = conf.remote_origin_device_id or "—"
    origin_name = device_names.get(origin_id, "Não identificado") if conf.remote_origin_device_id else "—"
    return (
        f"ID do conflito: {conf.conflict_id}\n"
        f"Tipo interno: {conf.entity_type}\n"
        f"ID do registro: {conf.entity_id}\n"
        f"Estação de origem: {origin_name} ({origin_id})\n"
        f"Detectado em (horário local): {_format_local_datetime(conf.detected_at_utc)}\n\n"
        f"--- Dados técnicos (Local) ---\n{conf.local_payload_pretty}\n\n"
        f"--- Dados técnicos (Remoto) ---\n{conf.remote_payload_pretty}"
    )


def file_location_text(path: str) -> str:
    """Pasta e nome do arquivo em linhas próprias.

    O caminho inteiro numa linha só quebrava logo depois de "C:" nas mensagens (conferido no exe13),
    e o operador podia ler "C:" como uma linha à parte.
    """
    folder, name = os.path.split(path)
    if not folder or not name:
        return f"Arquivo: {path}"
    return f"Pasta: {folder}\nArquivo: {name}"


def retry_result_text(summaries: Sequence, still_waiting: int | None) -> str:
    """Resultado de "Tentar aplicar de novo" (Inc 214, revisão do PR #18).

    Mostra tudo o que a nova tentativa fez, não só as aplicadas: um registro recusado sai da lista
    de pendências e um conflito novo vai para a lista de conflitos; sem dizer isso, pareciam sumir.
    Se a tentativa foi adiada (banco ocupado, manutenção), diz o motivo em vez de parecer executada.
    ``still_waiting`` é o total da caixa de entrada (Inc 215): os eventos parados atrás de uma
    pendência também esperam. ``None`` quando a tela não conseguiu consultar a fila.
    """
    applied = sum(s.applied_count for s in summaries)
    rejected = sum(s.rejected_count for s in summaries)
    conflicts = sum(s.conflict_count for s in summaries)
    lines = [f"{format_count(applied)} {plural(applied, 'alteração aplicada', 'alterações aplicadas')}."]
    if rejected:
        lines.append(
            f"{format_count(rejected)} {plural(rejected, 'alteração recusada', 'alterações recusadas')} "
            "por dado inválido ou por não ser sincronizada entre estações. "
            f"{plural(rejected, 'Ela fica registrada', 'Elas ficam registradas')} na trilha de auditoria."
        )
    if conflicts:
        lines.append(
            f"{format_count(conflicts)} {plural(conflicts, 'conflito aberto', 'conflitos abertos')}: "
            "veja a lista de conflitos para decidir."
        )
    reasons = list(dict.fromkeys(
        s.resume_deferred_reason or "A tentativa aguarda a liberação da sincronização."
        for s in summaries if not s.resumed
    ))
    if reasons:
        lines.append("Tentativa adiada: " + " ".join(reasons))
    if still_waiting is None:
        lines.append("Não foi possível conferir quantas alterações continuam aguardando.")
    else:
        lines.append(
            f"{format_count(still_waiting)} {plural(still_waiting, 'alteração continua', 'alterações continuam')} "
            "aguardando na caixa de entrada."
        )
    return "\n".join(lines)


class SyncView(QWidget):
    """Tela de intercâmbio .coopera-data, monitoramento de checkpoints e resolução de conflitos."""

    recovery_state_changed = Signal()  # a faixa da janela principal acompanha a recuperação

    def __init__(self, sync_service: SyncManagementService, parent: QWidget | None = None):
        super().__init__(parent)
        self.sync_service = sync_service
        self._peers: list[SyncPeerSummaryDTO] = []
        self._conflicts: list[SyncConflictDTO] = []
        self._pending_events: list[SyncPendingEventDTO] = []
        self._pending_inbox_count: int | None = None
        self._local_device_id: str = ""
        self._copy_feedback_timer = QTimer(self)
        self._copy_feedback_timer.setSingleShot(True)
        self._copy_feedback_timer.timeout.connect(self._clear_copy_feedback)
        self._init_ui()

    def _init_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer_layout.addWidget(scroll)
        content = QWidget()
        main_layout = QVBoxLayout(content)
        main_layout.setContentsMargins(16, 14, 16, 16)
        main_layout.setSpacing(12)

        # 1. Banner informativo superior (seletor #syncBanner — E4-15)
        banner = QFrame()
        banner.setObjectName("syncBanner")
        banner.setStyleSheet(
            f"QFrame#syncBanner {{ background-color: {palette.primary_light}; "
            f"border-left: 4px solid {palette.primary}; border-radius: 6px; padding: 10px; }}"
        )
        banner_outer = QVBoxLayout(banner)
        banner_outer.setContentsMargins(8, 2, 8, 2)
        banner_outer.setSpacing(6)

        banner_top = QHBoxLayout()
        banner_top.setSpacing(8)
        text_box = QVBoxLayout()
        title_lbl = QLabel("Trocar dados e resolver conflitos")
        title_lbl.setStyleSheet(
            f"font-size: 14.5px; font-weight: bold; color: {palette.primary_dark}; "
            "background: transparent; border: none;"
        )
        sub_lbl = QLabel(
            "Troque arquivos .coopera-data entre dispositivos pareados. "
            "Se houver duas versões de um registro, compare os dados antes de escolher."
        )
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; border: none;"
        )
        text_box.addWidget(title_lbl)
        text_box.addWidget(sub_lbl)
        banner_top.addLayout(text_box, 1)

        self.btn_refresh = QPushButton("Atualizar")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.setAccessibleName("Atualizar painel de sincronização")
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.refresh)
        banner_top.addWidget(self.btn_refresh, 0, Qt.AlignmentFlag.AlignTop)
        banner_outer.addLayout(banner_top)

        self.lbl_first_setup_hint = QLabel(
            "Primeira estação da cooperativa: clique em “Ativar Sincronização”. "
            "Estação adicional: clique em “Aderir com código”."
        )
        self.lbl_first_setup_hint.setWordWrap(True)
        self.lbl_first_setup_hint.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {palette.primary_dark}; "
            "background: transparent; border: none;"
        )
        self.lbl_first_setup_hint.setVisible(False)
        banner_outer.addWidget(self.lbl_first_setup_hint)
        self.lbl_recovery_step = QLabel()
        self.lbl_recovery_step.setWordWrap(True)
        self.lbl_recovery_step.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_recovery_step.setStyleSheet(
            f"font-size: 12.5px; color: {palette.text_primary}; background: transparent; border: none;"
        )
        self.lbl_recovery_step.setVisible(False)
        banner_outer.addWidget(self.lbl_recovery_step)

        self._banner_actions_row = QHBoxLayout()
        self._banner_actions_row.setSpacing(8)
        self.btn_activate_v09 = QPushButton(" Ativar Sincronização")
        self.btn_activate_v09.setObjectName("primaryBtn")
        self.btn_activate_v09.setAccessibleName("Ativar sincronização nesta estação")
        self.btn_activate_v09.setIcon(load_sidebar_icon("sync", color="#FFFFFF", size=15))
        self.btn_activate_v09.setIconSize(QSize(15, 15))
        self.btn_activate_v09.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_activate_v09.clicked.connect(self._on_activate_v09)
        self._banner_actions_row.addWidget(self.btn_activate_v09)
        self._banner_actions_row.addStretch()
        banner_outer.addLayout(self._banner_actions_row)
        main_layout.addWidget(banner)

        # A02 (Inc 123): aviso fixo dos módulos que ficam só nesta estação.
        self.lbl_station_local = QLabel(STATION_LOCAL_NOTICE)
        self.lbl_station_local.setObjectName("syncStationLocalNotice")
        self.lbl_station_local.setWordWrap(True)
        self.lbl_station_local.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; border: none;"
        )
        main_layout.addWidget(self.lbl_station_local)

        # 2. Barra de resumo operacional em grade 2 linhas (pendências 100% visível em 980x620)
        status_frame = QFrame()
        status_frame.setObjectName("syncStatusFrame")
        status_frame.setStyleSheet(
            f"QFrame#syncStatusFrame {{ background-color: #FFFFFF; border: 1px solid {palette.border}; "
            "border-radius: 6px; padding: 8px; }"
        )
        status_grid = QGridLayout(status_frame)
        status_grid.setContentsMargins(10, 8, 10, 8)
        status_grid.setHorizontalSpacing(16)
        status_grid.setVerticalSpacing(6)

        self.lbl_generation = QLabel("Geração ativa: Não ativada")
        self.lbl_generation.setToolTip(as_wrapped_tooltip(GENERATION_HELP))
        self.lbl_device = QLabel("Dispositivo local: —")
        self.btn_copy_device_id = QPushButton("Copiar identidade")
        self.btn_copy_device_id.setObjectName("secondaryBtn")
        self.btn_copy_device_id.setAccessibleName("Copiar identidade desta estação")
        self.btn_copy_device_id.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_device_id.setToolTip(
            as_wrapped_tooltip("Copia somente a identidade desta estação para a área de transferência.")
        )
        self.btn_copy_device_id.clicked.connect(self._on_copy_device_id)
        self.lbl_copy_feedback = QLabel("")
        self.lbl_copy_feedback.setAccessibleName("Confirmação de cópia da identidade")
        self.lbl_copy_feedback.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {palette.primary_dark}; "
            "background: transparent; border: none;"
        )
        self.lbl_copy_feedback.setVisible(False)
        device_box = QHBoxLayout()
        device_box.setContentsMargins(0, 0, 0, 0)
        device_box.setSpacing(6)
        device_box.addWidget(self.lbl_device)
        device_box.addWidget(self.btn_copy_device_id)
        device_box.addWidget(self.lbl_copy_feedback)
        device_box.addStretch()

        self.lbl_peers = QLabel("Dispositivos cadastrados: 0")
        self.lbl_conflicts = QLabel("Conflitos em aberto: 0")
        self.lbl_pending = QLabel("Pendências na caixa de entrada: 0")
        for lbl in (
            self.lbl_generation,
            self.lbl_device,
            self.lbl_peers,
            self.lbl_conflicts,
            self.lbl_pending,
        ):
            lbl.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {palette.text_primary}; "
                "background: transparent; border: none;"
            )
        status_grid.addWidget(self.lbl_generation, 0, 0)
        status_grid.addWidget(self.lbl_peers, 0, 1)
        status_grid.addWidget(self.lbl_conflicts, 1, 0)
        status_grid.addWidget(self.lbl_pending, 1, 1)
        status_grid.addLayout(device_box, 2, 0, 1, 2)
        status_grid.setColumnStretch(0, 1)
        status_grid.setColumnStretch(1, 1)
        main_layout.addWidget(status_frame)

        # 3. Painel de Intercâmbio de Pacotes .coopera-data (2 linhas, zero scroll horizontal em 980x620)
        exchange_group = QGroupBox("Troca de arquivos (.coopera-data)")
        exchange_vbox = QVBoxLayout(exchange_group)
        exchange_vbox.setSpacing(8)

        peer_row = QHBoxLayout()
        peer_row.setSpacing(8)
        lbl_peer = QLabel("Dispositivo:")
        self.combo_peers = QComboBox()
        self.combo_peers.setAccessibleName("Selecionar dispositivo pareado para sincronização")
        self.combo_peers.setMinimumWidth(180)
        lbl_peer.setBuddy(self.combo_peers)
        peer_row.addWidget(lbl_peer)
        peer_row.addWidget(self.combo_peers, 1)
        exchange_vbox.addLayout(peer_row)

        pkg_row = QHBoxLayout()
        pkg_row.setSpacing(8)
        self.btn_export_pkg = QPushButton("Exportar Pacote")
        self.btn_export_pkg.setObjectName("primaryBtn")
        self.btn_export_pkg.setAccessibleName("Exportar pacote de sincronização")
        self.btn_export_pkg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_pkg.clicked.connect(self._on_export_package)
        pkg_row.addWidget(self.btn_export_pkg)

        self.btn_import_pkg = QPushButton("Importar Pacote")
        self.btn_import_pkg.setObjectName("secondaryBtn")
        self.btn_import_pkg.setAccessibleName("Importar pacote de sincronização")
        self.btn_import_pkg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_pkg.clicked.connect(self._on_import_package)
        pkg_row.addWidget(self.btn_import_pkg)

        self.btn_import_ack = QPushButton("Importar comprovante")
        self.btn_import_ack.setObjectName("secondaryBtn")
        self.btn_import_ack.setAccessibleName("Importar comprovante de recebimento")
        self.btn_import_ack.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_ack.clicked.connect(self._on_import_ack)
        pkg_row.addWidget(self.btn_import_ack)

        pkg_row.addStretch()
        exchange_vbox.addLayout(pkg_row)

        ack_opt_row = QHBoxLayout()
        ack_opt_row.setSpacing(8)
        self.chk_save_ack = QCheckBox("Salvar comprovante de recebimento")
        self.chk_save_ack.setChecked(True)
        self.chk_save_ack.setAccessibleName("Salvar comprovante de recebimento ao importar pacote")
        self.chk_save_ack.setToolTip(
            as_wrapped_tooltip(
                "Marcado: ao importar um pacote, salva o comprovante (.coopera-data) "
                "para levar de volta à estação de origem. Desmarque para importar sem comprovante."
            )
        )
        ack_opt_row.addWidget(self.chk_save_ack)
        ack_opt_row.addStretch()
        exchange_vbox.addLayout(ack_opt_row)

        # Uso diário à vista; recuperação, eventos, geração e adesão em "Avançado" (Inc 151, decisão
        # do responsável pelo produto). Nada foi removido: a seção abre ao clicar e já abre sozinha
        # quando há recuperação pendente.
        self.btn_toggle_advanced = QPushButton()
        self.btn_toggle_advanced.setObjectName("secondaryBtn")
        self.btn_toggle_advanced.setCheckable(True)
        self.btn_toggle_advanced.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_advanced.toggled.connect(self._set_advanced_visible)
        toggle_row = QHBoxLayout()
        toggle_row.addWidget(self.btn_toggle_advanced)
        toggle_row.addStretch()
        exchange_vbox.addLayout(toggle_row)
        self.advanced_box = QWidget()
        self.advanced_box.setObjectName("syncAdvancedBox")
        advanced_vbox = QVBoxLayout(self.advanced_box)
        advanced_vbox.setContentsMargins(0, 0, 0, 0)
        advanced_vbox.setSpacing(8)
        exchange_vbox.addWidget(self.advanced_box)
        self.btn_export_evidence = QPushButton("Exportar evidências de recuperação")
        self.btn_export_evidence.setAccessibleName("Exportar evidências de recuperação")
        self.btn_export_evidence.clicked.connect(self._on_export_evidence)
        self.btn_compare_evidence = QPushButton(BTN_COMPARE)
        self.btn_compare_evidence.setAccessibleName("Comparar evidências recebidas")
        self.btn_compare_evidence.clicked.connect(self._on_compare_evidence)
        self.btn_request_evidence = QPushButton(BTN_REQUEST)
        self.btn_request_evidence.setAccessibleName("Pedir evidência atualizada ao dispositivo selecionado")
        self.btn_request_evidence.clicked.connect(self._on_request_evidence)
        self.btn_answer_request = QPushButton(BTN_ANSWER)
        self.btn_answer_request.setAccessibleName("Responder pedido de evidência do dispositivo selecionado")
        self.btn_answer_request.clicked.connect(self._on_answer_request)
        self.btn_recovery_inventory = QPushButton("Confirmações por dispositivo")
        self.btn_recovery_inventory.setAccessibleName("Ver confirmações de recuperação por dispositivo")
        self.btn_recovery_inventory.clicked.connect(self._on_recovery_inventory)
        self.btn_send_events = QPushButton(BTN_SEND_EVENTS)
        self.btn_send_events.setAccessibleName("Devolver ao dispositivo selecionado os eventos que ele pediu")
        self.btn_send_events.clicked.connect(self._on_send_events)
        self.btn_quarantine_events = QPushButton(BTN_KEEP_EVENTS)
        self.btn_quarantine_events.setAccessibleName("Guardar em quarentena, sem aplicar, eventos devolvidos")
        self.btn_quarantine_events.clicked.connect(self._on_quarantine_events)
        self.btn_apply_quarantine = QPushButton(BTN_APPLY)
        self.btn_apply_quarantine.setAccessibleName(
            "Aplicar à base os eventos guardados em quarentena, sem liberar a sincronização"
        )
        self.btn_apply_quarantine.clicked.connect(self._on_apply_quarantine)
        self.btn_release_readiness = QPushButton(BTN_READINESS)
        self.btn_release_readiness.setAccessibleName("Ver o que ainda impede liberar a sincronização bloqueada")
        self.btn_release_readiness.clicked.connect(self._on_release_readiness)
        self.btn_release_generation = QPushButton(BTN_RELEASE)
        self.btn_release_generation.setAccessibleName(
            "Liberar a sincronização bloqueada pela restauração, se não houver impedimentos"
        )
        self.btn_release_generation.clicked.connect(self._on_release_generation)
        self.btn_rotate_generation = QPushButton(BTN_ROTATE)
        self.btn_rotate_generation.setAccessibleName(
            "Recomeçar a sincronização numa geração nova, mantendo os dados desta base"
        )
        self.btn_rotate_generation.clicked.connect(self._on_rotate_generation)
        # 25/12/2026: agrupados por quem usa e na ordem de uso; linhas curtas, porque a tela precisa caber
        # em 980×620 sem rolagem horizontal.
        for caption, rows in (
            ("Recuperação — na estação restaurada, nesta ordem:", (
                (self.btn_request_evidence, self.btn_compare_evidence),
                (self.btn_quarantine_events, self.btn_apply_quarantine, self.btn_release_generation),
            )),
            ("Recuperação — na outra estação:", ((self.btn_answer_request, self.btn_send_events),)),
            ("Consultar e outras saídas:", (
                (self.btn_release_readiness, self.btn_recovery_inventory),
                (self.btn_export_evidence, self.btn_rotate_generation),
            )),
            ("Adesão de estações:", ()),
        ):
            group_label = QLabel(caption)
            group_label.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {palette.text_secondary}; background: transparent;"
            )
            advanced_vbox.addWidget(group_label)
            for buttons in rows:
                row = QHBoxLayout()
                for button in buttons:
                    row.addWidget(button)
                row.addStretch()
                advanced_vbox.addLayout(row)

        self._join_row = QHBoxLayout()
        self.btn_prepare_join = QPushButton(BTN_PREPARE_JOIN)
        self.btn_prepare_join.setAccessibleName("Preparar pacote e código de adesão para uma estação nova")
        self.btn_prepare_join.clicked.connect(self._on_prepare_join)
        self._join_row.addWidget(self.btn_prepare_join)
        self.btn_join = QPushButton("Aderir com código")
        self.btn_join.setObjectName("secondaryBtn")
        self.btn_join.setAccessibleName("Aderir esta instalação nova à sincronização da estação principal")
        self.btn_join.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_join.clicked.connect(self._on_join)
        self._join_row.addWidget(self.btn_join)
        self.btn_revoke_peer = QPushButton(BTN_REVOKE)
        self.btn_revoke_peer.setAccessibleName("Revogar de forma definitiva o dispositivo selecionado")
        self.btn_revoke_peer.clicked.connect(self._on_revoke_peer)
        self._join_row.addWidget(self.btn_revoke_peer)
        self._join_row.addStretch()
        advanced_vbox.addLayout(self._join_row)
        rejoin_row = QHBoxLayout()  # linha própria: a tela precisa caber em 980×620
        self.btn_rejoin = QPushButton(BTN_REJOIN)
        self.btn_rejoin.setAccessibleName(
            "Aderir de novo à estação principal depois de um recomeço, trocando os dados desta estação"
        )
        self.btn_rejoin.clicked.connect(self._on_rejoin)
        rejoin_row.addWidget(self.btn_rejoin)
        rejoin_row.addStretch()
        advanced_vbox.addLayout(rejoin_row)
        self._set_advanced_visible(False)
        main_layout.addWidget(exchange_group)

        # 4. Fila de Conflitos em Aberto + Comparação Lado a Lado
        conflicts_group = QGroupBox("Conflitos em aberto")
        conflicts_layout = QVBoxLayout(conflicts_group)
        conflicts_layout.setSpacing(10)

        self.table_conflicts = QTableWidget(0, 6)
        self.table_conflicts.verticalHeader().setVisible(False)
        self.table_conflicts.setTabKeyNavigation(False)
        self.table_conflicts.setAccessibleName("Tabela de conflitos de sincronização")
        self.table_conflicts.setHorizontalHeaderLabels(
            ["Entidade", "Registro", "Versão Local", "Versão Remota", "Origem Remota", "Detectado em"]
        )
        self.table_conflicts.setMinimumHeight(135)
        self.table_conflicts.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_conflicts.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_conflicts.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        configure_responsive_table(
            self.table_conflicts,
            {0: 110, 1: 140, 2: 96, 3: 106, 4: 120, 5: 145},
            fit_content_cols=(2, 3, 5),
            stretch_col=1,
        )
        self.table_conflicts.itemSelectionChanged.connect(self._on_conflict_selected)
        conflicts_layout.addWidget(self.table_conflicts, 2)

        self.lbl_conflicts_status = QLabel("Nenhum conflito em aberto.")
        self.lbl_conflicts_status.setAccessibleName("Resumo de conflitos em aberto")
        self.lbl_conflicts_status.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; border: none;"
        )
        conflicts_layout.addWidget(self.lbl_conflicts_status)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        local_box = QGroupBox("Estado Local Atual")
        local_layout = QVBoxLayout(local_box)
        self.txt_local_payload = QPlainTextEdit()
        self.txt_local_payload.setAccessibleName("Detalhes do estado local em conflito")
        self.txt_local_payload.setReadOnly(True)
        self.txt_local_payload.setPlaceholderText("Selecione um conflito acima para comparar o estado local.")
        local_layout.addWidget(self.txt_local_payload)
        splitter.addWidget(local_box)

        remote_box = QGroupBox("Estado Remoto Recebido")
        remote_layout = QVBoxLayout(remote_box)
        self.txt_remote_payload = QPlainTextEdit()
        self.txt_remote_payload.setAccessibleName("Detalhes do estado remoto em conflito")
        self.txt_remote_payload.setReadOnly(True)
        self.txt_remote_payload.setPlaceholderText("Selecione um conflito acima para comparar o estado remoto.")
        remote_layout.addWidget(self.txt_remote_payload)
        splitter.addWidget(remote_box)

        splitter.setMinimumHeight(145)
        conflicts_layout.addWidget(splitter, 2)

        tech_toggle_row = QHBoxLayout()
        self.btn_toggle_conflict_details = QPushButton("Mostrar detalhes técnicos do conflito")
        self.btn_toggle_conflict_details.setObjectName("secondaryBtn")
        self.btn_toggle_conflict_details.setCheckable(True)
        self.btn_toggle_conflict_details.setAccessibleName("Mostrar ou ocultar detalhes técnicos do conflito")
        self.btn_toggle_conflict_details.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_conflict_details.toggled.connect(self._set_conflict_details_visible)
        tech_toggle_row.addWidget(self.btn_toggle_conflict_details)
        tech_toggle_row.addStretch()
        conflicts_layout.addLayout(tech_toggle_row)

        self.conflict_technical_box = QWidget()
        tech_layout = QVBoxLayout(self.conflict_technical_box)
        tech_layout.setContentsMargins(0, 0, 0, 0)
        self.txt_conflict_technical = QPlainTextEdit()
        self.txt_conflict_technical.setAccessibleName("Detalhes técnicos e identificadores do conflito")
        self.txt_conflict_technical.setReadOnly(True)
        self.txt_conflict_technical.setMaximumHeight(140)
        self.txt_conflict_technical.setPlaceholderText(
            "Selecione um conflito para ver identificadores e dados técnicos."
        )
        tech_layout.addWidget(self.txt_conflict_technical)
        self.conflict_technical_box.setVisible(False)
        conflicts_layout.addWidget(self.conflict_technical_box)

        actions_row = QHBoxLayout()
        actions_row.addStretch()

        self.btn_keep_local = QPushButton(" Manter Estado Local")
        self.btn_keep_local.setObjectName("primaryBtn")
        self.btn_keep_local.setAccessibleName("Manter estado local para o conflito selecionado")
        self.btn_keep_local.setIcon(load_sidebar_icon("check", color="#FFFFFF", size=15))
        self.btn_keep_local.setIconSize(QSize(15, 15))
        self.btn_keep_local.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_keep_local.setEnabled(False)
        self.btn_keep_local.clicked.connect(lambda: self._on_resolve_selected(SyncResolutionStrategy.KEEP_LOCAL))
        actions_row.addWidget(self.btn_keep_local)

        self.btn_keep_remote = QPushButton("Aceitar Estado Remoto")
        self.btn_keep_remote.setObjectName("secondaryBtn")
        self.btn_keep_remote.setAccessibleName("Aceitar estado remoto para o conflito selecionado")
        self.btn_keep_remote.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_keep_remote.setEnabled(False)
        self.btn_keep_remote.clicked.connect(lambda: self._on_resolve_selected(SyncResolutionStrategy.KEEP_REMOTE))
        actions_row.addWidget(self.btn_keep_remote)

        conflicts_layout.addLayout(actions_row)
        main_layout.addWidget(conflicts_group, 1)

        # 5. Fila de Eventos Aguardando Dependência (PENDING_DEPENDENCY) com descarte explícito auditado
        pending_group = QGroupBox("Alterações que aguardam outro registro")
        pending_layout = QVBoxLayout(pending_group)
        pending_layout.setSpacing(8)

        self.table_pending = QTableWidget(0, 7)
        self.table_pending.verticalHeader().setVisible(False)
        self.table_pending.setTabKeyNavigation(False)
        self.table_pending.setAccessibleName("Tabela de eventos pendentes de sincronização")
        self.table_pending.setHorizontalHeaderLabels(
            ["Evento", "Origem", "Sequência", "Entidade", "ID do Registro", "Operação", "Por que espera"]
        )
        self.table_pending.setMinimumHeight(135)
        self.table_pending.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_pending.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_pending.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        configure_responsive_table(
            self.table_pending,
            {0: 115, 1: 105, 2: 88, 3: 110, 4: 120, 5: 100, 6: 200},
            # "Por que espera" cabe inteira e recebe a sobra (inc. 70: no exe14 ela saía cortada); o ID
            # do registro fica no mínimo, com o texto inteiro na dica.
            fit_content_cols=(2, 5, 6),
            stretch_col=6,
        )
        self.table_pending.itemSelectionChanged.connect(self._update_pending_buttons)
        pending_layout.addWidget(self.table_pending)

        self.lbl_pending_status = QLabel("Nenhuma pendência aguardando outro registro.")
        self.lbl_pending_status.setAccessibleName("Resumo de alterações aguardando outro registro")
        self.lbl_pending_status.setStyleSheet(
            f"font-size: 12px; color: {palette.text_secondary}; background: transparent; border: none;"
        )
        pending_layout.addWidget(self.lbl_pending_status)

        # Incremento 69: por que a alteração selecionada espera e o que fazer, em linguagem simples
        self.lbl_pending_explanation = QLabel(PENDING_EXPLANATION_PLACEHOLDER)
        self.lbl_pending_explanation.setWordWrap(True)
        self.lbl_pending_explanation.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_pending_explanation.setAccessibleName("Explicação da pendência selecionada")
        pending_layout.addWidget(self.lbl_pending_explanation)

        pending_actions = QHBoxLayout()
        pending_actions.addStretch()
        self.btn_reject_pending = QPushButton("Descartar Pendência Irrecuperável...")
        self.btn_reject_pending.setObjectName("dangerBtn")
        self.btn_reject_pending.setAccessibleName("Descartar pendência irrecuperável selecionada")
        self.btn_reject_pending.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reject_pending.setEnabled(False)
        self.btn_reject_pending.clicked.connect(self._on_reject_selected_pending)
        # Inc 213: depois de atualizar a estação, reaplica o que estava aguardando sem esperar outro pacote
        self.btn_retry_pending = QPushButton("Tentar aplicar de novo")
        self.btn_retry_pending.setObjectName("secondaryBtn")
        self.btn_retry_pending.setAccessibleName("Tentar aplicar de novo as pendências")
        self.btn_retry_pending.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_retry_pending.setEnabled(False)
        self.btn_retry_pending.clicked.connect(lambda: self.retry_pending())
        pending_actions.addWidget(self.btn_retry_pending)
        pending_actions.addWidget(self.btn_reject_pending)
        pending_layout.addLayout(pending_actions)
        main_layout.addWidget(pending_group, 1)
        scroll.setWidget(content)
        self.combo_peers.currentIndexChanged.connect(self._update_exchange_buttons)
        self._generation_active = False
        self._recovery_required = False
        self._shown_step = None
        self._update_exchange_buttons()
        self._update_resolution_buttons()
        self._update_pending_buttons()

    def _set_advanced_visible(self, visible: bool) -> None:
        """Mostra ou oculta a seção de ações avançadas e ajusta o texto do botão."""
        self.advanced_box.setVisible(visible)
        self.btn_toggle_advanced.setText(
            "Ocultar ações avançadas" if visible
            else "Mostrar ações avançadas (recuperação, eventos, geração e adesão)"
        )
        self.btn_toggle_advanced.setAccessibleName(self.btn_toggle_advanced.text())

    def _set_conflict_details_visible(self, visible: bool) -> None:
        """Mostra ou oculta a seção recolhível com identificadores e detalhes técnicos do conflito."""
        self.conflict_technical_box.setVisible(visible)
        self.btn_toggle_conflict_details.setText(
            "Ocultar detalhes técnicos do conflito" if visible
            else "Mostrar detalhes técnicos do conflito"
        )
        self.btn_toggle_conflict_details.setAccessibleName(self.btn_toggle_conflict_details.text())

    def _on_copy_device_id(self) -> None:
        """Copia apenas o identificador desta estação para a área de transferência."""
        if not self._local_device_id:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._local_device_id)
        self.lbl_copy_feedback.setText("Identidade copiada")
        self.lbl_copy_feedback.setVisible(True)
        self._copy_feedback_timer.start(3000)

    def _clear_copy_feedback(self) -> None:
        self.lbl_copy_feedback.setVisible(False)
        self.lbl_copy_feedback.setText("")

    def _place_join_button(self, *, in_banner: bool) -> None:
        """Exibe 'Aderir com código' no banner em estações novas e em Avançado quando há geração ativa."""
        if in_banner:
            if self._join_row.indexOf(self.btn_join) >= 0:
                self._join_row.removeWidget(self.btn_join)
            if self._banner_actions_row.indexOf(self.btn_join) < 0:
                self._banner_actions_row.insertWidget(1, self.btn_join)
        else:
            if self._banner_actions_row.indexOf(self.btn_join) >= 0:
                self._banner_actions_row.removeWidget(self.btn_join)
            if self._join_row.indexOf(self.btn_join) < 0:
                self._join_row.insertWidget(1, self.btn_join)

    def reset_session(self) -> None:
        """Limpa tabelas, seleções e timers da sincronização ao encerrar ou trocar sessão."""
        if self._copy_feedback_timer.isActive():
            self._copy_feedback_timer.stop()
        self._clear_for_restricted_access("Sessão encerrada.")

    def _clear_for_restricted_access(self, reason: str) -> None:
        """Desabilita ações e limpa seleções/dados quando a sessão não tem permissão ou falha ao carregar."""
        self._peers = []
        self._conflicts = []
        self._pending_events = []
        self._pending_inbox_count = None
        self._local_device_id = ""
        self._generation_active = False
        self._recovery_required = False

        self.lbl_generation.setText("Geração ativa: Acesso restrito")
        self.lbl_device.setText("Dispositivo local: —")
        self.lbl_device.setToolTip("")
        self.lbl_peers.setText("Dispositivos cadastrados: —")
        self.lbl_conflicts.setText("Conflitos em aberto: —")
        self.lbl_pending.setText("Pendências na caixa de entrada: —")
        self.lbl_first_setup_hint.setVisible(False)
        self.lbl_recovery_step.setVisible(False)
        self._shown_step = None
        self._clear_copy_feedback()

        self.combo_peers.clear()
        self.table_conflicts.clearSelection()
        self.table_conflicts.setRowCount(0)
        self.lbl_conflicts_status.setText("Sem permissão para visualizar conflitos.")
        self.txt_local_payload.clear()
        self.txt_remote_payload.clear()
        self.txt_conflict_technical.clear()
        self.btn_toggle_conflict_details.setChecked(False)

        self.table_pending.clearSelection()
        self.table_pending.setRowCount(0)
        self.lbl_pending_status.setText("Sem permissão para visualizar pendências.")
        self.lbl_pending_explanation.setText(PENDING_EXPLANATION_PLACEHOLDER)

        tip = as_wrapped_tooltip(reason)
        self.btn_activate_v09.setVisible(False)
        set_action_state(self.btn_activate_v09, False, tip)
        set_action_state(self.btn_copy_device_id, False, tip)
        self.chk_save_ack.setEnabled(False)
        self.chk_save_ack.setToolTip(tip)
        set_action_state(self.btn_toggle_conflict_details, False, tip)
        for button in (
            self.btn_export_pkg,
            self.btn_import_pkg,
            self.btn_import_ack,
            self.btn_keep_local,
            self.btn_keep_remote,
            self.btn_reject_pending,
            self.btn_retry_pending,
            self.btn_prepare_join,
            self.btn_join,
            self.btn_rejoin,
            self.btn_revoke_peer,
            self.btn_export_evidence,
            self.btn_compare_evidence,
            self.btn_request_evidence,
            self.btn_answer_request,
            self.btn_recovery_inventory,
            self.btn_send_events,
            self.btn_quarantine_events,
            self.btn_apply_quarantine,
            self.btn_release_readiness,
            self.btn_release_generation,
            self.btn_rotate_generation,
        ):
            set_action_state(button, False, tip)

    def refresh(self) -> None:
        """Recarrega indicadores, lista de peers, conflitos e pendências via SyncManagementService."""
        try:
            overview = self.sync_service.get_overview()
            self._peers = self.sync_service.list_peers()
            self._conflicts = self.sync_service.list_open_conflicts()
            self._pending_events = self.sync_service.list_pending_dependency_events()
        except Exception as exc:
            logger.warning("Falha ao carregar a sincronização: %s", exc)
            msg = plain_error_text(exc, action="carregar os dados da sincronização")
            self._clear_for_restricted_access(msg)
            QMessageBox.warning(self, "Sincronização", msg)
            return

        gen_short = overview.active_generation_id[:8] if overview.active_generation_id else "Não ativada"
        self._recovery_required = overview.recovery_required
        if overview.recovery_required and not self.btn_toggle_advanced.isChecked():
            self.btn_toggle_advanced.setChecked(True)  # a liberação não pode ficar escondida
        self.lbl_generation.setText(
            f"Recuperação necessária: {gen_short}" if overview.recovery_required else f"Geração ativa: {gen_short}"
        )
        if overview.recovery_required:
            diagnostic = self.sync_service.get_recovery_diagnostic()
            self.lbl_generation.setToolTip(as_wrapped_tooltip(
                f"Base restaurada em modo de consulta. Eventos locais preservados: {diagnostic.local_event_count}; "
                f"última sequência local: {diagnostic.last_local_sequence}. "
                "Esses dados não comprovam o estado dos outros dispositivos. "
                "A retomada exige recuperação coordenada."
            ))
        else:
            self.lbl_generation.setToolTip(as_wrapped_tooltip(GENERATION_HELP))
        self.lbl_device.setText(f"Dispositivo local: {overview.local_device_id[:8]}")
        self.lbl_device.setToolTip(
            as_wrapped_tooltip(f"Identidade completa deste computador: {overview.local_device_id}")
        )
        self._local_device_id = overview.local_device_id
        set_action_state(
            self.btn_copy_device_id,
            bool(self._local_device_id),
            as_wrapped_tooltip("Identidade do dispositivo indisponível no momento."),
        )
        self.lbl_peers.setText(f"Dispositivos cadastrados: {overview.peers_count}")
        self.lbl_conflicts.setText(f"Conflitos em aberto: {overview.open_conflicts_count}")
        self.lbl_pending.setText(f"Pendências na caixa de entrada: {overview.pending_inbox_count}")
        self._pending_inbox_count = overview.pending_inbox_count

        can_manage = SessionContext.has_permission(Permission.SYNC_MANAGE_DEVICE)
        is_fresh_station = overview.active_generation_id is None
        self._generation_active = bool(overview.active_generation_id) and not overview.recovery_required
        self.lbl_first_setup_hint.setVisible(is_fresh_station and can_manage)
        self.btn_activate_v09.setVisible(is_fresh_station and can_manage)
        set_action_state(
            self.btn_activate_v09,
            is_fresh_station and can_manage,
            as_wrapped_tooltip(
                "A sincronização já está ativada nesta estação."
                if not is_fresh_station
                else "Seu perfil não tem permissão para ativar a sincronização."
            ),
        )
        self._place_join_button(in_banner=is_fresh_station)
        self.btn_join.setVisible(True if not is_fresh_station else can_manage)
        # 25/12/2026: só a principal prepara adesão, porque só ela repassa os lançamentos às outras.
        hub = next((p for p in self._peers if p.role == SyncPeerRole.HUB.value and p.has_active_pairing), None)
        set_action_state(
            self.btn_prepare_join,
            self._generation_active and can_manage and hub is None,
            as_wrapped_tooltip(
                "Seu perfil não tem permissão para preparar adesões."
                if not can_manage
                else (
                    "Conclua a recuperação antes de preparar adesões."
                    if self._recovery_required
                    else (
                        "Ative a sincronização antes de preparar a adesão de outra estação."
                        if hub is None
                        else f"A adesão de outra estação é preparada em «{hub.device_name}», a estação principal."
                    )
                )
            ),
        )
        set_action_state(
            self.btn_join,
            is_fresh_station and can_manage,
            as_wrapped_tooltip(
                "Seu perfil não tem permissão para aderir esta estação."
                if not can_manage
                else "Esta estação já possui sincronização configurada. Para retornar após um recomeço, "
                "use “Readesão com troca dos dados”."
            ),
        )
        # Decisão D2 (5/12/2026): a readesão é feita nas outras estações. O botão só fica ativo em quem
        # já aderiu a uma estação principal (conhece um par com papel HUB); na principal fica desativado,
        # com dica. A recusa do serviço continua como segunda barreira.
        is_principal = overview.active_generation_id is not None and not any(
            peer.role == SyncPeerRole.HUB.value for peer in self._peers
        )
        rejoin_reason = ""
        if is_principal:
            rejoin_reason = (
                "Esta é a estação principal: a readesão é feita nas outras estações, com o pacote preparado "
                "aqui em “Preparar adesão de estação”."
            )
        elif is_fresh_station:
            rejoin_reason = "Instalação nova: use “Aderir com código”."
        elif not can_manage:
            rejoin_reason = "Seu perfil não tem permissão para fazer readesão."
        set_action_state(
            self.btn_rejoin,
            overview.active_generation_id is not None and not is_principal and can_manage,
            as_wrapped_tooltip(rejoin_reason) if rejoin_reason else "",
        )

        # Popula combo de peers
        prev_peer = self.combo_peers.currentData()
        self.combo_peers.clear()
        names = self._device_names()
        for peer in self._peers:
            status = "Pareamento ativo" if peer.has_active_pairing else "Sem pareamento ativo"
            if peer.status == SyncPeerStatus.REVOKED.value:
                status = "Acesso revogado"
            self.combo_peers.addItem(f"{names[peer.peer_id]} ({status})", peer.peer_id)
            self.combo_peers.setItemData(
                self.combo_peers.count() - 1,
                f"Último envio: {peer.last_sent_sequence} • Último comprovante: "
                f"{peer.last_acknowledged_custody_sequence}",
                Qt.ItemDataRole.ToolTipRole,
            )
        if prev_peer is not None:
            idx = self.combo_peers.findData(prev_peer)
            if idx >= 0:
                self.combo_peers.setCurrentIndex(idx)

        self._update_exchange_buttons()

        names = self._device_names()

        # Popula tabela de conflitos
        self.table_conflicts.clearSelection()
        self.table_conflicts.setRowCount(len(self._conflicts))
        for row_idx, conf in enumerate(self._conflicts):
            timestamp = _format_local_datetime(conf.detected_at_utc)
            origin_label = (
                _station_text(names, conf.remote_origin_device_id)
                if conf.remote_origin_device_id
                else "—"
            )
            record_label = _extract_payload_summary(
                conf.local_payload_pretty, conf.remote_payload_pretty, conf.entity_id, conf.names
            )
            values = (
                _entity_text(conf.entity_type),
                record_label,
                f"v{conf.local_version}",
                f"v{conf.remote_version}",
                origin_label,
                timestamp,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(conf.entity_id if column == 1 else value)
                self.table_conflicts.setItem(row_idx, column, item)
        finalize_table_display(self.table_conflicts)
        conflict_count = len(self._conflicts)
        self.lbl_conflicts_status.setText(
            "Nenhum conflito em aberto."
            if conflict_count == 0
            else f"{format_count(conflict_count)} {plural(conflict_count, 'conflito em aberto', 'conflitos em aberto')}."
        )

        self.txt_local_payload.clear()
        self.txt_remote_payload.clear()
        self.txt_conflict_technical.clear()
        set_action_state(
            self.btn_toggle_conflict_details,
            conflict_count > 0,
            as_wrapped_tooltip("Não há conflitos em aberto para inspecionar."),
        )
        if conflict_count == 0:
            self.btn_toggle_conflict_details.setChecked(False)
        self._update_resolution_buttons()

        # Popula tabela de eventos pendentes de dependência (PENDING_DEPENDENCY)
        self.table_pending.clearSelection()
        self.table_pending.setRowCount(len(self._pending_events))
        for row_idx, pend in enumerate(self._pending_events):
            values = (
                pend.event_id,
                _station_text(names, pend.origin_device_id),
                str(pend.sequence),
                _entity_text(pend.entity_type),
                pend.entity_id,
                OPERATION_LABELS.get(pend.operation, pend.operation),
                self.pending_reason_short(pend),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(self.explain_pending(pend, names) if column == 6 else value)
                self.table_pending.setItem(row_idx, column, item)
        finalize_table_display(self.table_pending)
        pending_count = len(self._pending_events)
        self.lbl_pending_status.setText(
            "Nenhuma pendência aguardando outro registro."
            if pending_count == 0
            else (
                f"{format_count(pending_count)} "
                f"{plural(pending_count, 'pendência aguardando outro registro', 'pendências aguardando outro registro')}."
            )
        )
        self._update_pending_buttons()
        self._show_recovery_step()
        self.recovery_state_changed.emit()

    @staticmethod
    def pending_reason_short(pend: SyncPendingEventDTO) -> str:
        """Resumo de uma linha para a coluna "Por que espera"."""
        if pend.needs_update:
            return "Versão mais nova: atualize esta estação"
        if not pend.waiting_on_entity_type:
            return "Registro ainda não chegou"
        label = _entity_text(pend.waiting_on_entity_type)
        refused = "recusada" if pend.waiting_on_entity_type in FEMININE_ENTITIES else "recusado"
        why = "formato diferente" if pend.waiting_on_rejection_code == "NON_CANONICAL_PAYLOAD" else "dado inválido"
        return f"{label} {refused} ({why})"

    @staticmethod
    def explain_pending(pend: SyncPendingEventDTO, device_names: Mapping[str, str] | None = None) -> str:
        """Por que a alteração espera, o que fazer e o que ela segura, para o produtor.

        Registro esperado recusado (incremento 68, "Recusar fora do padrão"): nada dele foi gravado.
        Roteiro de relançamento (incremento 72, ensaiado ponta a ponta com duas estações): na origem,
        cancelar o registro recusado e relançá-lo inteiro; trocar os pacotes; aqui, descartar com um só
        motivo todas as pendências que o esperam (o item e o cancelamento; incremento 75, decisão
        "Descartar todas de uma vez"). No fim, as duas estações
        ficam com o mesmo estoque e as mesmas vendas válidas. Relançar sem cancelar a antiga deixaria a
        venda contada duas vezes na origem.
        Registro que não chegou: costuma se resolver sozinho quando o pacote dele for importado.
        """
        names = device_names or {}
        origin = _station_text(names, pend.origin_device_id)
        if pend.needs_update:
            lines = [
                (f"«{origin}» enviou um tipo de registro que esta estação ainda não conhece: ela está numa "
                "versão mais antiga do Nexotiva. Nada foi perdido: o registro fica guardado aqui."),
                "Como resolver:",
                "1. Atualize esta estação para a mesma versão das outras.",
                ("2. Volte a esta tela e use “Tentar aplicar de novo”. Não dá para descartar: o registro "
                "se perderia e o que veio depois entraria sem ele."),
            ]
        elif pend.waiting_on_entity_type:
            label = _entity_text(pend.waiting_on_entity_type)
            short_id = (pend.waiting_on_entity_id or "")[:8]
            why = (
                "veio num formato diferente do que o Nexotiva guarda"
                if pend.waiting_on_rejection_code == "NON_CANONICAL_PAYLOAD"
                else "tinha dado inválido"
            )
            if pend.waiting_on_entity_id == pend.entity_id and pend.operation != "CREATE":
                lines = [
                    (f"É uma alteração (por exemplo, o cancelamento) de um registro de {label} ({short_id}) que "
                    f"«{origin}» enviou e que foi recusado: {why}. Como ele nunca foi gravado nesta estação, "
                    "a alteração também não pode ser aplicada."),
                ]
            else:
                lines = [
                    (f"Espera um registro de {label} ({short_id}) que «{origin}» enviou e que foi recusado: "
                    f"{why}, e nada dele foi gravado nesta estação."),
                ]
            lines += [
                "Como resolver:",
                (f"1. Em «{origin}»: cancele esse registro e relance-o inteiro, de novo. Não relance sem "
                "cancelar o antigo: lá ele ficaria contado duas vezes."),
                "2. Troque os pacotes entre as estações.",
                ("3. Aqui: selecione esta pendência e use “Descartar Pendência Irrecuperável…”. Com um só motivo, "
                "o sistema descarta juntas todas as pendências que esperam esse registro (o item e o "
                "cancelamento), e cada uma fica registrada na auditoria."),
            ]
        else:
            lines = [
                ("Espera um registro que ainda não chegou a esta estação. Costuma se resolver sozinho quando o "
                "pacote com ele for importado; descarte só se tiver certeza de que ele nunca virá."),
            ]
        count = pend.blocked_after_count
        if count:
            held = "1 alteração seguinte" if count == 1 else f"{count} alterações seguintes"
            verb = "fica guardada sem ser aplicada" if count == 1 else "ficam guardadas sem ser aplicadas"
            lines.append(f"Enquanto isso, {held} de «{origin}» {verb}.")
        if pend.waiting_on_entity_type and pend.waiting_on_rejection_reason:
            lines.append(f"Detalhe técnico: {SyncView._plain_pending_detail(pend.waiting_on_rejection_reason)}")
        return "\n".join(lines)

    @staticmethod
    def _plain_pending_detail(reason: str) -> str:
        """Traduz nomes internos de entidades e campos no detalhe exibido ao operador."""
        replacements = (
            *((f"'{name}'", label) for name, label in ENTITY_LABELS.items()),
            ("'Production'", "Produção"),
            ("'Transaction'", "Lançamento financeiro"),
            ("sale_date", "data da venda"),
            ("production_date", "data da produção"),
            ("transaction_date", "data do lançamento"),
        )
        cleaned = reason
        for raw, label in replacements:
            cleaned = cleaned.replace(raw, label)
        return cleaned

    def _update_exchange_buttons(self) -> None:
        peer_id = self.combo_peers.currentData()
        peer = next((candidate for candidate in self._peers if candidate.peer_id == peer_id), None)
        has_exec = SessionContext.has_permission(Permission.SYNC_EXECUTE)
        has_manage = SessionContext.has_permission(Permission.SYNC_MANAGE_DEVICE)
        enabled = (
            self._generation_active
            and has_exec
            and peer is not None
            and peer.has_active_pairing
            and peer.status != SyncPeerStatus.REVOKED.value
        )
        guidance = "Selecione um dispositivo pareado para trocar arquivos."
        if peer is not None and peer.status == SyncPeerStatus.REVOKED.value:
            guidance = (
                f"O acesso de «{peer.device_name}» foi revogado. Não é possível trocar arquivos com ele."
            )
        elif peer is not None and not peer.has_active_pairing:
            guidance = (
                f"«{peer.device_name}» não tem pareamento ativo nesta geração da sincronização. Depois de um "
                f"recomeço, use “Preparar adesão de estação” aqui e, no «{peer.device_name}», use "
                "“Readesão com troca dos dados”."
            )
        if not self._generation_active:
            guidance = "Ative a sincronização ou conclua a adesão para trocar arquivos."
            if self._recovery_required:
                guidance = (
                    "Base restaurada: realize recuperação coordenada com as outras estações "
                    "antes de trocar arquivos."
                )
        elif not has_exec:
            guidance = "Seu perfil não tem permissão para trocar arquivos."
        wrapped_guidance = as_wrapped_tooltip(guidance)
        self.combo_peers.setToolTip("" if enabled else wrapped_guidance)
        for button in (self.btn_export_pkg, self.btn_import_pkg, self.btn_import_ack):
            set_action_state(button, enabled, wrapped_guidance)
        self.chk_save_ack.setEnabled(enabled)
        if not enabled:
            self.chk_save_ack.setToolTip(wrapped_guidance)
        else:
            self.chk_save_ack.setToolTip(
                as_wrapped_tooltip(
                    "Marcado: ao importar um pacote, salva o comprovante (.coopera-data) "
                    "para levar de volta à estação de origem. Desmarque para importar sem comprovante."
                )
            )
        evidence_enabled = bool(
            (self._generation_active or self._recovery_required)
            and has_exec
            and peer is not None
            and peer.has_active_pairing
            and peer.status != SyncPeerStatus.REVOKED.value
        )
        evidence_reason = (
            wrapped_guidance
            if not evidence_enabled
            else ""
        )
        for button in (
            self.btn_export_evidence, self.btn_compare_evidence,
            self.btn_request_evidence, self.btn_answer_request,
            self.btn_send_events, self.btn_quarantine_events,
        ):
            set_action_state(button, evidence_enabled, evidence_reason)
        set_action_state(
            self.btn_recovery_inventory,
            bool(self._generation_active or self._recovery_required),
            as_wrapped_tooltip("Ative a sincronização para consultar confirmações por dispositivo."),
        )
        revoke_enabled = bool(
            peer is not None and peer.status != SyncPeerStatus.REVOKED.value and has_manage
        )
        revoke_reason = (
            "Seu perfil não tem permissão para revogar dispositivos."
            if not has_manage
            else (
                "Este dispositivo já teve o acesso revogado."
                if peer is not None and peer.status == SyncPeerStatus.REVOKED.value
                else "Selecione um dispositivo cadastrado para revogar."
            )
        )
        set_action_state(self.btn_revoke_peer, revoke_enabled, as_wrapped_tooltip(revoke_reason))
        recovery_only_reason = as_wrapped_tooltip(
            "Disponível apenas quando a base restaurada precisa de recuperação."
        )
        recovery_manage_reason = as_wrapped_tooltip(
            "Seu perfil não tem permissão para liberar ou recomeçar a geração."
            if self._recovery_required and not has_manage
            else "Disponível apenas quando a base restaurada precisa de recuperação."
        )
        set_action_state(self.btn_release_readiness, bool(self._recovery_required), recovery_only_reason)
        set_action_state(
            self.btn_release_generation,
            bool(self._recovery_required) and has_manage,
            recovery_manage_reason,
        )
        set_action_state(
            self.btn_apply_quarantine,
            bool(self._recovery_required) and has_manage,
            recovery_manage_reason,
        )
        set_action_state(
            self.btn_rotate_generation,
            bool(self._recovery_required) and has_manage,
            recovery_manage_reason,
        )

    def _selected_conflict(self) -> SyncConflictDTO | None:
        rows = self.table_conflicts.selectionModel().selectedRows()
        row = rows[0].row() if rows else -1
        if 0 <= row < len(self._conflicts):
            return self._conflicts[row]
        return None

    def _selected_pending(self) -> SyncPendingEventDTO | None:
        rows = self.table_pending.selectionModel().selectedRows()
        row = rows[0].row() if rows else -1
        if 0 <= row < len(self._pending_events):
            return self._pending_events[row]
        return None

    def _update_pending_buttons(self) -> None:
        selected = self._selected_pending()
        has_perm = SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT)
        can_reject = (
            selected is not None and not selected.needs_update and not self._recovery_required and has_perm
        )
        if not has_perm:
            reason = "Seu perfil não tem permissão para descartar pendências."
        elif selected is not None and selected.needs_update:
            reason = "Este registro veio de uma versão mais nova: atualize esta estação em vez de descartar."
        elif self._recovery_required:
            reason = "Conclua a recuperação antes de descartar pendências."
        elif not self._pending_events:
            reason = "Não há pendências aguardando outro registro."
        else:
            reason = "Selecione uma pendência na tabela para descartar."
        set_action_state(self.btn_reject_pending, can_reject, as_wrapped_tooltip(reason))
        can_retry = bool(self._pending_events) and not self._recovery_required and SessionContext.has_permission(
            Permission.SYNC_EXECUTE
        )
        if not SessionContext.has_permission(Permission.SYNC_EXECUTE):
            retry_reason = "Seu perfil não tem permissão para aplicar pendências."
        elif self._recovery_required:
            retry_reason = "Conclua a recuperação antes de aplicar pendências."
        elif not self._pending_events:
            retry_reason = "Não há pendências aguardando."
        else:
            retry_reason = "Aplica de novo o que estiver pronto, por exemplo depois de atualizar esta estação."
        set_action_state(self.btn_retry_pending, can_retry, as_wrapped_tooltip(retry_reason))
        self.lbl_pending_explanation.setText(
            self.explain_pending(selected, self._device_names()) if selected else PENDING_EXPLANATION_PLACEHOLDER
        )

    def retry_pending(self, *, notify: bool = True) -> int:
        """Tenta aplicar de novo as pendências (Inc 213) e devolve quantas alterações entraram."""
        try:
            summaries = self.sync_service.retry_pending_events()
        except Exception as exc:
            # Inc 215: cada origem é gravada à parte; as anteriores podem já ter entrado.
            self.refresh()
            self._show_operation_error(
                "Erro ao Aplicar Pendências",
                exc,
                self._failure_text(exc, "aplicar as pendências")
                + "\n\nAs alterações que já entraram continuam aplicadas.",
            )
            return 0
        self.refresh()
        applied = sum(s.applied_count for s in summaries)
        if notify:
            deferred = any(not s.resumed for s in summaries)
            QMessageBox.information(
                self,
                "Pendências (Tentativa Adiada)" if deferred else "Pendências",
                retry_result_text(summaries, self._pending_inbox_count),
            )
        return applied

    def reject_selected_pending(self, reason: str, *, confirm: bool = True) -> bool:
        """Descarta explicitamente a pendência selecionada com motivo obrigatório e auditoria.

        Se ela espera um registro recusado, descarta de uma vez todas as que esperam esse registro
        (decisão "Descartar todas de uma vez", incremento 75); senão, só ela.
        """
        pend = self._selected_pending()
        if pend is None:
            return False
        clean_reason = reason.strip()
        if not clean_reason:
            QMessageBox.warning(
                self,
                "Motivo Obrigatório",
                "Informe o motivo explícito para descartar o evento pendente.",
            )
            return False
        if pend.waiting_on_entity_id and pend.waiting_on_rejection_code:
            return self._reject_all_waiting_on(pend, clean_reason, confirm=confirm)

        if confirm:
            names = self._device_names()
            origin = _station_text(names, pend.origin_device_id)
            entity_label = _entity_text(pend.entity_type)
            reply = QMessageBox.question(
                self,
                "Confirmar Descarte de Pendência",
                f"Descartar definitivamente a alteração pendente de {entity_label} "
                f"(origem «{origin}», sequência {pend.sequence})?\n\n"
                f"Motivo: {clean_reason}\n\n"
                "Esta ação será registrada na trilha de auditoria e destravará os eventos seguintes.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        try:
            summary = self.sync_service.reject_pending_dependency_event(pend.event_id, reason=clean_reason)
            self._last_pending_reject_summary = summary
            self.refresh()
            if confirm and not summary.resumed:
                QMessageBox.information(
                    self,
                    "Pendência Descartada (Retomada Adiada)",
                    "O evento pendente foi descartado e registrado na trilha de auditoria.\n\n"
                    f"{summary.resume_deferred_reason or 'A retomada automática da origem aguarda reativação.'}",
                )
            return True
        except Exception as exc:
            self._show_operation_error(
                "Erro ao Descartar Pendência",
                exc,
                self._failure_text(exc, "descartar a pendência"),
            )
            return False

    def _reject_all_waiting_on(self, pend: SyncPendingEventDTO, reason: str, *, confirm: bool) -> bool:
        """Um pedido para todas as pendências que esperam o registro recusado que ``pend`` espera."""
        label = _entity_text(pend.waiting_on_entity_type)
        record = f"{label} ({(pend.waiting_on_entity_id or '')[:8]})"
        if confirm:
            reply = QMessageBox.question(
                self,
                "Confirmar Descarte das Pendências",
                f"Descartar definitivamente todas as pendências que esperam o registro de {record} recusado? "
                "Entram também as que aparecerem enquanto o recebimento retoma (por exemplo, o cancelamento).\n\n"
                f"Motivo: {reason}\n\n"
                "Cada descarte será registrado na trilha de auditoria e destravará os eventos seguintes.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False
        try:
            discarded = self.sync_service.reject_pending_waiting_on(pend.waiting_on_entity_id, reason=reason)
        except Exception as exc:
            self.refresh()
            self._show_operation_error(
                "Erro ao Descartar Pendências",
                exc,
                self._failure_text(exc, "descartar todas as pendências")
                + "\n\nAs que já foram descartadas continuam descartadas e registradas na auditoria.",
            )
            return False
        self.refresh()
        if confirm:
            count = len(discarded)
            kinds = ", ".join(
                f"{_entity_text(d.entity_type)} ({d.entity_id[:8]})" for d in discarded
            )
            text = (
                f"{format_count(count)} {plural(count, 'pendência descartada', 'pendências descartadas')}: {kinds}. "
                "Ficam registradas na trilha de auditoria."
            )
            if discarded and not discarded[-1].resumed:
                text += "\n\nA retomada do recebimento dessa estação aguarda reativação."
            QMessageBox.information(self, "Pendências Descartadas", text)
        return True

    def _on_reject_selected_pending(self) -> None:
        pend = self._selected_pending()
        if pend is None:
            return
        names = self._device_names()
        origin = _station_text(names, pend.origin_device_id)
        entity_label = _entity_text(pend.entity_type)
        reason = self._prompt_required_text(
            "Motivo do Descarte da Pendência",
            f"{self.explain_pending(pend, names)}\n\n"
            f"Informe o motivo para descartar a pendência de {entity_label}\n"
            f"(origem «{origin}», sequência {pend.sequence}):",
            empty_message="Informe o motivo do descarte antes de continuar.",
        )
        if reason is None:
            return
        self.reject_selected_pending(reason, confirm=True)

    def _update_resolution_buttons(self) -> None:
        selected = self._selected_conflict()
        has_perm = SessionContext.has_permission(Permission.SYNC_RESOLVE_CONFLICT)
        can_resolve = selected is not None and not self._recovery_required and has_perm
        if not has_perm:
            reason = "Seu perfil não tem permissão para resolver conflitos."
        elif self._recovery_required:
            reason = "Conclua a recuperação antes de resolver conflitos."
        elif not self._conflicts:
            reason = "Não há conflitos em aberto para resolver."
        else:
            reason = "Selecione um conflito na tabela para escolher a versão válida."
        tip = as_wrapped_tooltip(reason)
        set_action_state(self.btn_keep_local, can_resolve, tip)
        set_action_state(self.btn_keep_remote, can_resolve, tip)

    def _on_conflict_selected(self) -> None:
        conf = self._selected_conflict()
        if conf is None:
            self.txt_local_payload.clear()
            self.txt_remote_payload.clear()
            self.txt_conflict_technical.clear()
        else:
            self.txt_local_payload.setPlainText(
                _format_conflict_side_ptbr(
                    conf.local_payload_pretty, conf.remote_payload_pretty, side="local",
                    entity_type=conf.entity_type, names=conf.names,
                )
            )
            self.txt_remote_payload.setPlainText(
                _format_conflict_side_ptbr(
                    conf.local_payload_pretty, conf.remote_payload_pretty, side="remote",
                    entity_type=conf.entity_type, names=conf.names,
                )
            )
            self.txt_conflict_technical.setPlainText(
                _format_conflict_technical(conf, self._device_names())
            )
        self._update_resolution_buttons()

    def _prompt_required_text(
        self,
        title: str,
        label: str,
        *,
        initial: str = "",
        multiline: bool = False,
        empty_message: str,
    ) -> str | None:
        """Solicita texto obrigatório; em branco exibe aviso e mantém o diálogo aberto."""
        current, label = initial, in_lines(label)
        while True:
            if multiline:
                value, ok = QInputDialog.getMultiLineText(self, title, label, current)
            else:
                value, ok = QInputDialog.getText(self, title, label, text=current)
            if not ok:
                return None
            cleaned = value.strip()
            if cleaned:
                return cleaned
            QMessageBox.warning(self, title, empty_message)
            current = ""

    def _on_prepare_join(self) -> None:
        title = "Preparar adesão de estação"
        spoke_id = self._prompt_required_text(
            title,
            "Identidade completa da estação que vai aderir (na tela de sincronização dela, "
            "use “Copiar identidade” ao lado de “Dispositivo local”):",
            empty_message="Informe a identidade completa da estação antes de continuar.",
        )
        if spoke_id is None:
            return
        # Confere já (só leitura): recusa ou pergunta antes de pedir nomes e onde salvar.
        try:
            checked = self.sync_service.check_join_preparation(spoke_device_id=spoke_id)
        except Exception as exc:
            QMessageBox.warning(self, "Adesão não preparada", self._refusal_text(exc))
            return
        if checked.station_only and not self._confirm_station_only(title, checked.station_only):
            return
        confirmed = False
        if checked.needs_reissue_confirmation:
            if not self._confirm_join_reissue(title, checked.known_name or spoke_id,
                                              checked.previous_package_path):
                return
            confirmed = True
        known = next((p for p in self._peers if p.peer_id == spoke_id), None)
        if confirmed:
            label = "Pacote novo para esta estação (o anterior deixará de valer).\nConfirme o nome da estação:"
            known_name = checked.known_name or ""
        elif known is not None and known.has_active_pairing:
            label = ("Esta estação já está pareada aqui. Um pacote novo só é possível se o anterior "
                     "nunca foi usado; isso será conferido antes.\nConfirme o nome da estação:")
            known_name = known.device_name
        elif known is not None:
            label = ("Esta estação já é conhecida aqui, então o pacote será de readesão.\n"
                     "Confirme o nome da estação:")
            known_name = known.device_name
        else:
            label = "Nome da estação nova:"
            known_name = ""
        spoke_name = self._prompt_required_text(
            title,
            label,
            initial=known_name,
            empty_message="Informe o nome da estação antes de continuar.",
        )
        if spoke_name is None:
            return
        hub_name = self._prompt_required_text(
            title,
            "Nome desta estação, como a outra estação vai vê-la (por exemplo, Sede):",
            initial=self.sync_service.suggest_hub_device_name(),
            empty_message="Informe o nome desta estação antes de continuar.",
        )
        if hub_name is None:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Salvar pacote de adesão", default_export_path("adesao.coopera-join"), "Pacote de adesão (*.coopera-join)",
        )
        if not out_path:
            return
        request = {"spoke_device_id": spoke_id, "spoke_device_name": spoke_name,
                   "output_path": out_path, "hub_device_name": hub_name}
        if confirmed:
            request["replace_unused_join"] = True
        try:
            try:
                result = self.sync_service.export_join_package(**request)
            except SyncJoinReissueRequiredError as asked:  # o estado mudou depois da conferência
                if not self._confirm_join_reissue(title, asked.station_name, asked.previous_package_path):
                    return
                result = self.sync_service.export_join_package(**{**request, "replace_unused_join": True})
        except Exception as exc:
            QMessageBox.warning(self, "Adesão não preparada", self._refusal_text(exc))
            return
        box = QMessageBox(self)
        box.setWindowTitle("Código de adesão")
        box.setText(self.format_join_issued(result))
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.exec()
        self.refresh()

    def _confirm_station_only(self, title: str, found: tuple[tuple[str, int], ...]) -> bool:
        """O que a outra estação não vai ver. Entrar na rede não muda isso (25/12/2026)."""
        listed = "\n".join(f"• {label}: {total}" for label, total in found)
        reply = QMessageBox.question(
            self, title,
            f"Esta estação tem lançamentos que ficam só aqui, e a outra estação não vai vê-los:\n\n{listed}\n\n"
            "Uma reserva feita aqui, por exemplo, não aparece lá. Continue lançando esses módulos sempre nesta "
            "estação.\n\nO preço só é fixado aqui, na estação principal, inclusive o das liberações feitas na outra "
            "estação. Lá, o botão Fixar Preço fica desligado.\n\nPreparar a adesão?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _confirm_join_reissue(self, title: str, name: str, previous_package_path: str | None = None) -> bool:
        """Aviso antes de substituir um pacote de adesão sem uso (código perdido). Padrão: não."""
        if previous_package_path:
            old_file = (f"O arquivo do pacote anterior está em:\n{file_location_text(previous_package_path)}\n"
                        "Depois de preparar o novo, apague esse arquivo: ele não servirá mais.\n\n")
        else:
            old_file = "Se você ainda tiver o arquivo do pacote anterior, apague-o depois: ele não servirá mais.\n\n"
        reply = QMessageBox.question(
            self, title,
            f"Já foi preparado um pacote de adesão para «{name}», e esta estação ainda não recebeu nada dela.\n\n"
            "Prepare outro só se o código daquele pacote se perdeu (por exemplo, o programa fechou antes "
            "de mostrá-lo).\n\n"
            "O pacote anterior deixa de valer. Se a estação já aderiu com ele, ela deixa de sincronizar "
            "com esta estação e terá de ser reinstalada; o que foi lançado nela depois da adesão terá "
            "de ser lançado de novo.\n\n"
            f"{old_file}"
            "Preparar outro pacote?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    @staticmethod
    def format_join_issued(result: JoinPackageIssuedDTO) -> str:
        return (
            f"Pacote de adesão salvo em:\n{file_location_text(result.package_path)}\n\n"
            "CÓDIGO DE ADESÃO (anote agora; ele não será mostrado de novo):\n\n"
            f"    {result.join_code}\n\n"
            f"Leve o pacote até a estação “{result.spoke_device_name}” e digite o código lá, em "
            f"“{'Readesão com troca dos dados' if result.is_rejoin else 'Aderir com código'}”. "
            "Não envie o código junto com o arquivo.\n"
            f"Registros no pacote: {result.entities_count}."
            + (f"\n\nO pacote anterior, que não vale mais, continua em:\n"
               f"{file_location_text(result.superseded_package_path)}\n"
               "Apague esse arquivo para não confundir." if result.superseded_package_path else "")
        )

    def _on_join(self) -> None:
        local_id = getattr(self, "_local_device_id", "")
        reply = QMessageBox.question(
            self, "Aderir com código",
            f"A identidade deste computador é:\n\n{local_id}\n\n"
            "O responsável pela estação principal precisa dela para preparar o pacote. "
            "A adesão é feita numa instalação nova, sem cadastros nem lançamentos. Para a estação que "
            "ficou na geração encerrada pelo recomeço, use “Readesão com troca dos dados”. "
            "Você já tem o pacote de adesão e o código?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        package_path, _ = QFileDialog.getOpenFileName(
            self, "Abrir pacote de adesão", "", "Pacote de adesão (*.coopera-join)",
        )
        if not package_path:
            return
        code = self._prompt_required_text(
            "Aderir com código",
            "Código de adesão mostrado na estação principal:",
            empty_message="Digite o código de adesão antes de continuar.",
        )
        if code is None:
            return
        options: dict = {}
        try:
            needs_replacement = self.sync_service.join_needs_data_replacement()
        except Exception as exc:
            QMessageBox.warning(self, "Adesão não realizada", self._refusal_text(exc))
            return
        if needs_replacement:
            reply = QMessageBox.question(
                self, "Readesão com troca dos dados", self.rejoin_warning(),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            backup_dir = QFileDialog.getExistingDirectory(self, "Pasta para o backup antes da readesão")
            if not backup_dir:
                return
            report_path, _ = QFileDialog.getSaveFileName(
                self, "Salvar planilha do que só esta estação tem", default_export_path("lancamentos-so-nesta-estacao.csv"),
                "Planilha CSV (*.csv)",
            )
            if not report_path:
                return
            options = {"replace_local_data": True, "backup_dir": backup_dir, "report_path": report_path}
        try:
            result = self.sync_service.import_join_package(package_path=package_path, join_code=code, **options)
        except Exception as exc:
            title = "Adesão já feita" if isinstance(exc, SyncOperationAlreadyDoneError) else "Adesão não realizada"
            QMessageBox.warning(self, title, self._refusal_text(exc))
            return
        QMessageBox.information(self, "Adesão concluída", self.format_join_accepted(result))
        self.refresh()

    def _on_rejoin(self) -> None:
        """Readesão com troca dos dados: prévia só de leitura antes de pedir backup e planilha."""
        try:
            identity = self.sync_service.get_rejoin_identity()
        except Exception as exc:
            self._warn_rejoin_refused(exc)
            return
        local_id = identity.device_id
        if identity.already_used:
            self._offer_new_identity(
                f"Este computador já participou desta sincronização com a identidade:\n\n{local_id}\n\n"
                "A estação principal não aceita a mesma identidade de novo, porque a numeração dos lançamentos se "
                "repetiria.")
            return
        reply = QMessageBox.question(
            self, "Readesão com troca dos dados",
            f"A identidade deste computador é:\n\n{local_id}\n\n"
            "A readesão serve para a estação que ficou na geração encerrada quando a estação principal "
            "recomeçou a sincronização, e para o posto que passou para um computador novo. Na estação "
            "principal, o responsável usa “Preparar adesão de estação” com esta identidade.\n\n"
            "Você já tem o pacote de adesão e o código?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            if identity.renewable:
                self._offer_new_identity(
                    "A estação principal recusou esta identidade, dizendo que ela já participou ou foi revogada?\n\n"
                    "Isso acontece quando a mesma cópia é restaurada mais de uma vez. Se ainda não tentou lá, "
                    "responda Não.")
            return
        package_path, _ = QFileDialog.getOpenFileName(
            self, "Abrir pacote de adesão", "", "Pacote de adesão (*.coopera-join)",
        )
        if not package_path:
            return
        code = self._prompt_required_text(
            "Readesão com troca dos dados",
            "Código de adesão mostrado na estação principal:",
            empty_message="Digite o código de adesão antes de continuar.",
        )
        if code is None:
            return
        try:
            preview = self.sync_service.preview_rejoin(package_path=package_path, join_code=code)
        except Exception as exc:
            self._warn_rejoin_refused(exc)
            return
        reply = QMessageBox.question(
            self, "Readesão com troca dos dados", self.format_rejoin_preview(preview),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        backup_dir = QFileDialog.getExistingDirectory(self, "Pasta para o backup antes da readesão")
        if not backup_dir:
            return
        report_path, _ = QFileDialog.getSaveFileName(
            self, "Salvar planilha do que só esta estação tem", default_export_path("lancamentos-so-nesta-estacao.csv"),
            "Planilha CSV (*.csv)",
        )
        if not report_path:
            return
        try:
            result = self.sync_service.import_join_package(
                package_path=package_path, join_code=code, replace_local_data=True,
                backup_dir=backup_dir, report_path=report_path,
            )
        except Exception as exc:
            self._warn_rejoin_refused(exc)
            return
        QMessageBox.information(self, "Readesão concluída", self.format_join_accepted(result))
        self.refresh()

    def _offer_new_identity(self, why: str) -> None:
        reply = QMessageBox.question(
            self, "Identidade nova", f"{why}\n\nCriar uma identidade nova para este computador?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            new_id = self.sync_service.renew_rejoin_identity()
        except Exception as exc:
            QMessageBox.warning(self, "Identidade não trocada", self._refusal_text(exc))
            return
        self.refresh()
        QMessageBox.information(
            self, "Identidade nova",
            f"A identidade deste computador agora é:\n\n{new_id}\n\nNa estação principal, use "
            f"“{BTN_PREPARE_JOIN}” com ela. Com o pacote e o código em mãos, use “{BTN_REJOIN}” de novo aqui.")

    def _warn_rejoin_refused(self, exc: Exception) -> None:
        title = "Readesão já feita" if isinstance(exc, SyncOperationAlreadyDoneError) else "Readesão não realizada"
        QMessageBox.warning(self, title, self._refusal_text(exc))

    @staticmethod
    def format_rejoin_preview(preview: RejoinPreviewDTO) -> str:
        records, events = preview.local_entities, preview.local_only_events
        replaced = plural(records, "registro. Ele será substituído", "registros. Eles serão substituídos")
        sheet = plural(events, "lançamento que só esta estação tem irá", "lançamentos que só esta estação tem irão")
        moved = (
            "ATENÇÃO: o pacote diz que a estação principal passou para outro computador. Confirme com o responsável "
            "por ela antes de continuar. Depois da troca, o computador antigo dela não é mais aceito aqui.\n\n"
            if preview.replaced_hub else ""
        )
        return (
            f"O pacote e o código conferem. Estação principal: «{preview.hub_device_name}».\n\n{moved}"
            f"Hoje esta estação tem {records} {replaced} pelos da estação principal.\n"
            f"{events} {sheet} para uma planilha, para conferir e relançar à mão.\n\n"
            "Antes da troca, o sistema faz um backup completo desta base. Em seguida você escolhe a pasta "
            "do backup e o nome da planilha.\n\nContinuar?"
        )

    @staticmethod
    def rejoin_warning() -> str:
        return (
            "Esta estação já tem dados. A readesão só serve para a estação que ficou na geração "
            "encerrada quando a estação principal recomeçou a sincronização, ou para o posto que passou "
            "para um computador novo.\n\n"
            "Antes de qualquer troca, o sistema faz um backup completo desta base e grava uma planilha "
            "com os lançamentos que só esta estação tem (eles precisarão ser relançados à mão).\n\n"
            "Depois, os cadastros e lançamentos desta estação são substituídos pelos da estação "
            "principal. Os dados antigos ficam só no backup.\n\nContinuar?"
        )

    @staticmethod
    def format_join_accepted(result: JoinAcceptedDTO) -> str:
        text = (
            f"Esta estação agora participa da sincronização de “{result.hub_device_name}” e já está "
            f"pareada com ela.\nRegistros recebidos: {result.entities_count}.\n"
            "Os próximos lançamentos serão trocados por pacotes .coopera-data, como de costume."
        )
        if result.replaced_local_data:
            events = result.local_only_events
            what = plural(events, "lançamento", "lançamentos")
            redo = plural(events, "Esse lançamento precisa ser relançado", "Esses lançamentos precisam ser relançados")
            text += (
                f"\n\nOs dados antigos desta estação foram substituídos. Backup guardado em:\n{result.backup_path}"
                f"\n\nPlanilha com {events} {what} que só esta estação tinha:"
                f"\n{result.report_path}\n{redo} à mão."
            )
        if result.new_computer:
            text += (
                f"\n\nAntes de relançar qualquer coisa, em «{result.hub_device_name}», use “{BTN_REVOKE}” para o "
                "computador antigo deste posto, que ainda aparece lá com o mesmo nome. Sem isso, um pacote dele que "
                "esteja num pen drive ainda entraria, e o lançamento ficaria em dobro."
            )
        return text

    def _on_revoke_peer(self) -> None:
        peer_id = self.combo_peers.currentData()
        peer = next((candidate for candidate in self._peers if candidate.peer_id == peer_id), None)
        if peer is None:
            return
        reason = self._prompt_required_text(
            "Revogar dispositivo",
            f"Motivo da revogação de “{peer.device_name}” (por exemplo: aparelho perdido, roubado ou destruído):",
            multiline=True,
            empty_message="Informe o motivo da revogação antes de continuar.",
        )
        if reason is None:
            return
        reply = QMessageBox.question(
            self, "Revogar dispositivo", self.revocation_warning(peer.device_name, self._recovery_required),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            try:
                result = self.sync_service.revoke_peer(peer_id=peer.peer_id, reason=reason)
            except SyncQuarantineNotAppliedError as exc:
                reply = QMessageBox.question(
                    self, "Lançamentos guardados",
                    self.guarded_loss_warning(peer.device_name, exc.count, exc.versions),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
                report_path, _ = QFileDialog.getSaveFileName(
                    self, "Salvar planilha do que não entrou",
                    default_export_path("devolvidos-que-nao-entraram.csv"), "Planilha CSV (*.csv)",
                )
                if not report_path:
                    return
                result = self.sync_service.revoke_peer(peer_id=peer.peer_id, reason=reason, report_path=report_path)
        except Exception as exc:
            QMessageBox.warning(self, "Dispositivo não revogado", self._refusal_text(exc))
            return
        QMessageBox.information(self, "Dispositivo revogado", self.format_peer_revocation(result))
        self.refresh()

    @staticmethod
    def revocation_warning(device_name: str, recovery_required: bool) -> str:
        text = (
            f"A revogação de “{device_name}” é definitiva: esta base deixa de aceitar e de enviar "
            f"pacotes para ele, e as chaves do canal são apagadas. Para voltar, o aparelho precisa ser "
            f"reinstalado e aderir de novo, com identidade nova.\n\n"
        )
        if recovery_required:
            text += (
                "ATENÇÃO: a base está em recuperação. Revogar dispensa este dispositivo da confirmação, "
                "e lançamentos que só ele tinha ficarão perdidos de vez.\n\n"
            )
        return text + "Confirma a revogação?"

    @staticmethod
    def guarded_loss_warning(device_name: str, count: int, versions: int) -> str:
        return (
            f"{guarded_loss_text(device_name, count, versions)}\n\n"
            "Se continuar, o programa grava antes uma planilha com eles, para conferir e lançar de novo à mão.\n\n"
            "Revogar mesmo assim?"
        )

    @staticmethod
    def format_peer_revocation(result: PeerRevocationResultDTO) -> str:
        lines = [f"“{result.device_name}” foi revogado e a revogação ficou registrada na auditoria."]
        if result.during_recovery:
            lines.append("Ele não será mais exigido para liberar a base em recuperação.")
        if result.discarded_events:
            events = result.discarded_events
            lines.append(
                f"{format_count(events)} {plural(events, 'lançamento devolvido', 'lançamentos devolvidos')} por ele não "
                f"{plural(events, 'entrou', 'entraram')} nesta base. Planilha para conferir e lançar de novo à mão:\n"
                f"{result.report_path}"
            )
        if not result.keys_removed:
            lines.append("Não foi possível apagar as chaves do canal; o dispositivo continua bloqueado. "
                         "Avise o responsável técnico.")
        return "\n".join(lines)

    def _on_activate_v09(self) -> None:
        try:
            self.sync_service.activate_local_generation()
            QMessageBox.information(
                self,
                "Sincronização Ativada",
                "Sincronização ativada nesta estação.\n\n"
                "Para incluir outra estação da cooperativa, clique em “Mostrar ações avançadas” e depois em "
                "“Preparar adesão de estação”.",
            )
            self.refresh()
        except Exception as exc:
            self._show_operation_error(
                "Erro na Ativação",
                exc,
                self._failure_text(exc, "ativar a sincronização"),
            )

    @staticmethod
    def _followed_hub_note(count: int) -> str:
        """Registros com mudanças paralelas em que esta estação tinha outro valor."""
        if not count:
            return ""
        return (
            f"\n\n{format_count(count)} {plural(count, 'registro passou', 'registros passaram')} a mostrar a versão que ficou "
            "valendo na estação principal, que já tinha recebido as mudanças feitas aqui. A “Auditoria” mostra "
            f"{plural(count, 'qual foi', 'quais foram')}."
        )

    @staticmethod
    def _refused_at_hub_note(refused: tuple[tuple[str, str], ...]) -> str:
        """O que a Sede não aceitou de outras estações: sem isto, a falta só aparecia na auditoria."""
        if not refused:
            return ""
        shown = [_entity_text(kind) + (f" «{summary}»" if summary else "") for kind, summary in refused[:5]]
        rest = len(refused) - len(shown)
        more = f" e mais {format_count(rest)}" if rest else ""
        total = len(refused)
        return (
            f"\n\nAviso: a Sede não aceitou {format_count(total)} {plural(total, 'lançamento', 'lançamentos')} de outras estações, "
            f"{plural(total, 'que também não entrou', 'que também não entraram')} aqui: {', '.join(shown)}{more}. "
            "Confira com a Sede se é preciso lançar de novo."
        )

    @staticmethod
    def _export_notes(relayed: int, remaining: int) -> str:
        """O que veio de outras estações e o que ficou de fora do pacote (R19 e R20)."""
        notes = ""
        if relayed:
            notes += f"\n{format_count(relayed)} {plural(relayed, 'veio de outra estação', 'vieram de outras estações')}."
        if remaining:
            left = plural(remaining, "Falta 1 lançamento", f"Faltam {format_count(remaining)} lançamentos")
            notes += (
                f"\n\n{left}, que não {plural(remaining, 'coube', 'couberam')} neste pacote. Importe aqui o comprovante "
                "da outra estação e exporte de novo; antes disso, um novo pacote repete os mesmos lançamentos."
            )
        return notes

    def _on_export_package(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        try:
            pending = self.sync_service.count_pending_export_events(peer_id=peer_id)
            if isinstance(pending, int) and pending == 0:
                QMessageBox.information(
                    self,
                    "Exportar Pacote",
                    "Não há lançamentos novos para exportar.",
                )
                return
            peer_name = self._device_names().get(peer_id, peer_id)
            out_path, _ = QFileDialog.getSaveFileName(
                self,
                "Exportar Pacote de Sincronização",
                default_export_path(_suggested_package_name("sync", peer_name)),
                "Pacote Nexotiva (*.coopera-data)",
            )
            if not out_path:
                return
            res = self.sync_service.export_peer_package(peer_id=peer_id, output_path=out_path)
            if res.events_count == 0:
                QMessageBox.information(
                    self,
                    "Exportar Pacote",
                    "Não há lançamentos novos para exportar.",
                )
                return
            QMessageBox.information(
                self,
                "Pacote Exportado",
                f"Pacote autenticado salvo com sucesso.\n\n"
                f"{file_location_text(res.package_path)}\n\n"
                f"{format_count(res.events_count)} {plural(res.events_count, 'lançamento incluído', 'lançamentos incluídos')}."
                f"{self._export_notes(res.relayed_count, res.remaining_count)}",
            )
        except Exception as exc:
            logger.warning("Exportação de pacote recusada: %s", exc)
            explained = self._explain_refusal(exc)
            message = explained if explained is not None else self._failure_text(exc, "exportar o pacote")
            self._show_operation_error("Erro na Exportação", exc, message)
        finally:
            self.refresh()

    def _on_export_evidence(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Exportar evidências de recuperação", default_export_path("recuperacao.coopera-data"), "Pacote Nexotiva (*.coopera-data)")
        if not path:
            return
        try:
            self.sync_service.export_recovery_evidence(peer_id=peer_id, output_path=path)
            QMessageBox.information(self, "Evidências exportadas", "Arquivo autenticado criado. Envie-o ao dispositivo pareado por um meio seguro.")
        except Exception as exc:
            QMessageBox.warning(self, "Falha ao exportar evidências", self._refusal_text(exc))

    def _on_request_evidence(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Pedir evidência atualizada", default_export_path("pedido-recuperacao.coopera-data"), "Pacote Nexotiva (*.coopera-data)")
        if not path:
            return
        try:
            self.sync_service.export_recovery_challenge(peer_id=peer_id, output_path=path)
            QMessageBox.information(self, "Pedido criado",
                "Leve este arquivo ao dispositivo selecionado. Lá, use “Responder pedido de evidência” "
                "e traga de volta o arquivo de resposta para “Comparar evidências recebidas”.")
            self._recovery_advanced()
        except Exception as exc:
            QMessageBox.warning(self, "Falha ao criar pedido", self._refusal_text(exc))

    def _on_answer_request(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        request, _ = QFileDialog.getOpenFileName(self, "Abrir pedido de evidência", "", "Pacote Nexotiva (*.coopera-data)")
        if not request:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Salvar resposta", default_export_path("resposta-recuperacao.coopera-data"), "Pacote Nexotiva (*.coopera-data)")
        if not path:
            return
        try:
            self.sync_service.respond_recovery_challenge(peer_id=peer_id, challenge_path=request, output_path=path)
            QMessageBox.information(self, "Resposta criada",
                "Arquivo de resposta criado. Leve-o de volta ao dispositivo que fez o pedido. "
                "Nenhum dado deste computador foi alterado.")
        except Exception as exc:
            self._show_import_error("Falha ao responder pedido", exc)

    def _on_recovery_inventory(self) -> None:
        try:
            inventory = self.sync_service.get_recovery_inventory()
            coverage = self.sync_service.get_recovery_coverage()
        except Exception as exc:
            QMessageBox.warning(self, "Confirmações por dispositivo", self._refusal_text(exc))
            return
        text = self.format_recovery_inventory(inventory) + "\n\n" + self.format_recovery_coverage(coverage)
        box = QMessageBox(QMessageBox.Icon.Information, "Confirmações por dispositivo",
                          text, QMessageBox.StandardButton.Ok, self)
        box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        box.exec()

    @staticmethod
    def format_recovery_inventory(inventory: RecoveryInventoryDTO) -> str:
        """Lista cada dispositivo com a última comparação de atualidade comprovada."""
        lines = []
        for peer in inventory.peers:
            fresh = peer.last_fresh_comparison
            if fresh is None:
                status = "sem confirmação atualizada"
            elif fresh.sequence_reuse_risk:
                when = _format_local_datetime(fresh.recorded_at_utc)
                status = f"confirmado em {when} — ATENÇÃO: conhece lançamentos que faltam aqui"
            else:
                when = _format_local_datetime(fresh.recorded_at_utc)
                status = f"confirmado em {when} — sem lançamento deste computador faltando"
            pairing = "" if peer.has_active_pairing else " (sem pareamento ativo)"
            lines.append(f"• {peer.device_name}{pairing}: {status}")
        if not lines:
            lines.append("Nenhum dispositivo cadastrado.")
        if inventory.unreadable_records:
            lines.append(f"\nRegistros de comparação ilegíveis ou alterados: {inventory.unreadable_records}.")
        lines.append(
            "\nA lista mostra apenas dispositivos conhecidos por este computador. Ela não indica quais "
            "dispositivos são necessários nem libera a sincronização."
        )
        return "\n".join(lines)

    def _on_send_events(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        request, _ = QFileDialog.getOpenFileName(self, "Abrir pedido do outro dispositivo", "", "Pacote Nexotiva (*.coopera-data)")
        if not request:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Salvar eventos devolvidos", default_export_path("eventos-devolvidos.coopera-data"), "Pacote Nexotiva (*.coopera-data)")
        if not path:
            return
        try:
            self.sync_service.respond_recovery_events(peer_id=peer_id, challenge_path=request, output_path=path)
            QMessageBox.information(self, "Eventos devolvidos",
                "Arquivo criado com as cópias de todos os lançamentos desta geração que este computador tem, "
                "inclusive os de outros dispositivos. Leve-o de volta por um meio seguro. Nenhum dado deste "
                "computador foi alterado.")
        except Exception as exc:
            self._show_import_error("Falha ao devolver eventos", exc)

    def _on_quarantine_events(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Guardar eventos devolvidos", "", "Pacote Nexotiva (*.coopera-data)")
        if not path:
            return
        try:
            result = self.sync_service.quarantine_recovery_events(peer_id=peer_id, package_path=path)
        except Exception as exc:
            self._show_import_error("Falha ao guardar eventos devolvidos", exc)
            return
        box = QMessageBox(
            QMessageBox.Icon.Warning if result.classification.divergent_sequences else QMessageBox.Icon.Information,
            "Eventos guardados em quarentena",
            self.format_recovery_quarantine(result, self._device_names()),
            QMessageBox.StandardButton.Ok,
            self,
        )
        box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        box.exec()
        self._recovery_advanced()

    def _on_apply_quarantine(self) -> None:
        try:
            coverage = self.sync_service.get_recovery_coverage()
        except Exception as exc:
            QMessageBox.warning(self, "Aplicar eventos guardados", self._refusal_text(exc))
            return
        divergent = len(coverage.divergent_sequences) + len(coverage.other_divergent)
        if divergent:
            self._apply_leaving_out(self.exclusion_warning(divergent))
            return
        reply = QMessageBox.question(
            self, "Aplicar eventos guardados",
            "Os lançamentos guardados em quarentena serão gravados nesta base, todos ou nenhum, "
            "na ordem em que foram feitos.\n\nA sincronização continua bloqueada depois disso. "
            "Divergências não são aplicadas: se houver alguma, nada será aplicado.\n\nContinuar?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.sync_service.apply_recovery_quarantine()
        except SyncPeersDisagreeError as exc:
            self._apply_leaving_out(self.disagreement_warning(exc.count))
            return
        except Exception as exc:
            QMessageBox.warning(self, "Eventos guardados não aplicados", self._refusal_text(exc))
            return
        box = QMessageBox(
            QMessageBox.Icon.Information, "Eventos guardados",
            self.format_recovery_apply(result, self._device_names()),
            QMessageBox.StandardButton.Ok, self,
        )
        box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        box.exec()
        self.refresh()

    def _apply_leaving_out(self, warning: str) -> None:
        reply = QMessageBox.question(
            self, "Aplicar eventos guardados", warning,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.sync_service.apply_recovery_quarantine(exclude_divergent=True)
        except Exception as exc:
            QMessageBox.warning(self, "Eventos guardados não aplicados", self._refusal_text(exc))
            return
        QMessageBox.information(
            self, "Eventos guardados", self.format_recovery_apply(result, self._device_names())
        )
        self.refresh()

    @staticmethod
    def disagreement_warning(count: int) -> str:
        """S-21 (24/12/2026): os dispositivos discordam de lançamentos que esta base não tem."""
        return (
            f"Os dispositivos devolveram versões diferentes de {format_count(count)} "
            f"{plural(count, 'lançamento que falta', 'lançamentos que faltam')} nesta base.\n\n"
            "Se continuar, nenhuma dessas versões entra, nem o que o mesmo dispositivo lançou depois ou que se apoia "
            "nelas. Tudo continua guardado e sai na planilha de “Recomeçar em nova geração”, para você relançar o que valer. O resto é "
            "aplicado, tudo ou nada.\n\nDepois, peça nova confirmação aos dispositivos e use “Recomeçar em nova "
            "geração”: todas as estações precisarão aderir de novo.\n\nDeixar essas versões de fora?"
        )

    @staticmethod
    def exclusion_warning(divergent: int) -> str:
        returned = plural(divergent, "lançamento devolvido", "lançamentos devolvidos")
        left_out = plural(divergent, "a versão divergente fica de fora, com o que se apoia nela (tudo continua guardado)",
                          "as versões divergentes ficam de fora, com o que se apoia nelas (tudo continua guardado)")
        return (
            f"Há {divergent} {returned} com outra versão para o mesmo número.\n\n"
            f"Se continuar, a versão desta base é mantida e {left_out}. O resto é aplicado, tudo ou "
            "nada. Depois, peça nova confirmação aos dispositivos e use “Recomeçar em nova geração”: todas as estações precisarão aderir de novo.\n\n"
            "Manter a versão desta base?"
        )

    def _on_rotate_generation(self) -> None:
        try:
            readiness = self.sync_service.get_recovery_readiness()
        except Exception as exc:
            QMessageBox.warning(self, "Recomeçar em nova geração", self._refusal_text(exc))
            return
        new_computer = any(blocker.code == NEW_COMPUTER for blocker in readiness.blockers)
        if new_computer and not restart_overrides(readiness):  # o posto adere à Sede, em vez de virar outra Sede
            step = next_recovery_step(readiness, self._device_names())
            QMessageBox.warning(self, "Recomeçar em nova geração", step.detail)
            return
        reason = self._prompt_required_text(
            "Recomeçar em nova geração",
            "O que houve com o computador antigo (fica registrado na auditoria):" if new_computer
            else "Motivo (fica registrado na auditoria):",
            multiline=True,
            empty_message="Informe o motivo do recomeço antes de continuar.",
        )
        if reason is None:
            return
        report_path = None
        if restart_leaves_something_out(readiness):
            report_path, _ = QFileDialog.getSaveFileName(
                self, "Salvar planilha das versões descartadas", default_export_path("versoes-descartadas.csv"),
                "Planilha CSV (*.csv)",
            )
            if not report_path:
                return
        reply = QMessageBox.question(
            self, "Recomeçar em nova geração", self.restart_warning(readiness),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.sync_service.rotate_generation_after_divergence(reason=reason, report_path=report_path)
        except Exception as exc:
            title = (
                "Recomeço já feito" if isinstance(exc, SyncOperationAlreadyDoneError) else "Nova geração não iniciada"
            )
            QMessageBox.warning(self, title, self._refusal_text(exc))
            return
        QMessageBox.information(self, "Nova geração iniciada", self.format_rotation(result, self._device_names()))
        self.refresh()

    @staticmethod
    def restart_warning(readiness: RecoveryReadinessDTO) -> str:
        """O aviso do caso: computador novo, lançamentos que ninguém devolve ou divergência."""
        codes = {blocker.code for blocker in readiness.blockers}
        if NEW_COMPUTER in codes:
            text = (
                "Este computador assume o lugar do que gravou a cópia de segurança. Todos os dados da cópia "
                "continuam, e a numeração dos lançamentos recomeça aqui.\n\n"
                "O computador antigo não deve mais ser usado. Se alguém lançar nele depois disso, esses "
                "lançamentos não chegam aqui.\n\n"
            )
            if readiness.required_peers:
                text += (
                    "TODAS as outras estações precisam aderir de novo, com código. O que elas têm e esta cópia não "
                    "tem sai numa planilha, na hora da readesão, para conferir e lançar de novo à mão.\n\n"
                )
            return text + "Confirma que o computador antigo não vai mais ser usado?"
        if MISSING_SEQUENCES in codes and not restart_leaves_something_out(readiness):
            count = next(blocker.count for blocker in readiness.blockers if blocker.code == MISSING_SEQUENCES)
            text = (
                f"{format_count(count)} {plural(count, 'lançamento feito aqui', 'lançamentos feitos aqui')} depois da "
                f"cópia de segurança não {plural(count, 'está', 'estão')} nesta base, e nenhuma outra estação "
                f"{plural(count, 'o tem', 'os tem')} para devolver. {plural(count, 'Ele precisa', 'Eles precisam')} ser "
                f"{plural(count, 'lançado', 'lançados')} de novo à mão.\n\nTudo o que está nesta base continua, e a "
                "numeração recomeça, para nenhum número se repetir.\n\n"
            )
            if readiness.required_peers:
                text += "TODAS as outras estações precisam aderir de novo, com código, com troca dos dados.\n\n"
            return text + "Confirma?"
        return SyncView.rotation_warning()

    @staticmethod
    def rotation_warning() -> str:
        return (
            "A versão desta base prevalece em todas as divergências. As outras versões ficam guardadas e "
            "vão para a planilha, para relançar à mão se for o caso.\n\n"
            "A sincronização recomeça com numeração nova. TODAS as outras estações deixam de trocar pacotes "
            "com esta e precisam aderir de novo com código, com troca dos dados. Lançamentos feitos nelas "
            "e ainda não entregues aqui se perdem da sincronização: na readesão eles saem numa planilha, "
            "para conferir e relançar à mão.\n\nConfirma?"
        )

    @staticmethod
    def format_rotation(
        result: GenerationRotationResultDTO, device_names: Mapping[str, str] | None = None
    ) -> str:
        names = device_names or {}
        lines = [
            f"A sincronização recomeçou na geração {result.new_generation_number}. Esta base volta a aceitar lançamentos.",
        ]
        if result.report_path:
            lines.append(f"Versões descartadas: {result.discarded_versions} (planilha: {result.report_path}).")
        if result.new_computer:
            lines.append("Este computador assumiu o lugar do antigo. Não lance mais nada no outro.")
        if result.lost_sequences:
            count = len(result.lost_sequences)
            lines.append(
                f"{plural(count, 'Falta lançar', 'Faltam lançar')} de novo à mão {format_count(count)} "
                f"{plural(count, 'lançamento feito', 'lançamentos feitos')} aqui depois da cópia de segurança."
            )
        if result.peer_divergences:
            lines.append("Divergências vistas só na comparação (sem cópia aqui): " + ", ".join(
                f"{names.get(peer, peer)} ({count})" for peer, count in result.peer_divergences) + ".")
        if result.peers_to_rejoin:
            lines.append("Precisam aderir de novo: " + ", ".join(
                names.get(peer, peer) for peer in result.peers_to_rejoin) + ".")
        return "\n".join(lines)

    @staticmethod
    def format_recovery_apply(
        result: RecoveryApplyResultDTO, device_names: Mapping[str, str] | None = None
    ) -> str:
        if result.nothing_to_apply:
            return "Não há eventos guardados para aplicar. A sincronização continua bloqueada."
        lines = [
            f"Lançamentos deste computador recuperados: {SyncView._sequences_text(result.applied_own_sequences)}.",
            f"Lançamentos de outros dispositivos recuperados: {SyncView._slots_text(result.applied_other, device_names)}.",
            *([(f"Destes, esperam uma decisão: {SyncView._slots_text(result.waiting_slots, device_names)}. Depois de "
                "liberar, eles aparecem nesta tela, nos conflitos ou nas pendências.")] if result.waiting_slots else []),
            *([SyncView._refused_in_recovery_text(result.refused, device_names)] if result.refused else []),
            f"Numeração deste computador: de {result.counter_before} para {result.counter_after}.",
            *([f"Versões divergentes deixadas de fora: {SyncView._slots_text(result.excluded_slots, device_names)}."]
              if result.excluded_slots else []),
            "A sincronização continua bloqueada. O próximo passo está no alto desta tela.",
        ]
        return "\n".join(lines)

    @staticmethod
    def _refused_in_recovery_text(refused, device_names: Mapping[str, str] | None = None) -> str:
        """X-02 (27/12/2026): o que não entrou por repetir um cadastro daqui ou ferir uma regra dos dados."""
        names, total = device_names or {}, len(refused)
        shown = [
            f"{_entity_text(item.entity_type)}{f' «{item.summary}»' if item.summary else ''} "
            f"({names.get(item.origin_device_id, item.origin_device_id)})" for item in refused[:5]
        ]
        more = f" e mais {format_count(total - len(shown))}" if total > len(shown) else ""
        return (
            f"{format_count(total)} {plural(total, 'lançamento recusado', 'lançamentos recusados')} por repetir um cadastro "
            f"que já existe aqui ou por ferir uma regra dos dados: {', '.join(shown)}{more}. "
            f"{plural(total, 'Ele não foi gravado', 'Eles não foram gravados')} nesta base; a recusa está na “Auditoria”. "
            "Confira com quem lançou qual cadastro fica valendo."
        )

    def _on_release_generation(self) -> None:
        try:
            readiness = self.sync_service.get_recovery_readiness()
        except Exception as exc:
            QMessageBox.warning(self, "Liberar sincronização", self._refusal_text(exc))
            return
        codes = {blocker.code for blocker in readiness.blockers}
        if not readiness.ready and codes == {"NENHUM_PAR_EXIGIDO"}:
            self._release_by_declaration()
            return
        if not readiness.ready:
            QMessageBox.warning(
                self, "Liberar sincronização",
                self.format_recovery_readiness(readiness, self._device_names()),
            )
            return
        names = self._device_names()
        peers = self._names_text(readiness.required_peers, names)
        reply = QMessageBox.question(
            self, "Liberar sincronização",
            "Todos os dispositivos exigidos confirmaram depois da restauração e da aplicação dos "
            f"eventos guardados: {peers}.\n\nAo liberar, esta base volta a aceitar lançamentos e "
            "trocas de sincronização. A liberação fica registrada na auditoria e não pode ser desfeita "
            "por esta tela.\n\nConfirma que esses são todos os dispositivos que usaram esta base?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.sync_service.release_recovered_generation(confirmed_peer_ids=readiness.required_peers)
        except Exception as exc:
            QMessageBox.warning(self, "Sincronização não liberada", self._refusal_text(exc))
            return
        QMessageBox.information(self, "Sincronização liberada", self.format_recovery_release(result, names))
        self.refresh()

    def _release_by_declaration(self) -> None:
        declaration = self._prompt_required_text(
            "Liberar sincronização sem dispositivos",
            "Nenhum dispositivo pareado pode confirmar esta recuperação. Só libere se tiver certeza de "
            "que nenhum outro aparelho usou esta base depois do backup restaurado.\n\n"
            "Escreva a declaração (ela fica registrada na auditoria com o seu usuário):",
            multiline=True,
            empty_message="Escreva a declaração antes de continuar.",
        )
        if declaration is None:
            return
        reply = QMessageBox.question(
            self, "Liberar sincronização sem dispositivos", self.declaration_warning(),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.sync_service.release_recovered_generation(
                confirmed_peer_ids=(), no_peer_declaration=declaration,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Sincronização não liberada", self._refusal_text(exc))
            return
        QMessageBox.information(
            self, "Sincronização liberada", self.format_recovery_release(result, self._device_names())
        )
        self.refresh()

    @staticmethod
    def declaration_warning() -> str:
        return (
            "A liberação vai se apoiar só na sua declaração. Se algum aparelho tiver recebido lançamentos "
            "desta base depois do backup, esses lançamentos podem se perder ou ter a numeração repetida.\n\n"
            "Confirma que nenhum outro aparelho usou esta base?"
        )

    @staticmethod
    def format_recovery_release(
        result: RecoveryReleaseResultDTO, device_names: Mapping[str, str] | None = None
    ) -> str:
        confirmed = SyncView._names_text(result.confirmed_peers, device_names) or "nenhum"
        lines = [
            "A sincronização foi liberada. Esta base volta a aceitar lançamentos.",
            (
                "Liberada pela declaração do administrador (nenhum dispositivo para confirmar)."
                if result.released_by_declaration
                else f"Dispositivos que confirmaram: {confirmed}."
            ),
            f"Numeração deste computador continua a partir de {result.local_counter}.",
        ]
        if result.dispensed_peers:
            dispensed = SyncView._names_text(result.dispensed_peers, device_names)
            lines.append(f"Dispositivos dispensados por revogação registrada: {dispensed}.")
        return "\n".join(lines)

    def _on_release_readiness(self) -> None:
        try:
            readiness = self.sync_service.get_recovery_readiness()
        except Exception as exc:
            QMessageBox.warning(self, "O que falta para liberar", self._refusal_text(exc))
            return
        box = QMessageBox(
            QMessageBox.Icon.Information if readiness.ready else QMessageBox.Icon.Warning,
            "O que falta para liberar", self.format_recovery_readiness(readiness, self._device_names()),
            QMessageBox.StandardButton.Ok, self,
        )
        box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        box.exec()

    _READINESS_TEXT = READINESS_TEXT

    @staticmethod
    def format_recovery_readiness(
        readiness: RecoveryReadinessDTO, device_names: Mapping[str, str] | None = None
    ) -> str:
        """Lista o que impede liberar; nunca afirma que a sincronização foi liberada."""
        if not readiness.recovery_pending:
            return "Não há recuperação pendente: a sincronização deste computador não está bloqueada."
        lines = [
            "Dispositivos exigidos: "
            + (SyncView._names_text(readiness.required_peers, device_names) or "nenhum"),
        ]
        if readiness.dispensed_peers:
            lines.append(
                "Dispensados por revogação registrada: "
                + SyncView._names_text(readiness.dispensed_peers, device_names)
            )
        if readiness.uninvolved_peers:
            lines.append(
                "Sem pareamento nesta geração (não participam): "
                + SyncView._names_text(readiness.uninvolved_peers, device_names)
            )
        lines.append("")
        if readiness.ready:
            lines.append(
                "Nenhum impedimento verificável foi encontrado. Isso não prova que nenhum outro dispositivo "
                "tenha lançamentos deste computador. Nada foi liberado ainda: a sincronização continua bloqueada "
                "até você usar “Liberar sincronização”."
            )
        else:
            lines.append("Ainda não é possível liberar. Impedimentos:")
            for blocker in readiness.blockers:
                lines.append("• " + describe_blocker(
                    blocker.code, blocker.peer_device_id, blocker.count, device_names
                ))
            lines.append("\nA sincronização continua bloqueada.")
        return "\n".join(lines)

    @staticmethod
    def _names_text(device_ids, device_names: Mapping[str, str] | None) -> str:
        names = device_names or {}
        return ", ".join(names.get(device_id, device_id) for device_id in device_ids)

    @staticmethod
    def _slots_text(slots, device_names: Mapping[str, str] | None = None) -> str:
        """``origem: 1 a 3, 5`` por dispositivo; ``nenhum`` quando vazio."""
        if not slots:
            return "nenhum"
        names = device_names or {}
        grouped: dict[str, list[int]] = {}
        for origin, sequence in slots:
            grouped.setdefault(names.get(origin, origin), []).append(sequence)
        return "; ".join(
            f"{origin}: {SyncView._sequences_text(values)}" for origin, values in sorted(grouped.items())
        )

    @staticmethod
    def _sequences_text(sequences) -> str:
        if not sequences:
            return "nenhuma"
        parts = []
        for start, end in sequence_ranges(list(sequences)):
            parts.append(str(start) if start == end else f"{start} a {end}")
        return ", ".join(parts)

    @staticmethod
    def format_recovery_quarantine(
        result: RecoveryQuarantineResultDTO, device_names: Mapping[str, str] | None = None
    ) -> str:
        """Resultado da guarda em quarentena; deixa claro que nada foi aplicado."""
        names = device_names or {}
        classification = result.classification
        freshness = "comprovada" if result.freshness == "COMPROVADA" else "não comprovada"
        peer_label = names.get(result.peer_device_id, result.peer_device_id)
        captured_local = _format_local_datetime(result.remote_captured_at_utc)
        lines = [
            f"Lançamentos deste computador devolvidos por: {peer_label}",
            f"Capturado em: {captured_local}; atualidade: {freshness}",
            "",
            f"Recuperados e guardados: {SyncView._sequences_text(classification.recovered_sequences)}",
            f"Já existentes aqui: {SyncView._sequences_text(classification.already_present_sequences)}",
            ("Mesma numeração com lançamento diferente (exige decisão da equipe): "
            f"{SyncView._sequences_text(classification.divergent_sequences)}"),
            "",
            "Lançamentos de outros dispositivos:",
            f"• Recuperados e guardados: {SyncView._slots_text(classification.other_recovered, names)}",
            f"• Já existentes aqui: {classification.other_already_present_count}",
            ("• Mesma numeração com lançamento diferente: "
            f"{SyncView._slots_text(classification.other_divergent, names)}"),
            "",
        ]
        if result.already_quarantined:
            lines.append("Este arquivo já estava guardado; nada foi duplicado.")
        lines.append(
            f"Cópia guardada sem alteração em: {result.quarantine_file}. Os lançamentos não foram aplicados: "
            "cadastros, valores e numeração deste computador continuam como estavam, e a sincronização "
            "continua bloqueada."
        )
        return "\n".join(lines)

    @staticmethod
    def format_recovery_coverage(coverage: RecoveryCoverageDTO) -> str:
        """Cobertura das próprias sequências; separa "sem lacuna observada" de prova de completude."""
        lines = [
            "Lançamentos feitos por este computador nesta geração:",
            f"• Numeração atual aqui: {coverage.local_counter}; registrados aqui: {coverage.journal_sequences_count}",
            f"• Maior número conhecido (aqui ou nos dispositivos consultados): {coverage.highest_known_sequence}",
            f"• Guardados em quarentena, ainda não aplicados: {SyncView._sequences_text(coverage.quarantined_sequences)}",
            f"• Sem cópia em nenhum par consultado: {SyncView._sequences_text(coverage.missing_sequences)}",
            f"• Mesma numeração com lançamento diferente: {SyncView._sequences_text(coverage.divergent_sequences)}",
        ]
        lines += [
            ("Lançamentos de outros dispositivos guardados em quarentena, ainda não aplicados: "
            f"{SyncView._slots_text(coverage.other_quarantined)}"),
            f"Lançamentos de outros dispositivos com numeração em conflito: {SyncView._slots_text(coverage.other_divergent)}",
        ]
        if coverage.revoked_quarantine_packages:
            lines.append(
                f"Cópias de dispositivos já revogados, que não se abrem mais: {coverage.revoked_quarantine_packages}."
            )
        if coverage.damaged_quarantine_packages:
            lines.append(
                f"• Cópias em quarentena ausentes ou alteradas: {coverage.damaged_quarantine_packages} "
                "(guarde novamente o arquivo original ou peça outra devolução)."
            )
        if coverage.legacy_quarantine_packages:
            lines.append(
                "• Cópias guardadas em formato antigo, sem criptografia: "
                f"{coverage.legacy_quarantine_packages} (não entram na contagem nem na aplicação; "
                "peça ao dispositivo de origem uma nova devolução)."
            )
        if coverage.unreadable_records:
            lines.append(f"• Registros de quarentena ilegíveis: {coverage.unreadable_records}.")
        lines.append(
            "\nNenhuma falta observada significa apenas que os dispositivos consultados não conhecem outros "
            "lançamentos; não prova que nenhum outro dispositivo os tenha. A sincronização continua bloqueada."
        )
        return "\n".join(lines)

    def _on_compare_evidence(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Comparar evidências de recuperação", "", "Pacote Nexotiva (*.coopera-data)")
        if not path:
            return
        try:
            result = self.sync_service.compare_recovery_package(peer_id=peer_id, package_path=path)
        except Exception as exc:
            self._show_import_error("Falha ao comparar evidências", exc)
            return
        box = QMessageBox(
            QMessageBox.Icon.Warning if result.sequence_reuse_risk else QMessageBox.Icon.Information,
            "Comparação de evidências",
            self.format_recovery_comparison(result, self._device_names()),
            QMessageBox.StandardButton.Ok,
            self,
        )
        box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        box.exec()
        self._recovery_advanced()

    @staticmethod
    def format_recovery_comparison(
        result: RecoveryComparisonDTO, device_names: Mapping[str, str] | None = None
    ) -> str:
        """Texto da comparação; explicita o que o resultado não comprova."""
        names = device_names or {}
        freshness = {
            "COMPROVADA": "comprovada — o arquivo responde a um pedido feito por este computador",
            "NAO_SOLICITADA": "não comprovada — arquivo enviado sem pedido; pode ser antigo",
            "PEDIDO_DESCONHECIDO": "não comprovada — este computador não tem registro do pedido",
            "PEDIDO_JA_UTILIZADO": "não comprovada — o pedido já foi usado por outro arquivo",
        }.get(result.freshness, "não comprovada")
        producer_label = names.get(result.remote_producer_device_id, result.remote_producer_device_id)
        captured_local = _format_local_datetime(result.remote_captured_at_utc)
        gen_status = GENERATION_STATUS_LABELS.get(result.remote_generation_status, result.remote_generation_status)
        lines = [
            f"Arquivo do dispositivo: {producer_label}",
            (f"Capturado em: {captured_local} (referência UTC: {result.remote_captured_at_utc}); "
            f"situação lá: {gen_status}"),
            f"Atualidade: {freshness}",
            "",
            f"Mesmos eventos nos dois lados: {result.matching_count}",
            f"Somente neste dispositivo: {len(result.only_local)}",
            f"Somente no arquivo: {len(result.only_remote)}",
            f"Mesma posição com eventos diferentes: {len(result.divergent)}",
            f"Mesmo evento em situação diferente (recebido, aplicado, recusado...): {len(result.state_differences)}",
            "",
        ]
        if result.sequence_reuse_risk:
            lines.append(
                "ATENÇÃO: o outro dispositivo conhece lançamentos deste computador que esta base não tem "
                f"(maior número conhecido lá: {result.remote_highest_local_origin_sequence}; "
                f"aqui: {result.local_origin_counter}). Novos lançamentos aqui repetiriam essa numeração. "
                "Não reative a sincronização nem altere a base manualmente."
            )
        else:
            lines.append(
                "Não foi observado, neste arquivo, lançamento deste computador ausente aqui. "
                "Isso vale apenas para este dispositivo e para o momento da captura."
            )
        lines += [
            "",
            ("Uma referência não é o evento em si; “recebido” não significa “aplicado”. Um arquivo autêntico "
            "não comprova que nenhuma outra estação tem dados mais novos. Esta comparação não libera a "
            "sincronização, que continua bloqueada."),
        ]
        return "\n".join(lines)

    def _on_import_package(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        pkg_path, _ = QFileDialog.getOpenFileName(
            self,
            "Importar Pacote de Sincronização",
            "",
            "Pacote Nexotiva (*.coopera-data)",
        )
        if not pkg_path:
            return

        ack_output_path: str | None = None
        if self.chk_save_ack.isChecked():
            peer_name = self._device_names().get(peer_id, peer_id)
            chosen_ack, _ = QFileDialog.getSaveFileName(
                self,
                "Salvar comprovante de recebimento",
                default_export_path(_suggested_package_name("comprovante", peer_name)),
                "Pacote Nexotiva (*.coopera-data)",
            )
            if chosen_ack:
                ack_output_path = (
                    chosen_ack if chosen_ack.lower().endswith(".coopera-data") else f"{chosen_ack}.coopera-data"
                )
            else:
                reply = QMessageBox.question(
                    self,
                    "Importar sem comprovante?",
                    "Nenhum local foi escolhido para salvar o comprovante de recebimento.\n\n"
                    "Deseja continuar e importar o pacote sem salvar o comprovante?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

        try:
            res = self.sync_service.import_peer_package(
                peer_id=peer_id,
                package_path=pkg_path,
                ack_output_path=ack_output_path,
            )
            quarantine_note = (
                f"\nEventos rejeitados (quarentena): {res.rejected_count}\n"
                "Verifique a trilha de auditoria para os detalhes das rejeições de domínio."
                if res.rejected_count > 0
                else ""
            )
            deferred_note = (
                "\nAviso: origens adicionais com pendências não puderam ser retomadas agora "
                "(manutenção ou bloqueio temporário) e seguem pendentes."
                if res.pending_origins_deferred
                else ""
            )
            refused_note = (
                f"\nAviso: {format_count(res.refused_origins)} "
                f"{plural(res.refused_origins, 'estação está suspensa', 'estações estão suspensas')} aqui, e os "
                f"lançamentos {plural(res.refused_origins, 'dela', 'delas')} não entraram. Avise o responsável técnico."
                if res.refused_origins
                else ""
            )
            refused_note += self._refused_at_hub_note(res.refused_at_hub) + self._followed_hub_note(res.followed_hub)
            import_summary = (
                f"Resultado da importação: lote processado com sucesso.\n"
                f"Eventos recebidos: {res.events_count}\n"
                f"Aplicados automaticamente: {res.applied_count}\n"
                f"Conflitos abertos: {res.conflict_count}{quarantine_note}{deferred_note}{refused_note}"
            )
            ack_error = getattr(res, "ack_error", None)
            if res.ack_path:
                QMessageBox.information(
                    self,
                    "Pacote Importado",
                    f"{import_summary}\n\n"
                    f"Comprovante de recebimento salvo em:\n{file_location_text(res.ack_path)}\n\n"
                    "Leve este comprovante de volta à estação de origem e use “Importar comprovante”.",
                )
            elif ack_error:
                QMessageBox.warning(
                    self,
                    "Pacote Importado — Comprovante não salvo",
                    f"{import_summary}\n\n"
                    "Resultado do comprovante: não foi possível gravar o arquivo do comprovante no local escolhido.\n"
                    "Os dados do pacote já foram importados com segurança nesta estação. "
                    "Confira a permissão de escrita e o espaço disponível na pasta escolhida.",
                )
            else:
                QMessageBox.information(
                    self,
                    "Pacote Importado",
                    f"{import_summary}\n\nImportado sem salvar comprovante de recebimento.",
                )
        except Exception as exc:
            self._show_import_error("Erro ao importar pacote", exc)
        finally:
            self.refresh()

    def _on_import_ack(self) -> None:
        peer_id = self.combo_peers.currentData()
        if not peer_id:
            return
        ack_path, _ = QFileDialog.getOpenFileName(
            self,
            "Importar comprovante de sincronização",
            "",
            "Pacote Nexotiva (*.coopera-data)",
        )
        if not ack_path:
            return
        try:
            res = self.sync_service.import_ack_package(peer_id=peer_id, package_path=ack_path)
            peer_name = self._device_names().get(peer_id, "o dispositivo selecionado")
            QMessageBox.information(
                self,
                "Comprovante importado",
                f"Recebimento confirmado por «{peer_name}»"
                + (f" até o lançamento nº {res.events_count}" if res.events_count else "")
                + ".\n\n"
                + (
                    f"Ainda há {format_count(res.remaining_count)} {plural(res.remaining_count, 'lançamento', 'lançamentos')} "
                    "para enviar: exporte outro pacote.\n\n"
                    if res.remaining_count
                    else ""
                )
                +                 "Este comprovante registra apenas o que já chegou lá. "
                "Lançamentos mais recentes, conflitos em aberto ou dados de outras estações "
                "ainda podem exigir novas trocas de arquivos."
                + self._followed_hub_note(res.followed_hub),
            )
        except Exception as exc:
            self._show_import_error("Erro ao importar comprovante", exc)
        finally:
            self.refresh()

    def _device_names(self) -> dict[str, str]:
        """Nome cadastrado de cada dispositivo; nomes iguais levam o começo da identidade."""
        return distinct_labels((peer.peer_id, peer.device_name) for peer in getattr(self, "_peers", []))

    def _show_recovery_step(self) -> None:
        """Mostra no alto da tela o que fazer agora, com o botão e a estação."""
        if not self._recovery_required:
            self._shown_step = None
            self.lbl_recovery_step.setVisible(False)
            return
        try:
            step = next_recovery_step(self.sync_service.get_recovery_readiness(), self._device_names())
        except Exception as exc:
            logger.warning("Próximo passo da recuperação indisponível: %s", exc)
            step = None
        self.lbl_recovery_step.setText(
            f"Próximo passo: {step.summary}\n{step.detail}" if step is not None
            else f"Use «{BTN_READINESS}» para ver o que ainda impede liberar esta base."
        )
        self.lbl_recovery_step.setVisible(True)
        # A estação do passo só é escolhida quando o passo muda: recarregar não desfaz a escolha da pessoa.
        changed = step != self._shown_step
        self._shown_step = step
        if changed and step is not None and step.peer_device_id:
            index = self.combo_peers.findData(step.peer_device_id)
            if index >= 0:
                self.combo_peers.setCurrentIndex(index)

    def _recovery_advanced(self) -> None:
        """Um passo da recuperação terminou: a orientação e a faixa mudam junto."""
        if self._recovery_required:
            self.refresh()

    def _explain_refusal(self, error: Exception) -> str | None:
        """Texto claro para as recusas conhecidas, com os nomes cadastrados dos dispositivos."""
        return describe_sync_refusal(error, self._device_names())

    def _refusal_text(self, error: Exception) -> str:
        """Texto claro para a recusa; o detalhe técnico vai só para o registro (B5)."""
        return self._failure_text(error, "concluir a operação")

    def _failure_text(self, error: Exception, action: str) -> str:
        logger.warning("Sincronização: falha ao %s: %s", action, error)
        return plain_error_text(error, self._device_names(), action=action)

    def _show_operation_error(self, title: str, error: Exception, message: str) -> None:
        """Exibe aviso para recusas esperadas (domínio/validação/permissão) e erro crítico para falhas operacionais."""
        if isinstance(error, _EXPECTED_REFUSAL_ERRORS):
            QMessageBox.warning(self, title, message)
        else:
            QMessageBox.critical(self, title, message)

    def _show_import_error(self, title: str, error: Exception) -> None:
        logger.warning("%s: %s", title, error)
        explained = self._explain_refusal(error)
        if explained is not None:
            message = explained
        elif isinstance(error, DatabaseUnderMaintenanceError):
            message = "O banco está ocupado. Aguarde a outra operação terminar e tente novamente."
        elif isinstance(error, (ValidationError, SyncCausalError)):
            message = "O arquivo foi recusado. Confira se ele veio do dispositivo selecionado e solicite outra cópia."
        elif isinstance(error, CooperaDomainError):
            message = plain_error_text(error, self._device_names(), action="importar o arquivo")
        else:
            reason = storage_advice(error) or "Confira o acesso ao arquivo e tente novamente."
            message = f"Não foi possível concluir a importação. {reason}"
        self._show_operation_error(title, error, message)

    def resolve_selected_conflict(self, strategy: SyncResolutionStrategy, *, confirm: bool = True) -> bool:
        """Resolve o conflito selecionado na tabela (com confirmação opcional para uso em UI/testes)."""
        conf = self._selected_conflict()
        if conf is None:
            return False

        if confirm:
            label = "Manter Estado Local" if strategy == SyncResolutionStrategy.KEEP_LOCAL else "Aceitar Estado Remoto"
            entity_label = _entity_text(conf.entity_type)
            record_summary = _extract_payload_summary(
                conf.local_payload_pretty, conf.remote_payload_pretty, conf.entity_id, conf.names
            )
            reply = QMessageBox.question(
                self,
                "Confirmar Resolução de Conflito",
                f"Deseja resolver o conflito em {entity_label} ({record_summary}) usando:\n\n"
                f"→ {label}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        self.sync_service.resolve_conflict(conf.conflict_id, strategy)
        self.refresh()
        return True

    def _on_resolve_selected(self, strategy: SyncResolutionStrategy) -> None:
        try:
            if self.resolve_selected_conflict(strategy, confirm=True):
                QMessageBox.information(
                    self,
                    "Conflito Resolvido",
                    "Conflito resolvido. A escolha ficou registrada na auditoria e vai para os outros dispositivos "
                    "na próxima troca de arquivos.",
                )
        except Exception as exc:
            self._show_operation_error(
                "Erro na Resolução",
                exc,
                self._failure_text(exc, "resolver o conflito"),
            )
