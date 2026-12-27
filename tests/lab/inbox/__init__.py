"""SQLite source log and scoped client receipts for the offline inbox lab."""

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3


SCHEMA = """
CREATE TABLE IF NOT EXISTS streams (
    project TEXT PRIMARY KEY, head INTEGER NOT NULL DEFAULT 0, floor INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    project TEXT NOT NULL REFERENCES streams(project),
    source TEXT NOT NULL, attempt TEXT NOT NULL, event TEXT NOT NULL, sequence INTEGER NOT NULL,
    fingerprint BLOB NOT NULL, body TEXT,
    PRIMARY KEY (project, source, attempt, event), UNIQUE(project, sequence)
);
CREATE TABLE IF NOT EXISTS grants (
    client TEXT NOT NULL, project TEXT NOT NULL REFERENCES streams(project),
    start INTEGER NOT NULL, cursor INTEGER NOT NULL, PRIMARY KEY (client, project)
);
CREATE TABLE IF NOT EXISTS receipts (
    client TEXT NOT NULL, project TEXT NOT NULL, sequence INTEGER NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (client, project, sequence),
    FOREIGN KEY (client, project) REFERENCES grants(client, project) ON DELETE CASCADE
);
"""
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
EVENT_FIELDS = {"project", "source", "attempt", "event", "kind", "message"}


class Conflict(ValueError):
    """An immutable event or client cursor conflicts with persisted state."""


class Denied(PermissionError):
    """The client has no current grant for this project."""


class Gap(ValueError):
    def __init__(self, after, floor):
        super().__init__("History expired before this cursor")
        self.after = after
        self.floor = floor


def _validate_ids(*identifiers):
    if any(not isinstance(value, str) or not IDENTIFIER.fullmatch(value) for value in identifiers):
        raise ValueError("Invalid identifier")


def _validate_position(value, minimum=0):
    if type(value) is not int or not minimum <= value < 2 ** 63:
        raise ValueError("Invalid position or limit")


def _event_at(row):
    return dict(json.loads(row["body"]), sequence=row["sequence"])


