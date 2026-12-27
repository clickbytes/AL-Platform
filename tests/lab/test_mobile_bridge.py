"""Verify the mobile bridge retry contract over loopback HTTP."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
import http.client
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlsplit

from mobile_bridge import Bridge


class HeldWorker:
    def __init__(self):
        self.entered = threading.Event()
        self.begin = threading.Event()
        self.started = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.bindings = []

    def __call__(self, binding, started):
        with self.lock:
            self.bindings.append(dict(binding))
        self.entered.set()
        if not self.begin.wait(timeout=10):
            raise RuntimeError("test worker was not allowed to start")
        started()
        self.started.set()
        if not self.release.wait(timeout=10):
            raise RuntimeError("test worker was not released")
        return 23

    def calls(self):
        with self.lock:
            return self.bindings.copy()


class MobileBridgeTest(unittest.TestCase):
    def request(self, bridge, method, path, *, ticket=None, body=None):
        url = urlsplit(bridge.url)
        self.assertEqual((url.scheme, url.hostname), ("http", "127.0.0.1"))
        self.assertIsNotNone(url.port)
        headers = {}
        if ticket is not None:
            headers["X-Lab-Ticket"] = ticket
        if body is not None:
            headers["Content-Type"] = "application/json"
            if not isinstance(body, bytes):
                body = json.dumps(body).encode("utf-8")
        connection = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            payload = response.read()
            return response.status, json.loads(payload)
        finally:
            connection.close()

    def wait_for_failed(self, bridge, path, target, worker):
        submissions = list(bridge.submissions)
        expected = {**target, "status": "failed", "exitCode": 23}
        with ThreadPoolExecutor(max_workers=1) as reader:
            response = reader.submit(self.request, bridge, "GET", path, ticket=bridge.ticket)
            try:
                self.assertTrue(bridge.watching.wait(timeout=2), "completion read was not accepted")
                with self.assertRaises(TimeoutError):
                    response.result(timeout=0.1)
                self.assertEqual(worker.calls(), [target])
            finally:
                worker.release.set()
            self.assertEqual(response.result(timeout=4), (200, expected))
        self.assertEqual(bridge.submissions, submissions)
        return expected

    def test_revoke_while_waiting_does_not_disclose_the_result(self):
        base = Path(tempfile.mkdtemp(prefix="al-mobile-denied-"))
        worker = HeldWorker()
        worker.begin.set()
        try:
            with Bridge(base, worker) as bridge, ThreadPoolExecutor(max_workers=1) as reader:
                try:
                    old = bridge.ticket
                    target = bridge.target
                    path = "/jobs/" + target["operationId"]
                    with self.assertRaises(http.client.RemoteDisconnected):
                        self.request(bridge, "POST", "/jobs", ticket=old, body=target)
                    self.assertTrue(worker.started.wait(timeout=3))
                    waiting = reader.submit(self.request, bridge, "GET", path + "/completion", ticket=old)
                    self.assertTrue(bridge.watching.wait(timeout=2))
                    bridge.ticket = secrets.token_hex(16)
                finally:
                    worker.release.set()
                self.assertEqual(waiting.result(timeout=4), (403, None))
                self.assertTrue(bridge.denied.is_set())
                self.assertEqual(bridge.lookups, [])
                status, result = self.request(bridge, "GET", path, ticket=bridge.ticket)
                self.assertEqual(status, 200)
                self.assertEqual(result, dict(target, status="failed", exitCode=23))
                self.assertEqual(worker.calls(), [target])
        except BaseException:
            print(f"Private diagnostic folder retained at {base}", file=sys.stderr)
            raise
        shutil.rmtree(base)

    def test_lost_ack_and_retry_use_one_attempt_across_restart(self):
        base = Path(tempfile.mkdtemp(prefix="al-mobile-bridge-test-"))
        success = False
        try:
            worker = HeldWorker()
            with Bridge(base, worker) as bridge:
                try:
                    old_ticket = bridge.ticket
                    self.assertRegex(old_ticket, r"^[0-9a-f]{32}$")
                    status, target = self.request(bridge, "GET", "/target", ticket=old_ticket)
                    self.assertEqual(status, 200)
                    self.assertEqual(set(target), {"operationId", "project", "machine", "sha"})
                    self.assertRegex(target["operationId"], r"^[0-9a-f]{32}$")
                    self.assertRegex(target["sha"], r"^[0-9a-f]{40}$")
                    self.assertEqual((target["project"], target["machine"]), ("demo", "ubuntu-lab"))
                    path = "/jobs/" + target["operationId"]
                    completion = path + "/completion"
                    sha = "0" * 40 if target["sha"] != "0" * 40 else "f" * 40
                    for method, route, ticket, body, expected in (
                        ("GET", "/target", None, None, 403),
                        ("POST", "/jobs", "?", target, 403),
                        ("GET", path, old_ticket, None, 404),
                        ("GET", completion, None, None, 403),
                        ("GET", completion, "?", None, 403),
                        ("GET", completion, old_ticket, None, 404),
                        ("POST", "/jobs", old_ticket, b'{"operationId":', 400),
                        ("POST", "/jobs", old_ticket, {"operationId": target["operationId"]}, 400),
                        ("POST", "/jobs", old_ticket, {**target, "command": "ignored"}, 400),
                        ("POST", "/jobs", old_ticket, {**target, "machine": "wrong-lab"}, 409),
                        ("POST", "/jobs", old_ticket, {**target, "sha": sha}, 409),
                    ):
                        status, _ = self.request(bridge, method, route, ticket=ticket, body=body)
                        self.assertEqual(status, expected, f"{method} {route}")
                    self.assertEqual(worker.calls(), [])
                    self.assertFalse(bridge.watching.is_set())
                    self.assertEqual(self.request(bridge, "GET", path, ticket=old_ticket)[0], 404)

                    with self.assertRaises(http.client.RemoteDisconnected):
                        self.request(bridge, "POST", "/jobs", ticket=old_ticket, body=target)
                    self.assertTrue(worker.entered.wait(timeout=3), "reservation did not reach worker")
                    reserved = {**target, "status": "reserved", "exitCode": None}
                    self.assertEqual(self.request(bridge, "GET", path, ticket=old_ticket), (200, reserved))
                    self.assertEqual(self.request(
                        bridge, "POST", "/jobs", ticket=old_ticket, body=target
                    ), (200, reserved))
                    worker.begin.set()
                    self.assertTrue(worker.started.wait(timeout=3), "worker did not start")
                    running = {**target, "status": "running", "exitCode": None}
                    self.assertEqual(self.request(bridge, "GET", path, ticket=old_ticket), (200, running))
                    self.assertEqual(self.request(
                        bridge, "POST", "/jobs", ticket=old_ticket, body={**target, "sha": sha}
                    )[0], 409)
                    self.assertEqual(self.request(
                        bridge, "POST", "/jobs", ticket=old_ticket, body=target
                    ), (200, running))
                    self.assertEqual(worker.calls(), [target])
                    result = self.wait_for_failed(bridge, completion, target, worker)
                    self.assertEqual(self.request(
                        bridge, "GET", completion, ticket=old_ticket
                    ), (200, result))
                finally:
                    worker.begin.set()
                    worker.release.set()

            restarted_worker = HeldWorker()
            restarted_worker.begin.set()
            restarted_worker.release.set()
            with Bridge(base, restarted_worker) as bridge:
                self.assertNotEqual(bridge.ticket, old_ticket)
                self.assertEqual(self.request(bridge, "GET", path, ticket=old_ticket)[0], 403)
                self.assertEqual(self.request(bridge, "GET", completion, ticket=old_ticket)[0], 403)
                self.assertEqual(self.request(bridge, "GET", "/target", ticket=bridge.ticket), (200, target))
                self.assertEqual(self.request(bridge, "GET", path, ticket=bridge.ticket), (200, result))
                self.assertEqual(self.request(
                    bridge, "GET", completion, ticket=bridge.ticket
                ), (200, result))
                self.assertEqual(self.request(
                    bridge, "POST", "/jobs", ticket=bridge.ticket, body=target
                ), (200, result))
            self.assertEqual(worker.calls(), [target])
            self.assertEqual(restarted_worker.calls(), [])
            success = True
        finally:
            if success:
                shutil.rmtree(base)
            else:
                print(f"Private diagnostic folder retained at {base}", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
