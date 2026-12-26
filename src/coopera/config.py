# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Configurações globais e tipadas da aplicação COOPERA (Versão 0.8)."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from coopera import __version__
from coopera.utils.device import get_or_create_device_id
from coopera.utils.private_storage import ensure_private_dir


@dataclass(frozen=True)
class PathSettings:
    """Configurações de diretórios e caminhos no filesystem."""
    app_name: str = "COOPERA"

    @property
    def data_dir(self) -> Path:
        """Diretório de dados da aplicação no sistema operacional.

        No Windows: %LOCALAPPDATA%/Coopera
        Em outros sistemas: ~/.coopera
        Permite override pela variável de ambiente COOPERA_DATA_DIR.
        """
        env_dir = os.environ.get("COOPERA_DATA_DIR")
        if env_dir:
            path = Path(env_dir)
        else:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                path = Path(local_app_data) / self.app_name
            else:
                path = Path.home() / f".{self.app_name.lower()}"

        # S09 (Inc 163): pasta nova nasce só para o usuário atual; pasta existente não é alterada.
        return ensure_private_dir(path)

    @property
    def database_path(self) -> Path:
        """Caminho absoluto do banco de dados SQLite local."""
        env_db = os.environ.get("COOPERA_DB_PATH")
        if env_db:
            # N07 (Inc 170): a pasta de um banco fora da pasta de dados também nasce só para o usuário.
            custom = Path(env_db)
            ensure_private_dir(custom.parent)
            return custom
        return self.data_dir / "coopera.db"

    @property
    def database_url(self) -> str:
        """URL de conexão SQLAlchemy para o SQLite local."""
        return f"sqlite:///{self.database_path.as_posix()}"

    @property
    def backups_dir(self) -> Path:
        """Diretório padrão para arquivos de backup físico (.coopera-backup)."""
        return ensure_private_dir(self.data_dir / "backups")

    @property
    def logs_dir(self) -> Path:
        """Diretório para arquivos de log técnico do sistema."""
        return ensure_private_dir(self.data_dir / "logs")

    @property
    def sync_exports_dir(self) -> Path:
        """Diretório para exportação de lotes de sincronização (.coopera-data)."""
        return ensure_private_dir(self.data_dir / "sync")


@dataclass(frozen=True)
class LoggingSettings:
    """Configurações do subsistema de logging técnico."""
    level: str = "INFO"
    max_bytes: int = 5 * 1024 * 1024  # 5 MB por arquivo
    backup_count: int = 5              # Até 5 arquivos rotacionados
    file_logging_enabled: bool = True
    console_logging_enabled: bool = False


@dataclass(frozen=True)
class SyncSettings:
    """Configurações do protocolo de sincronização e identificação do dispositivo."""
    protocol_version: int = 1
    schema_version: str = "007_sync_v09_foundation"
    batch_max_events: int = 500
    _device_id_override: str | None = None

    @property
    def device_id(self) -> str:
        """Resolve a identidade persistente sob demanda respeitando o gate de recuperação."""
        return get_or_create_device_id(override_id=self._device_id_override)


@dataclass(frozen=True)
class SecuritySettings:
    """Configurações de segurança e políticas de autenticação."""
    min_password_length: int = 10
    max_failed_attempts: int = 5
    lockout_duration_seconds: float = 60.0


@dataclass(frozen=True)
class AppSettings:
    """Configuração central da aplicação Nexotiva (anteriormente COOPERA)."""

    app_name: str = "Nexotiva"
    app_subtitle: str = "Gestão Cooperativa Inteligente"
    app_slogan: str = "Tecnologia que fortalece quem produz."
    historical_name: str = "COOPERA"
    version: str = __version__
    schema_version: str = "024_sale_ledger_sync_metadata"
    author: str = "Leonardo Pequeno Reis"
    default_cooperative_name: str = "Minha Cooperativa"

    paths: PathSettings = field(default_factory=PathSettings)
    logging: LoggingSettings = field(default_factory=LoggingSettings)
    sync: SyncSettings = field(default_factory=SyncSettings)
    security: SecuritySettings = field(default_factory=SecuritySettings)

    # Aliases de compatibilidade com código existente
    @property
    def data_dir(self) -> Path:
        return self.paths.data_dir

    @property
    def database_path(self) -> Path:
        return self.paths.database_path

    @property
    def database_url(self) -> str:
        return self.paths.database_url

    @property
    def backups_dir(self) -> Path:
        return self.paths.backups_dir

    @property
    def logs_dir(self) -> Path:
        return self.paths.logs_dir


# Instância canônica global e alias para compatibilidade
AppConfig = AppSettings
config = AppSettings()
