# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para política livre de contribuição operacional (I2.2 — CND04 / D07).

Diretriz vinculante D07: não existe percentual fixo obrigatório nem padrão de 15%.
Os três estados são estritamente distintos:
- UNCONFIGURED: nenhuma política ativa vigente na data (NÃO equivale a zero escolhido).
- EXEMPT_ZERO: política explicitamente configurada com 0,00%.
- CONFIGURED_RATE: política configurada com percentual > 0,00%.
Alterações de política ou vigência nunca reescrevem apurações históricas.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from coopera.application.dtos import (
    ContributionAssessmentDTO,
    ContributionPolicyCreateDTO,
    ContributionPolicyDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
)
from coopera.application.private_cash import CONTRIBUTION_TITLE_PREFIX
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.title_service import RETENTION_REASON_PREFIX, TitleService
from coopera.domain.entities import ensure_utc, utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_sensible_year
from coopera.domain.value_objects import (
    AuditAction,
    CommercialModality,
    ContributionAssessmentStatus,
    ContributionPolicyState,
    PaymentMethod,
    Permission,
    SyncStatus,
    TitleOriginType,
    TitleStatus,
    TitleType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    CommercialOperationDeliveryModel,
    ContributionAssessmentModel,
    ContributionPolicyModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import reversal_transaction_ids
from coopera.utils.formatting import format_count, format_currency, plural
from coopera.utils.validators import parse_decimal, parse_percent

ZERO = Decimal("0.00")
HUNDRED = Decimal("100.00")
# A baixa e a auditoria de uma retenção saem na mesma transação; mais que isto indica relógio alterado.
OLD_RETENTION_MAX_GAP = timedelta(minutes=1)
VALID_POLICY_MODALITIES = {m.value for m in CommercialModality} | {"ALL"}


def _hide_private_assessments(stmt):
    """S01 (Inc 152): sem PRIVATE_MEMBER_READ, apurações de venda particular ficam fora da consulta.

    Mesma regra das operações comerciais (A04, Inc 118): venda particular é dado do cooperado.
    """
    if SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
        return stmt
    return stmt.where(ContributionAssessmentModel.modality != CommercialModality.PRIVATE_MEMBER.value)


# Decisão do responsável pelo produto em 12/12/2026 ("Uma linha com o total", "Sempre mostrar"):
# sem PRIVATE_MEMBER_READ, a prestação de contas reúne as apurações de venda particular numa linha
# só, sem política, taxa nem documento, mesmo com uma única venda no período (S01, Inc 160). Os
# totais do relatório incluem essas apurações e fecham com o relatório detalhado.
PRIVATE_AGGREGATE_LABEL = "Vendas particulares (total, sem detalhe)"


class ContributionService:
    """Casos de uso de configuração de políticas e apuração imutável de contribuições."""

    def __init__(
        self,
        audit_repo: AuditRepository | None = None,
        title_service: TitleService | None = None,
        session_factory: Callable[[], Session] | None = None,
    ):
        self.audit_repo = audit_repo or AuditRepository()
        self.title_service = title_service or TitleService(session_factory=session_factory)
        self._session_factory = session_factory

    def _create_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    @staticmethod
    def _to_policy_dto(row: ContributionPolicyModel) -> ContributionPolicyDTO:
        return ContributionPolicyDTO(
            id=row.id,
            name=row.name,
            applicable_modality=row.applicable_modality,
            rate_percent=Decimal(str(row.rate_percent)).quantize(Decimal("0.01")),
            effective_from=row.effective_from,
            effective_to=row.effective_to,
            reference_document=row.reference_document,
            is_active=bool(row.is_active),
            notes=row.notes,
        )

    @staticmethod
    def _received_by_title(
        session: Session, rows: list[ContributionAssessmentModel], until: date | None = None
    ) -> dict[str, Decimal]:
        """Quanto de cada contribuição reconhecida já foi recebido pelo título dela.

        A baixa muda o título e não a contribuição; o recebido é sempre lido do título, para que a baixa
        parcial e o estorno apareçam sem uma segunda gravação que possa ficar para trás (C1, 22/12/2026:
        a Prestação de Contas mostrava como pendente o que já estava no caixa).
        Com ``until``, recebido = baixas até o dia - estornos até o dia, mesmo da que hoje está retida.
        """
        by_title = {
            row.title_id: row
            for row in rows
            if row.title_id is not None
            and (until is not None or row.status == ContributionAssessmentStatus.RECOGNIZED.value)
        }
        if not by_title:
            return {}
        settled_amount = FinancialTitleModel.settled_amount
        if until is not None:
            entry = FinancialTitleSettlementModel
            settled_amount = (
                select(func.coalesce(func.sum(case((entry.is_reversal.is_(True), -entry.amount), else_=entry.amount)), 0))
                .where(
                    entry.title_id == FinancialTitleModel.id, entry.deleted_at.is_(None), entry.settlement_date <= until
                )
                .correlate(FinancialTitleModel)
                .scalar_subquery()
            )
        titles = session.execute(
            select(FinancialTitleModel.id, settled_amount).where(
                FinancialTitleModel.origin_type == TitleOriginType.CONTRIBUTION.value,
                FinancialTitleModel.deleted_at.is_(None),
                FinancialTitleModel.status != TitleStatus.CANCELLED.value,
            )
        )
        return {
            by_title[title_id].id: min(
                Decimal(str(settled)).quantize(Decimal("0.01")),
                Decimal(str(by_title[title_id].computed_amount)).quantize(Decimal("0.01")),
            )
            for title_id, settled in titles
            if title_id in by_title and settled
        }

    @staticmethod
    def _release_dead_title(session: Session, row: ContributionAssessmentModel) -> None:
        """Solta a contribuição reconhecida cujo título foi cancelado: não há cobrança em aberto."""
        if row.status != ContributionAssessmentStatus.RECOGNIZED.value or row.title_id is None:
            return
        title = session.get(FinancialTitleModel, row.title_id)
        if title is not None and title.status == TitleStatus.CANCELLED.value:
            row.status = ContributionAssessmentStatus.CALCULATED.value
            row.title_id = None

    def assessment_dtos_on(
        self, session: Session, rows: list[ContributionAssessmentModel], day: date
    ) -> list[ContributionAssessmentDTO]:
        """As apurações com a situação que tinham no fim do dia ``day``.

        X-14 (27/12/2026): o extrato de um período passado descontava a contribuição em aberto e, na tabela,
        mostrava-a como paga, por causa de uma baixa posterior. A cobrança, a baixa e a retenção feitas depois do
        dia ainda não valem nele. A cancelada continua cancelada, como o título: cancelar é corrigir.
        """
        charged = set(session.scalars(
            select(FinancialTitleModel.id).where(
                FinancialTitleModel.origin_type == TitleOriginType.CONTRIBUTION.value,
                FinancialTitleModel.issue_date <= day,
            )
        ))
        received = self._received_by_title(session, rows, day)

        def then(row: ContributionAssessmentModel, now: ContributionAssessmentDTO) -> ContributionAssessmentDTO:
            if now.status in (ContributionAssessmentStatus.CANCELLED, ContributionAssessmentStatus.PENDING_PRICE):
                return now
            title_id = now.title_id if now.title_id in charged else None
            if self._retained_on(session, row, day):
                status = ContributionAssessmentStatus.RETAINED
            elif title_id is None:
                known = now.status  # reconhecida sem gerar cobrança: não há título que diga a data
                if known == ContributionAssessmentStatus.RETAINED:
                    known = self._last_retention(session, row)[1].get("previous_status")
                recognized = now.title_id is None and known == ContributionAssessmentStatus.RECOGNIZED
                status = ContributionAssessmentStatus.RECOGNIZED if recognized else ContributionAssessmentStatus.CALCULATED
            elif now.computed_amount > ZERO and received.get(row.id, ZERO) == now.computed_amount:
                status = ContributionAssessmentStatus.PAID
            else:
                status = ContributionAssessmentStatus.RECOGNIZED
            return replace(now, status=status, title_id=title_id)

        return [then(row, now) for row, now in zip(rows, self.assessment_dtos(session, rows), strict=True)]

    def _retained_on(self, s: Session, row: ContributionAssessmentModel, day: date) -> bool:
        """A contribuição estava retida no acerto no fim do dia, pelas datas da retenção e do estorno dela."""
        retained = False
        for moment, details in self._assessment_audit(s, row.id):
            is_retention = details.get("status") == ContributionAssessmentStatus.RETAINED.value
            if not is_retention and not details.get("retention_reversed"):
                continue
            written = details.get("retention_date" if is_retention else "reversal_date")
            when = date.fromisoformat(written) if written else ensure_utc(moment).astimezone().date()
            if when <= day:
                retained = is_retention
        return retained

    @classmethod
    def assessment_dtos(
        cls, session: Session, rows: list[ContributionAssessmentModel]
    ) -> list[ContributionAssessmentDTO]:
        """Apurações para leitura; a que foi recebida por inteiro aparece como paga.

        A que ficou presa a um título cancelado (bases anteriores a 22/12/2026) aparece como calculada,
        pronta para ser cobrada ou retida (D13).
        """
        received = cls._received_by_title(session, rows)
        cancelled = set(session.execute(
            select(FinancialTitleModel.id).where(
                FinancialTitleModel.origin_type == TitleOriginType.CONTRIBUTION.value,
                FinancialTitleModel.status == TitleStatus.CANCELLED.value,
            )
        ).scalars())
        dtos = []
        for row in rows:
            dto = cls._to_assessment_dto(row)
            if row.status == ContributionAssessmentStatus.RECOGNIZED.value and row.title_id in cancelled:
                dto = replace(dto, status=ContributionAssessmentStatus.CALCULATED, title_id=None)
            if dto.computed_amount > ZERO and received.get(row.id, ZERO) == dto.computed_amount:
                dto = replace(dto, status=ContributionAssessmentStatus.PAID)
            dtos.append(dto)
        return dtos

    @staticmethod
    def _to_assessment_dto(row: ContributionAssessmentModel) -> ContributionAssessmentDTO:
        rate = (
            Decimal(str(row.applied_rate_percent)).quantize(Decimal("0.01"))
            if row.applied_rate_percent is not None
            else None
        )
        return ContributionAssessmentDTO(
            id=row.id,
            command_id=row.command_id,
            policy_state=ContributionPolicyState(row.policy_state),
            modality=CommercialModality(row.modality),
            operation_type=row.operation_type,
            operation_id=row.operation_id,
            operation_date=row.operation_date,
            base_amount=Decimal(str(row.base_amount)).quantize(Decimal("0.01")),
            computed_amount=Decimal(str(row.computed_amount)).quantize(Decimal("0.01")),
            status=ContributionAssessmentStatus(row.status),
            policy_id=row.policy_id,
            policy_name=row.policy_name,
            applied_rate_percent=rate,
            member_id=row.member_id,
            title_id=row.title_id,
            reference_document=row.reference_document,
            notes=row.notes,
        )

    def create_policy(self, dto: ContributionPolicyCreateDTO) -> ContributionPolicyDTO:
        """Cadastra política livre de contribuição (aceita 0,00% até 100,00%, sem padrão fixo)."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        name = (dto.name or "").strip()
        if not name:
            raise ValidationError("O nome da política de contribuição é obrigatório.")
        modality = (dto.applicable_modality or "").strip().upper()
        if modality not in VALID_POLICY_MODALITIES:
            raise ValidationError("Modalidade aplicável inválida para a política de contribuição.")
        rate = parse_percent(dto.rate_percent, exact=True)
        if rate < ZERO or rate > HUNDRED:
            raise ValidationError("O percentual de contribuição deve estar entre 0,00% e 100,00%.")
        if type(dto.effective_from) is not date:
            raise ValidationError("Informe uma data válida de início de vigência.")
        check_sensible_year(dto.effective_from, what="de início de vigência")
        if dto.effective_to is not None:
            if type(dto.effective_to) is not date or dto.effective_to < dto.effective_from:
                raise ValidationError("A data final de vigência deve ser igual ou posterior à inicial.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                now = utc_now()
                row = ContributionPolicyModel(
                    id=str(uuid4()),
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    version=1,
                    device_id=coordinator.device_id,
                    sync_status=SyncStatus.LOCAL_ONLY.value,
                    name=name,
                    applicable_modality=modality,
                    rate_percent=rate,
                    effective_from=dto.effective_from,
                    effective_to=dto.effective_to,
                    reference_document=dto.reference_document.strip() if dto.reference_document else None,
                    is_active=True,
                    notes=dto.notes.strip() if dto.notes else None,
                )
                s.add(row)
                s.flush()
                self.audit_repo.log(
                    action=AuditAction.CREATE,
                    entity_name="ContributionPolicy",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "name": row.name,
                        "modality": row.applicable_modality,
                        "rate_percent": str(row.rate_percent),
                        "effective_from": row.effective_from.isoformat(),
                    },
                    session=s,
                )
                result = self._to_policy_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def close_policy(self, policy_id: str, *, effective_to: date) -> ContributionPolicyDTO:
        """Encerra vigência de uma política preservando intactos os cálculos históricos."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        if type(effective_to) is not date:
            raise ValidationError("Informe uma data válida de encerramento de vigência.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                row = s.execute(
                    select(ContributionPolicyModel).where(
                        ContributionPolicyModel.id == policy_id,
                        ContributionPolicyModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Política de contribuição não encontrada.")
                if effective_to < row.effective_from:
                    raise ValidationError("A data de encerramento não pode ser anterior ao início da vigência.")

                row.effective_to = effective_to
                row.updated_at = utc_now()
                row.version += 1
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="ContributionPolicy",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"effective_to": effective_to.isoformat()},
                    session=s,
                )
                result = self._to_policy_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def resolve_policy(
        self,
        modality: CommercialModality,
        operation_date: date,
        *,
        session: Session | None = None,
    ) -> tuple[ContributionPolicyState, ContributionPolicyDTO | None]:
        """Resolve a política vigente na data sem nunca aplicar taxa padrão implícita."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        if type(operation_date) is not date:
            raise ValidationError("Informe uma data de operação válida.")

        if session is not None:
            return resolve_policy_in_session(session, modality, operation_date)
        with self._create_session() as s:
            return resolve_policy_in_session(s, modality, operation_date)

    def assess_contribution(
        self,
        *,
        command_id: str,
        modality: CommercialModality,
        operation_type: str,
        operation_id: str,
        member_id: str | None,
        operation_date: date,
        base_amount: Decimal | str,
        notes: str | None = None,
    ) -> ContributionAssessmentDTO:
        """Apura e grava snapshot imutável da contribuição (idempotente por command_id)."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        if CommercialModality(modality) == CommercialModality.PRIVATE_MEMBER:
            # Decisão do responsável pelo produto em 12/12/2026 ("Só Admin e Gestor", Inc 163): apura
            # venda particular só quem pode vê-la, como no registro da venda (decisão 3, Inc 160).
            SessionContext.require_permission(Permission.PRIVATE_MEMBER_READ)

        cmd_id = (command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de apuração é obrigatório.")
        base = parse_decimal(base_amount, exact=True)
        if base < ZERO:
            raise ValidationError("A base de cálculo da contribuição não pode ser negativa.")
        if type(operation_date) is not date:
            raise ValidationError("Informe uma data válida para a apuração.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                if operation_type.strip() == MANUAL_OPERATION_TYPE and s.execute(
                    select(CommercialOperationDeliveryModel.id).where(
                        CommercialOperationDeliveryModel.operation_id == operation_id,
                        CommercialOperationDeliveryModel.deleted_at.is_(None),
                    ).limit(1)
                ).scalar_one_or_none() is not None:
                    raise ValidationError(
                        "Esta operação já é apurada pelas entregas aceitas; não apure o valor total de novo."
                    )
                if s.scalar(
                    select(ContributionAssessmentModel.id).where(
                        ContributionAssessmentModel.operation_type == operation_type.strip(),
                        ContributionAssessmentModel.operation_id == operation_id.strip(),
                        ContributionAssessmentModel.member_id == member_id,
                        ContributionAssessmentModel.command_id != cmd_id,
                        ContributionAssessmentModel.status != ContributionAssessmentStatus.CANCELLED.value,
                        ContributionAssessmentModel.deleted_at.is_(None),
                    ).limit(1)
                ) is not None:
                    raise ValidationError(
                        "A contribuição desta operação já foi apurada para este cooperado. Confira na aba Contribuições."
                    )
                row = assess_in_session(
                    s,
                    device_id=coordinator.device_id,
                    audit_repo=self.audit_repo,
                    operator_name=operator_name,
                    operator_id=operator_id,
                    command_id=cmd_id,
                    modality=modality,
                    operation_type=operation_type,
                    operation_id=operation_id,
                    member_id=member_id,
                    operation_date=operation_date,
                    base_amount=base,
                    notes=notes,
                )
                result = self._to_assessment_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def list_policies(
        self,
        *,
        active_only: bool = False,
        modality: str | None = None,
    ) -> list[ContributionPolicyDTO]:
        """Lista políticas de contribuição cadastradas em ordem cronológica reversa."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            stmt = select(ContributionPolicyModel).where(
                ContributionPolicyModel.deleted_at.is_(None),
            )
            if active_only:
                stmt = stmt.where(ContributionPolicyModel.is_active.is_(True))
            if modality:
                stmt = stmt.where(ContributionPolicyModel.applicable_modality == modality.strip().upper())
            stmt = stmt.order_by(
                ContributionPolicyModel.effective_from.desc(),
                ContributionPolicyModel.created_at.desc(),
            )
            return [self._to_policy_dto(r) for r in s.execute(stmt).scalars().all()]

    def list_assessments(
        self,
        *,
        member_id: str | None = None,
        status: ContributionAssessmentStatus | None = None,
    ) -> list[ContributionAssessmentDTO]:
        """Lista apurações históricas de contribuição preservando snapshots imutáveis."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            stmt = _hide_private_assessments(select(ContributionAssessmentModel).where(
                ContributionAssessmentModel.deleted_at.is_(None),
            ))
            if member_id:
                stmt = stmt.where(ContributionAssessmentModel.member_id == member_id)
            stmt = stmt.order_by(
                ContributionAssessmentModel.operation_date.desc(),
                ContributionAssessmentModel.created_at.desc(),
            )
            # A situação "Paga" vem do título; por isso o filtro é aplicado depois da leitura.
            dtos = self.assessment_dtos(s, list(s.execute(stmt).scalars()))
            return dtos if status is None else [dto for dto in dtos if dto.status == status]

    def get_assessment(self, assessment_id: str) -> ContributionAssessmentDTO:
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            row = s.execute(
                _hide_private_assessments(select(ContributionAssessmentModel).where(
                    ContributionAssessmentModel.id == assessment_id,
                    ContributionAssessmentModel.deleted_at.is_(None),
                ))
            ).scalar_one_or_none()
            if row is None:
                raise EntityNotFoundError("Apuração de contribuição não encontrada.")
            return self.assessment_dtos(s, [row])[0]

    def recognize_assessment(
        self,
        assessment_id: str,
        *,
        create_receivable_title: bool = False,
        due_date: date | None = None,
    ) -> ContributionAssessmentDTO:
        """Reconhece uma contribuição calculada e, opcionalmente, emite título a receber vinculado."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                # Inc 167: sem PRIVATE_MEMBER_READ, a apuração particular não existe aqui, como
                # em get_assessment; quem não a vê não emite o título dela.
                row = s.execute(
                    _hide_private_assessments(select(ContributionAssessmentModel).where(
                        ContributionAssessmentModel.id == assessment_id,
                        ContributionAssessmentModel.deleted_at.is_(None),
                    ))
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Apuração de contribuição não encontrada.")
                if row.status == ContributionAssessmentStatus.CANCELLED.value:
                    raise ValidationError("Não é possível reconhecer uma apuração cancelada.")
                if row.policy_state == ContributionPolicyState.UNCONFIGURED.value:
                    raise ValidationError(
                        "Não é possível reconhecer cobrança quando a política de contribuição não está configurada."
                    )
                if row.status == ContributionAssessmentStatus.PENDING_PRICE.value:
                    raise ValidationError(
                        "Esta contribuição ainda está pendente de preço; confirme o preço antes de reconhecer."
                    )
                self._release_dead_title(s, row)
                if row.status == ContributionAssessmentStatus.RETAINED.value:
                    raise ValidationError(
                        "Esta contribuição já foi retida em um acerto e não pode ser cobrada de novo. "
                        "Se a retenção foi um engano, use \"Estornar Retenção\" em Títulos."
                    )
                if row.status != ContributionAssessmentStatus.CALCULATED.value and not (
                    create_receivable_title and row.title_id is None
                ):
                    raise ValidationError(
                        "Esta contribuição já foi reconhecida. Se há um título, acompanhe o recebimento em Títulos."
                    )

                computed = Decimal(str(row.computed_amount)).quantize(Decimal("0.01"))
                if create_receivable_title and computed > ZERO and row.title_id is None:
                    title_due = due_date or row.operation_date
                    rate_label = (
                        f"{Decimal(str(row.applied_rate_percent)):.2f}%".replace(".", ",")
                        if row.applied_rate_percent is not None
                        else "0,00%"
                    )
                    titles = self.title_service.create_title(
                        FinancialTitleCreateDTO(
                            title_type=TitleType.RECEIVABLE,
                            issue_date=row.operation_date,
                            first_due_date=title_due,
                            total_amount=computed,
                            origin_type=TitleOriginType.CONTRIBUTION,
                            origin_id=row.id,
                            member_id=row.member_id,
                            description=f"{CONTRIBUTION_TITLE_PREFIX}{rate_label}) — {row.policy_name or 'Política'}",
                            notes=row.reference_document,
                        ),
                        session=s,
                    )
                    row.title_id = titles[0].id

                row.status = ContributionAssessmentStatus.RECOGNIZED.value
                row.updated_at = utc_now()
                row.version += 1
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="ContributionAssessment",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"status": row.status, "title_id": row.title_id, "modality": row.modality},
                    session=s,
                )
                result = self._to_assessment_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def retain_in_settlement(
        self,
        *,
        command_id: str,
        assessment_id: str,
        payable_title_id: str,
        retention_date: date,
    ) -> ContributionAssessmentDTO:
        """Retém a contribuição no acerto com o cooperado (A05, Inc 131).

        Só para venda conduzida pela cooperativa (``COOP_LED``), em que o valor do cooperado passa
        pelo caixa da cooperativa. Fórmula: repasse = saldo do acerto − contribuição apurada
        (ex.: R$ 2.000,00 − R$ 150,00 = R$ 1.850,00). A retenção abate o título a pagar do acerto
        (``MEMBER_SETTLEMENT``) por compensação, sem lançamento de caixa; se a contribuição já tem
        título a receber, ele é quitado pela mesma compensação. A contribuição passa a "Retida".
        Idempotente por ``command_id``.
        """
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        cmd_id = (command_id or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de retenção é obrigatório.")
        if type(retention_date) is not date:
            raise ValidationError("Informe uma data válida para a retenção.")
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        payable_cmd = _retention_command_id(cmd_id, "payable")
        receivable_cmd = _retention_command_id(cmd_id, "receivable")

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                # C-04 (Inc 179): apuração particular escondida responde como inexistente; antes a
                # recusa por modalidade revelava que ela existia.
                row = s.execute(
                    _hide_private_assessments(
                        select(ContributionAssessmentModel).where(
                            ContributionAssessmentModel.id == assessment_id,
                            ContributionAssessmentModel.deleted_at.is_(None),
                        )
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Apuração de contribuição não encontrada.")

                prior = s.execute(
                    select(FinancialTitleSettlementModel).where(
                        FinancialTitleSettlementModel.command_id == payable_cmd
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if prior.title_id != payable_title_id or row.status != ContributionAssessmentStatus.RETAINED.value:
                        raise ValidationError("O identificador do comando de retenção já foi usado com outros dados.")
                    return self._to_assessment_dto(row)

                if row.status == ContributionAssessmentStatus.CANCELLED.value:
                    raise ValidationError("Não é possível reter uma contribuição cancelada.")
                if row.status == ContributionAssessmentStatus.PENDING_PRICE.value:
                    raise ValidationError("Esta contribuição ainda está pendente de preço; confirme o preço antes.")
                if row.policy_state == ContributionPolicyState.UNCONFIGURED.value:
                    raise ValidationError("A política de contribuição não está configurada; não há o que reter.")
                if row.status == ContributionAssessmentStatus.RETAINED.value:
                    raise ValidationError("Esta contribuição já foi retida em um acerto.")
                if row.status == ContributionAssessmentStatus.PAID.value:
                    raise ValidationError("Esta contribuição já foi paga.")
                self._release_dead_title(s, row)
                previous_status = row.status
                if row.modality != CommercialModality.COOP_LED.value:
                    raise ValidationError(
                        "Só é possível reter no acerto a contribuição de venda da cooperativa; nas demais "
                        "modalidades o comprador paga direto ao cooperado."
                    )
                amount = Decimal(str(row.computed_amount)).quantize(Decimal("0.01"))
                if amount <= ZERO:
                    raise ValidationError("Esta contribuição é de R$ 0,00; não há valor a reter.")

                payable = s.get(FinancialTitleModel, payable_title_id)
                if (
                    payable is None
                    or payable.deleted_at is not None
                    or payable.title_type != TitleType.PAYABLE.value
                    or payable.origin_type != TitleOriginType.MEMBER_SETTLEMENT.value
                ):
                    raise ValidationError("Escolha um título de acerto a pagar ao cooperado.")
                if payable.member_id != row.member_id:
                    raise ValidationError("O acerto precisa ser do mesmo cooperado da contribuição.")
                if payable.status in (TitleStatus.CANCELLED.value, TitleStatus.SETTLED.value):
                    raise ValidationError("Este acerto não está em aberto.")
                remaining = (
                    Decimal(str(payable.original_amount)) - Decimal(str(payable.settled_amount))
                ).quantize(Decimal("0.01"))
                if remaining < amount:
                    raise ValidationError(
                        f"O saldo do acerto ({format_currency(remaining)}) é menor que a contribuição "
                        f"({format_currency(amount)})."
                    )

                receivable = s.get(FinancialTitleModel, row.title_id) if row.title_id else None
                if receivable is not None and receivable.deleted_at is None:
                    rec_settled = Decimal(str(receivable.settled_amount)).quantize(Decimal("0.01"))
                    if rec_settled != ZERO:
                        raise ValidationError(
                            "O título desta contribuição já tem recebimento; não é possível reter."
                        )

                reason = self._retention_reasons(row)[0]
                payable_st = self.title_service.settle_title(
                    FinancialTitleSettlementCreateDTO(
                        title_id=payable.id, command_id=payable_cmd, settlement_date=retention_date,
                        amount=amount, payment_method=PaymentMethod.OUTRO, record_in_finance=False,
                        reason=reason,
                    ),
                    session=s,
                )
                if receivable is not None and receivable.deleted_at is None:
                    self.title_service.settle_title(
                        FinancialTitleSettlementCreateDTO(
                            title_id=receivable.id, command_id=receivable_cmd, settlement_date=retention_date,
                            amount=amount, payment_method=PaymentMethod.OUTRO, record_in_finance=False,
                            reason=reason,
                        ),
                        session=s,
                    )

                row.status = ContributionAssessmentStatus.RETAINED.value
                row.updated_at = utc_now()
                row.version += 1
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="ContributionAssessment",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "status": row.status,
                        "modality": row.modality,
                        "retained_amount": str(amount),
                        "payable_title_id": payable.id,
                        "payable_settlement_id": payable_st.id,
                        "previous_status": previous_status,
                        "retention_date": retention_date.isoformat(),
                    },
                    session=s,
                )
                result = self._to_assessment_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def list_retentions_on_title(self, payable_title_id: str) -> list[ContributionAssessmentDTO]:
        """Contribuições retidas (ainda não estornadas) no acerto a pagar ``payable_title_id``."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            title = s.get(FinancialTitleModel, payable_title_id)
            if title is None or title.deleted_at is not None or not title.member_id:
                return []
            rows = s.execute(
                select(ContributionAssessmentModel).where(
                    ContributionAssessmentModel.deleted_at.is_(None),
                    ContributionAssessmentModel.member_id == title.member_id,
                    ContributionAssessmentModel.status == ContributionAssessmentStatus.RETAINED.value,
                ).order_by(
                    ContributionAssessmentModel.operation_date.asc(),
                    ContributionAssessmentModel.created_at.asc(),
                )
            ).scalars().all()
            found = []
            for row in rows:
                _, details = self._last_retention(s, row)
                if details.get("payable_title_id") == payable_title_id:
                    found.append(self._to_assessment_dto(row))
            return found

    @staticmethod
    def _retention_reasons(row: ContributionAssessmentModel) -> tuple[str, str]:
        """Motivo gravado na baixa da retenção: o texto atual e o anterior a 22/12/2026.

        As retenções antigas são reencontradas por este texto (``_old_retention_settlement``). Até 22/12/2026 o valor
        era gravado com ponto ("R$ 5.00"); as retenções daquela época continuam estornáveis porque a
        busca aceita os dois. Grava-se sempre o primeiro.
        """
        amount = Decimal(str(row.computed_amount)).quantize(Decimal("0.01"))
        prefix = f"{RETENTION_REASON_PREFIX} ({row.policy_name or 'Política'}) — "
        return prefix + format_currency(amount), f"{prefix}R$ {amount:.2f}"

    def _assessment_audit(self, s: Session, assessment_id: str) -> list[tuple[datetime, dict]]:
        """Registros de auditoria da contribuição, do mais antigo ao mais novo."""
        out = []
        for log in self.audit_repo.list_for_entity("ContributionAssessment", assessment_id, session=s):
            try:
                d = json.loads(log.details_json or "{}")
            except ValueError:
                continue
            if isinstance(d, dict):
                out.append((log.timestamp, d))
        return out

    def _last_retention(self, s: Session, row: ContributionAssessmentModel) -> tuple[datetime | None, dict]:
        """Momento e detalhes da retenção mais recente, gravados na mesma transação da baixa."""
        return next(
            (
                entry for entry in reversed(self._assessment_audit(s, row.id))
                if entry[1].get("status") == ContributionAssessmentStatus.RETAINED.value
            ),
            (None, {}),
        )

    def _active_retention_settlement(
        self, s: Session, row: ContributionAssessmentModel, *, payable_side: bool
    ) -> FinancialTitleSettlementModel | None:
        """Baixa por compensação ainda não estornada que a retenção vigente desta contribuição gerou.

        Lado do acerto: o id da baixa gravado na auditoria da retenção (D05, 22/12/2026: a procura pelo
        texto do motivo desfazia a retenção de outra contribuição de mesmo valor). Lado da contribuição:
        a baixa do título a receber dela, que não é dividido com nenhuma outra.
        """
        if payable_side:
            when, details = self._last_retention(s, row)
            settlement_id = details.get("payable_settlement_id")
            if settlement_id:
                found = s.get(FinancialTitleSettlementModel, settlement_id)
            else:
                found = self._old_retention_settlement(s, row, when, details.get("payable_title_id"))
            candidates = [] if found is None else [found]
        else:
            candidates = self._retention_candidates(s, row, row.title_id)
        reversed_ids = set(s.execute(
            select(FinancialTitleSettlementModel.reversed_settlement_id).where(
                FinancialTitleSettlementModel.title_id.in_({st.title_id for st in candidates}),
                FinancialTitleSettlementModel.is_reversal.is_(True),
            )
        ).scalars().all())
        return next((st for st in candidates if st.id not in reversed_ids), None)

    def _retention_candidates(
        self, s: Session, row: ContributionAssessmentModel, title_id: str | None
    ) -> list[FinancialTitleSettlementModel]:
        """Baixas do título com o motivo desta retenção, da mais nova para a mais antiga."""
        return list(s.execute(
            select(FinancialTitleSettlementModel).where(
                FinancialTitleSettlementModel.title_id == title_id,
                FinancialTitleSettlementModel.is_reversal.is_(False),
                FinancialTitleSettlementModel.financial_transaction_id.is_(None),
                # O texto da baixa já traz a política e o valor retido (ver retain_in_settlement).
                FinancialTitleSettlementModel.reason.in_(self._retention_reasons(row)),
            ).order_by(FinancialTitleSettlementModel.created_at.desc())
        ).scalars())

    def _old_retention_settlement(
        self, s: Session, row: ContributionAssessmentModel, when: datetime | None, title_id: str | None
    ) -> FinancialTitleSettlementModel | None:
        """Baixa de uma retenção anterior a 22/12/2026, cuja auditoria não guardava o id da baixa.

        A baixa e a auditoria eram gravadas na mesma transação, a baixa primeiro. Entre várias de mesmo
        valor, a certa é a última gravada até o momento da auditoria. Sem uma resposta única, recusa.
        """
        candidates = self._retention_candidates(s, row, title_id)
        if len(candidates) <= 1:
            return candidates[0] if candidates else None
        before = [st for st in candidates if when is not None and st.created_at <= when]
        if (
            not before
            or when - before[0].created_at > OLD_RETENTION_MAX_GAP
            or (len(before) > 1 and before[1].created_at == before[0].created_at)
        ):
            raise ValidationError(
                "Este acerto tem mais de uma retenção de mesmo valor, feita em versão anterior, e não dá para "
                "saber com certeza qual é a desta contribuição. Nada foi alterado. Confira as baixas do acerto "
                "com o responsável financeiro."
            )
        return before[0]

    def reverse_retention(
        self,
        *,
        command_id: str,
        assessment_id: str,
        reason: str,
        reversal_date: date,
    ) -> ContributionAssessmentDTO:
        """Estorna a retenção da contribuição no acerto (A05, Inc 141; decisão de 11/12/2026).

        Desfaz as duas pontas da retenção na mesma transação: estorna a baixa por compensação do
        acerto a pagar (o repasse ao cooperado volta a crescer pelo valor retido) e, se a contribuição
        tinha título a receber, estorna também a baixa dele. A contribuição volta ao estado anterior:
        "Reconhecida" se já tinha sido reconhecida, senão "Calculada". Como a retenção, o estorno não
        movimenta o caixa. Exige motivo e é idempotente por ``command_id``.
        """
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        cmd_id = (command_id or "").strip()
        clean_reason = (reason or "").strip()
        if not cmd_id:
            raise ValidationError("O identificador do comando de estorno da retenção é obrigatório.")
        if not clean_reason:
            raise ValidationError("Informe o motivo do estorno da retenção.")
        if type(reversal_date) is not date:
            raise ValidationError("Informe uma data válida para o estorno.")
        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        payable_cmd = _retention_command_id(cmd_id, "reversal-payable")
        receivable_cmd = _retention_command_id(cmd_id, "reversal-receivable")

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                # C-04 (Inc 179): apuração particular escondida responde como inexistente; antes a
                # recusa por modalidade revelava que ela existia.
                row = s.execute(
                    _hide_private_assessments(
                        select(ContributionAssessmentModel).where(
                            ContributionAssessmentModel.id == assessment_id,
                            ContributionAssessmentModel.deleted_at.is_(None),
                        )
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise EntityNotFoundError("Apuração de contribuição não encontrada.")

                prior = s.execute(
                    select(FinancialTitleSettlementModel).where(
                        FinancialTitleSettlementModel.command_id == payable_cmd
                    )
                ).scalar_one_or_none()
                if prior is not None:
                    if (prior.reason or "") != clean_reason or row.status == ContributionAssessmentStatus.RETAINED.value:
                        raise ValidationError(
                            "O identificador do comando de estorno da retenção já foi usado com outros dados."
                        )
                    return self._to_assessment_dto(row)

                if row.status != ContributionAssessmentStatus.RETAINED.value:
                    raise ValidationError("Esta contribuição não está retida em um acerto; não há o que estornar.")
                payable_st = self._active_retention_settlement(s, row, payable_side=True)
                if payable_st is None:
                    raise ValidationError(
                        "A baixa da retenção desta contribuição não está mais ativa no acerto. "
                        "Nada foi alterado. Confira as baixas do acerto antes de continuar."
                    )
                receivable_st = self._active_retention_settlement(s, row, payable_side=False)

                self.title_service.reverse_settlement(
                    payable_st.id, command_id=payable_cmd, reason=clean_reason, reversal_date=reversal_date,
                    session=s, allow_retention_compensation=True,
                )
                if receivable_st is not None:
                    self.title_service.reverse_settlement(
                        receivable_st.id, command_id=receivable_cmd, reason=clean_reason,
                        reversal_date=reversal_date, session=s, allow_retention_compensation=True,
                    )

                history = [d for _, d in self._assessment_audit(s, row.id)]
                previous_status = self._last_retention(s, row)[1].get("previous_status")
                was_recognized = (
                    previous_status == ContributionAssessmentStatus.RECOGNIZED.value
                    if previous_status
                    else row.title_id is not None
                    or any(d.get("status") == ContributionAssessmentStatus.RECOGNIZED.value for d in history)
                )
                row.status = (
                    ContributionAssessmentStatus.RECOGNIZED.value
                    if was_recognized
                    else ContributionAssessmentStatus.CALCULATED.value
                )
                row.updated_at = utc_now()
                row.version += 1
                amount = Decimal(str(row.computed_amount)).quantize(Decimal("0.01"))
                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="ContributionAssessment",
                    entity_id=row.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "status": row.status,
                        "modality": row.modality,
                        "retention_reversed": True,
                        "reversed_amount": str(amount),
                        "payable_title_id": payable_st.title_id,
                        "reason": clean_reason,
                        "reversal_date": reversal_date.isoformat(),
                    },
                    session=s,
                )
                result = self._to_assessment_dto(row)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def build_accountability_report(
        self,
        start_date: date,
        end_date: date,
    ):
        """Consolida prestação de contas de contribuições e despesas operacionais do período (CND12)."""
        from coopera.application.dtos import (
            ContributionAccountabilityReportDTO,
            ContributionExpenseCategoryDTO,
            ContributionPolicyBreakdownDTO,
        )
        from coopera.domain.value_objects import TransactionType
        from coopera.infrastructure.database.models import (
            FinancialCategoryModel,
            FinancialTransactionModel,
        )

        SessionContext.require_any_permission(Permission.FINANCE_READ, Permission.REPORT_VIEW)
        if end_date < start_date:
            raise ValidationError("A data final não pode ser anterior à data inicial.")

        with self._create_session() as s:
            active_policies = s.execute(
                select(ContributionPolicyModel).where(
                    ContributionPolicyModel.deleted_at.is_(None),
                    ContributionPolicyModel.is_active.is_(True),
                )
            ).scalars().all()

            # Venda particular sem PRIVATE_MEMBER_READ: uma linha agregada (ver PRIVATE_AGGREGATE_LABEL).
            show_private_detail = SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ)
            assessments = s.execute(
                select(ContributionAssessmentModel).where(
                    ContributionAssessmentModel.deleted_at.is_(None),
                    ContributionAssessmentModel.operation_date >= start_date,
                    ContributionAssessmentModel.operation_date <= end_date,
                )
            ).scalars().all()

            totals_by_status: dict[str, Decimal] = {
                ContributionAssessmentStatus.CALCULATED.value: ZERO,
                ContributionAssessmentStatus.RECOGNIZED.value: ZERO,
                ContributionAssessmentStatus.RETAINED.value: ZERO,
                ContributionAssessmentStatus.PAID.value: ZERO,
                ContributionAssessmentStatus.CANCELLED.value: ZERO,
            }
            received_by_title = self._received_by_title(s, list(assessments))
            grouped: dict[tuple[str, str, Decimal | None, str | None], dict] = {}
            for a in assessments:
                amt = Decimal(str(a.computed_amount)).quantize(Decimal("0.01"))
                base = Decimal(str(a.base_amount)).quantize(Decimal("0.01"))
                received = received_by_title.get(a.id, ZERO)
                if a.status in totals_by_status:
                    totals_by_status[a.status] = (totals_by_status[a.status] + amt - received).quantize(Decimal("0.01"))
                totals_by_status[ContributionAssessmentStatus.PAID.value] += received
                rate = (
                    Decimal(str(a.applied_rate_percent)).quantize(Decimal("0.01"))
                    if a.applied_rate_percent is not None
                    else None
                )
                if a.modality == CommercialModality.PRIVATE_MEMBER.value and not show_private_detail:
                    key = (PRIVATE_AGGREGATE_LABEL, a.modality, None, None)
                else:
                    key = (a.policy_name or "Sem política configurada", a.modality, rate, a.reference_document)
                bucket = grouped.setdefault(
                    key,
                    {
                        "count": 0,
                        "base": ZERO,
                        "computed": ZERO,
                        "collected": ZERO,
                        "pending": ZERO,
                    },
                )
                if a.status != ContributionAssessmentStatus.CANCELLED.value:  # R8: a base cancelada também não conta
                    bucket["count"] += 1
                    bucket["base"] = (bucket["base"] + base).quantize(Decimal("0.01"))
                    bucket["computed"] = (bucket["computed"] + amt).quantize(Decimal("0.01"))
                if a.status in {
                    ContributionAssessmentStatus.RETAINED.value,
                    ContributionAssessmentStatus.PAID.value,
                }:
                    bucket["collected"] = (bucket["collected"] + amt).quantize(Decimal("0.01"))
                elif a.status in {
                    ContributionAssessmentStatus.CALCULATED.value,
                    ContributionAssessmentStatus.RECOGNIZED.value,
                }:
                    bucket["pending"] = (bucket["pending"] + amt - received).quantize(Decimal("0.01"))
                    bucket["collected"] = (bucket["collected"] + received).quantize(Decimal("0.01"))

            by_policy = [
                ContributionPolicyBreakdownDTO(
                    policy_name=k[0],
                    modality=k[1],
                    applied_rate_percent=k[2],
                    reference_document=k[3],
                    assessments_count=v["count"],
                    total_base_amount=v["base"],
                    total_computed_amount=v["computed"],
                    total_collected_amount=v["collected"],
                    total_pending_amount=v["pending"],
                )
                for k, v in sorted(grouped.items(), key=lambda item: (item[0][0], item[0][1]))
                if v["count"]
            ]

            cat_map = {
                c.id: c.name
                for c in s.execute(select(FinancialCategoryModel)).scalars().all()
            }
            exp_rows = s.execute(
                select(FinancialTransactionModel).where(
                    FinancialTransactionModel.deleted_at.is_(None),
                    FinancialTransactionModel.transaction_type == TransactionType.SAIDA.value,
                    FinancialTransactionModel.transaction_date >= start_date,
                    FinancialTransactionModel.transaction_date <= end_date,
                )
            ).scalars().all()
            refund_ids = reversal_transaction_ids(s)
            undone = s.execute(
                select(FinancialTransactionModel.id, FinancialTransactionModel.amount).where(
                    FinancialTransactionModel.deleted_at.is_(None),
                    FinancialTransactionModel.transaction_type == TransactionType.ENTRADA.value,
                    FinancialTransactionModel.transaction_date >= start_date,
                    FinancialTransactionModel.transaction_date <= end_date,
                )
            )
            refunded = sum((Decimal(str(amount)) for tx_id, amount in undone if tx_id in refund_ids), ZERO)
            exp_grouped: dict[str, list[Decimal]] = {}
            for tx in exp_rows:
                if tx.id in refund_ids:  # devolver um recebimento não é despesa
                    continue
                cname = cat_map.get(tx.category_id, "Outras despesas")
                exp_grouped.setdefault(cname, []).append(
                    Decimal(str(tx.amount)).quantize(Decimal("0.01"))
                )
            expenses_by_cat = [
                ContributionExpenseCategoryDTO(
                    category_name=cname,
                    transactions_count=len(vals),
                    total_amount=sum(vals, ZERO).quantize(Decimal("0.01")),
                )
                for cname, vals in sorted(
                    exp_grouped.items(), key=lambda kv: sum(kv[1], ZERO), reverse=True
                )
            ]
            total_expenses = sum((e.total_amount for e in expenses_by_cat), ZERO).quantize(Decimal("0.01"))

            if not active_policies:
                policy_note = (
                    "Nenhuma política de contribuição ativa configurada. A cooperativa escolhe o "
                    "percentual livremente; não há taxa obrigatória."
                )
            elif all(Decimal(str(p.rate_percent)) == ZERO for p in active_policies):
                policy_note = (
                    f"{format_count(len(active_policies))} "
                    f"{plural(len(active_policies), 'política ativa', 'políticas ativas')} "
                    "com isenção deliberada (0,00%)."
                )
            else:
                policy_note = (
                    f"{format_count(len(active_policies))} "
                    f"{plural(len(active_policies), 'política ativa configurada', 'políticas ativas configuradas')} "
                    "livremente pela cooperativa."
                )

            t_calc = totals_by_status[ContributionAssessmentStatus.CALCULATED.value]
            t_rec = totals_by_status[ContributionAssessmentStatus.RECOGNIZED.value]
            t_ret = totals_by_status[ContributionAssessmentStatus.RETAINED.value]
            t_paid = totals_by_status[ContributionAssessmentStatus.PAID.value]
            t_canc = totals_by_status[ContributionAssessmentStatus.CANCELLED.value]

            return ContributionAccountabilityReportDTO(
                start_date=start_date,
                end_date=end_date,
                active_policies_count=len(active_policies),
                policy_configuration_note=policy_note,
                total_calculated=t_calc,
                total_recognized=t_rec,
                total_retained=t_ret,
                total_paid=t_paid,
                total_cancelled=t_canc,
                total_collected=(t_ret + t_paid).quantize(Decimal("0.01")),
                total_pending=(t_calc + t_rec).quantize(Decimal("0.01")),
                by_policy=by_policy,
                expenses_by_category=expenses_by_cat,
                total_operational_expenses=total_expenses,
                refunds_note=(
                    f"No período, {format_currency(refunded)} em pagamentos foram estornados e voltaram ao caixa."
                    if refunded
                    else ""
                ),
                transparency_note=(
                    "Nota de transparência: contribuições operacionais têm natureza distinta de "
                    "cota-parte, sobras e receitas comerciais. As despesas listadas representam "
                    "todas as saídas operacionais do período, custeadas pelo conjunto dos recursos "
                    "da cooperativa."
                ),
            )


