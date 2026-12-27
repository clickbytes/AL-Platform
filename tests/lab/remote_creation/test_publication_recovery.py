"""Recover the same published candidate after actual coordinator process termination."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import unittest

from check_jobs import make_checkout, retry_readonly
from test_git_publication import git

from . import Creation, ReviewRequired
from .provider import LocalProvider
from .publication import COMPONENT, MAIN, TASK, publish_component
from .test_remote_creation import APPROVAL, _parent, _scope


WORKER = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from remote_creation import Creation, publication
from remote_creation.provider import LocalProvider
from remote_creation.test_remote_creation import APPROVAL
from test_git_publication import publish_ref
directory, remote, base, pin, phase = sys.argv[1:]
root = Path(directory)
creation = Creation(root / "creation.db", LocalProvider(root / "provider"), APPROVAL.owner)
def interrupt(checkout, destination, ref, expected):
    if phase == "before-first-ref" and ref == publication.MAIN:
        os._exit(75)
    result = publish_ref(checkout, destination, ref, expected)
    if phase == "after-parent-push" and ref == publication.TASK:
        os._exit(76)
    return result
with patch.object(publication, "publish_ref", interrupt):
    publication.publish_component(creation, APPROVAL, root / "parent-clone", remote, base, root / "child" / "demo", pin)
"""


def crash(root, remote, base, pin, phase):
    command = [sys.executable, "-B", "-c", WORKER, str(root), remote, base, pin, phase]
    return subprocess.run(command, cwd=Path(__file__).resolve().parents[1], timeout=30).returncode


def recorded(root):
    with closing(sqlite3.connect(root / "creation.db")) as db:
        return db.execute("""
            SELECT candidate, child_id, length(bundle) FROM publications WHERE operation = ?
        """, (APPROVAL.operation,)).fetchone()


