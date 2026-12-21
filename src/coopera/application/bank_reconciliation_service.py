"""Serviço de Conciliação Bancária Idempotente via OFX/CSV (Trilha A — F02).

Importa extratos bancários sem dependências externas (parser puro Python),
previne duplicação em reimportações via hash determinístico (`entry_hash`),
sugere pareamento com lançamentos/baixas locais e exige confirmação auditada.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.dtos import (
    BankReconciliationSuggestionDTO,
    BankStatementEntryDTO,
    BankStatementImportResultDTO,
)
from coopera.application.session_context import SessionContext
from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.application.title_service import hidden_private_title_ids, private_cash_labels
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
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class ParsedBankRow:
    """Linha intermediária normalizada a partir de OFX ou CSV."""
    occurred_on: date
    amount: Decimal  # sempre positivo (2 casas decimais)
    direction: BankEntryDirection
    description: str
    external_fitid: str | None = None


# Só os dígitos 0-9 (R5-07, 21/12/2026): "\d" aceitaria dígitos arábicos e de largura total.
_PT_BR_THOUSANDS = re.compile(r"^[0-9]{1,3}(\.[0-9]{3})+$")
_PLAIN_NUMBER = re.compile(r"^[0-9]{1,10}(\.[0-9]+)?$")
# Teto de Numeric(12, 2), a coluna do valor do extrato e do caixa.
_MAX_STATEMENT_AMOUNT = Decimal("9999999999.99")


def _parse_money_signed(raw: str, *, brazilian_csv: bool = False) -> Decimal:
    """Interpreta valor de extrato em pt-BR (`-1.234,56`) ou com ponto decimal (`-1234.56`).

    A08 (Inc 120): sem erro de escala nem arredondamento escondido.
    - CSV pt-BR (``brazilian_csv=True``): ponto só é milhar quando agrupa de três em três
      (`1.500` = 1500,00); vírgula com três casas (`1,500`) é ambígua e é recusada.
    - OFX: o ponto é o separador decimal do padrão (`1.500` = 1,50).
    - Mais de 2 casas que mudariam o valor (`0,005`, `100.005`) são recusadas, nunca arredondadas.
    """
    original = (raw or "").strip()
    txt = original.replace("R$", "").replace(" ", "")
    if not txt:
        raise ValidationError("Valor monetário vazio no extrato.")
    negative = txt.startswith("-")
    if txt[0] in "+-":
        txt = txt[1:]
    if "," in txt and "." in txt:
        if txt.rfind(",") > txt.rfind("."):
            txt = txt.replace(".", "").replace(",", ".")
        else:
            txt = txt.replace(",", "")
    elif "," in txt:
        if txt.count(",") > 1:
            raise ValidationError(f"Valor monetário inválido no extrato: '{original}'.")
        if brazilian_csv and len(txt.split(",")[1]) == 3:
            raise ValidationError(
                f"Valor '{original}' é ambíguo no extrato: pode ser mil e tanto ou um valor com três "
                "casas decimais. Corrija a planilha para o formato 1.500,00 ou 1,50."
            )
        txt = txt.replace(",", ".")
    elif brazilian_csv and _PT_BR_THOUSANDS.match(txt):
        txt = txt.replace(".", "")
    if not _PLAIN_NUMBER.match(txt) or len(txt) > 40:
        raise ValidationError(f"Valor monetário inválido no extrato: '{original}'.")
    value = Decimal(txt)
    if value > _MAX_STATEMENT_AMOUNT:
        raise ValidationError(f"Valor '{original}' é grande demais para um lançamento do extrato.")
    if negative:
        value = -value
    rounded = value.quantize(Decimal("0.01"))
    if rounded != value:
        raise ValidationError(
            f"Valor '{original}' tem mais de 2 casas decimais no extrato e não foi arredondado. "
            "Confira o arquivo do banco."
        )
    return rounded


def _parse_flexible_date(raw: str) -> date:
    """Interpreta datas comuns em extratos BR/OFX (`dd/mm/yyyy`, `yyyy-mm-dd`, `yyyymmdd...`)."""
    txt = (raw or "").strip()
    if not txt:
        raise ValidationError("Data vazia no extrato.")
    m_ofx = re.match(r"^([0-9]{4})([0-9]{2})([0-9]{2})", txt)
    if m_ofx:
        try:
            return date(int(m_ofx.group(1)), int(m_ofx.group(2)), int(m_ofx.group(3)))
        except ValueError as exc:  # R5-07: dia ou mês impossível (ex.: 20261399)
            raise ValidationError(f"Data inválida no extrato: '{raw}'.") from exc
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(txt[:10], fmt).date()  # noqa: DTZ007 - só a data do extrato
        except ValueError:
            continue
    raise ValidationError(f"Formato de data não reconhecido no extrato: '{raw}'.")


def parse_ofx_content(content: str) -> list[ParsedBankRow]:
    """Extrai blocos `<STMTTRN>` de arquivos OFX/SGML ou XML sem dependências externas.

    N04 (Inc 168): leitura em tempo linear. Cada lançamento vai da abertura ``<STMTTRN>`` até o
    seu ``</STMTTRN>``, se houver (OFX XML), ou até a próxima abertura (OFX SGML, sem fechamento).
    A expressão antiga ``<STMTTRN>(.*?)</STMTTRN>``, sem fechamento no arquivo, varria de novo o
    resto do texto a cada abertura: o tempo crescia com o quadrado do tamanho do arquivo.
    """
    blocks = _STMTTRN_OPEN.split(content)[1:]
    if len(blocks) > MAX_STATEMENT_ROWS:
        raise _too_many_rows()

    rows: list[ParsedBankRow] = []
    for raw_block in blocks:
        closing = _STMTTRN_CLOSE.search(raw_block)
        block = raw_block[: closing.start()] if closing else raw_block

        def _tag(name: str, _b: str = block) -> str:
            m = re.search(rf"<{name}>\s*([^\r\n<]+)", _b, flags=re.IGNORECASE)
            return m.group(1).strip() if m else ""

        dt_raw = _tag("DTPOSTED")
        amt_raw = _tag("TRNAMT")
        if not dt_raw or not amt_raw:
            continue
        occurred_on = _parse_flexible_date(dt_raw)
        signed = _parse_money_signed(amt_raw)
        if signed == ZERO:
            continue
        direction = BankEntryDirection.CREDIT if signed > ZERO else BankEntryDirection.DEBIT
        memo = _tag("MEMO") or _tag("NAME") or "Lançamento bancário OFX"
        fitid = _tag("FITID") or None
        rows.append(
            ParsedBankRow(
                occurred_on=occurred_on,
                amount=abs(signed),
                direction=direction,
                description=memo[:500],
                external_fitid=fitid[:120] if fitid else None,
            )
        )
    if not rows:
        raise ValidationError("Nenhum lançamento válido (<STMTTRN>) encontrado no arquivo OFX.")
    return rows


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
    demais. Decodifica como ``Path.read_text`` fazia: UTF-8 com troca dos bytes inválidos e quebras
    de linha ``\r\n`` e ``\r`` viradas em ``\n``.
    """
    with open(path, "rb") as handle:
        data = handle.read(MAX_STATEMENT_BYTES + 1)
    if len(data) > MAX_STATEMENT_BYTES:
        raise ValidationError(STATEMENT_TOO_LARGE_MESSAGE)
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")

