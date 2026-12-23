# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Coordenador centralizado de mutações locais e transição de cabeças causais v0.9 (LocalSyncMutationCoordinator).

Garante a atomicidade do conjunto:
[ Mutação de Negócio + Alocação Monotônica de Sequência + SyncEventModel + Transição CAS de sync_entity_heads ]
sob writer lock SQLite imediato (BEGIN IMMEDIATE) na mesma conexão física e transação.
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from coopera.application.sync.contracts import (
    SyncEvent,
    compute_event_fingerprint_v1,
    jcs_canonical_bytes,
)
from coopera.application.sync.projections import project_sync_payload
from coopera.config import config
from coopera.domain.device_identity import identity_without_counter_message
from coopera.domain.exceptions import (
    SyncDeviceIdentityError,
    SyncHeadConcurrentUpdateError,
    SyncHeadMismatchError,
    SyncHeadMissingError,
    SyncSequenceStateError,
    SyncTransactionModeError,
    ValidationError,
)
from coopera.domain.value_objects import RevisionKind, SyncOperation
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    SyncEntityHeadModel,
    SyncEventModel,
    SyncOriginStateModel,
    SyncSequenceCounterModel,
)
from coopera.infrastructure.sync.generation_guard import require_operational_generation


@dataclass(frozen=True)
class ImmediateLockOwnership:
    """Posse positiva e comprovável de lock SQLite BEGIN IMMEDIATE na mesma conexão e transação raiz."""

    root_transaction: Any
    dbapi_connection: Any
    connection: Any

    def is_valid(self, session: Session, current_conn: Any, current_raw: Any) -> bool:
        if not session.in_transaction():
            return False
        current_tx = session.get_transaction()
        if current_tx is None or not getattr(current_tx, "is_active", False):
            return False
        root = current_tx
        while root.parent is not None:
            root = root.parent
        if root is not self.root_transaction or not getattr(root, "is_active", False):
            return False
        if getattr(current_conn, "invalidated", False) or getattr(current_conn, "closed", False):
            return False
        if current_raw is not self.dbapi_connection:
            return False
        return bool(getattr(current_raw, "in_transaction", False))


@event.listens_for(Session, "after_commit")
def _reset_immediate_on_commit(session: Session) -> None:
    tx = session.get_transaction()
    if tx is None or not getattr(tx, "is_active", False):
        session.info.pop("coopera_immediate_ownership", None)
        session.info.pop("coopera_immediate_active", None)


@event.listens_for(Session, "after_rollback")
def _reset_immediate_on_rollback(session: Session) -> None:
    tx = session.get_transaction()
    if tx is None or not getattr(tx, "is_active", False):
        session.info.pop("coopera_immediate_ownership", None)
        session.info.pop("coopera_immediate_active", None)


def extract_entity_dict(instance: Any) -> dict[str, Any]:
    """Extrai atributos de colunas de uma instância ORM em dicionário primitivo com escala determinística."""
    from decimal import Decimal
    result: dict[str, Any] = {}
    table = instance.__table__
    for col in table.columns:
        val = getattr(instance, col.name)
        if isinstance(val, Decimal) and hasattr(col.type, "scale") and col.type.scale is not None:
            val = val.quantize(Decimal(10) ** -col.type.scale)
        elif isinstance(val, datetime) and (val.tzinfo is None or val.utcoffset() is None):
            val = val.replace(tzinfo=UTC)
        result[col.name] = val
    return result


@dataclass(frozen=True)
class LocalMutationContext:
    """Contexto imutável de preparação de mutação de sincronização local."""

    active_generation_id: str | None
    local_device_id: str
    entity_type: str
    entity_id: str
    operation: SyncOperation
    expected_head_kind: str | None
    expected_head_version: int | None
    expected_head_state_hash: str | None
    expected_head_sequence: int | None
    expected_head_origin_device_id: str | None
    expected_head_event_id: str | None
    base_version: int
    base_state_hash: str | None