class Inbox:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path, timeout=15)) as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def _transaction(self, *, write=True):
        with closing(sqlite3.connect(self.path, timeout=15)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection

    def append(self, item):
        with self._transaction() as db:
            return self._append(db, item, "main")

    def record_completion(self, db, job):
        """Join the operation's transaction using SQLite's multi-file rollback journal."""
        if not db.in_transaction:
            raise RuntimeError("The operation update must already hold its write transaction")
        db.execute("ATTACH DATABASE ? AS job_inbox", (str(Path(self.path).resolve(strict=True)),))
        # Take the second writer lock before checking its journal mode.
        db.execute("UPDATE job_inbox.streams SET head = head WHERE 0")
        files = {row["name"]: row["file"] for row in db.execute("PRAGMA database_list")}
        for schema in ("main", "job_inbox"):
            if (not files.get(schema) or db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] != "delete"
                    or db.execute(f"PRAGMA {schema}.synchronous").fetchone()[0] < 2):
                raise RuntimeError("Job completion requires two durable on-disk rollback journals")
        operation = job["operationId"]
        return self._append(db, dict(project=job["project"], source="jobs", attempt=operation,
                                     event="completed", kind=job["status"],
                                     message=f"Job {operation} {job['status']} (exit code {job['exitCode']})"),
                            "job_inbox")

    @staticmethod
    def _append(db, item, schema):
        if schema not in ("main", "job_inbox"):
            raise ValueError("Invalid inbox schema")
        if not isinstance(item, dict) or set(item) != EVENT_FIELDS:
            raise ValueError("Invalid event fields")
        identity = tuple(item[key] for key in ("project", "source", "attempt", "event"))
        _validate_ids(*identity, item["kind"])
        if not isinstance(item["message"], str) or not item["message"].strip():
            raise ValueError("Invalid event message")
        body = json.dumps(item, sort_keys=True, ensure_ascii=True)
        fingerprint = hashlib.sha256(body.encode("ascii")).digest()
        existing = db.execute(f"""
            SELECT sequence, fingerprint FROM {schema}.events
            WHERE project = ? AND source = ? AND attempt = ? AND event = ?
        """, identity).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise Conflict("Event identity already has different content")
            return {"sequence": existing["sequence"], "created": False}
        project = identity[0]
        db.execute(f"INSERT OR IGNORE INTO {schema}.streams (project) VALUES (?)", (project,))
        sequence = db.execute(f"UPDATE {schema}.streams SET head = head + 1 WHERE project = ? RETURNING head",
                              (project,)).fetchone()[0]
        db.execute(f"INSERT INTO {schema}.events VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (*identity, sequence, fingerprint, body))
        return {"sequence": sequence, "created": True}

    def grant(self, client, project):
        _validate_ids(client, project)
        with self._transaction() as db:
            db.execute("INSERT OR IGNORE INTO streams (project) VALUES (?)", (project,))
            db.execute("""
                INSERT OR IGNORE INTO grants (client, project, start, cursor)
                SELECT ?, project, head, head FROM streams WHERE project = ?
            """, (client, project))

    def revoke(self, client, project):
        _validate_ids(client, project)
        with self._transaction() as db:
            db.execute("DELETE FROM grants WHERE client = ? AND project = ?", (client, project))

    @staticmethod
    def _grant(db, client, project):
        row = db.execute("""
            SELECT start, cursor, head, floor FROM grants JOIN streams USING (project)
            WHERE client = ? AND project = ?
        """, (client, project)).fetchone()
        if row is None:
            raise Denied("Project unavailable")
        return row

    @staticmethod
    def _page_rows(db, project, after, limit, floor):
        if after < floor:
            raise Gap(after, floor)
        return db.execute("""
            SELECT sequence, body FROM events WHERE project = ? AND sequence > ? AND body IS NOT NULL
            ORDER BY sequence LIMIT ?
        """, (project, after, limit)).fetchall()

    def page(self, client, project, after, limit, *, grant_start=None):
        """Read an authorized page without advancing a cursor or creating receipts."""
        _validate_ids(client, project)
        _validate_position(after)
        if grant_start is not None:
            _validate_position(grant_start)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("Invalid page limit")
        with self._transaction(write=False) as db:
            grant = self._grant(db, client, project)
            if grant_start is not None and grant_start != grant["start"]:
                return {"project": project, "grantStart": grant["start"]}
            if not grant["start"] <= after <= grant["head"]:
                raise Conflict("Cursor is outside this client's readable range")
            rows = self._page_rows(db, project, after, limit, grant["floor"])
            return {"project": project, "head": grant["head"], "after": after,
                    "next": rows[-1]["sequence"] if rows else after,
                    "entries": [_event_at(row) for row in rows]}

    def replay(self, client, project, after=None, limit=20):
        _validate_ids(client, project)
        _validate_position(limit, minimum=1)
        if after is not None:
            _validate_position(after)
        with self._transaction() as db:
            grant = self._grant(db, client, project)
            cursor = grant["cursor"]
            after = cursor if after is None else after
            if not grant["start"] <= after <= cursor:
                raise Conflict("Cursor is outside this client's acknowledged range")
            rows = self._page_rows(db, project, after, limit, grant["floor"])
            new_entries = []
            for row in rows:
                inserted = db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, ?, ?)",
                                      (client, project, row["sequence"], row["body"]))
                if inserted.rowcount:
                    new_entries.append(_event_at(row))
            if rows and rows[-1]["sequence"] > cursor:
                cursor = rows[-1]["sequence"]
                db.execute("UPDATE grants SET cursor = ? WHERE client = ? AND project = ?",
                           (cursor, client, project))
            return {"cursor": cursor, "receivedCount": len(rows), "newEntries": new_entries}

    def view(self, client, project):
        _validate_ids(client, project)
        with self._transaction(write=False) as db:
            grant = self._grant(db, client, project)
            rows = db.execute("""
                SELECT sequence, body FROM receipts WHERE client = ? AND project = ? ORDER BY sequence
            """, (client, project))
            return {"cursor": grant["cursor"], "entries": [_event_at(row) for row in rows]}

    def prune(self, project, keep_latest):
        _validate_ids(project)
        _validate_position(keep_latest)
        with self._transaction() as db:
            stream = db.execute("SELECT head, floor FROM streams WHERE project = ?", (project,)).fetchone()
            if stream is None:
                raise ValueError("Unknown project")
            floor = max(stream["floor"], stream["head"] - keep_latest)
            db.execute("UPDATE events SET body = NULL WHERE project = ? AND sequence <= ? AND body IS NOT NULL",
                       (project, floor))
            db.execute("UPDATE streams SET floor = ? WHERE project = ?", (floor, project))
            return {"floor": floor, "retained": stream["head"] - floor}
