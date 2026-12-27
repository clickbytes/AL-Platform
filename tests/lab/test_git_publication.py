"""Exercise an interrupted submodule publication against local bare Git remotes."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from check_jobs import make_checkout, retry_readonly


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
    prefix = ["rtk", "proxy"] if shutil.which("rtk") else []
    command = [*prefix, "git", "-c", "user.name=Fixture", "-c",
               "user.email=fixture@example.invalid", *args]
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=30, check=True).stdout.strip()


def publish_ref(checkout, remote, ref, expected):
    rows = git(checkout, "ls-remote", "--refs", remote, ref).splitlines()
    if rows == [expected + "\t" + ref]:
        return "recovered"
    if rows:
        raise ValueError("published ref differs from the approved revision")
    # Require the ref to still be absent when the remote processes the write.
    git(checkout, "push", "--force-with-lease=" + ref + ":", remote, expected + ":" + ref)
    return "created"


class PublicationTest(unittest.TestCase):
    def test_recover_child_and_parent_refs_and_refuse_divergence(self):
        root = Path(tempfile.mkdtemp(prefix="al-publish-"))
        try:
            parent, base = make_checkout(root, "parent")
            child, pin = make_checkout(root, "child")
            for name in ("parent.git", "child.git"):
                git(root, "init", "--bare", "--initial-branch=main", name)
            parent_url = (root / "parent.git").as_uri()
            child_url = (root / "child.git").as_uri()
            main = "refs/heads/main"
            task = "refs/heads/task/component"
            self.assertEqual(publish_ref(parent, parent_url, main, base), "created")
            self.assertEqual(publish_ref(child, child_url, main, pin), "created")
            self.assertEqual(publish_ref(child, child_url, main, pin), "recovered")
            git(parent, "submodule", "add", child_url, "components/demo")
            self.assertEqual(git(parent, "diff", "--cached", "--name-only").splitlines(),
                             [".gitmodules", "components/demo"])
            git(parent, "commit", "-m", "Register component")
            commit = git(parent, "rev-parse", "HEAD")
            self.assertEqual(publish_ref(parent, parent_url, task, commit), "created")
            # Discard both the return value and any local knowledge of the remote.
            # A separate clone reconciles from the approved commit and the remote.
            git(root, "clone", "--branch", "task/component", "--recurse-submodules",
                parent_url, "verify")
            verified = root / "verify"
            self.assertEqual(publish_ref(verified, parent_url, task, commit), "recovered")
            self.assertEqual(git(verified, "status", "--porcelain"), "")
            self.assertEqual(git(verified, "ls-tree", "HEAD", "components/demo"),
                             "160000 commit " + pin + "\tcomponents/demo")
            self.assertEqual(git(verified / "components/demo", "rev-parse", "HEAD"), pin)
            with self.assertRaises(ValueError):
                publish_ref(verified, parent_url, task, base)
            self.assertEqual(git(verified, "ls-remote", "--heads", parent_url).splitlines(),
                             [base + "\t" + main, commit + "\t" + task])
        except BaseException:
            print(f"Private diagnostic directory retained at {root}")
            raise
        shutil.rmtree(root, onexc=retry_readonly)


if __name__ == "__main__":
    unittest.main()
