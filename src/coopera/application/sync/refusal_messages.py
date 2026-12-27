# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Explicação, em português claro, das recusas da sincronização que pedem ação de alguém.

Cada texto diz o que aconteceu, que nada foi aplicado e o que fazer. O texto técnico da
exceção não vai para a tela: fica no registro, e a última linha traz só um código curto
para o suporte.

Decisão do responsável pelo produto em 6/12/2026 ("Varrer e completar"): as recusas conhecidas
têm texto próprio (``describe_sync_refusal``); as demais passam por ``plain_error_text``, que
mostra a mensagem do serviço quando ela já está em português claro e, quando ela parece técnica
(``looks_technical``), um texto genérico com a ação e o código da exceção para o suporte.

Decisão do responsável pelo produto em 6/12/2026 ("Geração em tudo"): os textos usam "geração",
como os botões e as planilhas; a palavra é explicada uma vez na tela (``GENERATION_HELP``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from coopera.domain.exceptions import (
    CooperaDomainError,
    SyncDeviceIdentityError,
    SyncEquivocationError,
    SyncOperationAlreadyDoneError,
    SyncOriginSuspendedError,
    SyncPairingNotActiveError,
    SyncRecoveryBlockedError,
    SyncRecoveryRequiredError,
    SyncStaleGenerationError,
)
from coopera.utils.formatting import choose_number, format_local_datetime
from coopera.utils.storage_failure import storage_advice

EQUIVOCATION_REASON = "EQUIVOCATION_DETECTED"

# Explicação única da palavra "geração", mostrada na dica da linha "Geração ativa".
GENERATION_HELP = (
    "Geração: o período da sincronização em que todas as estações trocam pacotes entre si. "
    "Um recomeço abre uma geração nova: os pacotes da geração anterior deixam de valer e as "
    "outras estações precisam aderir de novo."
)

_DIVERGENCE_PATH = (
    "Para manter a versão desta base: use “Aplicar eventos guardados” deixando de fora as versões "
    "divergentes, peça nova evidência aos dispositivos e use “Recomeçar em nova geração”."
)

# Texto de cada impedimento da recuperação (códigos de ``recovery_readiness``).
READINESS_TEXT: dict[str, str] = {
    "SEM_RECUPERACAO_PENDENTE": "Não há recuperação pendente: a sincronização deste computador não está bloqueada.",
    "MOMENTO_DA_RESTAURACAO_DESCONHECIDO": "O registro da restauração está ilegível; não é possível saber "
        "quais confirmações são posteriores a ela.",
    "NENHUM_PAR_EXIGIDO": "Nenhum dispositivo pareado pode confirmar a recuperação. Se nenhum outro "
        "aparelho usou esta base, o administrador pode liberar com uma declaração escrita.",
    "REVOGACAO_SEM_REGISTRO": "{peer}: aparece como revogado, mas sem registro de revogação na auditoria.",
    "PAR_SEM_PAREAMENTO_ATIVO": "{peer}: o pareamento não está ativo. Reative o pareamento ou registre "
        "a revogação.",
    "PAR_SEM_CONFIRMACAO_POSTERIOR": "{peer}: sem confirmação que responda a um pedido feito depois da "
        "restauração. Use “Pedir evidência atualizada”.",
    "PAR_SEM_CONFIRMACAO_APOS_APLICACAO": "{peer}: confirmou antes da aplicação dos eventos guardados. "
        "Peça nova evidência atualizada a esse dispositivo.",
    "PAR_COM_DIVERGENCIA": "{peer}: {count} [posição|posições] com lançamentos diferentes. Exige decisão da "
        "equipe. " + _DIVERGENCE_PATH,
    "CONFIRMACAO_SEM_DADOS_SUFICIENTES": "{peer}: a última confirmação foi registrada por uma versão "
        "anterior. Peça uma nova.",
    "DIVERGENCIAS_EM_EVENTOS_DE_OUTROS": "{count} [lançamento|lançamentos] de outros dispositivos "
        "[devolvido|devolvidos] com numeração já usada por outro lançamento. Exige decisão da equipe. "
        + _DIVERGENCE_PATH,
    "PAR_TEM_EVENTOS_DE_OUTROS_QUE_FALTAM": "{peer}: tem {count} [lançamento|lançamentos] de outros dispositivos "
        "que [falta|faltam] aqui e não [está|estão] em quarentena. Peça a devolução de eventos a esse dispositivo.",
    "LACUNAS_SEM_COPIA": "{count} [lançamento|lançamentos] deste computador sem cópia em nenhum dispositivo "
        "consultado. Peça a devolução a quem ainda não respondeu. Se ninguém tem mais como devolver, use “Recomeçar "
        "em nova geração” e lance de novo à mão o que faltou.",
    "COMPUTADOR_NOVO": "Esta cópia veio de outro computador, e a numeração e as chaves da sincronização eram dele. "
        "O caminho está em “Próximo passo”: a estação principal recomeça em nova geração, e o posto adere de novo a "
        "ela.",
    "DIVERGENCIAS_NA_DEVOLUCAO": "{count} [lançamento|lançamentos] [devolvido|devolvidos] com numeração já usada "
        "por outro lançamento. Exige decisão da equipe. " + _DIVERGENCE_PATH,
    "QUARENTENA_DANIFICADA": "{count} [cópia|cópias] em quarentena [ausente|ausentes] ou [alterada|alteradas]. "
        "Guarde novamente o arquivo original ou peça outra devolução à mesma estação.",
    "REGISTROS_ILEGIVEIS": "{count} [registro|registros] de recuperação [ilegível|ilegíveis] ou "
        "[alterado|alterados].",
    "QUARENTENA_AINDA_NAO_APLICADA": "{count} [lançamento|lançamentos] em quarentena ainda não "
        "[aplicado|aplicados]. Use “Aplicar eventos guardados”.",
}
# Cada ``[singular|plural]`` acima concorda com ``count`` (``choose_number``).


def _name(device_id: str, device_names: Mapping[str, str] | None) -> str:
    return (device_names or {}).get(device_id) or device_id


def describe_blocker(
    code: str, peer_device_id: str | None, count: int, device_names: Mapping[str, str] | None = None
) -> str:
    """Texto de um impedimento; código desconhecido aparece como está, com orientação de suporte."""
    template = READINESS_TEXT.get(code)
    if template is None:
        return f"Impedimento {code}: procure o responsável técnico."
    peer = _name(peer_device_id, device_names) if peer_device_id else ""
    return choose_number(template, count).format(peer=peer, count=count)


def _with_code(text: str, code: str, *, device_id: str | None = None, name: str | None = None) -> str:
    """Acrescenta o código para o suporte e, quando o nome substituiu a identidade no texto, a identidade.

    Nomes primeiro, identidades para o suporte (mesmo padrão da recusa de pacote de adesão): dois
    dispositivos podem ter o mesmo nome, e o suporte precisa saber qual é.
    """
    support = f"Código para o suporte: {code}"
    if device_id and name and name != device_id:
        support = f"Identidade de «{name}», para o suporte: {device_id}\n\n{support}"
    return f"{text}\n\n{support}"


def describe_sync_refusal(
    error: BaseException, device_names: Mapping[str, str] | None = None
) -> str | None:
    """Texto para o produtor sobre uma recusa conhecida, ou ``None`` para as demais.

    ``device_names`` traduz o identificador de cada dispositivo para o nome cadastrado.
    """
    if isinstance(error, SyncEquivocationError):
        name = _name(error.origin_device_id, device_names)
        return _with_code(
            f"O dispositivo «{name}» enviou um lançamento com um número que ele já tinha usado "
            "para outro lançamento.\n\n"
            "Isso costuma acontecer quando alguém copia à mão uma base antiga, em vez de usar "
            "a restauração do programa.\n\n"
            "Nada deste pacote foi aplicado, e os próximos pacotes desse dispositivo ficarão "
            "bloqueados neste computador.\n\n"
            f"O que fazer: não reenvie o pacote. No dispositivo «{name}», use a restauração do "
            "programa e faça a recuperação coordenada com este computador.",
            EQUIVOCATION_REASON, device_id=error.origin_device_id, name=name,
        )
    if isinstance(error, SyncOriginSuspendedError):
        name = _name(error.origin_device_id, device_names)
        why = (
            " desde que ele enviou um número de lançamento repetido"
            if error.reason == EQUIVOCATION_REASON
            else ""
        )
        return _with_code(
            f"Os pacotes do dispositivo «{name}» estão bloqueados neste computador{why}.\n\n"
            "Nada deste pacote foi aplicado.\n\n"
            f"O que fazer: no dispositivo «{name}», use a restauração do programa e faça a "
            "recuperação coordenada com este computador. O bloqueio só termina quando essa "
            "recuperação for concluída.",
            "ORIGIN_SUSPENDED", device_id=error.origin_device_id, name=name,
        )
    if isinstance(error, SyncStaleGenerationError):
        return _with_code(
            "Este pacote foi feito numa geração da sincronização diferente da deste computador.\n\n"
            "Isso acontece depois de um recomeço da sincronização: os pacotes da geração anterior "
            "não valem mais. Nada deste pacote foi aplicado.\n\n"
            "O que fazer: o dispositivo que ficou na geração anterior precisa fazer a readesão com "
            "troca dos dados, usando um novo código de adesão da sede. O que só ele tinha sai "
            "numa planilha, para ser conferido e lançado de novo à mão.",
            "GENERATION_MISMATCH",
        )
    if isinstance(error, SyncPairingNotActiveError):
        name = _name(error.peer_id, device_names)
        return _with_code(
            f"Este computador não tem pareamento ativo com o dispositivo «{name}» na geração atual "
            "da sincronização.\n\n"
            "Isso acontece depois de um recomeço da sincronização, ou quando o dispositivo ainda "
            "não fez a adesão. Nada foi enviado nem aplicado.\n\n"
            f"O que fazer: prepare na sede um código de adesão para «{name}» e faça nele a "
            "readesão (com troca dos dados, se ele já tinha lançamentos).",
            "PAIRING_NOT_ACTIVE", device_id=error.peer_id, name=name,
        )
    if isinstance(error, SyncRecoveryBlockedError):
        what = (
            "A sincronização ainda não pode recomeçar em nova geração."
            if error.operation == "rotate"
            else "A sincronização ainda não pode ser liberada."
        )
        items = "\n".join(
            "• " + describe_blocker(code, peer, count, device_names) for code, peer, count in error.blockers
        )
        return _with_code(
            f"{what} Nada foi alterado.\n\nFalta resolver:\n{items}\n\n"
            "O que fazer: resolva os itens acima e tente de novo. O botão “O que falta para liberar?” "
            "mostra a lista atualizada.",
            "RECOVERY_BLOCKED",
        )
    if isinstance(error, SyncOperationAlreadyDoneError):
        return _describe_already_done(error, device_names)
    if isinstance(error, SyncDeviceIdentityError):
        return str(error)  # texto já explicado em domain/device_identity.py (B11)
    if isinstance(error, SyncRecoveryRequiredError):
        return _with_code(
            "Esta base foi restaurada de uma cópia de segurança e está em modo de consulta. Novos "
            "lançamentos e trocas de arquivos ficam bloqueados até a recuperação coordenada com as "
            "outras estações. Nada foi alterado.\n\n"
            "O que fazer: guarde a cópia de segurança e siga, nesta tela, os passos da recuperação "
            "coordenada. Não tente reativar a sincronização por conta própria.",
            "RECOVERY_REQUIRED",
        )
    return None


# Sinais de texto técnico numa mensagem de serviço (levantamento da B5, survey_b5.py).
_ALLOWED_CAPS = {"COOPERA", "NEXOTIVA", "ZIP", "CSV", "PDF", "XLSX", "CPF", "UF", "PIX"}
_TECHNICAL_PATTERNS = (
    re.compile(r"\b(peer|payload|dataset|hash|digest|snapshot|manifest|outbox|inbox|batch|schema|"
               r"ack|nonce|token|keystore|bootstrap|spoke|hub|cursor|watermark|invariante)\b", re.IGNORECASE),
    re.compile(r"\b[a-z]+_[a-z_]+\b"),  # nome de campo
    re.compile(r"\b[A-Za-z]+\.[a-z_]+\b"),  # Entidade.campo
    re.compile(r"\b(the|not|found|invalid|failed|must|cannot|missing|expected|unknown|is|does|"
               r"backend|required)\b"),
    re.compile(r"\b(UUID|SHA-?256|HMAC|JCS|JSON|SQL|SQLite|DPAPI|UTC|ACK|ID)\b"),
    re.compile(r"\bv\d+(\.\d+)?\b"),  # versão de protocolo
)
_CAPS_CODE = re.compile(r"\b[A-Z]{3,}(?:_[A-Z]+)*\b")
# Nomes entre « » e caminhos de arquivo são dados de quem usa, não texto técnico do programa.
_USER_DATA = re.compile(r"«[^»]*»|\S*[\\/]\S*")


def looks_technical(text: str) -> bool:
    """Verdadeiro se a mensagem tem inglês, nome de campo, código em maiúsculas ou sigla técnica.

    Nomes entre « » e caminhos de arquivo são ignorados: um nome de arquivo com ``_`` não torna
    técnica uma mensagem clara.
    """
    text = _USER_DATA.sub(" ", text)
    if any(pattern.search(text) for pattern in _TECHNICAL_PATTERNS):
        return True
    return any(code not in _ALLOWED_CAPS for code in _CAPS_CODE.findall(text))


def plain_error_text(
    error: BaseException, device_names: Mapping[str, str] | None = None, *, action: str
) -> str:
    """O que mostrar na tela para uma falha: explicação própria, a mensagem clara do serviço ou
    um texto genérico com ``action`` ("resolver o conflito") e o código da exceção para o suporte.

    O texto técnico nunca vai para a tela; quem chama registra a exceção no log.
    """
    explained = describe_sync_refusal(error, device_names)
    if explained is not None:
        return explained
    text = str(error).strip()
    advice = storage_advice(error)
    # Uma recusa nossa já está escrita; o erro do SQLite ou do Windows vem em inglês e pode parecer texto comum.
    if text and not looks_technical(text) and (advice is None or isinstance(error, CooperaDomainError)):
        return text
    if advice:
        return f"Não foi possível {action}.\n\n{advice}"
    return (
        f"Não foi possível {action}.\n\n"
        "O detalhe técnico ficou no registro do programa. Se acontecer de novo, informe ao suporte "
        "o código abaixo.\n\n"
        f"Código para o suporte: {type(error).__name__}"
    )


def _describe_already_done(
    error: SyncOperationAlreadyDoneError, device_names: Mapping[str, str] | None
) -> str | None:
    """Operação já confirmada antes (ex.: queda logo depois da confirmação, sem ver o resultado)."""
    when = format_local_datetime(error.done_at_utc, "%d/%m/%Y às %H:%M")
    peer = ""
    if error.peer_device_id:
        peer = (device_names or {}).get(error.peer_device_id) or error.peer_name or error.peer_device_id
    if error.operation == "rotate":
        text = (
            f"O recomeço da sincronização em nova geração já foi feito neste computador em {when}. "
            "Nada foi alterado agora."
        )
        if error.report_path:
            text += f"\n\nA planilha das versões descartadas está em:\n{error.report_path}"
        text += (
            "\n\nO que fazer: não é preciso recomeçar de novo. As outras estações precisam fazer a "
            "readesão com troca dos dados: use “Preparar adesão de estação” neste computador."
        )
    elif error.operation == "rejoin":
        text = (
            f"A readesão deste computador já foi feita em {when}: os dados daqui já foram trocados "
            f"pelos da estação «{peer}». Nada foi alterado agora."
        )
        if error.report_path:
            text += f"\n\nA planilha do que só este computador tinha está em:\n{error.report_path}"
        if error.backup_path:
            text += f"\n\nO backup feito antes da troca está em:\n{error.backup_path}"
        text += f"\n\nO que fazer: não é preciso aderir de novo. Já pode trocar pacotes com «{peer}»."
    elif error.operation == "join":
        text = (
            f"A adesão deste computador à estação «{peer}» já foi feita em {when}. "
            "Nada foi alterado agora.\n\n"
            f"O que fazer: não é preciso aderir de novo. Já pode trocar pacotes com «{peer}»."
        )
    else:
        return None
    return _with_code(text, "ALREADY_DONE")
