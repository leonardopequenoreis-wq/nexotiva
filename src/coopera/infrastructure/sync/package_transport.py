# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Transporte autenticado por arquivos de intercâmbio .coopera-data (Protocolo COOPERA v0.9)."""

import hashlib
import hmac
import json
import os
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from coopera.application.sync.contracts import (
    SyncAckV1,
    SyncBatchV1,
    SyncHubViewV1,
    SyncRelayV1,
    jcs_canonical_bytes,
)
from coopera.application.sync.keystore import SecureChannelKeyStoreProtocol
from coopera.application.sync.pairing_service import SyncPairingService
from coopera.application.sync.payload_crypto import (
    ENCRYPTION_FIELD,
    LEGACY_PLAINTEXT_MESSAGE,
    new_encryption_header,
    open_payload,
    seal_payload,
)
from coopera.domain.exceptions import SyncCausalError, SyncPairingNotActiveError, ValidationError
from coopera.domain.value_objects import SyncPairingStatus, SyncPeerStatus
from coopera.infrastructure.database.models import SyncPairingModel, SyncPeerModel
from coopera.infrastructure.sync.generation_guard import require_operational_generation
from coopera.infrastructure.zip_layout import ZipBudgetError, open_bounded_zip
from coopera.utils.atomic_io import safe_create_temp_file

# S02 (Inc 159): formato 3 = conteúdo cifrado (AES-256-GCM, ver ``payload_crypto``), para todo
# tipo de pacote. Os formatos 1 e 2 (texto claro; 2 marcava histórico de estoque) são recusados
# com mensagem clara, e leitores antigos recusam o 3 sem gravar nada.
PACKAGE_FORMAT_VERSION = 3
# R19 (23/12/2026): pacote com lotes de mais de uma estação. Só sai da Sede e só quando há o que
# repassar; versões anteriores recusam o tipo sem gravar nada.
RELAY_KIND, RELAY_FILENAME = "SYNC_RELAY_V1", "relay.json"
RELAY_ACK_KIND, RELAY_ACK_FILENAME = "SYNC_RELAY_ACK_V1", "acks.json"
LEGACY_PACKAGE_FORMAT_VERSIONS = frozenset({1, 2})
HMAC_DOMAIN_PREFIX = b"COOPERA-SYNC-PACKAGE-V1\x00"
MAX_PACKAGE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_MANIFEST_BYTES = 1 * 1024 * 1024  # 1 MiB
MAX_PACKAGE_ARCHIVE_BYTES = (
    MAX_PACKAGE_UNCOMPRESSED_BYTES + MAX_PACKAGE_UNCOMPRESSED_BYTES // 100 + 1024 * 1024
)


def _load_package_json(raw: bytes, label: str) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValidationError(f"{label} não contém JSON válido.") from exc
    if not isinstance(data, dict):
        raise ValidationError(f"{label} deve conter um objeto JSON.")
    return data


