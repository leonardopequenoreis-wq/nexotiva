# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de aplicação para finanças (receitas, despesas e fluxo de caixa)."""

import calendar
from datetime import UTC, date, datetime
from decimal import Decimal

from coopera.application.cash_rules import negative_cash_after
from coopera.application.corrections import (
    changed_fields,
    check_description_length,
    required_reason,
    snapshot,
)
from coopera.application.dtos import (
    CategoryDTO,
    NegativeCashDTO,
    PeriodSummaryDTO,
    TransactionCreateDTO,
    TransactionDTO,
)
from coopera.application.member_privacy import one_cpf_check, visible_cpf
from coopera.application.private_cash import private_cash_details, show_private_cash
from coopera.application.session_context import SessionContext
from coopera.application.writing_turn import refuse_if_changed, writing_turn
from coopera.domain.entities import FinancialCategory, FinancialTransaction
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.money_dates import check_money_date
from coopera.domain.value_objects import (
    AuditAction,
    CommercialModality,
    Permission,
    TransactionType,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from coopera.infrastructure.repositories.member_repo import MemberRepository
from coopera.utils.text import clean_text
from coopera.utils.validators import parse_decimal

_CORRECTABLE_LABELS = {
    "transaction_date": "transaction_date",
    "transaction_type": "type",
    "amount": "amount",
    "description": "description",
    "payment_method": "payment_method",
    "notes": "notes",
}
_CORRECTABLE = ("category_id", "member_id", *_CORRECTABLE_LABELS)

_ORIGIN_HELP = {
    "SALE": "Este lançamento veio do pagamento de uma venda. Corrija em Vendas, no botão Baixas.",
    "TITLE": "Este lançamento veio da baixa de um título. Estorne a baixa na aba Títulos, na estação que a registrou.",
    "BANK": "Este lançamento já foi conferido com o banco. Desfaça a conciliação antes, na aba Conciliação.",
    "COST": "Este lançamento está ligado a um custo de produção. Corrija o custo antes.",
}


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
        is_refund: bool | None = None,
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
            member_cpf=visible_cpf(mem_cpf),
            member_community=mem_community,
            payment_method=entity.payment_method,
            notes=entity.notes,
            responsible_user=entity.responsible_user,
            is_refund=entity.id in self.finance_repo.reversal_ids() if is_refund is None else is_refund,
            version=entity.version,
        )

    @one_cpf_check()
    def _to_dtos_batch(self, txs: list[FinancialTransaction]) -> list[TransactionDTO]:
        if not txs:
            return []
        cats_by_id = {c.id: c.name for c in self.finance_repo.list_categories()}
        members_by_id = (
            {m.id: m for m in self.member_repo.list_all(include_inactive=True)}
            if any(t.member_id for t in txs)
            else {}
        )
        refunds = self.finance_repo.reversal_ids()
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
                    is_refund=t.id in refunds,
                )
            )
        return dtos

    def _validated_transaction(
        self, dto: TransactionCreateDTO, operator_name: str, current: FinancialTransaction | None = None
    ) -> FinancialTransaction:
        """Confere os dados do lançamento; ``current`` é o lançamento em correção."""
        # Sem ``exact``: outros serviços lançam aqui valores calculados, arredondados ao centavo de propósito
        # (test_monetary_precision). O que a pessoa digita chega como texto e já é recusado com casas a mais.
        dec_amount = parse_decimal(dto.amount)
        if current is None or dto.description != clean_text(current.description or ""):
            check_description_length(dto.description or "")

        # Se houver cooperado vinculado, verifica existência e situação ativa
        if dto.member_id:
            member = self.member_repo.get_by_id(dto.member_id)
            if not member:
                raise EntityNotFoundError(f"Cooperado com ID {dto.member_id} não encontrado.")
            if not member.is_active and (current is None or current.member_id != member.id):
                raise ValidationError(
                    f"O cooperado '{member.name}' está inativo e não pode ser vinculado a novos lançamentos financeiros."
                )

        # S-22 (24/12/2026): categoria inexistente só era recusada pelo banco, e a de outro tipo entrava. O
        # lançamento antigo, já assim, ainda pode ter o resto corrigido.
        if dto.category_id and (
            current is None
            or (current.category_id, current.transaction_type) != (dto.category_id, dto.transaction_type)
        ):
            category = self.finance_repo.get_category_by_id(dto.category_id)
            if category is None or category.category_type != dto.transaction_type:
                kind = "entrada" if dto.transaction_type == TransactionType.ENTRADA else "saída"
                raise ValidationError(f"Escolha uma categoria de {kind} para este lançamento.")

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
        return transaction

    def negative_cash_after(self, amount: Decimal, paid_on: date) -> NegativeCashDTO | None:
        """Diz se uma saída deixa o caixa negativo. É aviso: a gravação não impede (``cash_rules``)."""
        return negative_cash_after(self.finance_repo.session, amount, paid_on)

    def record_transaction(
        self, dto: TransactionCreateDTO
    ) -> TransactionDTO:
        """Registra uma nova receita (entrada) ou despesa (saída)."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        transaction = self._validated_transaction(dto, operator_name)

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

    def _editable(self, tx_id: str, expected_version: int | None) -> FinancialTransaction:
        """Lançamento avulso, que pode ser corrigido aqui (C7).

        O que nasceu de uma baixa, estorno ou conciliação se corrige na origem: mudar só o caixa
        deixaria os dois lados com valores diferentes.
        """
        tx = self.finance_repo.get_transaction_by_id(tx_id, fresh=True)
        refuse_if_changed(expected_version, tx.version if tx else None)
        if tx is None:
            raise EntityNotFoundError("Lançamento não encontrado. Atualize a tela.")
        origin = self.finance_repo.origin_of_transaction(tx.id)
        if origin is not None:
            raise ValidationError(_ORIGIN_HELP[origin])
        return tx

    def ensure_can_correct(self, tx_id: str, expected_version: int | None = None) -> None:
        """Avisa antes de abrir o formulário quando a correção é feita em outra tela."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        self._editable(tx_id, expected_version)

    def correct_transaction(
        self, tx_id: str, dto: TransactionCreateDTO, *, reason: str, expected_version: int | None = None
    ) -> TransactionDTO:
        """Corrige um lançamento avulso. O motivo e o valor anterior ficam na auditoria."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        why = required_reason(reason, what="da correção")
        with writing_turn(self.finance_repo):
            tx = self._editable(tx_id, expected_version)
            fixed = self._validated_transaction(dto, tx.responsible_user or "", current=tx)
            before = self._audit_snapshot(tx)
            for field in _CORRECTABLE:
                setattr(tx, field, getattr(fixed, field))
            changes = changed_fields(before, self._audit_snapshot(tx))
            if not changes:
                raise ValidationError("Nada foi alterado. Mude algum campo ou cancele.")
            return self._save_correction(
                tx, AuditAction.UPDATE, {"description": tx.description, "reason": why, "changes": changes}
            )

    def annul_transaction(self, tx_id: str, *, reason: str, expected_version: int | None = None) -> None:
        """Tira do caixa um lançamento avulso que não existiu. O registro continua no banco."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        why = required_reason(reason, what="da anulação")
        with writing_turn(self.finance_repo):
            tx = self._editable(tx_id, expected_version)
            details = {"operation": "Anulação", "reason": why, **self._audit_snapshot(tx)}
            tx.deleted_at = datetime.now(UTC)
            self._save_correction(tx, AuditAction.DELETE, details)

    def _audit_snapshot(self, tx: FinancialTransaction) -> dict[str, object]:
        member = self.member_repo.get_by_id(tx.member_id) if tx.member_id else None
        category = self.finance_repo.get_category_by_id(tx.category_id) if tx.category_id else None
        return {
            **snapshot(tx, _CORRECTABLE_LABELS),
            "category": category.name if category else None,
            "member": member.name if member else None,
        }

    def _save_correction(
        self, tx: FinancialTransaction, action: AuditAction, details: dict[str, object]
    ) -> TransactionDTO:
        tx.updated_at = datetime.now(UTC)
        session = self.finance_repo.session
        saved = self.finance_repo.update_transaction(tx, commit=False)
        self.audit_repo.log(
            action=action,
            entity_name="FinancialTransaction",
            entity_id=tx.id,
            user=SessionContext.get_current_username(),
            user_id=SessionContext.get_current_user_id(),
            details=details,
            session=session,
        )
        return self._to_dto(saved)

    def update_transaction_member(
        self,
        tx_id: str,
        member_id: str | None,
        *,
        expected_version: int | None = None,
    ) -> TransactionDTO:
        """Vincula ou desvincula um cooperado em um lançamento financeiro existente."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id() if SessionContext.is_authenticated() else None

        with writing_turn(self.finance_repo) as session:
            tx = self.finance_repo.get_transaction_by_id(tx_id, fresh=True)
            refuse_if_changed(expected_version, tx.version if tx else None)
            if not tx:
                raise EntityNotFoundError(f"Lançamento financeiro com ID {tx_id} não encontrado.")
            normalized_member_id = (member_id or "").strip() or None
            private = tx.id in private_cash_details(session)
            if private:
                if not SessionContext.has_permission(Permission.PRIVATE_MEMBER_READ):
                    # C-03 (Inc 180): o cooperado deste lançamento é reservado para este perfil.
                    raise ValidationError(
                        "O detalhe deste lançamento é reservado. Só quem pode ver as vendas particulares "
                        "altera o cooperado vinculado a ele."
                    )
                if normalized_member_id is not None:  # X-05: o lançamento vai para as outras estações
                    raise ValidationError(
                        "Este lançamento é de uma venda particular. O cooperado fica só no título, nesta estação, e "
                        "não é gravado no caixa, que vai para os outros computadores."
                    )
            if normalized_member_id == tx.member_id:
                return self._to_dto(tx)
            known, title_member_id = self.finance_repo.title_member_of_transaction(tx.id)
            restoring = title_member_id is not None and normalized_member_id == title_member_id
            if not known and self.finance_repo.origin_of_transaction(tx.id) == "TITLE":
                raise ValidationError(
                    "Pela descrição, este lançamento veio da baixa de um título que não está nesta estação. Corrija na "
                    "estação que fez a baixa."
                )
            if title_member_id is not None and not restoring and not private:
                # R22 (23/12/2026): o pagamento passava para outra pessoa, e o título continuava no nome certo.
                raise ValidationError(
                    "Este lançamento veio da baixa de um título, e o cooperado é o do título. Se o título saiu no nome "
                    "errado, estorne a baixa e cancele o título em Financeiro, na aba Títulos."
                )
            if normalized_member_id is not None and not restoring:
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
                    **({"modality": CommercialModality.PRIVATE_MEMBER.value} if private else {}),
                },
                session=session,
            )
        return self._to_dto(saved)

    def oldest_transaction_date(self) -> date | None:
        """Dia do registro mais antigo, para o filtro de anos alcançar todo o histórico."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        return self.finance_repo.oldest_transaction_date()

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
        return self._to_dtos_batch(show_private_cash(self.finance_repo.session, txs))

    def list_recent_transactions(self, limit: int = 5) -> list[TransactionDTO]:
        """Lista apenas as transações mais recentes via LIMIT no SQL."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        txs = self.finance_repo.get_recent_transactions(limit=limit)
        return self._to_dtos_batch(show_private_cash(self.finance_repo.session, txs))

    def get_period_summary(self, start_date: date, end_date: date) -> PeriodSummaryDTO:
        """Receitas, despesas, estornos e saldo líquido do período (fórmula em ``CashTotals``)."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        totals = self.finance_repo.get_period_totals(start_date, end_date)
        return PeriodSummaryDTO(
            start_date=start_date,
            end_date=end_date,
            total_income=totals.income,
            total_expenses=totals.expenses,
            net_balance=totals.balance,
            refunds_in=totals.refunds_in,
            refunds_out=totals.refunds_out,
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
        self, name: str, category_type: TransactionType
    ) -> CategoryDTO:
        """Cria uma nova categoria de lançamento."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)

        operator_name = SessionContext.get_current_username()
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
