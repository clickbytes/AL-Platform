"""Exercise the local handoff over HTTP and across a hard controller exit."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import time
import unittest

from . import Binding, PROMPT
from .server import Handoff


OPERATION = "a" * 32
OTHER = "b" * 32
RESULT = "synthetic-label-8f"
PRIVATE_THREAD = "provider-private-thread"
BODY = {"operationId": OPERATION, "text": PROMPT}
CRASH = """
import http.client, json, os, sys
from pathlib import Path
from threading import Event
from provider_handoff import Binding, PROMPT
from provider_handoff.server import Handoff

directory = Path(sys.argv[1])
binding = Binding('demo', 'tests', '1' * 40, 'provider-private-thread', directory / 'checkout')
def interrupt(text):
    assert text == PROMPT
    with (directory / 'callback-started').open('x') as witness:
        witness.write('start\\n')
    os._exit(73)

with Handoff(directory, binding, interrupt, drop_first_reply=True) as bridge:
    client = http.client.HTTPConnection('127.0.0.1', bridge.http.server_port, timeout=3)
    client.request('POST', '/followup', json.dumps({'operationId': 'a' * 32, 'text': PROMPT}),
                   {'Content-Type': 'application/json', 'X-Lab-Ticket': bridge.ticket})
    try:
        client.getresponse().read()
    except (http.client.RemoteDisconnected, ConnectionResetError):
        pass
    if not Event().wait(5):
        raise RuntimeError('Fixture interruption did not occur')
