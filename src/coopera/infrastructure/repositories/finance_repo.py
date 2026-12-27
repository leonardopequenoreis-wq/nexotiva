# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de lançamentos e categorias financeiras."""

import hashlib
import re
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import func, literal, select, union_all
from sqlalchemy.orm import Session

from coopera.domain.calculations import CashTotals, summarize_cash
from coopera.domain.entities import FinancialCategory, FinancialTransaction, ensure_utc
from coopera.domain.exceptions import SyncHeadMismatchError
from coopera.domain.value_objects import (
    AuditAction,
    PaymentMethod,
    SyncOperation,
    SyncStatus,
    TransactionType,
)
from coopera.infrastructure.database.models import (
    BankStatementEntryModel,
    FinancialCategoryModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    FinancialTransactionModel,
    ProductionCostModel,
    SaleModel,
    SalePaymentModel,
    SalePaymentReversalModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.base_repo import BaseRepository
from coopera.infrastructure.repositories.sale_repo import duplicate_reversal_compensation_id


def settlement_reversal_transaction_id(original_id: str) -> str:
    """Identificador do lançamento que estorna a baixa de um título, derivado do lançamento da baixa.

    A baixa do título fica na estação que a registrou, mas os dois lançamentos viajam. Pelo identificador, a
    outra estação reconhece o estorno sem coluna nova (como em ``duplicate_reversal_compensation_id``).
    """
    digest = hashlib.sha256(f"nexotiva:estorno-de-baixa:{original_id}".encode()).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


def reversal_transaction_ids(session: Session) -> frozenset[str]:
    """Lançamentos do caixa que só desfazem outro: estorno de baixa, de recebimento e a sua compensação.

    O estorno de baixa feito antes de 23/12/2026 tem identificador sorteado: só a estação que o registrou o
    reconhece, pela baixa do título.
    """
    settlement, sale_reversal = FinancialTitleSettlementModel, SalePaymentReversalModel
    rows = session.execute(  # uma consulta só: as telas do caixa chamam isto a cada leitura
        union_all(
            select(literal("caixa"), FinancialTransactionModel.id, FinancialTransactionModel.id),
            select(literal("título"), settlement.id, settlement.financial_transaction_id).where(
                settlement.is_reversal.is_(True),
                settlement.financial_transaction_id.is_not(None),
                settlement.deleted_at.is_(None),
            ),
            select(literal("venda"), sale_reversal.id, sale_reversal.financial_transaction_id).where(
                sale_reversal.financial_transaction_id.is_not(None), sale_reversal.deleted_at.is_(None)
            ),
        )
    )
    everything, found = set(), set()
    for source, row_id, tx_id in rows:
        if source == "caixa":
            everything.add(tx_id)
            continue
        found.add(tx_id)
        if source == "venda":
            found.add(duplicate_reversal_compensation_id(row_id))
    found |= everything & {settlement_reversal_transaction_id(tx_id) for tx_id in everything}
    return frozenset(found)


SETTLEMENT_PREFIX, SETTLEMENT_REVERSAL_PREFIX = "Baixa de título: ", "Estorno de baixa: "
# X-05 (27/12/2026): a baixa de título de venda particular é gravada assim, sem nada do título.
PRIVATE_CASH_SETTLEMENT_LABEL = "Baixa de título (detalhe reservado)"
PRIVATE_CASH_REVERSAL_LABEL = "Estorno de baixa (detalhe reservado)"
TITLE_ENTRY_PREFIXES = (
    SETTLEMENT_PREFIX, SETTLEMENT_REVERSAL_PREFIX, PRIVATE_CASH_SETTLEMENT_LABEL, PRIVATE_CASH_REVERSAL_LABEL
)
_SALE_IN_NOTES = re.compile(r"\bvenda #?[0-9a-f]{8}", re.IGNORECASE)


class FinanceRepository(BaseRepository):
    """Repositório para movimentações financeiras e plano de categorias."""

    def _to_domain_category(self, model: FinancialCategoryModel) -> FinancialCategory:
        return FinancialCategory(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            name=model.name,
            category_type=TransactionType(model.category_type) if model.category_type in TransactionType._value2member_map_ else TransactionType.ENTRADA,
            is_active=model.is_active,
        )

    def _to_model_category(self, entity: FinancialCategory) -> FinancialCategoryModel:
        return FinancialCategoryModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            name=entity.name,
            category_type=entity.category_type.value,
            is_active=entity.is_active,
        )

    def _to_domain_transaction(self, model: FinancialTransactionModel) -> FinancialTransaction:
        return FinancialTransaction(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            transaction_date=model.transaction_date,
            description=model.description,
            amount=Decimal(str(model.amount)),
            transaction_type=TransactionType(model.transaction_type) if model.transaction_type in TransactionType._value2member_map_ else TransactionType.ENTRADA,
            category_id=model.category_id,
            member_id=model.member_id,
            payment_method=PaymentMethod(model.payment_method) if model.payment_method in PaymentMethod._value2member_map_ else PaymentMethod.DINHEIRO,
            cost_center=model.cost_center,
            notes=model.notes,
            responsible_user=model.responsible_user,
        )

    def _to_model_transaction(self, entity: FinancialTransaction) -> FinancialTransactionModel:
        return FinancialTransactionModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            transaction_date=entity.transaction_date,
            description=entity.description,
            amount=entity.amount,
            transaction_type=entity.transaction_type.value,
            category_id=entity.category_id,
            member_id=entity.member_id,
            payment_method=entity.payment_method.value,
            cost_center=entity.cost_center,
            notes=entity.notes,
            responsible_user=entity.responsible_user,
        )

    # --- Categorias ---

    def ensure_default_categories(
        self,
        session: Session | None = None,
        *,
        user: str = "sistema",
        user_id: str | None = None,
    ) -> int:
        """Cria as categorias padrão se a base ainda não tiver nenhuma; devolve quantas criou.

        R5-05 (21/12/2026): só é chamada por escritas explícitas (lançamento, baixa, estorno,
        geração da adesão), nunca por uma consulta, e grava uma linha em ``audit_logs`` com
        ``event = "default_categories"`` na mesma transação.
        """
        sess = self._get_session(session)
        is_external = session is not None
        stmt = select(func.count(FinancialCategoryModel.id))
        count = sess.execute(stmt).scalar_one()
        if count > 0:
            return 0

        defaults = [
            # Entradas
            FinancialCategory(name="Venda de Produtos Florestais/Agroflorestais", category_type=TransactionType.ENTRADA),
            FinancialCategory(name="Taxa de Administração / Mensalidade", category_type=TransactionType.ENTRADA),
            FinancialCategory(name="Captação de Fomento / Doação", category_type=TransactionType.ENTRADA),
            FinancialCategory(name="Prestação de Serviços Comunitários", category_type=TransactionType.ENTRADA),
            FinancialCategory(name="Outras Receitas", category_type=TransactionType.ENTRADA),
            # Saídas
            FinancialCategory(name="Aquisição de Insumos e Sementes", category_type=TransactionType.SAIDA),
            FinancialCategory(name="Transporte, Logística e Frete", category_type=TransactionType.SAIDA),
            FinancialCategory(name="Combustíveis e Lubrificantes", category_type=TransactionType.SAIDA),
            FinancialCategory(name="Manutenção de Equipamentos e Maquinário", category_type=TransactionType.SAIDA),
            FinancialCategory(name="Despesas Administrativas e Cartorárias", category_type=TransactionType.SAIDA),
            FinancialCategory(name="Capacitações e Diárias de Campo", category_type=TransactionType.SAIDA),
            FinancialCategory(name="Outras Despesas Operacionais", category_type=TransactionType.SAIDA),
        ]

        for cat in defaults:
            ctx = self.prepare_sync_mutation(
                entity_type="FinancialCategory",
                entity_id=cat.id,
                operation=SyncOperation.CREATE,
                session=sess,
            )
            model = self._to_model_category(cat)
            sess.add(model)
            self.complete_sync_mutation(ctx, new_data=model, session=sess)
        AuditRepository(session=sess).log(
            action=AuditAction.CREATE,
            entity_name="FinancialCategory",
            entity_id=defaults[0].id,
            user=user,
            user_id=user_id,
            details={
                "event": "default_categories",
                "count": len(defaults),
                "categories": [{"id": cat.id, "name": cat.name} for cat in defaults],
            },
            session=sess,
        )
        if not is_external:
            sess.commit()
        else:
            sess.flush()
        return len(defaults)

    def list_categories(
        self,
        category_type: TransactionType | None = None,
        session: Session | None = None,
    ) -> list[FinancialCategory]:
        """Lista categorias ativas, sem criar nada (R5-05: a criação é uma escrita explícita)."""
        sess = self._get_session(session)
        stmt = select(FinancialCategoryModel).where(
            FinancialCategoryModel.deleted_at.is_(None),
            FinancialCategoryModel.is_active.is_(True),
        )
        if category_type:
            stmt = stmt.where(FinancialCategoryModel.category_type == category_type.value)
        stmt = stmt.order_by(FinancialCategoryModel.name.asc())
        models = sess.execute(stmt).scalars().all()
        return [self._to_domain_category(m) for m in models]

    def add_category(self, category: FinancialCategory, commit: bool = True) -> FinancialCategory:
        """Cria uma nova categoria financeira."""
        ctx = self.prepare_sync_mutation(
            entity_type="FinancialCategory",
            entity_id=category.id,
            operation=SyncOperation.CREATE,
        )
        model = self._to_model_category(category)
        self.session.add(model)
        self.complete_sync_mutation(ctx, new_data=model)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain_category(model)

    def update_category(self, category: FinancialCategory, commit: bool = True) -> FinancialCategory:
        """Atualiza uma categoria financeira existente."""
        model = self.session.get(FinancialCategoryModel, category.id)
        if not model:
            raise ValueError(f"Categoria financeira {category.id} não encontrada.")

        if category.version < model.version:
            raise SyncHeadMismatchError(
                f"Versão da entidade ({category.version}) é inferior à versão atual no banco ({model.version})."
            )

        base_ver = model.version
        new_ver = base_ver + 1

        op = SyncOperation.DELETE if category.deleted_at is not None else SyncOperation.UPDATE
        ctx = self.prepare_sync_mutation(
            entity_type="FinancialCategory",
            entity_id=category.id,
            operation=op,
            current_data=model,
            base_version=base_ver,
        )

        model.name = category.name
        model.category_type = category.category_type.value if hasattr(category.category_type, "value") else str(category.category_type)
        model.is_active = category.is_active
        model.version = new_ver
        category.version = new_ver
        model.updated_at = category.updated_at
        model.deleted_at = category.deleted_at

        self.complete_sync_mutation(ctx, new_data=model, new_version=new_ver)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain_category(model)

    def get_category_by_id(self, category_id: str) -> FinancialCategory | None:
        """Busca categoria por ID."""
        model = self.session.get(FinancialCategoryModel, category_id)
        return self._to_domain_category(model) if model else None

    # --- Transações ---

    def add_transaction(
        self,
        transaction: FinancialTransaction,
        commit: bool = True,
        session: Session | None = None,
    ) -> FinancialTransaction:
        """Salva uma nova transação financeira."""
        sess = self._get_session(session)
        is_external = session is not None
        ctx = self.prepare_sync_mutation(
            entity_type="FinancialTransaction",
            entity_id=transaction.id,
            operation=SyncOperation.CREATE,
            session=sess,
        )
        model = self._to_model_transaction(transaction)
        sess.add(model)
        self.complete_sync_mutation(ctx, new_data=model, session=sess)
        if commit and not is_external:
            sess.commit()
            sess.refresh(model)
        else:
            sess.flush()
        return self._to_domain_transaction(model)

    def update_transaction(self, transaction: FinancialTransaction, commit: bool = True) -> FinancialTransaction:
        """Atualiza uma transação financeira existente."""
        model = self.session.get(FinancialTransactionModel, transaction.id)
        if not model:
            raise ValueError(f"Transação financeira {transaction.id} não encontrada.")

        if transaction.version < model.version:
            raise SyncHeadMismatchError(
                f"Versão da entidade ({transaction.version}) é inferior à versão atual no banco ({model.version})."
            )

        base_ver = model.version
        new_ver = base_ver + 1

        op = SyncOperation.DELETE if transaction.deleted_at is not None else SyncOperation.UPDATE
        ctx = self.prepare_sync_mutation(
            entity_type="FinancialTransaction",
            entity_id=transaction.id,
            operation=op,
            current_data=model,
            base_version=base_ver,
        )
        model.transaction_date = transaction.transaction_date
        model.description = transaction.description
        model.amount = transaction.amount
        model.transaction_type = transaction.transaction_type.value if hasattr(transaction.transaction_type, "value") else str(transaction.transaction_type)
        model.category_id = transaction.category_id
        model.member_id = transaction.member_id
        model.payment_method = transaction.payment_method.value if hasattr(transaction.payment_method, "value") else str(transaction.payment_method)
        model.cost_center = transaction.cost_center
        model.notes = transaction.notes
        model.responsible_user = transaction.responsible_user
        model.version = new_ver
        transaction.version = new_ver
        model.updated_at = transaction.updated_at
        model.deleted_at = transaction.deleted_at

        self.complete_sync_mutation(ctx, new_data=model, new_version=new_ver)
        if commit:
            self.session.commit()
            self.session.refresh(model)
        else:
            self.session.flush()
        return self._to_domain_transaction(model)

    def get_transaction_by_id(self, tx_id: str, *, fresh: bool = False) -> FinancialTransaction | None:
        """Busca transação pelo UUID. ``fresh`` relê do banco, e não da memória."""
        stmt = select(FinancialTransactionModel).where(
            FinancialTransactionModel.id == tx_id,
            FinancialTransactionModel.deleted_at.is_(None),
        )
        model = self.session.execute(stmt, execution_options={"populate_existing": fresh}).scalar_one_or_none()
        return self._to_domain_transaction(model) if model else None

    def origin_of_transaction(self, tx_id: str) -> str | None:
        """Operação que gerou ou já usa o lançamento: SALE, TITLE, BANK, COST, ou None se for avulso."""
        links = (
            ("SALE", SalePaymentModel.financial_transaction_id, SalePaymentModel),
            ("SALE", SalePaymentReversalModel.financial_transaction_id, SalePaymentReversalModel),
            ("SALE", SaleModel.last_payment_id, SaleModel),
            ("TITLE", FinancialTitleSettlementModel.financial_transaction_id, FinancialTitleSettlementModel),
            ("BANK", BankStatementEntryModel.matched_transaction_id, BankStatementEntryModel),
            ("COST", ProductionCostModel.financial_transaction_id, ProductionCostModel),
        )
        for origin, column, model in links:
            found = self.session.execute(
                select(model.id).where(column == tx_id, model.deleted_at.is_(None)).limit(1)
            ).scalar_one_or_none()
            if found is not None:
                return origin
        # Sem ligação direta: compensação de estorno e pagamento de venda anterior ao livro de baixas citam a
        # venda na observação. A baixa de título não viaja: na outra estação, só a descrição conta de onde veio.
        notes, description = self.session.execute(
            select(FinancialTransactionModel.notes, FinancialTransactionModel.description).where(
                FinancialTransactionModel.id == tx_id
            )
        ).one_or_none() or (None, None)
        if _SALE_IN_NOTES.search(notes or ""):
            return "SALE"
        return "TITLE" if (description or "").startswith(TITLE_ENTRY_PREFIXES) else None

    def title_member_of_transaction(self, tx_id: str) -> tuple[bool, str | None]:
        """Se o lançamento nasceu de um título desta estação, e de qual cooperado é o título."""
        row = self.session.execute(
            select(FinancialTitleModel.member_id)
            .join(FinancialTitleSettlementModel, FinancialTitleSettlementModel.title_id == FinancialTitleModel.id)
            .where(
                FinancialTitleSettlementModel.financial_transaction_id == tx_id,
                FinancialTitleSettlementModel.deleted_at.is_(None),
            )
            .limit(1)
        ).first()
        return row is not None, row[0] if row else None

    def list_transactions(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        tx_type: TransactionType | None = None,
        category_id: str | None = None,
    ) -> list[FinancialTransaction]:
        """Lista transações com filtros de data, tipo e categoria."""
        stmt = select(FinancialTransactionModel).where(FinancialTransactionModel.deleted_at.is_(None))

        if start_date:
            stmt = stmt.where(FinancialTransactionModel.transaction_date >= start_date)
        if end_date:
            stmt = stmt.where(FinancialTransactionModel.transaction_date <= end_date)
        if tx_type:
            stmt = stmt.where(FinancialTransactionModel.transaction_type == tx_type.value)
        if category_id:
            stmt = stmt.where(FinancialTransactionModel.category_id == category_id)

        stmt = stmt.order_by(FinancialTransactionModel.transaction_date.desc(), FinancialTransactionModel.created_at.desc())
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain_transaction(m) for m in models]

    def oldest_transaction_date(self) -> date | None:
        """Dia do lançamento mais antigo, ou ``None`` se não há nenhum."""
        return self.session.scalar(
            select(func.min(FinancialTransactionModel.transaction_date)).where(
                FinancialTransactionModel.deleted_at.is_(None)
            )
        )

    def get_recent_transactions(self, limit: int = 10) -> list[FinancialTransaction]:
        """Retorna os lançamentos mais recentes."""
        stmt = (
            select(FinancialTransactionModel)
            .where(FinancialTransactionModel.deleted_at.is_(None))
            .order_by(FinancialTransactionModel.transaction_date.desc(), FinancialTransactionModel.created_at.desc())
            .limit(limit)
        )
        models = self.session.execute(stmt).scalars().all()
        return [self._to_domain_transaction(m) for m in models]

    def cash_moves_until(self, end_date: date) -> list[tuple[date, str, Decimal]]:
        """Data, tipo e valor de cada lançamento até o dia informado. A soma é de quem chama, em ``Decimal``."""
        model = FinancialTransactionModel
        return [tuple(row) for row in self.session.execute(
            select(model.transaction_date, model.transaction_type, model.amount)
            .where(model.deleted_at.is_(None), model.transaction_date <= end_date)
        )]

    def get_period_totals(self, start_date: date, end_date: date) -> CashTotals:
        """Totais do período, com os estornos à parte."""
        return self.summarize(self.list_transactions(start_date=start_date, end_date=end_date))

    def summarize(self, transactions: list[FinancialTransaction]) -> CashTotals:
        """Totais de uma lista de lançamentos: a mesma conta na tela, no PDF e na planilha."""
        refunds = self.reversal_ids()
        return summarize_cash((t.transaction_type, t.amount, t.id in refunds) for t in transactions)

    def reversal_ids(self) -> frozenset[str]:
        """Lançamentos que são estorno (``reversal_transaction_ids``)."""
        return reversal_transaction_ids(self.session)
