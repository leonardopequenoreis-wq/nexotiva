# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Recomeço da sincronização numa geração nova depois de divergência (decisão de 4/12/2026).

Divergência é haver duas versões diferentes com o mesmo número (origem, sequência). Quem guarda a
outra versão suspende a origem ao receber o número repetido, então manter a versão desta base sem
mais nada deixaria as outras estações travadas. A decisão do responsável pelo produto ("Nova
geração") é: a versão desta base prevalece, a outra fica guardada e listada para relançamento
manual, e a sincronização recomeça numa geração nova, com a numeração do zero, para a qual as
outras estações aderem de novo. Dentro de uma geração nenhum número se repete.

Este módulo só contém as operações de banco da troca de geração e a escrita do relatório das
versões descartadas; as regras de quando é permitido ficam em
``SyncManagementService.rotate_generation_after_divergence``.
"""

from __future__ import annotations

import csv
import io
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.sync.activation_service import compute_canonical_dataset_state_hash
from coopera.application.sync.contracts import SyncEventV1
from coopera.application.sync.readable_report import ROTATION_COLUMNS, NameBook, rotation_rows
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import (
    RevisionKind,
    SyncGenerationStatus,
    SyncOriginStreamStatus,
    SyncPairingStatus,
)
from coopera.infrastructure.database.models import (
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncGenerationModel,
    SyncOriginStateModel,
    SyncPairingModel,
    SyncSequenceCounterModel,
)

ROTATION_CLOSURE_REASON = "DIVERGENCE_ROTATION"
# Motivo no fechamento da geração quando a base passou para outro computador (X-01). Vai na linhagem do pacote de
# adesão, com a identidade antiga e a nova: é por ele que o posto reconhece a Sede no computador novo.
RESTARTED_ON_NEW_COMPUTER = "RESTARTED_ON_NEW_COMPUTER"


@dataclass(frozen=True)
class DiscardedVersion:
    returned_by: str
    event: SyncEventV1


@dataclass(frozen=True)
class GenerationRotationResultDTO:
    rotation_id: str
    previous_generation_id: str
    new_generation_id: str
    new_generation_number: int
    discarded_versions: int
    discarded_slots: tuple[tuple[str, int], ...]
    peer_divergences: tuple[tuple[str, int], ...]
    peers_to_rejoin: tuple[str, ...]
    report_path: str | None  # ``None`` quando nada ficou de fora
    entities_in_baseline: int
    new_computer: bool = False
    lost_sequences: tuple[int, ...] = ()  # próprios que ninguém tinha mais para devolver


def rotate_generation(
    session: Session, *, old: SyncGenerationModel, local_device_id: str, rotation_id: str, metadata: dict, now: datetime,
) -> tuple[SyncGenerationModel, int, list[str]]:
    """Fecha ``old`` e abre a geração seguinte com linha de base no estado atual.

    Igual à ativação do hub, mas com pai: cabeças BASELINE para todos os registros, contador e
    fronteira próprios em 0. Pareamentos ativos da geração antiga passam a ``SUPERSEDED`` (as
    chaves deles não servem para a geração nova). Retorna (geração nova, registros, pares afetados).
    """
    old.status = SyncGenerationStatus.CLOSED.value
    old.closed_at_utc = now
    old.closure_reason = ROTATION_CLOSURE_REASON
    old.recovery_metadata_json = json.dumps(metadata, ensure_ascii=False)
    baseline_hash, records = compute_canonical_dataset_state_hash(session)
    new = SyncGenerationModel(
        generation_id=str(uuid.uuid4()), dataset_id=old.dataset_id, parent_generation_id=old.generation_id,
        generation_number=old.generation_number + 1, status=SyncGenerationStatus.ACTIVE.value,
        baseline_state_hash=baseline_hash, activated_at_utc=now,
    )
    session.add(new)
    session.flush()
    for rec in records:
        session.add(SyncEntityHeadModel(
            sync_generation_id=new.generation_id, entity_type=rec["entity_type"], entity_id=rec["entity_id"],
            revision_kind=RevisionKind.BASELINE.value, origin_device_id=None, event_id=None, sequence=0,
            entity_version=rec["entity_version"], state_hash=rec["state_hash"], updated_at_utc=now,
        ))
    session.add(SyncSequenceCounterModel(
        sync_generation_id=new.generation_id, origin_device_id=local_device_id, last_sequence=0, updated_at_utc=now,
    ))
    session.add(SyncOriginStateModel(
        sync_generation_id=new.generation_id, origin_device_id=local_device_id,
        status=SyncOriginStreamStatus.ACTIVE.value, baseline_frontier_sequence=0, last_applied_contiguous_sequence=0,
        custody_contiguous_sequence=0, highest_seen_sequence=0, updated_at_utc=now,
    ))
    peers: set[str] = set()
    for pairing in session.scalars(select(SyncPairingModel).where(
        SyncPairingModel.sync_generation_id == old.generation_id,
        SyncPairingModel.status == SyncPairingStatus.ACTIVE.value,
    )):
        pairing.status = SyncPairingStatus.SUPERSEDED.value
        pairing.closed_at_utc = now
        peers.add(pairing.peer_id)
    meta = session.get(SyncDatasetMetadataModel, 1)
    meta.current_generation_id = new.generation_id
    meta.updated_at_utc = now
    session.flush()
    return new, len(records), sorted(peers)


def _csv_bytes(columns: tuple[str, ...], rows: list[list]) -> bytes:
    """CSV com ``;`` e BOM; o texto que viraria fórmula na planilha sai neutralizado.

    A-N13 (Inc 187): os chamadores já sanitizam (``readable_report``), mas a defesa fica também aqui.
    Só texto passa pelo sanitizador; números continuam números (``-3`` não vira ``'-3``). Texto já
    neutralizado começa com ``'`` e não é tocado de novo.
    """
    from coopera.application.export_service import _sanitize_spreadsheet_text

    def cell(value):
        return _sanitize_spreadsheet_text(value) if isinstance(value, str) else value

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow([cell(column) for column in columns])
    writer.writerows([[cell(value) for value in row] for row in rows])
    return buffer.getvalue().encode("utf-8-sig")


def write_csv_report(
    path: Path, columns: tuple[str, ...], rows: list[list], *, kind: str, reuse_identical: bool = False
) -> Path:
    """Planilha CSV (separador ``;``, UTF-8 com BOM), gravada por arquivo temporário; recusa sobrescrever.

    ``reuse_identical``: se já existe um arquivo com esse nome e conteúdo byte a byte igual ao que
    seria gravado, ele é aceito como está (nada é gravado). Serve para tentar de novo depois de uma
    queda que deixou a planilha pronta sem concluir a operação. Conteúdo diferente continua recusado.
    """
    from coopera.application.export_service import validate_safe_export_path
    from coopera.utils.atomic_io import safe_create_temp_file

    try:
        dest = validate_safe_export_path(path)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    content = _csv_bytes(columns, rows)
    if dest.exists():
        if reuse_identical and dest.is_file() and dest.read_bytes() == content:
            return dest
        raise ValidationError(f"Já existe um arquivo com esse nome. Escolha outro nome para {kind}.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = safe_create_temp_file(dest.parent, prefix=".coopera_rel_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dest


def write_discarded_report(path: Path, versions: list[DiscardedVersion], names: NameBook) -> Path:
    """Planilha legível das versões descartadas no recomeço, para relançar à mão (ver ``readable_report``)."""
    ordered = sorted(versions, key=lambda v: (v.event.origin_device_id, v.event.sequence, v.returned_by))
    # Recomeço interrompido por queda depois da planilha: a nova tentativa aceita a mesma planilha.
    return write_csv_report(path, ROTATION_COLUMNS, rotation_rows(names, ordered), kind="o relatório",
                            reuse_identical=True)
