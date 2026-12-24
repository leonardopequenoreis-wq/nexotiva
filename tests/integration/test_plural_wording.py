# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Concordância de número nas mensagens que o produtor lê (incremento 74, 6/12/2026).

Pedido do responsável pelo produto: "Concordância nas outras" — depois de corrigir "aplicada(s)"
(incremento 73), as demais mensagens deixam de usar "(s)", "(is)" e "(ões)". Só 1 fica no singular;
zero vai no plural ("0 registros"), como se fala.

O teste-guarda no fim varre os textos (literais de string) de ``src/coopera`` e falha se uma
marcação dessas voltar.
"""

from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path

import pytest

from coopera.application.sync.management_service import divergence_refusal, quarantine_problems
from coopera.application.sync.reconciliation_service import describe_field_differences
from coopera.application.sync.recovery_apply import stuck_refusal
from coopera.application.sync.refusal_messages import READINESS_TEXT, describe_blocker
from coopera.application.sync.spoke_join import JoinAcceptedDTO, RejoinPreviewDTO
from coopera.presentation.dialogs.legacy_unit_dialog import LegacyUnitDialog
from coopera.presentation.views.inventory_view import InventoryView
from coopera.presentation.views.management_view import ManagementView
from coopera.presentation.views.sync_view import SyncView
from coopera.utils.formatting import choose_number, plural

PARENTHESIZED = re.compile(r"\w\((s|es|is|ões|ns)\)")


def _clean(text: str) -> None:
    assert not PARENTHESIZED.search(text), text
    assert "[" not in text and "|" not in text, text


@pytest.mark.parametrize(("count", "expected"), [(0, "registros"), (1, "registro"), (2, "registros"),
                                                 (-1, "registro")])
def test_plural_picks_singular_only_for_one(count, expected):
    assert plural(count, "registro", "registros") == expected


def test_choose_number_resolves_every_choice():
    template = "{count} [lançamento|lançamentos] [devolvido|devolvidos]; [ilegível|ilegíveis]"
    assert choose_number(template, 1) == "{count} lançamento devolvido; ilegível"
    assert choose_number(template, 3) == "{count} lançamentos devolvidos; ilegíveis"
    assert choose_number("sem escolha", 2) == "sem escolha"


BLOCKERS = {
    "PAR_COM_DIVERGENCIA": ("Sítio: 1 posição com lançamentos diferentes.",
                            "Sítio: 2 posições com lançamentos diferentes."),
    "DIVERGENCIAS_EM_EVENTOS_DE_OUTROS": ("1 lançamento de outros dispositivos devolvido com numeração",
                                          "2 lançamentos de outros dispositivos devolvidos com numeração"),
    "PAR_TEM_EVENTOS_DE_OUTROS_QUE_FALTAM": (("tem 1 lançamento de outros dispositivos que falta aqui e não "
                                             "está em quarentena"),
                                             ("tem 2 lançamentos de outros dispositivos que faltam aqui e não "
                                             "estão em quarentena")),
    "LACUNAS_SEM_COPIA": ("1 lançamento deste computador sem cópia", "2 lançamentos deste computador sem cópia"),
    "DIVERGENCIAS_NA_DEVOLUCAO": ("1 lançamento devolvido com numeração", "2 lançamentos devolvidos com numeração"),
    "QUARENTENA_DANIFICADA": ("1 cópia em quarentena ausente ou alterada.",
                              "2 cópias em quarentena ausentes ou alteradas."),
    "REGISTROS_ILEGIVEIS": ("1 registro de recuperação ilegível ou alterado.",
                            "2 registros de recuperação ilegíveis ou alterados."),
    "QUARENTENA_AINDA_NAO_APLICADA": ("1 lançamento em quarentena ainda não aplicado.",
                                      "2 lançamentos em quarentena ainda não aplicados."),
}


@pytest.mark.parametrize("code", sorted(BLOCKERS))
def test_recovery_blockers_agree_in_number(code):
    one, two = BLOCKERS[code]
    names = {"par-1": "Sítio"}
    assert one in describe_blocker(code, "par-1", 1, names)
    assert two in describe_blocker(code, "par-1", 2, names)


@pytest.mark.parametrize("code", sorted(READINESS_TEXT))
@pytest.mark.parametrize("count", [1, 2])
def test_no_blocker_text_keeps_markup(code, count):
    _clean(describe_blocker(code, "par-1", count, {"par-1": "Sítio"}))


def test_quarantine_and_divergence_refusals():
    assert quarantine_problems(1, 0) == ["1 cópia guardada danificada"]
    assert quarantine_problems(2, 3) == ["2 cópias guardadas danificadas", "3 registros de guarda ilegíveis"]
    assert quarantine_problems(0, 1) == ["1 registro de guarda ilegível"]
    assert quarantine_problems(0, 0) == []
    assert divergence_refusal(1).startswith("Há 1 divergência entre a base e as devoluções. Ela precisa de ")
    assert divergence_refusal(2).startswith("Há 2 divergências entre a base e as devoluções. Elas precisam de ")
    for text in [*quarantine_problems(1, 1), *quarantine_problems(2, 2), divergence_refusal(1), divergence_refusal(2)]:
        _clean(text)


def test_stuck_events_refusal():
    assert stuck_refusal(1, "A#4").startswith("1 evento recuperado não pode ser aplicado em ordem causal")
    assert stuck_refusal(2, "A#4-5").startswith("2 eventos recuperados não podem ser aplicados em ordem causal")
    assert "(A#4-5)" in stuck_refusal(2, "A#4-5") and stuck_refusal(2, "x").endswith("Nada foi aplicado.")


def test_field_differences_count_the_rest():
    stored = {f"c{i}": 0 for i in range(7)}
    six = describe_field_differences(stored, {f"c{i}": 1 for i in range(6)} | {"c6": 0})
    assert six.endswith("; e mais 1 campo") and "c5" not in six.split(";")[4]
    seven = describe_field_differences(stored, {f"c{i}": 1 for i in range(7)})
    assert seven.endswith("; e mais 2 campos")
    assert describe_field_differences({"a": 1}, {"a": 2}) == "a: enviado 2, ficaria 1"
    assert describe_field_differences({"a": 1}, {}) == "a: enviado ausente, ficaria 1"


def test_inventory_and_management_labels():
    assert InventoryView.kardex_count_text(0) == "0 movimentações exibidas"
    assert InventoryView.kardex_count_text(1) == "1 movimentação exibida"
    assert InventoryView.kardex_count_text(5) == "5 movimentações exibidas"
    assert InventoryView.legacy_units_text(1, 1) == (
        "1 registro antigo de 1 produto sem unidade. Saídas desse produto ficam bloqueadas até a conferência.")
    assert InventoryView.legacy_units_text(3, 2) == (
        "3 registros antigos de 2 produtos sem unidade. Saídas desses produtos ficam bloqueadas até a conferência.")
    assert LegacyUnitDialog.regularized_text(1, "Açaí", "kg") == "1 registro de Açaí regularizado em kg."
    assert LegacyUnitDialog.regularized_text(4, "Açaí", "kg") == "4 registros de Açaí regularizados em kg."
    assert ManagementView.detail_text("2026-12", 1, 0) == "Lançamentos de origem — dez/2026 — 1 registro, página 1"
    assert ManagementView.detail_text(None, 300, 1) == (
        "Lançamentos de origem — período completo — 300 registros, página 2")


def test_sync_screen_texts():
    one = SyncView.format_rejoin_preview(RejoinPreviewDTO("h", "Sede", local_only_events=1, local_entities=1))
    assert "Hoje esta estação tem 1 registro. Ele será substituído pelos da estação principal." in one
    assert "1 lançamento que só esta estação tem irá para uma planilha" in one
    many = SyncView.format_rejoin_preview(RejoinPreviewDTO("h", "Sede", local_only_events=3, local_entities=12))
    assert "Hoje esta estação tem 12 registros. Eles serão substituídos pelos da estação principal." in many
    assert "3 lançamentos que só esta estação tem irão para uma planilha" in many

    def accepted(events: int) -> str:
        return SyncView.format_join_accepted(JoinAcceptedDTO(
            join_id="j", hub_device_id="h", hub_device_name="Sede", sync_generation_id="g", entities_count=3,
            origin_frontiers=(), replaced_local_data=True, backup_path="b", report_path="r",
            local_only_events=events))

    assert "Planilha com 1 lançamento que só esta estação tinha:" in accepted(1)
    assert "Esse lançamento precisa ser relançado à mão." in accepted(1)
    assert "Planilha com 2 lançamentos que só esta estação tinha:" in accepted(2)
    assert "Esses lançamentos precisam ser relançados à mão." in accepted(2)

    assert SyncView.exclusion_warning(1).startswith(
        "Há 1 lançamento devolvido com outra versão para o mesmo número.\n\nSe continuar, a versão desta base é "
        "mantida e a versão divergente fica de fora, com o que se apoia nela (tudo continua guardado).")
    assert SyncView.exclusion_warning(2).startswith(
        "Há 2 lançamentos devolvidos com outra versão para o mesmo número.\n\nSe continuar, a versão desta base é "
        "mantida e as versões divergentes ficam de fora, com o que se apoia nelas (tudo continua guardado).")
    for text in [one, many, accepted(1), accepted(2), SyncView.exclusion_warning(1), SyncView.exclusion_warning(2)]:
        _clean(text)


def _string_texts(path: Path) -> list[tuple[int, str]]:
    kinds = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}
    source = path.read_text(encoding="utf-8")
    return [(tok.start[0], tok.string) for tok in tokenize.generate_tokens(io.StringIO(source).readline)
            if tok.type in kinds]


def test_no_message_in_src_uses_parenthesized_plural():
    root = Path(__file__).resolve().parents[2] / "src" / "coopera"
    found = [f"{path.relative_to(root)}:{line}: {text}"
             for path in sorted(root.rglob("*.py")) for line, text in _string_texts(path)
             if PARENTHESIZED.search(text)]
    assert not found, "\n".join(found)


def test_guard_sees_plain_and_formatted_strings(tmp_path):
    sample = tmp_path / "amostra.py"
    sample.write_text('a = "1 registro(s)"\nb = f"{n} posição(ões) ok"\nc = append(s)\n', encoding="utf-8")
    hits = [text for _, text in _string_texts(sample) if PARENTHESIZED.search(text)]
    assert len(hits) == 2, hits