"""


@contextmanager
def _fixture():
    directory = Path(tempfile.mkdtemp(prefix="provider-handoff-"))
    checkout = directory / "checkout"
    checkout.mkdir()
    try:
        yield directory, Binding("demo", "tests", "1" * 40, PRIVATE_THREAD, checkout)
    except BaseException:
        print(f"Private diagnostic files retained at {directory}", file=sys.stderr)
        raise
    shutil.rmtree(directory)


def _request(bridge, method, path, body=None, *, ticket=None):
    headers = {"X-Lab-Ticket": bridge.ticket if ticket is None else ticket}
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    with closing(http.client.HTTPConnection("127.0.0.1", bridge.http.server_port, timeout=3)) as client:
        client.request(method, path, body, headers)
        with client.getresponse() as response:
            return response.status, json.loads(response.read())


def _never_resume(_):
    raise AssertionError("This fixture should not schedule a new provider continuation")


class HandoffTest(unittest.TestCase):
    def test_lost_ack_and_parallel_retries_use_one_provider_call(self):
        calls = []
        entered = Event()
        released = Event()

        def held(text):
            calls.append(text)
            entered.set()
            if not released.wait(timeout=5):
                raise RuntimeError("Resume was not released")
            return RESULT

        with _fixture() as (directory, binding):
            path = "/followup/" + OPERATION
            expected = {**binding.public(), "operationId": OPERATION, "status": "pending", "response": None}
            with Handoff(directory, binding, held, drop_first_reply=True) as bridge:
                previous = bridge.ticket
                try:
                    with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
                        _request(bridge, "POST", "/followup", BODY)
                    self.assertTrue(entered.wait(timeout=3))
                    with ThreadPoolExecutor(max_workers=4) as readers:
                        replies = list(readers.map(lambda _: _request(bridge, "POST", "/followup", BODY), range(8)))
                    self.assertEqual(replies, [(202, expected)] * 8)
                    self.assertEqual(_request(bridge, "GET", path), (200, expected))
                    self.assertEqual(_request(bridge, "POST", "/followup", dict(BODY, operationId=OTHER)), (409, None))
                finally:
                    released.set()
            expected.update(status="completed", response=RESULT)
            repeated = []
            with Handoff(directory, binding, repeated.append) as restarted:
                self.assertEqual(_request(restarted, "GET", path, ticket=previous), (403, None))
                self.assertEqual(_request(restarted, "GET", path), (200, expected))
                self.assertEqual(_request(restarted, "POST", "/followup", BODY), (200, expected))
            self.assertEqual(calls, [PROMPT])
            self.assertEqual(repeated, [])
            with self.assertRaisesRegex(ValueError, "stored session"):
                Handoff(directory, replace(binding, thread_id="different-thread"), _never_resume)

    def test_controlled_restart_with_unknown_provider_result_does_not_repeat(self):
        with _fixture() as (directory, binding):
            proxy = ["rtk", "proxy"] if shutil.which("rtk") else []
            crashed = subprocess.run([*proxy, sys.executable, "-B", "-c", CRASH, str(directory)],
                                     cwd=Path(__file__).resolve().parents[1], timeout=15, check=False)
            self.assertEqual(crashed.returncode, 73)
            self.assertEqual((directory / "callback-started").read_text(), "start\n")
            repeated = []
            with Handoff(directory, binding, repeated.append) as bridge:
                unknown = {**binding.public(), "operationId": OPERATION, "status": "unknown", "response": None}
                self.assertEqual(_request(bridge, "GET", "/followup/" + OPERATION), (200, unknown))
                self.assertEqual(_request(bridge, "POST", "/followup", BODY), (200, unknown))
                self.assertEqual(_request(bridge, "POST", "/followup", dict(BODY, operationId=OTHER)), (409, None))
            self.assertEqual(repeated, [])

    def test_revocation_hides_completed_result_and_denies_further_calls(self):
        with _fixture() as (directory, binding):
            calls = []

            def resume(text):
                calls.append(text)
                return RESULT

            with Handoff(directory, binding, resume) as bridge:
                ticket = bridge.ticket
                self.assertEqual(_request(bridge, "POST", "/followup", BODY)[0], 202)
                path = "/followup/" + OPERATION
                deadline = time.monotonic() + 3
                while True:
                    status, payload = _request(bridge, "GET", path, ticket=ticket)
                    self.assertEqual(status, 200)
                    if payload["status"] == "completed" or time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
                self.assertEqual(payload["response"], RESULT)
                self.assertNotIn(PRIVATE_THREAD, json.dumps(payload))
                self.assertNotIn(str(binding.checkout), json.dumps(payload))
                reading = Event()
                continue_read = Event()
                lookup = bridge.lookup

                def held_lookup(*arguments):
                    reading.set()
                    if not continue_read.wait(timeout=3):
                        raise RuntimeError("Lookup was not released")
                    return lookup(*arguments)

                bridge.lookup = held_lookup
                with ThreadPoolExecutor(max_workers=1) as reader:
                    waiting = reader.submit(_request, bridge, "GET", path, ticket=ticket)
                    try:
                        self.assertTrue(reading.wait(timeout=2))
                        bridge.revoke()
                    finally:
                        continue_read.set()
                    self.assertEqual(waiting.result(timeout=3), (403, None))
                self.assertEqual(_request(bridge, "GET", path, ticket=ticket), (403, None))
                self.assertEqual(_request(bridge, "POST", "/followup", BODY, ticket=ticket), (403, None))
            self.assertEqual(calls, [PROMPT])

    def test_revocation_cancels_a_reserved_followup_before_worker_start(self):
        with _fixture() as (directory, binding):
            gate, calls = Event(), []
            with Handoff(directory, binding, calls.append) as bridge:
                # Occupy the single worker until the HTTP admission has returned.
                bridge.pool.submit(gate.wait, 5)
                try:
                    self.assertEqual(_request(bridge, "POST", "/followup", BODY)[0], 202)
                    bridge.revoke()
                finally:
                    gate.set()
            self.assertEqual(calls, [])
            with Handoff(directory, binding, _never_resume) as reopened:
                answer = _request(reopened, "GET", "/followup/" + OPERATION)
                self.assertEqual(answer, (200, {**binding.public(), "operationId": OPERATION,
                                               "status": "cancelled", "response": None}))

    def test_unapproved_requests_do_not_reserve_or_dispatch(self):
        with _fixture() as (directory, binding):
            with Handoff(directory, binding, _never_resume) as bridge:
                for payload in (dict(BODY, text="Run a command"), dict(BODY, operationId=42),
                                dict(BODY, threadId="foreign"), dict(BODY, text="x" * 1200),
                                b'{"text":"x","text":"y"}'):
                    with self.subTest(payload=type(payload).__name__):
                        self.assertEqual(_request(bridge, "POST", "/followup", payload), (400, None))
                self.assertEqual(_request(bridge, "POST", "/followup", BODY, ticket="bad"), (403, None))
                self.assertEqual(_request(bridge, "POST", "/other", BODY), (404, None))
                self.assertEqual(_request(bridge, "GET", "/followup/" + OPERATION), (404, None))
                self.assertIsNone(bridge.store.read())


if __name__ == "__main__":
    unittest.main()
