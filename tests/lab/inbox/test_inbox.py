from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest

from inbox import Conflict, Denied, Gap, Inbox


EVENT = dict(project="alpha", source="host", attempt="run", event="one", kind="passed", message="OK")


class InboxTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="inbox-test-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "inbox.sqlite3"
        self.inbox = Inbox(self.path)
        self.inbox.grant("phone", "alpha")

    def test_receipt_write_is_rolled_back_if_cursor_update_fails(self):
        self.inbox.append(EVENT)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TRIGGER stop_cursor BEFORE UPDATE OF cursor ON grants
                BEGIN SELECT RAISE(ABORT, 'fixture failure'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture failure"):
            self.inbox.replay("phone", "alpha")
        self.assertEqual(self.inbox.view("phone", "alpha"), {"cursor": 0, "entries": []})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER stop_cursor")
        self.assertEqual(Inbox(self.path).replay("phone", "alpha"), {
            "cursor": 1, "receivedCount": 1, "newEntries": [dict(EVENT, sequence=1)],
        })

    def test_concurrent_duplicate_append_and_replay_stay_single(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            appended = list(pool.map(self.inbox.append, [EVENT] * 16))
            replayed = list(pool.map(lambda _: self.inbox.replay("phone", "alpha", after=0), range(16)))
        self.assertEqual([result["sequence"] for result in appended], [1] * 16)
        self.assertEqual(sum(result["created"] for result in appended), 1)
        self.assertEqual([result["receivedCount"] for result in replayed], [1] * 16)
        self.assertEqual(sum(len(result["newEntries"]) for result in replayed), 1)
        self.assertEqual(self.inbox.view("phone", "alpha"), {
            "cursor": 1, "entries": [dict(EVENT, sequence=1)],
        })

    def test_pages_retry_without_receipts_and_continue_at_exact_boundary(self):
        for number in range(1, 13):
            self.inbox.append(dict(EVENT, event=f"event-{number}"))
        first = self.inbox.page("phone", "alpha", after=0, limit=8)
        self.assertEqual(first, Inbox(self.path).page("phone", "alpha", after=0, limit=8))
        self.assertEqual((first["project"], first["head"], first["after"], first["next"]), ("alpha", 12, 0, 8))
        final = self.inbox.page("phone", "alpha", after=first["next"], limit=8)
        self.assertEqual((final["head"], final["after"], final["next"]), (12, 8, 12))
        self.assertEqual([entry["sequence"] for entry in first["entries"] + final["entries"]], list(range(1, 13)))
        self.assertEqual(self.inbox.page("phone", "alpha", 12, 8)["entries"], [])
        self.assertEqual(self.inbox.view("phone", "alpha"), {"cursor": 0, "entries": []})

    def test_page_rejects_bad_positions_and_expired_history(self):
        self.inbox.append(EVENT)
        self.inbox.grant("new-phone", "alpha")
        for after in (-1, True, 2 ** 63):
            with self.subTest(after=after), self.assertRaises(ValueError):
                self.inbox.page("phone", "alpha", after, 8)
        for limit in (0, True, 51):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.inbox.page("phone", "alpha", 0, limit)
        with self.assertRaises(Conflict):
            self.inbox.page("phone", "alpha", 2, 8)
        with self.assertRaises(Conflict):
            self.inbox.page("new-phone", "alpha", 0, 8)
        self.inbox.prune("alpha", keep_latest=0)
        with self.assertRaises(Gap) as error:
            self.inbox.page("phone", "alpha", 0, 8)
        self.assertEqual((error.exception.after, error.exception.floor), (0, 1))
        self.assertEqual(self.inbox.append(EVENT), {"sequence": 1, "created": False})
        with self.assertRaises(Conflict):
            self.inbox.append(dict(EVENT, message="Changed"))
        self.assertEqual(self.inbox.append(dict(EVENT, attempt="other")), {"sequence": 2, "created": True})

    def test_page_observes_one_snapshot_during_concurrent_append_and_revoke(self):
        self.inbox.append(EVENT)
        start = Barrier(3, timeout=5)

        def append():
            start.wait()
            self.inbox.append(dict(EVENT, event="two"))

        def revoke():
            start.wait()
            self.inbox.revoke("phone", "alpha")

        def page():
            start.wait()
            try:
                return self.inbox.page("phone", "alpha", after=0, limit=8)
            except Denied:
                return None

        with ThreadPoolExecutor(max_workers=3) as pool:
            writing = pool.submit(append)
            revoking = pool.submit(revoke)
            result = pool.submit(page).result(timeout=10)
            writing.result(timeout=10)
            revoking.result(timeout=10)
        if result is not None:
            self.assertIn(result["head"], (1, 2))
            self.assertEqual([entry["sequence"] for entry in result["entries"]], list(range(1, result["head"] + 1)))
        with self.assertRaises(Denied):
            self.inbox.page("phone", "alpha", after=0, limit=8)


if __name__ == "__main__":
    unittest.main()