def include_resolutions_in_frontier(session: Session, state: SyncOriginStateModel, up_to: int) -> None:
    """Avança a marca da fila local sobre as decisões de conflito já gravadas até ``up_to``.

    A decisão de um conflito também gasta um número da fila desta estação. Antes a marca não a
    contava, e toda gravação seguinte era recusada. Só avança se cada número que falta for mesmo
    uma decisão gravada aqui, o que também destrava uma base que já ficou assim.
    """
    mark = state.last_applied_contiguous_sequence
    if mark >= up_to or not (mark == state.custody_contiguous_sequence == state.highest_seen_sequence):
        return
    resolutions = session.scalar(
        select(func.count()).select_from(SyncEventModel).where(
            SyncEventModel.sync_generation_id == state.sync_generation_id,
            SyncEventModel.origin_device_id == state.origin_device_id,
            SyncEventModel.sequence > mark,
            SyncEventModel.sequence <= up_to,
            SyncEventModel.operation == SyncOperation.RESOLUTION_UPDATE.value,
        )
    )
    if resolutions == up_to - mark:
        state.highest_seen_sequence = up_to
        state.custody_contiguous_sequence = up_to
        state.last_applied_contiguous_sequence = up_to


class LocalSyncMutationCoordinator:
    """Coordena mutações locais de sincronização com validação pré-mutação e CAS."""

    def __init__(self, session: Session, device_id: str | None = None):
        self.session = session
        self._explicit_device_id = device_id

    @property
    def device_id(self) -> str:
        """Identidade com que os lançamentos locais são numerados.

        Com geração ativa, a identidade configurada deste computador precisa ter contador próprio
        na geração. Sem ele, recusa (decisão do responsável pelo produto em 4/12/2026): a base
        pode ter sido copiada de outro computador, e adotar a origem existente repetiria a
        numeração dele. Uma identidade explícita é responsabilidade de quem a informa; a alocação
        de sequência continua exigindo o contador dela.

        Arquivo de identidade recriado no mesmo computador: decisão do responsável pelo produto
        em 7/12/2026 (B11, "Manter recusa e explicar"). Não há adoção automática; a recusa
        explica em português o que houve e o que fazer (``domain/device_identity.py``).
        """
        if self._explicit_device_id:
            return self._explicit_device_id
        cfg_dev = config.sync.device_id
        gen_id = self.get_active_generation_id()
        if not gen_id:
            return cfg_dev  # modo legado v0.8, sem numeração por geração
        own = self.session.execute(
            select(SyncSequenceCounterModel.origin_device_id).where(
                SyncSequenceCounterModel.sync_generation_id == gen_id,
                SyncSequenceCounterModel.origin_device_id == cfg_dev,
            )
        ).scalar_one_or_none()
        if own is None:
            raise SyncDeviceIdentityError(identity_without_counter_message(cfg_dev))
        return cfg_dev

    def acquire_begin_immediate(self) -> None:
        """Adquire lock imediato de escrita SQLite na mesma conexão física da sessão."""
        DatabaseManager.register_session_write(self.session)
        conn = self.session.connection()
        raw = getattr(conn.connection, "dbapi_connection", None)
        ownership: ImmediateLockOwnership | None = self.session.info.get("coopera_immediate_ownership")

        if ownership is not None and ownership.is_valid(self.session, conn, raw):
            # Posse positiva comprovada da mesma conexão física e transação raiz ativa
            return

        # Limpa qualquer estado anterior inválido ou obsoleto
        self.session.info.pop("coopera_immediate_ownership", None)
        self.session.info.pop("coopera_immediate_active", None)

        if raw is not None and getattr(raw, "in_transaction", False):
            raise SyncTransactionModeError(
                "Incompatibilidade de transação: a conexão física SQLite já possui uma transação "
                "ativa iniciada como DEFERRED. O bloqueio BEGIN IMMEDIATE deve ser estabelecido "
                "antes de qualquer escrita ou transação não coordenada."
            )

        conn.exec_driver_sql("BEGIN IMMEDIATE")

        current_tx = self.session.get_transaction()
        root_tx = current_tx
        while root_tx and getattr(root_tx, "parent", None) is not None:
            root_tx = root_tx.parent

        new_ownership = ImmediateLockOwnership(
            root_transaction=root_tx,
            dbapi_connection=raw,
            connection=conn,
        )
        self.session.info["coopera_immediate_ownership"] = new_ownership
        self.session.info["coopera_immediate_active"] = True

    def get_active_generation_id(self) -> str | None:
        """Consulta o generation_id da geração ativa atual (G1 ou posterior)."""
        return require_operational_generation(self.session)

    def prepare_mutation(
        self,
        entity_type: str,
        entity_id: str,
        operation: SyncOperation,
        current_data: dict[str, Any] | Any | None = None,
        base_version: int | None = None,
    ) -> LocalMutationContext:
        """Inicia transação imediata e valida pré-mutação o cabeçote causal."""
        self.acquire_begin_immediate()
        gen_id = self.get_active_generation_id()

        if not gen_id:
            # Modo legado v0.8: sem cabeçote causal
            return LocalMutationContext(
                active_generation_id=None,
                local_device_id=self.device_id,
                entity_type=entity_type,
                entity_id=entity_id,
                operation=operation,
                expected_head_kind=None,
                expected_head_version=None,
                expected_head_state_hash=None,
                expected_head_sequence=None,
                expected_head_origin_device_id=None,
                expected_head_event_id=None,
                base_version=base_version or 0,
                base_state_hash=None,
            )

        # Modo v0.9 (Geração Ativa):
        head_stmt = select(SyncEntityHeadModel).where(
            SyncEntityHeadModel.sync_generation_id == gen_id,
            SyncEntityHeadModel.entity_type == entity_type,
            SyncEntityHeadModel.entity_id == entity_id,
        )
        head = self.session.execute(head_stmt).scalar_one_or_none()

        if operation == SyncOperation.CREATE:
            if head is not None:
                raise SyncHeadConcurrentUpdateError(
                    f"Tentativa de CREATE para entidade '{entity_type}' com ID '{entity_id}' "
                    f"que já possui cabeçote causal registrado na geração {gen_id}."
                )
            return LocalMutationContext(
                active_generation_id=gen_id,
                local_device_id=self.device_id,
                entity_type=entity_type,
                entity_id=entity_id,
                operation=operation,
                expected_head_kind=None,
                expected_head_version=None,
                expected_head_state_hash=None,
                expected_head_sequence=None,
                expected_head_origin_device_id=None,
                expected_head_event_id=None,
                base_version=0,
                base_state_hash=None,
            )

        # UPDATE ou DELETE:
        if head is None:
            raise SyncHeadMissingError(
                f"Cabeçote causal ausente para a entidade '{entity_type}' com ID '{entity_id}' "
                f"na geração ativa {gen_id}."
            )

        if current_data is None:
            raise SyncHeadMismatchError(
                f"Dados do estado atual da entidade '{entity_type}' com ID '{entity_id}' "
                "são estritamente obrigatórios para validação pré-mutação."
            )

        if hasattr(current_data, "__table__"):
            raw_dict = extract_entity_dict(current_data)
        elif isinstance(current_data, dict):
            raw_dict = current_data
        else:
            raise ValidationError(f"Tipo inválido para current_data: {type(current_data)}")

        if base_version is not None and base_version != head.entity_version:
            raise SyncHeadMismatchError(
                f"Versão base fornecida ({base_version}) diverge da versão registrada "
                f"no cabeçote causal ({head.entity_version}) para '{entity_type}' com ID '{entity_id}'."
            )

        current_ver = int(raw_dict.get("version", base_version if base_version is not None else head.entity_version))
        if head.entity_version != current_ver:
            raise SyncHeadMismatchError(
                f"Versão da entidade de negócio ({current_ver}) diverge da versão registrada "
                f"no cabeçote causal ({head.entity_version}) para '{entity_type}' com ID '{entity_id}'."
            )

        projected = project_sync_payload(entity_type, raw_dict)
        computed_hash = hashlib.sha256(jcs_canonical_bytes(projected)).hexdigest()

        if head.state_hash != computed_hash:
            raise SyncHeadMismatchError(
                f"Hash do estado atual da entidade ({computed_hash}) diverge do state_hash registrado "
                f"no cabeçote causal ({head.state_hash}) para '{entity_type}' com ID '{entity_id}'."
            )

        return LocalMutationContext(
            active_generation_id=gen_id,
            local_device_id=self.device_id,
            entity_type=entity_type,
            entity_id=entity_id,
            operation=operation,
            expected_head_kind=head.revision_kind,
            expected_head_version=head.entity_version,
            expected_head_state_hash=head.state_hash,
            expected_head_sequence=head.sequence,
            expected_head_origin_device_id=head.origin_device_id,
            expected_head_event_id=head.event_id,
            base_version=head.entity_version,
            base_state_hash=head.state_hash,
        )

    def complete_mutation(
        self,
        ctx: LocalMutationContext,
        new_data: dict[str, Any] | Any,
        new_version: int | None = None,
    ) -> SyncEvent:
        """Gera o evento canônico, atualiza o cabeçote via CAS e retorna o SyncEvent resultante."""
        require_operational_generation(self.session, ctx.active_generation_id)
        now = datetime.now(UTC)
        if hasattr(new_data, "__table__"):
            if hasattr(new_data, "created_at") and getattr(new_data, "created_at", None) is None:
                new_data.created_at = now
            if hasattr(new_data, "updated_at"):
                new_data.updated_at = now
            raw_dict = extract_entity_dict(new_data)
        elif isinstance(new_data, dict):
            if "created_at" in new_data and new_data["created_at"] is None:
                new_data["created_at"] = now
            if "updated_at" in new_data:
                new_data["updated_at"] = now
            raw_dict = new_data
        else:
            raise ValidationError(f"Tipo inválido para new_data: {type(new_data)}")

        actual_new_version = int(
            new_version if new_version is not None else raw_dict.get("version", ctx.base_version + 1)
        )
        raw_dict["version"] = actual_new_version
        projected = project_sync_payload(ctx.entity_type, raw_dict)

        if not ctx.active_generation_id:
            from coopera.infrastructure.repositories.sync_repo import SyncEventRepository

            sync_repo = SyncEventRepository(session=self.session)
            return sync_repo.record_event(
                entity_type=ctx.entity_type,
                entity_id=ctx.entity_id,
                operation=ctx.operation,
                base_version=ctx.base_version,
                new_version=actual_new_version,
                raw_payload=projected,
                source_device_id=ctx.local_device_id,
                session=self.session,
            )

        canonical_bytes = jcs_canonical_bytes(projected)
        new_state_hash = hashlib.sha256(canonical_bytes).hexdigest()
        canonical_payload_json = canonical_bytes.decode("utf-8")

        from coopera.infrastructure.repositories.sync_repo import SyncEventRepository

        sync_repo = SyncEventRepository(session=self.session)
        sequence = sync_repo.get_next_sequence(
            source_device_id=ctx.local_device_id,
            session=self.session,
            sync_generation_id=ctx.active_generation_id,
        )

        now = datetime.now(UTC)
        event_id = str(uuid.uuid4())
        op_str = ctx.operation.value if hasattr(ctx.operation, "value") else str(ctx.operation)

        fingerprint = compute_event_fingerprint_v1(
            event_id=event_id,
            protocol_version=1,
            sync_generation_id=ctx.active_generation_id,
            origin_device_id=ctx.local_device_id,
            sequence=sequence,
            entity_type=ctx.entity_type,
            entity_id=ctx.entity_id,
            operation=op_str,
            base_version=ctx.base_version,
            new_version=actual_new_version,
            base_state_hash=ctx.base_state_hash,
            new_state_hash=new_state_hash,
            payload=projected,
            created_at_utc=now,
            resolution_metadata_json=None,
        )

        event_model = SyncEventModel(
            event_id=event_id,
            origin_device_id=ctx.local_device_id,
            sequence=sequence,
            protocol_version=1,
            sync_generation_id=ctx.active_generation_id,
            entity_type=ctx.entity_type,
            entity_id=ctx.entity_id,
            operation=op_str,
            base_version=ctx.base_version,
            new_version=actual_new_version,
            base_state_hash=ctx.base_state_hash,
            new_state_hash=new_state_hash,
            payload_json=canonical_payload_json,
            event_fingerprint=fingerprint,
            resolution_metadata_json=None,
            created_at_utc=now,
        )
        self.session.add(event_model)

        try:
            if ctx.operation == SyncOperation.CREATE:
                new_head = SyncEntityHeadModel(
                    sync_generation_id=ctx.active_generation_id,
                    entity_type=ctx.entity_type,
                    entity_id=ctx.entity_id,
                    revision_kind=RevisionKind.EVENT.value,
                    origin_device_id=ctx.local_device_id,
                    event_id=event_id,
                    sequence=sequence,
                    entity_version=actual_new_version,
                    state_hash=new_state_hash,
                    updated_at_utc=now,
                )
                self.session.add(new_head)
            else:
                # Optimistic CAS estrito sobre sync_entity_heads validando predecessor exato
                conds = [
                    SyncEntityHeadModel.sync_generation_id == ctx.active_generation_id,
                    SyncEntityHeadModel.entity_type == ctx.entity_type,
                    SyncEntityHeadModel.entity_id == ctx.entity_id,
                    SyncEntityHeadModel.revision_kind == ctx.expected_head_kind,
                    SyncEntityHeadModel.entity_version == ctx.expected_head_version,
                    SyncEntityHeadModel.state_hash == ctx.expected_head_state_hash,
                ]
                if ctx.expected_head_kind in (RevisionKind.BASELINE.value, "BASELINE"):
                    conds.append(SyncEntityHeadModel.origin_device_id.is_(None))
                    conds.append(SyncEntityHeadModel.event_id.is_(None))
                    conds.append(SyncEntityHeadModel.sequence == 0)
                else:
                    conds.append(SyncEntityHeadModel.origin_device_id == ctx.expected_head_origin_device_id)
                    conds.append(SyncEntityHeadModel.event_id == ctx.expected_head_event_id)
                    conds.append(SyncEntityHeadModel.sequence == ctx.expected_head_sequence)

                cas_stmt = (
                    update(SyncEntityHeadModel)
                    .where(*conds)
                    .values(
                        revision_kind=RevisionKind.EVENT.value,
                        origin_device_id=ctx.local_device_id,
                        event_id=event_id,
                        sequence=sequence,
                        entity_version=actual_new_version,
                        state_hash=new_state_hash,
                        updated_at_utc=now,
                    )
                )
                result = self.session.execute(cas_stmt)
                if getattr(result, "rowcount", 0) != 1:
                    self.session.rollback()
                    self.session.info.pop("coopera_immediate_ownership", None)
                    self.session.info.pop("coopera_immediate_active", None)
                    raise SyncHeadConcurrentUpdateError(
                        f"Conflito concorrente detectado: cabeçote causal para '{ctx.entity_type}' com ID '{ctx.entity_id}' "
                        "já foi avançado por outra transação ou predecessor divergiu."
                    )

            # P1-B: Avanço contíguo e atômico da fronteira da origem local em sync_origin_state
            origin_stmt = select(SyncOriginStateModel).where(
                SyncOriginStateModel.sync_generation_id == ctx.active_generation_id,
                SyncOriginStateModel.origin_device_id == ctx.local_device_id,
            )
            origin_state = self.session.execute(origin_stmt).scalar_one_or_none()
            if origin_state is None:
                self.session.rollback()
                self.session.info.pop("coopera_immediate_ownership", None)
                self.session.info.pop("coopera_immediate_active", None)
                raise SyncSequenceStateError(
                    f"Estado de origem (sync_origin_state) ausente para geração '{ctx.active_generation_id}' "
                    f"e dispositivo '{ctx.local_device_id}'."
                )

            expected_pred_seq = sequence - 1
            include_resolutions_in_frontier(self.session, origin_state, expected_pred_seq)
            if (
                origin_state.highest_seen_sequence != expected_pred_seq
                or origin_state.custody_contiguous_sequence != expected_pred_seq
                or origin_state.last_applied_contiguous_sequence != expected_pred_seq
            ):
                self.session.rollback()
                self.session.info.pop("coopera_immediate_ownership", None)
                self.session.info.pop("coopera_immediate_active", None)
                raise SyncSequenceStateError(
                    f"Descontinuidade de fronteira causal local para origem '{ctx.local_device_id}': "
                    f"esperado predecessor {expected_pred_seq}, mas encontrado "
                    f"(highest={origin_state.highest_seen_sequence}, "
                    f"custody={origin_state.custody_contiguous_sequence}, "
                    f"applied={origin_state.last_applied_contiguous_sequence})."
                )

            # Atualiza apenas as marcas contíguas da origem local; baseline_frontier_sequence permanece inalterada
            origin_state.highest_seen_sequence = sequence
            origin_state.custody_contiguous_sequence = sequence
            origin_state.last_applied_contiguous_sequence = sequence
            origin_state.updated_at_utc = now

        except Exception:
            self.session.rollback()
            self.session.info.pop("coopera_immediate_ownership", None)
            self.session.info.pop("coopera_immediate_active", None)
            raise

        return SyncEvent(
            event_id=event_id,
            source_device_id=ctx.local_device_id,
            sequence=sequence,
            entity_type=ctx.entity_type,
            entity_id=ctx.entity_id,
            operation=ctx.operation,
            base_version=ctx.base_version,
            new_version=actual_new_version,
            payload=projected,
            created_at_utc=now,
        )
