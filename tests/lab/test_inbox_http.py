"""Verify the opt-in inbox route over the real lab loopback HTTP bridge."""

from contextlib import closing
import http.client
import json
from pathlib import Path
import tempfile
import unittest

from mobile_bridge import Bridge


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
