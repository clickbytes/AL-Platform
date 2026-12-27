"""Reserve a single alert publication and reconcile a missing reply from ntfy's cache."""

from contextlib import closing, contextmanager
import json
import re
import secrets
import sqlite3


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", value)


class Outbox:
    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS alerts (
                    scope TEXT NOT NULL, event TEXT NOT NULL, operation TEXT NOT NULL,
                    sequence TEXT NOT NULL UNIQUE, delivery TEXT NOT NULL,
                    remote_id TEXT, PRIMARY KEY (operation, event)
                )
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _reserve(self, scope, event, operation):
        with self.transaction() as db:
            inserted = db.execute("""
                INSERT INTO alerts VALUES (?, ?, ?, ?, 'reserved', NULL)
                ON CONFLICT(operation, event) DO NOTHING
            """, (scope, event, operation, secrets.token_hex(16)))
            row = db.execute("SELECT * FROM alerts WHERE operation=? AND event=?", (operation, event)).fetchone()
            if row["scope"] != scope:
                raise ValueError("This job event is already bound to another destination")
            return inserted.rowcount == 1, dict(row)

    def _sent(self, row, message):
        if not (isinstance(message, dict) and identifier(message.get("id"))
                and message.get("sequence_id") == row["sequence"]
                and message.get("topic") == row["scope"].rsplit("/", 1)[1]
                and message.get("event") == "message"
                and message.get("title") == "Project update"
                and message.get("message") == "A project needs attention"
                and message.get("click") == "al-lab://jobs/" + row["operation"]):
            raise ValueError("Remote receipt does not match the reserved notification")
        with self.transaction() as db:
            changed = db.execute("""
                UPDATE alerts SET delivery='sent', remote_id=?
                WHERE sequence=? AND (remote_id IS NULL OR remote_id=?)
            """, (message["id"], row["sequence"], message["id"]))
            if changed.rowcount != 1:
                raise ValueError("Conflicting remote receipts for the same alert")
        return {"status": "sent", "remoteId": message["id"], "sequence": row["sequence"]}

    def deliver(self, server, event, operation):
        if (not identifier(server.topic) or not identifier(event)
                or not isinstance(operation, str) or not re.fullmatch(r"[a-f0-9]{32}", operation)):
            raise ValueError("Invalid alert identity")
        created, row = self._reserve(server.url + "/" + server.topic, event, operation)
        if row["delivery"] == "sent":
            return {"status": "sent", "remoteId": row["remote_id"], "sequence": row["sequence"]}
        if created:
            payload = server.request("/" + server.topic, data=b"A project needs attention", headers={
                "Title": "Project update", "Authorization": "Bearer " + server.token,
                "X-Sequence-ID": row["sequence"], "Click": "al-lab://jobs/" + operation,
            })
            return self._sent(row, json.loads(payload))
        # A previous process may have sent the request. Reading is safe even if it is still running.
        cache = server.request("/" + server.topic + "/json?poll=1")
        records = [json.loads(line) for line in cache.splitlines() if line.strip()]
        matches = [item for item in records if item.get("sequence_id") == row["sequence"]]
        if len(matches) > 1:
            raise ValueError("More than one remote event used the reserved sequence")
        if matches:
            return self._sent(row, matches[0])
        return {"status": "unknown", "remoteId": None, "sequence": row["sequence"]}
