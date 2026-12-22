# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Varre uma CÓPIA de base COOPERA, somente leitura, à procura de valores numéricos inexatos.

Uso: ``python scripts/scan_numeric_values.py <caminho-da-copia.db>``

* Abre o arquivo em modo imutável (``mode=ro&immutable=1``): nada é gravado, nem arquivos WAL.
* Recusa os caminhos da base de produção (``%LOCALAPPDATA%\\COOPERA`` e ``~/.coopera``): faça uma
  cópia (por exemplo, extraindo o ``database.sqlite`` de um backup) e aponte para a cópia.
* Saída: resumo e uma linha por valor problemático; código de saída 0 se limpo, 1 se houver
  problema, 2 se recusado.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _production_roots() -> list[Path]:
    roots = [Path.home() / ".coopera"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "COOPERA")
    return [root.resolve() for root in roots]


def _refusal(path: Path) -> str | None:
    if not path.is_file():
        return "arquivo não encontrado."
    resolved = path.resolve()
    for root in _production_roots():
        if resolved.is_relative_to(root) or str(resolved).casefold().startswith(str(root).casefold() + os.sep):
            return "caminho da base de produção. Use uma cópia."
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Uso: python scripts/scan_numeric_values.py <caminho-da-copia.db>")
        return 2
    path = Path(argv[1])
    refusal = _refusal(path)
    if refusal:
        print(f"RECUSADO: {refusal}")
        return 2

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from coopera.application.numeric_integrity import scan_inexact_numeric_values

    uri = f"{path.resolve().as_uri().replace('file:///', 'file:/')}?mode=ro&immutable=1"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True), poolclass=NullPool)
    try:
        with engine.connect() as connection:
            result = scan_inexact_numeric_values(connection)
    finally:
        engine.dispose()
    print(f"Colunas conferidas: {result.columns_checked}; valores conferidos: {result.values_checked}; "
          f"problemas: {len(result.problems)}")
    for item in result.problems:
        print(f"{item.table}.{item.column} id={item.record_id} valor={item.stored_value} "
              f"({item.stored_type}) {item.reason}: {item.detail}")
    return 0 if result.clean else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
