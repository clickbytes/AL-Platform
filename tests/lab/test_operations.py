import concurrent.futures
from contextlib import closing
import multiprocessing
import os
import sqlite3
from pathlib import Path
import tempfile
import threading
import unittest

from operations import Conflict, Operations
from inbox import Inbox


_BINDING = {
    "operationId": "1" * 32,
    "project": "demo",
    "machine": "ubuntu-lab",
    "sha": "a" * 40,
}


def _reserve_in_process(path, barrier, results):
    store = Operations(path)
    barrier.wait(timeout=15)
    results.put(store.reserve(_BINDING))


def _reserve_then_exit(path):
    Operations(path).reserve(_BINDING)
    os._exit(41)


def _crash_during_completion(path, after_commit):
    inbox = Inbox(path.with_name("inbox.db"))

    def interrupted(connection, row):
        inbox.record_completion(connection, row)
        if not after_commit:
            os._exit(42)

    Operations(path, record_completion=interrupted).finish(_BINDING["operationId"], 23)
    os._exit(43)


class OperationTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "operations.sqlite"
        self.operation_id = _BINDING["operationId"]

    def test_thread_race_records_one_new_reservation(self):
        store = Operations(self.path)
        barrier = threading.Barrier(8)

        def reserve():
            barrier.wait(timeout=10)
            return store.reserve(_BINDING)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            requests = [pool.submit(reserve) for _ in range(8)]
            results = [request.result(timeout=20) for request in requests]
        self.assert_one_reservation(results)

    def test_process_race_records_one_new_reservation(self):
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(4)
        queue = ctx.Queue()
        self.addCleanup(queue.close)
        children = [
            ctx.Process(target=_reserve_in_process, args=(self.path, barrier, queue))
            for _ in range(4)
        ]
        for child in children:
            child.start()
            self.addCleanup(self.stop_child, child)
        results = [queue.get(timeout=20) for _ in children]
        for child in children:
            child.join(timeout=10)
            self.assertEqual(child.exitcode, 0)
        self.assert_one_reservation(results)

    def test_reservation_survives_exit_before_start(self):
        ctx = multiprocessing.get_context("spawn")
        child = ctx.Process(target=_reserve_then_exit, args=(self.path,))
        child.start()
        self.addCleanup(self.stop_child, child)
        child.join(timeout=15)
        self.assertEqual(child.exitcode, 41)
        store = Operations(self.path)
        expected = dict(_BINDING, status="reserved", exitCode=None)
        self.assertEqual(store.get(self.operation_id), expected)
        self.assertEqual(store.reserve(_BINDING), (False, expected))

    def test_process_exit_rolls_back_result_and_event_together(self):
        inbox = Inbox(self.path.with_name("inbox.db"))
        inbox.grant("phone", "demo")
        store = Operations(self.path, record_completion=inbox.record_completion)
        store.reserve(_BINDING)
        store.started(self.operation_id)
        for committed, exit_code, status, count in [(False, 42, "running", 0), (True, 43, "failed", 1)]:
            child = multiprocessing.get_context("spawn").Process(
                target=_crash_during_completion, args=(self.path, committed))
            child.start()
            self.addCleanup(self.stop_child, child)
            child.join(timeout=15)
            self.assertEqual(child.exitcode, exit_code)
            self.assertEqual(store.get(self.operation_id)["status"], status)
            page = inbox.page("phone", "demo", 0, 5)
            self.assertEqual((page["head"], len(page["entries"])), (count, count))

    def test_wal_on_either_file_refuses_completion_without_writes(self):
        for name in ("jobs", "inbox"):
            with self.subTest(wal=name):
                jobs_path = self.path.with_name(f"jobs-{name}.db")
                inbox_path = self.path.with_name(f"inbox-{name}.db")
                inbox = Inbox(inbox_path)
                inbox.grant("phone", "demo")
                store = Operations(jobs_path, record_completion=inbox.record_completion)
                store.reserve(_BINDING)
                store.started(self.operation_id)
                with closing(sqlite3.connect(jobs_path if name == "jobs" else inbox_path)) as db:
                    self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
                with self.assertRaisesRegex(RuntimeError, "rollback journals"):
                    store.finish(self.operation_id, 23)
                self.assertEqual(store.get(self.operation_id)["status"], "running")
                self.assertEqual(inbox.page("phone", "demo", 0, 1)["head"], 0)

    def test_same_id_cannot_be_rebound(self):
        store = Operations(self.path)
        _, expected = store.reserve(_BINDING)
        for key, value in (("project", "other"), ("machine", "windows-lab"), ("sha", "b" * 40)):
            with self.subTest(key=key), self.assertRaises(Conflict):
                store.reserve(dict(_BINDING, **{key: value}))
        self.assertEqual(store.get(self.operation_id), expected)

    def test_transitions_are_guarded_and_terminal_status_is_durable(self):
        for exit_code, terminal_status in ((0, "passed"), (23, "failed"), (-15, "failed")):
            with self.subTest(exit_code=exit_code):
                store = Operations(self.path.with_name(f"exit-{exit_code}.sqlite"))
                self.assertIsNone(store.get(self.operation_id))
                with self.assertRaises(Conflict):
                    store.started(self.operation_id)
                store.reserve(_BINDING)
                with self.assertRaises(Conflict):
                    store.finish(self.operation_id, exit_code)
                self.assertEqual(store.started(self.operation_id), dict(_BINDING, status="running", exitCode=None))
                with self.assertRaises(Conflict):
                    store.started(self.operation_id)
                expected = dict(_BINDING, status=terminal_status, exitCode=exit_code)
                self.assertEqual(store.finish(self.operation_id, exit_code), expected)
                with self.assertRaises(Conflict):
                    store.finish(self.operation_id, exit_code)
                with self.assertRaises(Conflict):
                    store.started(self.operation_id)
                reopened = Operations(store.path_to_db)
                self.assertEqual(reopened.get(self.operation_id), expected)
                self.assertEqual(reopened.reserve(_BINDING), (False, expected))

    def test_bad_arguments_are_rejected_without_state_change(self):
        store = Operations(self.path)
        for binding in (
            None, {}, dict(_BINDING, other="data"), dict(_BINDING, operationId="A" * 32),
            dict(_BINDING, sha="A" * 40), dict(_BINDING, sha="a" * 39), dict(_BINDING, sha=42),
            dict(_BINDING, project=""), dict(_BINDING, project="demo/subdir"),
            dict(_BINDING, machine=" "), dict(_BINDING, machine=None),
        ):
            with self.subTest(binding=binding), self.assertRaises(ValueError):
                store.reserve(binding)
        self.assertIsNone(store.get(self.operation_id))
        store.reserve(_BINDING)
        running = store.started(self.operation_id)
        for invalid_code in (None, True, 0.0, "23", 2 ** 63):
            with self.subTest(exit_code=invalid_code), self.assertRaises(ValueError):
                store.finish(self.operation_id, invalid_code)
        for action in (store.get, store.started):
            with self.assertRaises(ValueError):
                action("wrong-id")
        with self.assertRaises(ValueError):
            store.finish("wrong-id", 0)
        self.assertEqual(store.get(self.operation_id), running)

    def assert_one_reservation(self, results):
        self.assertEqual(sum(created for created, _ in results), 1)
        expected = dict(_BINDING, status="reserved", exitCode=None)
        self.assertTrue(all(row == expected for _, row in results))

    @staticmethod
    def stop_child(child):
        if child.is_alive():
            child.terminate()
        child.join(timeout=5)
        child.close()


if __name__ == "__main__":
    unittest.main()
