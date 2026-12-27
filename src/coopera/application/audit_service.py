# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para consulta e exportação da trilha de auditoria.

Implementa controle estrito de acesso RBAC (AUDIT_READ e AUDIT_EXPORT) e
defesas contra ataques de Injeção de Fórmulas em planilhas (CWE-1236).
"""

import csv
import json
import os
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from coopera.application.dtos import AuditLogDTO, AuditLogFilterDTO
from coopera.application.export_service import (
    _atomic_save_workbook,
    _sanitize_spreadsheet_text,
    validate_safe_export_path,
)
from coopera.application.member_privacy import one_cpf_check, visible_text
from coopera.application.private_cash import CONTRIBUTION_CASH_PREFIXES
from coopera.application.session_context import SessionContext
from coopera.config import config
from coopera.domain.entities import AuditLog
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import Permission
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.atomic_io import replace_export_file, safe_create_temp_file
from coopera.utils.formatting import format_count

MAX_AUDIT_EXPORT_ROWS = 10_000

# A04b (Inc 119): vendas particulares do cooperado só aparecem para quem tem PRIVATE_MEMBER_READ.
# O evento continua na trilha; só o conteúdo (modalidade, cooperado, valores) fica oculto.
# Inc 167: títulos e documentos de venda particular entram na mesma regra.
# X-05 (27/12/2026): e o que se corrigiu no lançamento de caixa de uma contribuição, que citava a descrição dela.
_PRIVATE_CAPABLE_ENTITIES = frozenset(
    {"CommercialOperation", "ContributionAssessment", "FinancialTitle", "FinancialTransaction", "OperationalDocument"}
)
PRIVATE_DETAILS_MASK = json.dumps(
    {"detalhes": "Ocultos: registro particular do cooperado. Exige permissão de vendas particulares."},
    ensure_ascii=False,
)


def _hides_private_member_data(entity_name: str, details_json: str | None) -> bool:
    """Diz se o registro pode conter venda particular; JSON ilegível nessas entidades é ocultado."""
    if entity_name not in _PRIVATE_CAPABLE_ENTITIES or not details_json:
        return False
    try:
        data = json.loads(details_json)
    except ValueError:
        return True
    if not isinstance(data, dict) or data.get("modality") == "PRIVATE_MEMBER":
        return True
    return entity_name == "FinancialTransaction" and str(data.get("description") or "").startswith(
        CONTRIBUTION_CASH_PREFIXES
    )


def _without_support_list(entity_name: str, details_json: str | None) -> str | None:
    """A adesão guarda, compactada, a lista do que a Sede tinha. É do programa: na tela e na planilha sai só o aviso.

    Numa cooperativa grande ela passa do que cabe numa célula do Excel.
    """
    if entity_name != "SyncSpokeJoin" or not details_json or '"hub_knowledge"' not in details_json:
        return details_json
    try:
        data = json.loads(details_json)
    except ValueError:
        return details_json
    return json.dumps({**data, "hub_knowledge": "lista guardada para o suporte"}, ensure_ascii=False)


def sanitize_for_formula_injection(value: Any) -> str:
    """Neutraliza tentativa de formula injection (CSV/Excel Formula Injection - CWE-1236).

    Delega à implementação centralizada de export_service (incluindo espaços/controles à esquerda).
    """
    return _sanitize_spreadsheet_text(value)


class AuditService:
    """Gerencia a consulta e exportação segura dos eventos de auditoria."""

    def __init__(self, audit_repo: AuditRepository | None = None) -> None:
        self.audit_repo = audit_repo or AuditRepository()

    def _to_dto(self, log_entity: AuditLog) -> AuditLogDTO:
        return AuditLogDTO(
            id=log_entity.id,
            timestamp=log_entity.timestamp,
            user=visible_text(log_entity.user) or "",
            user_id=log_entity.user_id,
            action=log_entity.action,
            entity_name=log_entity.entity_name,
            entity_id=visible_text(log_entity.entity_id) or "",
            details_json=visible_text(_without_support_list(log_entity.entity_name, log_entity.details_json)),
        )

    @staticmethod
    def _validate_filter_period(f: AuditLogFilterDTO) -> None:
        if f.start_date is not None and f.end_date is not None and f.start_date > f.end_date:
            raise ValidationError("A data inicial não pode ser posterior à data final.")

    @one_cpf_check()
    def query_logs(self, filter_dto: AuditLogFilterDTO | None = None) -> list[AuditLogDTO]:
        """Consulta eventos da auditoria com autorização e filtros opcionais."""
        SessionContext.require_permission(Permission.AUDIT_READ)

        f = filter_dto or AuditLogFilterDTO()
        self._validate_filter_period(f)
        entities = self.audit_repo.search(
            start_date=f.start_date,
            end_date=f.end_date,
            action=f.action,
            entity_name=f.entity_name,
            user=f.user,
            limit=f.limit,
            offset=f.offset,
            shown_user=visible_text,
        )
        logs = [self._to_dto(e) for e in entities]
        if SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
            return logs
        for log in logs:
            if _hides_private_member_data(log.entity_name, log.details_json):
                log.details_json = PRIVATE_DETAILS_MASK
        return logs

    @one_cpf_check()
    def count_logs(self, filter_dto: AuditLogFilterDTO | None = None) -> int:
        """Contabiliza registros de auditoria correspondentes aos filtros."""
        SessionContext.require_permission(Permission.AUDIT_READ)

        f = filter_dto or AuditLogFilterDTO()
        self._validate_filter_period(f)
        return self.audit_repo.count_filtered(
            start_date=f.start_date,
            end_date=f.end_date,
            action=f.action,
            entity_name=f.entity_name,
            user=f.user,
            shown_user=visible_text,
        )

    def _prepare_export_logs(self, filter_dto: AuditLogFilterDTO | None) -> list[AuditLogDTO]:
        """Valida período e teto de exportação (até MAX_AUDIT_EXPORT_ROWS) e carrega logs autorizados."""
        base = filter_dto or AuditLogFilterDTO(limit=MAX_AUDIT_EXPORT_ROWS, offset=0)
        self._validate_filter_period(base)
        total = self.count_logs(base)
        if total > MAX_AUDIT_EXPORT_ROWS:
            raise ValidationError(
                f"A consulta encontrou {format_count(total)} registros, acima do limite de {format_count(MAX_AUDIT_EXPORT_ROWS)} por exportação. "
                "Restrinja o período ou os filtros antes de exportar."
            )
        export_filter = AuditLogFilterDTO(
            start_date=base.start_date,
            end_date=base.end_date,
            action=base.action,
            entity_name=base.entity_name,
            user=base.user,
            limit=MAX_AUDIT_EXPORT_ROWS,
            offset=0,
        )
        return self.query_logs(export_filter)

    @one_cpf_check()
    def get_distinct_users(self) -> list[str]:
        """Recupera lista de nomes de usuários com eventos registrados, com CPF encoberto para quem não pode vê-lo."""
        SessionContext.require_permission(Permission.AUDIT_READ)
        return sorted({visible_text(name) or "" for name in self.audit_repo.get_distinct_users()})

    def get_distinct_entities(self) -> list[str]:
        """Recupera lista de entidades do domínio auditadas."""
        SessionContext.require_permission(Permission.AUDIT_READ)
        return self.audit_repo.get_distinct_entities()

    def export_audit_csv(
        self,
        filter_dto: AuditLogFilterDTO | None = None,
        file_path: str | Path = "auditoria.csv",
        delimiter: str = ";",
    ) -> Path:
        """Exporta registros de auditoria em CSV sanitizado contra CWE-1236."""
        SessionContext.require_permission(Permission.AUDIT_EXPORT)

        logs = self._prepare_export_logs(filter_dto)

        path = validate_safe_export_path(file_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        # Decisão do responsável pelo produto em 6/12/2026 ("Manter as duas"): a exportação traz
        # a hora local (como na tela) e a UTC (como gravada, para comparar estações), em colunas
        # separadas.
        headers = [
            "Data/Hora (horário local)",
            "Data/Hora (UTC)",
            "Operador",
            "ID Operador",
            "Ação",
            "Entidade",
            "ID Entidade",
            "Detalhes Técnicos",
        ]

        fd, tmp_name = safe_create_temp_file(path.parent, prefix=".coopera_audit_", suffix=".tmp")
        os.close(fd)
        try:
            with open(tmp_name, mode="w", encoding="utf-8-sig", newline="") as fp:
                writer = csv.writer(fp, delimiter=delimiter)
                writer.writerow(headers)
                for log in logs:
                    row = [
                        sanitize_for_formula_injection(log.formatted_timestamp),
                        sanitize_for_formula_injection(log.formatted_timestamp_utc),
                        sanitize_for_formula_injection(log.user),
                        sanitize_for_formula_injection(log.user_id or ""),
                        sanitize_for_formula_injection(log.action_label),
                        sanitize_for_formula_injection(log.entity_label),
                        sanitize_for_formula_injection(log.entity_id),
                        sanitize_for_formula_injection(log.details_json or ""),
                    ]
                    writer.writerow(row)
            replace_export_file(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        return path

    def export_audit_xlsx(
        self,
        filter_dto: AuditLogFilterDTO | None = None,
        file_path: str | Path = "auditoria.xlsx",
    ) -> Path:
        """Exporta registros de auditoria em XLSX com proteção contra Formula Injection."""
        SessionContext.require_permission(Permission.AUDIT_EXPORT)

        logs = self._prepare_export_logs(filter_dto)

        path = validate_safe_export_path(file_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        wb.properties.creator = f"{config.app_name} v{config.version}"
        wb.properties.title = f"Trilha de Auditoria — {config.app_name}"
        wb.properties.subject = f"{config.app_name} — {config.app_subtitle}"
        wb.properties.description = (
            f"{config.app_name} — {config.app_subtitle} · Documento gerado offline"
        )
        ws = wb.active
        ws.title = "Trilha de Auditoria"
        ws.oddFooter.center.text = (
            f"{config.app_name} — {config.app_subtitle} · Documento gerado offline"
        )

        header_fill = PatternFill(start_color="075E3B", end_color="075E3B", fill_type="solid")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

        # Decisão do responsável pelo produto em 6/12/2026 ("Manter as duas"): a exportação traz
        # a hora local (como na tela) e a UTC (como gravada, para comparar estações), em colunas
        # separadas.
        headers = [
            "Data/Hora (horário local)",
            "Data/Hora (UTC)",
            "Operador",
            "ID Operador",
            "Ação",
            "Entidade",
            "ID Entidade",
            "Detalhes Técnicos",
        ]
        ws.append(headers)

        for col_num in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_num)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        left_align = Alignment(horizontal="left", vertical="center")
        col_widths = [len(h) for h in headers]

        for r_idx, log in enumerate(logs, start=2):
            raw_row = (
                log.formatted_timestamp,
                log.formatted_timestamp_utc,
                log.user,
                log.user_id or "",
                log.action_label,
                log.entity_label,
                log.entity_id,
                log.details_json or "",
            )
            for c_idx, val in enumerate(raw_row, start=1):
                cell = ws.cell(row=r_idx, column=c_idx)
                safe_val = sanitize_for_formula_injection(val)
                cell.value = safe_val
                cell.data_type = "s"  # Forçar string explícita para o Excel
                cell.alignment = left_align
                val_len = len(safe_val)
                if val_len > col_widths[c_idx - 1]:
                    col_widths[c_idx - 1] = val_len

        # Ajuste de largura das colunas (em uma única passagem, eficiente até 10.000 linhas)
        for c_idx, max_len in enumerate(col_widths, start=1):
            col_letter = ws.cell(row=1, column=c_idx).column_letter
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 60)

        _atomic_save_workbook(wb, path)
        return path
