"""Local provider fixture with durable identity metadata and real bare Git remotes."""

from contextlib import closing
from pathlib import Path
import secrets
import sqlite3

from test_git_publication import git

from . import Repository, ReviewRequired


class LocalProvider:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(exist_ok=True)
        self.db = self.root / "provider.sqlite3"
        with closing(sqlite3.connect(self.db, timeout=15)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS instance (slot INTEGER PRIMARY KEY, key TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS repositories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, name TEXT NOT NULL,
                    visibility TEXT NOT NULL, UNIQUE(owner, name)
                );
            """)
            db.execute("INSERT OR IGNORE INTO instance VALUES (1, ?)", (secrets.token_hex(16),))
            self.key = db.execute("SELECT key FROM instance WHERE slot = 1").fetchone()[0]

    def _repository(self, row):
        if row is None:
            return None
        id, owner, name, visibility = row
        remote = self.root / f"repository-{id}.git"
        if not remote.is_dir():
            raise OSError("Fixture remote is unavailable")
        return Repository(id, owner, name, visibility, remote.as_uri())

    def by_name(self, owner, name):
        with closing(sqlite3.connect(self.db, timeout=15)) as db:
            row = db.execute("SELECT * FROM repositories WHERE owner = ? AND name = ?", (owner, name)).fetchone()
        return self._repository(row)

    def by_id(self, repository_id):
        with closing(sqlite3.connect(self.db, timeout=15)) as db:
            row = db.execute("SELECT * FROM repositories WHERE id = ?", (repository_id,)).fetchone()
        return self._repository(row)

    def create(self, owner, name, visibility):
        with closing(sqlite3.connect(self.db, timeout=15)) as db, db:
            try:
                inserted = db.execute("INSERT INTO repositories (owner, name, visibility) VALUES (?, ?, ?)",
                                      (owner, name, visibility))
            except sqlite3.IntegrityError:
                raise ReviewRequired("Provider destination is already occupied") from None
            id = inserted.lastrowid
            git(self.root, "init", "--bare", "--initial-branch=main", f"repository-{id}.git")
        return self.by_id(id)
