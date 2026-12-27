# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para consulta e configuração dos dados institucionais da cooperativa."""

from __future__ import annotations

from dataclasses import dataclass

from coopera.application.session_context import SessionContext
from coopera.application.writing_turn import refuse_if_changed, writing_turn
from coopera.domain.entities import Cooperative
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.cooperative_repo import CooperativeRepository
from coopera.utils.formatting import clean_document
from coopera.utils.text import TypedText
from coopera.utils.validators import validate_cnpj

VALID_BRAZILIAN_UFS: frozenset[str] = frozenset(
    {
        "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO",
        "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI",
        "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO",
    }
)


@dataclass(frozen=True)
class CooperativeDTO:
    """DTO imutável com os dados institucionais da cooperativa."""

    id: str
    trade_name: str
    legal_name: str
    cnpj: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    phone: str | None = None
    email: str | None = None
    notes: str | None = None
    version: int = 1

    @property
    def location_label(self) -> str:
        if self.city and self.state:
            return f"{self.city}/{self.state}"
        return self.city or self.state or ""


@dataclass(frozen=True)
class CooperativeUpdateDTO(TypedText):
    """DTO de entrada para atualização cadastral da cooperativa."""

    trade_name: str
    legal_name: str = ""
    cnpj: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    phone: str | None = None
    email: str | None = None
    notes: str | None = None


def _format_cnpj(clean: str) -> str:
    return f"{clean[:2]}.{clean[2:5]}.{clean[5:8]}/{clean[8:12]}-{clean[12:14]}"


class CooperativeService:
    """Gerencia a leitura e edição dos dados institucionais com validação, RBAC e auditoria."""

    def __init__(
        self,
        coop_repo: CooperativeRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.coop_repo = coop_repo or CooperativeRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.coop_repo.session)

    @staticmethod
    def _to_dto(entity: Cooperative) -> CooperativeDTO:
        return CooperativeDTO(
            id=entity.id,
            trade_name=entity.trade_name,
            legal_name=entity.legal_name,
            cnpj=entity.cnpj,
            address=entity.address,
            city=entity.city,
            state=entity.state,
            phone=entity.phone,
            email=entity.email,
            notes=entity.notes,
            version=entity.version,
        )

    def get_current(self) -> CooperativeDTO:
        """Retorna os dados institucionais atuais da cooperativa (somente leitura, exige sessão)."""
        SessionContext.get_current_user()
        coop = self.coop_repo.get_current()
        return self._to_dto(coop)

    def update_cooperative(self, dto: CooperativeUpdateDTO, *, expected_version: int | None = None) -> CooperativeDTO:
        """Valida, atualiza e audita o cadastro institucional da cooperativa (requer USER_MANAGE)."""
        operator = SessionContext.require_permission(Permission.USER_MANAGE)

        trade_name = (dto.trade_name or "").strip()
        if len(trade_name) < 2:
            raise ValidationError("O nome fantasia da cooperativa deve conter ao menos 2 caracteres.")

        legal_name = (dto.legal_name or "").strip() or trade_name

        raw_cnpj = (dto.cnpj or "").strip()
        formatted_cnpj: str | None = None
        if raw_cnpj:
            if not validate_cnpj(raw_cnpj):
                raise ValidationError(f"CNPJ inválido: '{raw_cnpj}'.")
            clean = clean_document(raw_cnpj)
            formatted_cnpj = _format_cnpj(clean)

        raw_state = (dto.state or "").strip().upper()
        normalized_state: str | None = None
        if raw_state:
            if raw_state not in VALID_BRAZILIAN_UFS:
                raise ValidationError(f"UF inválida: '{raw_state}'. Informe uma sigla brasileira válida (ex: PA, AM, MG).")
            normalized_state = raw_state

        city = (dto.city or "").strip() or None
        address = (dto.address or "").strip() or None
        phone = (dto.phone or "").strip() or None
        email = (dto.email or "").strip() or None
        notes = (dto.notes or "").strip() or None

        with writing_turn(self.coop_repo) as session:
            coop = self.coop_repo.get_current()
            refuse_if_changed(expected_version, coop.version)
            old_trade_name = coop.trade_name
            coop.trade_name = trade_name
            coop.legal_name = legal_name
            coop.cnpj = formatted_cnpj
            coop.address = address
            coop.city = city
            coop.state = normalized_state
            coop.phone = phone
            coop.email = email
            coop.notes = notes
            coop.mark_updated()

            saved = self.coop_repo.save(coop, commit=False)
            self.audit_repo.log(
                entity_name="Cooperative",
                entity_id=saved.id,
                action=AuditAction.UPDATE,
                user=operator.username,
                user_id=operator.id,
                details={
                    "previous_trade_name": old_trade_name,
                    "trade_name": saved.trade_name,
                    "legal_name": saved.legal_name,
                    "cnpj": saved.cnpj,
                    "city": saved.city,
                    "state": saved.state,
                    "version": saved.version,
                },
                session=session,
            )
        return self._to_dto(saved)
