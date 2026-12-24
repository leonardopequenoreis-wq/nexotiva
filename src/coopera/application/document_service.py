# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Documentos e Pendências Operacionais (Trilha A — CND10).

Gerencia checklist e conformidade documental de cooperados (ex.: CAF/DAP),
vendas/contratos institucionais (PAA/PNAE, NF, termo de entrega) e documentos
institucionais da cooperativa, com alerta automático de pendência/vencimento.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from uuid import uuid4

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from coopera.application.dtos import OperationalDocumentCreateDTO, OperationalDocumentDTO
from coopera.application.member_privacy import one_cpf_check, visible_text
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    CommercialModality,
    DocumentEntityType,
    DocumentStatus,
    Permission,
    SyncStatus,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CommercialOperationModel,
    MemberModel,
    OperationalDocumentModel,
    SaleModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository

COMMON_DOC_TYPES: tuple[str, ...] = (
    "CAF / DAP",
    "Nota Fiscal",
    "Termo de Entrega / Recebimento",
    "Contrato Institucional (PAA/PNAE)",
    "Estatuto / Ata de Assembleia",
    "Certidão / Regularidade",
    "Documento Pessoal (RG/CPF)",
    "Outro",
)


# Inc 167: documento ligado a uma venda particular é dado privado do cooperado, como a própria
# venda (A04, Inc 118). Sem PRIVATE_MEMBER_READ ele fica fora da lista e não pode ser criado nem
# alterado; seus registros na trilha levam a modalidade, para serem mascarados.
def _private_sale_marker(s: Session, entity_type: str | None, entity_id: str | None) -> dict[str, str]:
    """Modalidade para a trilha de um documento de venda particular; vazio para os demais."""
    if entity_type != DocumentEntityType.COMMERCIAL_OPERATION.value or not entity_id:
        return {}
    op = s.get(CommercialOperationModel, entity_id)
    if op is not None and op.modality == CommercialModality.PRIVATE_MEMBER.value:
        return {"modality": CommercialModality.PRIVATE_MEMBER.value}
    return {}


_LINKED_RECORDS = {
    DocumentEntityType.MEMBER: (MemberModel, "Cooperado não encontrado."),
    DocumentEntityType.SALE: (SaleModel, "Venda não encontrada."),
    DocumentEntityType.COMMERCIAL_OPERATION: (CommercialOperationModel, "Operação comercial não encontrada."),
}


# S-08 (24/12/2026): cada vínculo pede a permissão do registro a que o documento pertence. Antes, qualquer
# permissão de escrita bastava: o Financeiro alterava e apagava documentos de cooperados.
_CAN_READ: dict[DocumentEntityType, tuple[Permission, ...]] = {
    DocumentEntityType.MEMBER: (Permission.MEMBER_READ,),
    DocumentEntityType.SALE: (Permission.SALES_READ,),
    DocumentEntityType.COMMERCIAL_OPERATION: (Permission.SALES_READ, Permission.FINANCE_READ),
    DocumentEntityType.COOPERATIVE: (
        Permission.MEMBER_READ, Permission.SALES_READ, Permission.FINANCE_READ, Permission.REPORT_VIEW,
    ),
}
_CAN_WRITE: dict[DocumentEntityType, tuple[Permission, ...]] = {
    DocumentEntityType.MEMBER: (Permission.MEMBER_WRITE,),
    DocumentEntityType.SALE: (Permission.SALES_WRITE,),
    DocumentEntityType.COMMERCIAL_OPERATION: (Permission.SALES_WRITE,),
    DocumentEntityType.COOPERATIVE: (Permission.FINANCE_WRITE, Permission.USER_MANAGE),
}
_ANY_WRITE = tuple({permission: None for needed in _CAN_WRITE.values() for permission in needed})


def _require_linked_record(s: Session, etype: DocumentEntityType, entity_id: str | None) -> None:
    """Recusa o vínculo com registro inexistente ou excluído, que deixaria o documento órfão.

    A resposta é a mesma da operação particular escondida: ela não revela que o registro existe.
    """
    if etype not in _LINKED_RECORDS:
        return
    model, message = _LINKED_RECORDS[etype]
    record = s.get(model, entity_id)
    if record is None or record.deleted_at is not None:
        raise EntityNotFoundError(message)


def only_visible_documents(stmt):
    """Deixa na consulta só os documentos que o perfil pode ver, pelo vínculo de cada um.

    Sem PRIVATE_MEMBER_READ, tira também os ligados a venda particular.
    """
    stmt = stmt.where(OperationalDocumentModel.entity_type.in_(
        [etype.value for etype, needed in _CAN_READ.items() if SessionContext.has_any_permission(*needed)]
    ))
    if SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
        return stmt
    private_ops = select(CommercialOperationModel.id).where(
        CommercialOperationModel.modality == CommercialModality.PRIVATE_MEMBER.value
    )
    return stmt.where(
        ~and_(
            OperationalDocumentModel.entity_type == DocumentEntityType.COMMERCIAL_OPERATION.value,
            OperationalDocumentModel.entity_id.in_(private_ops),
        )
    )


