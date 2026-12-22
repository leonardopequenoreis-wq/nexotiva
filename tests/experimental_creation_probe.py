# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Coordenação de prova suspensa; nunca retoma ou aprova entrada operacional."""

from tests.experimental_launcher_creation import UncontainedSuspendedProcessError


class ProbeContainmentError(RuntimeError):
    """Preserva os handles se o término ou esvaziamento não forem comprovados."""

    def __init__(self, job_handle: int, process_handle: int, thread_handle: int):
        super().__init__("Contenção não confirmada; handles preservados para diagnóstico.")
        self.job_handle = job_handle
        self.process_handle = process_handle
        self.thread_handle = thread_handle


def run_suspended_creation_probe(backend, *, limits, create, verify_objects=None, create_job=None):
    """Atribui e mede o filho; encerra-o sem retomá-lo e confirma Job vazio.

    O backend deve ser local ao controlador. O chamador preserva o diagnóstico
    e é responsável por conter handles retornados por ProbeContainmentError.
    """
    job = (backend.create_job if create_job is None else create_job)(limits)
    child = None
    assigned = False
    original_error = None
    try:
        child = create()
        assigned = backend.assign_process_to_job(job, child.process_handle)
        if not assigned:
            raise RuntimeError("Atribuição ao Job recusada.")
        backend.verify_suspended_launch(child, job)
        if verify_objects is not None:
            verify_objects(child, job)
    except UncontainedSuspendedProcessError as exc:
        raise ProbeContainmentError(job, exc.process_handle, exc.thread_handle) from exc
    except BaseException as exc:
        original_error = exc

    if child is None:
        backend.close_handle(job)
        if original_error is not None:
            raise original_error
        raise RuntimeError("Criação sem processo.")

    try:
        if assigned:
            backend.terminate_job(job, 1)
        else:
            backend.terminate_process(child.process_handle)
        terminated, _ = backend.wait_process_terminated(child.process_handle, 5000)
        if not terminated or backend.query_job_active_processes(job) != 0:
            raise RuntimeError("Término ou esvaziamento do Job não confirmado.")
    except BaseException as exc:
        raise ProbeContainmentError(job, child.process_handle, child.thread_handle) from exc
    backend.close_handle(child.thread_handle)
    backend.close_handle(child.process_handle)
    backend.close_handle(job)
    if original_error is not None:
        raise original_error
    return {"created": True, "assigned": True, "verified": True, "terminated": True, "job_empty": True}
