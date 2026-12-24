# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Serviço de Conciliação Bancária Idempotente via OFX/CSV (Trilha A — F02).

Importa extratos bancários sem dependências externas (parser puro Python),
previne duplicação em reimportações via hash determinístico (`entry_hash`),
sugere pareamento com lançamentos/baixas locais e exige confirmação auditada.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from coopera.application.dtos import (
    BankReconciliationSuggestionDTO,
    BankStatementEntryDTO,
    BankStatementImportResultDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.title_service import hidden_private_title_ids, private_cash_labels

# R5-07: a interpretação do texto do extrato está no domínio (só biblioteca padrão), para o
# alvo de fuzzing rodar sem o resto da aplicação. Os nomes continuam disponíveis aqui.
from coopera.domain.bank_statement import MAX_STATEMENT_ROWS as MAX_STATEMENT_ROWS
from coopera.domain.bank_statement import ParsedBankRow as ParsedBankRow
from coopera.domain.bank_statement import parse_csv_content as parse_csv_content
from coopera.domain.bank_statement import parse_ofx_content as parse_ofx_content
from coopera.domain.bank_statement import read_csv_statement as read_csv_statement
from coopera.domain.entities import utc_now
from coopera.domain.exceptions import EntityNotFoundError, ValidationError
from coopera.domain.value_objects import (
    AuditAction,
    BankEntryDirection,
    BankReconciliationStatus,
    Permission,
    SyncStatus,
    TitleType,
    TransactionType,
)
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import (
    BankStatementEntryModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    FinancialTransactionModel,
    SalePaymentModel,
    SalePaymentReversalModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.utils.formatting import format_currency, format_date

ZERO = Decimal("0.00")
_REVERSED_MESSAGE = (
    "Este recebimento ou pagamento foi estornado e não pode ser conciliado. Escolha outro lançamento ou, "
    "se o banco também devolveu o dinheiro, use Ignorar e escreva o motivo."
)
_NO_CASH_MESSAGE = (
    "Esta baixa não passou pelo caixa (por exemplo, uma contribuição descontada no acerto), e por isso não pode "
    "explicar dinheiro do banco. Registre no Fluxo de Caixa o que entrou ou saiu da conta e concilie com esse lançamento."
)


# S11 (Inc 157): limites técnicos contra arquivo enorme ou malformado. Um extrato mensal real tem
# poucos KiB; 10 MiB folga muito. A consulta de duplicados vai em fatias porque o SQLite limita o
# número de variáveis por comando.
MAX_STATEMENT_BYTES = 10 * 1024 * 1024
MAX_STATEMENT_CHARS = MAX_STATEMENT_BYTES
_HASH_LOOKUP_SLICE = 500
STATEMENT_TOO_LARGE_MESSAGE = (
    "O arquivo de extrato é grande demais para importar de uma vez (limite de 10 MB). "
    "Exporte no banco um período menor, por exemplo um mês, e importe de novo."
)


def read_statement_file(path: Path | str) -> str:
    """Lê o extrato do disco sem passar de ``MAX_STATEMENT_BYTES``.

    C-16 (Inc 184): medir com ``stat()`` e depois ler tudo deixava o arquivo crescer entre as duas
    chamadas. Aqui a leitura pede no máximo um byte além do limite; se ele vier, o arquivo é grande
    demais. Lê UTF-8 e, se não for, a codificação do Windows, comum nos bancos brasileiros: com os
    acentos trocados por "�", a coluna "Débito" não era reconhecida e a saída sumia. Quebras de linha ``\r\n`` e ``\r`` viradas em ``\n``.
    """
    with open(path, "rb") as handle:
        data = handle.read(MAX_STATEMENT_BYTES + 1)
    if len(data) > MAX_STATEMENT_BYTES:
        raise ValidationError(STATEMENT_TOO_LARGE_MESSAGE)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


class BankReconciliationService:
    """Importação idempotente de extratos e conciliação auditada com o financeiro local."""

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
    def _to_dto(row: BankStatementEntryModel) -> BankStatementEntryDTO:
        return BankStatementEntryDTO(
            id=row.id,
            import_batch_id=row.import_batch_id,
            source_format=row.source_format,
            source_filename=row.source_filename,
            occurred_on=row.occurred_on,
            amount=Decimal(str(row.amount)).quantize(Decimal("0.01")),
            direction=row.direction,
            description=row.description,
            external_fitid=row.external_fitid,
            reconciliation_status=row.reconciliation_status,
            matched_transaction_id=row.matched_transaction_id,
            matched_title_settlement_id=row.matched_title_settlement_id,
            reconciled_at=row.reconciled_at,
            reconciled_by=row.reconciled_by,
            notes=row.notes,
        )

    @staticmethod
    def _compute_entry_hash(
        source_format: str,
        item: ParsedBankRow,
        occurrence_idx: int,
        account: str | None = None,
    ) -> str:
        """Identidade do lançamento. Sem ``account``, é a mesma conta de antes de 24/12/2026 (L-07)."""
        key_part = item.external_fitid.strip() if item.external_fitid else item.description.strip().casefold()
        raw = (
            f"{source_format.upper()}|{item.occurred_on.isoformat()}|"
            f"{item.direction.value}|{item.amount:.2f}|{key_part}|{occurrence_idx}"
            + (f"|{account}" if account else "")
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def csv_income_to_confirm(content: str) -> list[str]:
        """Os lançamentos que entrariam como entrada sem o arquivo dizer o lado (vazio = o arquivo diz)."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        if len(content or "") > MAX_STATEMENT_CHARS:
            raise ValidationError(STATEMENT_TOO_LARGE_MESSAGE)
        return [
            f"{format_date(row.occurred_on)}, {row.description}, {format_currency(row.amount)}"
            for row in read_csv_statement(content).side_unknown
        ]

    def import_statement(
        self,
        content: str,
        *,
        source_format: str,
        source_filename: str = "",
    ) -> BankStatementImportResultDTO:
        """Importa extrato OFX ou CSV de forma estritamente idempotente (ignora duplicados).

        L-07 (24/12/2026): no OFX, a conta faz parte da identidade. O código do lançamento (FITID) só é único
        dentro de uma conta, e o depósito da segunda era descartado como repetido. O que foi importado sem a
        conta, por versão anterior, ainda é reconhecido quando a descrição também é a mesma.
        """
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        if len(content or "") > MAX_STATEMENT_CHARS:
            raise ValidationError(STATEMENT_TOO_LARGE_MESSAGE)
        fmt = (source_format or "").strip().upper()
        balances = 0
        if fmt == "OFX":
            parsed = parse_ofx_content(content)
        elif fmt == "CSV":
            statement = read_csv_statement(content)
            parsed, balances = statement.rows, statement.skipped_balances
        else:
            raise ValidationError("Formato de extrato não suportado. Use OFX ou CSV.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        batch_id = str(uuid4())

        # Contagem determinística de ocorrências idênticas dentro do mesmo arquivo
        seen_counts: dict[tuple[str, ...], int] = {}
        hashed_items: list[tuple[str, str, ParsedBankRow]] = []  # (identidade, identidade sem a conta, lançamento)
        for item in parsed:
            sig = (
                item.occurred_on.isoformat(),
                item.direction.value,
                f"{item.amount:.2f}",
                (item.external_fitid or item.description.strip().casefold()),
            )
            with_account = (*sig, item.account or "")
            occ, occ_here = seen_counts.get(sig, 0), seen_counts.get(with_account, 0)
            seen_counts[sig], seen_counts[with_account] = occ + 1, occ_here + 1
            hashed_items.append((
                self._compute_entry_hash(fmt, item, occ_here, item.account), self._compute_entry_hash(fmt, item, occ), item,
            ))

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                all_hashes = list(dict.fromkeys(h for pair in hashed_items for h in pair[:2]))
                existing: dict[str, str] = {}  # identidade -> descrição gravada
                for start in range(0, len(all_hashes), _HASH_LOOKUP_SLICE):
                    existing.update(
                        (entry_hash, description) for entry_hash, description in s.execute(
                            select(BankStatementEntryModel.entry_hash, BankStatementEntryModel.description).where(
                                BankStatementEntryModel.entry_hash.in_(
                                    all_hashes[start:start + _HASH_LOOKUP_SLICE]
                                )
                            )
                        )
                    )

                imported = 0
                skipped = 0
                unknown_account = 0
                now = utc_now()
                for entry_hash, without_account, item in hashed_items:
                    if entry_hash in existing or existing.get(without_account) == item.description:
                        skipped += 1
                        unknown_account += entry_hash not in existing
                        continue
                    row = BankStatementEntryModel(
                        id=str(uuid4()),
                        created_at=now,
                        updated_at=now,
                        deleted_at=None,
                        version=1,
                        device_id=coordinator.device_id,
                        sync_status=SyncStatus.LOCAL_ONLY.value,
                        import_batch_id=batch_id,
                        entry_hash=entry_hash,
                        source_format=fmt,
                        source_filename=(source_filename or "").strip()[:255] or None,
                        occurred_on=item.occurred_on,
                        amount=item.amount,
                        direction=item.direction.value,
                        description=item.description,
                        external_fitid=item.external_fitid,
                        reconciliation_status=BankReconciliationStatus.UNMATCHED.value,
                    )
                    s.add(row)
                    existing[entry_hash] = item.description
                    imported += 1

                if imported > 0:
                    s.flush()
                    self.audit_repo.log(
                        action=AuditAction.CREATE,
                        entity_name="BankStatementImport",
                        entity_id=batch_id,
                        user=operator_name,
                        user_id=operator_id,
                        details={
                            "source_format": fmt,
                            "source_filename": source_filename,
                            "total_parsed": len(parsed),
                            "imported_count": imported,
                            "skipped_duplicates": skipped,
                        },
                        session=s,
                    )
                s.commit()
                return BankStatementImportResultDTO(
                    batch_id=batch_id,
                    source_format=fmt,
                    total_parsed=len(parsed),
                    imported_count=imported,
                    skipped_duplicates=skipped,
                    skipped_balances=balances,
                    skipped_unknown_account=unknown_account,
                )
            except Exception:
                s.rollback()
                raise

    def list_entries(
        self,
        *,
        status: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[BankStatementEntryDTO]:
        """Lista lançamentos de extrato importados."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            stmt = select(BankStatementEntryModel).where(
                BankStatementEntryModel.deleted_at.is_(None)
            )
            if status:
                stmt = stmt.where(BankStatementEntryModel.reconciliation_status == status)
            if start_date:
                stmt = stmt.where(BankStatementEntryModel.occurred_on >= start_date)
            if end_date:
                stmt = stmt.where(BankStatementEntryModel.occurred_on <= end_date)
            stmt = stmt.order_by(
                BankStatementEntryModel.occurred_on.desc(),
                BankStatementEntryModel.created_at.desc(),
            )
            return [self._to_dto(r) for r in s.execute(stmt).scalars().all()]

    def suggest_matches(
        self,
        entry_id: str,
        *,
        date_tolerance_days: int = 3,
    ) -> list[BankReconciliationSuggestionDTO]:
        """Sugere lançamentos financeiros e baixas de títulos ainda não conciliados."""
        SessionContext.require_permission(Permission.FINANCE_READ)
        with self._create_session() as s:
            entry = s.execute(
                select(BankStatementEntryModel).where(
                    BankStatementEntryModel.id == entry_id,
                    BankStatementEntryModel.deleted_at.is_(None),
                )
            ).scalar_one_or_none()
            if entry is None:
                raise EntityNotFoundError("Lançamento de extrato não encontrado.")

            amt = Decimal(str(entry.amount)).quantize(Decimal("0.01"))
            d_min = entry.occurred_on - timedelta(days=date_tolerance_days)
            d_max = entry.occurred_on + timedelta(days=date_tolerance_days)

            already_matched_txs, already_matched_stts = self._matched_ids(s)
            reversed_txs, reversed_stts = self._reversed_ids(s)

            expected_tx_type = (
                TransactionType.ENTRADA.value
                if entry.direction == BankEntryDirection.CREDIT.value
                else TransactionType.SAIDA.value
            )
            txs = s.execute(
                select(FinancialTransactionModel).where(
                    FinancialTransactionModel.deleted_at.is_(None),
                    FinancialTransactionModel.transaction_type == expected_tx_type,
                    FinancialTransactionModel.amount == amt,
                    FinancialTransactionModel.transaction_date >= d_min,
                    FinancialTransactionModel.transaction_date <= d_max,
                )
            ).scalars().all()

            # C-03/C-04 (Inc 180): o lançamento da baixa particular aparece com a descrição genérica;
            # a baixa em si (que aponta para o título escondido) não é sugerida.
            private_labels = private_cash_labels(s)
            hidden_titles = hidden_private_title_ids(s)
            suggestions: list[BankReconciliationSuggestionDTO] = []
            for tx in txs:
                if tx.id in already_matched_txs or tx.id in reversed_txs:
                    continue
                suggestions.append(
                    BankReconciliationSuggestionDTO(
                        target_kind="TRANSACTION",
                        target_id=tx.id,
                        occurred_on=tx.transaction_date,
                        amount=Decimal(str(tx.amount)).quantize(Decimal("0.01")),
                        description=f"Lançamento: {private_labels.get(tx.id, tx.description)}",
                        days_diff=abs((tx.transaction_date - entry.occurred_on).days),
                    )
                )

            expected_title_type = (
                TitleType.RECEIVABLE.value
                if entry.direction == BankEntryDirection.CREDIT.value
                else TitleType.PAYABLE.value
            )
            stts = s.execute(
                select(FinancialTitleSettlementModel, FinancialTitleModel)
                .join(FinancialTitleModel, FinancialTitleModel.id == FinancialTitleSettlementModel.title_id)
                .where(
                    FinancialTitleSettlementModel.deleted_at.is_(None),
                    FinancialTitleSettlementModel.is_reversal.is_(False),
                    # S-06 (24/12/2026): a retenção no acerto é só contábil; ela não explica dinheiro do banco.
                    FinancialTitleSettlementModel.financial_transaction_id.is_not(None),
                    FinancialTitleModel.title_type == expected_title_type,
                    FinancialTitleSettlementModel.amount == amt,
                    FinancialTitleSettlementModel.settlement_date >= d_min,
                    FinancialTitleSettlementModel.settlement_date <= d_max,
                )
            ).all()
            for stt, title in stts:
                if stt.id in already_matched_stts or stt.id in reversed_stts or title.id in hidden_titles:
                    continue
                suggestions.append(
                    BankReconciliationSuggestionDTO(
                        target_kind="SETTLEMENT",
                        target_id=stt.id,
                        occurred_on=stt.settlement_date,
                        amount=Decimal(str(stt.amount)).quantize(Decimal("0.01")),
                        description=f"Baixa de título: {title.description}",
                        days_diff=abs((stt.settlement_date - entry.occurred_on).days),
                    )
                )

            suggestions.sort(key=lambda x: (x.days_diff, x.target_kind))
            return suggestions

    @staticmethod
    def _matched_ids(s: Session) -> tuple[set[str], set[str]]:
        """Lançamentos e baixas já conciliados.

        A baixa de título e o lançamento de caixa dela são o mesmo dinheiro (D07, 22/12/2026): conciliar
        um dos dois ocupa o outro. Vale também para o que foi conciliado antes desta regra.
        """
        entry = BankStatementEntryModel
        rows = s.execute(
            select(entry.matched_transaction_id, entry.matched_title_settlement_id).where(
                entry.deleted_at.is_(None),
                entry.reconciliation_status == BankReconciliationStatus.MATCHED.value,
            )
        ).all()
        txs = {tx_id for tx_id, _ in rows if tx_id}
        stts = {stt_id for _, stt_id in rows if stt_id}
        links = s.execute(
            select(FinancialTitleSettlementModel.id, FinancialTitleSettlementModel.financial_transaction_id).where(
                FinancialTitleSettlementModel.financial_transaction_id.is_not(None)
            )
        ).all()
        same_money = [(stt_id, tx_id) for stt_id, tx_id in links if stt_id in stts or tx_id in txs]
        return txs | {tx_id for _, tx_id in same_money}, stts | {stt_id for stt_id, _ in same_money}

    @staticmethod
    def _reversed_ids(s: Session) -> tuple[set[str], set[str]]:
        """Dinheiro estornado, de títulos e de vendas: o lançamento, a baixa e a saída do próprio estorno."""
        reversal = aliased(FinancialTitleSettlementModel)
        titles = s.execute(
            select(
                FinancialTitleSettlementModel.id,
                FinancialTitleSettlementModel.financial_transaction_id,
                reversal.financial_transaction_id,
            )
            .join(reversal, reversal.reversed_settlement_id == FinancialTitleSettlementModel.id)
            .where(reversal.deleted_at.is_(None), reversal.is_reversal.is_(True))
        ).all()
        sales = s.execute(
            select(SalePaymentModel.financial_transaction_id, SalePaymentReversalModel.financial_transaction_id)
            .join(SalePaymentReversalModel, SalePaymentReversalModel.payment_id == SalePaymentModel.id)
            .where(SalePaymentReversalModel.deleted_at.is_(None))
        ).all()
        cash = {tx_id for row in (*(t[1:] for t in titles), *sales) for tx_id in row if tx_id}
        return cash, {t[0] for t in titles}

    @staticmethod
    def _check_same_money(entry: BankStatementEntryModel, amount: Decimal, is_income: bool) -> None:
        """Só concilia quando o banco e o caixa têm o mesmo sentido e o mesmo valor."""
        bank_income = entry.direction == BankEntryDirection.CREDIT.value
        if bank_income != is_income:
            names = {True: "uma entrada", False: "uma saída"}
            raise ValidationError(
                f"No banco é {names[bank_income]} e no caixa é {names[is_income]}. "
                "Escolha um lançamento do mesmo tipo."
            )
        in_bank = Decimal(str(entry.amount)).quantize(Decimal("0.01"))
        in_cash = Decimal(str(amount)).quantize(Decimal("0.01"))
        if in_bank != in_cash:
            raise ValidationError(
                f"O valor no banco ({format_currency(in_bank)}) é diferente do valor no caixa "
                f"({format_currency(in_cash)}). Escolha um lançamento do mesmo valor."
            )

    def reconcile_entry(
        self,
        entry_id: str,
        *,
        transaction_id: str | None = None,
        settlement_id: str | None = None,
        notes: str = "",
    ) -> BankStatementEntryDTO:
        """Concilia um lançamento de extrato com lançamento financeiro ou baixa de título (fail-closed)."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        if not transaction_id and not settlement_id:
            raise ValidationError("Selecione um lançamento financeiro ou baixa de título para conciliar.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                entry = s.execute(
                    select(BankStatementEntryModel).where(
                        BankStatementEntryModel.id == entry_id,
                        BankStatementEntryModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if entry is None:
                    raise EntityNotFoundError("Lançamento de extrato não encontrado.")
                if entry.reconciliation_status == BankReconciliationStatus.MATCHED.value:
                    raise ValidationError("Este lançamento de extrato já está conciliado.")
                matched_txs, matched_stts = self._matched_ids(s)
                reversed_txs, reversed_stts = self._reversed_ids(s)

                if transaction_id:
                    tx = s.get(FinancialTransactionModel, transaction_id)
                    if tx is None or tx.deleted_at is not None:
                        raise EntityNotFoundError("Lançamento financeiro não encontrado.")
                    if transaction_id in matched_txs:
                        raise ValidationError("Este lançamento financeiro já está conciliado com outro item do extrato.")
                    if transaction_id in reversed_txs:
                        raise ValidationError(_REVERSED_MESSAGE)
                    self._check_same_money(entry, tx.amount, tx.transaction_type == TransactionType.ENTRADA.value)

                if settlement_id:
                    stt = s.get(FinancialTitleSettlementModel, settlement_id)
                    if (
                        stt is None
                        or stt.deleted_at is not None
                        or stt.title_id in hidden_private_title_ids(s)
                    ):
                        raise EntityNotFoundError("Baixa de título não encontrada.")
                    if settlement_id in matched_stts:
                        raise ValidationError("Esta baixa de título já está conciliada com outro item do extrato.")
                    if stt.is_reversal or settlement_id in reversed_stts:
                        raise ValidationError(_REVERSED_MESSAGE)
                    if stt.financial_transaction_id is None:
                        raise ValidationError(_NO_CASH_MESSAGE)
                    if transaction_id and stt.financial_transaction_id != transaction_id:
                        raise ValidationError(
                            "O lançamento e a baixa escolhidos não são o mesmo dinheiro. Escolha só um dos dois."
                        )
                    title = s.get(FinancialTitleModel, stt.title_id)
                    self._check_same_money(entry, stt.amount, title.title_type == TitleType.RECEIVABLE.value)

                now = utc_now()
                entry.reconciliation_status = BankReconciliationStatus.MATCHED.value
                entry.matched_transaction_id = transaction_id
                entry.matched_title_settlement_id = settlement_id
                entry.reconciled_at = now
                entry.reconciled_by = operator_name
                entry.notes = notes.strip() or entry.notes
                entry.updated_at = now
                entry.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="BankStatementEntry",
                    entity_id=entry.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={
                        "reconciliation_status": entry.reconciliation_status,
                        "matched_transaction_id": transaction_id,
                        "matched_title_settlement_id": settlement_id,
                    },
                    session=s,
                )
                s.commit()
                return self._to_dto(entry)
            except Exception:
                s.rollback()
                raise

    def ignore_entry(self, entry_id: str, reason: str) -> BankStatementEntryDTO:
        """Marca lançamento do extrato como ignorado com justificativa obrigatória."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 3:
            raise ValidationError("Informe uma justificativa com pelo menos 3 caracteres para ignorar o item.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                entry = s.execute(
                    select(BankStatementEntryModel).where(
                        BankStatementEntryModel.id == entry_id,
                        BankStatementEntryModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if entry is None:
                    raise EntityNotFoundError("Lançamento de extrato não encontrado.")
                if entry.reconciliation_status == BankReconciliationStatus.MATCHED.value:
                    raise ValidationError("Este lançamento já foi conciliado. Desvincule antes de ignorar.")

                now = utc_now()
                entry.reconciliation_status = BankReconciliationStatus.IGNORED.value
                entry.matched_transaction_id = None
                entry.matched_title_settlement_id = None
                entry.reconciled_at = now
                entry.reconciled_by = operator_name
                entry.notes = clean_reason
                entry.updated_at = now
                entry.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="BankStatementEntry",
                    entity_id=entry.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"reconciliation_status": "IGNORED", "reason": clean_reason},
                    session=s,
                )
                s.commit()
                return self._to_dto(entry)
            except Exception:
                s.rollback()
                raise

    def unmatch_entry(self, entry_id: str, reason: str) -> BankStatementEntryDTO:
        """Desfaz conciliação/ignorado, devolvendo o item para a fila pendente."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 3:
            raise ValidationError("Informe o motivo para desfazer a conciliação.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                entry = s.execute(
                    select(BankStatementEntryModel).where(
                        BankStatementEntryModel.id == entry_id,
                        BankStatementEntryModel.deleted_at.is_(None),
                    )
                ).scalar_one_or_none()
                if entry is None:
                    raise EntityNotFoundError("Lançamento de extrato não encontrado.")

                now = utc_now()
                entry.reconciliation_status = BankReconciliationStatus.UNMATCHED.value
                entry.matched_transaction_id = None
                entry.matched_title_settlement_id = None
                entry.reconciled_at = None
                entry.reconciled_by = None
                entry.notes = clean_reason
                entry.updated_at = now
                entry.version += 1

                self.audit_repo.log(
                    action=AuditAction.UPDATE,
                    entity_name="BankStatementEntry",
                    entity_id=entry.id,
                    user=operator_name,
                    user_id=operator_id,
                    details={"reconciliation_status": "UNMATCHED", "reason": clean_reason},
                    session=s,
                )
                s.commit()
                return self._to_dto(entry)
            except Exception:
                s.rollback()
                raise
