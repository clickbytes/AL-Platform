"""Durable operation reservations for the isolated mobile lab."""

from contextlib import closing, contextmanager
import re
import sqlite3


_BINDING_KEYS = {"operationId", "project", "machine", "sha"}
_OPERATION_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{40}")
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


class Conflict(Exception):
    """The operation already has a different binding or state."""


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _validate_id(operation_id):
    if not _matches(_OPERATION_ID, operation_id):
        raise ValueError("Invalid operation ID")


def _read(connection, operation_id):
    row = connection.execute(
        "SELECT operationId, project, machine, sha, status, exitCode "
        "FROM operations WHERE operationId = ?", (operation_id,)
    ).fetchone()
    return dict(row) if row is not None else None


class Operations:
    def __init__(self, path_to_db, *, record_completion=None):
        self.path_to_db = path_to_db
        self.record_completion = record_completion
        with self._connection() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS operations (
                    operationId TEXT NOT NULL PRIMARY KEY,
                    project TEXT NOT NULL,
                    machine TEXT NOT NULL,
                    sha TEXT NOT NULL,
                    status TEXT NOT NULL,
                    exitCode INTEGER,
                    CHECK (
                        (status IN ('reserved', 'running') AND exitCode IS NULL)
                        OR (status = 'passed' AND exitCode IS NOT NULL AND exitCode = 0)
                        OR (status = 'failed' AND exitCode IS NOT NULL AND exitCode <> 0)
                    )
                )
            """)

    @contextmanager
    def _connection(self):
        with closing(sqlite3.connect(self.path_to_db, timeout=15)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection

    def reserve(self, binding):
        if not isinstance(binding, dict) or set(binding) != _BINDING_KEYS:
            raise ValueError("Invalid binding fields")
        operation_id = binding["operationId"]
        _validate_id(operation_id)
        if not (_matches(_SLUG, binding["project"]) and _matches(_SLUG, binding["machine"])
                and _matches(_SHA, binding["sha"])):
            raise ValueError("Invalid project, machine or revision")
        with self._connection() as connection:
            inserted = connection.execute("""
                INSERT INTO operations (operationId, project, machine, sha, status)
                VALUES (:operationId, :project, :machine, :sha, 'reserved')
                ON CONFLICT(operationId) DO NOTHING
            """, binding)
            row = _read(connection, operation_id)
            if any(row[key] != binding[key] for key in _BINDING_KEYS):
                raise Conflict("Operation ID has a different binding")
            return inserted.rowcount == 1, row

    def get(self, operation_id):
        _validate_id(operation_id)
        with self._connection() as connection:
            return _read(connection, operation_id)

    def started(self, operation_id):
        return self._transition(operation_id, "reserved", "running", None)

    def finish(self, operation_id, exit_code):
        if type(exit_code) is not int or not -(2 ** 63) <= exit_code < 2 ** 63:
            raise ValueError("Invalid exit code")
        return self._transition(operation_id, "running", "passed" if exit_code == 0 else "failed", exit_code)

    def _transition(self, operation_id, expected, status, exit_code):
        _validate_id(operation_id)
        with self._connection() as connection:
            updated = connection.execute("""
                UPDATE operations SET status = ?, exitCode = ?
                WHERE operationId = ? AND status = ?
            """, (status, exit_code, operation_id, expected))
            if updated.rowcount != 1:
                raise Conflict(f"Operation must be {expected}")
            row = _read(connection, operation_id)
            if exit_code is not None and self.record_completion is not None:
                self.record_completion(connection, row)
            return row
