# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Todo termo que o programa grava na auditoria tem rótulo em português (achado 13 do teste de 25/12/2026).

Uma chave sem rótulo aparece na tela como está no código, em inglês. O teste percorre o código e acusa
a chave nova no mesmo dia em que ela nasce.
"""

from __future__ import annotations

import ast
import json
import re
from enum import Enum
from pathlib import Path

import pytest

import coopera
from coopera.application.dtos import AUDIT_ACTION_LABELS, AUDIT_ENTITY_LABELS
from coopera.application.sync import recovery_evidence
from coopera.domain import value_objects
from coopera.presentation.dialogs.audit_details_dialog import (
    _AUDIT_FIELD_LABELS,
    _AUDIT_VALUE_LABELS,
    format_audit_details_ptbr,
    format_audit_details_summary,
)

_CODE = re.compile(r"[A-Za-z]+(_[A-Za-z0-9]+)*")


def _is_audit_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    return "audit" in ast.unparse(node.func).lower() or any(word.arg == "entity_name" for word in node.keywords)


def _functions():
    for path in sorted(Path(coopera.__file__).parent.rglob("*.py")):
        if "migrations" in path.parts or "presentation" in path.parts:  # as telas só leem a auditoria
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                calls = [inner for inner in ast.walk(node) if _is_audit_call(inner)]
                if calls or "audit" in node.name.lower():
                    yield path.name, node, calls


def _written(function: ast.AST, calls: list[ast.Call]):
    """Os detalhes escritos na própria chamada e os montados antes, numa variável que a chamada recebe."""
    yield from calls
    if "audit" in function.name.lower():  # função que monta os detalhes para outra gravar
        yield function
    names = {
        name.id for call in calls for word in call.keywords if word.arg and word.arg.startswith("details")
        for name in ast.walk(word.value) if isinstance(name, ast.Name)
    }
    for node in ast.walk(function):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in names:
                    yield node.value
                elif isinstance(target, ast.Subscript) and ast.unparse(target.value) in names:
                    yield ast.Dict(keys=[target.slice], values=[node.value])


def _literal_pairs():
    for where, function, calls in _functions():
        for root in _written(function, calls):
            for node in ast.walk(root):
                if isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values, strict=True):
                        if isinstance(key, ast.Constant) and isinstance(key.value, str):
                            yield where, key.value, value


def test_every_field_written_to_the_audit_has_a_label():
    pairs = list(_literal_pairs())
    assert len({key for _where, key, _value in pairs}) > 250  # a varredura encontrou mesmo as gravações
    assert {f"{key} ({where})" for where, key, _value in pairs if key not in _AUDIT_FIELD_LABELS} == set()


def test_every_code_written_to_the_audit_has_a_label():
    choices = [
        (where, key, choice) for where, key, value in _literal_pairs()
        for choice in ([value.body, value.orelse] if isinstance(value, ast.IfExp) else [value])
    ]
    assert {
        f"{key}={value.value} ({where})" for where, key, value in choices
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
        and _CODE.fullmatch(value.value) and value.value not in _AUDIT_VALUE_LABELS
    } == set()


def test_every_event_passed_to_an_audit_helper_has_a_label():
    events = {"unverified_restore"}  # chega por ``record_wrong_operator_password``, que não tem "audit" no nome
    for _where, _function, calls in _functions():
        for call in calls:
            for value in [*call.args, *(word.value for word in call.keywords if word.arg == "event")]:
                if isinstance(value, ast.Constant) and re.fullmatch(r"[a-z]+(_[a-z]+)+", str(value.value)):
                    events.add(value.value)
    assert len(events) >= 6
    assert events - set(_AUDIT_VALUE_LABELS) == set()


def test_every_record_type_in_the_audit_has_a_label():
    names = {
        word.value.value for _where, _function, calls in _functions() for call in calls for word in call.keywords
        if word.arg == "entity_name" and isinstance(word.value, ast.Constant)
    }
    assert len(names) > 25
    assert names - set(AUDIT_ENTITY_LABELS) == set()


def test_every_domain_code_and_every_answer_to_a_request_has_a_label():
    codes = {
        f"{name}.{member.value}" for name, kind in vars(value_objects).items()
        if isinstance(kind, type) and issubclass(kind, Enum) and kind is not Enum
        and name not in {"Permission", "AuditAction"}  # permissão não vai aos detalhes; ação tem rótulo próprio
        for member in kind if member.value not in _AUDIT_VALUE_LABELS
    }
    assert codes == set()
    assert set(value_objects.AuditAction) == set(AUDIT_ACTION_LABELS)
    answers = {value for name, value in vars(recovery_evidence).items() if name.startswith("FRESHNESS_")}
    assert len(answers) >= 4 and answers - set(_AUDIT_VALUE_LABELS) == set()


@pytest.mark.parametrize("render", [
    format_audit_details_ptbr, lambda text: format_audit_details_summary(text, max_chars=500)])
def test_recovery_and_exchange_events_read_in_portuguese(render):
    shown = render(json.dumps({
        "event": "batch_exported", "freshness": "COMPROVADA",
        "recovered_ranges": [[4, 6], [9, 9]], "sequence_reuse_risk": False,
    }))
    assert "Evento: Lançamentos enviados em arquivo" in shown
    assert "Resposta ao pedido desta estação: Comprovada" in shown
    assert "Lançamentos recuperados: 4 a 6, 9" in shown
