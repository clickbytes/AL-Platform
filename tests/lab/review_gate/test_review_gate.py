"""Verify revision-gated review with real worktrees and local child processes."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

if __package__:
    from .gate import Coordinator, common_git_directory, git
else:
    from gate import Coordinator, common_git_directory, git


class Fixture:
    def __init__(self, base):
        self.base = base
        self.candidate, self.testing, self.reviewing = (
            base / name for name in ("implementation", "tests", "review")
        )
        self.candidate.mkdir()
        git(self.candidate, "init", "--quiet", "--initial-branch=main")
        git(self.candidate, "config", "user.name", "Fixture")
        git(self.candidate, "config", "user.email", "fixture@example.invalid")
        (self.candidate / "change.txt").write_text("approved change\n", encoding="utf-8")
        git(self.candidate, "add", "change.txt")
        git(self.candidate, "commit", "--quiet", "-m", "Approved synthetic revision")
        self.sha = git(self.candidate, "rev-parse", "HEAD").strip()
        git(self.candidate, "worktree", "add", "--quiet", "--detach", str(self.testing), self.sha)
        git(self.candidate, "worktree", "add", "--quiet", "--detach", str(self.reviewing), self.sha)

    def coordinator(self, *, max_starts=None):
        return Coordinator(
            self.base, self.candidate, self.testing, self.reviewing, self.sha, max_starts=max_starts,
        )

    def starts(self, role):
        ledger = self.base / f"{role}.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines() if ledger.is_file() else []
        return [json.loads(line) for line in lines]

    def wait_for_start(self, role):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.starts(role):
                return
            time.sleep(0.025)
        raise RuntimeError(f"{role} worker never recorded its start")


def retry_readonly(function, path, error):
    if os.name != "nt" or not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    function(path)


@contextmanager
def trial():
    base = Path(tempfile.mkdtemp(prefix="al-review-gate-"))
    try:
        yield Fixture(base)
        shutil.rmtree(base, onexc=retry_readonly)
    except BaseException:
        print(f"Private diagnostic folder retained at {base}", file=sys.stderr)
        raise


class ReviewGateTest(unittest.TestCase):
    def test_waits_until_tests_finish_then_reviews_once_across_duplicate_requests_and_reopen(self):
        with trial() as fixture, ThreadPoolExecutor(max_workers=2) as workers:
            coordinator = fixture.coordinator()
            self.assertEqual(coordinator.plan(), {"maxStarts": 2, "maxConcurrent": 1, "remainingStarts": 2})
            release_tests = fixture.base / "release-tests"
            release_review = fixture.base / "release-review"
            try:
                testing = workers.submit(coordinator.test, 0, release_tests)
                fixture.wait_for_start("test")
                self.assertEqual(coordinator.review(), "waiting-for-tests")
                self.assertEqual(coordinator.plan()["remainingStarts"], 1)
                self.assertEqual(fixture.starts("review"), [])
                release_tests.touch()
                self.assertEqual(testing.result(timeout=10), 0)

                simultaneous = threading.Barrier(2)

                def review():
                    simultaneous.wait(timeout=5)
                    return fixture.coordinator().review(release_review)

                pending = [workers.submit(review) for _ in range(2)]
                fixture.wait_for_start("review")
                finished, _ = wait(pending, timeout=10, return_when=FIRST_COMPLETED)
                self.assertEqual(len(finished), 1)
                self.assertEqual(next(iter(finished)).result(), "already-reserved")
                reopened = fixture.coordinator()
                self.assertEqual(reopened.review(), "already-reserved")
                self.assertEqual(reopened.plan()["remainingStarts"], 0)
                release_review.touch()
                self.assertCountEqual([request.result(timeout=10) for request in pending],
                                      ["already-reserved", "reviewed"])
                self.assertEqual(fixture.coordinator().review(), "already-finished")
                self.assertEqual(fixture.coordinator().plan()["remainingStarts"], 0)
            finally:
                release_tests.touch()
                release_review.touch()

            testing, = fixture.starts("test")
            reviewing, = fixture.starts("review")
            self.assertEqual((testing["role"], testing["sha"], testing["path"]),
                             ("test", fixture.sha, str(fixture.testing.resolve())))
            self.assertEqual((reviewing["role"], reviewing["sha"], reviewing["path"]),
                             ("review", fixture.sha, str(fixture.reviewing.resolve())))

    def test_one_start_budget_leaves_passed_tests_without_review_across_reopen(self):
        with trial() as fixture:
            coordinator = fixture.coordinator(max_starts=1)
            self.assertEqual(coordinator.plan(), {"maxStarts": 1, "maxConcurrent": 1, "remainingStarts": 1})
            self.assertEqual(coordinator.test(0), 0)
            with self.assertRaisesRegex(ValueError, "test already claimed"):
                fixture.coordinator().test(0)
            with self.assertRaisesRegex(ValueError, "different start budget"):
                fixture.coordinator(max_starts=2)
            reopened = fixture.coordinator(max_starts=1)
            self.assertEqual(reopened.plan(), {"maxStarts": 1, "maxConcurrent": 1, "remainingStarts": 0})
            self.assertEqual(reopened.review(), "budget-exhausted")
            self.assertEqual(fixture.coordinator().review(), "budget-exhausted")
            self.assertEqual(len(fixture.starts("test")), 1)
            self.assertEqual(fixture.starts("review"), [])

    def test_zero_budget_never_reserves_a_worker(self):
        with trial() as fixture:
            fixture.coordinator(max_starts=0)
            reopened = fixture.coordinator()
            self.assertEqual(reopened.review(), "budget-exhausted")
            with self.assertRaisesRegex(ValueError, "start budget exhausted"):
                reopened.test(0)
            self.assertEqual(reopened.plan(), {"maxStarts": 0, "maxConcurrent": 1, "remainingStarts": 0})
            self.assertEqual(fixture.starts("test"), [])
            self.assertEqual(fixture.starts("review"), [])

    def test_invalid_budget_is_rejected_before_an_attempt_is_created(self):
        with trial() as fixture:
            for value in (-1, 3, 1.0, True, "1"):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "integer from 0 to 2"):
                    fixture.coordinator(max_starts=value)
            self.assertFalse((fixture.base / "review.db").exists())

    def test_failed_tests_do_not_start_review(self):
        with trial() as fixture:
            self.assertEqual(fixture.coordinator().test(23), 23)
            self.assertEqual(fixture.coordinator().review(), "tests-failed")
            self.assertEqual(len(fixture.starts("test")), 1)
            self.assertEqual(fixture.starts("review"), [])

    def test_changed_candidate_sha_after_pass_does_not_start_review(self):
        with trial() as fixture:
            self.assertEqual(fixture.coordinator().test(0), 0)
            git(fixture.candidate, "commit", "--quiet", "--allow-empty", "-m", "Unverified change")
            self.assertNotEqual(git(fixture.candidate, "rev-parse", "HEAD").strip(), fixture.sha)
            self.assertEqual(fixture.coordinator().review(), "checkout-changed")
            self.assertEqual(fixture.starts("review"), [])

    def test_conflicting_uncommitted_review_edit_does_not_start_review(self):
        with trial() as fixture:
            self.assertEqual(fixture.coordinator().test(0), 0)
            (fixture.reviewing / "change.txt").write_text("unreviewed edit\n", encoding="utf-8")
            self.assertEqual(git(fixture.reviewing, "rev-parse", "HEAD").strip(), fixture.sha)
            self.assertEqual(fixture.coordinator().review(), "checkout-changed")
            self.assertEqual(fixture.starts("review"), [])

    def test_independent_clean_clone_of_same_sha_cannot_supply_a_worker_checkout(self):
        for role in ("test", "review"):
            with self.subTest(role=role), trial() as fixture:
                clone = fixture.base / "clone"
                git(fixture.candidate, "clone", "--quiet", "--no-local", str(fixture.candidate), str(clone))
                self.assertEqual(git(clone, "rev-parse", "HEAD").strip(), fixture.sha)
                self.assertEqual(git(clone, "status", "--porcelain"), "")
                self.assertNotEqual(common_git_directory(clone), common_git_directory(fixture.candidate))
                coordinator = Coordinator(
                    fixture.base, fixture.candidate, clone if role == "test" else fixture.testing,
                    clone if role == "review" else fixture.reviewing, fixture.sha,
                )
                if role == "test":
                    with self.assertRaisesRegex(ValueError, "test checkout changed"):
                        coordinator.test(0)
                    self.assertEqual(fixture.starts("test"), [])
                else:
                    self.assertEqual(coordinator.test(0), 0)
                    self.assertEqual(coordinator.review(), "checkout-changed")
                self.assertEqual(fixture.starts("review"), [])

    def test_cancellation_prevents_review_even_if_running_tests_later_pass(self):
        with trial() as fixture, ThreadPoolExecutor(max_workers=1) as worker:
            coordinator = fixture.coordinator()
            release = fixture.base / "release-tests"
            try:
                testing = worker.submit(coordinator.test, 0, release)
                fixture.wait_for_start("test")
                self.assertTrue(fixture.coordinator().cancel())
                self.assertEqual(coordinator.review(), "cancelled")
            finally:
                release.touch()
            self.assertEqual(testing.result(timeout=10), 0)
            self.assertEqual(fixture.coordinator().review(), "cancelled")
            self.assertEqual(fixture.starts("review"), [])

    def test_lost_coordinator_after_reservation_does_not_relaunch(self):
        with trial() as fixture:
            self.assertEqual(fixture.coordinator().test(0), 0)
            crash_after_reserve = """
import os
import sys
from gate import Coordinator

if Coordinator(*sys.argv[1:]).reserve_review() == "reserved":
    os._exit(41)
"""
            crashed = subprocess.run(
                [sys.executable, "-B", "-c", crash_after_reserve,
                 str(fixture.base), str(fixture.candidate), str(fixture.testing),
                 str(fixture.reviewing), fixture.sha],
                cwd=Path(__file__).resolve().parent, timeout=15, capture_output=True,
            )
            self.assertEqual(crashed.returncode, 41)
            reopened = fixture.coordinator()
            self.assertEqual(reopened.review(), "already-reserved")
            self.assertEqual(reopened.plan()["remainingStarts"], 0)
            self.assertEqual(fixture.starts("review"), [])


if __name__ == "__main__":
    unittest.main()
