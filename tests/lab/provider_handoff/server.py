"""Loopback-only HTTP fixture for one Android follow-up to a fixed thread."""

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from threading import RLock, Thread

from mobile_bridge import unique_fields

from . import LABEL, OPERATION_ID, PROMPT, Store


LOOKUP = re.compile(r"/followup/([0-9a-f]{32})")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, body=None):
        data = json.dumps(body).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def supplied_ticket(self):
        headers = self.headers.get_all("X-Lab-Ticket", [])
        return headers[0] if len(headers) == 1 else ""

    def do_GET(self):
        bridge = self.server.bridge
        ticket = self.supplied_ticket()
        if not bridge.authorized(ticket):
            return self.reply(403)
        match = LOOKUP.fullmatch(self.path)
        if not match:
            return self.reply(404)
        status, body = bridge.lookup(ticket, match[1])
        if not bridge.authorized(ticket):
            return self.reply(403)
        return self.reply(status, body)

    def do_POST(self):
        bridge = self.server.bridge
        ticket = self.supplied_ticket()
        if not bridge.authorized(ticket):
            return self.reply(403)
        if self.path != "/followup":
            return self.reply(404)
        try:
            operation = self.read_operation()
        except (ValueError, RecursionError, TimeoutError):
            return self.reply(400)
        status, body, created = bridge.submit(ticket, operation)
        if created and bridge.drop_first_reply:
            self.close_connection = True
            return
        if not bridge.authorized(ticket):
            return self.reply(403)
        return self.reply(status, body)

    def read_operation(self):
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or self.headers.get_content_type() != "application/json"
                or len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,2}", lengths[0])):
            raise ValueError("Expected bounded JSON")
        raw = self.rfile.read(int(lengths[0]))
        if len(raw) != int(lengths[0]):
            raise ValueError("Incomplete body")
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
        if not isinstance(body, dict) or set(body) != {"operationId", "text"}:
            raise ValueError("Invalid follow-up fields")
        operation = body["operationId"]
        if not isinstance(operation, str) or not OPERATION_ID.fullmatch(operation) or body["text"] != PROMPT:
            raise ValueError("Follow-up is not approved")
        return operation


class Server(ThreadingHTTPServer):
    daemon_threads = False  # Drain accepted handlers before shutting down the worker.


class Handoff:
    def __init__(self, directory, binding, resume, *, drop_first_reply=False):
        if not callable(resume):
            raise ValueError("An explicit lab resume callback is required")
        self.binding = binding
        self.resume = resume
        self.store = Store(Path(directory) / "handoff.sqlite3", binding)
        self.ticket = secrets.token_hex(16)
        self.drop_first_reply = drop_first_reply
        self.lock = RLock()
        self.active = None

    def authorized(self, incoming):
        with self.lock:
            return self.ticket is not None and secrets.compare_digest(incoming.encode(), self.ticket.encode())

    def revoke(self):
        with self.lock:
            self.ticket = None

    def _body(self, row):
        if row["status"] == "pending" and self.active != row["operationId"]:
            # A prior controller owned this reservation. Its side effect is unknown.
            row["status"] = "unknown"
        return {**self.binding.public(), **row}

    def lookup(self, ticket, operation):
        with self.lock:
            if not self.authorized(ticket):
                return 403, None
            row = self.store.read()
            if row is None or row["operationId"] != operation:
                return 404, None
            return 200, self._body(row)

    def submit(self, ticket, operation):
        with self.lock:
            if not self.authorized(ticket):
                return 403, None, False
            created, row = self.store.reserve(operation)
            if row["operationId"] != operation:
                return 409, None, False
            if created:
                self.active = operation
                try:
                    self.pool.submit(self._resume, operation, ticket)
                except RuntimeError:
                    self.active = None
            body = self._body(row)
            return (202 if body["status"] == "pending" else 200), body, created

    def _resume(self, operation, ticket):
        # A queued admission can outlive its grant. Recheck at worker start.
        with self.lock:
            if not self.authorized(ticket):
                self.store.finish(operation, "cancelled")
                self.active = None
                return
        response = None
        try:
            result = self.resume(PROMPT)
            if isinstance(result, str) and LABEL.fullmatch(result):
                response = result
        except Exception:
            pass  # The provider may already have observed the request. Never retry it.
        finally:
            with self.lock:
                try:
                    self.store.finish(operation, "completed" if response is not None else "unknown", response)
                finally:
                    self.active = None

    def __enter__(self):
        self.http = Server(("127.0.0.1", 0), Handler)
        self.http.bridge = self
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.thread = Thread(target=self.http.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.http.shutdown()
        self.thread.join()
        self.http.server_close()
        self.pool.shutdown()
