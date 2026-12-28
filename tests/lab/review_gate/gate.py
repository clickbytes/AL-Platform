"""One durable review attempt with a process budget for local workers.

The workers use no external providers. Each reservation commits one start
unit before launch, including when a crash leaves the launch unconfirmed.
"""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys


WORKER = Path(__file__).with_name("worker.py").resolve()


def git(path, *args):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    proxy = shutil.which("rtk")
    command = [proxy, "proxy", "git"] if proxy else ["git"]
    return subprocess.run(
        [*command, *args], cwd=path, env=env, capture_output=True,
        text=True, encoding="utf-8", check=True, timeout=10,
    ).stdout


def common_git_directory(path):
    directory = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\r\n")
    return Path(directory).resolve(strict=True)


def checkout_matches(path, sha, repository):
    root = Path(git(path, "rev-parse", "--show-toplevel").rstrip("\r\n")).resolve(strict=True)
    return (root == path and common_git_directory(path) == repository
            and git(path, "rev-parse", "--verify", "HEAD^{commit}").strip() == sha
            and not git(path, "status", "--porcelain", "--untracked-files=all"))


class Coordinator:
    def __init__(self, base, candidate, testing, reviewing, sha, *, max_starts=None):
        if max_starts is not None and (type(max_starts) is not int or not 0 <= max_starts <= 2):
            raise ValueError("max_starts must be an integer from 0 to 2")
        self.base = Path(base)
        self.database = self.base / "review.db"
        self.candidate, self.testing, self.reviewing = (
            Path(path).resolve(strict=True) for path in (candidate, testing, reviewing)
        )
        self.sha = sha
        if not re.fullmatch(r"[a-f0-9]{40}", sha) or len({self.candidate, self.testing, self.reviewing}) != 3:
            raise ValueError("the experiment requires one SHA and three distinct checkout roots")
        self.repository = common_git_directory(self.candidate)
        binding = (sha, str(self.candidate), str(self.testing), str(self.reviewing), str(self.repository))
        with self.transaction() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS attempt (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    sha TEXT NOT NULL, candidate TEXT NOT NULL, testing TEXT NOT NULL, reviewing TEXT NOT NULL,
                    repository TEXT NOT NULL,
                    max_starts INTEGER NOT NULL CHECK (max_starts BETWEEN 0 AND 2),
                    cancelled INTEGER NOT NULL DEFAULT 0,
                    test_claim INTEGER NOT NULL DEFAULT 0 CHECK (test_claim IN (0, 1)),
                    test_exit INTEGER,
                    review_claim INTEGER NOT NULL DEFAULT 0 CHECK (review_claim IN (0, 1)),
                    review_exit INTEGER,
                    CHECK (test_claim + review_claim <= max_starts)
                )
            """)
            connection.execute("""
                INSERT INTO attempt (id, sha, candidate, testing, reviewing, repository, max_starts)
                VALUES (1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO NOTHING
            """, (*binding, 2 if max_starts is None else max_starts))
            row = connection.execute(
                "SELECT sha, candidate, testing, reviewing, repository, max_starts FROM attempt"
            ).fetchone()
            if tuple(row)[:-1] != binding:
                raise ValueError("attempt already has a different binding")
            if max_starts is not None and row["max_starts"] != max_starts:
                raise ValueError("attempt already has a different start budget")

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.database, timeout=15)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    @staticmethod
    def remaining_starts(row):
        return row["max_starts"] - row["test_claim"] - row["review_claim"]

    def plan(self):
        with self.transaction() as connection:
            row = connection.execute("SELECT max_starts, test_claim, review_claim FROM attempt").fetchone()
            return {
                "maxStarts": row["max_starts"],
                "maxConcurrent": 1,
                "remainingStarts": self.remaining_starts(row),
            }

    def test(self, exit_code, release=None):
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM attempt").fetchone()
            if row["cancelled"] or row["test_claim"]:
                raise ValueError("test already claimed or attempt cancelled")
            if self.remaining_starts(row) == 0:
                raise ValueError("start budget exhausted")
            if not self.ready_checkout(self.testing):
                raise ValueError("test checkout changed")
            connection.execute("UPDATE attempt SET test_claim = 1")
        result = self.run_worker("test", self.testing, exit_code, release)
        with self.transaction() as connection:
            connection.execute("UPDATE attempt SET test_exit = ?", (result,))
        return result

    def cancel(self):
        with self.transaction() as connection:
            return connection.execute(
                "UPDATE attempt SET cancelled = 1 WHERE cancelled = 0 AND review_claim = 0"
            ).rowcount == 1

    def reserve_review(self):
        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM attempt").fetchone()
            if row["cancelled"]:
                return "cancelled"
            if row["review_claim"]:
                return "already-reserved" if row["review_exit"] is None else "already-finished"
            if row["test_exit"] is None:
                if row["max_starts"] == 0:
                    return "budget-exhausted"
                return "waiting-for-tests"
            if row["test_exit"] != 0:
                return "tests-failed"
            if self.remaining_starts(row) == 0:
                return "budget-exhausted"
            if not self.ready_checkout(self.reviewing):
                return "checkout-changed"
            connection.execute("UPDATE attempt SET review_claim = 1")
            return "reserved"

    def review(self, release=None):
        decision = self.reserve_review()
        if decision != "reserved":
            return decision
        result = self.run_worker("review", self.reviewing, 0, release)
        with self.transaction() as connection:
            connection.execute("UPDATE attempt SET review_exit = ?", (result,))
        return "reviewed" if result == 0 else "review-failed"

    def ready_checkout(self, worker_checkout):
        return (checkout_matches(self.candidate, self.sha, self.repository)
                and checkout_matches(worker_checkout, self.sha, self.repository))

    def run_worker(self, role, checkout, exit_code, release):
        arguments = [sys.executable, "-B", str(WORKER), role, str(checkout), self.sha, str(self.repository),
                     str(self.base / f"{role}.jsonl"), str(exit_code)]
        if release is not None:
            arguments.append(str(release))
        return subprocess.run(
            arguments, cwd=checkout, stdin=subprocess.DEVNULL, capture_output=True, timeout=20
        ).returncode
