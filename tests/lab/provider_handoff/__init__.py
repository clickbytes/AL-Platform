"""Durable admission for one approved provider-session continuation."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3


PROMPT = "Return only the synthetic label from the earlier message. Do not use tools."
OPERATION_ID = re.compile(r"[0-9a-f]{32}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Binding:
    project: str
    role: str
    sha: str
    thread_id: str
    checkout: str | Path
    session_id: str = "lab-thread"

    def public(self):
        return {"project": self.project, "role": self.role, "sha": self.sha, "sessionId": self.session_id}

    def stored(self):
        if not all(isinstance(value, str) and LABEL.fullmatch(value) for value in (
                self.project, self.role, self.thread_id, self.session_id)):
            raise ValueError("Invalid handoff binding labels")
        if not isinstance(self.sha, str) or not SHA.fullmatch(self.sha):
            raise ValueError("Invalid checkout revision")
        path = Path(self.checkout).resolve(strict=True)
        if not path.is_dir():
            raise ValueError("Checkout must be an existing directory")
        return json.dumps({**self.public(), "threadId": self.thread_id, "checkout": str(path)}, sort_keys=True)


class Store:
    def __init__(self, path, binding):
        self.path = path
        encoded = binding.stored()
        with self._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS binding (
                    slot INTEGER PRIMARY KEY CHECK (slot = 1), value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS followup (
                    slot INTEGER PRIMARY KEY CHECK (slot = 1), operationId TEXT NOT NULL,
                    status TEXT NOT NULL, response TEXT,
                    CHECK ((status = 'completed' AND response IS NOT NULL)
                        OR (status IN ('pending', 'unknown') AND response IS NULL))
                );
            """)
            db.execute("INSERT OR IGNORE INTO binding VALUES (1, ?)", (encoded,))
            if db.execute("SELECT value FROM binding WHERE slot = 1").fetchone()[0] != encoded:
                raise ValueError("Handoff binding does not match the stored session")

    @contextmanager
    def _connection(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    @staticmethod
    def _read(db):
        row = db.execute("SELECT operationId, status, response FROM followup WHERE slot = 1").fetchone()
        return dict(row) if row is not None else None

    def reserve(self, operation):
        with self._connection() as db:
            inserted = db.execute("INSERT OR IGNORE INTO followup VALUES (1, ?, 'pending', NULL)", (operation,))
            return inserted.rowcount == 1, self._read(db)

    def read(self):
        with self._connection() as db:
            return self._read(db)

    def finish(self, operation, response):
        status = "completed" if response is not None else "unknown"
        with self._connection() as db:
            updated = db.execute("""
                UPDATE followup SET status = ?, response = ?
                WHERE slot = 1 AND operationId = ? AND status = 'pending'
            """, (status, response, operation))
            if updated.rowcount != 1:
                raise RuntimeError("Unexpected handoff persistence state")
