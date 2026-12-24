# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Manipulação segura do arquivo de pacote .coopera-backup.

Implementa empacotamento restritivo e extração defensiva com proteção rigorosa
contra Zip Slip, caminhos absolutos, entradas inesperadas ou bombas de descompressão.
"""

import hashlib
import json
import logging
import re
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from coopera.domain.backup_exceptions import InvalidBackupArchiveError, ZipSecurityError
from coopera.infrastructure.zip_layout import ZipBudgetError, directory_budget, open_bounded_zip

logger = logging.getLogger(__name__)

# O pacote .coopera-backup deve conter estes 2 arquivos na raiz
EXPECTED_ENTRIES = {"metadata.json", "database.sqlite"}
# ...e, opcionalmente, as cópias guardadas da quarentena de recuperação, nomeadas pelo próprio
# SHA-256 (decisão do responsável pelo produto em 4/12/2026, "Quarentena no backup").
QUARANTINE_MEMBER_RE = re.compile(r"^quarantine-([0-9a-f]{64})\.coopera-data$")
MAX_QUARANTINE_MEMBERS = 1_000

# Limite máximo de segurança para descompressão (2 GB) e para metadata.json (1 MiB)
MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_METADATA_BYTES = 1 * 1024 * 1024
MAX_ARCHIVE_BYTES = MAX_UNCOMPRESSED_BYTES + MAX_UNCOMPRESSED_BYTES // 100 + 1024 * 1024


class BackupArchive:
    """Leitor e escritor formal do arquivo .coopera-backup."""

    @staticmethod
    def create_package(
        sqlite_file_path: str | Path,
        metadata_dict: dict[str, Any],
        output_package_path: str | Path,
        quarantine_files: Sequence[tuple[str, Path]] = (),
    ) -> Path:
        """Empacota o banco SQLite, o metadata.json e as cópias de quarentena (sha256, caminho)."""
        db_path = Path(sqlite_file_path)
        out_path = Path(output_package_path)

        if not db_path.exists():
            raise FileNotFoundError(f"Arquivo SQLite não encontrado: {db_path}")

        metadata_bytes = json.dumps(metadata_dict, indent=2, ensure_ascii=False).encode("utf-8")

        if len(metadata_bytes) > MAX_METADATA_BYTES:
            raise ZipSecurityError("O arquivo metadata.json excede o tamanho máximo permitido.")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("metadata.json", metadata_bytes)
            zf.write(db_path, arcname="database.sqlite")
            for digest, path in quarantine_files:
                name = f"quarantine-{digest}.coopera-data"
                if not QUARANTINE_MEMBER_RE.fullmatch(name):
                    raise ZipSecurityError(f"Nome de cópia de quarentena inválido: {digest}")
                zf.write(path, arcname=name)

        return out_path

    @staticmethod
    def validate_structure(package_path: str | Path) -> None:
        """Inspeciona o arquivo ZIP antes de qualquer extração, validando sua conformidade estrita."""
        with BackupArchive._open_validated_package(package_path):
            pass

    @staticmethod
    @contextmanager
    def _open_validated_package(package_path: str | Path) -> Iterator[zipfile.ZipFile]:
        pkg = Path(package_path)
        if not pkg.is_file():
            raise InvalidBackupArchiveError(f"Arquivo de cópia de segurança não encontrado: {pkg}")

        try:
            with open_bounded_zip(
                pkg, MAX_ARCHIVE_BYTES, max_entries=len(EXPECTED_ENTRIES) + MAX_QUARANTINE_MEMBERS,
                max_directory_bytes=directory_budget(len(EXPECTED_ENTRIES), MAX_QUARANTINE_MEMBERS),
            ) as zf:
                infolist = zf.infolist()
                names = [info.filename for info in infolist]

                # 1. Checagem de duplicidade de nomes
                if len(names) != len(set(names)):
                    raise ZipSecurityError("O pacote contém arquivos com nomes duplicados.")

                total_uncompressed = 0
                for info in infolist:
                    filename = info.filename

                    # 2. Proteção contra Path Traversal e Zip Slip
                    if ".." in filename or filename.startswith(("/", "\\")):
                        raise ZipSecurityError(f"Caminho malicioso detectado no pacote: {filename}")
                    if ":" in filename:  # Drive letters (Windows)
                        raise ZipSecurityError(f"Prefixo de unidade não permitido: {filename}")
                    if "/" in filename or "\\" in filename:  # Subdiretórios não permitidos
                        raise ZipSecurityError(f"Subdiretórios não são permitidos na raiz do pacote: {filename}")

                    # 3. Proteção contra bombas de descompressão
                    total_uncompressed += info.file_size
                    if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                        raise ZipSecurityError("O tamanho total descompactado do arquivo excede o limite seguro.")

                # 4. Checagem de nomes esperados; extras só cópias de quarentena nomeadas pelo SHA-256
                extras = set(names) - EXPECTED_ENTRIES
                if not set(names) >= EXPECTED_ENTRIES or any(
                        not QUARANTINE_MEMBER_RE.fullmatch(name) for name in extras):
                    logger.warning(
                        "Estrutura inválida no pacote de backup '%s': entradas=%s",
                        pkg.name,
                        sorted(set(names)),
                    )
                    raise InvalidBackupArchiveError(
                        "Estrutura do pacote inválida. O arquivo não corresponde a uma cópia de segurança "
                        "do Nexotiva. Selecione um arquivo .coopera-backup válido."
                    )
                if len(extras) > MAX_QUARANTINE_MEMBERS:
                    raise ZipSecurityError("O pacote contém cópias de quarentena demais.")

                yield zf
        except ZipBudgetError as exc:
            raise ZipSecurityError(str(exc)) from exc
        except zipfile.BadZipFile as exc:
            logger.warning("Arquivo de backup não é um ZIP válido (%s): %s", pkg.name, exc)
            raise InvalidBackupArchiveError(
                "O arquivo selecionado está corrompido ou não é uma cópia de segurança válida do Nexotiva. "
                "Escolha outro arquivo .coopera-backup."
            ) from exc

    @staticmethod
    def _read_metadata_member(zf: zipfile.ZipFile) -> tuple[dict[str, Any], int]:
        """Lê ``metadata.json`` em memória com limite rígido de bytes reais (objeto e tamanho)."""
        with zf.open("metadata.json", "r") as meta_stream:
            meta_bytes = meta_stream.read(MAX_METADATA_BYTES + 1)
        if len(meta_bytes) > MAX_METADATA_BYTES:
            raise ZipSecurityError("O arquivo metadata.json excede o tamanho máximo permitido.")
        try:
            metadata = json.loads(meta_bytes.decode("utf-8"))
        except Exception as exc:
            raise InvalidBackupArchiveError(f"Falha ao interpretar o arquivo metadata.json: {exc}") from exc
        if not isinstance(metadata, dict):
            raise InvalidBackupArchiveError("O arquivo metadata.json deve conter um objeto JSON.")
        return metadata, len(meta_bytes)

    @staticmethod
    def read_metadata(package_path: str | Path) -> dict[str, Any]:
        """Lê só ``metadata.json`` do pacote validado, sem descompactar o banco (S06, Inc 158)."""
        with BackupArchive._open_validated_package(package_path) as zf:
            return BackupArchive._read_metadata_member(zf)[0]

    @staticmethod
    def verify_content(package_path: str | Path) -> dict[str, Any]:
        """Lê o pacote inteiro e confere o banco com o resumo do manifesto, sem gravar nada (L-01, 24/12/2026).

        ``read_metadata`` só mostra que o manifesto abre: um byte estragado na parte do banco passava.
        """
        with BackupArchive._open_validated_package(package_path) as zf:
            metadata = BackupArchive._read_metadata_member(zf)[0]
            digest = hashlib.sha256()
            try:
                for name in zf.namelist():  # ler até o fim faz o ZIP conferir o CRC de cada arquivo
                    with zf.open(name, "r") as member:
                        while chunk := member.read(1024 * 1024):
                            if name == "database.sqlite":
                                digest.update(chunk)
            except (zlib.error, EOFError, NotImplementedError) as exc:
                raise InvalidBackupArchiveError("A cópia de segurança está danificada.") from exc
            database = metadata.get("database")
            expected = database.get("sha256") if isinstance(database, dict) else None
            if digest.hexdigest() != str(expected).strip().lower():
                raise InvalidBackupArchiveError("O banco dentro da cópia não confere com o resumo dela.")
            return metadata

    @staticmethod
    def extract_package(
        package_path: str | Path,
        destination_dir: str | Path,
    ) -> tuple[dict[str, Any], Path]:
        """Extrai os arquivos do pacote para o diretório de destino de forma defensiva."""
        dest = Path(destination_dir)
        with BackupArchive._open_validated_package(package_path) as zf:
            dest.mkdir(parents=True, exist_ok=True)
            metadata, meta_size = BackupArchive._read_metadata_member(zf)

            # Extrai o banco sqlite contabilizando bytes efetivamente descompactados
            db_target = dest / "database.sqlite"
            total_decompressed = meta_size
            exceeded = False
            with zf.open("database.sqlite", "r") as source, open(db_target, "wb") as target:
                while chunk := source.read(1024 * 1024):
                    total_decompressed += len(chunk)
                    if total_decompressed > MAX_UNCOMPRESSED_BYTES:
                        exceeded = True
                        break
                    target.write(chunk)
            if exceeded:
                db_target.unlink(missing_ok=True)
                raise ZipSecurityError(
                    "O tamanho real descompactado do pacote excede o limite seguro (possível Zip Bomb)."
                )

            return metadata, db_target

    @staticmethod
    def quarantine_digests(package_path: str | Path) -> set[str]:
        """SHA-256 das cópias de quarentena presentes no pacote (pelos nomes)."""
        with BackupArchive._open_validated_package(package_path) as zf:
            return {m.group(1) for name in zf.namelist() if (m := QUARANTINE_MEMBER_RE.fullmatch(name))}

    @staticmethod
    def extract_quarantine(package_path: str | Path, destination_dir: str | Path) -> dict[str, Path]:
        """Extrai as cópias de quarentena e confere que cada conteúdo tem o SHA-256 do nome."""
        dest = Path(destination_dir)
        extracted: dict[str, Path] = {}
        with BackupArchive._open_validated_package(package_path) as zf:
            dest.mkdir(parents=True, exist_ok=True)
            total = 0
            for name in sorted(zf.namelist()):
                match = QUARANTINE_MEMBER_RE.fullmatch(name)
                if not match:
                    continue
                digest = match.group(1)
                target = dest / f"{digest}.coopera-data"
                hasher = hashlib.sha256()
                with zf.open(name, "r") as source, open(target, "wb") as out:
                    while chunk := source.read(1024 * 1024):
                        total += len(chunk)
                        if total > MAX_UNCOMPRESSED_BYTES:
                            raise ZipSecurityError(
                                "O tamanho real descompactado do pacote excede o limite seguro (possível Zip Bomb)."
                            )
                        hasher.update(chunk)
                        out.write(chunk)
                if hasher.hexdigest() != digest:
                    raise InvalidBackupArchiveError(
                        "Cópia de quarentena no backup não confere com o próprio resumo (SHA-256)."
                    )
                extracted[digest] = target
        return extracted