def _read_zip_member_bounded(zf: zipfile.ZipFile, member_name: str, max_bytes: int) -> bytes:
    """Lê um membro ZIP em streaming aplicando limite real de bytes descompactados (anti-Zip Bomb)."""
    chunks: list[bytes] = []
    total = 0
    with zf.open(member_name, "r") as stream:
        while chunk := stream.read(64 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise ValidationError(
                    f"Pacote .coopera-data excede limite real de descompressão em '{member_name}'."
                )
            chunks.append(chunk)
    return b"".join(chunks)


def is_legacy_package(path: Path | str) -> bool:
    """N02 (Inc 170): o arquivo é um pacote no formato antigo, sem criptografia (versões 1 e 2)?

    Lê só o manifesto, com os mesmos limites da leitura completa. Qualquer problema responde False:
    a leitura completa continua recusando o arquivo com a mensagem própria.
    """
    try:
        with open_bounded_zip(Path(path), MAX_PACKAGE_ARCHIVE_BYTES) as zf:
            raw = _read_zip_member_bounded(zf, "manifest.json", MAX_MANIFEST_BYTES)
        manifest = _load_package_json(raw, "Manifesto")
    except (ValidationError, ZipBudgetError, zipfile.BadZipFile, zlib.error, EOFError, OSError, KeyError):
        return False
    version = manifest.get("format_version")
    return type(version) is int and version in LEGACY_PACKAGE_FORMAT_VERSIONS


def _validate_safe_package_path(path: Path | str) -> Path:
    raw = str(path)
    if "\x00" in raw:
        raise ValidationError("Caminho de pacote inválido: contém byte NUL.")
    p = Path(raw)
    if ".." in p.parts:
        raise ValidationError("O caminho escolhido não é aceito porque contém \"..\". Escolha a pasta de novo.")
    return p


def _validate_zip_member_name(name: str) -> None:
    if "\x00" in name or name.startswith(("/", "\\")) or ":" in name:
        raise ValidationError(f"Entrada ZIP insegura rejeitada: {name!r}")
    parts = Path(name).parts
    if ".." in parts or len(parts) != 1:
        raise ValidationError(f"Entrada ZIP fora da raiz do pacote rejeitada: {name!r}")


class SyncPackageTransport:
    """Empacota e valida arquivos .coopera-data com proteção ZIP e autenticação HMAC-SHA256."""

    def __init__(self, session: Session, keystore: SecureChannelKeyStoreProtocol):
        self.session = session
        self.keystore = keystore
        self.pairing_service = SyncPairingService(session, keystore)

    def _resolve_active_pairing_and_keys(
        self,
        *,
        peer_id: str,
        sync_generation_id: str,
    ) -> tuple[SyncPairingModel, bytes, bytes]:
        require_operational_generation(self.session, sync_generation_id)
        peer = self.session.execute(
            select(SyncPeerModel).where(SyncPeerModel.peer_id == peer_id)
        ).scalar_one_or_none()
        if peer is None:
            raise SyncCausalError(f"Peer '{peer_id}' não encontrado em sync_peers.")
        if peer.status == SyncPeerStatus.REVOKED.value:
            raise SyncCausalError(f"Transporte bloqueado: peer '{peer_id}' está REVOKED.")

        pairing = self.session.execute(
            select(SyncPairingModel).where(
                SyncPairingModel.peer_id == peer_id,
                SyncPairingModel.sync_generation_id == sync_generation_id,
                SyncPairingModel.status == SyncPairingStatus.ACTIVE.value,
            )
        ).scalar_one_or_none()
        if pairing is None:
            raise SyncPairingNotActiveError(
                f"Nenhum emparelhamento ACTIVE encontrado para peer '{peer_id}' na geração '{sync_generation_id}'.",
                peer_id=peer_id,
            )

        if not self.pairing_service.validate_active_pairing(pairing.pairing_id):
            raise SyncCausalError(
                f"Chave de canal ausente para pairing '{pairing.pairing_id}'. Status atualizado para RECOVERY_REQUIRED."
            )

        keys = self.keystore.load_channel_keys(pairing.channel_key_ref or "")
        if keys is None:
            raise SyncCausalError(f"Falha ao carregar chaves de canal para '{pairing.channel_key_ref}'.")
        tx_key, rx_key = keys
        return pairing, tx_key, rx_key

    @staticmethod
    def _compute_hmac(key: bytes, manifest_core: dict[str, Any], payload_bytes: bytes) -> str:
        mac = hmac.new(key, HMAC_DOMAIN_PREFIX, hashlib.sha256)
        mac.update(jcs_canonical_bytes(manifest_core))
        mac.update(b"\x00")
        mac.update(payload_bytes)
        return mac.hexdigest()

    def _write_package(
        self,
        *,
        output_path: Path | str,
        peer_id: str,
        sync_generation_id: str,
        package_kind: str,
        payload_filename: str,
        payload_bytes: bytes,
    ) -> Path:
        from coopera.application.export_service import validate_safe_export_path

        _validate_safe_package_path(output_path)
        try:
            dest = validate_safe_export_path(output_path)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        pairing, tx_key, _ = self._resolve_active_pairing_and_keys(
            peer_id=peer_id,
            sync_generation_id=sync_generation_id,
        )

        manifest_core: dict[str, Any] = {
            "format_version": PACKAGE_FORMAT_VERSION,
            "package_kind": package_kind,
            "peer_id": peer_id,
            "sync_generation_id": sync_generation_id,
            "pairing_id": pairing.pairing_id,
            "channel_epoch": pairing.channel_epoch,
            "payload_filename": payload_filename,
            "created_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            ENCRYPTION_FIELD: new_encryption_header(),
        }
        # S02 (Inc 159): o arquivo guarda só o texto cifrado; resumo e HMAC são sobre ele.
        payload_bytes = seal_payload(tx_key, manifest_core, payload_bytes)
        manifest_core["payload_sha256"] = hashlib.sha256(payload_bytes).hexdigest()
        tag = self._compute_hmac(tx_key, manifest_core, payload_bytes)
        manifest = dict(manifest_core)
        manifest["hmac_sha256"] = tag

        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = safe_create_temp_file(dest.parent, prefix=".coopera_sync_", suffix=".tmp")
        os.close(fd)
        try:
            with zipfile.ZipFile(tmp_name, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", jcs_canonical_bytes(manifest))
                zf.writestr(payload_filename, payload_bytes)
            os.replace(tmp_name, dest)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return dest

    def _read_and_verify_package(
        self,
        *,
        package_path: Path | str,
        expected_peer_id: str,
        expected_kind: str,
        expected_payload_filename: str,
        package_bytes: bytes | None = None,
    ) -> bytes:
        """Autentica o pacote; com ``package_bytes`` usa o conteúdo já lido (A-N06, Inc 185)."""
        src = _validate_safe_package_path(package_path)
        if package_bytes is None and not src.is_file():
            raise ValidationError(f"Arquivo de pacote não encontrado: {src}")

        try:
            with open_bounded_zip(src if package_bytes is None else package_bytes, MAX_PACKAGE_ARCHIVE_BYTES) as zf:
                infos = zf.infolist()
                names = [info.filename for info in infos]
                if len(names) != len(set(names)):
                    raise ValidationError("Pacote .coopera-data rejeitado: entradas ZIP duplicadas.")

                total_uncompressed = 0
                for info in infos:
                    _validate_zip_member_name(info.filename)
                    total_uncompressed += info.file_size
                    if total_uncompressed > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                        raise ValidationError("Pacote .coopera-data excede limite máximo de descompressão.")

                expected_members = {"manifest.json", expected_payload_filename}
                if set(names) != expected_members:
                    raise ValidationError(
                        f"Estrutura de pacote inválida: esperado {sorted(expected_members)}, recebido {sorted(names)}."
                    )

                manifest_raw = _read_zip_member_bounded(zf, "manifest.json", MAX_MANIFEST_BYTES)
                remaining_budget = max(0, MAX_PACKAGE_UNCOMPRESSED_BYTES - len(manifest_raw))
                payload_bytes = _read_zip_member_bounded(zf, expected_payload_filename, remaining_budget)
        except ZipBudgetError as exc:
            raise ValidationError(str(exc)) from exc
        except zipfile.BadZipFile as exc:
            raise ValidationError("Arquivo .coopera-data corrompido ou não é um ZIP válido.") from exc
        except (zlib.error, EOFError) as exc:
            # Fluxo compactado corrompido ou truncado: ainda não autenticado, nunca exceção crua.
            raise ValidationError("Arquivo .coopera-data corrompido: conteúdo compactado ilegível.") from exc

        manifest = _load_package_json(manifest_raw, "Manifesto")
        if type(manifest.get("format_version")) is int and (
                manifest["format_version"] in LEGACY_PACKAGE_FORMAT_VERSIONS):
            raise ValidationError(LEGACY_PLAINTEXT_MESSAGE)
        if type(manifest.get("format_version")) is not int or manifest["format_version"] != PACKAGE_FORMAT_VERSION:
            raise ValidationError(f"format_version não suportado: {manifest.get('format_version')}")
        if manifest.get("package_kind") != expected_kind:
            raise ValidationError(
                f"Tipo de pacote divergente: esperado {expected_kind}, recebido {manifest.get('package_kind')}."
            )

        # Manifesto ainda não autenticado: tipos inesperados viram erro de validação, nunca exceção crua.
        if type(manifest.get("channel_epoch")) is not int:
            raise ValidationError("channel_epoch ausente ou inválido no manifesto do pacote.")
        sync_generation_id = str(manifest.get("sync_generation_id") or "")
        pairing, _, rx_key = self._resolve_active_pairing_and_keys(
            peer_id=expected_peer_id,
            sync_generation_id=sync_generation_id,
        )

        if manifest["channel_epoch"] != pairing.channel_epoch:
            raise SyncCausalError(
                f"channel_epoch divergente no pacote: esperado {pairing.channel_epoch}, "
                f"recebido {manifest.get('channel_epoch')}."
            )

        received_tag = str(manifest.get("hmac_sha256") or "")
        manifest_core = {k: v for k, v in manifest.items() if k != "hmac_sha256"}
        expected_tag = self._compute_hmac(rx_key, manifest_core, payload_bytes)
        if not hmac.compare_digest(received_tag, expected_tag):
            raise SyncCausalError("Autenticação HMAC-SHA256 falhou: pacote adulterado ou chave divergente.")

        actual_sha256 = hashlib.sha256(payload_bytes).hexdigest()
        if actual_sha256 != manifest.get("payload_sha256"):
            raise SyncCausalError("Integridade SHA-256 do payload falhou.")

        return open_payload(rx_key, manifest, payload_bytes)

    def export_batch_package(
        self,
        *,
        batch: SyncBatchV1,
        peer_id: str,
        output_path: Path | str,
    ) -> Path:
        """Grava um SyncBatchV1 autenticado em arquivo .coopera-data."""
        return self._write_package(
            output_path=output_path,
            peer_id=peer_id,
            sync_generation_id=batch.sync_generation_id,
            package_kind="SYNC_BATCH_V1",
            payload_filename="batch.json",
            payload_bytes=batch.canonical_bytes(),
        )

    def import_batch_package(
        self,
        *,
        package_path: Path | str,
        peer_id: str,
    ) -> SyncBatchV1:
        """Lê, autentica e desserializa um SyncBatchV1 a partir de arquivo .coopera-data."""
        payload_bytes = self._read_and_verify_package(
            package_path=package_path,
            expected_peer_id=peer_id,
            expected_kind="SYNC_BATCH_V1",
            expected_payload_filename="batch.json",
        )
        return SyncBatchV1.from_dict(_load_package_json(payload_bytes, "Lote"))

    def export_ack_package(
        self,
        *,
        ack: SyncAckV1,
        peer_id: str,
        output_path: Path | str,
    ) -> Path:
        """Grava um SyncAckV1 autenticado em arquivo .coopera-data."""
        return self._write_package(
            output_path=output_path,
            peer_id=peer_id,
            sync_generation_id=ack.sync_generation_id,
            package_kind="SYNC_ACK_V1",
            payload_filename="ack.json",
            payload_bytes=ack.canonical_bytes(),
        )

    def import_ack_package(
        self,
        *,
        package_path: Path | str,
        peer_id: str,
    ) -> SyncAckV1:
        """Lê, autentica e desserializa um SyncAckV1 a partir de arquivo .coopera-data."""
        payload_bytes = self._read_and_verify_package(
            package_path=package_path,
            expected_peer_id=peer_id,
            expected_kind="SYNC_ACK_V1",
            expected_payload_filename="ack.json",
        )
        return SyncAckV1.from_dict(_load_package_json(payload_bytes, "Comprovante"))

    @staticmethod
    def _holds(package_path: Path | str, member: str) -> bool:
        """Se o pacote traz este arquivo interno. Só escolhe o leitor, que autentica o pacote inteiro."""
        try:
            with open_bounded_zip(_validate_safe_package_path(package_path), MAX_PACKAGE_ARCHIVE_BYTES) as zf:
                return member in zf.namelist()
        except (ZipBudgetError, zipfile.BadZipFile, OSError):
            return False  # o leitor comum recusa com o motivo certo

    def export_relay_package(self, *, relay: SyncRelayV1, peer_id: str, output_path: Path | str) -> Path:
        """Grava o pacote; só com lançamentos próprios e nada a informar, usa o formato que toda versão lê."""
        first = relay.batches[0]
        if (len(relay.batches) == 1 and not relay.joined and relay.hub_view is None
                and first.origin_device_id == first.sender_device_id):
            return self.export_batch_package(batch=first, peer_id=peer_id, output_path=output_path)
        return self._write_package(
            output_path=output_path, peer_id=peer_id, sync_generation_id=first.sync_generation_id,
            package_kind=RELAY_KIND, payload_filename=RELAY_FILENAME, payload_bytes=relay.canonical_bytes(),
        )

    def import_relay_package(self, *, package_path: Path | str, peer_id: str) -> SyncRelayV1:
        """Lê e autentica um pacote com um ou vários lotes."""
        if not self._holds(package_path, RELAY_FILENAME):
            return SyncRelayV1((self.import_batch_package(package_path=package_path, peer_id=peer_id),))
        payload = self._read_and_verify_package(
            package_path=package_path, expected_peer_id=peer_id,
            expected_kind=RELAY_KIND, expected_payload_filename=RELAY_FILENAME,
        )
        return SyncRelayV1.from_dict(_load_package_json(payload, "Repasse"))

    def export_acks_package(self, *, acks: tuple[SyncAckV1, ...], peer_id: str, output_path: Path | str,
                            hub_view: SyncHubViewV1 | None = None) -> Path:
        """Grava num só comprovante a confirmação de cada lote do pacote."""
        if len(acks) == 1 and hub_view is None:
            return self.export_ack_package(ack=acks[0], peer_id=peer_id, output_path=output_path)
        return self._write_package(
            output_path=output_path, peer_id=peer_id, sync_generation_id=acks[0].sync_generation_id,
            package_kind=RELAY_ACK_KIND, payload_filename=RELAY_ACK_FILENAME,
            payload_bytes=jcs_canonical_bytes({
                "acks": [ack.to_dict() for ack in acks], **({"hub_view": hub_view.to_dict()} if hub_view else {}),
            }),
        )

    def import_acks_package(self, *, package_path: Path | str, peer_id: str) -> tuple[tuple[SyncAckV1, ...], SyncHubViewV1 | None]:
        """Lê e autentica um comprovante de um ou vários lotes, com as versões que valem na Sede."""
        if not self._holds(package_path, RELAY_ACK_FILENAME):
            return (self.import_ack_package(package_path=package_path, peer_id=peer_id),), None
        payload = self._read_and_verify_package(
            package_path=package_path, expected_peer_id=peer_id,
            expected_kind=RELAY_ACK_KIND, expected_payload_filename=RELAY_ACK_FILENAME,
        )
        content = _load_package_json(payload, "Comprovante")
        acks = content.get("acks")
        if not isinstance(acks, list) or not acks:
            raise ValidationError("Comprovante sem nenhuma confirmação.")
        return tuple(SyncAckV1.from_dict(ack) for ack in acks), SyncHubViewV1.from_dict(content.get("hub_view"))
