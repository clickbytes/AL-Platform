"""Exercise the Polish typed preview and confirm protocol over localhost HTTP."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest

from mobile_bridge import Bridge
from check_jobs import retry_readonly
from voice.fixtures import targets


LINUX = "Uruchom testy projektu Łącznik API na ubuntu-lab."
WINDOWS = "Uruchom testy projektu Build Tools na windows-lab."


def _never_dispatch(*_):
    raise AssertionError("Voice route used the legacy job worker")


class Worker:
    def __init__(self):
        self.bindings = []

    def __call__(self, binding, started):
        self.bindings.append(binding)
        started()
        return 0


def _post(bridge, route, payload, *, ticket=None):
    data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Lab-Ticket": bridge.ticket if ticket is None else ticket}
    with closing(http.client.HTTPConnection("127.0.0.1", bridge.http.server_port, timeout=3)) as connection:
        connection.request("POST", f"/voice/{route}", data, headers)
        with connection.getresponse() as response:
            return response.status, json.loads(response.read())


class VoiceHttpTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "The fixed Windows voice worker requires Windows")
    def test_fixed_child_completes_while_host_command_pipe_stays_open(self):
        from android.avd.job import Job

        probe = """
from pathlib import Path
import sys
from threading import Thread
from check_android_voice import VoiceWorker
if sys.stdin.readline().strip() != "start":
    raise SystemExit(2)
worker = VoiceWorker(Path(sys.argv[1]))
binding = {key: worker.target[key] for key in ("project", "machine", "sha")}
binding["operationId"] = "1" * 32
def confirm():
    if worker(binding, lambda: None) == 23 and worker.starts == [binding["operationId"]]:
        print("completed", flush=True)
thread = Thread(target=confirm)
thread.start()
try:
    input()
except EOFError:
    pass
