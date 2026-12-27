# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Textos para quem usa quando a identidade deste computador não serve para lançar (B11).

Decisão do responsável pelo produto em 7/12/2026 (B11, "Manter recusa e explicar"): quando o
arquivo de identidade falta, está danificado ou foi trocado numa base que já sincroniza, o programa
continua recusando, sem adotar identidade alguma sozinho (não dá para distinguir "recriado aqui" de
"base copiada de outro computador", e adotar repetiria a numeração de outro dispositivo). A mensagem
explica em português o que houve e o que fazer; os códigos ficam no fim, para o suporte.
"""

from coopera.domain.exceptions import SyncDeviceIdentityError

IDENTITY_FILE = "«device_id»"
MISSING = "faltando"
DAMAGED = "danificado"
IDENTITY_DIALOG_TITLE = "Identidade deste computador"


DEFAULT_DOMAIN_ERROR_TITLE = "Atenção"


def domain_error_title(error: Exception, default: str = DEFAULT_DOMAIN_ERROR_TITLE) -> str:
    """Retorna o título específico da B11 quando a recusa é de identidade do dispositivo.

    Sem ``default``, usa "Atenção": várias telas chamam só com o erro, e sem esse valor o aviso de
    validação quebrava antes de aparecer (o operador clicava e nada acontecia).
    """
    if isinstance(error, SyncDeviceIdentityError):
        return IDENTITY_DIALOG_TITLE
    return default


def identity_file_problem_message(problem: str) -> str:
    """Arquivo de identidade ``faltando`` ou ``danificado`` numa base que já sincroniza."""
    return (
        f"O arquivo de identidade deste computador ({IDENTITY_FILE}, na pasta de dados do programa) "
        f"está {problem}, e esta base já participa da sincronização. Para não repetir a numeração "
        "de lançamentos de outro dispositivo, o programa não cria uma identidade nova sozinho. "
        "Nada foi alterado.\n\n"
        f"O que fazer: se houver uma cópia da pasta de dados deste mesmo computador, traga de volta "
        f"só o arquivo {IDENTITY_FILE} e abra o programa de novo. Não use o arquivo de outro "
        "computador. Se não houver cópia, procure o responsável técnico.\n\n"
        "Código para o suporte: DEVICE_ID_RECOVERY_REQUIRED"
    )


def identity_without_counter_message(device_id: str) -> str:
    """Identidade existe, mas não tem numeração própria na geração ativa."""
    return (
        "Este computador não tem numeração própria na sincronização atual. Isso acontece quando "
        "a base foi copiada de outro computador ou quando o arquivo de identidade deste computador "
        f"({IDENTITY_FILE}, na pasta de dados do programa) foi apagado e recriado. Os lançamentos "
        "ficam bloqueados para não repetir a numeração de outro dispositivo. Nada foi alterado.\n\n"
        f"O que fazer: se o arquivo {IDENTITY_FILE} deste computador foi trocado, traga de volta o "
        "original de uma cópia da pasta de dados deste mesmo computador. Se a base veio de outro "
        "computador, não lance nela: restaure aqui uma cópia de segurança (arquivo .coopera-backup) em "
        "“Cópias de Segurança” e siga o próximo passo que a tela “Sincronização” mostra.\n\n"
        f"Identidade deste computador, para o suporte: {device_id}\n"
        "Código para o suporte: DEVICE_IDENTITY_WITHOUT_COUNTER"
    )


def identity_schema_problem_message() -> str:
    """Estrutura de sincronização incompleta ou danificada ao conferir a identidade local."""
    return (
        "A estrutura de sincronização desta base de dados está incompleta ou danificada. "
        "Para proteger os registros e evitar repetir a numeração de outro dispositivo, "
        "o programa não cria uma identidade nova sozinho. Nada foi alterado.\n\n"
        "O que fazer: não lance novos dados nesta base. Feche o programa e procure o "
        "responsável técnico com a cópia de segurança mais recente.\n\n"
        "Código para o suporte: DEVICE_ID_RECOVERY_REQUIRED"
    )


def identity_inspection_problem_message() -> str:
    """Falha ao ler o estado da base antes de identificar este computador."""
    return (
        "Não foi possível conferir o estado da base de dados antes de identificar este "
        "computador. Para não criar uma identidade duplicada por engano, o programa "
        "bloqueou a operação. Nada foi alterado.\n\n"
        "O que fazer: verifique se o arquivo da base está acessível ou em uso por outro "
        "programa e tente de novo. Se continuar, procure o responsável técnico.\n\n"
        "Código para o suporte: DEVICE_ID_RECOVERY_REQUIRED"
    )
