# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Subsistema de logging técnico seguro com rotação de arquivos para o COOPERA."""

import logging
import re
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from coopera.config import AppSettings, config
from coopera.utils.private_storage import ensure_private_dir


class SensitiveDataFilter(logging.Filter):
    """Filtro de higienização de logs para evitar vazamento de credenciais e segredos."""

    HASH_PATTERN = re.compile(r"scrypt\$v=1\$[^\s'\"]+", re.IGNORECASE)
    # S-19 (24/12/2026): o valor vai até a aspa que o fecha ou, sem aspas, até o fim da linha: a frase-senha tem
    # espaços e pode ter vírgula ou dois-pontos, e não há como saber onde ela termina. Na dúvida, esconde a mais.
    SECRET_PATTERN = re.compile(
        r"""
        ((?:password|passwd|senha|token|secret|join_code|phrase|frase(?:[ _-]senha)?(?:[ _-]de[ _-]recupera[çc][ãa]o)?)
         (?:_\w{1,30}|\d{1,2}|s|(?-i:[A-Z])\w{0,30})?(?:\s\([^)\r\n]{0,40}\))?
         (?:\\{0,3}['"]\s{0,40}[:=,]|\s{0,40}[:=])\s{0,40})
        (?:
            [bru]?(\\{0,3}['"])(?:(?!\2(?:['"\\\s,;:.)\]}]|$))(?:\\.|[^\r\n]))*\2
            |(?:None|null|True|False|\[PROTEGIDO\])(?=[,)\]}])
            |[^\s][^\r\n]*
        )
        """,
        re.IGNORECASE | re.VERBOSE,
    )
    # CPF e CNPJ, com ou sem pontuação (11 ou 14 dígitos isolados).
    DOCUMENT_PATTERN = re.compile(
        r"(?<!\d)(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{14}|\d{11})(?!\d)"
    )
    SENSITIVE_KEYS = ("password", "senha", "token", "secret", "hash", "join_code", "passphrase", "phrase", "frase", "cpf", "cnpj")

    @classmethod
    def sanitize_value(cls, val: Any) -> Any:
        """Sanitiza recursivamente strings, dicionários, listas e tuplas."""
        if isinstance(val, str):
            return cls.sanitize_text(val)
        if isinstance(val, dict):
            return {
                k: "[PROTEGIDO]"
                if any(s in str(k).lower() for s in cls.SENSITIVE_KEYS)
                else cls.sanitize_value(v)
                for k, v in val.items()
            }
        if isinstance(val, (list, tuple)):
            res = [cls.sanitize_value(item) for item in val]
            return tuple(res) if isinstance(val, tuple) else res
        return val

    def filter(self, record: logging.LogRecord) -> bool:
        """Monta a mensagem antes de proteger: em ``"senha=%s"``, o segredo só aparece com o argumento no lugar."""
        if record.args:
            record.args = self.sanitize_value(record.args)
            try:
                record.msg, record.args = record.getMessage(), ()
            except Exception:  # quem registra não pode parar por causa do log; o próprio logging avisa do erro
                return True
        if isinstance(record.msg, str):
            record.msg = self.sanitize_text(record.msg)
        return True

    @classmethod
    def sanitize_text(cls, text: str) -> str:
        """Substitui ocorrências de valores sensíveis por [PROTEGIDO]."""
        text = cls.HASH_PATTERN.sub("[HASH_PROTEGIDO]", text)
        text = cls.SECRET_PATTERN.sub(lambda found: f"{found[1]}{found[2] or ''}[PROTEGIDO]{found[2] or ''}", text)
        return cls.DOCUMENT_PATTERN.sub("[DOCUMENTO_PROTEGIDO]", text)


class SanitizingFormatter(logging.Formatter):
    """Higieniza o texto final da linha, incluindo a pilha de exceções (S04, Inc 154).

    O filtro só alcança a mensagem e os argumentos; a pilha e a mensagem da exceção são
    montadas depois, na formatação.
    """

    def format(self, record: logging.LogRecord) -> str:
        return SensitiveDataFilter.sanitize_text(super().format(record))


def setup_technical_logging(
    settings: AppSettings | None = None,
    log_file_name: str = "coopera.log",
) -> logging.Logger:
    """Configura o logger técnico raiz da aplicação com rotação de arquivos e filtro de segurança."""
    cfg = settings or config
    logs_dir: Path = cfg.paths.logs_dir
    ensure_private_dir(logs_dir)
    log_path = logs_dir / log_file_name

    logger = logging.getLogger("coopera")
    logger.setLevel(getattr(logging, cfg.logging.level.upper(), logging.INFO))

    # Evita duplicação de handlers se chamada repetida
    if not any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
        if cfg.logging.file_logging_enabled:
            handler = RotatingFileHandler(
                filename=str(log_path),
                maxBytes=cfg.logging.max_bytes,
                backupCount=cfg.logging.backup_count,
                encoding="utf-8",
            )
            formatter = SanitizingFormatter(
                fmt="[%(asctime)s] [%(levelname)s] [%(name)s.%(funcName)s] %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            handler.setFormatter(formatter)
            handler.addFilter(SensitiveDataFilter())
            logger.addHandler(handler)

    return logger


_HOOK_MARK = "_coopera_unhandled_hook"


def install_exception_hooks() -> None:
    """N05 (Inc 169): erro não tratado, na janela ou numa tarefa, vai para o log técnico.

    O gancho anterior continua sendo chamado depois (aviso padrão do Python/Qt). Ctrl+C e o fim
    normal de uma tarefa não são erro. Chamar de novo não empilha ganchos.
    """
    unhandled = logging.getLogger("coopera.unhandled")

    previous = sys.excepthook
    if not getattr(previous, _HOOK_MARK, False):

        def _log_unhandled(exc_type, exc, tb):
            if not issubclass(exc_type, KeyboardInterrupt):
                unhandled.critical("Erro inesperado não tratado.", exc_info=(exc_type, exc, tb))
            previous(exc_type, exc, tb)

        setattr(_log_unhandled, _HOOK_MARK, True)
        sys.excepthook = _log_unhandled

    previous_thread = threading.excepthook
    if not getattr(previous_thread, _HOOK_MARK, False):

        def _log_unhandled_thread(args):
            if args.exc_type is not None and not issubclass(args.exc_type, SystemExit):
                unhandled.critical(
                    "Erro inesperado não tratado na tarefa %s.",
                    getattr(args.thread, "name", "?"),
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                )
            previous_thread(args)

        setattr(_log_unhandled_thread, _HOOK_MARK, True)
        threading.excepthook = _log_unhandled_thread
