"""Disposable localhost fault-injection server for one preconfigured lab action."""

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from threading import Event, Thread

from inbox import Denied, Gap, Inbox
from operations import Operations
from voice_http import ROUTES as VOICE_ROUTES, VoiceHttp, run_voice

# Deterministic Git fixture produced by check_jobs.make_checkout(root, "first").
TARGET = dict(project="demo", machine="ubuntu-lab", sha="ac608b5540a43a6cd1b097717b2da17eaf77a81f")


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Keep requests, operation IDs and tickets out of logs.

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, body=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        tickets = self.headers.get_all("X-Lab-Ticket", [])
        if len(tickets) == 1 and secrets.compare_digest(
                tickets[0].encode(), self.server.bridge.ticket.encode()):
            return True
        self.server.bridge.denied.set()
        self.reply(403)
        return False

    def do_GET(self):
        if not self.authorized():
            return
        bridge = self.server.bridge
        if self.path == "/target":
            return self.reply(200, bridge.target)
        if bridge.inbox is not None and (self.path == "/inbox" or self.path.startswith("/inbox?")):
            return self.read_inbox(bridge)
        job = "/jobs/" + bridge.target["operationId"]
        if self.path in (job, job + "/completion"):
            row = bridge.store.get(bridge.target["operationId"])
            if row:
                if self.path != job:
                    bridge.watching.set()
                    if row["status"] in ("running", "reserved"):
                        bridge.completed.wait(timeout=18)
                        if not self.authorized():
                            return
                        row = bridge.store.get(bridge.target["operationId"])
                bridge.lookups.append(row["status"])
                return self.reply(200, row)
        self.reply(404)

    def read_inbox(self, bridge):
        position = r"(0|[1-9][0-9]{0,18})"
        query = re.fullmatch(rf"/inbox\?after={position}(?:&grantStart={position})?", self.path)
        if not query:
            return self.reply(400)
        try:
            page = bridge.inbox.page("phone", TARGET["project"], after=int(query[1]), limit=8,
                                     grant_start=int(query[2]) if query[2] is not None else None)
        except Denied:
            return self.reply(403)
        except Gap as error:
            return self.reply(410, {"error": "cursor_gap", "after": error.after, "floor": error.floor})
        except ValueError:
            return self.reply(400)
        return self.reply(200, page)

    def read_json(self):
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or self.headers.get_content_type() != "application/json"
                or len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,3}", lengths[0])):
            raise ValueError("expected bounded JSON")
        raw = self.rfile.read(int(lengths[0]))
        if len(raw) != int(lengths[0]):
            raise ValueError("incomplete body")
        return json.loads(raw.decode("utf8"), object_pairs_hook=unique_fields)

    def read_binding(self):
        binding = self.read_json()
        if (not isinstance(binding, dict) or binding.keys() != self.server.bridge.target.keys()
                or not all(isinstance(v, str) for v in binding.values())):
            raise ValueError("invalid binding")
        return binding

    def do_POST(self):
        if not self.authorized():
            return
        bridge = self.server.bridge
        if bridge.voice is not None and self.path in VOICE_ROUTES:
            try:
                payload = self.read_json()
            except (ValueError, RecursionError):
                return self.reply(400)
            return self.reply(*bridge.voice.handle(self.path, self.headers["X-Lab-Ticket"], payload))
        if self.path != "/jobs":
            return self.reply(404)
        try:
            binding = self.read_binding()
        except (ValueError, RecursionError):
            return self.reply(400)
        if binding != bridge.target:
            return self.reply(409)
        bridge.submissions.append(binding["operationId"])
        created, row = bridge.store.reserve(binding)
        if not created:
            return self.reply(200, row)
        bridge.future = bridge.pool.submit(bridge.execute, binding)
        # Lose the first reply on purpose, after the durable admission decision.
        self.close_connection = True


class LabServer(ThreadingHTTPServer):
    # Drain accepted handlers before shutting down the single worker.
    daemon_threads = False


class Bridge:
    """One controller per private directory. Reservations survive bridge restarts."""

    def __init__(self, directory, worker, *, enable_inbox=False, enable_voice=False, voice_worker=None):
        if enable_voice and not callable(voice_worker):
            raise ValueError("An explicit lab worker is required for voice actions")
        directory = Path(directory)
        database = directory / "jobs.db"
        self.inbox = Inbox(directory / "inbox.db") if enable_inbox else None
        self.store = Operations(database, record_completion=self.inbox.record_completion if self.inbox else None)
        identity = directory / "operation"
        if not identity.exists():
            with identity.open("x", encoding="ascii") as output:
                output.write(secrets.token_hex(16))
        key = identity.read_text("ascii")
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError("invalid operation file")
        self.target = dict(TARGET, operationId=key)
        self.ticket = secrets.token_hex(16)
        self.voice = VoiceHttp(self.store, lambda: self.ticket, lambda binding: self.pool.submit(
            run_voice, self.store, voice_worker, binding)) if enable_voice else None
        self.worker = worker
        self.future = None
        self.watching = Event()
        self.completed = Event()
        self.denied = Event()
        self.lookups = []
        self.submissions = []

    def execute(self, binding):
        key = binding["operationId"]
        # An interrupted worker leaves an uncertain reservation. Never relaunch it.
        try:
            code = self.worker(binding, lambda: self.store.started(key))
            return self.store.finish(key, code)
        finally:
            self.completed.set()

    def __enter__(self):
        self.http = LabServer(("127.0.0.1", 0), Handler)
        self.http.bridge = self
        self.url = "http://127.0.0.1:" + str(self.http.server_port)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.thread = Thread(target=self.http.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.completed.set()
        self.http.shutdown()
        self.thread.join()
        self.http.server_close()
        self.pool.shutdown()
