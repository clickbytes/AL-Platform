"""Verify the opt-in inbox route over the real lab loopback HTTP bridge."""

from contextlib import closing
import http.client
import json
from pathlib import Path
import tempfile
import unittest

from inbox import Inbox
from mobile_bridge import Bridge, TARGET
from operations import Conflict, Operations


def _never_dispatch(*_):
    raise AssertionError("the inbox route must not dispatch jobs")


def _get(bridge, route, ticket, *, drop_body=False):
    with closing(http.client.HTTPConnection("127.0.0.1", bridge.http.server_port, timeout=3)) as connection:
        connection.request("GET", route, headers={"X-Lab-Ticket": ticket})
        with connection.getresponse() as response:
            if drop_body:
                return response.status, None
            return response.status, json.loads(response.read())


def _event(project, number):
    return dict(project=project, source="host", attempt="run", event=f"event-{number}",
                kind="passed", message=f"{project} result {number}")


class InboxHttpTest(unittest.TestCase):
    def test_grant_handshake_discards_old_scope_without_skipping_pruned_history(self):
        with tempfile.TemporaryDirectory(prefix="inbox-http-") as directory:
            with Bridge(directory, _never_dispatch, enable_inbox=True) as bridge:
                def page(after, start):
                    return _get(bridge, f"/inbox?after={after}&grantStart={start}", bridge.ticket)

                feed = bridge.inbox
                feed.append(_event("demo", 1))
                self.assertEqual(page(0, 0), (403, None))
                feed.grant("phone", "demo")
                feed.append(_event("demo", 2))
                self.assertEqual(page(0, 0), (200, {"project": "demo", "grantStart": 1}))
                self.assertEqual(page(1, 1)[1]["entries"], [dict(_event("demo", 2), sequence=2)])
                self.assertEqual(page(0, 1), (400, None))
                feed.revoke("phone", "demo")
                self.assertEqual(page(2, 1), (403, None))
                feed.grant("phone", "demo")
                self.assertEqual(page(2, 1), (200, {"project": "demo", "grantStart": 2}))
                feed.append(_event("demo", 3))
                feed.prune("demo", keep_latest=0)
                self.assertEqual(page(2, 1), (200, {"project": "demo", "grantStart": 2}))
                self.assertEqual(page(2, 2), (410, {"error": "cursor_gap", "after": 2, "floor": 3}))

    def test_existing_database_files_keep_their_grants_cursor_and_history(self):
        with tempfile.TemporaryDirectory(prefix="inbox-http-") as directory:
            root = Path(directory)
            job_id = "1" * 32
            (root / "operation").write_text(job_id, encoding="ascii")
            feed = Inbox(root / "inbox.db")
            feed.grant("phone", "demo")
            original = _event("demo", 1)
            feed.append(original)
            feed.replay("phone", "demo")
            operations = Operations(root / "jobs.db")
            operations.reserve(dict(TARGET, operationId=job_id))
            operations.started(job_id)
            with Bridge(root, _never_dispatch, enable_inbox=True) as bridge:
                self.assertEqual(bridge.inbox.view("phone", "demo"),
                                 dict(cursor=1, entries=[dict(original, sequence=1)]))
                bridge.store.finish(job_id, 23)
                self.assertEqual(_get(bridge, "/inbox?after=1", bridge.ticket)[1]["entries"][0]["sequence"], 2)

    def test_completed_operation_survives_restart_and_pruning(self):
        with tempfile.TemporaryDirectory(prefix="inbox-http-") as directory:
            with Bridge(directory, _never_dispatch, enable_inbox=True) as bridge:
                operation = bridge.target["operationId"]
                bridge.inbox.grant("phone", "demo")
                bridge.inbox.grant("phone", "private")
                bridge.store.reserve(bridge.target)
                self.assertEqual(_get(bridge, "/inbox?after=0", bridge.ticket)[1]["entries"], [])
                bridge.store.started(operation)
                self.assertEqual(_get(bridge, "/inbox?after=0", bridge.ticket)[1]["entries"], [])
                bridge.store.finish(operation, 23)
                item = dict(project="demo", source="jobs", attempt=operation, event="completed",
                            kind="failed", message=f"Job {operation} failed (exit code 23)", sequence=1)
                expected = dict(project="demo", head=1, after=0, next=1, entries=[item])
                self.assertEqual(_get(bridge, "/inbox?after=0", bridge.ticket), (200, expected))
                private = dict(bridge.target, project="private", operationId="f" * 32)
                bridge.store.reserve(private)
                bridge.store.started(private["operationId"])
                bridge.store.finish(private["operationId"], 0)
                self.assertEqual(bridge.inbox.page("phone", "private", 0, 1)["entries"][0]["kind"], "passed")
                old_ticket = bridge.ticket
            with Bridge(directory, _never_dispatch, enable_inbox=True) as bridge:
                self.assertEqual(_get(bridge, "/inbox?after=0", old_ticket), (403, None))
                self.assertEqual(_get(bridge, "/inbox?after=0", bridge.ticket), (200, expected))
                self.assertEqual(bridge.store.get(operation)["exitCode"], 23)
                bridge.inbox.prune("demo", keep_latest=0)
            with Bridge(directory, _never_dispatch, enable_inbox=True) as bridge:
                with self.assertRaises(Conflict):
                    bridge.store.finish(operation, 23)
                self.assertEqual(_get(bridge, "/inbox?after=0", bridge.ticket),
                                 (410, dict(error="cursor_gap", after=0, floor=1)))
                self.assertEqual(_get(bridge, "/inbox?after=1", bridge.ticket)[1]["entries"], [])
                bridge.inbox.revoke("phone", "demo")
                self.assertEqual(_get(bridge, "/inbox?after=1", bridge.ticket), (403, None))

    def test_route_is_opt_in(self):
        with tempfile.TemporaryDirectory(prefix="inbox-http-") as temporary:
            with Bridge(Path(temporary), _never_dispatch) as bridge:
                self.assertEqual(_get(bridge, "/inbox?after=0", bridge.ticket), (404, None))

    def test_retries_are_paged_and_scoped_without_host_receipts(self):
        with tempfile.TemporaryDirectory(prefix="inbox-http-") as temporary:
            with Bridge(Path(temporary), _never_dispatch, enable_inbox=True) as bridge:
                for project in ("demo", "private"):
                    bridge.inbox.grant("phone", project)
                    for number in range(11):
                        bridge.inbox.append(_event(project, number))
                self.assertEqual(_get(bridge, "/inbox?after=0", "wrong-ticket"), (403, None))
                self.assertEqual(_get(bridge, "/inbox?after=0", bridge.ticket, drop_body=True), (200, None))
                status, page = _get(bridge, "/inbox?after=0", bridge.ticket)
                self.assertEqual(status, 200)
                self.assertEqual((page["project"], page["head"], page["after"], page["next"]), ("demo", 11, 0, 8))
                self.assertEqual([entry["sequence"] for entry in page["entries"]], list(range(1, 9)))
                self.assertTrue(all(entry["project"] == "demo" for entry in page["entries"]))
                self.assertEqual(_get(bridge, "/inbox?after=8", bridge.ticket)[1]["next"], 11)
                self.assertEqual(bridge.inbox.view("phone", "demo"), {"cursor": 0, "entries": []})
                for query in ("", "?after=-1", "?after=12", "?after=9223372036854775808",
                              "?after=0&after=0", "?after=0&project=private", "?after=0&client=other"):
                    with self.subTest(query=query):
                        self.assertEqual(_get(bridge, "/inbox" + query, bridge.ticket), (400, None))
                bridge.inbox.prune("demo", keep_latest=2)
                self.assertEqual(_get(bridge, "/inbox?after=8", bridge.ticket),
                                 (410, {"error": "cursor_gap", "after": 8, "floor": 9}))
                bridge.inbox.revoke("phone", "demo")
                self.assertEqual(_get(bridge, "/inbox?after=8", bridge.ticket), (403, None))
                self.assertEqual(bridge.lookups, [])
                self.assertEqual(bridge.submissions, [])


if __name__ == "__main__":
    unittest.main()
