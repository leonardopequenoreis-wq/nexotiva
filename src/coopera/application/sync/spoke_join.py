# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Adesão de estação nova por pacote autenticado com código de uso único.

Decisão do responsável pelo produto (4/12/2026, "Código de adesão"): o hub gera um código de
uso único, mostrado só na tela dele; o operador o digita na estação nova. Do código saem, por
derivação, a chave que autentica o pacote e as duas chaves direcionais do canal hub↔estação, de
modo que a adesão já deixa os dois lados pareados. Só biblioteca padrão (``hashlib.scrypt`` e
HMAC-SHA256). O código nunca é gravado em banco, arquivo ou auditoria.

Derivação (``derive_join_keys``)::

    mestre        = scrypt(código_normalizado, sal, n=2**14, r=8, p=1, 32 bytes)
    chave(rótulo) = HMAC-SHA256(mestre, DOMÍNIO || rótulo || 0x00 || hub || 0x00 || estação)

com os rótulos ``package``, ``hub->spoke`` e ``spoke->hub``. As identidades dos dois lados
entram na derivação: um pacote preparado para outra estação não autentica.

O pacote leva o retrato projetado das entidades sincronizáveis, as cabeças causais, a linhagem
de gerações, o hash canônico do retrato e a fronteira de cada origem (até onde os lançamentos já
estão no retrato). A estação nova só aceita se o hash recalculado depois da gravação coincidir,
e começa cada origem depois da fronteira, para não receber de novo o que já está no retrato.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
import zipfile
import zlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, literal, select, text
from sqlalchemy.orm import Session

from coopera.application.sync.activation_service import (
    SYNCABLE_ENTITY_MODELS,
    compute_canonical_dataset_state_hash,
)
from coopera.application.sync.bootstrap_service import (
    BootstrapValidationError,
    GenerationDescriptorDTO,
    has_any_local_business_records,
    validate_generation_ancestry,
)
from coopera.application.sync.contracts import jcs_canonical_bytes
from coopera.application.sync.hub_view import WAITING_STATUSES
from coopera.application.sync.inbox_service import SUPERSEDED_AT_HUB
from coopera.application.sync.keystore import SecureChannelKeyStoreProtocol
from coopera.application.sync.payload_crypto import (
    ENCRYPTION_FIELD,
    LEGACY_PLAINTEXT_MESSAGE,
    new_encryption_header,
    open_payload,
    seal_payload,
)
from coopera.application.sync.reconciliation_service import (
    ENTITY_MODEL_MAP,
    SyncReconciliationService,
    _coerce_column_value,
    validate_sale_ledger_snapshot_record,
    validate_sale_payment,
)
from coopera.application.sync.snapshot_links import check_links_at_the_end, require_complete_links
from coopera.domain.exceptions import SyncCausalError, SyncJoinReissueRequiredError, ValidationError
from coopera.domain.value_objects import (
    OOBVerificationMethod,
    SyncGenerationStatus,
    SyncInboxStatus,
    SyncOperation,
    SyncOriginStreamStatus,
    SyncPairingStatus,
    SyncPeerRole,
    SyncPeerStatus,
)
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SyncDatasetMetadataModel,
    SyncEntityHeadModel,
    SyncEventModel,
    SyncGenerationModel,
    SyncInboxEventModel,
    SyncOriginStateModel,
    SyncPairingModel,
    SyncPeerModel,
    SyncPeerStreamCheckpointModel,
    SyncSequenceCounterModel,
)

JOIN_PACKAGE_KIND = "SYNC_JOIN_V1"
# S02 (Inc 159): formato 2 = conteúdo cifrado com chave derivada do código; o 1 (texto claro) é recusado.
JOIN_FORMAT_VERSION = 2
LEGACY_JOIN_FORMAT_VERSION = 1
JOIN_PAYLOAD_FILENAME = "join.json"
JOIN_DOMAIN = b"COOPERA-SYNC-JOIN-V1\x00"
JOIN_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # base32 de Crockford (sem I, L, O, U)
JOIN_CODE_LENGTH = 20  # 100 bits
KDF_PARAMS = {"algorithm": "scrypt", "n": 2**14, "r": 8, "p": 1}
_DEVICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_CODE_TRANSLATION = str.maketrans({"O": "0", "I": "1", "L": "1"})


@dataclass(frozen=True)
class JoinKeys:
    package_key: bytes
    hub_to_spoke: bytes
    spoke_to_hub: bytes


@dataclass(frozen=True)
class JoinPackageIssuedDTO:
    join_id: str
    package_path: str
    join_code: str  # exibido uma única vez na tela do hub; nunca persistido
    spoke_device_id: str
    spoke_device_name: str
    sync_generation_id: str
    entities_count: int
    origin_frontiers: tuple[tuple[str, int], ...]
    # Pacote para a estação que já esteve pareada numa geração anterior (readesão com troca dos dados).
    is_rejoin: bool = False
    # Pacote anterior que deixou de valer e ainda está no disco, inalterado (para o operador apagar).
    superseded_package_path: str | None = None


@dataclass(frozen=True)
class JoinPreparationCheckDTO:
    """Conferência só de leitura antes de pedir nomes e arquivo (``SpokeJoinExporter.check``).

    ``known_name``: nome cadastrado, se a estação já é conhecida aqui. Com
    ``needs_reissue_confirmation``, há pacote anterior sem uso (código perdido) e a tela precisa
    da confirmação do operador; ``previous_join_id`` é a adesão que deixará de valer e
    ``previous_package_path``, onde o pacote dela ainda está (se conhecido e inalterado).
    """

    spoke_device_id: str
    known_name: str | None
    needs_reissue_confirmation: bool = False
    previous_join_id: str | None = None
    previous_package_path: str | None = None
    station_only: tuple[tuple[str, int], ...] = ()  # o que esta estação tem e a outra não vai ver


@dataclass(frozen=True)
class RejoinPreviewDTO:
    """Prévia, só de leitura, da readesão com troca dos dados (mostrada antes de pedir pastas)."""

    hub_device_id: str
    hub_device_name: str
    local_only_events: int  # lançamentos que só esta estação tem: vão para a planilha
    local_entities: int  # registros desta estação hoje: serão substituídos
    new_computer: bool = False  # a base veio de outro computador deste posto (X-01)
    replaced_hub: bool = False  # o pacote diz que a estação principal passou para outro computador (X-01)


@dataclass(frozen=True)
class JoinAcceptedDTO:
    join_id: str
    hub_device_id: str
    hub_device_name: str
    sync_generation_id: str
    entities_count: int
    origin_frontiers: tuple[tuple[str, int], ...]
    # Readesão com troca dos dados (estação de geração encerrada pelo recomeço).
    replaced_local_data: bool = False
    previous_generation_id: str | None = None
    backup_path: str | None = None
    report_path: str | None = None
    local_only_events: int = 0
    removed_records: int = 0
    new_computer: bool = False


def generate_join_code() -> str:
    """Código de 20 símbolos base32 (100 bits), exibido em 4 grupos de 5: ``XXXXX-XXXXX-...``."""
    raw = "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(JOIN_CODE_LENGTH))
    return "-".join(raw[i:i + 5] for i in range(0, JOIN_CODE_LENGTH, 5))


def normalize_join_code(code: str) -> str:
    """Aceita minúsculas, espaços e hífens; troca O→0 e I/L→1 (erros comuns de digitação)."""
    cleaned = re.sub(r"[\s-]", "", str(code or "")).upper().translate(_CODE_TRANSLATION)
    if len(cleaned) != JOIN_CODE_LENGTH or any(ch not in JOIN_CODE_ALPHABET for ch in cleaned):
        raise ValidationError(
            f"Código de adesão inválido: confira os {JOIN_CODE_LENGTH} caracteres mostrados na tela da estação principal."
        )
    return cleaned


def derive_join_keys(code: str, salt: bytes, hub_device_id: str, spoke_device_id: str) -> JoinKeys:
    """Deriva a chave do pacote e as chaves direcionais do canal (ver docstring do módulo)."""
    master = hashlib.scrypt(
        normalize_join_code(code).encode("ascii"), salt=salt,
        n=KDF_PARAMS["n"], r=KDF_PARAMS["r"], p=KDF_PARAMS["p"], maxmem=64 * 1024 * 1024, dklen=32,
    )

    def sub(label: bytes) -> bytes:
        info = JOIN_DOMAIN + label + b"\x00" + hub_device_id.encode() + b"\x00" + spoke_device_id.encode()
        return hmac.new(master, info, hashlib.sha256).digest()

    return JoinKeys(sub(b"package"), sub(b"hub->spoke"), sub(b"spoke->hub"))


def _package_hmac(key: bytes, manifest_core: dict[str, Any], payload: bytes) -> str:
    mac = hmac.new(key, JOIN_DOMAIN, hashlib.sha256)
    mac.update(jcs_canonical_bytes(manifest_core))
    mac.update(b"\x00")
    mac.update(payload)
    return mac.hexdigest()


def _transcript(manifest_core: dict[str, Any], package_key: bytes) -> tuple[str, str, str]:
    """Registro do pareamento por código: JSON, hash e assinatura HMAC (iguais nos dois lados)."""
    doc = {
        "method": "JOIN_CODE",
        "join_id": manifest_core["join_id"],
        "hub_device_id": manifest_core["hub_device_id"],
        "spoke_device_id": manifest_core["spoke_device_id"],
        "sync_generation_id": manifest_core["sync_generation_id"],
        "payload_sha256": manifest_core["payload_sha256"],
    }
    raw = jcs_canonical_bytes(doc)
    return (
        raw.decode("utf-8"),
        hashlib.sha256(raw).hexdigest(),
        hmac.new(package_key, JOIN_DOMAIN + b"transcript\x00" + raw, hashlib.sha256).hexdigest(),
    )


