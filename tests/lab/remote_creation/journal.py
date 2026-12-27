"""Bind publication inputs and retain the exact approved Git commit across fresh clones."""

from contextlib import closing, contextmanager
import sqlite3

from . import ReviewRequired


class PublicationJournal:
    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS publications (
                    operation TEXT PRIMARY KEY, parent TEXT NOT NULL, parent_id TEXT NOT NULL, base TEXT NOT NULL,
                    component TEXT NOT NULL, task TEXT NOT NULL, pin TEXT NOT NULL,
                    child_id INTEGER, child_remote TEXT, candidate TEXT, bundle BLOB,
                    CHECK ((child_id IS NULL AND child_remote IS NULL AND candidate IS NULL AND bundle IS NULL)
                        OR (child_id IS NOT NULL AND child_remote IS NOT NULL AND candidate IS NOT NULL AND bundle IS NOT NULL))
                )
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def bind(self, operation, parent, parent_id, base, component, task, pin, head):
        binding = (parent, parent_id, base, component, task, pin)
        with self.transaction() as db:
            row = db.execute("""
                SELECT parent, parent_id, base, component, task, pin, candidate FROM publications WHERE operation = ?
            """, (operation,)).fetchone()
            if row is None:
                if head != base:
                    raise ReviewRequired("Parent is not the approved clean clone")
                db.execute("""
                    INSERT INTO publications (operation, parent, parent_id, base, component, task, pin)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (operation, *binding))
                return None
            if row[:-1] != binding:
                raise ReviewRequired("Operation has a different approved parent, task, path or child revision")
            return row[-1]

    def candidate(self, operation, repository, prepare):
        with self.transaction() as db:
            row = db.execute("""
                SELECT child_id, child_remote, candidate, bundle FROM publications WHERE operation = ?
            """, (operation,)).fetchone()
            if row[2] is not None:
                if row[:2] != (repository.id, repository.remote):
                    raise ReviewRequired("Recorded child identity or remote changed")
                return row[2:]
            commit, bundle = prepare()
            db.execute("""
                UPDATE publications SET child_id = ?, child_remote = ?, candidate = ?, bundle = ? WHERE operation = ?
            """, (repository.id, repository.remote, commit, bundle, operation))
            return commit, bundle
