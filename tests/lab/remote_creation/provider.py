"""Local provider fixture with durable identity metadata and real bare Git remotes."""

from contextlib import closing
from pathlib import Path
import secrets
import sqlite3

from test_git_publication import git

from . import Repository, ReviewRequired


def bare_identity(root):
    identity = root.stat()
    if not identity.st_ino or git(root, "rev-parse", "--is-bare-repository") != "true":
        raise ReviewRequired("Local bare repository identity is unavailable")
    return f"{identity.st_dev}:{identity.st_ino}"


_REPOSITORIES = """
    SELECT r.id, r.owner, r.name, r.visibility, d.identity
    FROM repositories r LEFT JOIN directory_ids d ON r.id = d.repository_id
"""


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
                CREATE TABLE IF NOT EXISTS directory_ids (
                    repository_id INTEGER PRIMARY KEY, identity TEXT NOT NULL
                );
            """)
            db.execute("INSERT OR IGNORE INTO instance VALUES (1, ?)", (secrets.token_hex(16),))
            self.key = db.execute("SELECT key FROM instance WHERE slot = 1").fetchone()[0]

    def _repository(self, row):
        if row is None:
            return None
        id, owner, name, visibility, identity = row
        remote = self.root / f"repository-{id}.git"
        if not remote.is_dir():
            raise OSError("Fixture remote is unavailable")
        if remote.is_symlink() or bare_identity(remote) != identity:
            raise ReviewRequired("Child repository directory identity changed or was never recorded")
        return Repository(id, owner, name, visibility, remote.as_uri())

    def by_name(self, owner, name):
        with closing(sqlite3.connect(self.db, timeout=15)) as db:
            row = db.execute(_REPOSITORIES + "WHERE r.owner = ? AND r.name = ?", (owner, name)).fetchone()
        return self._repository(row)

    def by_id(self, repository_id):
        with closing(sqlite3.connect(self.db, timeout=15)) as db:
            row = db.execute(_REPOSITORIES + "WHERE r.id = ?", (repository_id,)).fetchone()
        return self._repository(row)

    def create(self, owner, name, visibility):
        with closing(sqlite3.connect(self.db, timeout=15)) as db, db:
            try:
                inserted = db.execute("INSERT INTO repositories (owner, name, visibility) VALUES (?, ?, ?)",
                                      (owner, name, visibility))
            except sqlite3.IntegrityError:
                raise ReviewRequired("Provider destination is already occupied") from None
            id = inserted.lastrowid
            directory = self.root / f"repository-{id}.git"
            try:
                directory.mkdir()
            except FileExistsError:
                raise ReviewRequired("Provider repository directory is already occupied") from None
            git(directory, "init", "--bare", "--initial-branch=main")
            db.execute("INSERT INTO directory_ids VALUES (?, ?)", (id, bare_identity(directory)))
        return self.by_id(id)