class PublicationRecoveryTest(unittest.TestCase):
    def test_publication_requires_independent_clone_and_preserves_local_branches(self):
        with _scope() as root:
            parent, remote, base = _parent(root)
            child, pin = make_checkout(root, "child")
            provider = LocalProvider(root / "provider")
            creation = Creation(root / "creation.db", provider, APPROVAL.owner)
            linked = root / "linked"
            git(parent, "worktree", "add", "-b", "unrelated", str(linked), base)
            for checkout in (linked, parent):
                with self.assertRaisesRegex(ReviewRequired, "independent clone"):
                    publish_component(creation, APPROVAL, checkout, remote, base, child, pin)
            git(parent, "worktree", "remove", str(linked))
            git(parent, "switch", "unrelated")
            with self.assertRaisesRegex(ReviewRequired, "approved base or task branch"):
                publish_component(creation, APPROVAL, parent, remote, base, child, pin)
            self.assertIsNone(provider.by_name(APPROVAL.owner, APPROVAL.name))
            self.assertEqual(git(parent, "ls-remote", "--refs", remote, TASK), "")

            git(parent, "switch", "main")
            candidate = publish_component(creation, APPROVAL, parent, remote, base, child, pin)
            self.assertEqual(git(parent, "rev-parse", "HEAD"), candidate)
            self.assertEqual(git(parent, "branch", "--show-current"), "")
            self.assertEqual(git(parent, "rev-parse", "main"), base)
            self.assertEqual(git(parent, "rev-parse", "unrelated"), base)

    def test_replaced_child_directory_stops_recovery_before_either_push(self):
        with _scope() as root:
            parent, remote, base = _parent(root)
            child, pin = make_checkout(root, "child")
            self.assertEqual(crash(root, remote, base, pin, "before-first-ref"), 75)
            creation = Creation(root / "creation.db", LocalProvider(root / "provider"), APPROVAL.owner)
            repository = creation.resolve(APPROVAL)
            destination = root / "provider" / f"repository-{repository.id}.git"
            destination.rename(destination.with_name("previous.git"))
            git(root, "init", "--bare", "--initial-branch=main", str(destination))
            with self.assertRaisesRegex(ReviewRequired, "Child repository directory identity"):
                publish_component(creation, APPROVAL, parent, remote, base, child, pin)
            self.assertEqual(git(root, "ls-remote", "--refs", repository.remote), "")
            self.assertEqual(git(root, "ls-remote", "--refs", remote), f"{base}\t{MAIN}")

    def test_two_parent_clones_share_one_exact_candidate(self):
        with _scope() as root:
            parent, remote, base = _parent(root)
            git(root, "clone", remote, "second-clone")
            child, pin = make_checkout(root, "child")
            creation = Creation(root / "creation.db", LocalProvider(root / "provider"), APPROVAL.owner)
            creation.resolve(APPROVAL)
            with ThreadPoolExecutor(max_workers=2) as pool:
                work = [pool.submit(publish_component, creation, APPROVAL, clone, remote, base, child, pin)
                        for clone in (parent, root / "second-clone")]
                commits = [request.result(timeout=30) for request in work]
            candidate, _, _ = recorded(root)
            self.assertEqual(commits, [candidate, candidate])
            self.assertEqual(git(root, "ls-remote", "--refs", remote, TASK), f"{candidate}\t{TASK}")

    def test_exact_commit_survives_private_clone_loss_before_and_after_publication(self):
        for phase, expected_exit in (("before-first-ref", 75), ("after-parent-push", 76)):
            with self.subTest(phase=phase), _scope() as root:
                original, remote, base = _parent(root)
                child, pin = make_checkout(root, "child")
                self.assertEqual(crash(root, remote, base, pin, phase), expected_exit)
                candidate, child_id, bundle_size = recorded(root)
                provider = LocalProvider(root / "provider")
                creation = Creation(root / "creation.db", provider, APPROVAL.owner)
                repository = creation.resolve(APPROVAL)
                self.assertEqual(child_id, repository.id)
                self.assertGreater(bundle_size, 0)
                before = git(root, "ls-remote", "--refs", remote, TASK)
                if phase == "before-first-ref":
                    self.assertEqual(before, "")
                    self.assertEqual(git(root, "ls-remote", "--refs", repository.remote), "")
                else:
                    self.assertEqual(before, f"{candidate}\t{TASK}")
                self.assertEqual(original.resolve(), root.resolve() / "parent-clone")
                shutil.rmtree(original, onexc=retry_readonly)
                git(root, "clone", "--single-branch", "--branch", "main", remote, "fresh")
                fresh = root / "fresh"
                self.assertEqual(publish_component(creation, APPROVAL, fresh, remote, base, child, pin), candidate)
                self.assertEqual(publish_component(creation, APPROVAL, fresh, remote, base, child, pin), candidate)
                self.assertEqual(git(fresh, "status", "--porcelain"), "")
                self.assertEqual(git(fresh, "rev-parse", "HEAD"), candidate)
                self.assertEqual(git(fresh, "rev-parse", "HEAD^"), base)
                self.assertEqual(git(fresh / COMPONENT, "rev-parse", "HEAD"), pin)
                self.assertEqual(git(root, "ls-remote", "--heads", remote).splitlines(),
                                 [f"{base}\t{MAIN}", f"{candidate}\t{TASK}"])
                if phase == "after-parent-push":
                    git(fresh, "push", f"--force-with-lease={TASK}:{candidate}", remote, f"{base}:{TASK}")
                    changed = git(root, "ls-remote", "--heads", remote)
                    with self.assertRaisesRegex(ReviewRequired, "Task branch differs"):
                        publish_component(creation, APPROVAL, fresh, remote, base, child, pin)
                    self.assertEqual(git(root, "ls-remote", "--heads", remote), changed)
                    self.assertEqual(git(root, "ls-remote", "--heads", repository.remote), f"{pin}\t{MAIN}")

    def test_foreign_task_and_replaced_parent_cannot_consume_the_candidate(self):
        with _scope() as root:
            original, remote, base = _parent(root)
            child, pin = make_checkout(root, "child")
            self.assertEqual(crash(root, remote, base, pin, "before-first-ref"), 75)
            creation = Creation(root / "creation.db", LocalProvider(root / "provider"), APPROVAL.owner)
            git(original, "push", remote, f"{base}:{TASK}")
            expected_heads = git(root, "ls-remote", "--heads", remote)
            with self.assertRaisesRegex(ReviewRequired, "Task branch differs"):
                publish_component(creation, APPROVAL, original, remote, base, child, pin)
            self.assertEqual(git(root, "ls-remote", "--heads", remote), expected_heads)
            repository = creation.resolve(APPROVAL)
            self.assertEqual(git(root, "ls-remote", "--heads", repository.remote), "")
            other_child, other_pin = make_checkout(root, "different-child")
            with self.assertRaisesRegex(ReviewRequired, "different approved"):
                publish_component(creation, APPROVAL, original, remote, base, other_child, other_pin)
            # Replace this trial's parent directory with a distinct bare clone at its old URL.
            old, replacement = root / "original-parent.git", root / "parent.git"
            self.assertEqual(replacement.resolve().parent, root.resolve())
            self.assertEqual(old.resolve().parent, root.resolve())
            replacement.rename(old)
            git(root, "clone", "--bare", old.as_uri(), str(replacement))
            with self.assertRaisesRegex(ReviewRequired, "different approved"):
                publish_component(creation, APPROVAL, original, remote, base, child, pin)
            self.assertEqual(git(root, "ls-remote", "--heads", remote), expected_heads)
            self.assertEqual(git(root, "ls-remote", "--heads", repository.remote), "")
