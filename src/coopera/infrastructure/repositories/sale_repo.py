# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Repositório de persistência para vendas e itens de venda da cooperativa."""

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session, object_session

from coopera.domain.entities import (
    Sale,
    SaleItem,
    ensure_utc,
    sale_calendar_date,
    sale_storage_datetime,
)
from coopera.domain.value_objects import (
    PaymentMethod,
    PaymentStatus,
    SaleStatus,
    SyncConflictStatus,
    SyncOperation,
    SyncStatus,
)
from coopera.infrastructure.database.models import (
    FinancialTransactionModel,
    SaleItemModel,
    SaleModel,
    SalePaymentModel,
    SalePaymentReversalModel,
    SalePaymentReviewModel,
    SyncConflictModel,
    SyncDatasetMetadataModel,
)
from coopera.infrastructure.repositories.base_repo import BaseRepository

SALE_PAYMENT_ATTESTED = "ATTESTED"


def duplicate_reversal_compensation_id(reversal_id: str) -> str:
    """Identificador da entrada que compensa um estorno duplicado (decisão D3, 21/12/2026).

    Derivado do estorno, no formato UUID v4 canônico que a sincronização exige: duas estações que
    compensem o mesmo estorno geram o mesmo lançamento, e a troca de pacotes acusa o encontro em vez
    de somar duas compensações. Também é por ele que se sabe se um estorno já foi compensado, sem
    coluna nova.
    """
    digest = hashlib.sha256(f"nexotiva:compensacao-estorno-duplicado:{reversal_id}".encode()).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


@dataclass
class LedgerPayment:
    """Baixa do livro com a situação de estorno (leitura; o registro em si é imutável)."""

    id: str
    sale_id: str
    amount: Decimal
    payment_date: date
    payment_method: str
    kind: str
    recorded_by: str
    device_id: str | None
    financial_transaction_id: str | None
    notes: str | None
    reversal_count: int
    reversals: list = field(default_factory=list)

    @property
    def reversed(self) -> bool:
        return self.reversal_count > 0

    @classmethod
    def from_row(cls, model: SalePaymentModel, reversal_count: int) -> "LedgerPayment":
        return cls(
            id=model.id,
            sale_id=model.sale_id,
            amount=model.amount,
            payment_date=model.payment_date,
            payment_method=model.payment_method,
            kind=model.kind,
            recorded_by=model.recorded_by,
            device_id=model.device_id,
            financial_transaction_id=model.financial_transaction_id,
            notes=model.notes,
            reversal_count=int(reversal_count or 0),
        )