def _register_paired_peer(
    session: Session,
    keystore: SecureChannelKeyStoreProtocol,
    *,
    peer_id: str,
    device_name: str,
    role: str,
    generation_id: str,
    join_id: str,
    tx_key: bytes,
    rx_key: bytes,
    transcript: tuple[str, str, str],
    salt_hex: str,
    now: datetime,
) -> str:
    """Grava par e pareamento ACTIVE na transação corrente e guarda as chaves no keystore.

    DECISÃO (11/12/2026, responsável pelo produto: "C3-a"): o pareamento grava o método real,
    ``JOIN_CODE`` (código de adesão), que o banco aceita desde a migração 020; o mesmo método fica
    no ``transcript_json`` e na auditoria.

    A referência da chave é fixa por adesão (geração, ``join_id`` e lado desta estação), não pelo
    ``pairing_id``: depois de uma queda entre guardar a chave e confirmar a transação, a nova
    tentativa grava por cima do mesmo arquivo, com as mesmas chaves (derivadas só do código, do sal
    e das identidades), em vez de deixar um arquivo sem pareamento. Se outro pareamento já usa a
    referência, a adesão para antes de mexer no keystore.
    """
    key_ref = f"channel_key_{generation_id}_{join_id}_{'hub' if role == 'SPOKE' else 'spoke'}"
    if session.scalar(select(SyncPairingModel.pairing_id).where(SyncPairingModel.channel_key_ref == key_ref)):
        raise SyncCausalError(
            f"A chave desta adesão já pertence a outro pareamento ({key_ref}). Nada foi alterado."
        )
    peer = session.get(SyncPeerModel, peer_id)
    if peer is None:
        session.add(SyncPeerModel(
            peer_id=peer_id, device_name=device_name, role=role,
            public_identity_key=f"codigo-adesao:{join_id}", status=SyncPeerStatus.PAIRED.value,
            paired_at_utc=now, created_at_utc=now, updated_at_utc=now,
        ))
    else:  # par de geração anterior; revogado, só a Sede que voltou ao computador de antes (o chamador conferiu)
        peer.device_name, peer.role = device_name, role
        peer.public_identity_key = f"codigo-adesao:{join_id}"
        peer.status, peer.paired_at_utc, peer.updated_at_utc = SyncPeerStatus.PAIRED.value, now, now
        peer.revoked_at_utc = peer.revocation_reason = None
    session.flush()
    pairing_id = str(uuid.uuid4())
    transcript_json, transcript_hash, signature = transcript
    session.add(SyncPairingModel(
        pairing_id=pairing_id, peer_id=peer_id, sync_generation_id=generation_id, channel_epoch=1,
        status=SyncPairingStatus.ACTIVE.value, peer_ephemeral_key="codigo-adesao",
        transcript_json=transcript_json, transcript_hash=transcript_hash,
        local_transcript_signature=signature, peer_transcript_signature=signature,
        kdf_salt=salt_hex, kdf_version=1, oob_verification_method=OOBVerificationMethod.JOIN_CODE.value,
        oob_verified_at_utc=now, established_at_utc=now, closed_at_utc=None,
        channel_key_ref=key_ref, created_at_utc=now,
    ))
    session.flush()
    keystore.store_channel_keys(key_ref, tx_key, rx_key, metadata={"join_id": join_id, "method": "JOIN_CODE"})
    return key_ref


def _require_device_id(value: str, label: str) -> str:
    clean = str(value or "").strip()
    if not _DEVICE_ID_PATTERN.fullmatch(clean):
        raise ValidationError(f"{label} inválida: use até 64 letras, números, ponto, hífen ou sublinhado.")
    return clean


STATION_NAME_MAX_LENGTH = 128  # coluna sync_peers.device_name

# Pontuação que não deve sobrar solta no fim de um nome cortado
_LOOSE_TAIL = " ,;:-–—/(&."


def fit_station_name(name: str) -> str:
    """Nome que cabe como nome de estação (até 128 caracteres), sem partir palavra.

    Decisão do responsável pelo produto ("Cortar no último espaço", 6/12/2026), para a sugestão de
    "Preparar adesão de estação" a partir do nome da cooperativa (até 200 caracteres):
    - até 128 caracteres (sem os espaços das pontas), o nome fica como está;
    - acima disso, para no último espaço que cabe, sem espaço nem pontuação solta no fim
      (vírgula, ponto e vírgula, dois-pontos, hífen, travessão, barra, parêntese aberto, "&", ponto);
    - sem espaço nos primeiros 128 caracteres, corta em 128.
    O operador pode editar a sugestão antes de preparar o pacote.
    """
    clean = str(name or "").strip()
    if len(clean) <= STATION_NAME_MAX_LENGTH:
        return clean
    window = clean[: STATION_NAME_MAX_LENGTH + 1]  # o caractere seguinte diz se a última palavra coube
    space = window.rfind(" ")
    if space <= 0:
        return clean[:STATION_NAME_MAX_LENGTH]
    return window[:space].rstrip(_LOOSE_TAIL) or clean[:STATION_NAME_MAX_LENGTH]


