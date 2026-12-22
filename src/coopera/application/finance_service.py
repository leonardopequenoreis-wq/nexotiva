# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para finanças (receitas, despesas e fluxo de caixa)."""

import calendar
from datetime import UTC, date, datetime

from coopera.application.dtos import (
    CategoryDTO,
    PeriodSummaryDTO,
    TransactionCreateDTO,
    TransactionDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.title_service import mask_private_cash, private_cash_labels
from coopera.domain.entities import FinancialCategory, FinancialTransaction
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.value_objects import AuditAction, Permission, TransactionType
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.utils.validators import parse_decimal


class FinanceService:
    """Casos de uso para gestão financeira da cooperativa."""

    def __init__(
        self,
        finance_repo: FinanceRepository | None = None,
        member_repo: MemberRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ):
        self.finance_repo = finance_repo or FinanceRepository()
        self.member_repo = member_repo or MemberRepository(session=self.finance_repo.session)
        self.audit_repo = audit_repo or AuditRepository(session=self.finance_repo.session)

    def _to_dto(
        self,
        entity: FinancialTransaction,
        *,
        cat_name: str | None = None,
        mem_name: str | None = None,
        mem_code: str | None = None,
        mem_cpf: str | None = None,
        mem_community: str | None = None,
        resolve_lookups: bool = True,
    ) -> TransactionDTO:
        if resolve_lookups:
            if cat_name is None and entity.category_id:
                cat = self.finance_repo.get_category_by_id(entity.category_id)
                if cat:
                    cat_name = cat.name

            if mem_name is None and entity.member_id:
                mem = self.member_repo.get_by_id(entity.member_id)
                if mem:
                    mem_name = mem.name
                    mem_code = mem.internal_code
                    mem_cpf = mem.cpf
                    mem_community = mem.community

        return TransactionDTO(
            id=entity.id,
            transaction_date=entity.transaction_date,
            description=entity.description,
            amount=entity.amount,
            transaction_type=entity.transaction_type,
            category_id=entity.category_id,
            category_name=cat_name,
            member_id=entity.member_id,
            member_name=mem_name,
            member_internal_code=mem_code,
            member_cpf=mem_cpf,
            member_community=mem_community,
            payment_method=entity.payment_method,
            notes=entity.notes,
            responsible_user=entity.responsible_user,
        )

    def _to_dtos_batch(self, txs: list[FinancialTransaction]) -> list[TransactionDTO]:
        if not txs:
            return []
        cats_by_id = {c.id: c.name for c in self.finance_repo.list_categories()}
        members_by_id = (
            {m.id: m for m in self.member_repo.list_all(include_inactive=True)}
            if any(t.member_id for t in txs)
            else {}
        )
        dtos: list[TransactionDTO] = []
        for t in txs:
            mem = members_by_id.get(t.member_id) if t.member_id else None
            dtos.append(
                self._to_dto(
                    t,
                    cat_name=cats_by_id.get(t.category_id) if t.category_id else None,
                    mem_name=mem.name if mem else None,
                    mem_code=mem.internal_code if mem else None,
                    mem_cpf=mem.cpf if mem else None,
                    mem_community=mem.community if mem else None,
                    resolve_lookups=False,
                )
            )
        return dtos

    def record_transaction(
        self, dto: TransactionCreateDTO, user: str = "administrador"
    ) -> TransactionDTO:
        """Registra uma nova receita (entrada) ou despesa (saída)."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        operator_name = SessionContext.get_current_username() if SessionContext.is_authenticated() else user
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        dec_amount = parse_decimal(dto.amount)

        # Se houver cooperado vinculado, verifica existência e situação ativa
        if dto.member_id:
            member = self.member_repo.get_by_id(dto.member_id)
            if not member:
                raise EntityNotFoundError(f"Cooperado com ID {dto.member_id} não encontrado.")
            if not member.is_active:
                raise ValidationError(
                    f"O cooperado '{member.name}' está inativo e não pode ser vinculado a novos lançamentos financeiros."
                )

        transaction = FinancialTransaction(
            transaction_date=dto.transaction_date,
            description=dto.description.strip(),
            amount=dec_amount,
            transaction_type=dto.transaction_type,
            category_id=dto.category_id,
            member_id=dto.member_id,
            payment_method=dto.payment_method,
            cost_center=dto.cost_center,
            notes=dto.notes.strip() if dto.notes else None,
            responsible_user=operator_name,
        )
        transaction.validate()
        check_money_date(dto.transaction_date, date.today(), what="do lançamento")  # R5-06

        session = self.finance_repo.session
        try:
            saved = self.finance_repo.add_transaction(transaction, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="FinancialTransaction",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "type": saved.transaction_type.value,
                    "amount": str(saved.amount),
                    "description": saved.description,
                },
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        return self._to_dto(saved)

    def update_transaction_member(
        self,
        tx_id: str,
        member_id: str | None,
        user: str = "administrador",
    ) -> TransactionDTO:
        """Vincula ou desvincula um cooperado em um lançamento financeiro existente."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        operator_name = SessionContext.get_current_username() if SessionContext.is_authenticated() else user
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        tx = self.finance_repo.get_transaction_by_id(tx_id)
        if not tx:
            raise EntityNotFoundError(f"Lançamento financeiro com ID {tx_id} não encontrado.")
        if tx.id in private_cash_labels(self.finance_repo.session):
            # C-03 (Inc 180): o cooperado deste lançamento é reservado para este perfil.
            raise ValidationError(
                "O detalhe deste lançamento é reservado. Só quem pode ver as vendas particulares "
                "altera o cooperado vinculado a ele."
            )

        normalized_member_id = (member_id or "").strip() or None
        if normalized_member_id is not None:
            member = self.member_repo.get_by_id(normalized_member_id)
            if not member:
                raise EntityNotFoundError(f"Cooperado com ID {normalized_member_id} não encontrado.")
            if not member.is_active:
                raise ValidationError(
                    f"O cooperado '{member.name}' está inativo e não pode ser vinculado a lançamentos financeiros."
                )

        previous_member_id = tx.member_id
        tx.member_id = normalized_member_id
        tx.updated_at = datetime.now(UTC)

        session = self.finance_repo.session
        try:
            saved = self.finance_repo.update_transaction(tx, commit=False)
            self.audit_repo.log(
                action=AuditAction.UPDATE,
                entity_name="FinancialTransaction",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={
                    "previous_member_id": previous_member_id,
                    "new_member_id": saved.member_id,
                    "description": saved.description,
                },
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        return self._to_dto(saved)

    def list_transactions(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        tx_type: TransactionType | None = None,
        category_id: str | None = None,
    ) -> list[TransactionDTO]:
        """Lista transações conforme filtros."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        txs = self.finance_repo.list_transactions(
            start_date=start_date,
            end_date=end_date,
            tx_type=tx_type,
            category_id=category_id,
        )
        return self._to_dtos_batch(mask_private_cash(self.finance_repo.session, txs))

    def list_recent_transactions(self, limit: int = 5) -> list[TransactionDTO]:
        """Lista apenas as transações mais recentes via LIMIT no SQL."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        txs = self.finance_repo.get_recent_transactions(limit=limit)
        return self._to_dtos_batch(mask_private_cash(self.finance_repo.session, txs))

    def get_period_summary(self, start_date: date, end_date: date) -> PeriodSummaryDTO:
        """Calcula receitas, despesas e saldo líquido consolidado no período."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        income, expenses, balance = self.finance_repo.get_period_totals(start_date, end_date)
        return PeriodSummaryDTO(
            start_date=start_date,
            end_date=end_date,
            total_income=income,
            total_expenses=expenses,
            net_balance=balance,
        )

    def get_monthly_summary(self, year: int, month: int) -> PeriodSummaryDTO:
        """Resumo financeiro de um mês civil específico."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        _, last_day = calendar.monthrange(year, month)
        start_date = date(year, month, 1)
        end_date = date(year, month, last_day)
        return self.get_period_summary(start_date, end_date)

    def ensure_default_categories(self) -> int:
        """Cria as categorias padrão antes de um lançamento, se a base não tiver nenhuma (R5-05).

        Escrita explícita: exige ``FINANCE_WRITE`` e grava a trilha. A consulta
        (``list_categories``) não cria nada, então o perfil Consulta não escreve ao abrir o caixa.
        """
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        session = self.finance_repo.session
        try:
            created = self.finance_repo.ensure_default_categories(
                session=session,
                user=SessionContext.get_current_username(),
                user_id=SessionContext.get_current_user_id(),
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        return created

    def list_categories(
        self, category_type: TransactionType | None = None
    ) -> list[CategoryDTO]:
        """Lista categorias disponíveis."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        cats = self.finance_repo.list_categories(category_type=category_type)
        return [
            CategoryDTO(
                id=c.id,
                name=c.name,
                category_type=c.category_type,
                is_active=c.is_active,
            )
            for c in cats
        ]

    def create_category(
        self, name: str, category_type: TransactionType, user: str = "administrador"
    ) -> CategoryDTO:
        """Cria uma nova categoria de lançamento."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        operator_name = SessionContext.get_current_username() if SessionContext.is_authenticated() else user
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        category = FinancialCategory(
            name=name.strip(),
            category_type=category_type,
        )
        category.validate()
        session = self.finance_repo.session
        try:
            saved = self.finance_repo.add_category(category, commit=False)
            self.audit_repo.log(
                action=AuditAction.CREATE,
                entity_name="FinancialCategory",
                entity_id=saved.id,
                user=operator_name,
                user_id=operator_id,
                details={"name": saved.name, "type": saved.category_type.value},
                session=session,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        return CategoryDTO(
            id=saved.id,
            name=saved.name,
            category_type=saved.category_type,
            is_active=saved.is_active,
        )