# ---------------------------------------------------------------------------
# A05 (R2): núcleo da apuração em sessão, usado pela apuração manual e pela automática
# ---------------------------------------------------------------------------

MANUAL_OPERATION_TYPE = "CommercialOperation"


def _retention_command_id(command_id: str, part: str) -> str:
    """Identificador determinístico (UUID v4) da baixa por compensação gerada por uma retenção."""
    digest = sha256(f"nexotiva:contribution-retention:{command_id}:{part}".encode()).digest()[:16]
    return str(UUID(bytes=digest, version=4))


def resolve_policy_in_session(
    s: Session, modality: CommercialModality, operation_date: date
) -> tuple[ContributionPolicyState, ContributionPolicyDTO | None]:
    """Política vigente na data, sem taxa padrão implícita (específica da modalidade vence ALL)."""
    rows = (
        s.execute(
            select(ContributionPolicyModel).where(
                ContributionPolicyModel.deleted_at.is_(None),
                ContributionPolicyModel.is_active.is_(True),
                ContributionPolicyModel.applicable_modality.in_([modality.value, "ALL"]),
                ContributionPolicyModel.effective_from <= operation_date,
            )
        )
        .scalars()
        .all()
    )
    eligible = [r for r in rows if r.effective_to is None or r.effective_to >= operation_date]
    if not eligible:
        return ContributionPolicyState.UNCONFIGURED, None
    eligible.sort(
        key=lambda r: (1 if r.applicable_modality == modality.value else 0, r.effective_from, r.created_at),
        reverse=True,
    )
    dto = ContributionService._to_policy_dto(eligible[0])
    if dto.rate_percent == ZERO:
        return ContributionPolicyState.EXEMPT_ZERO, dto
    return ContributionPolicyState.CONFIGURED_RATE, dto


