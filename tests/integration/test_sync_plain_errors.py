# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Nenhuma recusa chega crua à tela da Sincronização (B5, 6–7/12/2026).

Decisão do responsável pelo produto, "Varrer e completar": o levantamento (377 mensagens de recusa
nas camadas de sincronização, 142 com sinais de texto técnico) mostrou sete caixas de mensagem que
exibiam o texto da exceção. Agora todas passam por ``plain_error_text``:
- recusa conhecida → explicação própria (inclusive base restaurada, que ganhou texto);
- mensagem do serviço já em português claro → mostrada como está;
- mensagem técnica (inglês, nome de campo, código em maiúsculas, sigla) → texto genérico em
  português com a ação, e o código da exceção para o suporte; o detalhe fica no registro.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import Mock

import pytest

from coopera.application.sync.refusal_messages import looks_technical, plain_error_text
from coopera.domain.exceptions import SyncCausalError, SyncRecoveryRequiredError, ValidationError

VIEW = Path(__file__).resolve().parents[2] / "src" / "coopera" / "presentation" / "views" / "sync_view.py"

TECHNICAL = [
    "Geração 1a2b3c4d não está ACTIVE.",
    "Peer 'estacao-x' não encontrado em sync_peers.",
    "Concrete OS secure keystore backend not implemented — dependency authorization required.",
    "Evidência de recuperação inválida: JSON.",
    "Estratégia MANUAL_MERGE requer merged_payload não vazio.",
    "Evidências de dataset ou geração diferentes não podem ser comparadas.",
    "Invariante violado: SaleItem.unit_price não pode ser negativo.",
]
PLAIN = [
    "Pacote de adesão corrompido ou não é um ZIP válido.",
    "Arquivo não é um pacote de adesão do Nexotiva.",
    "Informe o motivo explícito para descartar o evento pendente.",
    "Escreva a declaração de que nenhum outro aparelho usou esta base (de 20 a 1000 caracteres).",
    "Há dispositivos que precisam confirmar; a liberação por declaração só vale para base sem par exigido.",
    # Caminho de arquivo e nome entre « » são dados de quem usa, mesmo com "_".
    "O arquivo C:\\pasta\\sync_estacao_x.coopera-data já existe. Escolha outro nome.",
    "O dispositivo «estacao_barracao» ainda não confirmou a recuperação.",
]


@pytest.mark.parametrize("text", TECHNICAL)
def test_technical_texts_are_recognized(text):
    assert looks_technical(text)


@pytest.mark.parametrize("text", PLAIN)
def test_plain_portuguese_is_kept(text):
    assert not looks_technical(text)
    assert plain_error_text(ValidationError(text), action="resolver o conflito") == text


@pytest.mark.parametrize("text", TECHNICAL)
def test_technical_text_becomes_generic_with_support_code(text):
    shown = plain_error_text(SyncCausalError(text), action="resolver o conflito")
    assert shown.startswith("Não foi possível resolver o conflito.")
    assert "Código para o suporte: SyncCausalError" in shown
    assert text not in shown and not looks_technical(shown.split("Código para o suporte:")[0])


def test_empty_message_is_generic():
    assert plain_error_text(ValidationError(""), action="exportar o pacote").startswith(
        "Não foi possível exportar o pacote.")


def test_restored_base_refusal_has_its_own_text():
    error = SyncRecoveryRequiredError(
        "SYNC_RESTORE_RECOVERY_REQUIRED: base restaurada em modo de consulta. Novos lançamentos e trocas "
        "de sincronização exigem recuperação coordenada com as outras estações."
    )
    shown = plain_error_text(error, action="exportar o pacote")
    assert shown.startswith("Esta base foi restaurada de uma cópia de segurança e está em modo de consulta.")
    assert "recuperação coordenada" in shown and "Nada foi alterado." in shown
    assert "Código para o suporte: RECOVERY_REQUIRED" in shown
    assert "SYNC_RESTORE_RECOVERY_REQUIRED" not in shown


def test_sync_screen_never_puts_the_exception_text_in_a_dialog():
    source = VIEW.read_text(encoding="utf-8")
    raw = [f"{n}: {line.strip()}" for n, line in enumerate(source.splitlines(), 1)
           if re.search(r"\{(exc|error)\}|str\((exc|error)\)", line) and "logger." not in line]
    assert not raw, "\n".join(raw)


def _view(service):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    from coopera.application.sync.management_service import SyncOverviewDTO
    from coopera.presentation.views.sync_view import SyncView

    QApplication.instance() or QApplication([])
    service.get_overview.return_value = SyncOverviewDTO("geração", "local", 1, 0, 0)
    service.list_peers.return_value = []
    service.list_open_conflicts.return_value = []
    service.list_pending_dependency_events.return_value = []
    return SyncView(service)


def test_screen_load_failure_is_plain(monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[1:3]))
    service = Mock()
    view = _view(service)
    service.get_overview.side_effect = SyncCausalError("Nenhuma geração v0.9 ativa encontrada em sync_dataset_metadata.")
    view.refresh()
    assert shown and shown[-1][1].startswith("Não foi possível carregar os dados da sincronização.")
    assert "sync_dataset_metadata" not in shown[-1][1]
    view.close()


def test_conflict_resolution_failure_and_success_are_plain(monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from coopera.domain.value_objects import SyncResolutionStrategy

    warning, critical, info = [], [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warning.append(args[1:3]))
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: critical.append(args[1:3]))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: info.append(args[1:3]))
    view = _view(Mock())
    monkeypatch.setattr(view, "resolve_selected_conflict", Mock(
        side_effect=ValidationError("Estratégia MANUAL_MERGE requer merged_payload não vazio.")))
    view._on_resolve_selected(SyncResolutionStrategy.KEEP_LOCAL)
    assert warning[-1][1].startswith("Não foi possível resolver o conflito.")
    assert "MANUAL_MERGE" not in warning[-1][1]
    assert not critical

    monkeypatch.setattr(view, "resolve_selected_conflict", Mock(side_effect=OSError("errno=5 disk_io_error")))
    view._on_resolve_selected(SyncResolutionStrategy.KEEP_LOCAL)
    assert critical[-1][1].startswith("Não foi possível resolver o conflito.")

    monkeypatch.setattr(view, "resolve_selected_conflict", Mock(return_value=True))
    view._on_resolve_selected(SyncResolutionStrategy.KEEP_LOCAL)
    assert info[-1][1] == (
        "Conflito resolvido. A escolha ficou registrada na auditoria e vai para os outros dispositivos "
        "na próxima troca de arquivos."
    )
    view.close()
