# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Próximo passo da recuperação depois de restaurar uma cópia (25/12/2026).

A tela Sincronização usa estas mesmas constantes no texto dos botões: a orientação cita sempre o nome
que a pessoa vê. Aqui nada é liberado nem alterado; só se lê o relatório de ``recovery_readiness``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from coopera.application.sync.recovery_readiness import (
    DAMAGED_QUARANTINE,
    MISSING_SEQUENCES,
    NEW_COMPUTER,
    NO_REQUIRED_PEERS,
    OTHER_DIVERGENCES,
    OWN_DIVERGENCES,
    PEER_CONFIRMATION_INCOMPLETE,
    PEER_DIVERGENCE,
    PEER_HAS_OTHER_ORIGIN_EVENTS,
    PEER_NOT_CONFIRMED,
    PEER_NOT_CONFIRMED_AFTER_APPLY,
    PEER_REVOCATION_NOT_AUDITED,
    PEER_WITHOUT_ACTIVE_PAIRING,
    QUARANTINE_NOT_APPLIED,
    RESTORE_TIME_UNKNOWN,
    UNREADABLE_RECORDS,
    RecoveryReadinessDTO,
)

BTN_REQUEST = "Pedir evidência atualizada"
BTN_ANSWER = "Responder pedido de evidência"
BTN_COMPARE = "Comparar evidências recebidas"
BTN_SEND_EVENTS = "Devolver eventos pedidos"
BTN_KEEP_EVENTS = "Guardar eventos devolvidos"
BTN_APPLY = "Aplicar eventos guardados"
BTN_READINESS = "O que falta para liberar?"
BTN_RELEASE = "Liberar sincronização"
BTN_ROTATE = "Recomeçar em nova geração"
BTN_REVOKE = "Revogar dispositivo"
BTN_REJOIN = "Readesão com troca dos dados"
BTN_PREPARE_JOIN = "Preparar adesão de estação"
BTN_ADVANCED = "Mostrar ações avançadas"
_THERE = f"abra «{BTN_ADVANCED}», escolha esta estação em «Dispositivo»"

_LOST_STATION = (
    f"Se {{station}} foi perdida e não volta mais, o Administrador usa «{BTN_REVOKE}» nesta tela: ela deixa "
    "de ser exigida, mas o que só ela tinha se perde."
)


@dataclass(frozen=True)
class RecoveryStepDTO:
    """O que fazer agora: botão, estação e explicação."""

    button: str
    station: str | None  # None: nesta estação; senão, o nome da outra
    detail: str
    peer_device_id: str | None = None  # estação a escolher em «Dispositivo»
    admin_only: bool = False

    @property
    def summary(self) -> str:
        """Uma frase, para a faixa da janela principal."""
        where = f"em {self.station}" if self.station else "nesta estação"
        who = " (só o Administrador)" if self.admin_only else ""
        # Na base restaurada as ações avançadas já vêm abertas; na outra estação, não.
        path = f"em Sincronização, clique em «{BTN_ADVANCED}» e " if self.station else "em Sincronização, "
        return f"{where}, {path}use «{self.button}»{who}."


@dataclass(frozen=True)
class ConsultModeDTO:
    """A base recusa novos lançamentos porque veio de uma cópia restaurada."""

    active: bool
    restored_at_utc: str | None = None
    step: RecoveryStepDTO | None = None  # None também para o perfil que não vê a sincronização


