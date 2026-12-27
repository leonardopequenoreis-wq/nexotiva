# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Exceções do domínio COOPERA."""

from datetime import datetime


class CooperaDomainError(Exception):
    """Exceção base para erros de regras de negócio."""


class EntityNotFoundError(CooperaDomainError):
    """Entidade solicitada não foi encontrada."""


class ValidationError(CooperaDomainError):
    """Dados fornecidos violam regras de validação do domínio."""


class DeliveredElsewhereError(ValidationError):
    """Outra estação entregou parte da venda e não há devolução registrada dessa parte."""


class StaleRecordError(ValidationError):
    """O registro mudou depois que a pessoa abriu a tela: gravar apagaria a mudança de outra."""


class SyncNonCanonicalPayloadError(ValidationError):
    """Lançamento recebido fora da forma padrão do Nexotiva: guardado, ficaria diferente do enviado.

    A impressão do estado (hash) enviada pela estação de origem deixaria de bater com o registro
    guardado, e a base passaria a recusar a preparação de adesão. Por isso o lançamento é recusado.
    """


class DuplicateEntityError(CooperaDomainError):
    """Entidade com chave ou identificador único já existe."""


class InvalidAmountError(ValidationError):
    """Valor monetário fornecido é inválido ou negativo onde não permitido."""


class InsufficientStockError(CooperaDomainError):
    """Estoque físico disponível é insuficiente para a operação de saída."""


class InvalidSaleStateError(CooperaDomainError):
    """Transição de estado inválida para a venda."""


class InvalidQuantityError(ValidationError):
    """Quantidade física informada é inválida ou menor ou igual a zero."""


class InvalidPriceError(ValidationError):
    """Preço unitário informado é inválido ou negativo."""


class SaleAlreadyConfirmedError(InvalidSaleStateError):
    """Venda já foi confirmada anteriormente."""


class SaleAlreadyCancelledError(InvalidSaleStateError):
    """Venda já foi cancelada anteriormente."""


class InventoryMovementError(CooperaDomainError):
    """Erro em movimentação do estoque ou livro razão Kardex."""


# ===========================================================================
# Exceções de Controle de Acesso, Autenticação e Segurança (Versão 0.7)
# ===========================================================================

class UnauthenticatedError(CooperaDomainError):
    """Operação rejeitada: nenhum operador autenticado na sessão ativa."""


class PermissionDeniedError(CooperaDomainError):
    """Operação rejeitada: o operador autenticado não possui a permissão requerida."""


class CannotDeactivateLastAdminError(CooperaDomainError):
    """Invariante violada: o último Administrador ativo do sistema não pode ser desativado."""


class CannotDemoteLastAdminError(CooperaDomainError):
    """Invariante violada: o último Administrador ativo não pode ter sua função rebaixada."""


class MustChangePasswordError(CooperaDomainError):
    """Operação bloqueada: o operador deve obrigatoriamente alterar sua senha antes de prosseguir."""


class AccountLockedError(CooperaDomainError):
    """Tentativa de acesso bloqueada temporariamente devido a sucessivas falhas de login."""


class WeakPasswordError(ValidationError):
    """Senha informada não cumpre os requisitos da política mínima de segurança."""


class AdministrativeInconsistencyError(CooperaDomainError):
    """Inconsistência grave: base inicializada sem qualquer Administrador ativo cadastrado."""


class InvalidCredentialsError(CooperaDomainError):
    """Credenciais de acesso incorretas ou usuário inexistente."""


# ===========================================================================
# Exceções de Integridade Causal e Sincronização v0.9
# ===========================================================================

class SyncCausalError(CooperaDomainError):
    """Exceção base para violações de integridade causal de sincronização."""


class SyncEquivocationError(SyncCausalError):
    """A origem reutilizou um número de sequência (ou event_id) com outro conteúdo; origem suspensa."""

    def __init__(self, message: str, *, origin_device_id: str, sequence: int | None = None) -> None:
        super().__init__(message)
        self.origin_device_id = origin_device_id
        self.sequence = sequence


class SyncPeersDisagreeError(SyncCausalError):
    """Dispositivos devolveram versões diferentes de ``count`` lançamentos que faltam nesta base (S-21)."""

    def __init__(self, message: str, *, count: int) -> None:
        super().__init__(message)
        self.count = count