# N04 (Inc 168): teto de lançamentos por importação. Um extrato mensal tem dezenas ou centenas
# de lançamentos; 10 mil cobrem anos de movimento de uma cooperativa e cortam o arquivo hostil
# antes do trabalho pesado (conferência de duplicados e gravação).
MAX_STATEMENT_ROWS = 10_000
_STMTTRN_OPEN = re.compile(r"<STMTTRN>", re.IGNORECASE)
_STMTTRN_CLOSE = re.compile(r"</STMTTRN>", re.IGNORECASE)


def _too_many_rows() -> ValidationError:
    limit = f"{MAX_STATEMENT_ROWS:,}".replace(",", ".")
    return ValidationError(
        f"O extrato tem lançamentos demais para importar de uma vez (limite de {limit}). "
        "Exporte no banco um período menor, por exemplo um mês, e importe de novo."
    )


def parse_csv_content(content: str) -> list[ParsedBankRow]:
    """Extrai lançamentos de extrato CSV (`;` ou `,`, cabeçalhos pt-BR/EN)."""
    cleaned = content.lstrip("\ufeff").strip()
    if not cleaned:
        raise ValidationError("Arquivo CSV de extrato está vazio.")
    first_line = cleaned.splitlines()[0]
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(cleaned), delimiter=delimiter)
    try:
        fieldnames = reader.fieldnames
    except csv.Error as exc:  # R5-07: cabeçalho malformado
        raise ValidationError("Cabeçalho CSV malformado no extrato: confira o arquivo.") from exc
    if not fieldnames:
        raise ValidationError("Cabeçalho CSV não encontrado no extrato.")

    norm_map = {h.strip().casefold(): h for h in fieldnames if h}

    def _find_col(candidates: tuple[str, ...]) -> str | None:
        for cand in candidates:
            for norm_k, orig_k in norm_map.items():
                if cand in norm_k:
                    return orig_k
        return None

    col_date = _find_col(("data", "date", "dt"))
    col_desc = _find_col(("descri", "hist", "memo", "lancamento", "lançamento"))
    col_amount = _find_col(("valor", "amount", "quantia"))
    col_type = _find_col(("tipo", "direc", "d/c", "natureza"))
    col_fitid = _find_col(("fitid", "id", "documento", "doc"))

    if not col_date or not col_amount:
        raise ValidationError(
            "O CSV precisa conter ao menos as colunas de data (ex.: Data) e valor (ex.: Valor)."
        )

    rows: list[ParsedBankRow] = []
    try:
        return _read_csv_rows(reader, rows, col_date, col_desc, col_amount, col_type, col_fitid)
    except csv.Error as exc:  # R5-07: campo gigante, aspas sem fechar, caractere nulo
        raise ValidationError(f"Extrato CSV malformado, linha {reader.line_num}: confira o arquivo.") from exc