class DocumentService:
    """Cadastro, atualização de status e alertas de documentos operacionais."""

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _resolve_entity_label(
        session: Session,
        entity_type: str,
        entity_id: str | None,
    ) -> str:
        if entity_type == DocumentEntityType.COOPERATIVE.value or not entity_id:
            return "Cooperativa"
        if entity_type == DocumentEntityType.MEMBER.value:
            m = session.get(MemberModel, entity_id)
            return m.name if m else f"Cooperado ({entity_id[:8]})"
        if entity_type == DocumentEntityType.SALE.value:
            s = session.get(SaleModel, entity_id)
            return f"Venda {s.sale_date.strftime('%d/%m/%Y')}" if s else f"Venda ({entity_id[:8]})"
        if entity_type == DocumentEntityType.COMMERCIAL_OPERATION.value:
            op = session.get(CommercialOperationModel, entity_id)
            return f"Op. {op.buyer_name}" if op else f"Operação ({entity_id[:8]})"
        return entity_id[:8]

    @classmethod
    def _to_dto(
        cls,
        session: Session,
        row: OperationalDocumentModel,
        ref_date: date | None = None,
        days_ahead: int = 30,
    ) -> OperationalDocumentDTO:
        today = ref_date or date.today()
        is_expired = False
        is_expiring_soon = False
        if row.expires_on is not None and row.status not in {
            DocumentStatus.WAIVED.value,
            DocumentStatus.EXPIRED.value,
        }:
            if row.expires_on < today:
                is_expired = True
            elif row.expires_on <= today + timedelta(days=days_ahead):
                is_expiring_soon = True
        elif row.status == DocumentStatus.EXPIRED.value:
            is_expired = True

        return OperationalDocumentDTO(
            id=row.id,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            entity_label=cls._resolve_entity_label(session, row.entity_type, row.entity_id),
            doc_type=row.doc_type,
            title=visible_text(row.title) or "",
            reference_code=visible_text(row.reference_code),
            status=row.status,
            issue_date=row.issue_date,
            expires_on=row.expires_on,
            file_reference=visible_text(row.file_reference),
            notes=visible_text(row.notes),
            recorded_by=row.recorded_by,
            is_expired=is_expired,
            is_expiring_soon=is_expiring_soon,
        )

    @staticmethod
    def can_write(entity_type: DocumentEntityType | str | None = None) -> bool:
        """Se o perfil registra, valida e remove documentos deste vínculo; sem vínculo, de algum deles."""
        needed = _ANY_WRITE if entity_type is None else _CAN_WRITE[DocumentEntityType(entity_type)]
        return SessionContext.has_any_permission(*needed)

    def create_document(self, dto: OperationalDocumentCreateDTO) -> OperationalDocumentDTO:
        """Registra um novo documento ou pendência documental com trilha de auditoria."""
        SessionContext.require_any_permission(*_ANY_WRITE)
        try:
            etype = DocumentEntityType(dto.entity_type)
        except ValueError as exc:
            raise ValidationError("Tipo de vínculo documental inválido.") from exc
        SessionContext.require_any_permission(*_CAN_WRITE[etype])
        try:
            status = DocumentStatus(dto.status)
        except ValueError as exc:
            raise ValidationError("Situação documental inválida.") from exc

        doc_type = (dto.doc_type or "").strip()
        title = (dto.title or "").strip()
        if not doc_type:
            raise ValidationError("Informe o tipo do documento (ex.: CAF/DAP, Nota Fiscal).")
        if not title:
            raise ValidationError("Informe o título ou descrição do documento.")
        if etype != DocumentEntityType.COOPERATIVE and not (dto.entity_id or "").strip():
            raise ValidationError("Selecione o registro vinculado ao documento.")
        if dto.issue_date and dto.expires_on and dto.expires_on < dto.issue_date:
            raise ValidationError("A data de validade não pode ser anterior à data de emissão.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                linked_id = (dto.entity_id or "").strip() or None
                _require_linked_record(s, etype, linked_id)
                private_marker = _private_sale_marker(s, etype.value, linked_id)
                if private_marker and not SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
                    raise EntityNotFoundError("Operação comercial não encontrada.")

                now = utc_now()
                row = OperationalDocumentModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    entity_type=etype.value,
                    entity_id=(dto.entity_id or "").strip() or None,
                    doc_type=doc_type[:80],
                    title=title[:160],
                    reference_code=(dto.reference_code or "").strip()[:120] or None,
                    status=status.value,
                    issue_date=dto.issue_date,
                    expires_on=dto.expires_on,
                    file_reference=(dto.file_reference or "").strip()[:500] or None,
                    notes=(dto.notes or "").strip() or None,
                    recorded_by=operator_name,
                )
                s.add(row)
                s.flush()

                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="OperationalDocument",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "linked_entity_type": row.entity_type,
                        "linked_entity_id": row.entity_id,
                        "doc_type": row.doc_type,
                        "title": row.title,
                        "status": row.status,
                        "expires_on": row.expires_on.isoformat() if row.expires_on else None,
                        **private_marker,
                    },
                    session=s,
                )
                s.commit()
                return self._to_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def update_status(
        self,
        document_id: str,
        new_status: DocumentStatus | str,
        *,
        reference_code: str | None = None,
        file_reference: str | None = None,
        notes: str | None = None,
    ) -> OperationalDocumentDTO:
        """Atualiza a situação documental (ex.: PENDING -> VALIDATED) com auditoria."""
        SessionContext.require_any_permission(*_ANY_WRITE)
        try:
            target_status = (
                new_status if isinstance(new_status, DocumentStatus) else DocumentStatus(new_status)
            )
        except ValueError as exc:
            raise ValidationError("Situação documental inválida.") from exc

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    only_visible_documents(select(OperationalDocumentModel).where(
                        OperationalDocumentModel.id == document_id,
                        OperationalDocumentModel.deleted_at.is_(None),
                    ))
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Documento operacional não encontrado.")
                SessionContext.require_any_permission(*_CAN_WRITE[DocumentEntityType(row.entity_type)])

                old_status = row.status
                row.status = target_status.value
                if reference_code is not None:
                    row.reference_code = reference_code.strip()[:120] or None
                if file_reference is not None:
                    row.file_reference = file_reference.strip()[:500] or None
                if notes is not None:
                    row.notes = notes.strip() or None
                row.updated_at = utc_now()
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="OperationalDocument",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "old_status": old_status,
                        "new_status": row.status,
                        "doc_type": row.doc_type,
                        **_private_sale_marker(s, row.entity_type, row.entity_id),
                    },
                    session=s,
                )
                s.commit()
                return self._to_dto(s, row)
            except Exception:
                s.rollback()
                raise

    def delete_document(self, document_id: str, reason: str = "") -> None:
        """Inativa (soft delete) um registro documental preservando trilha de auditoria."""
        SessionContext.require_any_permission(*_ANY_WRITE)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    only_visible_documents(select(OperationalDocumentModel).where(
                        OperationalDocumentModel.id == document_id,
                        OperationalDocumentModel.deleted_at.is_(None),
                    ))
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Documento operacional não encontrado.")
                SessionContext.require_any_permission(*_CAN_WRITE[DocumentEntityType(row.entity_type)])

                now = utc_now()
                row.deleted_at = now
                row.updated_at = now
                row.version += 1

                self.audit_repo.log(
                    action=AuditAction.DELETE,
                    entity_name="OperationalDocument",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "doc_type": row.doc_type,
                        "title": row.title,
                        "reason": reason.strip(),
                        **_private_sale_marker(s, row.entity_type, row.entity_id),
                    },
                    session=s,
                )
                s.commit()
            except Exception:
                s.rollback()
                raise

    @one_cpf_check()
    def list_documents(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        status: str | None = None,
        only_alerts: bool = False,
        reference_date: date | None = None,
        days_ahead: int = 30,
    ) -> list[OperationalDocumentDTO]:
        """Lista documentos operacionais com filtros e cálculo de vencimento."""
        SessionContext.require_any_permission(
            Permission.MEMBER_READ,
            Permission.SALES_READ,
            Permission.FINANCE_READ,
            Permission.REPORT_VIEW,
        )
        with self._create_session() as s:
            stmt = only_visible_documents(
                select(OperationalDocumentModel).where(OperationalDocumentModel.deleted_at.is_(None))
            )
            if entity_type:
                stmt = stmt.where(OperationalDocumentModel.entity_type == entity_type)
            if entity_id:
                stmt = stmt.where(OperationalDocumentModel.entity_id == entity_id)
            if status:
                stmt = stmt.where(OperationalDocumentModel.status == status)
            stmt = stmt.order_by(
                OperationalDocumentModel.expires_on.asc().nullslast(),
                OperationalDocumentModel.created_at.desc(),
            )
            rows = s.execute(stmt).scalars().all()
            dtos = [
                self._to_dto(s, r, ref_date=reference_date, days_ahead=days_ahead)
                for r in rows
            ]
            if only_alerts:
                dtos = [
                    d
                    for d in dtos
                    if d.status == DocumentStatus.PENDING.value or d.is_expired or d.is_expiring_soon
                ]
            return dtos
