# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes de isolamento thread-safe e por ContextVar para SessionContext."""

from concurrent.futures import ThreadPoolExecutor

from coopera.application.dtos import UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import UnauthenticatedError
from coopera.domain.value_objects import UserRole


def test_session_context_isolation_across_threads():
    SessionContext.clear()

    user_a = UserDTO(
        id="usr-a",
        username="operador_a",
        full_name="Operador A",
        role=UserRole.TECNICO,
    )
    user_b = UserDTO(
        id="usr-b",
        username="operador_b",
        full_name="Operador B",
        role=UserRole.ADMINISTRADOR,
    )

    results = {}

    def worker_a():
        SessionContext.set_current_user(user_a)
        import time
        time.sleep(0.02)
        results["worker_a"] = SessionContext.get_current_username()

    def worker_b():
        SessionContext.set_current_user(user_b)
        import time
        time.sleep(0.02)
        results["worker_b"] = SessionContext.get_current_username()

    def worker_unauth():
        try:
            SessionContext.get_current_user()
            results["unauth"] = "should_not_happen"
        except UnauthenticatedError:
            results["unauth"] = "unauthenticated"

    with ThreadPoolExecutor(max_workers=3) as executor:
        f1 = executor.submit(worker_a)
        f2 = executor.submit(worker_b)
        f3 = executor.submit(worker_unauth)
        f1.result()
        f2.result()
        f3.result()

    assert results["worker_a"] == "operador_a"
    assert results["worker_b"] == "operador_b"
    assert results["unauth"] == "unauthenticated"


def test_scope_user_context_manager():
    SessionContext.clear()

    temp_user = UserDTO(
        id="usr-temp",
        username="temp_user",
        full_name="Usuário Temporário",
        role=UserRole.GESTOR,
    )

    assert SessionContext.is_authenticated() is False

    with SessionContext.scope_user(temp_user):
        assert SessionContext.is_authenticated() is True
        assert SessionContext.get_current_username() == "temp_user"

    assert SessionContext.is_authenticated() is False
