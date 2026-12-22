# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Script de execução direta para ambiente de desenvolvimento."""

import sys
from pathlib import Path

# Configura caminhos
root_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root_dir / "src"))

from coopera.presentation.app import run_desktop_app

if __name__ == "__main__":
    print("Iniciando COOPERA em ambiente de desenvolvimento...")
    sys.exit(run_desktop_app())
