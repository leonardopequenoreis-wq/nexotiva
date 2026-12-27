# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""O que a tela diz quando grava, quando não grava e quando não consegue ler (22/12/2026).

Três regras: a tela nunca mostra zero ou número antigo como se fosse certo; nunca diz que não gravou
quando gravou; nunca fica calada quando não gravou. O detalhe técnico vai para o log.
"""

import functools
import logging
import sys
from collections.abc import Callable
from typing import Any

from PySide6.QtWidgets import QBoxLayout, QMessageBox, QTableWidget, QWidget

from coopera.application.save_watch import SaveWatch
from coopera.domain.device_identity import domain_error_title
from coopera.domain.exceptions import CooperaDomainError, StaleRecordError
from coopera.presentation.components.stat_card import StatCard
from coopera.presentation.components.status_banner import StatusBanner
from coopera.presentation.components.table_utils import same_record_selected
from coopera.utils.storage_failure import storage_advice, storage_failure

logger = logging.getLogger(__name__)

NOT_SAVED = "Nada foi gravado. Tente de novo.\n\nSe continuar, feche o programa e abra outra vez."
SAVED_NOT_REFRESHED = (
    "Gravado. A tela não pôde ser atualizada.\n\nNão lance de novo. Saia desta tela e volte para ver os "
    "números certos."
)
NOT_READ = (
    "Não foi possível ler os dados agora. Os números foram escondidos para ninguém usar um valor errado. "
    "Saia desta tela e volte. Se continuar, feche o programa e abra outra vez."
)


# --- Gravar ---------------------------------------------------------------------------------------


def try_save(parent: QWidget, save: Callable[..., Any], *args: Any, refused: str = "Atenção", **kwargs: Any) -> bool | None:
    """Executa ``save(*args, **kwargs)`` e avisa se ela não aconteceu.

    ``True`` quer dizer gravado: saia do laço do formulário e só depois recarregue a tela
    (``refresh_after_save``). ``False``: nada foi gravado e a pessoa já foi avisada. ``None``: também não
    gravou, porque o registro mudou depois que a lista foi aberta; repetir não adianta (``finish_correction``).
    """
    watch = SaveWatch()
    try:
        save(*args, **kwargs)
    except StaleRecordError as exc:
        QMessageBox.warning(parent, refused, str(exc))
        return None
    except CooperaDomainError as exc:
        QMessageBox.warning(parent, domain_error_title(exc, refused), str(exc))
        return False
    except Exception as exc:
        if watch.saved():
            logger.exception("Gravado, mas a leitura seguinte falhou.")
            return True
        logger.exception("Falha inesperada ao gravar.")
        if type(exc) is ValueError:  # validação de campo (parse_quantity e afins), já em português
            QMessageBox.warning(parent, refused, plain_reason(exc, NOT_SAVED))
        else:
            QMessageBox.critical(parent, "Não foi gravado", not_saved_text(exc))
        return False
    return True


def report_failure(parent: QWidget, watch: SaveWatch) -> bool:
    """Dentro de um ``except Exception``: diz se gravou ou não. Devolve ``True`` quando gravou."""
    if watch.saved():
        logger.error("Gravado, mas a leitura seguinte falhou.", exc_info=sys.exception())
        QMessageBox.warning(parent, "Gravado", SAVED_NOT_REFRESHED)
        return True
    logger.error("Falha inesperada ao gravar.", exc_info=sys.exception())
    if type(sys.exception()) is ValueError:  # validação de campo (parse_quantity e afins), já em português
        QMessageBox.warning(parent, "Atenção", str(sys.exception()))
        return False
    QMessageBox.critical(parent, "Não foi gravado", not_saved_text(sys.exception()))
    return False


def not_saved_text(exc: BaseException | None) -> str:
    """"Nada foi gravado", com a causa quando ela é conhecida: disco cheio, base presa, dano (A3)."""
    advice = storage_advice(exc)
    return f"Nada foi gravado.\n\n{advice}" if advice else NOT_SAVED


def refresh_after_save(parent: QWidget, *reloads: Callable[[], Any]) -> None:
    """Recarrega depois de gravar. Se falhar, diz que gravou e que não é para lançar de novo."""
    results = [_reloaded(reload) for reload in reloads]  # todas rodam, mesmo que a primeira falhe
    if not all(results):
        QMessageBox.warning(parent, "Gravado", SAVED_NOT_REFRESHED)


def _reloaded(reload: Callable[[], Any]) -> bool:
    try:
        return reload() is not False
    except Exception:
        logger.exception("Gravado, mas a tela não recarregou.")
        return False


def finish_correction(parent: QWidget, saved: bool | None, reload: Callable[[], Any]) -> bool:
    """Depois de ``try_save`` numa correção: atualiza a lista e diz se o formulário terminou."""
    if saved:
        refresh_after_save(parent, reload)
    elif saved is None:
        reload()  # a pessoa precisa ver o valor de agora antes de corrigir de novo
    return saved is not False


def plain_reason(exc: Exception, fallback: str) -> str:
    """Motivo para mostrar à pessoa: o da regra, em português; falha técnica vai só para o log.

    ``fallback`` não pode afirmar "nada foi gravado" sem consultar um ``SaveWatch``.
    """
    if isinstance(exc, CooperaDomainError) or type(exc) is ValueError:
        return str(exc)
    logger.error("Falha inesperada.", exc_info=exc)
    return storage_advice(exc) or fallback


def file_reason(
    exc: Exception,
    fallback: str = "Não foi possível gravar o arquivo nesta pasta. Confira se há espaço e permissão, ou "
    "escolha outra pasta (ex.: Documentos).",
) -> str:
    """Como ``plain_reason``, para arquivo exportado ou cópia: pasta sem permissão, disco cheio, pendrive retirado.

    Com número de erro, o texto é o do Windows, técnico; sem número, é o nosso, já em português.
    """
    if isinstance(exc, OSError) and exc.errno is None and storage_failure(exc) is None:
        return str(exc)
    return plain_reason(exc, fallback)


# --- Ler ------------------------------------------------------------------------------------------


def reads_screen(load: Callable[[Any], Any]) -> Callable[[Any], bool]:
    """Decorador do método que carrega a tela: falha de leitura vira aviso visível e "—".

    Devolve ``False`` quando não conseguiu ler. A tela pode definir ``clear_unread()`` para apagar
    textos com número que não estejam em cartões nem em tabelas.
    """

    @functools.wraps(load)
    def guarded(self: Any) -> bool:
        return load_screen(self, functools.partial(load, self))

    del guarded.__wrapped__  # o Qt conta os parâmetros pela assinatura: aqui é só ``self``
    return guarded


def load_screen(view: QWidget, load: Callable[[], Any]) -> bool:
    """Carrega a tela; se não conseguir ler, esconde os números, avisa na tela e registra no log."""
    outermost = not getattr(view, "_loading_screen", False)
    if outermost:
        view._loading_screen = True
        view._load_failed = False
        _show_as_read(view)
    try:
        with same_record_selected(*(view.findChildren(QTableWidget) if outermost else ())):
            if load() is False:
                view._load_failed = True
    except Exception as exc:
        logger.exception("Falha ao carregar a tela %s.", type(view).__name__)
        show_unread(view, str(exc) if isinstance(exc, CooperaDomainError) else not_read_text(exc))
    finally:
        if outermost:
            view._loading_screen = False
    return not view._load_failed


def not_read_text(exc: BaseException | None) -> str:
    """O aviso de tela sem números, com a causa quando ela é conhecida."""
    advice = storage_advice(exc)
    return f"Não foi possível ler os dados agora, e os números foram escondidos. {advice}" if advice else NOT_READ


def show_unread(view: QWidget, message: str = NOT_READ) -> None:
    """Troca os números da tela por "—", esvazia as tabelas e mostra o aviso no alto."""
    view._load_failed = True
    # Também os painéis de dentro (abas): "3 reservas registradas" ficava no rodapé de uma aba esvaziada.
    for part in (view, *view.findChildren(QWidget)):
        clear = None if isinstance(part, StatCard) else getattr(part, "clear_unread", None)
        if callable(clear):
            clear()
    lazy_tabs = getattr(view, "_lazy", None)
    if lazy_tabs is not None:
        lazy_tabs.emptied()
    for card in view.findChildren(StatCard):
        card.mark_unread()
    for table in view.findChildren(QTableWidget):
        table.clearSelection()
        table.setRowCount(0)
    banner = _banner(view)
    if banner is None:
        banner = StatusBanner(message, "error", view)
        banner.setProperty("loadFailure", True)
        layout = view.layout()
        if isinstance(layout, QBoxLayout):
            layout.insertWidget(0, banner)
        view._load_failure_banner = banner
    banner.set_message(message, "error")
    banner.setVisible(True)


def _banner(view: QWidget) -> StatusBanner | None:
    return getattr(view, "_load_failure_banner", None)


def _show_as_read(view: QWidget) -> None:
    banner = _banner(view)
    if banner is not None:
        banner.setVisible(False)
    for card in view.findChildren(StatCard):
        card.clear_unread()


def warn_not_read(parent: QWidget, what: str) -> None:
    """Dentro de um ``except``: a ação precisa de uma lista que não pôde ser lida. Nada foi gravado."""
    logger.error("Falha ao ler %s.", what, exc_info=sys.exception())
    QMessageBox.warning(
        parent,
        "Não foi possível abrir",
        f"Não foi possível ler {what}. Nada foi gravado. "
        + (storage_advice(sys.exception()) or "Tente de novo.\n\nSe continuar, feche o programa e abra outra vez."),
    )