def _require_name(value: str, label: str) -> str:
    clean = str(value or "").strip()
    if not clean or len(clean) > STATION_NAME_MAX_LENGTH:
        raise ValidationError(f"{label} é obrigatório (até {STATION_NAME_MAX_LENGTH} caracteres).")
    return clean


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _parse_dt(value: Any, label: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise ValidationError(f"Data inválida no pacote de adesão ({label}).") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _snapshot_heads(session: Session, generation_id: str) -> list[dict[str, Any]]:
    rows = session.scalars(select(SyncEntityHeadModel).where(
        SyncEntityHeadModel.sync_generation_id == generation_id
    ).order_by(SyncEntityHeadModel.entity_type, SyncEntityHeadModel.entity_id)).all()
    return [{
        "entity_type": row.entity_type, "entity_id": row.entity_id, "revision_kind": row.revision_kind,
        "sync_generation_id": row.sync_generation_id, "origin_device_id": row.origin_device_id,
        "event_id": row.event_id, "sequence": row.sequence, "entity_version": row.entity_version,
        "state_hash": row.state_hash,
    } for row in rows]


def _require_heads_match(entities: list[dict[str, Any]], heads: list[dict[str, Any]], message: str) -> None:
    """Cada entidade do retrato tem exatamente uma cabeça, com o mesmo hash de estado."""
    entity_hashes = {(rec["entity_type"], rec["entity_id"]): rec["state_hash"] for rec in entities}
    head_hashes = {(head["entity_type"], head["entity_id"]): head["state_hash"] for head in heads}
    if len(head_hashes) != len(heads) or entity_hashes != head_hashes:
        raise BootstrapValidationError(message)


def _ancestry(session: Session, generation: SyncGenerationModel) -> list[dict[str, Any]]:
    chain: list[SyncGenerationModel] = []
    current: SyncGenerationModel | None = generation
    seen: set[str] = set()
    while current is not None:
        if current.generation_id in seen:
            raise BootstrapValidationError("Linhagem de gerações local contém ciclo.")
        seen.add(current.generation_id)
        chain.append(current)
        current = session.get(SyncGenerationModel, current.parent_generation_id) if current.parent_generation_id else None
    return [{
        "generation_id": row.generation_id, "dataset_id": row.dataset_id,
        "parent_generation_id": row.parent_generation_id, "generation_number": row.generation_number,
        "status": row.status, "baseline_state_hash": row.baseline_state_hash,
        "activated_at_utc": _iso(row.activated_at_utc), "closed_at_utc": _iso(row.closed_at_utc),
        "closure_reason": row.closure_reason, "recovery_metadata_json": row.recovery_metadata_json,
    } for row in reversed(chain)]


def _previous_generation_knowledge(
    session: Session, spoke_id: str, generation: SyncGenerationModel,
) -> dict[str, Any] | None:
    """Para estação de geração anterior (readesão com dados): o que esta base tinha naquela geração.

    Lista (sequência, id do lançamento) por origem, do histórico próprio e dos recebidos aplicados
    na geração em que a estação esteve pareada por último. Com isso a estação descobre, sem enviar
    nada, o que só ela tinha. ``None`` se a estação nunca foi pareada numa geração anterior.
    """
    ancestors: set[str] = set()
    parent_id = generation.parent_generation_id
    while parent_id and parent_id not in ancestors:
        ancestors.add(parent_id)
        parent = session.get(SyncGenerationModel, parent_id)
        parent_id = parent.parent_generation_id if parent else None
    if not ancestors:
        return None
    pairing = session.scalars(select(SyncPairingModel).where(
        SyncPairingModel.peer_id == spoke_id, SyncPairingModel.sync_generation_id.in_(ancestors),
    ).order_by(SyncPairingModel.created_at_utc.desc())).first()
    if pairing is None:
        return None
    gen_id = pairing.sync_generation_id
    known: dict[str, list[list[Any]]] = {}
    rows = list(session.execute(select(SyncEventModel.origin_device_id, SyncEventModel.sequence, SyncEventModel.event_id)
                                .where(SyncEventModel.sync_generation_id == gen_id, SyncEventModel.protocol_version == 1)))
    rows += list(session.execute(select(
        SyncInboxEventModel.origin_device_id, SyncInboxEventModel.sequence, SyncInboxEventModel.event_id,
    ).where(SyncInboxEventModel.sync_generation_id == gen_id,
            SyncInboxEventModel.status == SyncInboxStatus.APPLIED.value)))
    for origin, sequence, event_id in rows:
        known.setdefault(origin, []).append([int(sequence), event_id])
    return {"generation_id": gen_id, "known_events": {origin: sorted(items) for origin, items in sorted(known.items())}}


# Situação, na Sede, de cada lançamento que ela guarda (``_held_events``).
_HELD_STATES = _HELD_REFUSED, _HELD_DECIDED, _HELD_WAITING = 0, 1, 2
_HELD_BY_STATUS = {
    SyncInboxStatus.REJECTED.value: _HELD_REFUSED,
    SyncInboxStatus.APPLIED.value: _HELD_DECIDED,
    SyncInboxStatus.SUPERSEDED.value: _HELD_DECIDED,
}


_NEW_IDENTITY = (
    "Se é um posto que voltou de uma cópia de segurança, use nele “Readesão com troca dos dados” e peça uma "
    "identidade nova; depois, prepare aqui a adesão com ela."
)


def _held_events(session: Session) -> dict[str, dict[str, list[list[Any]]]]:
    """Por geração e origem, ``[sequência, id, situação]`` de cada lançamento que esta base teve.

    Vai em todo pacote de adesão (27/12/2026). Fronteira e comprovante não dizem o que a Sede tem: ela pode ter
    voltado a uma cópia mais antiga e usado o mesmo número em outro lançamento. O identificador diz.

    Um posto pode tomar o lugar da Sede perdida, e ele recebeu os registros num retrato, sem os lançamentos. Por isso
    a lista que a Sede informou na última adesão dele fica guardada (``HUB_KNOWLEDGE``) e vale para tudo o que houve
    até ali, no lugar do que o histórico desta base diz: os dados de antes foram trocados pelos dela. Depois da
    adesão, valem os lançamentos daqui.
    """
    known = _last_hub_knowledge(session)
    held: dict[str, dict[str, dict[str, list[Any]]]] = {}
    if known:
        for generation_id, origins in known["held_events"].items():
            for origin, items in origins.items():
                held.setdefault(generation_id, {})[origin] = {item[1]: item for item in items}
    after: dict[str, bool] = {}  # gerações nascidas depois da adesão

    def counts(generation_id: str, origin: str, sequence: int, *, own: bool) -> bool:
        if not known:
            return True
        if generation_id == known["generation_id"]:
            return origin == known["device_id"] if own else sequence > known["origin_frontiers"].get(origin, 0)
        if generation_id not in after:
            after[generation_id] = known["generation_id"] in _lineage(session, generation_id)
        return after[generation_id]

    journal = select(
        SyncEventModel.sync_generation_id, SyncEventModel.origin_device_id, SyncEventModel.sequence,
        SyncEventModel.event_id, literal(SyncInboxStatus.APPLIED.value), literal(None),
    ).where(SyncEventModel.protocol_version == 1)
    inbox = select(
        SyncInboxEventModel.sync_generation_id, SyncInboxEventModel.origin_device_id, SyncInboxEventModel.sequence,
        SyncInboxEventModel.event_id, SyncInboxEventModel.status, SyncInboxEventModel.rejection_code,
    )
    for query in (journal, inbox):
        for generation_id, origin, sequence, event_id, status, code in session.execute(query):
            if counts(generation_id, origin, int(sequence), own=query is journal):
                held.setdefault(generation_id, {}).setdefault(origin, {})[event_id] = [
                    int(sequence), event_id,
                    # Substituído na Sede: aqui não entrou porque a versão seguinte, já decidida lá, veio junto.
                    _HELD_DECIDED if code == SUPERSEDED_AT_HUB else _HELD_BY_STATUS.get(status, _HELD_WAITING)]
    return {generation_id: {origin: list(items.values()) for origin, items in origins.items()}
            for generation_id, origins in held.items()}


HUB_KNOWLEDGE = "hub_knowledge"  # na auditoria da adesão: compactado, e fora da tela (``AuditService``)


def _pack_hub_knowledge(data: dict[str, Any]) -> dict[str, Any]:
    """O que a Sede informou que tem, para a auditoria da adesão. Pacote de versão anterior não informa."""
    held = data.get("held_events")
    if not isinstance(held, dict):
        return {}
    for origins in held.values():
        _read_held(origins)  # confere o formato antes de guardar
    raw = json.dumps({"held_events": held, "snapshot_frontiers": _read_snapshot_frontiers(
        data.get("snapshot_frontiers", {}))}, separators=(",", ":")).encode("utf-8")
    return {HUB_KNOWLEDGE: base64.b64encode(zlib.compress(raw, 9)).decode("ascii")}


def _last_hub_knowledge(session: Session) -> dict[str, Any] | None:
    """O que a Sede informou na última adesão aceita aqui; ``None`` se não houve, ou se foi numa versão anterior.

    A última é pela ordem de gravação, e não pela data: o relógio do posto pode estar atrasado.
    """
    for raw in session.scalars(select(AuditLogModel.details_json).where(
        AuditLogModel.entity_name == SPOKE_JOIN_AUDIT_ENTITY,
    ).order_by(text("audit_logs.rowid DESC"))):
        try:
            details = json.loads(raw or "")
        except ValueError:
            continue
        if not isinstance(details, dict) or details.get("event") != "JOIN_PACKAGE_ACCEPTED":
            continue
        if not details.get(HUB_KNOWLEDGE):
            return None
        try:
            return {**json.loads(zlib.decompress(base64.b64decode(details[HUB_KNOWLEDGE], validate=True))),
                    "generation_id": details["generation_id"], "device_id": details["spoke_device_id"],
                    "origin_frontiers": details["origin_frontiers"]}
        except (ValueError, KeyError, TypeError, zlib.error) as exc:
            raise BootstrapValidationError(
                "A lista de lançamentos guardada na última adesão deste computador está danificada, e sem ela a "
                "planilha dos outros postos sairia errada. Nada foi alterado. Confira o banco de dados e, se for o "
                "caso, restaure o último backup conferido."
            ) from exc
    return None


def _snapshot_frontiers(session: Session) -> dict[str, dict[str, int]]:
    """Por geração e origem, até que número esta base recebeu tudo num retrato e não sabe dizer os lançamentos.

    Só acontece se ela aderiu numa versão que não informava a lista. Sem isto, a planilha dos outros postos mandaria
    lançar de novo o que ela já tem.
    """
    known = _last_hub_knowledge(session)
    if known:
        return known["snapshot_frontiers"]
    found: dict[str, dict[str, int]] = {}
    for generation_id, origin, frontier in session.execute(select(
        SyncOriginStateModel.sync_generation_id, SyncOriginStateModel.origin_device_id,
        SyncOriginStateModel.baseline_frontier_sequence,
    ).where(SyncOriginStateModel.baseline_frontier_sequence > 0)):
        found.setdefault(generation_id, {})[origin] = int(frontier)
    return found


SPOKE_JOIN_AUDIT_ENTITY = "SyncSpokeJoin"  # o mesmo nome que o serviço de sincronização usa na auditoria
JOIN_PAIRING_MARK = "codigo-adesao"


def _package_file_if_unchanged(issued: dict[str, Any]) -> str | None:
    """Caminho do pacote emitido, se o arquivo ainda está lá com o mesmo conteúdo; senão ``None``.

    Só para avisar o operador onde está o pacote que deixou de valer: o programa não apaga
    arquivos sozinho. Confere a impressão SHA-256 registrada para nunca apontar outro arquivo com o
    mesmo nome. Pacotes emitidos antes do incremento 63 não têm o caminho registrado.
    """
    path, expected = issued.get("package_path"), issued.get("package_sha256")
    if not isinstance(path, str) or not isinstance(expected, str):
        return None
    try:
        content = Path(path).read_bytes()
    except OSError:
        return None
    return path if hashlib.sha256(content).hexdigest() == expected else None


def _join_package_pairing(
    session: Session, spoke_id: str, gen_id: str,
) -> tuple[SyncPairingModel, str, dict[str, Any]] | None:
    """Pareamento ativo com a estação, criado por pacote de adesão registrado aqui.

    Devolve ``(pareamento, join_id, detalhes do registro JOIN_PACKAGE_ISSUED)`` se: há um único
    pareamento ACTIVE da estação nesta geração e os demais foram substituídos (SUPERSEDED); ele tem
    a marca e a referência de chave de uma adesão por código; e existe o registro de pacote emitido
    para essa adesão, para a mesma estação e geração, com as fronteiras do pacote. Senão, ``None``.
    """
    pairings = session.scalars(select(SyncPairingModel).where(
        SyncPairingModel.peer_id == spoke_id, SyncPairingModel.sync_generation_id == gen_id)).all()
    active = [p for p in pairings if p.status == SyncPairingStatus.ACTIVE.value]
    if len(active) != 1 or any(p.status not in (SyncPairingStatus.ACTIVE.value, SyncPairingStatus.SUPERSEDED.value)
                               for p in pairings):
        return None
    pairing = active[0]
    match = re.fullmatch(rf"channel_key_{re.escape(gen_id)}_([0-9a-f-]{{36}})_hub", pairing.channel_key_ref or "")
    if pairing.peer_ephemeral_key != JOIN_PAIRING_MARK or match is None or pairing.established_at_utc is None:
        return None
    join_id = match.group(1)
    for row in session.scalars(select(AuditLogModel).where(
            AuditLogModel.entity_name == SPOKE_JOIN_AUDIT_ENTITY, AuditLogModel.entity_id == join_id)):
        try:
            details = json.loads(row.details_json or "")
        except ValueError:
            continue
        if (isinstance(details, dict) and details.get("event") == "JOIN_PACKAGE_ISSUED"
                and details.get("spoke_device_id") == spoke_id and details.get("generation_id") == gen_id
                and isinstance(details.get("origin_frontiers"), dict)):
            return pairing, join_id, details
    return None


def _exchanged_since_join(
    session: Session, spoke_id: str, gen_id: str, pairing: SyncPairingModel, frontiers: dict[str, Any],
) -> bool:
    """Houve alguma troca com a estação depois do pacote de adesão?

    Sim se algum ponto de controle de entrega para ela não está como o pacote deixou (outra
    fronteira enviada ou confirmada, origem a mais ou a menos, ou horário posterior ao pacote: um
    comprovante que não avança nada ainda muda o horário), ou se algum registro de auditoria
    posterior ao pacote, fora os da própria adesão, menciona a estação (ex.: evidência de
    recuperação). Lançamentos dela são conferidos à parte.

    Decisão do responsável pelo produto em 7/12/2026 (B7, "Manter rigoroso"): qualquer troca depois
    do pacote, inclusive só uma entrega para ela que ela nunca confirmou, conta como uso do pacote.
    Esta estação não sabe se a outra chegou a ler a entrega; na dúvida, outro pacote é recusado e o
    caminho é revogar o dispositivo e reinstalar.
    """
    since = pairing.established_at_utc
    checkpoints = session.scalars(select(SyncPeerStreamCheckpointModel).where(
        SyncPeerStreamCheckpointModel.peer_id == spoke_id,
        SyncPeerStreamCheckpointModel.sync_generation_id == gen_id)).all()
    if {cp.origin_device_id for cp in checkpoints} != set(frontiers):
        return True
    for cp in checkpoints:
        frontier = frontiers[cp.origin_device_id]
        if (cp.last_sent_sequence != frontier or cp.last_acknowledged_custody_sequence != frontier
                or cp.updated_at_utc > since):
            return True
    later = session.scalars(select(AuditLogModel.id).where(
        AuditLogModel.timestamp > since, AuditLogModel.entity_name != SPOKE_JOIN_AUDIT_ENTITY,
        AuditLogModel.details_json.contains(json.dumps(spoke_id), autoescape=True)).limit(1)).first()
    return later is not None


class SpokeJoinExporter:
    """Lado do hub: prepara o pacote de adesão e já registra a estação como par pareado."""

    def __init__(self, session: Session, keystore: SecureChannelKeyStoreProtocol):
        self.session = session
        self.keystore = keystore
        # Efeitos fora do banco, para o chamador desfazer se a transação não for confirmada.
        self.written_path: Path | None = None
        self.stored_key_ref: str | None = None
        # Chave do pareamento substituído (pacote sem uso): o chamador apaga só depois de confirmar.
        self.superseded_key_ref: str | None = None

    def discard_side_effects(self) -> None:
        if self.written_path is not None:
            self.written_path.unlink(missing_ok=True)
        if self.stored_key_ref:
            self.keystore.delete_channel_keys(self.stored_key_ref)

    def check(self, *, hub_device_id: str, spoke_device_id: str) -> JoinPreparationCheckDTO:
        """Só leitura: as recusas por estação que ``issue`` faria, antes de pedir nomes e arquivo.

        Levanta as mesmas recusas (identidade inválida ou deste computador, sincronização inativa,
        dispositivo revogado, estação que já trocou dados ou cujo pareamento não veio de pacote
        registrado, identidade com lançamentos). Pacote anterior sem uso não é recusa: o resultado
        pede a confirmação do operador. Não grava nada; a conferência definitiva continua em
        ``issue``, na hora de gravar, porque o estado pode mudar entre uma e outra.
        """
        spoke_id = _require_device_id(spoke_device_id, "Identidade da estação nova")
        try:
            _meta, _generation, known, _replaced = self._station_checks(hub_device_id, spoke_id, False)
        except SyncJoinReissueRequiredError as asked:
            return JoinPreparationCheckDTO(
                spoke_device_id=spoke_id, known_name=asked.station_name, needs_reissue_confirmation=True,
                previous_join_id=asked.previous_join_id, previous_package_path=asked.previous_package_path,
            )
        return JoinPreparationCheckDTO(spoke_device_id=spoke_id, known_name=known.device_name if known else None)

    def _station_checks(
        self, hub_device_id: str, spoke_id: str, replace_unused_join: bool,
    ) -> tuple[SyncDatasetMetadataModel, SyncGenerationModel, SyncPeerModel | None,
               tuple[SyncPairingModel, str, dict[str, Any]] | None]:
        """Recusas por estação, comuns a ``issue`` e ``check`` (só leitura).

        Devolve metadados, geração ativa, par conhecido (ou ``None``) e o pareamento a substituir
        com a adesão anterior e o registro do pacote dela (só com ``replace_unused_join``).
        """
        session = self.session
        if spoke_id == hub_device_id:
            raise ValidationError("A identidade informada é a deste computador. Informe a da estação nova.")
        meta = session.get(SyncDatasetMetadataModel, 1)
        generation = session.get(SyncGenerationModel, meta.current_generation_id) if meta and meta.current_generation_id else None
        if generation is None or generation.status != SyncGenerationStatus.ACTIVE.value:
            raise SyncCausalError(
                "A sincronização desta base não está ativa (ou está bloqueada para recuperação). "
                "Não é possível preparar adesão agora."
            )
        gen_id = generation.generation_id
        # 25/12/2026: só a Sede repassa o que recebe. Os lançamentos de quem entrasse por um posto parariam
        # nele, sem aviso. O posto que revogou a Sede perdida não tem mais pareamento ativo com ela e pode.
        # Sem a chave do canal (RECOVERY_REQUIRED) ele continua sendo um posto.
        hub_name = session.scalar(select(SyncPeerModel.device_name).join(
            SyncPairingModel, SyncPairingModel.peer_id == SyncPeerModel.peer_id,
        ).where(
            SyncPeerModel.role == SyncPeerRole.HUB.value, SyncPairingModel.sync_generation_id == gen_id,
            SyncPairingModel.status.in_((SyncPairingStatus.ACTIVE.value, SyncPairingStatus.RECOVERY_REQUIRED.value)),
        ).limit(1))
        if hub_name is not None:
            raise SyncCausalError(
                f"Esta estação sincroniza com «{hub_name}». Prepare a adesão lá: só a estação principal repassa "
                "os lançamentos de uma estação às outras."
            )
        known = session.get(SyncPeerModel, spoke_id)
        if known is not None and known.status == SyncPeerStatus.REVOKED.value:
            raise SyncCausalError(
                f"O dispositivo {spoke_id} foi revogado e não pode voltar com a mesma identidade. "
                f"{_NEW_IDENTITY} Numa instalação sem dados, reinstale o sistema."
            )
        used = any(session.scalar(select(func.count()).select_from(model).where(
            model.sync_generation_id == gen_id, model.origin_device_id == spoke_id)) for model in (
            SyncSequenceCounterModel, SyncOriginStateModel, SyncEventModel, SyncInboxEventModel))
        replaced: tuple[SyncPairingModel, str, dict[str, Any]] | None = None
        if known is not None and session.scalar(select(func.count()).select_from(SyncPairingModel).where(
                SyncPairingModel.peer_id == spoke_id, SyncPairingModel.sync_generation_id == gen_id)):
            name = known.device_name
            found = _join_package_pairing(session, spoke_id, gen_id)
            if found is None:
                raise SyncCausalError(
                    f"A estação «{name}» já está pareada com esta estação, e esse pareamento não foi feito "
                    "por um pacote de adesão registrado aqui. Não é possível preparar outro pacote para ela. "
                    "Nada foi alterado. Se ela precisa sair da sincronização, use “Revogar dispositivo”."
                )
            pairing, previous_join_id, issued = found
            if used or _exchanged_since_join(session, spoke_id, gen_id, pairing, issued["origin_frontiers"]):
                raise SyncCausalError(
                    f"A estação «{name}» já está pareada com esta estação e já trocou pacotes, comprovantes "
                    "ou lançamentos com ela. Não é possível preparar outro pacote de adesão para ela. "
                    f"Nada foi alterado. {_NEW_IDENTITY} Se ela precisa sair da sincronização, use “Revogar "
                    "dispositivo”."
                )
            if not replace_unused_join:
                raise SyncJoinReissueRequiredError(
                    f"Já foi preparado um pacote de adesão para «{name}», e esta estação ainda não recebeu "
                    "nada dela. Se o código daquele pacote se perdeu, é possível preparar outro; o pacote "
                    "anterior deixa de valer.",
                    station_name=name, previous_join_id=previous_join_id,
                    previous_package_path=_package_file_if_unchanged(issued),
                )
            replaced = (pairing, previous_join_id, issued)
        # Dispositivo de uma geração anterior (recomeço depois de divergência): adere de novo.
        elif used:
            raise SyncCausalError(
                f"A identidade {spoke_id} já fez lançamentos nesta sincronização e não pode aderir como estação nova. "
                f"{_NEW_IDENTITY}"
            )
        return meta, generation, known, replaced

    def issue(
        self,
        *,
        hub_device_id: str,
        hub_device_name: str,
        spoke_device_id: str,
        spoke_device_name: str,
        output_path: Path,
        audit: Any,
        replace_unused_join: bool = False,
    ) -> JoinPackageIssuedDTO:
        """Chamar com o bloqueio de escrita já adquirido; o chamador confirma ou desfaz a transação.

        Recusa (nada é gravado) se: a sincronização não estiver ativa; a identidade da estação for
        a deste computador, for de dispositivo revogado ou já tiver lançamentos nesta geração; a
        numeração própria estiver incoerente; o retrato não tiver uma cabeça por entidade com o
        mesmo hash; alguma origem estiver suspensa. Dispositivo pareado só numa geração anterior
        (recomeço) pode aderir de novo: o pacote leva o que esta base tinha da geração anterior
        dele, para a readesão com troca dos dados.

        Estação já pareada nesta geração (decisão do responsável pelo produto, 5/12/2026, código
        perdido): se o pareamento veio de um pacote de adesão registrado aqui e nada foi trocado
        com ela depois (``_exchanged_since_join``), sem ``replace_unused_join`` levanta
        ``SyncJoinReissueRequiredError`` para a tela pedir confirmação; com ele, o pareamento
        anterior é encerrado (SUPERSEDED, com auditoria ``JOIN_PACKAGE_REISSUED``) na mesma
        transação, e a chave dele fica em ``superseded_key_ref`` para o chamador apagar depois de
        confirmar. Nos demais casos, recusa com o nome da estação.
        """
        session = self.session
        spoke_id = _require_device_id(spoke_device_id, "Identidade da estação nova")
        spoke_name = _require_name(spoke_device_name, "O nome da estação nova")
        hub_name = _require_name(hub_device_name, "O nome desta estação")
        meta, generation, known, replaced = self._station_checks(hub_device_id, spoke_id, replace_unused_join)
        gen_id = generation.generation_id
        counter = session.scalar(select(SyncSequenceCounterModel.last_sequence).where(
            SyncSequenceCounterModel.sync_generation_id == gen_id,
            SyncSequenceCounterModel.origin_device_id == hub_device_id))
        journal_max = session.scalar(select(func.max(SyncEventModel.sequence)).where(
            SyncEventModel.sync_generation_id == gen_id, SyncEventModel.origin_device_id == hub_device_id,
            SyncEventModel.protocol_version == 1)) or 0
        states = session.scalars(select(SyncOriginStateModel).where(
            SyncOriginStateModel.sync_generation_id == gen_id)).all()
        own_state = next((state for state in states if state.origin_device_id == hub_device_id), None)
        if counter is None or own_state is None or counter < journal_max or (
                own_state.last_applied_contiguous_sequence != counter):
            raise SyncCausalError(
                "A numeração deste computador está inconsistente. Não é possível preparar adesão. "
                "Procure o responsável técnico."
            )
        if any(state.status != SyncOriginStreamStatus.ACTIVE.value for state in states):
            raise SyncCausalError("Há origem de lançamentos suspensa nesta base. Resolva antes de preparar adesão.")
        frontiers = {state.origin_device_id: state.last_applied_contiguous_sequence for state in states}
        frontiers[hub_device_id] = counter
        previous = _previous_generation_knowledge(session, spoke_id, generation) if known is not None else None

        snapshot_hash, records = compute_canonical_dataset_state_hash(session)
        heads = _snapshot_heads(session, gen_id)
        _require_heads_match(
            records, heads, "As cabeças de sincronização desta base não conferem com os registros. "
                            "Não é possível preparar adesão; procure o responsável técnico.")
        payload = json.dumps({
            "dataset_id": meta.dataset_id,
            "current_generation_id": gen_id,
            "generation_ancestry": _ancestry(session, generation),
            "snapshot_state_hash": snapshot_hash,
            "entities": [{"entity_type": rec["entity_type"], "entity_id": rec["entity_id"],
                          "payload": rec["projected_payload"]} for rec in records],
            "heads": heads,
            "origin_frontiers": dict(sorted(frontiers.items())),
            "previous_generation": previous,
            "held_events": _held_events(session),
            "snapshot_frontiers": _snapshot_frontiers(session),
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")

        join_id = str(uuid.uuid4())
        code = generate_join_code()
        salt = secrets.token_bytes(16)
        keys = derive_join_keys(code, salt, hub_device_id, spoke_id)
        now = datetime.now(UTC)
        manifest_core = {
            "format_version": JOIN_FORMAT_VERSION, "package_kind": JOIN_PACKAGE_KIND, "join_id": join_id,
            "dataset_id": meta.dataset_id, "sync_generation_id": gen_id,
            "hub_device_id": hub_device_id, "hub_device_name": hub_name,
            "spoke_device_id": spoke_id, "spoke_device_name": spoke_name,
            "kdf": {**KDF_PARAMS, "salt_hex": salt.hex()},
            "payload_filename": JOIN_PAYLOAD_FILENAME,
            "created_at_utc": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            ENCRYPTION_FIELD: new_encryption_header(),
        }
        # S02 (Inc 159): o cadastro inteiro vai cifrado; resumo e HMAC são sobre o texto cifrado.
        payload = seal_payload(keys.package_key, manifest_core, payload)
        manifest_core["payload_sha256"] = hashlib.sha256(payload).hexdigest()
        manifest = {**manifest_core, "hmac_sha256": _package_hmac(keys.package_key, manifest_core, payload)}

        dest = _write_zip(output_path, manifest, payload)
        self.written_path = dest
        try:
            if replaced is not None:
                old_pairing, previous_join_id, _previous_issued = replaced
                old_pairing.status = SyncPairingStatus.SUPERSEDED.value
                old_pairing.closed_at_utc = now
                session.flush()
                audit(join_id, {
                    "event": "JOIN_PACKAGE_REISSUED", "join_id": join_id, "generation_id": gen_id,
                    "spoke_device_id": spoke_id, "spoke_device_name": spoke_name,
                    "previous_join_id": previous_join_id, "previous_pairing_id": old_pairing.pairing_id,
                    "reason": "CODIGO_PERDIDO",
                })
            self.stored_key_ref = _register_paired_peer(
                session, self.keystore, peer_id=spoke_id, device_name=spoke_name, role="SPOKE",
                generation_id=gen_id, join_id=join_id, tx_key=keys.hub_to_spoke, rx_key=keys.spoke_to_hub,
                transcript=_transcript(manifest_core, keys.package_key), salt_hex=salt.hex(), now=now,
            )
            for origin, frontier in frontiers.items():
                # Pode existir de uma exportação recusada antes da adesão (par de geração anterior):
                # sem pareamento, nada foi entregue; o retrato passa a ser a fronteira de entrega.
                checkpoint = session.get(SyncPeerStreamCheckpointModel, (spoke_id, gen_id, origin))
                if checkpoint is None:
                    session.add(SyncPeerStreamCheckpointModel(
                        peer_id=spoke_id, sync_generation_id=gen_id, origin_device_id=origin,
                        last_acknowledged_custody_sequence=frontier, last_sent_sequence=frontier,
                        updated_at_utc=now,
                    ))
                else:
                    checkpoint.last_sent_sequence = frontier
                    checkpoint.last_acknowledged_custody_sequence = frontier
                    checkpoint.updated_at_utc = now
            audit(join_id, {
                "event": "JOIN_PACKAGE_ISSUED", "join_id": join_id, "generation_id": gen_id,
                "spoke_device_id": spoke_id, "spoke_device_name": spoke_name, "hub_device_name": hub_name,
                "entities_count": len(records), "snapshot_state_hash": snapshot_hash,
                "origin_frontiers": dict(sorted(frontiers.items())),
                "previous_generation_id": previous["generation_id"] if previous else None,
                "package_sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                # Para dizer onde ele está se um dia deixar de valer (incremento 63).
                "package_path": str(dest),
            })
            session.flush()
        except Exception:
            self.discard_side_effects()
            raise
        superseded_path = None
        if replaced is not None:
            self.superseded_key_ref = replaced[0].channel_key_ref
            superseded_path = _package_file_if_unchanged(replaced[2])
        return JoinPackageIssuedDTO(
            join_id=join_id, package_path=str(dest), join_code=code, spoke_device_id=spoke_id,
            spoke_device_name=spoke_name, sync_generation_id=gen_id, entities_count=len(records),
            origin_frontiers=tuple(sorted(frontiers.items())), is_rejoin=previous is not None,
            superseded_package_path=superseded_path,
        )


def _write_zip(output_path: Path, manifest: dict[str, Any], payload: bytes) -> Path:
    from coopera.application.export_service import validate_safe_export_path
    from coopera.infrastructure.sync.package_transport import _validate_safe_package_path
    from coopera.utils.atomic_io import safe_create_temp_file

    _validate_safe_package_path(output_path)
    try:
        dest = validate_safe_export_path(output_path)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if dest.exists():
        raise ValidationError("Já existe um arquivo com esse nome. Escolha outro nome para o pacote de adesão.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = safe_create_temp_file(dest.parent, prefix=".coopera_join_", suffix=".tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_name, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", jcs_canonical_bytes(manifest))
            zf.writestr(JOIN_PAYLOAD_FILENAME, payload)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dest


def read_join_package(package_path: Path | str) -> tuple[dict[str, Any], bytes]:
    """Lê manifesto e conteúdo com os mesmos limites dos pacotes de sincronização (não autentica)."""
    from coopera.infrastructure.sync.package_transport import (
        MAX_MANIFEST_BYTES,
        MAX_PACKAGE_ARCHIVE_BYTES,
        MAX_PACKAGE_UNCOMPRESSED_BYTES,
        _load_package_json,
        _read_zip_member_bounded,
        _validate_safe_package_path,
        _validate_zip_member_name,
    )
    from coopera.infrastructure.zip_layout import ZipBudgetError, open_bounded_zip

    src = _validate_safe_package_path(package_path)
    if not src.is_file():
        raise ValidationError(f"Pacote de adesão não encontrado: {src}")
    try:
        with open_bounded_zip(src, MAX_PACKAGE_ARCHIVE_BYTES) as zf:
            infos = zf.infolist()
            names = [info.filename for info in infos]
            for info in infos:
                _validate_zip_member_name(info.filename)
            if sorted(names) != sorted({"manifest.json", JOIN_PAYLOAD_FILENAME}) or len(names) != 2:
                raise ValidationError("Arquivo não é um pacote de adesão do Nexotiva.")
            if sum(info.file_size for info in infos) > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                raise ValidationError("Pacote de adesão excede o limite de tamanho.")
            manifest_raw = _read_zip_member_bounded(zf, "manifest.json", MAX_MANIFEST_BYTES)
            payload = _read_zip_member_bounded(zf, JOIN_PAYLOAD_FILENAME, MAX_PACKAGE_UNCOMPRESSED_BYTES)
    except ZipBudgetError as exc:
        raise ValidationError(str(exc)) from exc
    except zipfile.BadZipFile as exc:
        raise ValidationError("Pacote de adesão corrompido ou não é um ZIP válido.") from exc
    except (zlib.error, EOFError) as exc:
        raise ValidationError("Pacote de adesão corrompido: conteúdo compactado ilegível.") from exc
    return _load_package_json(manifest_raw, "Manifesto de adesão"), payload


def _parse_join_payload(
    manifest: dict[str, Any], payload: bytes, local_device_id: str,
) -> tuple[dict[str, Any], list[GenerationDescriptorDTO], dict[str, int]]:
    """Lê e valida o conteúdo autenticado: correspondência com o manifesto, fronteiras e linhagem."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # N10 (Inc 169): aninhado demais
        raise ValidationError("Conteúdo do pacote de adesão ilegível.") from exc
    if not isinstance(data, dict) or data.get("dataset_id") != manifest["dataset_id"] or (
            data.get("current_generation_id") != manifest["sync_generation_id"]):
        raise ValidationError("Conteúdo do pacote de adesão não corresponde ao manifesto.")
    gen_id = manifest["sync_generation_id"]
    hub_id = manifest["hub_device_id"]
    frontiers = data.get("origin_frontiers")
    if not isinstance(frontiers, dict) or hub_id not in frontiers or local_device_id in frontiers or any(
            type(value) is not int or value < 0 or not _DEVICE_ID_PATTERN.fullmatch(str(origin))
            for origin, value in frontiers.items()):
        raise ValidationError("Fronteiras de origem inválidas no pacote de adesão.")
    ancestry = [GenerationDescriptorDTO(
        generation_id=item["generation_id"], dataset_id=item["dataset_id"],
        parent_generation_id=item.get("parent_generation_id"), generation_number=int(item["generation_number"]),
        status=item["status"], baseline_state_hash=item["baseline_state_hash"],
        activated_at_utc=_parse_dt(item["activated_at_utc"], "geração"),
        closed_at_utc=_parse_dt(item.get("closed_at_utc"), "geração"), closure_reason=item.get("closure_reason"),
        recovery_metadata_json=item.get("recovery_metadata_json"),
    ) for item in data.get("generation_ancestry") or []]
    validate_generation_ancestry(ancestry, manifest["dataset_id"], gen_id)
    return data, ancestry, frontiers


HUB_REPLACED = "COMPUTADOR_SUBSTITUIDO"  # motivo da revogação da Sede que deu lugar a outra na readesão
LOCAL_ONLY_MISSING = "NAO_CHEGOU_A_PRINCIPAL"
LOCAL_ONLY_OTHER_VERSION = "PRINCIPAL_TEM_OUTRA_VERSAO"
LOCAL_ONLY_REFUSED = "NAO_VALE_NA_PRINCIPAL"
LOCAL_ONLY_WAITING = "ESPERA_DECISAO_NA_PRINCIPAL"
LOCAL_ONLY_WAITED_HERE = "ESPERAVA_DECISAO_AQUI"
LOCAL_ONLY_NOT_VALID_HERE = "NAO_VALIA_AQUI"
LOCAL_ONLY_RECORD = "REGISTRO_NAO_ESTA_NA_PRINCIPAL"


@dataclass(frozen=True)
class LocalOnlyEvent:
    """O que esta estação tem e não vale na principal; ``situation`` diz por quê.

    Quase sempre é um lançamento. Um registro sem lançamento correspondente (``LOCAL_ONLY_RECORD``) sai com a
    sequência 0 e sem ``event_id``.
    """

    situation: str
    origin_device_id: str
    sequence: int
    event_id: str
    entity_type: str
    entity_id: str
    operation: str
    created_at_utc: str
    payload_json: str


@dataclass(frozen=True)
class RejoinPlan:
    previous_generation_id: str
    local_only: tuple[LocalOnlyEvent, ...]
    fingerprint: str
    local_entities: int
    new_computer: bool = False
    replaced_hubs: tuple[str, ...] = ()  # Sedes conhecidas aqui que dão lugar à do pacote
    held_ids: frozenset[str] = frozenset()  # lançamentos desta geração que a Sede guarda


def _lineage(session: Session, generation_id: str) -> set[str]:
    """A geração e as anteriores a ela, conforme esta base."""
    found: set[str] = set()
    current: str | None = generation_id
    while current and current not in found:
        found.add(current)
        row = session.get(SyncGenerationModel, current)
        current = row.parent_generation_id if row else None
    return found


def _read_held(raw: Any) -> dict[tuple[str, int], tuple[str, int]]:
    """``{(origem, sequência): (id, situação)}`` de uma geração, do conteúdo autenticado do pacote."""
    invalid = ValidationError("Lista de lançamentos da estação principal inválida no pacote de adesão.")
    if not isinstance(raw, dict):
        raise invalid
    held: dict[tuple[str, int], tuple[str, int]] = {}
    for origin, items in raw.items():
        if not isinstance(items, list):
            raise invalid
        for item in items:
            # Pacote de versão anterior: só [sequência, id], e só dos aplicados.
            if not isinstance(item, list) or len(item) not in (2, 3) or type(item[0]) is not int or (
                    not isinstance(item[1], str)) or (len(item) == 3 and item[2] not in _HELD_STATES):
                raise invalid
            held[(str(origin), item[0])] = (item[1], item[2] if len(item) == 3 else _HELD_DECIDED)
    return held


def own_identities(session: Session, local_device_id: str) -> set[str]:
    """Esta identidade e as que esta base já teve em outros computadores: só a estação numera por si mesma."""
    return {
        local_device_id, *session.scalars(select(SyncSequenceCounterModel.origin_device_id).distinct()),
        *session.scalars(select(SyncEventModel.origin_device_id).where(SyncEventModel.protocol_version == 1).distinct()),
    }


def identity_took_part(session: Session, generation_id: str, device_id: str) -> bool:
    """Se esta base mostra lançamentos ou numeração deste dispositivo na geração."""
    return any(session.scalar(select(func.count()).select_from(model).where(
        model.sync_generation_id == generation_id, model.origin_device_id == device_id,
    )) for model in (SyncOriginStateModel, SyncEventModel, SyncInboxEventModel))


def _local_events(session: Session, generation_id: str) -> list[dict[str, Any]]:
    """Lançamentos desta base na geração: histórico próprio e recebidos, com a situação de cada um (``status``)."""
    events = [{
        "origin_device_id": row.origin_device_id, "sequence": int(row.sequence), "event_id": row.event_id,
        "entity_type": row.entity_type, "entity_id": row.entity_id, "operation": row.operation,
        "created_at_utc": _iso(created_at) or "", "payload_json": row.payload_json, "status": status,
        "state": (row.entity_type, row.entity_id, int(row.new_version), row.new_state_hash),
    } for row, created_at, status in (
        *((row, row.created_at_utc, SyncInboxStatus.APPLIED.value) for row in session.scalars(
            select(SyncEventModel).where(SyncEventModel.sync_generation_id == generation_id,
                                         SyncEventModel.protocol_version == 1))),
        *((row, row.event_created_at_utc, row.status) for row in session.scalars(
            select(SyncInboxEventModel).where(SyncInboxEventModel.sync_generation_id == generation_id))),
    )]
    return sorted(events, key=lambda item: (item["origin_device_id"], item["sequence"], item["event_id"]))


def _read_snapshot_frontiers(raw: Any) -> dict[str, dict[str, int]]:
    if not isinstance(raw, dict) or any(
            not isinstance(origins, dict) or any(type(value) is not int or value < 0 for value in origins.values())
            for origins in raw.values()):
        raise ValidationError("Lista de lançamentos da estação principal inválida no pacote de adesão.")
    return raw


def _states_the_hub_never_had(
    session: Session, held: dict[str, dict[tuple[str, int], tuple[str, int]]], frontiers: dict[str, dict[str, int]],
) -> set[tuple[str, str, int, str | None]]:
    """Estados (tipo, registro, versão, resumo) que só saíram de lançamentos que a Sede não teve.

    Só conta a geração em que ela esteve: das outras (anteriores à adesão dela), ela não sabe dizer.
    """
    known = {event_id for items in held.values() for event_id, state in items.values() if state == _HELD_DECIDED}
    there: set[tuple[str, str, int, str | None]] = set()
    missing: set[tuple[str, str, int, str | None]] = set()
    for query in (
        select(SyncEventModel).where(SyncEventModel.protocol_version == 1),
        select(SyncInboxEventModel).where(SyncInboxEventModel.status == SyncInboxStatus.APPLIED.value),
    ):
        for row in session.scalars(query):
            state = (row.entity_type, row.entity_id, int(row.new_version), row.new_state_hash)
            slot, generation_id = (row.origin_device_id, int(row.sequence)), row.sync_generation_id
            if generation_id not in held and generation_id not in frontiers:
                continue
            in_snapshot = slot not in held.get(generation_id, {}) and (
                slot[1] <= frontiers.get(generation_id, {}).get(slot[0], 0))
            (there if row.event_id in known or in_snapshot else missing).add(state)
    return missing - there


def _records_only_here(
    session: Session, heads: list[dict[str, Any]], listed: set[tuple[str, str, int, str | None]],
    never_there: set[tuple[str, str, int, str | None]], local_device_id: str,
) -> list[LocalOnlyEvent]:
    """Registros desta base que não estão no retrato da Sede e que nenhum lançamento da planilha já traz.

    27/12/2026: o que veio num retrato, ou numa geração anterior, não tem lançamento na geração atual. Se a Sede
    voltou a uma cópia mais antiga, ele existe só aqui, e a troca o apagaria sem aviso. Uma versão mais nova na Sede é
    o normal (esta estação está atrasada), a menos que a daqui venha de um lançamento que a Sede nunca teve.
    """
    there = {(head["entity_type"], head["entity_id"]): (int(head["entity_version"]), head["state_hash"]) for head in heads}
    _hash, records = compute_canonical_dataset_state_hash(session)
    found = []
    for record in records:
        kind, entity_id, version = record["entity_type"], record["entity_id"], record["entity_version"]
        state = (kind, entity_id, version, record["state_hash"])
        hub_version, hub_hash = there.get((kind, entity_id), (0, None))
        if state in listed or (version, record["state_hash"]) == (hub_version, hub_hash):
            continue
        row = session.get(ENTITY_MODEL_MAP[kind], entity_id)
        deleted = getattr(row, "deleted_at", None) is not None
        if state not in never_there and not (version > hub_version) and (
                version < hub_version or _decided_there(session, state)):
            continue
        if not hub_version and deleted:
            continue  # excluído aqui e desconhecido lá: a troca não perde nada
        found.append(LocalOnlyEvent(
            situation=LOCAL_ONLY_RECORD, origin_device_id=getattr(row, "device_id", None) or local_device_id,
            sequence=0, event_id="", entity_type=kind, entity_id=entity_id,
            operation="DELETE" if deleted else "UPDATE" if hub_version else "CREATE",
            created_at_utc=_iso(getattr(row, "updated_at", None)) or "",
            payload_json=json.dumps(record["projected_payload"], ensure_ascii=False, sort_keys=True),
        ))
    return found


def _decided_there(session: Session, state: tuple[str, str, int, str | None]) -> bool:
    """O estado daqui saiu de um lançamento conhecido. Como não está em ``never_there``, a Sede o tem e decidiu."""
    kind, entity_id, version, state_hash = state
    return any(session.scalar(select(func.count()).select_from(model).where(
        model.entity_type == kind, model.entity_id == entity_id, model.new_version == version,
        model.new_state_hash == state_hash,
    )) for model in (SyncEventModel, SyncInboxEventModel))


def _local_fingerprint(session: Session, events: list[dict[str, Any]]) -> str:
    """Resumo do estado dos registros e dos lançamentos, para notar mudança entre backup e troca."""
    state_hash, _records = compute_canonical_dataset_state_hash(session)
    ids = [[item["origin_device_id"], item["sequence"], item["event_id"]] for item in events]
    return hashlib.sha256(jcs_canonical_bytes({"state": state_hash, "events": ids})).hexdigest()


class SpokeJoinImporter:
    """Lado da estação nova: autentica com o código e adota retrato, linhagem e pareamento."""

    def __init__(self, session: Session, keystore: SecureChannelKeyStoreProtocol):
        self.session = session
        self.keystore = keystore
        self.stored_key_ref: str | None = None
        self.written_report: Path | None = None

    def discard_side_effects(self) -> None:
        if self.stored_key_ref:
            self.keystore.delete_channel_keys(self.stored_key_ref)
        if self.written_report is not None:
            self.written_report.unlink(missing_ok=True)

    @staticmethod
    def authenticate(manifest: dict[str, Any], payload: bytes, code: str, local_device_id: str) -> JoinKeys:
        """Confere tipo, destino e parâmetros e verifica o HMAC com a chave derivada do código."""
        if manifest.get("package_kind") == JOIN_PACKAGE_KIND and (
                manifest.get("format_version") == LEGACY_JOIN_FORMAT_VERSION):
            raise ValidationError(LEGACY_PLAINTEXT_MESSAGE)
        if manifest.get("package_kind") != JOIN_PACKAGE_KIND or manifest.get("format_version") != JOIN_FORMAT_VERSION:
            raise ValidationError("Arquivo não é um pacote de adesão do Nexotiva em formato suportado.")
        kdf = manifest.get("kdf")
        if not isinstance(kdf, dict) or {k: kdf.get(k) for k in KDF_PARAMS} != KDF_PARAMS:
            raise ValidationError("Pacote de adesão com parâmetros de proteção não suportados.")
        for field in ("join_id", "dataset_id", "sync_generation_id", "hub_device_id", "hub_device_name",
                      "spoke_device_id", "spoke_device_name", "payload_sha256", "hmac_sha256"):
            if not isinstance(manifest.get(field), str) or not manifest[field]:
                raise ValidationError(f"Pacote de adesão incompleto ({field}).")
        if manifest["spoke_device_id"] != local_device_id:
            raise ValidationError(_wrong_station_message(manifest, local_device_id))
        _require_device_id(manifest["hub_device_id"], "Identidade da estação principal")
        try:
            salt = bytes.fromhex(str(kdf.get("salt_hex")))
        except ValueError as exc:
            raise ValidationError("Pacote de adesão com parâmetros de proteção inválidos.") from exc
        if len(salt) != 16:
            raise ValidationError("Pacote de adesão com parâmetros de proteção inválidos.")
        keys = derive_join_keys(code, salt, manifest["hub_device_id"], local_device_id)
        core = {key: value for key, value in manifest.items() if key != "hmac_sha256"}
        if not hmac.compare_digest(_package_hmac(keys.package_key, core, payload), manifest["hmac_sha256"]):
            raise SyncCausalError(
                "Código de adesão incorreto ou pacote alterado. Confira o código mostrado na estação "
                "principal. Nada foi gravado."
            )
        if hashlib.sha256(payload).hexdigest() != manifest["payload_sha256"]:
            raise SyncCausalError("Integridade do pacote de adesão falhou. Nada foi gravado.")
        return keys

    @staticmethod
    def open_package(
        manifest: dict[str, Any], payload: bytes, code: str, local_device_id: str,
    ) -> tuple[JoinKeys, bytes]:
        """Autentica (``authenticate``) e só então decifra o conteúdo (S02, Inc 159)."""
        keys = SpokeJoinImporter.authenticate(manifest, payload, code, local_device_id)
        return keys, open_payload(keys.package_key, manifest, payload)

    def accept(
        self, *, manifest: dict[str, Any], payload: bytes, keys: JoinKeys, local_device_id: str, audit: Any,
    ) -> JoinAcceptedDTO:
        """Chamar com o bloqueio de escrita adquirido e o pacote já autenticado; o chamador confirma.

        Recusa se esta estação já participa de uma sincronização, já tem pares ou já tem
        cadastros/lançamentos de negócio (nunca há fusão silenciosa), se a linhagem for inválida,
        se o hash recalculado do retrato gravado não coincidir com o declarado ou se as cabeças
        não corresponderem exatamente às entidades. Estação com dados de uma geração encerrada
        usa ``plan_rejoin`` + ``accept_replacing``.
        """
        session = self.session
        if session.scalar(select(func.count()).select_from(SyncDatasetMetadataModel)):
            raise SyncCausalError(
                "Esta estação já participa de uma sincronização. A adesão simples é só para instalação nova; "
                "se a estação principal recomeçou em nova geração, use a readesão com troca dos dados."
            )
        if session.scalar(select(func.count()).select_from(SyncPeerModel)) or session.scalar(
                select(func.count()).select_from(SyncPairingModel)):
            raise SyncCausalError("Esta estação já tem dispositivos cadastrados. A adesão é só para instalação nova.")
        if has_any_local_business_records(session):
            raise SyncCausalError(
                "Esta estação já tem cadastros ou lançamentos. A adesão só é feita numa instalação nova, "
                "sem dados, para não misturar bases. Nada foi gravado."
            )
        data, ancestry, frontiers = _parse_join_payload(manifest, payload, local_device_id)
        return self._adopt(manifest=manifest, data=data, ancestry=ancestry, frontiers=frontiers, keys=keys,
                           local_device_id=local_device_id, audit=audit, extra_audit={})

    def plan_rejoin(self, *, manifest: dict[str, Any], payload: bytes, local_device_id: str) -> RejoinPlan:
        """Somente leitura: confere se esta estação pode trocar os dados e lista o que só ela tem.

        Decisão do responsável pelo produto (4/12/2026, "Backup + planilha + trocar"): a estação que
        ficou numa geração encerrada pelo recomeço adere de novo trocando os dados locais pelos da
        estação principal, depois de backup completo e de planilha do que só ela tinha.

        Exige: esta base participa da mesma sincronização (mesmo conjunto de dados); a geração atual
        dela é exatamente a geração anterior informada pela principal, e no pacote essa geração está
        encerrada; a estação principal é um dispositivo conhecido aqui e não revogado.

        X-01 (27/12/2026), computador trocado. Uma cópia restaurada muda quem é a Sede, quem é o posto ou de onde a
        linhagem segue; o que autoriza a troca é o pacote autenticado pelo código, da mesma sincronização e de uma
        linhagem que se encontra com a desta base:

        * o posto sem numeração própria na geração da cópia está num computador novo. É o único que adere de novo na
          mesma geração, e só com identidade ainda não usada nela: o número não pode se repetir;
        * a geração da Sede é nova para esta base: ela recomeçou. Pode ter outra identidade (computador novo, ou um
          posto que tomou o lugar dela), e pode ter voltado a uma cópia que nem conhece a geração desta estação;
        * a Sede que voltou ao computador de antes é aceita: o que a revogou aqui foi só a troca.

        O que vai para a planilha sai de ``held_events``: o que a Sede não guarda com este identificador, ou guarda
        sem que valha lá. Vão também os registros daqui que o retrato não tem (``_records_only_here``).
        """
        session = self.session
        meta = session.get(SyncDatasetMetadataModel, 1)
        if meta is None or not meta.current_generation_id:
            raise SyncCausalError(
                "Esta estação não participa de nenhuma sincronização. Use a adesão simples (instalação nova)."
            )
        data, ancestry, _frontiers = _parse_join_payload(manifest, payload, local_device_id)
        if meta.dataset_id != manifest["dataset_id"]:
            raise SyncCausalError("Este pacote é de outra sincronização (outro conjunto de dados). Nada foi gravado.")
        local_gen, hub_gen, hub_id = meta.current_generation_id, manifest["sync_generation_id"], manifest["hub_device_id"]
        previous = data.get("previous_generation")
        known_there = isinstance(previous, dict) and previous.get("generation_id") == local_gen
        new_computer = not known_there and not session.scalar(select(func.count()).select_from(SyncSequenceCounterModel).where(
            SyncSequenceCounterModel.sync_generation_id == local_gen,
            SyncSequenceCounterModel.origin_device_id == local_device_id,
        ))
        same_generation = hub_gen == local_gen
        restarted = session.get(SyncGenerationModel, hub_gen) is None
        lineage = {desc.generation_id: desc for desc in ancestry}
        if not (new_computer if same_generation else restarted) or not lineage.keys() & _lineage(session, local_gen):
            raise SyncCausalError(
                "A estação principal não reconhece a geração em que esta estação está. A readesão com troca "
                "dos dados só vale para a estação que ficou na geração encerrada pelo recomeço. Nada foi gravado."
            )
        if same_generation and identity_took_part(session, local_gen, local_device_id):
            raise SyncCausalError(
                "Este computador já participou desta sincronização com a mesma identidade, e a numeração dos "
                "lançamentos se repetiria. Use “Readesão com troca dos dados” para criar uma identidade nova e peça "
                "outro pacote com ela. Nada foi gravado."
            )
        closed = lineage.get(local_gen)
        if not same_generation and closed is not None and str(closed.status) != SyncGenerationStatus.CLOSED.value:
            raise SyncCausalError("No pacote, a geração desta estação não aparece como encerrada. Nada foi gravado.")
        hub = session.get(SyncPeerModel, hub_id)
        came_back = hub is not None and hub.status == SyncPeerStatus.REVOKED.value and (
            restarted and hub.revocation_reason == HUB_REPLACED)
        if (hub is None and not restarted) or (
                hub is not None and hub.status == SyncPeerStatus.REVOKED.value and not came_back):
            raise SyncCausalError(
                "A estação principal deste pacote não é um dispositivo conhecido (ou foi revogada) nesta "
                "estação. Nada foi gravado."
            )
        replaced_hubs = tuple(session.scalars(select(SyncPeerModel.peer_id).where(
            SyncPeerModel.role == SyncPeerRole.HUB.value, SyncPeerModel.status != SyncPeerStatus.REVOKED.value,
            SyncPeerModel.peer_id != hub_id,
        ).order_by(SyncPeerModel.peer_id)))
        informed, informed_frontiers = data.get("held_events"), data.get("snapshot_frontiers", {})
        in_snapshot: dict[str, int] = {}
        if informed is None and known_there:
            held = _read_held(previous.get("known_events"))
            never_there = set()  # pacote de versão anterior: das outras gerações ele não diz nada
        elif isinstance(informed, dict):
            everything = {generation_id: _read_held(items) for generation_id, items in informed.items()}
            held = everything.get(local_gen, {})
            by_generation = _read_snapshot_frontiers(informed_frontiers)
            in_snapshot = by_generation.get(local_gen, {})
            never_there = _states_the_hub_never_had(session, everything, by_generation)
        else:
            raise SyncCausalError(
                "Este pacote foi preparado por uma versão anterior do Nexotiva, que não informa quais lançamentos a "
                "estação principal já tem. Atualize o programa nela e prepare outro pacote. Nada foi gravado."
            )
        local_only: list[LocalOnlyEvent] = []
        listed: set[tuple[str, str, int, str | None]] = set()  # estados que a planilha já traz
        local_events = _local_events(session, local_gen)
        for event in local_events:
            hub_event, state = held.get((event["origin_device_id"], event["sequence"]), (None, _HELD_DECIDED))
            if hub_event is None and event["sequence"] <= in_snapshot.get(event["origin_device_id"], 0):
                continue  # ela o recebeu num retrato; se o registro não estiver lá, sai logo abaixo
            fields = {key: value for key, value in event.items() if key not in ("status", "state")}
            if event["status"] != SyncInboxStatus.APPLIED.value:
                # Recebido que não chegou a valer aqui: se a Sede também não o tem, esta era a última cópia.
                if hub_event != event["event_id"]:
                    local_only.append(LocalOnlyEvent(situation=(
                        LOCAL_ONLY_WAITED_HERE if event["status"] in WAITING_STATUSES else LOCAL_ONLY_NOT_VALID_HERE
                    ), **fields))
                continue
            if hub_event == event["event_id"] and state == _HELD_DECIDED:
                continue
            if hub_event is None:
                situation = LOCAL_ONLY_MISSING
            elif hub_event != event["event_id"]:
                situation = LOCAL_ONLY_OTHER_VERSION
            else:  # numa geração encerrada, o que esperava já não será decidido
                situation = LOCAL_ONLY_WAITING if same_generation and state == _HELD_WAITING else LOCAL_ONLY_REFUSED
            local_only.append(LocalOnlyEvent(situation=situation, **fields))
            listed.add(event["state"])
        local_only += _records_only_here(session, data.get("heads") or [], listed, never_there, local_device_id)
        return RejoinPlan(
            previous_generation_id=local_gen, local_only=tuple(local_only),
            fingerprint=_local_fingerprint(session, local_events),
            local_entities=len(compute_canonical_dataset_state_hash(session)[1]),
            new_computer=new_computer, replaced_hubs=replaced_hubs,
            held_ids=frozenset(event_id for event_id, _state in held.values()),
        )

    def _clear_generation_state(self, generation_id: str, held_ids: frozenset[str], now: datetime) -> None:
        """Posto num computador novo que volta à mesma geração: as marcas da cópia dão lugar às do pacote.

        Do histórico e do recebido fica só o que a Sede também guarda. O resto (já na planilha e no backup conferido,
        a mesma justificativa da troca dos dados) sai: se ficasse, seria devolvido na próxima recuperação da Sede,
        em dobro com o relançado à mão, e um número que ela voltou a usar pareceria adulteração. O recebido que ainda
        esperava uma decisão já está decidido no retrato. A numeração antiga também sai: se a base voltar ao
        computador de antes, aquela identidade não continua de onde parou.
        """
        session = self.session
        reconciler = SyncReconciliationService(session)
        for row in session.scalars(select(SyncInboxEventModel).where(
            SyncInboxEventModel.sync_generation_id == generation_id,
            SyncInboxEventModel.status.in_(WAITING_STATUSES),
        )):
            reconciler._close_conflict(row, row.event_id, now)
            row.status = SyncInboxStatus.REJECTED.value
            row.rejection_code = "REPLACED_BY_REJOIN"
            row.rejection_reason = "Os dados desta estação foram trocados pelos da estação principal na readesão."
        session.flush()
        for model in (SyncEventModel, SyncInboxEventModel):
            rows = session.execute(select(model.sequence, model.event_id).where(model.sync_generation_id == generation_id))
            for event_id in [event_id for _sequence, event_id in rows if event_id not in held_ids]:
                session.execute(delete(model).where(model.event_id == event_id))
        for model in (SyncEntityHeadModel, SyncOriginStateModel, SyncPeerStreamCheckpointModel, SyncSequenceCounterModel):
            session.execute(delete(model).where(model.sync_generation_id == generation_id))
        session.flush()

    def accept_replacing(
        self, *, manifest: dict[str, Any], payload: bytes, keys: JoinKeys, local_device_id: str, plan: RejoinPlan,
        backup_path: Path, report_path: Path, audit: Any,
    ) -> JoinAcceptedDTO:
        """Troca os dados locais pelos do pacote. Chamar com o bloqueio de escrita adquirido.

        O backup já foi feito e conferido pelo chamador. Recalcula o plano e recusa se a base mudou
        desde então. Grava a planilha do que só esta estação tinha, apaga os registros de negócio
        sincronizáveis (DECISÃO do responsável pelo produto: exclusão física justificada pelo backup
        completo conferido e pela planilha; o histórico de sincronização e a auditoria da geração
        antiga são preservados), encerra a geração local, marca os pareamentos dela como
        substituídos e adota o retrato como numa adesão nova. O chamador desfaz tudo se falhar.
        """
        session = self.session
        current = self.plan_rejoin(manifest=manifest, payload=payload, local_device_id=local_device_id)
        if current.fingerprint != plan.fingerprint or current.local_only != plan.local_only:
            raise SyncCausalError(
                "A base desta estação mudou depois do backup. Nada foi trocado; faça a readesão de novo."
            )
        data, ancestry, frontiers = _parse_join_payload(manifest, payload, local_device_id)
        from coopera.application.sync.generation_rotation import write_csv_report
        from coopera.application.sync.readable_report import REJOIN_COLUMNS, NameBook, rejoin_rows

        names = NameBook(session, local_device_id, {manifest["hub_device_id"]: manifest["hub_device_name"]})
        rows = rejoin_rows(names, plan.local_only)
        # Readesão interrompida por queda depois da planilha: a nova tentativa aceita a mesma
        # planilha (conteúdo idêntico) e, se falhar de novo, não apaga o que já existia.
        preexisting = Path(report_path).exists()
        written = write_csv_report(report_path, REJOIN_COLUMNS, rows, kind="a planilha", reuse_identical=True)
        if not preexisting:
            self.written_report = written
        report_sha256 = hashlib.sha256(written.read_bytes()).hexdigest()
        backup_sha256 = hashlib.sha256(Path(backup_path).read_bytes()).hexdigest()
        # Posse depois da readesão (decisão do responsável pelo produto em 4/12/2026, "Quem lançou
        # a criação"): continuam desta estação os registros cuja criação ela mesma lançou, em
        # qualquer geração. Lido do histórico próprio, que a troca preserva.
        own_created = {(entity_type, str(entity_id)) for entity_type, entity_id in session.execute(
            select(SyncEventModel.entity_type, SyncEventModel.entity_id).where(
                SyncEventModel.origin_device_id.in_(own_identities(session, local_device_id)),
                SyncEventModel.operation == SyncOperation.CREATE.value,
                SyncEventModel.protocol_version == 1,
            ))}
        removed = 0
        by_table = {model.__table__.name: model for _name, model in SYNCABLE_ENTITY_MODELS}
        for table in reversed(SyncEntityHeadModel.metadata.sorted_tables):
            model = by_table.get(table.name)
            if model is not None:
                removed += session.execute(delete(model)).rowcount or 0
        session.flush()
        now = datetime.now(UTC)
        for pairing in session.scalars(select(SyncPairingModel).where(
            SyncPairingModel.sync_generation_id == plan.previous_generation_id,
            SyncPairingModel.status == SyncPairingStatus.ACTIVE.value,
        )):
            pairing.status = SyncPairingStatus.SUPERSEDED.value
            pairing.closed_at_utc = now
        for peer_id in plan.replaced_hubs:
            # Senão haveria duas Sedes aqui, e o computador antigo, ligado de novo, ainda seria aceito.
            old_hub = session.get(SyncPeerModel, peer_id)
            old_hub.status = SyncPeerStatus.REVOKED.value
            old_hub.revoked_at_utc = old_hub.updated_at_utc = now
            old_hub.revocation_reason = HUB_REPLACED
        session.flush()
        if plan.previous_generation_id == manifest["sync_generation_id"]:
            self._clear_generation_state(plan.previous_generation_id, plan.held_ids, now)
        elif all(desc.generation_id != plan.previous_generation_id for desc in ancestry):
            # A Sede voltou a uma cópia de antes desta geração: aqui ela se encerra sem continuação.
            abandoned = session.get(SyncGenerationModel, plan.previous_generation_id)
            abandoned.status, abandoned.closed_at_utc = SyncGenerationStatus.CLOSED.value, now
            abandoned.closure_reason = "REPLACED_BY_REJOIN"
            session.flush()
        result = self._adopt(
            manifest=manifest, data=data, ancestry=ancestry, frontiers=frontiers, keys=keys,
            local_device_id=local_device_id, audit=audit, existing=True, own_created=own_created,
            extra_audit={
                "replaced_local_data": True, "previous_generation_id": plan.previous_generation_id,
                "new_computer": plan.new_computer, "replaced_hub_ids": list(plan.replaced_hubs),
                "removed_records": removed, "local_entities_before": plan.local_entities,
                "local_only_events": len(plan.local_only),
                "local_only_slots": [[item.origin_device_id, item.sequence, item.situation] for item in plan.local_only],
                "backup_path": str(backup_path), "backup_sha256": backup_sha256,
                "report_path": str(written), "report_sha256": report_sha256,
            },
        )
        return replace(
            result, replaced_local_data=True, previous_generation_id=plan.previous_generation_id,
            backup_path=str(backup_path), report_path=str(written),
            local_only_events=len(plan.local_only), removed_records=removed, new_computer=plan.new_computer,
        )

    def _adopt(
        self, *, manifest: dict[str, Any], data: dict[str, Any], ancestry: list[GenerationDescriptorDTO],
        frontiers: dict[str, int], keys: JoinKeys, local_device_id: str, audit: Any, extra_audit: dict[str, Any],
        existing: bool = False, own_created: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
    ) -> JoinAcceptedDTO:
        session = self.session
        gen_id = manifest["sync_generation_id"]
        hub_id = manifest["hub_device_id"]
        now = datetime.now(UTC)
        if not existing:
            session.add(SyncDatasetMetadataModel(
                id=1, dataset_id=manifest["dataset_id"], current_generation_id=None, created_at_utc=now,
                updated_at_utc=now,
            ))
            session.flush()
        for desc in ancestry:
            row = session.get(SyncGenerationModel, desc.generation_id) if existing else None
            if row is None:
                session.add(SyncGenerationModel(
                    generation_id=desc.generation_id, dataset_id=desc.dataset_id,
                    parent_generation_id=desc.parent_generation_id, generation_number=desc.generation_number,
                    status=str(desc.status), baseline_state_hash=desc.baseline_state_hash,
                    activated_at_utc=desc.activated_at_utc, closed_at_utc=desc.closed_at_utc,
                    closure_reason=desc.closure_reason, recovery_metadata_json=desc.recovery_metadata_json,
                ))
            else:  # geração que esta estação já conhecia: adota a situação registrada na principal
                if (row.dataset_id, row.parent_generation_id, row.generation_number) != (
                        desc.dataset_id, desc.parent_generation_id, desc.generation_number):
                    raise BootstrapValidationError(
                        "A linhagem de gerações do pacote não confere com a desta estação. Nada foi gravado."
                    )
                row.status, row.closed_at_utc = str(desc.status), desc.closed_at_utc
                row.closure_reason, row.recovery_metadata_json = desc.closure_reason, desc.recovery_metadata_json
            session.flush()

        check_links_at_the_end(session)
        order = {name: index for index, (name, _model) in enumerate(SYNCABLE_ENTITY_MODELS)}
        model_map = dict(SYNCABLE_ENTITY_MODELS)
        entities = data.get("entities") or []
        if any(not isinstance(item, dict) or item.get("entity_type") not in model_map
               or not isinstance(item.get("payload"), dict) for item in entities):
            raise ValidationError("Registro de tipo não sincronizável no pacote de adesão.")
        own_records = 0
        for item in sorted(entities, key=lambda rec: (order[rec["entity_type"]], str(rec.get("entity_id")))):
            model_cls = model_map[item["entity_type"]]
            payload_dict = item["payload"]
            if item["entity_type"] == "Sale":
                validate_sale_payment(payload_dict)
            # Inc 211: baixas, estornos e conferências seguem as regras dos lotes normais.
            validate_sale_ledger_snapshot_record(item["entity_type"], payload_dict)
            if str(payload_dict.get("id")) != str(item.get("entity_id")):
                raise ValidationError("Registro com identificador incoerente no pacote de adesão.")
            instance = model_cls()
            for col in model_cls.__table__.columns:
                if col.name in payload_dict:
                    setattr(instance, col.name, _coerce_column_value(col, payload_dict[col.name]))
            # Campos técnicos, fora do resumo do retrato: o que esta estação criou continua dela
            # (local, com a identidade dela); o resto veio da principal.
            mine = (item["entity_type"], str(item["entity_id"])) in own_created
            if mine:
                own_records += 1
            if hasattr(instance, "device_id") and not getattr(instance, "device_id", None):
                instance.device_id = local_device_id if mine else hub_id
            if hasattr(instance, "sync_status"):
                instance.sync_status = "LOCAL_ONLY" if mine else "SYNCED"
            for field in ("created_at", "updated_at"):
                if hasattr(instance, field) and getattr(instance, field, None) is None:
                    setattr(instance, field, now)
            session.add(instance)
            session.flush()
        require_complete_links(session)

        recomputed, records = compute_canonical_dataset_state_hash(session)
        if recomputed != data.get("snapshot_state_hash"):
            raise BootstrapValidationError(
                "Os registros gravados não conferem com o resumo do pacote de adesão. Nada foi gravado."
            )
        heads = data.get("heads") or []
        _require_heads_match(records, heads, "As cabeças do pacote de adesão não conferem com os registros. Nada foi gravado.")
        for head in heads:
            session.add(SyncEntityHeadModel(
                sync_generation_id=head["sync_generation_id"], entity_type=head["entity_type"],
                entity_id=head["entity_id"], revision_kind=head["revision_kind"],
                origin_device_id=head.get("origin_device_id"), event_id=head.get("event_id"),
                sequence=int(head["sequence"]), entity_version=int(head["entity_version"]),
                state_hash=head["state_hash"], updated_at_utc=now,
            ))
        session.add(SyncSequenceCounterModel(
            sync_generation_id=gen_id, origin_device_id=local_device_id, last_sequence=0, updated_at_utc=now,
        ))
        for origin, frontier in [(local_device_id, 0), *sorted(frontiers.items())]:
            session.add(SyncOriginStateModel(
                sync_generation_id=gen_id, origin_device_id=origin, status=SyncOriginStreamStatus.ACTIVE.value,
                baseline_frontier_sequence=frontier, last_applied_contiguous_sequence=frontier,
                custody_contiguous_sequence=frontier, highest_seen_sequence=frontier, updated_at_utc=now,
            ))
        session.flush()
        meta = session.get(SyncDatasetMetadataModel, 1)
        meta.current_generation_id = gen_id
        meta.updated_at_utc = now
        core = {key: value for key, value in manifest.items() if key != "hmac_sha256"}
        self.stored_key_ref = _register_paired_peer(
            session, self.keystore, peer_id=hub_id, device_name=_require_name(manifest["hub_device_name"], "Nome"),
            role="HUB", generation_id=gen_id, join_id=manifest["join_id"], tx_key=keys.spoke_to_hub,
            rx_key=keys.hub_to_spoke, transcript=_transcript(core, keys.package_key),
            salt_hex=str(manifest["kdf"]["salt_hex"]), now=now,
        )
        audit(manifest["join_id"], {
            "event": "JOIN_PACKAGE_ACCEPTED", "join_id": manifest["join_id"], "generation_id": gen_id,
            "hub_device_id": hub_id, "hub_device_name": manifest["hub_device_name"],
            "entities_count": len(records), "snapshot_state_hash": recomputed,
            "origin_frontiers": dict(sorted(frontiers.items())),
            "spoke_device_id": local_device_id, **_pack_hub_knowledge(data), **extra_audit,
            **({"own_created_records": own_records} if existing else {}),
        })
        session.flush()
        return JoinAcceptedDTO(
            join_id=manifest["join_id"], hub_device_id=hub_id, hub_device_name=manifest["hub_device_name"],
            sync_generation_id=gen_id, entities_count=len(records), origin_frontiers=tuple(sorted(frontiers.items())),
        )


def _wrong_station_message(manifest: dict[str, Any], local_device_id: str) -> str:
    """Recusa de pacote preparado para outra estação: nomes primeiro, identidades para o suporte.

    Os nomes vêm do próprio arquivo, ainda não autenticado (a recusa vem antes do código): servem
    para orientar o operador, não como prova de origem.
    """
    spoke, hub = manifest["spoke_device_name"], manifest["hub_device_name"]
    ids = (f"Identidades, para o suporte: o pacote é para {manifest['spoke_device_id']}; "
           f"este computador é {local_device_id}.")
    if local_device_id == manifest.get("hub_device_id"):
        return (f"Este pacote de adesão foi preparado neste próprio computador («{hub}») para a estação "
                f"«{spoke}». Leve o arquivo e o código até «{spoke}» e use-os lá. Nada foi alterado.\n\n{ids}")
    return (f"Este pacote de adesão foi preparado para outra estação: «{spoke}», pela estação «{hub}». "
            f"Ele não serve para este computador. Peça em «{hub}» um pacote preparado para esta estação. "
            f"Nada foi alterado.\n\n{ids}")