def next_recovery_step(
    readiness: RecoveryReadinessDTO, device_names: Mapping[str, str] | None = None
) -> RecoveryStepDTO | None:
    """Um passo por vez, na ordem em que a recuperação de fato anda.

    Ordem: registros ilegíveis; estação sem pareamento ou revogação sem registro; confirmação de cada
    estação (pedir → responder → comparar); devolução do que falta (devolver → guardar); aplicação;
    divergências; liberação. ``None`` sem recuperação pendente.
    """
    if not readiness.recovery_pending:
        return None
    first = {}
    # Quem ainda não recebeu pedido vem antes de quem já foi pedido: uma estação lenta não segura as outras.
    for blocker in sorted(readiness.blockers, key=lambda b: b.peer_device_id in readiness.waiting_peers):
        first.setdefault(blocker.code, blocker)

    def has(*codes: str):
        return next((first[code] for code in codes if code in first), None)

    def name(device_id: str) -> str:
        return f"«{(device_names or {}).get(device_id) or f'estação {device_id[:8]}'}»"

    if readiness.ready:
        return RecoveryStepDTO(
            BTN_RELEASE, None,
            "Todas as estações exigidas confirmaram. Depois de liberar, esta base volta a aceitar "
            "lançamentos e trocas de arquivos.",
            admin_only=True,
        )
    if has(NEW_COMPUTER):
        if readiness.main_station_id:
            hub = name(readiness.main_station_id)
            if readiness.station_only_records:  # A02: a readesão recusa a base que os tem
                return RecoveryStepDTO(
                    BTN_READINESS, None,
                    "A cópia veio de outro computador deste posto e tem registros que ficam só nele, como títulos ou "
                    f"custódia. Com eles, esta base não pode aderir de novo a {hub}. Guarde a cópia: aqui, ela "
                    f"serve para consulta. Para o posto voltar a trocar arquivos com {hub}, ele adere como estação nova, "
                    "numa instalação sem dados; peça ajuda ao responsável técnico. "
                    f"Se {hub} foi perdida e não volta mais, o Administrador usa «{BTN_REVOKE}» e, depois, "
                    f"«{BTN_ROTATE}»: esta base continua com tudo o que tem.",
                    admin_only=True,
                )
            return RecoveryStepDTO(
                BTN_REJOIN, None,
                f"A cópia veio de outro computador deste posto, e {hub} é a estação principal. Em {hub}, use "
                f"«{BTN_PREPARE_JOIN}» com a identidade deste computador. De volta aqui, use «{BTN_REJOIN}»: o programa "
                f"guarda uma cópia desta base, põe numa planilha o que {hub} ainda não tinha e traz os dados dela. "
                f"Se {hub} recusar a identidade porque ela já participou, «{BTN_REJOIN}» cria outra. "
                f"Se {hub} foi perdida e não volta mais, o Administrador usa «{BTN_REVOKE}» antes.",
                admin_only=True,
            )
        others = (
            " As outras estações vão precisar aderir de novo, com código."
            if readiness.required_peers else ""
        )
        return RecoveryStepDTO(
            BTN_ROTATE, None,
            "A cópia veio de outro computador, e a numeração dos lançamentos era dele. Se este veio no lugar do "
            "outro, o Administrador recomeça a numeração aqui: todos os dados da cópia continuam." + others
            + " Depois disso, não lance mais nada no computador antigo.",
            admin_only=True,
        )
    if has(RESTORE_TIME_UNKNOWN, UNREADABLE_RECORDS):
        return RecoveryStepDTO(
            BTN_READINESS, None,
            "Há registros da recuperação que o programa não consegue ler. Anote o que a lista mostra e procure "
            "o responsável técnico; guarde a cópia de segurança e não use esta base para lançar.",
        )
    broken = has(PEER_REVOCATION_NOT_AUDITED, PEER_WITHOUT_ACTIVE_PAIRING)
    if broken is not None:
        return RecoveryStepDTO(
            BTN_REVOKE, None,
            f"{name(broken.peer_device_id)} não troca mais arquivos com esta base. Escolha-a em «Dispositivo» e "
            "registre a revogação: ela deixa de ser exigida, mas o que só ela tinha se perde.",
            peer_device_id=broken.peer_device_id, admin_only=True,
        )
    damaged = has(DAMAGED_QUARANTINE)
    if damaged is not None:
        return RecoveryStepDTO(
            BTN_KEEP_EVENTS, None,
            "Uma cópia guardada sumiu ou foi alterada. Escolha a estação em «Dispositivo» e guarde de novo o "
            "arquivo que ela devolveu. Se ele se perdeu, peça outra devolução a ela.",
        )
    unconfirmed = has(PEER_NOT_CONFIRMED, PEER_CONFIRMATION_INCOMPLETE)
    if unconfirmed is None and not has(
        PEER_HAS_OTHER_ORIGIN_EVENTS, MISSING_SEQUENCES, QUARANTINE_NOT_APPLIED
    ):
        unconfirmed = has(PEER_NOT_CONFIRMED_AFTER_APPLY)
    if unconfirmed is not None:
        peer_id = unconfirmed.peer_device_id
        station = name(peer_id)
        lost = _LOST_STATION.format(station=station)
        if peer_id in readiness.waiting_peers:
            return RecoveryStepDTO(
                BTN_ANSWER, station,
                f"O pedido já foi criado aqui. Leve o arquivo até {station}. Lá, em Sincronização, {_THERE}, use "
                f"«{BTN_ANSWER}» e traga a resposta. De volta a esta estação, escolha {station} em «Dispositivo» e use «{BTN_COMPARE}». "
                f"Se o arquivo do pedido se perdeu, use «{BTN_REQUEST}» de novo. {lost}",
                peer_device_id=peer_id,
            )
        again = (
            " É uma nova rodada: a confirmação anterior veio antes da aplicação dos eventos guardados."
            if unconfirmed.code == PEER_NOT_CONFIRMED_AFTER_APPLY else ""
        )
        return RecoveryStepDTO(
            BTN_REQUEST, None,
            f"Escolha {station} em «Dispositivo» e salve o pedido num pen drive. Depois, em {station}, {_THERE} e "
            f"use «{BTN_ANSWER}»; e aqui, de volta, «{BTN_COMPARE}».{again} {lost}",
            peer_device_id=peer_id,
        )
    owed = has(PEER_HAS_OTHER_ORIGIN_EVENTS) or (None if readiness.gaps_without_source else has(MISSING_SEQUENCES))
    if owed is not None:
        peers = (owed.peer_device_id,) if owed.peer_device_id else readiness.required_peers
        station = " ou ".join(name(peer) for peer in peers)
        return RecoveryStepDTO(
            BTN_SEND_EVENTS, station,
            f"Faltam aqui lançamentos que {station} tem. Leve até lá o mesmo arquivo do pedido, {_THERE}, use "
            f"«{BTN_SEND_EVENTS}» e traga o arquivo. De volta a esta estação, use «{BTN_KEEP_EVENTS}» e depois "
            f"«{BTN_APPLY}».",
            peer_device_id=peers[0],
        )
    if has(QUARANTINE_NOT_APPLIED):
        return RecoveryStepDTO(
            BTN_APPLY, None,
            "Os lançamentos devolvidos estão guardados, mas ainda não entraram nesta base. Depois de aplicar, "
            f"é preciso uma nova rodada de «{BTN_REQUEST}» para cada estação.",
            admin_only=True,
        )
    if has(MISSING_SEQUENCES):
        others = " As outras estações precisam aderir de novo." if readiness.required_peers else ""
        return RecoveryStepDTO(
            BTN_ROTATE, None,
            "Faltam lançamentos que esta estação fez depois da cópia de segurança, e nenhuma outra os tem para "
            "devolver. Recomeçar mantém tudo o que está nesta base e começa uma numeração nova, para nenhum número "
            f"se repetir. O que faltou precisa ser lançado de novo à mão.{others}",
            admin_only=True,
        )
    if has(OWN_DIVERGENCES, OTHER_DIVERGENCES, PEER_DIVERGENCE):
        return RecoveryStepDTO(
            BTN_ROTATE, None,
            "Há lançamentos com o mesmo número e conteúdo diferente. Recomeçar mantém a versão desta base e "
            "salva as outras numa planilha; as outras estações precisam aderir de novo. Decida com a equipe "
            f"antes. Para ver a lista, use «{BTN_READINESS}».",
            admin_only=True,
        )
    if has(NO_REQUIRED_PEERS):
        return RecoveryStepDTO(
            BTN_RELEASE, None,
            "Nenhuma outra estação está pareada com esta base. Se nenhum outro computador a usou depois da cópia "
            "de segurança, o Administrador libera escrevendo uma declaração.",
            admin_only=True,
        )
    return RecoveryStepDTO(BTN_READINESS, None, "Veja a lista do que ainda impede liberar.")