class SyncQuarantineNotAppliedError(SyncCausalError):
    """Revogar agora perderia ``count`` lançamentos que o dispositivo devolveu e ainda não entraram (X-03).

    ``versions``: quantos deles são outra versão de um lançamento daqui, ou ficaram de fora por decisão do
    administrador. Esses não entram ao aplicar: só saem numa planilha.
    """

    def __init__(self, message: str, *, count: int, versions: int = 0) -> None:
        super().__init__(message)
        self.count = count
        self.versions = versions


class SyncOriginSuspendedError(SyncCausalError):
    """Fluxo da origem suspenso nesta estação; novos lotes dela são recusados."""

    def __init__(self, message: str, *, origin_device_id: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.origin_device_id = origin_device_id
        self.reason = reason


class SyncStaleGenerationError(SyncCausalError):
    """O pacote pertence a uma geração diferente da geração atual desta estação."""


class SyncPairingNotActiveError(SyncCausalError):
    """Não há pareamento ACTIVE com o par na geração usada pelo pacote."""

    def __init__(self, message: str, *, peer_id: str) -> None:
        super().__init__(message)
        self.peer_id = peer_id


class SyncJoinReissueRequiredError(SyncCausalError):
    """Já existe pacote de adesão sem uso para a estação: preparar outro exige confirmação.

    Acontece quando o código do pacote anterior se perdeu (ex.: queda depois de confirmar, antes
    de a tela mostrar o código). ``station_name``: nome cadastrado da estação;
    ``previous_join_id``: adesão que deixará de valer se o operador confirmar.
    ``previous_package_path``: onde o pacote anterior ainda está, se conhecido e inalterado.
    """

    def __init__(self, message: str, *, station_name: str, previous_join_id: str,
                 previous_package_path: str | None = None) -> None:
        super().__init__(message)
        self.station_name = station_name
        self.previous_join_id = previous_join_id
        self.previous_package_path = previous_package_path


class SyncRecoveryBlockedError(SyncCausalError):
    """Liberar (``release``) ou recomeçar (``rotate``) recusado por impedimentos da recuperação.

    ``blockers`` guarda ``(código, dispositivo, quantidade)`` de cada impedimento que barrou a operação.
    """

    def __init__(
        self, message: str, *, operation: str, blockers: tuple[tuple[str, str | None, int], ...]
    ) -> None:
        super().__init__(message)
        self.operation = operation
        self.blockers = blockers


class SyncOperationAlreadyDoneError(SyncCausalError):
    """Nova tentativa de uma operação que já foi confirmada (ex.: depois de uma queda).

    ``operation``: ``rotate`` (recomeço), ``join`` (adesão) ou ``rejoin`` (readesão com troca dos
    dados). ``done_at_utc``: quando foi feita. Caminhos e dispositivo, quando conhecidos.
    """

    def __init__(
        self, message: str, *, operation: str, done_at_utc: datetime, report_path: str | None = None,
        backup_path: str | None = None, peer_device_id: str | None = None, peer_name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.operation = operation
        self.done_at_utc = done_at_utc
        self.report_path = report_path
        self.backup_path = backup_path
        self.peer_device_id = peer_device_id
        self.peer_name = peer_name


class SyncRecoveryRequiredError(SyncCausalError):
    """Base restaurada: continuidade causal bloqueada até recuperação coordenada."""


class SyncDeviceIdentityError(SyncCausalError):
    """Identidade deste computador sem contador próprio na geração ativa (ex.: base copiada)."""


class SyncHeadMissingError(SyncCausalError):
    """Cabeça causal sync_entity_heads ausente para entidade existente na geração ativa."""


class SyncHeadMismatchError(SyncCausalError):
    """Versão ou hash de estado da entidade divergem do registrado em sync_entity_heads."""


class SyncHeadConcurrentUpdateError(SyncCausalError):
    """Conflito otimista (CAS): cabeça causal já avançada por mutação concorrente."""


class SyncSequenceStateError(SyncCausalError):
    """Contador de sequência generation-aware ausente ou corrompido."""


class LegacySyncExportDisabledError(SyncCausalError):
    """Tentativa de exportação de lote legado v0.8 rejeitada após ativação de geração v0.9."""


class DatabaseSchemaCompatibilityError(CooperaDomainError):
    """A versão do schema do banco de dados não é compatível com a versão esperada."""


class DataFileError(CooperaDomainError):
    """O arquivo de dados existe, mas não pôde ser lido (A2 e A3, 26/12/2026)."""

    def __init__(self, message: str, *, damaged: bool):
        self.damaged = damaged
        super().__init__(message)


class SyncTransactionModeError(SyncCausalError):
    """Incompatibilidade no modo de transação SQLite (tentativa de executar ou reutilizar transação sem isolamento IMMEDIATE comprovado)."""

