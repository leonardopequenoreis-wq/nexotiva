# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Vez de gravar: ler, conferir e gravar sem que outra janela mude o registro no meio."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from coopera.application.sync.local_mutation_coordinator import LocalSyncMutationCoordinator
from coopera.domain.exceptions import StaleRecordError
from coopera.infrastructure.repositories.base_repo import BaseRepository


@contextmanager
def writing_turn(repo: BaseRepository) -> Iterator[Session]:
    """Toma a vez de gravar antes da primeira leitura e confirma no fim; com erro, desfaz tudo.

    Sem isso, duas janelas liam o mesmo registro e a segunda gravava por cima da primeira.
    """
    session = repo.session
    try:
        LocalSyncMutationCoordinator(session=session, device_id=repo._device_id).acquire_begin_immediate()
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise


def refuse_if_changed(expected: object | None, current: object | None) -> None:
    """``expected`` é a versão (ou o conteúdo) que a tela mostrou; ``None`` quando não há tela (uso interno).

    ``current`` é o mesmo dado no banco; ``None`` quando o registro não existe mais ou foi anulado.
    """
    if expected is not None and expected != current:
        what = "alterado" if current is not None else "anulado ou retirado"
        raise StaleRecordError(
            f"Este registro foi {what} depois que a lista foi aberta, talvez por outra pessoa. Nada foi gravado.\n\n"
            "A lista será atualizada: confira os valores e, se ainda for preciso, faça de novo."
        )
