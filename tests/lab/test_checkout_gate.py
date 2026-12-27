"""Verify that the runner rejects changed Git targets before creating a child."""

from contextlib import chdir, contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from check_jobs import make_checkout, retry_readonly
from checkout_gate import verify_checkout
from late_job import current_revision


ORIGIN = "https://example.invalid/al-lab/verified.git"
OTHER_ORIGIN = "https://example.invalid/al-lab/other.git"
MACHINE = "ubuntu-lab"
MARKER = """
import json
import os
import subprocess
import sys

sha = subprocess.check_output(sys.argv[2:], text=True, timeout=5).strip()
with open(sys.argv[1], 'a', encoding='utf8') as ledger:
    print(json.dumps(dict(path=os.getcwd(), sha=sha)), file=ledger)
"""


def git_environment():
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return dict(env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


def git_command(*args):
    proxy = shutil.which("rtk")
    return [proxy, "proxy", "git", *args] if proxy else ["git", *args]


def git(path, *args):
    return subprocess.run(
        git_command(*args), cwd=path, env=git_environment(),
        capture_output=True, text=True, check=True, timeout=10,
    ).stdout.strip()


class Fixture:
    def __init__(self, base):
        self.path, sha = make_checkout(base, "first")
        self.other, other_sha = make_checkout(base, "second")
        if sha == other_sha or self.path.name != self.other.name:
            raise RuntimeError("fixtures must have the same directory name and different revisions")
        git(self.path, "config", "--local", "remote.origin.url", ORIGIN)
        git(self.other, "config", "--local", "remote.origin.url", OTHER_ORIGIN)
        self.binding = dict(machine=MACHINE, path=str(self.path), repo=ORIGIN, sha=sha)
        self.ledger = base / "child-starts.jsonl"

    def dispatch(self, *, target=None, machine=MACHINE, path=None):
        checkout = verify_checkout(
            self.binding if target is None else target, machine, self.path if path is None else path
        )
        subprocess.run(
            [sys.executable, "-B", "-c", MARKER, str(self.ledger), *git_command("rev-parse", "HEAD")],
            cwd=checkout, env=git_environment(), check=True, timeout=10,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        return checkout

    def starts(self):
        if not self.ledger.exists():
            return []
        return [json.loads(line) for line in self.ledger.read_text(encoding="utf8").splitlines()]


@contextmanager
def trial():
    base = Path(tempfile.mkdtemp(prefix="al-checkout-gate-"))
    try:
        yield Fixture(base)
        shutil.rmtree(base, onexc=retry_readonly)
    except BaseException:
        print(f"Private diagnostic folder retained at {base}", file=sys.stderr)
        raise


class CheckoutGateTest(unittest.TestCase):
    def test_metadata_commands_do_not_inherit_the_host_command_stream(self):
        with trial() as fixture, chdir(fixture.path), patch.object(subprocess, "run", wraps=subprocess.run) as probe:
            self.assertEqual(verify_checkout(fixture.binding, MACHINE, fixture.path), fixture.path.resolve())
            self.assertEqual(current_revision(), fixture.binding["sha"])
            for invocation in probe.call_args_list:
                self.assertEqual(invocation.kwargs.get("stdin"), subprocess.DEVNULL)

    def test_selected_target_launches_once_and_child_observes_its_checkout(self):
        with trial() as fixture:
            self.assertEqual(fixture.dispatch(), fixture.path.resolve())
            expected = dict(path=str(fixture.path.resolve()), sha=fixture.binding["sha"])
            self.assertEqual(fixture.starts(), [expected])

    def test_changed_head_after_selection_is_rejected(self):
        with trial() as fixture:
            git(fixture.path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--allow-empty", "--quiet", "-m", "Synthetic checkout revision change")
            self.assertNotEqual(git(fixture.path, "rev-parse", "HEAD"), fixture.binding["sha"])
            self.require_no_launch(fixture)

    def test_changed_origin_with_same_head_is_rejected(self):
        with trial() as fixture:
            git(fixture.path, "config", "--local", "remote.origin.url", OTHER_ORIGIN)
            self.assertEqual(git(fixture.path, "rev-parse", "HEAD"), fixture.binding["sha"])
            self.require_no_launch(fixture)

    def test_wrong_runner_is_rejected(self):
        with trial() as fixture:
            self.require_no_launch(fixture, machine="other-lab")

    def test_same_basename_different_path_is_rejected(self):
        with trial() as fixture:
            self.assertEqual(fixture.path.name, fixture.other.name)
            git(fixture.other, "fetch", "--quiet", str(fixture.path), "HEAD")
            git(fixture.other, "update-ref", "HEAD", "FETCH_HEAD")
            git(fixture.other, "config", "--local", "remote.origin.url", fixture.binding["repo"])
            self.assertEqual(git(fixture.other, "rev-parse", "HEAD"), fixture.binding["sha"])
            self.require_no_launch(fixture, path=fixture.other)

    def test_nested_path_inside_the_right_checkout_is_rejected(self):
        with trial() as fixture:
            nested = fixture.path / "child"
            nested.mkdir()
            self.assertEqual(git(nested, "rev-parse", "HEAD"), fixture.binding["sha"])
            self.require_no_launch(fixture, path=nested)
            self.require_no_launch(
                fixture, target=dict(fixture.binding, path=str(nested)), path=nested
            )

    def require_no_launch(self, fixture, **kwargs):
        with self.assertRaises(ValueError):
            fixture.dispatch(**kwargs)
        self.assertEqual(fixture.starts(), [])


if __name__ == "__main__":
    unittest.main()