def compute_contribution(base: Decimal, rate: Decimal | None) -> Decimal:
    """Contribuição = base × percentual / 100, arredondada a 2 casas (meio para cima); sem taxa, 0,00."""
    if rate is None:
        return ZERO
    return (base * rate / HUNDRED).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def assess_in_session(
    s: Session,
    *,
    device_id: str,
    audit_repo: AuditRepository,
    operator_name: str | None,
    operator_id: str | None,
    command_id: str,
    modality: CommercialModality,
    operation_type: str,
    operation_id: str,
    member_id: str | None,
    operation_date: date,
    base_amount: Decimal | None,
    notes: str | None = None,
) -> ContributionAssessmentModel:
    """Grava o retrato imutável da apuração (idempotente por ``command_id``).

    ``base_amount`` None = preço ainda não confirmado: a apuração fica ``PENDING_PRICE`` com a
    política da data já gravada. Sem política, o estado é ``UNCONFIGURED`` (nunca "zero escolhido").
    """
    base = None if base_amount is None else Decimal(base_amount).quantize(Decimal("0.01"))
    prior = s.execute(
        select(ContributionAssessmentModel).where(
            ContributionAssessmentModel.command_id == command_id,
            ContributionAssessmentModel.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if prior is not None:
        prior_pending = prior.status == ContributionAssessmentStatus.PENDING_PRICE.value
        if prior.operation_id != operation_id or (
            base is not None
            and not prior_pending
            and Decimal(str(prior.base_amount)).quantize(Decimal("0.01")) != base
        ):
            raise ValidationError("O identificador da apuração já foi utilizado com outros dados.")
        return prior

    state, policy = resolve_policy_in_session(s, modality, operation_date)
    applied_rate = policy.rate_percent if policy is not None else None
    pending = base is None
    computed = ZERO if pending else compute_contribution(base, applied_rate)
    now = utc_now()
    row = ContributionAssessmentModel(
        id=str(uuid4()),
        created_at=now,
        updated_at=now,
        deleted_at=None,
        version=1,
        device_id=device_id,
        sync_status=SyncStatus.LOCAL_ONLY.value,
        command_id=command_id,
        policy_id=policy.id if policy is not None else None,
        policy_name=policy.name if policy is not None else None,
        policy_state=state.value,
        applied_rate_percent=applied_rate,
        modality=modality.value,
        operation_type=operation_type.strip(),
        operation_id=operation_id.strip(),
        member_id=member_id,
        operation_date=operation_date,
        base_amount=ZERO if pending else base,
        computed_amount=computed,
        status=(
            ContributionAssessmentStatus.PENDING_PRICE.value
            if pending
            else ContributionAssessmentStatus.CALCULATED.value
        ),
        title_id=None,
        reference_document=policy.reference_document if policy is not None else None,
        notes=notes.strip() if notes else None,
    )
    s.add(row)
    s.flush()
    audit_repo.log(
        action=AuditAction.CREATE,
        entity_name="ContributionAssessment",
        entity_id=row.id,
        user=operator_name,
        user_id=operator_id,
        details={
            "policy_state": row.policy_state,
            "applied_rate_percent": str(applied_rate) if applied_rate is not None else None,
            "computed_amount": str(computed),
            "status": row.status,
            "modality": row.modality,
        },
        session=s,
    )
    return row


def copy_assessment_with_base(
    s: Session,
    source: ContributionAssessmentModel,
    base: Decimal,
    *,
    command_id: str,
    notes: str,
    audit_repo: AuditRepository,
    operator_name: str | None,
    operator_id: str | None,
) -> ContributionAssessmentModel:
    """Nova apuração com outra base e a mesma regra gravada na anterior, que fica cancelada."""
    now = utc_now()
    values = {column.key: getattr(source, column.key) for column in ContributionAssessmentModel.__table__.columns}
    values |= {
        "id": str(uuid4()), "created_at": now, "updated_at": now, "version": 1, "command_id": command_id,
        "sync_status": SyncStatus.LOCAL_ONLY.value, "base_amount": base,
        "computed_amount": compute_contribution(base, source.applied_rate_percent),
        "status": ContributionAssessmentStatus.CALCULATED.value, "title_id": None, "notes": notes,
    }
    row = ContributionAssessmentModel(**values)
    s.add(row)
    s.flush()
    audit_repo.log(
        action=AuditAction.CREATE,
        entity_name="ContributionAssessment",
        entity_id=row.id,
        user=operator_name,
        user_id=operator_id,
        details={
            "applied_rate_percent": None if row.applied_rate_percent is None else str(row.applied_rate_percent),
            "computed_amount": str(row.computed_amount),
            "status": row.status,
            "modality": row.modality,
            "sale_delivery_id": row.operation_id,
        },
        session=s,
    )
    return row


def complete_pending_price_in_session(
    s: Session,
    *,
    command_id: str,
    base_amount: Decimal,
    audit_repo: AuditRepository,
    operator_name: str | None,
    operator_id: str | None,
) -> ContributionAssessmentModel | None:
    """Conclui a apuração pendente de preço com a política gravada na criação (não a de hoje)."""
    row = s.execute(
        select(ContributionAssessmentModel).where(
            ContributionAssessmentModel.command_id == command_id,
            ContributionAssessmentModel.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    base = Decimal(base_amount).quantize(Decimal("0.01"))
    if row.status != ContributionAssessmentStatus.PENDING_PRICE.value:
        if Decimal(str(row.base_amount)).quantize(Decimal("0.01")) != base:
            raise ValidationError("A contribuição desta entrega já foi apurada com outro preço.")
        return row
    rate = (
        Decimal(str(row.applied_rate_percent)).quantize(Decimal("0.01"))
        if row.applied_rate_percent is not None
        else None
    )
    row.base_amount = base
    row.computed_amount = compute_contribution(base, rate)
    row.status = ContributionAssessmentStatus.CALCULATED.value
    row.updated_at = utc_now()
    row.version += 1
    audit_repo.log(
        action=AuditAction.UPDATE,
        entity_name="ContributionAssessment",
        entity_id=row.id,
        user=operator_name,
        user_id=operator_id,
        details={
            "status": row.status,
            "modality": row.modality,
            "base_amount": str(base),
            "computed_amount": str(row.computed_amount),
        },
        session=s,
    )
    return row
