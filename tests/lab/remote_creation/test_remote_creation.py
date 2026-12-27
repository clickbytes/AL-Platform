"""Exercise crash recovery, identity rejection and real local Git publication."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event
import unittest

from check_jobs import make_checkout, retry_readonly
from test_git_publication import git, publish_ref

from . import Approval, Creation, ReviewRequired
from .provider import LocalProvider
from .publication import COMPONENT, MAIN, TASK, publish_component


APPROVAL = Approval("a" * 32, "lab-org", "component", "private")
WORKER = """
import os
from pathlib import Path
import sys
from remote_creation import Approval, Creation
from remote_creation.provider import LocalProvider

class WorkerProvider(LocalProvider):
    def create(self, *args):
        result = super().create(*args)
        if sys.argv[2] == 'before-id':
            os._exit(73)
        return result

root = Path(sys.argv[1])
creation = Creation(root / 'approval.sqlite3', WorkerProvider(root / 'provider'), 'lab-org')
creation.resolve(Approval('a' * 32, 'lab-org', 'component', 'private'))
os._exit(74)
"""


@contextmanager
def _scope():
    root = Path(tempfile.mkdtemp(prefix="remote-creation-"))
    try:
        yield root
    except BaseException:
        print(f"Private diagnostic directory retained at {root}", file=sys.stderr)
        raise
    shutil.rmtree(root, onexc=retry_readonly)


def _crash_worker(root, phase):
    proxy = ["rtk", "proxy"] if shutil.which("rtk") else []
    return subprocess.run([*proxy, sys.executable, "-B", "-c", WORKER, str(root), phase],
                          cwd=Path(__file__).resolve().parents[1], timeout=30, check=False).returncode


def _parent(root):
    seed, base = make_checkout(root, "parent-seed")
    git(root, "init", "--bare", "--initial-branch=main", "parent.git")
    remote = (root / "parent.git").as_uri()
    publish_ref(seed, remote, MAIN, base)
    git(root, "clone", remote, "parent-clone")
    return root / "parent-clone", remote, base


def _recorded_id(root, operation):
    with closing(sqlite3.connect(root / "approval.sqlite3")) as db:
        row = db.execute("SELECT repository_id FROM approvals WHERE operation = ?", (operation,)).fetchone()
    return row[0] if row is not None else None


class RemoteCreationTest(unittest.TestCase):
    def test_concurrent_retry_and_distinct_create_share_one_provider_write(self):
        entered = Event()
        released = Event()

        class HeldProvider(LocalProvider):
            calls = 0

            def create(self, *args):
                self.calls += 1
                entered.set()
                if not released.wait(timeout=10):
                    raise RuntimeError("Provider was not released")
                return super().create(*args)

        with _scope() as root:
            provider = HeldProvider(root / "provider")
            store = root / "approval.sqlite3"
            first = Creation(store, provider, APPROVAL.owner)
            second = Creation(store, provider, APPROVAL.owner)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(first.resolve, APPROVAL)
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    with self.assertRaisesRegex(ReviewRequired, "no recorded repository ID"):
                        second.resolve(APPROVAL)
                    with self.assertRaisesRegex(ReviewRequired, "already has a creation attempt"):
                        second.resolve(replace(APPROVAL, operation="b" * 32))
                finally:
                    released.set()
                repository = pending.result(timeout=15)
            self.assertEqual(second.resolve(APPROVAL), repository)
            self.assertEqual(_recorded_id(root, APPROVAL.operation), repository.id)
            self.assertEqual(provider.calls, 1)
            self.assertEqual(len(list(provider.root.glob("*.git"))), 1)

    def test_death_before_record_requires_review_then_explicit_identity_adoption(self):
        with _scope() as root:
            self.assertEqual(_crash_worker(root, "before-id"), 73)
            provider = LocalProvider(root / "provider")
            repository = provider.by_name(APPROVAL.owner, APPROVAL.name)
            self.assertIsNotNone(repository)
            self.assertIsNone(_recorded_id(root, APPROVAL.operation))
            recovered = Creation(root / "approval.sqlite3", provider, APPROVAL.owner)
            with self.assertRaisesRegex(ReviewRequired, "no recorded repository ID"):
                recovered.resolve(APPROVAL)
            with self.assertRaisesRegex(ReviewRequired, "already has a creation attempt"):
                recovered.resolve(replace(APPROVAL, operation="b" * 32))
            self.assertEqual(git(root, "ls-remote", "--refs", repository.remote), "")
            with self.assertRaises(ValueError):
                recovered.resolve(replace(APPROVAL, mode="adopt", operation="c" * 32))
            adoption = replace(APPROVAL, mode="adopt", approved_id=repository.id, operation="d" * 32)
            self.assertEqual(recovered.resolve(adoption), repository)
            self.assertEqual(_recorded_id(root, adoption.operation), repository.id)
            self.assertEqual(len(list(provider.root.glob("*.git"))), 1)

    def test_death_after_record_then_publish_from_existing_parent_clone(self):
        with _scope() as root:
            parent, parent_remote, base = _parent(root)
            child, pin = make_checkout(root, "child")
            self.assertEqual(_crash_worker(root, "after-id"), 74)
            before = _recorded_id(root, APPROVAL.operation)
            provider = LocalProvider(root / "provider")
            creation = Creation(root / "approval.sqlite3", provider, APPROVAL.owner)
            repository = creation.resolve(APPROVAL)
            self.assertEqual(repository.id, before)
            self.assertEqual(provider.by_name(APPROVAL.owner, APPROVAL.name), repository)
            commit = publish_component(creation, APPROVAL, parent, parent_remote, base, child, pin)
            self.assertEqual(publish_ref(child, repository.remote, MAIN, pin), "recovered")
            self.assertEqual(len(list(provider.root.glob("*.git"))), 1)
            git(root, "clone", "--branch", "task/component", "--recurse-submodules", parent_remote, "verify")
            verified = root / "verify"
            self.assertEqual(git(verified, "status", "--porcelain"), "")
            self.assertEqual(git(verified, "rev-parse", "HEAD"), commit)
            self.assertEqual(git(verified, "ls-tree", "HEAD", COMPONENT), f"160000 commit {pin}\t{COMPONENT}")
            self.assertEqual(git(verified / COMPONENT, "rev-parse", "HEAD"), pin)
            self.assertEqual(git(verified, "ls-remote", "--heads", parent_remote).splitlines(),
                             [f"{base}\t{MAIN}", f"{commit}\t{TASK}"])

    def test_collisions_scope_and_identity_drift_cannot_reach_git_publication(self):
        with _scope() as root:
            parent, parent_remote, base = _parent(root)
            child, pin = make_checkout(root, "child")
            provider = LocalProvider(root / "provider")
            creation = Creation(root / "approval.sqlite3", provider, APPROVAL.owner)
            collision = provider.create(APPROVAL.owner, APPROVAL.name, "public")
            drift = replace(APPROVAL, operation="b" * 32, name="drift")
            original = creation.resolve(drift)
            with closing(sqlite3.connect(provider.db)) as db, db:
                db.execute("UPDATE repositories SET name = 'retired' WHERE id = ?", (original.id,))
            replacement = provider.create(drift.owner, drift.name, drift.visibility)
            self.assertNotEqual(original.id, replacement.id)
            cases = (
                (APPROVAL, "same-name"),
                (replace(APPROVAL, operation="c" * 32, mode="adopt", approved_id=collision.id), "visibility"),
                (replace(APPROVAL, operation="d" * 32, mode="adopt", approved_id=replacement.id), "identity"),
                (replace(APPROVAL, operation="e" * 32, owner="other-org"), "outside"),
                (drift, "identity"),
                (replace(drift, visibility="public"), "different approved"),
            )
            for requested, error in cases:
                with self.subTest(operation=requested.operation, error=error):
                    with self.assertRaisesRegex(ReviewRequired, error):
                        publish_component(creation, requested, parent, parent_remote, base, child, pin)
                    for repository in (collision, original, replacement):
                        self.assertEqual(git(root, "ls-remote", "--refs", repository.remote), "")
                    self.assertEqual(git(parent, "ls-remote", "--heads", parent_remote), f"{base}\t{MAIN}")
                    self.assertEqual(git(parent, "status", "--porcelain"), "")
            self.assertEqual(len(list(provider.root.glob("*.git"))), 3)

    def test_adoption_requires_published_sha_and_parent_base_drift_stops_creation(self):
        with _scope() as root:
            parent, parent_remote, base = _parent(root)
            child, pin = make_checkout(root, "child")
            provider = LocalProvider(root / "provider")
            creation = Creation(root / "approval.sqlite3", provider, APPROVAL.owner)
            existing = provider.create(APPROVAL.owner, APPROVAL.name, APPROVAL.visibility)
            adoption = replace(APPROVAL, mode="adopt", approved_id=existing.id)
            with self.assertRaisesRegex(ReviewRequired, "approved revision on the child remote"):
                publish_component(creation, adoption, parent, parent_remote, base, child, pin)
            self.assertEqual(git(root, "ls-remote", "--refs", existing.remote), "")
            self.assertEqual(git(parent, "status", "--porcelain"), "")
            self.assertEqual(publish_ref(child, existing.remote, MAIN, pin), "created")
            task = publish_component(creation, adoption, parent, parent_remote, base, child, pin)
            self.assertEqual(git(parent, "ls-tree", task, COMPONENT), f"160000 commit {pin}\t{COMPONENT}")
            self.assertEqual(git(root, "ls-remote", "--refs", existing.remote), f"{pin}\t{MAIN}")

            git(root, "clone", parent_remote, "stale-parent")
            new_base, _ = make_checkout(root, "advanced-base")
            # Move the synthetic main ref despite the existing clone to exercise the guard.
            git(new_base, "push", f"--force-with-lease={MAIN}:{base}", parent_remote, f"HEAD:{MAIN}")
            next_child = replace(APPROVAL, operation="b" * 32, name="second")
            with self.assertRaisesRegex(ReviewRequired, "approved clean clone"):
                publish_component(creation, next_child, root / "stale-parent", parent_remote, base, child, pin)
            self.assertIsNone(provider.by_name(next_child.owner, next_child.name))


if __name__ == "__main__":
    unittest.main()