def _read_csv_rows(
    reader: csv.DictReader,
    rows: list[ParsedBankRow],
    col_date: str,
    col_desc: str | None,
    col_amount: str,
    col_type: str | None,
    col_fitid: str | None,
) -> list[ParsedBankRow]:
    for raw_row in reader:
        dt_val = (raw_row.get(col_date) or "").strip()
        amt_val = (raw_row.get(col_amount) or "").strip()
        if not dt_val or not amt_val:
            continue
        try:
            occurred_on = _parse_flexible_date(dt_val)
            signed = _parse_money_signed(amt_val, brazilian_csv=True)
        except ValidationError as exc:
            raise ValidationError(f"Extrato CSV, linha {reader.line_num}: {exc}") from exc
        if signed == ZERO:
            continue

        type_hint = (raw_row.get(col_type) or "").strip().casefold() if col_type else ""
        if signed < ZERO or type_hint in {"d", "debito", "débito", "debit", "saida", "saída"}:
            direction = BankEntryDirection.DEBIT
        else:
            direction = BankEntryDirection.CREDIT

        if len(rows) >= MAX_STATEMENT_ROWS:
            raise _too_many_rows()
        desc = (raw_row.get(col_desc) or "").strip() if col_desc else ""
        fitid = (raw_row.get(col_fitid) or "").strip() if col_fitid else ""
        rows.append(
            ParsedBankRow(
                occurred_on=occurred_on,
                amount=abs(signed),
                direction=direction,
                description=(desc or "Lançamento bancário CSV")[:500],
                external_fitid=fitid[:120] or None,
            )
        )

    if not rows:
        raise ValidationError("Nenhum lançamento válido encontrado no arquivo CSV.")
    return rows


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
    ) -> str:
        key_part = item.external_fitid.strip() if item.external_fitid else item.description.strip().casefold()
        raw = (
            f"{source_format.upper()}|{item.occurred_on.isoformat()}|"
            f"{item.direction.value}|{item.amount:.2f}|{key_part}|{occurrence_idx}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def import_statement(
        self,
        content: str,
        *,
        source_format: str,
        source_filename: str = "",
    ) -> BankStatementImportResultDTO:
        """Importa extrato OFX ou CSV de forma estritamente idempotente (ignora duplicados)."""
        SessionContext.require_permission(Permission.FINANCE_WRITE)
        if len(content or "") > MAX_STATEMENT_CHARS:
            raise ValidationError(STATEMENT_TOO_LARGE_MESSAGE)
        fmt = (source_format or "").strip().upper()
        if fmt == "OFX":
            parsed = parse_ofx_content(content)
        elif fmt == "CSV":
            parsed = parse_csv_content(content)
        else:
            raise ValidationError("Formato de extrato não suportado. Use OFX ou CSV.")

        operator_name = SessionContext.get_current_username()
        operator_id = SessionContext.get_current_user_id()
        batch_id = str(uuid4())

        # Contagem determinística de ocorrências idênticas dentro do mesmo arquivo
        seen_counts: dict[tuple[str, str, str, str], int] = {}
        hashed_items: list[tuple[str, ParsedBankRow]] = []
        for item in parsed:
            sig = (
                item.occurred_on.isoformat(),
                item.direction.value,
                f"{item.amount:.2f}",
                (item.external_fitid or item.description.strip().casefold()),
            )
            occ = seen_counts.get(sig, 0)
            seen_counts[sig] = occ + 1
            hashed_items.append((self._compute_entry_hash(fmt, item, occ), item))

        with self._create_session() as s:
            try:
                coordinator = LocalSyncMutationCoordinator(session=s)
                coordinator.acquire_begin_immediate()

                all_hashes = [h for h, _ in hashed_items]
                existing_hashes: set[str] = set()
                for start in range(0, len(all_hashes), _HASH_LOOKUP_SLICE):
                    existing_hashes.update(
                        s.execute(
                            select(BankStatementEntryModel.entry_hash).where(
                                BankStatementEntryModel.entry_hash.in_(
                                    all_hashes[start:start + _HASH_LOOKUP_SLICE]
                                )
                            )
                        ).scalars().all()
                    )

                imported = 0
                skipped = 0
                now = utc_now()
                for entry_hash, item in hashed_items:
                    if entry_hash in existing_hashes:
                        skipped += 1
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
                    existing_hashes.add(entry_hash)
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

            already_matched_txs = set(
                s.execute(
                    select(BankStatementEntryModel.matched_transaction_id).where(
                        BankStatementEntryModel.deleted_at.is_(None),
                        BankStatementEntryModel.reconciliation_status == BankReconciliationStatus.MATCHED.value,
                        BankStatementEntryModel.matched_transaction_id.is_not(None),
                    )
                ).scalars().all()
            )
            already_matched_stts = set(
                s.execute(
                    select(BankStatementEntryModel.matched_title_settlement_id).where(
                        BankStatementEntryModel.deleted_at.is_(None),
                        BankStatementEntryModel.reconciliation_status == BankReconciliationStatus.MATCHED.value,
                        BankStatementEntryModel.matched_title_settlement_id.is_not(None),
                    )
                ).scalars().all()
            )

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
                if tx.id in already_matched_txs:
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
                    FinancialTitleModel.title_type == expected_title_type,
                    FinancialTitleSettlementModel.amount == amt,
                    FinancialTitleSettlementModel.settlement_date >= d_min,
                    FinancialTitleSettlementModel.settlement_date <= d_max,
                )
            ).all()
            for stt, title in stts:
                if stt.id in already_matched_stts or title.id in hidden_titles:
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

                if transaction_id:
                    tx = s.get(FinancialTransactionModel, transaction_id)
                    if tx is None or tx.deleted_at is not None:
                        raise EntityNotFoundError("Lançamento financeiro não encontrado.")
                    dup = s.execute(
                        select(BankStatementEntryModel).where(
                            BankStatementEntryModel.deleted_at.is_(None),
                            BankStatementEntryModel.reconciliation_status == BankReconciliationStatus.MATCHED.value,
                            BankStatementEntryModel.matched_transaction_id == transaction_id,
                        )
                    ).scalar_one_or_none()
                    if dup is not None:
                        raise ValidationError("Este lançamento financeiro já está conciliado com outro item do extrato.")

                if settlement_id:
                    stt = s.get(FinancialTitleSettlementModel, settlement_id)
                    if (
                        stt is None
                        or stt.deleted_at is not None
                        or stt.title_id in hidden_private_title_ids(s)
                    ):
                        raise EntityNotFoundError("Baixa de título não encontrada.")
                    dup = s.execute(
                        select(BankStatementEntryModel).where(
                            BankStatementEntryModel.deleted_at.is_(None),
                            BankStatementEntryModel.reconciliation_status == BankReconciliationStatus.MATCHED.value,
                            BankStatementEntryModel.matched_title_settlement_id == settlement_id,
                        )
                    ).scalar_one_or_none()
                    if dup is not None:
                        raise ValidationError("Esta baixa de título já está conciliada com outro item do extrato.")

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