thread.join()
"""
        temp = Path(tempfile.mkdtemp(prefix="voice-command-pipe-"))
        try:
            with closing(Job("Local\\AL-VoicePipe-" + secrets.token_hex(16), owner=True)) as job, subprocess.Popen(
                [sys.executable, "-B", "-c", probe, str(temp)], cwd=Path(__file__).parent,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            ) as child, ThreadPoolExecutor(max_workers=1) as reader:
                try:
                    job.assign(child.pid)
                    child.stdin.write(b"start\n")
                    child.stdin.flush()
                    completed = reader.submit(child.stdout.readline)
                    self.assertEqual(completed.result(timeout=45).strip(), b"completed")
                    child.stdin.close()
                    self.assertEqual(child.wait(timeout=20), 0)
                finally:
                    job.stop()
        except BaseException:
            print(f"Private diagnostic folder retained at {temp}", file=sys.stderr)
            raise
        shutil.rmtree(temp, onexc=retry_readonly)

    def test_voice_route_requires_explicit_opt_in(self):
        with tempfile.TemporaryDirectory(prefix="voice-http-") as temp:
            with Bridge(temp, _never_dispatch) as bridge:
                self.assertEqual(_post(bridge, "preview", {"text": LINUX}), (404, None))
            with self.assertRaises(ValueError):
                Bridge(temp, _never_dispatch, enable_voice=True)

    def test_corrected_preview_two_projects_and_concurrent_idempotent_confirm(self):
        worker = Worker()
        with tempfile.TemporaryDirectory(prefix="voice-http-") as temp:
            with Bridge(temp, _never_dispatch, enable_voice=True, voice_worker=worker) as bridge:
                status, linux = _post(bridge, "preview", {"text": LINUX})
                self.assertEqual(status, 200)
                self.assertEqual(linux["status"], "ready")
                self.assertEqual((linux["action"]["project"], linux["action"]["machine"]), ("lacznik", "ubuntu-lab"))
                self.assertRegex(linux["preview"], r"^[0-9a-f]{32}$")
                status, windows = _post(bridge, "preview", {"text": WINDOWS})
                self.assertEqual(status, 200)
                windows_action = windows["action"]
                self.assertEqual((windows_action["project"], windows_action["machine"]), ("build-tools", "windows-lab"))
                self.assertNotEqual(windows_action["sha"], linux["action"]["sha"])
                self.assertEqual(_post(bridge, "confirm", {"preview": linux["preview"]}),
                                 (409, {"status": "cancelled"}))
                self.assertEqual(worker.bindings, [])
                request = {"preview": windows["preview"]}
                accepted = {"status": "accepted", "operationId": windows["preview"],
                            "machine": windows_action["machine"], "sha": windows_action["sha"]}
                with ThreadPoolExecutor(max_workers=4) as pool:
                    replies = list(pool.map(lambda _: _post(bridge, "confirm", request), range(8)))
                self.assertEqual(replies, [(200, accepted)] * 8)
                self.assertEqual(_post(bridge, "cancel", request), (409, {"status": "accepted"}))
                self.assertEqual(bridge.submissions, [])
                operation = accepted["operationId"]
            self.assertEqual(worker.bindings, [{"operationId": operation, "project": "build-tools",
                                                "machine": "windows-lab", "sha": windows_action["sha"]}])
            self.assertEqual(bridge.store.get(operation)["status"], "passed")

    def test_invalid_ambiguous_cancelled_stale_and_revoked_do_not_dispatch(self):
        worker = Worker()
        with tempfile.TemporaryDirectory(prefix="voice-http-") as temp:
            with Bridge(temp, _never_dispatch, enable_voice=True, voice_worker=worker) as bridge:
                for text, expected in (
                    ("Uruchom testy projektu API na ubuntu-lab.", "ambiguous"),
                    ("Uruchom testy projektu Cokolwiek na ubuntu-lab.", "unknown"),
                    ("Uruchom testy projektu Łącznik API na windows-lab.", "unknown"),
                    ("Uruchom powłokę na ubuntu-lab.", "invalid"),
                ):
                    with self.subTest(text=text):
                        self.assertEqual(_post(bridge, "preview", {"text": text}), (422, {"status": expected}))
                self.assertEqual(_post(bridge, "preview", {"text": LINUX, "command": "extra"}), (400, None))
                self.assertEqual(_post(bridge, "preview", b'{"text":"a","text":"b"}'), (400, None))
                cancelled = {"preview": _post(bridge, "preview", {"text": LINUX})[1]["preview"]}
                self.assertEqual(_post(bridge, "cancel", cancelled), (200, {"status": "cancelled"}))
                self.assertEqual(_post(bridge, "cancel", cancelled), (200, {"status": "cancelled"}))
                self.assertEqual(_post(bridge, "confirm", cancelled), (409, {"status": "cancelled"}))

                stale = {"preview": _post(bridge, "preview", {"text": LINUX})[1]["preview"]}
                updated = targets()
                updated[0]["sha"] = "0" * 40
                bridge.voice.target_catalog = lambda: updated
                self.assertEqual(_post(bridge, "confirm", stale), (409, {"status": "stale"}))
                self.assertEqual(_post(bridge, "confirm", stale), (409, {"status": "stale"}))

                revoked = {"preview": _post(bridge, "preview", {"text": WINDOWS})[1]["preview"]}
                previous = bridge.ticket
                bridge.ticket = secrets.token_hex(16)
                self.assertEqual(_post(bridge, "confirm", revoked, ticket=previous), (403, None))
                self.assertEqual(_post(bridge, "confirm", revoked), (403, {"status": "denied"}))
                self.assertEqual(_post(bridge, "cancel", revoked), (403, {"status": "denied"}))
                self.assertTrue(all(bridge.store.get(item["preview"]) is None for item in (cancelled, stale, revoked)))
            self.assertEqual(worker.bindings, [])

    def test_revocation_during_target_revalidation_blocks_admission(self):
        worker = Worker()
        with tempfile.TemporaryDirectory(prefix="voice-http-") as temp:
            with Bridge(temp, _never_dispatch, enable_voice=True, voice_worker=worker) as bridge:
                nonce = _post(bridge, "preview", {"text": LINUX})[1]["preview"]
                entered = Event()
                released = Event()

                def held_targets():
                    entered.set()
                    if not released.wait(timeout=3):
                        raise RuntimeError("revalidation was not released")
                    return targets()

                bridge.voice.target_catalog = held_targets
                with ThreadPoolExecutor(max_workers=1) as pool:
                    reply = pool.submit(_post, bridge, "confirm", {"preview": nonce}, ticket=bridge.ticket)
                    try:
                        self.assertTrue(entered.wait(timeout=2))
                        bridge.ticket = secrets.token_hex(16)
                    finally:
                        released.set()
                    self.assertEqual(reply.result(timeout=3), (403, {"status": "denied"}))
                self.assertIsNone(bridge.store.get(nonce))
            self.assertEqual(worker.bindings, [])


if __name__ == "__main__":
    unittest.main()
