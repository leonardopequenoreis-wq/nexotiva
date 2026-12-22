# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Prova de ambiente que devolve somente comparações por código de saída."""

import inspect

from tests.bootstrap_pytest import _set_disposable_user_environment
from tests.synthetic_appcontainer_controller import CHILD_BOOTSTRAP_DISPOSABLE_ENV_VARS

_EXIT_BASE = 0x50
_ALL_MATCH = (1 << len(CHILD_BOOTSTRAP_DISPOSABLE_ENV_VARS)) - 1
_NORMALIZED_EXIT_BASE = 0x100


def environment_arguments(expected_dir, *, normalize=False):
    code = f"""
import os
import sys

def match_variables():
    expected = os.path.normcase(os.path.normpath(sys.argv[1]))
    matched = 0
    for i, name in enumerate({CHILD_BOOTSTRAP_DISPOSABLE_ENV_VARS!r}):
        value = os.environ.get(name)
        if value and os.path.normcase(os.path.normpath(value)) == expected:
            matched |= 1 << i
    return matched
"""
    if normalize:
        code += inspect.getsource(_set_disposable_user_environment)
        code += f"""
startup = match_variables()
_set_disposable_user_environment(sys.argv[1])
sys.exit({_NORMALIZED_EXIT_BASE} | (startup << 4) | match_variables())
"""
    else:
        code += f"sys.exit({_EXIT_BASE} | match_variables())\n"
    return ["-I", "-S", "-B", "-c", code, str(expected_dir)]


def _matches(bits):
    return {name: bool(bits & (1 << i)) for i, name in enumerate(CHILD_BOOTSTRAP_DISPOSABLE_ENV_VARS)}


def observe_environment(backend, child, report):
    """Apenas para filho sintético com token e contenção já verificados."""
    backend.resume_thread(child.thread_handle)
    stopped, code = backend.wait_process_terminated(child.process_handle, 5000)
    if not stopped:
        report.update(status="INCONCLUSIVE", reason="TIMEOUT")
    elif code is not None and _NORMALIZED_EXIT_BASE <= code <= _NORMALIZED_EXIT_BASE + 0xFF:
        matches = _matches(code)
        report.update(status="PASSED" if all(matches.values()) else "FAILED", matches=matches,
                      startup_matches=_matches(code >> 4))
    elif code is not None and _EXIT_BASE <= code <= _EXIT_BASE + _ALL_MATCH:
        matches = _matches(code)
        report.update(status="PASSED" if all(matches.values()) else "FAILED", matches=matches)
    else:
        report.update(status="INCONCLUSIVE", reason="UNEXPECTED_EXIT", exit_code=code)
