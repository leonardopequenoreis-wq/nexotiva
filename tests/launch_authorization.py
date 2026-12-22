# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ordem de autorização do controlador. Recebe uma instância suspensa já verificada."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from time import monotonic, time
from typing import TYPE_CHECKING

from tests.launch_journal import LaunchJournal

if TYPE_CHECKING:
    from tests.controller_launcher_channel import LauncherChannel


class LaunchAuthorizationError(RuntimeError):
    """O lançamento não pode avançar."""


def authorize_suspended_launch(
    journal: LaunchJournal,
    *,
    launch_id: str,
    pid: int,
    creation_time: int,
    sign: Callable[[], bytes],
    publish_context: Callable[[bytes], None],
    resume: Callable[[], None],
    utc_clock: Callable[[], float] = time,
    monotonic_clock: Callable[[], float] = monotonic,
) -> None:
    """Persiste o consumo antes de entregar o contexto e retomar a thread.

    O chamador mantém os handles, verifica o Job e contém o filho se houver erro.
    A reserva permanece fechada para repetição mesmo quando a emissão falha.
    """
    utc_start = utc_clock()
    monotonic_start = monotonic_clock()

    def check_deadline() -> None:
        utc_elapsed = utc_clock() - utc_start
        monotonic_elapsed = monotonic_clock() - monotonic_start
        if (
            not 0 <= utc_elapsed < 30
            or not 0 <= monotonic_elapsed < 30
            or abs(utc_elapsed - monotonic_elapsed) > 0.1
        ):
            raise LaunchAuthorizationError("Prazo de lançamento excedido ou relógio divergente.")

    if not journal.reserve(launch_id):
        raise LaunchAuthorizationError("Lançamento já registrado.")

    envelope = sign()
    if not isinstance(envelope, bytes) or not envelope:
        raise LaunchAuthorizationError("Contexto assinado ausente ou inválido.")
    check_deadline()
    digest = sha256(envelope).hexdigest()
    if not journal.consume(launch_id, digest, pid, creation_time):
        raise LaunchAuthorizationError("Consumo do lançamento não confirmado.")
    check_deadline()
    publish_context(envelope)
    check_deadline()
    resume()


def authorize_authenticated_suspended_launch(
    journal: LaunchJournal,
    *,
    channel: LauncherChannel,
    pipe_handle: int,
    launch_id: str,
    pid: int,
    creation_time: int,
    sign: Callable[[], bytes],
    publish_context: Callable[[bytes], None],
    resume: Callable[[], None],
) -> None:
    """Autentica o pedido recebido pelo servidor antes de reservar ou assinar.

    Os dados do filho e as operações vêm do controlador, que mantém os handles
    do processo suspenso, da thread e do Job durante a autorização e a contenção.
    """
    channel.authenticate_read_message(pipe_handle)
    authorize_suspended_launch(
        journal,
        launch_id=launch_id,
        pid=pid,
        creation_time=creation_time,
        sign=sign,
        publish_context=publish_context,
        resume=resume,
    )


def authorize_authenticated_experimental_consumption(
    journal: LaunchJournal,
    *,
    channel: LauncherChannel,
    pipe_handle: int,
    launch_id: str,
    pid: int,
    creation_time: int,
    sign: Callable[[], bytes],
    publish: Callable[[bytes, bytes], None],
    resume: Callable[[], None],
) -> None:
    """Vincula pedido autenticado ao recibo sintético após consumo durável.

    O chamador detém os handles, valida a instância suspensa e contém falhas.
    A publicação pode ser parcial; uma falha nunca autoriza uma nova retomada.
    """
    from tests.launch_consumption import issue_experimental_consumption_receipt

    def publish_with_receipt(context: bytes) -> None:
        receipt = issue_experimental_consumption_receipt(
            journal, context, launch_id=launch_id, pid=pid, creation_time=creation_time,
        )
        publish(context, receipt)

    authorize_authenticated_suspended_launch(
        journal, channel=channel, pipe_handle=pipe_handle, launch_id=launch_id,
        pid=pid, creation_time=creation_time, sign=sign,
        publish_context=publish_with_receipt, resume=resume,
    )


def authorize_authenticated_provisioned_consumption(
    journal: LaunchJournal,
    *,
    channel: LauncherChannel,
    pipe_handle: int,
    launch_id: str,
    pid: int,
    creation_time: int,
    sign_context: Callable[[], bytes],
    key_id: str,
    sign_bytes: Callable[[bytes], bytes],
    publish: Callable[[bytes, bytes], None],
    resume: Callable[[], None],
) -> None:
    """Vincula pedido autenticado no pipe ao recibo provisionado após consumo durável.

    Exige chave persistida não sintética (via sign_bytes/key_id) e mantém a ordem:
    autenticação no pipe -> reserva -> assinatura v2 -> consumo SQLite -> recibo -> publicação -> retomada.
    """
    from tests.launch_consumption import issue_provisioned_consumption_receipt

    def publish_with_receipt(context: bytes) -> None:
        receipt = issue_provisioned_consumption_receipt(
            journal,
            context,
            launch_id=launch_id,
            pid=pid,
            creation_time=creation_time,
            key_id=key_id,
            sign=sign_bytes,
        )
        publish(context, receipt)

    authorize_authenticated_suspended_launch(
        journal,
        channel=channel,
        pipe_handle=pipe_handle,
        launch_id=launch_id,
        pid=pid,
        creation_time=creation_time,
        sign=sign_context,
        publish_context=publish_with_receipt,
        resume=resume,
    )
