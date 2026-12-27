# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Exceções específicas para o subsistema de backup e restauração do COOPERA."""

from coopera.domain.exceptions import CooperaDomainError


class BackupError(CooperaDomainError):
    """Exceção base para falhas em rotinas de backup e restauração."""


class InvalidBackupArchiveError(BackupError):
    """O arquivo de backup é inválido, corrompido ou viola regras de integridade estrutural."""


class ZipSecurityError(InvalidBackupArchiveError):
    """Violação de segurança detectada no pacote ZIP (ex: Zip Slip, path traversal)."""


class ChecksumMismatchError(BackupError):
    """O hash SHA-256 do arquivo difere daquele informado no manifesto."""


class IncompatibleSchemaError(BackupError):
    """A versão do schema do backup é incompatível com a versão suportada pela aplicação."""


class CorruptDatabaseError(BackupError):
    """O banco de dados SQLite falhou no teste de integridade estrutural ou relacional."""


class DatabaseNotCheckedError(BackupError):
    """A conferência não terminou (arquivo preso, disco cheio ou que não respondeu). Não prova dano nenhum."""


class DatabaseUnderMaintenanceError(BackupError):
    """Operação rejeitada porque o banco de dados encontra-se em modo de manutenção/restauração."""


class RestoreFailedError(BackupError):
    """Falha crítica durante o processo de restauração que acionou ou exige rollback."""


class BackupDecryptionError(BackupError):
    """A cópia cifrada não abriu: chave de recuperação errada, conteúdo alterado ou arquivo incompleto."""


class WrongRecoveryPhraseError(BackupDecryptionError):
    """A chave do arquivo não abriu: frase-senha de outra folha ou cabeçalho alterado."""


class BackupKeyUnavailableError(BackupError):
    """A proteção está ligada, mas a chave guardada no computador não pôde ser usada."""


class RecoveryPhraseRequiredError(BackupError):
    """A cópia está cifrada e este computador não tem a chave: é preciso a frase-senha da folha."""

    def __init__(self, sheet_code: str):
        self.sheet_code = sheet_code
        super().__init__(
            f"Esta cópia está protegida. Para abri-la neste computador, é preciso a frase-senha "
            f"da folha de recuperação {sheet_code}."
        )
