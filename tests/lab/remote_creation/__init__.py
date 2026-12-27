"""Durable create-or-adopt admission for one configured lab repository provider."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import re
import sqlite3


SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    operation TEXT PRIMARY KEY, provider TEXT NOT NULL, owner TEXT NOT NULL, name TEXT NOT NULL,
    visibility TEXT NOT NULL, mode TEXT NOT NULL, approved_id INTEGER, repository_id INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS one_create ON approvals (provider, owner, name) WHERE mode = 'create';
"""
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
OPERATION = re.compile(r"[0-9a-f]{32}")


class ReviewRequired(ValueError):
    """The provider state cannot be matched to the owner's approved destination."""


@dataclass(frozen=True)
class Approval:
    operation: str
    owner: str
    name: str
    visibility: str
    mode: str = "create"
    approved_id: int | None = None


@dataclass(frozen=True)
class Repository:
    id: int
    owner: str
    name: str
    visibility: str
    remote: str


def _id(value):
    return type(value) is int and 0 < value < 2 ** 63


class Creation:
    def __init__(self, path, provider, owner):
        self.path = path
        self.provider = provider
        self.owner = owner
        with closing(sqlite3.connect(path, timeout=15)) as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _claim(self, approval):
        binding = (self.provider.key, approval.owner, approval.name, approval.visibility,
                   approval.mode, approval.approved_id)
        with self._transaction() as db:
            row = db.execute("""
                SELECT provider, owner, name, visibility, mode, approved_id, repository_id
                FROM approvals WHERE operation = ?
            """, (approval.operation,)).fetchone()
            if row is not None:
                if row[:-1] != binding:
                    raise ReviewRequired("Operation has a different approved destination")
                return False, row[-1]
            if approval.mode == "create" and db.execute("""
                SELECT 1 FROM approvals WHERE provider = ? AND owner = ? AND name = ? AND mode = 'create'
            """, binding[:3]).fetchone():
                raise ReviewRequired("Destination already has a creation attempt")
            db.execute("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                       (approval.operation, *binding))
            return True, None

    def _record(self, operation, repository_id):
        with self._transaction() as db:
            updated = db.execute("""
                UPDATE approvals SET repository_id = ? WHERE operation = ?
                AND (repository_id IS NULL OR repository_id = ?)
            """, (repository_id, operation, repository_id))
            if updated.rowcount != 1:
                raise ReviewRequired("Operation already records a different repository")

    def _locate(self, approval, repository_id):
        named = self.provider.by_name(approval.owner, approval.name)
        found = self.provider.by_id(repository_id)
        if (not isinstance(found, Repository) or found != named or not _id(found.id)
                or (found.id, found.owner, found.name, found.visibility)
                != (repository_id, approval.owner, approval.name, approval.visibility)):
            raise ReviewRequired("Remote identity, destination or visibility no longer matches")
        return found

    def validate(self, approval):
        if not isinstance(approval, Approval) or not all(isinstance(value, str) for value in (
                approval.operation, approval.owner, approval.name, approval.visibility, approval.mode)):
            raise ValueError("Invalid approval")
        if approval.owner != self.owner:
            raise ReviewRequired("Organization is outside this lab scope")
        if (not OPERATION.fullmatch(approval.operation) or not NAME.fullmatch(approval.owner)
                or not NAME.fullmatch(approval.name) or approval.visibility not in ("private", "public")
                or approval.mode not in ("create", "adopt")
                or (approval.mode == "create" and approval.approved_id is not None)
                or (approval.mode == "adopt" and not _id(approval.approved_id))):
            raise ValueError("Invalid repository approval")

    def resolve(self, approval):
        """Find the recorded remote, or make one initial, explicitly approved create call."""
        self.validate(approval)
        new, recorded_id = self._claim(approval)
        try:
            if recorded_id is not None:
                return self._locate(approval, recorded_id)
            if approval.mode == "adopt":
                repository_id = approval.approved_id
            else:
                if not new:
                    raise ReviewRequired("Creation has no recorded repository ID")
                if self.provider.by_name(approval.owner, approval.name) is not None:
                    raise ReviewRequired("A same-name remote requires explicit adoption")
                created = self.provider.create(approval.owner, approval.name, approval.visibility)
                if (not isinstance(created, Repository) or not _id(created.id)
                        or (created.owner, created.name, created.visibility)
                        != (approval.owner, approval.name, approval.visibility)):
                    raise ReviewRequired("Create response does not match the approved destination")
                self._record(approval.operation, created.id)
                return self._locate(approval, created.id)

            repository = self._locate(approval, repository_id)
            self._record(approval.operation, repository_id)
            return repository
        except OSError as error:
            raise ReviewRequired("Provider result unavailable; review before proceeding") from error
