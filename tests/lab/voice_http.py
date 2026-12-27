"""Ticket-scoped preview and one-way admission of a typed test action."""

from dataclasses import asdict, dataclass
import re
import secrets
from threading import Lock

from voice import Action, Draft
from voice.fixtures import ALIASES, targets


ROUTES = {"/voice/preview", "/voice/confirm", "/voice/cancel"}
PREVIEW_ID = re.compile(r"[0-9a-f]{32}")
PREVIEW_ERRORS = {
    "Niejednoznaczny alias projektu.": "ambiguous",
    "Ambiguous target": "ambiguous",
    "Nieznany alias projektu.": "unknown",
    "No matching target": "unknown",
}


@dataclass
class Preview:
    ticket: str
    action: Action
    status: str = "pending"


def run_voice(store, worker, binding):
    operation = binding["operationId"]
    code = worker(binding, lambda: store.started(operation))
    return store.finish(operation, code)


class VoiceHttp:
    def __init__(self, store, current_ticket, schedule, target_catalog=targets):
        self.store = store
        self.current_ticket = current_ticket
        self.schedule = schedule
        self.target_catalog = target_catalog
        self.lock = Lock()
        self.previews = {}
        self.pending = None

    def handle(self, route, ticket, payload):
        if route not in ROUTES:
            return 404, None
        key = "text" if route == "/voice/preview" else "preview"
        if not isinstance(payload, dict) or set(payload) != {key} or not isinstance(payload[key], str):
            return 400, None
        value = payload[key]
        if key == "preview" and not PREVIEW_ID.fullmatch(value):
            return 400, None
        with self.lock:
            # The ticket may have changed while the HTTP handler read the body.
            if not secrets.compare_digest(ticket, self.current_ticket()):
                return 403, {"status": "denied"}
            if route == "/voice/preview":
                return self._preview(ticket, value)
            preview = self.previews.get(value)
            if preview is None:
                return 404, {"status": "unknown_preview"}
            if not secrets.compare_digest(ticket, preview.ticket):
                return 403, {"status": "denied"}
            if route == "/voice/cancel":
                return self._cancel(value, preview)
            return self._confirm(value, preview)

    def _preview(self, ticket, text):
        if self.pending is not None:
            self.previews[self.pending].status = "cancelled"
            self.pending = None
        try:
            action = Draft(text).preview(ALIASES, self.target_catalog())
        except ValueError as error:
            return 422, {"status": PREVIEW_ERRORS.get(str(error), "invalid")}
        key = secrets.token_hex(16)
        self.previews[key] = Preview(ticket, action)
        self.pending = key
        return 200, {"status": "ready", "preview": key, "action": asdict(action)}

    def _cancel(self, key, preview):
        if preview.status not in ("pending", "cancelled"):
            return 409, {"status": preview.status}
        preview.status = "cancelled"
        if self.pending == key:
            self.pending = None
        return 200, {"status": "cancelled"}

    def _confirm(self, key, preview):
        action = preview.action
        accepted = {"status": "accepted", "operationId": key, "machine": action.machine, "sha": action.sha}
        if preview.status == "accepted":
            return 200, accepted
        if preview.status != "pending":
            return 409, {"status": preview.status}

        self.pending = None
        try:
            current = Action.resolve(self.target_catalog(), action.project, action.role, action.machine)
        except ValueError:
            current = None
        if current != action:
            preview.status = "stale"
            return 409, {"status": "stale"}
        if not secrets.compare_digest(preview.ticket, self.current_ticket()):
            preview.status = "cancelled"
            return 403, {"status": "denied"}

        binding = dict(operationId=key, project=action.project, machine=action.machine, sha=action.sha)
        preview.status = "uncertain"
        created, _ = self.store.reserve(binding)
        if created:
            try:
                self.schedule(binding)
            except RuntimeError:
                # The durable reservation survives a failure to schedule. Do not retry it.
                return 409, {"status": "uncertain"}
        preview.status = "accepted"
        return 200, accepted
