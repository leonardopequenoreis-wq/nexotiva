# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Ponto de entrada executável principal do COOPERA."""

import ctypes
import logging
import sys
from pathlib import Path

# Adiciona o diretório 'src' ao sys.path se executado diretamente
src_path = Path(__file__).resolve().parent.parent
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

from coopera.application.bootstrap import initialize_database_schema
from coopera.config import config
from coopera.presentation.app import run_desktop_app
from coopera.utils.logging import install_exception_hooks, setup_technical_logging

# C-11 (Inc 181): nome fixo; como programa, __name__ é "__main__" e o erro não chegava ao coopera.log.
logger = logging.getLogger("coopera.main")


def _prepare_cli_streams() -> None:
    """Garante fluxos stdout/stderr em UTF-8 e anexa ao console pai no Windows (--windowed)."""
    if sys.platform == "win32" and (sys.stdout is None or sys.stderr is None):
        try:
            kernel32 = getattr(ctypes, "windll", None)
            if kernel32 is not None and kernel32.kernel32.AttachConsole(-1):
                if sys.stdout is None:
                    sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")  # noqa: SIM115 - fica aberto como stdout do processo
                if sys.stderr is None:
                    sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")  # noqa: SIM115 - fica aberto como stderr do processo
        except Exception:  # noqa: S110 - sem console anexado, segue sem saída de texto
            pass

    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: S110 - fluxo sem reconfigure mantém a codificação atual
                pass


def _write_stream(stream, text: str) -> None:
    if stream is not None:
        stream.write(text)
        stream.flush()


def _format_cli_help() -> str:
    return (
        f"{config.app_name} v{config.version} — {config.app_subtitle} (Offline-First)\n"
        f"Esquema de banco esperado: {config.schema_version}\n\n"
        "Uso:\n"
        "  Nexotiva.exe                Inicia a interface gráfica do sistema.\n"
        "  Nexotiva.exe --init-db      Provisiona ou atualiza a base SQLite local.\n"
        "  Nexotiva.exe --migrate      Executa migrações pendentes do banco SQLite local.\n"
        "  Nexotiva.exe --version      Exibe a versão da aplicação e do esquema.\n"
        "  Nexotiva.exe --help | -h    Exibe esta ajuda.\n\n"
        "Variáveis de ambiente opcionais (compatibilidade preservada):\n"
        "  COOPERA_DATA_DIR            Diretório de dados/banco local (padrão: %LOCALAPPDATA%\\COOPERA).\n"
        "  COOPERA_DB_PATH             Caminho completo para o arquivo SQLite.\n"
    )


def main() -> None:
    """Função principal (suporta `--init-db`, `--migrate`, `--version` e `--help`)."""
    args = sys.argv[1:]
    if any(flag in args for flag in ("--help", "-h")):
        _prepare_cli_streams()
        _write_stream(sys.stdout, _format_cli_help())
        sys.exit(0)

    if "--version" in args:
        _prepare_cli_streams()
        _write_stream(
            sys.stdout,
            f"{config.app_name} {config.version} (schema {config.schema_version})\n",
        )
        sys.exit(0)

    # S04 (Inc 154) e N05 (Inc 169): o log técnico e os ganchos de erro não tratado ligam antes de
    # qualquer trabalho, inclusive --init-db/--migrate, que antes falhavam sem deixar rastro.
    try:
        setup_technical_logging()
    except OSError as exc:  # pasta de logs indisponível não impede o uso do aplicativo
        _write_stream(sys.stderr, f"Log técnico indisponível: {exc}\n")
    install_exception_hooks()

    if "--init-db" in args or "--migrate" in args:
        _prepare_cli_streams()
        try:
            prev_rev, new_rev = initialize_database_schema()
            _write_stream(
                sys.stdout,
                f"Banco de dados {config.app_name} provisionado/migrado: {prev_rev} -> {new_rev}\n",
            )
            sys.exit(0)
        except Exception as exc:
            msg = f"Erro ao provisionar/migrar banco de dados {config.app_name}: {exc}"
            logger.error(msg)  # noqa: TRY400 - a mensagem já traz a causa; sem rastreamento no log
            _write_stream(sys.stderr, msg + "\n")
            sys.exit(1)

    sys.exit(run_desktop_app())


if __name__ == "__main__":
    main()
