# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de gestão de compradores e clientes da cooperativa."""

from coopera.application.corrections import changed_fields, snapshot
from coopera.application.dtos import (
    BuyerCreateDTO,
    BuyerDTO,
    BuyerUpdateDTO,
)
from coopera.application.member_privacy import can_read_cpf, one_cpf_check, visible_cpf
from coopera.application.session_context import SessionContext
from coopera.application.writing_turn import refuse_if_changed, writing_turn
from coopera.domain.entities import Buyer
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import AuditAction, Permission
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.buyer_repo import BuyerRepository
from coopera.utils.formatting import clean_document

_AUDITED = {
    "name": "name",
    "document": "document",
    "phone": "phone",
    "email": "email",
    "address": "address",
    "is_active": "is_active",
    "buyer_type": "type",
    "notes": "personal_notes",
}


def _document_taken(owner: Buyer, document: str) -> str:
    state = "" if owner.is_active else ", que está inativo. Reative esse cadastro em vez de criar outro"
    return f"Já existe comprador cadastrado com o CPF/CNPJ '{document}': {owner.name}{state}."


class BuyerService:
    """Casos de uso para cadastro e manutenção de compradores."""

    def __init__(
        self,
        buyer_repo: BuyerRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.buyer_repo = buyer_repo or BuyerRepository()
        self.audit_repo = audit_repo or AuditRepository(session=self.buyer_repo.session)

    def _to_dto(self, buyer: Buyer) -> BuyerDTO:
        return BuyerDTO(
            id=buyer.id,
            name=buyer.name,
            buyer_type=buyer.buyer_type,
            document=visible_cpf(buyer.document),
            phone=buyer.phone,
            email=buyer.email,
            address=buyer.address,
            is_active=buyer.is_active,
            notes=buyer.notes,
            version=buyer.version,
        )

    def create_buyer(self, dto: BuyerCreateDTO) -> BuyerDTO:
        """Cadastra um novo comprador/cliente."""
        SessionContext.require_permission(Permission.SALES_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        if not dto.name or not dto.name.strip():
            raise ValidationError("O nome ou razão social do comprador é obrigatório.")

        # Verificar unicidade de documento normalizado (apenas dígitos) se informado
        if dto.document and dto.document.strip():
            doc_digits = clean_document(dto.document)
            existing = self.buyer_repo.get_by_document(doc_digits) if doc_digits else None
            if existing:
                raise ValidationError(_document_taken(existing, dto.document))

        buyer = Buyer(
            name=dto.name.strip(),
            buyer_type=dto.buyer_type,
            document=dto.document.strip() if dto.document else None,
            phone=dto.phone.strip() if dto.phone else None,
            email=dto.email.strip() if dto.email else None,
            address=dto.address.strip() if dto.address else None,
            notes=dto.notes.strip() if dto.notes else None,
        )
        buyer.validate()

        session = self.buyer_repo.session
        try:
            saved = self.buyer_repo.add(buyer, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="Buyer",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={"name": saved.name, "type": saved.buyer_type.value},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        return self._to_dto(saved)

    def update_buyer(self, dto: BuyerUpdateDTO, *, expected_version: int | None = None) -> BuyerDTO:
        """Atualiza dados cadastrais de um comprador."""
        SessionContext.require_permission(Permission.SALES_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.buyer_repo) as session:
            existing = self.buyer_repo.get_by_id(dto.id, fresh=True)
            refuse_if_changed(expected_version, existing.version if existing else None)
            if not existing:
                raise EntityNotFoundError(f"Comprador com ID {dto.id} não encontrado.")

            if not dto.name or not dto.name.strip():
                raise ValidationError("O nome ou razão social do comprador é obrigatório.")

            if dto.document and dto.document.strip():
                doc_digits = clean_document(dto.document)
                by_doc = (
                    self.buyer_repo.get_by_document(doc_digits, exclude_id=dto.id)
                    if doc_digits
                    else None
                )
                if by_doc and by_doc.id != dto.id:
                    raise ValidationError(_document_taken(by_doc, dto.document))

            before = snapshot(existing, _AUDITED)
            existing.name = dto.name.strip()
            existing.buyer_type = dto.buyer_type
            existing.document = dto.document.strip() if dto.document else None
            existing.phone = dto.phone.strip() if dto.phone else None
            existing.email = dto.email.strip() if dto.email else None
            existing.address = dto.address.strip() if dto.address else None
            existing.is_active = dto.is_active
            existing.notes = dto.notes.strip() if dto.notes else None
            existing.validate()
            existing.mark_updated()

            saved = self.buyer_repo.update(existing, commit=False)
            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="Buyer",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "name": saved.name,
                    "type": saved.buyer_type.value,
                    "changes": changed_fields(before, snapshot(saved, _AUDITED)),
                },
                session=session,
            )
        return self._to_dto(saved)

    def get_buyer(self, buyer_id: str) -> BuyerDTO | None:
        """Recupera comprador por ID."""
        SessionContext.require_permission(Permission.SALES_READ)
        buyer = self.buyer_repo.get_by_id(buyer_id)
        return self._to_dto(buyer) if buyer else None

    @one_cpf_check()
    def list_buyers(self, include_inactive: bool = False) -> list[BuyerDTO]:
        """Lista todos os compradores."""
        SessionContext.require_permission(Permission.SALES_READ)
        buyers = self.buyer_repo.list_all(include_inactive=include_inactive)
        return [self._to_dto(b) for b in buyers]

    @one_cpf_check()
    def search_buyers(self, query: str, active_only: bool = True) -> list[BuyerDTO]:
        """Busca compradores por termo."""
        SessionContext.require_permission(Permission.SALES_READ)
        buyers = self.buyer_repo.search(query, active_only=active_only, partial_cpf=can_read_cpf())
        return [self._to_dto(b) for b in buyers]

    def deactivate_buyer(self, buyer_id: str, *, expected_version: int | None = None) -> BuyerDTO:
        """Inativa um comprador."""
        SessionContext.require_permission(Permission.SALES_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.buyer_repo) as session:
            existing = self.buyer_repo.get_by_id(buyer_id, fresh=True)
            refuse_if_changed(expected_version, existing.version if existing else None)
            if not existing:
                raise EntityNotFoundError(f"Comprador com ID {buyer_id} não encontrado.")

            existing.is_active = False
            existing.mark_updated()

            saved = self.buyer_repo.update(existing, commit=False)
            self.audit_repo.log(
                action=AuditAction.DEACTIVATE,
                entity_name="Buyer",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={"name": saved.name},
                session=session,
            )
        return self._to_dto(saved)

    def activate_buyer(self, buyer_id: str, *, expected_version: int | None = None) -> BuyerDTO:
        """Reativa um comprador."""
        SessionContext.require_permission(Permission.SALES_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.buyer_repo) as session:
            existing = self.buyer_repo.get_by_id(buyer_id, fresh=True)
            refuse_if_changed(expected_version, existing.version if existing else None)
            if not existing:
                raise EntityNotFoundError(f"Comprador com ID {buyer_id} não encontrado.")

            existing.is_active = True
            existing.mark_updated()

            saved = self.buyer_repo.update(existing, commit=False)
            self.audit_repo.log(
                action=AuditAction.ACTIVATE,
                entity_name="Buyer",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={"name": saved.name},
                session=session,
            )
        return self._to_dto(saved)
