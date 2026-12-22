# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Contrato de contenção da prova de criação experimental."""

import unittest
from types import SimpleNamespace


class CreationProbeTest(unittest.TestCase):
    def test_creator_uncontained_failure_preserves_all_handles(self):
        from tests.experimental_creation_probe import (
            ProbeContainmentError,
            run_suspended_creation_probe,
        )
        from tests.experimental_launcher_creation import UncontainedSuspendedProcessError

        closed = []

        class Backend:
            def create_job(self, _): return 10
            def close_handle(self, handle): closed.append(handle)

        def fail():
            raise UncontainedSuspendedProcessError(11, 12)

        with self.assertRaises(ProbeContainmentError) as err:
            run_suspended_creation_probe(Backend(), limits=object(), create=fail)
        self.assertEqual((err.exception.job_handle, err.exception.process_handle, err.exception.thread_handle), (10, 11, 12))
        self.assertEqual(closed, [])

    def test_failed_job_assignment_terminates_process_and_propagates_failure(self):
        from tests.experimental_creation_probe import run_suspended_creation_probe

        child = SimpleNamespace(process_handle=11, thread_handle=12, pid=13)
        events = []

        class Backend:
            def create_job(self, _): return 10
            def assign_process_to_job(self, *_): return False
            def terminate_process(self, process): events.append(("terminate", process))
            def wait_process_terminated(self, *_): return True, 1
            def query_job_active_processes(self, *_): return 0
            def close_handle(self, handle): events.append(("close", handle))

        with self.assertRaisesRegex(RuntimeError, "Atribuição ao Job recusada"):
            run_suspended_creation_probe(Backend(), limits=object(), create=lambda: child)
        self.assertEqual(events, [("terminate", 11), ("close", 12), ("close", 11), ("close", 10)])

    def test_creation_failure_closes_empty_job_and_preserves_original_error(self):
        from tests.experimental_creation_probe import run_suspended_creation_probe

        closed = []

        class Backend:
            def create_job(self, _): return 10
            def close_handle(self, handle): closed.append(handle)

        def fail():
            raise PermissionError("token recusado")

        with self.assertRaisesRegex(PermissionError, "token recusado"):
            run_suspended_creation_probe(Backend(), limits=object(), create=fail)
        self.assertEqual(closed, [10])

    def test_success_confirms_termination_before_closing_handles(self):
        from tests.experimental_creation_probe import run_suspended_creation_probe

        events = []
        child = SimpleNamespace(process_handle=11, thread_handle=12, pid=13)

        class Backend:
            def create_job(self, _limits):
                events.append("job")
                return 10

            def assign_process_to_job(self, job, process):
                events.append(("assign", job, process))
                return True

            def verify_suspended_launch(self, item, job):
                self_test.assertIs(item, child)
                events.append(("verify", job))

            def terminate_job(self, job, code):
                events.append(("terminate_job", job, code))

            def wait_process_terminated(self, process, _timeout):
                events.append(("wait", process))
                return True, 1

            def query_job_active_processes(self, job):
                events.append(("active", job))
                return 0

            def close_handle(self, handle):
                events.append(("close", handle))

        self_test = self
        report = run_suspended_creation_probe(Backend(), limits=object(), create=lambda: child)
        self.assertEqual(report, {"created": True, "assigned": True, "verified": True, "terminated": True, "job_empty": True})
        self.assertEqual(events, ["job", ("assign", 10, 11), ("verify", 10), ("terminate_job", 10, 1),
                                  ("wait", 11), ("active", 10), ("close", 12), ("close", 11), ("close", 10)])

    def test_denied_object_policy_contains_the_child_before_propagating(self):
        from unittest.mock import Mock

        from tests.experimental_creation_probe import run_suspended_creation_probe

        child = SimpleNamespace(process_handle=11, thread_handle=12, pid=13)
        backend = Mock()
        backend.create_job.return_value = 10
        backend.assign_process_to_job.return_value = True
        backend.wait_process_terminated.return_value = (True, 1)
        backend.query_job_active_processes.return_value = 0
        verify = Mock(side_effect=PermissionError("DACL divergente"))
        with self.assertRaisesRegex(PermissionError, "DACL divergente"):
            run_suspended_creation_probe(backend, limits=object(), create=lambda: child, verify_objects=verify)
        verify.assert_called_once_with(child, 10)
        backend.terminate_job.assert_called_once_with(10, 1)
        backend.resume_thread.assert_not_called()

    def test_unconfirmed_termination_preserves_process_and_job_handles(self):
        from tests.experimental_creation_probe import (
            ProbeContainmentError,
            run_suspended_creation_probe,
        )

        child = SimpleNamespace(process_handle=11, thread_handle=12, pid=13)
        closed = []

        class Backend:
            def create_job(self, _): return 10
            def assign_process_to_job(self, *_): return True
            def verify_suspended_launch(self, *_): pass
            def terminate_job(self, *_): pass
            def wait_process_terminated(self, *_): return False, None
            def close_handle(self, handle): closed.append(handle)

        with self.assertRaises(ProbeContainmentError) as err:
            run_suspended_creation_probe(Backend(), limits=object(), create=lambda: child)
        self.assertEqual((err.exception.job_handle, err.exception.process_handle, err.exception.thread_handle), (10, 11, 12))
        self.assertEqual(closed, [])