class SaleRepository(BaseRepository):
    """Repositório para registro e consulta de vendas e seus itens."""

    # ------------------------------------------------------------------
    # Conversões modelo ↔ domínio
    # ------------------------------------------------------------------

    def _to_domain(self, model: SaleModel, ledger: dict | None = None) -> Sale:
        return Sale(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            buyer_id=model.buyer_id,
            sale_date=sale_calendar_date(model.sale_date),
            status=SaleStatus(model.status) if model.status in SaleStatus._value2member_map_ else SaleStatus.DRAFT,
            payment_status=PaymentStatus(model.payment_status) if model.payment_status in PaymentStatus._value2member_map_ else PaymentStatus.PENDING,
            total_amount=Decimal(str(model.total_amount)),
            paid_amount=model.paid_amount,
            installment_count=model.installment_count,
            last_payment_id=model.last_payment_id,
            notes=model.notes,
            # Campos sem coluna em SaleModel – preenchidos com padrão seguro
            sale_number="",
            payment_method=PaymentMethod.TRANSFERENCIA,
            items=[],
            document_references=None,
            **(ledger if ledger is not None else self._ledger_totals(model)),
        )

    @staticmethod
    def _payment_rows_stmt():
        """Baixas com a quantidade de estornos de cada uma (subconsulta correlacionada)."""
        reversals = (
            select(func.count(SalePaymentReversalModel.id))
            .where(
                SalePaymentReversalModel.payment_id == SalePaymentModel.id,
                SalePaymentReversalModel.deleted_at.is_(None),
            )
            .correlate(SalePaymentModel)
            .scalar_subquery()
        )
        return select(SalePaymentModel, reversals.label("reversal_count")).where(
            SalePaymentModel.deleted_at.is_(None)
        )

    @staticmethod
    def duplicate_pairs(payments) -> set[frozenset[str]]:
        """Pares de baixas em possível duplicidade (Inc 209, decisão D3).

        Regra: duas baixas não estornadas da mesma venda, com o mesmo valor e a mesma data, vindas
        de estações diferentes. ``payments``: itens com ``id``, ``amount``, ``payment_date``,
        ``device_id`` e ``reversed``. Pares já conferidos são retirados por quem chama.

        DECISÃO PENDENTE: depois de uma adesão, a estação nova recebe todas as baixas com o
        ``device_id`` da principal (o retrato não leva esse campo), e duas baixas iguais de estações
        diferentes deixam de ser apontadas lá. Guardar uma origem imutável exige nova coluna e
        migração (revisão do PR #14). Decisão D6 (21/12/2026): fazer junto com a próxima revisão do
        esquema, antes de liberar a segunda estação.
        """
        groups: dict[tuple, list] = {}
        for p in payments:
            if not p.reversed:
                groups.setdefault((p.amount, p.payment_date), []).append(p)
        pairs: set[frozenset[str]] = set()
        for group in groups.values():
            for i, first in enumerate(group):
                for second in group[i + 1:]:
                    if first.device_id != second.device_id:
                        pairs.add(frozenset((first.id, second.id)))
        return pairs

    @staticmethod
    def _reviewed_pairs(sess: Session, sale_ids) -> dict[str, set[frozenset[str]]]:
        reviewed: dict[str, set[frozenset[str]]] = {}
        ids = list(sale_ids)
        for start in range(0, len(ids), 500):
            rows = sess.execute(
                select(
                    SalePaymentReviewModel.sale_id,
                    SalePaymentReviewModel.first_payment_id,
                    SalePaymentReviewModel.second_payment_id,
                ).where(
                    SalePaymentReviewModel.sale_id.in_(ids[start:start + 500]),
                    SalePaymentReviewModel.deleted_at.is_(None),
                )
            ).all()
            for sale_id, first, second in rows:
                reviewed.setdefault(sale_id, set()).add(frozenset((first, second)))
        return reviewed

    @classmethod
    def _ledger_by_sale(cls, sess: Session, sale_ids: list[str]) -> dict[str, dict]:
        """Totais e alertas do livro por venda, em uma consulta (mais uma só se houver suspeita).

        Fórmula (Inc 209): recebido do livro = soma das baixas sem estorno, em Decimal fora do
        SQLite. Alertas: possível duplicidade ainda não conferida e baixa estornada mais de uma vez.
        """
        totals: dict[str, dict] = {
            sale_id: {
                "ledger_paid": Decimal("0.00"),
                "ledger_count": 0,
                "possible_duplicate": False,
                "duplicate_reversal": False,
                "attested_count": 0,
            }
            for sale_id in sale_ids
        }
        by_sale: dict[str, list[LedgerPayment]] = {}
        multi_reversed: dict[str, str] = {}  # baixa estornada mais de uma vez -> venda
        for start in range(0, len(sale_ids), 500):
            rows = sess.execute(
                cls._payment_rows_stmt().where(SalePaymentModel.sale_id.in_(sale_ids[start:start + 500]))
            ).all()
            for model, reversal_count in rows:
                item = LedgerPayment.from_row(model, reversal_count)
                by_sale.setdefault(model.sale_id, []).append(item)
                entry = totals[model.sale_id]
                if reversal_count > 1:
                    multi_reversed[model.id] = model.sale_id
                if not item.reversed:
                    entry["ledger_paid"] += item.amount
                    entry["ledger_count"] += 1
                    if item.kind == SALE_PAYMENT_ATTESTED:
                        entry["attested_count"] += 1
        if multi_reversed:
            pending = cls._uncompensated_duplicate_reversals(sess, cls._reversals_of(sess, list(multi_reversed)))
            for payment_id in pending:
                totals[multi_reversed[payment_id]]["duplicate_reversal"] = True
        suspects = {sale_id: cls.duplicate_pairs(items) for sale_id, items in by_sale.items()}
        suspects = {sale_id: pairs for sale_id, pairs in suspects.items() if pairs}
        if suspects:
            reviewed = cls._reviewed_pairs(sess, suspects)
            for sale_id, pairs in suspects.items():
                totals[sale_id]["possible_duplicate"] = bool(pairs - reviewed.get(sale_id, set()))
        return totals

    @staticmethod
    def _reversals_of(sess: Session, payment_ids: list[str]) -> dict[str, list]:
        found: dict[str, list] = {}
        for start in range(0, len(payment_ids), 500):
            for rev in sess.scalars(
                select(SalePaymentReversalModel).where(
                    SalePaymentReversalModel.payment_id.in_(payment_ids[start:start + 500]),
                    SalePaymentReversalModel.deleted_at.is_(None),
                )
            ):
                found.setdefault(rev.payment_id, []).append(rev)
        return found

    @staticmethod
    def _uncompensated_duplicate_reversals(sess: Session, reversals_by_payment: dict[str, list]) -> dict[str, list]:
        """Estornos duplicados que tiraram dinheiro do caixa e ainda não foram compensados (D3).

        Regra: de cada baixa, vale o estorno de menor identificador (escolha igual em qualquer
        estação); os demais são duplicados. Só o duplicado com saída de caixa
        (``financial_transaction_id``) pede compensação: sem saída, o caixa não mudou e o recebido já
        conta a baixa como estornada uma vez só. Compensado = existe, sem exclusão, o lançamento de
        identificador ``duplicate_reversal_compensation_id(estorno)``.
        """
        extras = {
            payment_id: [r for r in sorted(revs, key=lambda r: r.id)[1:] if r.financial_transaction_id is not None]
            for payment_id, revs in reversals_by_payment.items()
        }
        wanted = [duplicate_reversal_compensation_id(r.id) for revs in extras.values() for r in revs]
        existing: set[str] = set()
        for start in range(0, len(wanted), 500):
            existing.update(
                sess.scalars(
                    select(FinancialTransactionModel.id).where(
                        FinancialTransactionModel.id.in_(wanted[start:start + 500]),
                        FinancialTransactionModel.deleted_at.is_(None),
                    )
                )
            )
        pending = {
            payment_id: [r for r in revs if duplicate_reversal_compensation_id(r.id) not in existing]
            for payment_id, revs in extras.items()
        }
        return {payment_id: revs for payment_id, revs in pending.items() if revs}

    def pending_duplicate_reversals(self, payment: "LedgerPayment", session: Session | None = None) -> list:
        """Estornos duplicados da baixa (já carregada por ``list_ledger``) que pedem compensação."""
        if len(payment.reversals) < 2:
            return []
        sess = self._get_session(session)
        return self._uncompensated_duplicate_reversals(sess, {payment.id: payment.reversals}).get(payment.id, [])

    def list_ledger(self, sale_id: str, session: Session | None = None) -> list["LedgerPayment"]:
        """Baixas de uma venda, mais antigas primeiro, com os estornos de cada uma."""
        sess = self._get_session(session)
        rows = sess.execute(
            self._payment_rows_stmt()
            .where(SalePaymentModel.sale_id == sale_id)
            .order_by(SalePaymentModel.payment_date, SalePaymentModel.created_at)
        ).all()
        payments = [LedgerPayment.from_row(model, count) for model, count in rows]
        if payments:
            reversals = sess.scalars(
                select(SalePaymentReversalModel)
                .where(
                    SalePaymentReversalModel.sale_id == sale_id,
                    SalePaymentReversalModel.deleted_at.is_(None),
                )
                .order_by(SalePaymentReversalModel.created_at)
            ).all()
            by_payment: dict[str, list] = {}
            for rev in reversals:
                by_payment.setdefault(rev.payment_id, []).append(rev)
            for payment in payments:
                payment.reversals = by_payment.get(payment.id, [])
        return payments

    def reviewed_pairs(self, sale_id: str, session: Session | None = None) -> set[frozenset[str]]:
        return self._reviewed_pairs(self._get_session(session), [sale_id]).get(sale_id, set())

    def get_payment(self, payment_id: str, session: Session | None = None) -> SalePaymentModel | None:
        sess = self._get_session(session)
        payment = sess.get(SalePaymentModel, payment_id)
        return payment if payment is not None and payment.deleted_at is None else None

    def _create_immutable(self, entity_type: str, model, *, session: Session):
        """Grava um registro só de criação (estorno ou conferência) com evento de sincronização."""
        ctx = self.prepare_sync_mutation(
            entity_type=entity_type,
            entity_id=model.id,
            operation=SyncOperation.CREATE,
            session=session,
        )
        now = datetime.now(UTC)
        model.created_at = now
        model.updated_at = now
        model.version = 1
        model.device_id = self._device_id or "desktop-main"
        model.sync_status = SyncStatus.LOCAL_ONLY.value
        session.add(model)
        self.complete_sync_mutation(ctx, new_data=model, session=session)
        session.flush()
        return model

    def add_reversal(self, *, session: Session, **fields) -> SalePaymentReversalModel:
        """Grava o estorno de uma baixa (Inc 209). Não altera a baixa nem a venda."""
        return self._create_immutable("SalePaymentReversal", SalePaymentReversalModel(**fields), session=session)

    def add_review(self, *, session: Session, **fields) -> SalePaymentReviewModel:
        """Grava a conferência "são pagamentos diferentes" de um par de baixas (Inc 209)."""
        return self._create_immutable("SalePaymentReview", SalePaymentReviewModel(**fields), session=session)

    @classmethod
    def _ledger_totals(cls, model: SaleModel) -> dict:
        """Totais do livro de uma venda carregada numa sessão (vazio se a venda está solta)."""
        state = sa_inspect(model, raiseerr=False)
        sess = object_session(model) if state is not None else None
        return cls._ledger_by_sale(sess, [model.id])[model.id] if sess is not None else {}

    def to_domain_list(self, models, session: Session) -> list[Sale]:
        """Converte várias vendas lendo o livro de baixas numa consulta só."""
        return self._to_domain_list(session, models)

    def _to_domain_list(self, sess: Session, models) -> list[Sale]:
        ledger = self._ledger_by_sale(sess, [m.id for m in models])
        return [self._to_domain(m, ledger[m.id]) for m in models]

    def list_cash_evidence(self, sale: Sale, session: Session | None = None) -> list[FinancialTransactionModel]:
        """Entradas de caixa que citam a venda (Inc 210, evidência para atestar o saldo antigo).

        Desde o Inc 96 o lançamento automático do recebimento cita os 8 primeiros caracteres da
        venda nas observações; a última baixa da revisão 021 usa o próprio identificador.
        """
        sess = self._get_session(session)
        conditions = [FinancialTransactionModel.notes.contains(sale.id[:8])]
        if sale.last_payment_id:
            conditions.append(FinancialTransactionModel.id == sale.last_payment_id)
        return list(
            sess.scalars(
                select(FinancialTransactionModel)
                .where(
                    FinancialTransactionModel.deleted_at.is_(None),
                    FinancialTransactionModel.transaction_type == "ENTRADA",
                    or_(*conditions),
                )
                .order_by(FinancialTransactionModel.transaction_date)
            ).all()
        )

    def add_payment(
        self,
        *,
        payment_id: str,
        sale_id: str,
        amount: Decimal,
        payment_date: date,
        payment_method: str,
        financial_transaction_id: str | None,
        recorded_by: str,
        notes: str | None,
        session: Session,
        kind: str = "PAYMENT",
    ) -> SalePaymentModel:
        """Grava uma baixa no livro (Inc 208). Não altera a linha da venda nem a versão dela."""
        ctx = self.prepare_sync_mutation(
            entity_type="SalePayment",
            entity_id=payment_id,
            operation=SyncOperation.CREATE,
            session=session,
        )
        now = datetime.now(UTC)
        model = SalePaymentModel(
            id=payment_id,
            sale_id=sale_id,
            amount=amount,
            payment_date=payment_date,
            payment_method=payment_method,
            kind=kind,
            financial_transaction_id=financial_transaction_id,
            recorded_by=recorded_by,
            notes=notes,
            created_at=now,
            updated_at=now,
            version=1,
            device_id=self._device_id or "desktop-main",
            sync_status=SyncStatus.LOCAL_ONLY.value,
        )
        session.add(model)
        self.complete_sync_mutation(ctx, new_data=model, session=session)
        session.flush()
        return model

    def _item_to_domain(self, model: SaleItemModel) -> SaleItem:
        return SaleItem(
            id=model.id,
            created_at=ensure_utc(model.created_at),
            updated_at=ensure_utc(model.updated_at),
            deleted_at=ensure_utc(model.deleted_at),
            version=model.version,
            device_id=model.device_id,
            sync_status=SyncStatus(model.sync_status) if model.sync_status in SyncStatus._value2member_map_ else SyncStatus.LOCAL_ONLY,
            sale_id=model.sale_id,
            product_id=model.product_id,
            quantity=Decimal(str(model.quantity)),
            unit_price=Decimal(str(model.unit_price)),
            subtotal=Decimal(str(model.subtotal)),
            notes=model.notes,
            unit=model.unit,
        )

    def _to_model(self, entity: Sale) -> SaleModel:
        sale_dt = sale_storage_datetime(entity.sale_date)  # o dia escrito, à meia-noite UTC

        return SaleModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            buyer_id=entity.buyer_id,
            sale_date=sale_dt,
            status=entity.status.value,
            payment_status=entity.payment_status.value,
            total_amount=entity.total_amount,
            paid_amount=entity.paid_amount,
            installment_count=entity.installment_count,
            last_payment_id=entity.last_payment_id,
            notes=entity.notes,
            # Campos sale_number, payment_method, document_references não existem
            # em SaleModel e são ignorados intencionalmente.
        )

    def _item_to_model(self, entity: SaleItem) -> SaleItemModel:
        return SaleItemModel(
            id=entity.id,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            deleted_at=entity.deleted_at,
            version=entity.version,
            device_id=entity.device_id,
            sync_status=entity.sync_status.value,
            sale_id=entity.sale_id,
            product_id=entity.product_id,
            quantity=entity.quantity,
            unit_price=entity.unit_price,
            subtotal=entity.subtotal,
            notes=entity.notes,
            unit=entity.unit,
        )

    # ------------------------------------------------------------------
    # Escrita
    # ------------------------------------------------------------------

    def add(self, sale: Sale, commit: bool = True, session: Session | None = None) -> Sale:
        """Persiste uma nova venda sem itens. Use add_with_items() para vendas completas."""
        sess = self._get_session(session)
        is_external = session is not None
        ctx = self.prepare_sync_mutation(
            entity_type="Sale",
            entity_id=sale.id,
            operation=SyncOperation.CREATE,
            session=sess,
        )
        model = self._to_model(sale)
        sess.add(model)
        self.complete_sync_mutation(ctx, new_data=model, session=sess)
        if commit and not is_external:
            sess.commit()
            sess.refresh(model)
        else:
            sess.flush()
        return self._to_domain(model)

    def add_with_items(
        self,
        sale: Sale,
        items: list[SaleItem],
        commit: bool = True,
        session: Session | None = None,
    ) -> Sale:
        """Persiste a venda e todos os seus itens em uma única transação atômica."""
        sess = self._get_session(session)
        is_external = session is not None
        try:
            ctx_sale = self.prepare_sync_mutation(
                entity_type="Sale",
                entity_id=sale.id,
                operation=SyncOperation.CREATE,
                session=sess,
            )
            sale_model = self._to_model(sale)
            sess.add(sale_model)
            self.complete_sync_mutation(ctx_sale, new_data=sale_model, session=sess)
            sess.flush()  # garante o ID da venda antes de inserir os itens

            for item in items:
                item.sale_id = sale_model.id
                item_model = self._item_to_model(item)
                ctx_item = self.prepare_sync_mutation(
                    entity_type="SaleItem",
                    entity_id=item.id,
                    operation=SyncOperation.CREATE,
                    session=sess,
                )
                sess.add(item_model)
                self.complete_sync_mutation(ctx_item, new_data=item_model, session=sess)

            if commit and not is_external:
                sess.commit()
                sess.refresh(sale_model)
            else:
                sess.flush()
            return self._to_domain(sale_model)
        except Exception:
            if not is_external:
                sess.rollback()
            raise

    def conflicting_sale_ids(self, session: Session | None = None) -> set[str]:
        """Vendas da geração atual com acerto pendente entre estações."""
        stmt = select(SyncConflictModel.entity_id).where(
            SyncConflictModel.sync_generation_id == select(
                SyncDatasetMetadataModel.current_generation_id
            ).where(SyncDatasetMetadataModel.id == 1).scalar_subquery(),
            SyncConflictModel.entity_type == "Sale",
            SyncConflictModel.status == SyncConflictStatus.OPEN.value,
        )
        return set(self._get_session(session).scalars(stmt))

    def update_status(
        self,
        sale_id: str,
        status: SaleStatus,
        payment_status: PaymentStatus,
        commit: bool = True,
        session: Session | None = None,
        *,
        payment: tuple[Decimal, int, str] | None = None,
    ) -> Sale:
        """Atualiza o status operacional e o status de pagamento de uma venda."""
        sess = self._get_session(session)
        is_external = session is not None
        model = sess.get(SaleModel, sale_id)
        if not model:
            raise ValueError(f"Venda {sale_id} não encontrada.")

        ctx = self.prepare_sync_mutation(
            entity_type="Sale",
            entity_id=model.id,
            operation=SyncOperation.UPDATE,
            current_data=model,
            base_version=model.version,
            session=sess,
        )

        model.status = status.value
        model.payment_status = payment_status.value
        if payment is not None:
            model.paid_amount, model.installment_count, model.last_payment_id = payment
        model.version += 1
        model.updated_at = datetime.now(UTC)

        self.complete_sync_mutation(ctx, new_data=model, new_version=model.version, session=sess)
        if commit and not is_external:
            sess.commit()
            sess.refresh(model)
        else:
            sess.flush()
        return self._to_domain(model)

    # ------------------------------------------------------------------
    # Leitura
    # ------------------------------------------------------------------

    def get_by_id(self, sale_id: str, session: Session | None = None) -> Sale | None:
        """Recupera uma venda por ID (sem itens populados)."""
        sess = self._get_session(session)
        stmt = select(SaleModel).execution_options(populate_existing=True).where(
            SaleModel.id == sale_id,
            SaleModel.deleted_at.is_(None),
        )
        model = sess.execute(stmt).scalar_one_or_none()
        return self._to_domain(model) if model else None

    def list_all(
        self, include_cancelled: bool = False, session: Session | None = None, *, since: date | None = None
    ) -> list[Sale]:
        """Lista as vendas (de ``since`` em diante, se informado), excluindo canceladas por padrão."""
        sess = self._get_session(session)
        stmt = select(SaleModel).where(SaleModel.deleted_at.is_(None))
        if since is not None:
            stmt = stmt.where(SaleModel.sale_date >= self._to_start_datetime(since))
        if not include_cancelled:
            stmt = stmt.where(SaleModel.status != SaleStatus.CANCELLED.value)
        stmt = stmt.order_by(SaleModel.sale_date.desc())
        models = sess.execute(stmt).scalars().all()
        return self._to_domain_list(sess, models)

    def list_by_buyer(
        self, buyer_id: str, session: Session | None = None, *, since: date | None = None
    ) -> list[Sale]:
        """Lista as vendas de um comprador específico (de ``since`` em diante, se informado)."""
        sess = self._get_session(session)
        stmt = select(SaleModel).where(SaleModel.buyer_id == buyer_id, SaleModel.deleted_at.is_(None))
        if since is not None:
            stmt = stmt.where(SaleModel.sale_date >= self._to_start_datetime(since))
        stmt = stmt.order_by(SaleModel.sale_date.desc())
        models = sess.execute(stmt).scalars().all()
        return self._to_domain_list(sess, models)

    def list_before(
        self, before: date, buyer_id: str | None = None, session: Session | None = None
    ) -> list[Sale]:
        """Vendas (canceladas inclusive) anteriores a ``before``."""
        sess = self._get_session(session)
        stmt = select(SaleModel).where(
            SaleModel.deleted_at.is_(None), SaleModel.sale_date < self._to_start_datetime(before)
        )
        if buyer_id is not None:
            stmt = stmt.where(SaleModel.buyer_id == buyer_id)
        return self._to_domain_list(sess, sess.scalars(stmt).all())

    @staticmethod
    def _to_start_datetime(value: date | datetime) -> datetime:
        if isinstance(value, datetime):
            return value
        return datetime.combine(value, time.min)

    @staticmethod
    def _to_end_exclusive_datetime(value: date | datetime) -> datetime:
        if isinstance(value, datetime):
            return value + timedelta(microseconds=1)
        return datetime.combine(value + timedelta(days=1), time.min)

    def list_by_date_range(self, start_date: date, end_date: date, session: Session | None = None) -> list[Sale]:
        """Lista vendas dentro de um intervalo de datas (inclusive nas extremidades)."""
        sess = self._get_session(session)
        start_dt = self._to_start_datetime(start_date)
        end_exclusive = self._to_end_exclusive_datetime(end_date)
        stmt = (
            select(SaleModel)
            .where(
                and_(
                    SaleModel.sale_date >= start_dt,
                    SaleModel.sale_date < end_exclusive,
                    SaleModel.deleted_at.is_(None),
                )
            )
            .order_by(SaleModel.sale_date.desc())
        )
        models = sess.execute(stmt).scalars().all()
        return self._to_domain_list(sess, models)

    def list_confirmed_by_date_range(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        session: Session | None = None,
    ) -> list[Sale]:
        """Lista vendas confirmadas filtradas por período no SQL (inclusive nas extremidades)."""
        sess = self._get_session(session)
        stmt = select(SaleModel).where(
            SaleModel.deleted_at.is_(None),
            SaleModel.status == SaleStatus.CONFIRMED.value,
        )
        if start_date is not None:
            stmt = stmt.where(SaleModel.sale_date >= self._to_start_datetime(start_date))
        if end_date is not None:
            stmt = stmt.where(SaleModel.sale_date < self._to_end_exclusive_datetime(end_date))
        stmt = stmt.order_by(SaleModel.sale_date.desc())
        models = sess.execute(stmt).scalars().all()
        return self._to_domain_list(sess, models)

    def get_total_sold_in_period(self, start_date: date, end_date: date, session: Session | None = None) -> Decimal:
        """Retorna o valor total comercializado no período, excluindo vendas canceladas."""
        sess = self._get_session(session)
        start_dt = self._to_start_datetime(start_date)
        end_exclusive = self._to_end_exclusive_datetime(end_date)
        stmt = select(func.sum(SaleModel.total_amount)).where(
            and_(
                SaleModel.sale_date >= start_dt,
                SaleModel.sale_date < end_exclusive,
                SaleModel.status != SaleStatus.CANCELLED.value,
                SaleModel.deleted_at.is_(None),
            )
        )
        result = sess.execute(stmt).scalar_one_or_none()
        return Decimal(str(result)) if result is not None else Decimal("0.00")

    def get_items_by_sale_id(self, sale_id: str, session: Session | None = None) -> list[SaleItem]:
        """Retorna todos os itens de uma venda específica."""
        sess = self._get_session(session)
        stmt = (
            select(SaleItemModel)
            .where(
                SaleItemModel.sale_id == sale_id,
                SaleItemModel.deleted_at.is_(None),
            )
            .order_by(SaleItemModel.created_at.asc())
        )
        models = sess.execute(stmt).scalars().all()
        return [self._item_to_domain(m) for m in models]

    def get_items_by_sale_ids(
        self,
        sale_ids: list[str],
        session: Session | None = None,
    ) -> dict[str, list[SaleItem]]:
        """Carrega itens em lote para um conjunto de vendas (elimina padrão N+1)."""
        if not sale_ids:
            return {}
        sess = self._get_session(session)
        grouped: dict[str, list[SaleItem]] = {sid: [] for sid in sale_ids}
        # SQLite possui limite de parâmetros bind por consulta; fatiar em blocos seguros de 500
        chunk_size = 500
        for idx in range(0, len(sale_ids), chunk_size):
            chunk = sale_ids[idx : idx + chunk_size]
            stmt = (
                select(SaleItemModel)
                .where(
                    SaleItemModel.sale_id.in_(chunk),
                    SaleItemModel.deleted_at.is_(None),
                )
                .order_by(SaleItemModel.created_at.asc())
            )
            for model in sess.execute(stmt).scalars().all():
                grouped.setdefault(model.sale_id, []).append(self._item_to_domain(model))
        return grouped
