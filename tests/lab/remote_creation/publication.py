"""Publish an approved submodule while retaining its exact candidate across retries."""

from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import url2pathname

from check_jobs import retry_readonly
from test_git_publication import git, publish_ref

from . import ReviewRequired
from .journal import PublicationJournal
from .provider import bare_identity


COMPONENT = "components/demo"
MAIN = "refs/heads/main"
TASK = "refs/heads/task/component"
SHA = re.compile(r"[0-9a-f]{40}")


@contextmanager
def _scratch():
    directory = Path(tempfile.mkdtemp(prefix="component-candidate-"))
    try:
        yield directory
    except BaseException:
        print(f"Private diagnostic directory retained at {directory}", file=sys.stderr)
        raise
    shutil.rmtree(directory, onexc=retry_readonly)


def _prepare(parent, base, child, pin, remote):
    # Work in our own clone. An interruption before journaling leaves the caller's base usable.
    with _scratch() as temp:
        git(temp, "clone", "--quiet", "--no-checkout", "--", parent.as_uri(), "candidate")
        staging = temp / "candidate"
        git(staging, "checkout", "--quiet", "--detach", base)
        if (staging / ".gitmodules").is_symlink():
            raise ReviewRequired("Submodule configuration must be a regular file")
        git(staging, "submodule", "add", "--", child.as_uri(), COMPONENT)
        git(staging, "submodule", "set-url", COMPONENT, remote)
        git(staging, "add", "--", ".gitmodules")
        git(staging, "update-index", "--add", "--cacheinfo", f"160000,{pin},{COMPONENT}")
        expected = "160000 " + pin + " 0\t" + COMPONENT
        if (git(staging, "diff", "--cached", "--name-only").splitlines() != [".gitmodules", COMPONENT]
                or git(staging, "ls-files", "--stage", COMPONENT) != expected):
            raise ReviewRequired("Staged submodule does not have the approved pin")
        git(staging, "commit", "-m", "Register component")
        candidate = git(staging, "rev-parse", "HEAD")
        package = temp / "candidate.bundle"
        # Excluding the base retains the candidate and changed tree objects only.
        git(staging, "bundle", "create", str(package), "HEAD", "^" + base)
        return candidate, package.read_bytes()


def _restore(parent, candidate, bundle):
    # Fetch into the disposable clone's object database. This leaves its branches untouched.
    with _scratch() as temp:
        package = temp / "candidate.bundle"
        package.write_bytes(bundle)
        git(parent, "fetch", "--quiet", "--no-tags", "--", str(package), "HEAD")
        if git(parent, "rev-parse", "--verify", "FETCH_HEAD") != candidate:
            raise ReviewRequired("Stored Git bundle does not supply the recorded candidate")


def _remote_ref(parent, remote, ref):
    row = git(parent, "ls-remote", "--refs", remote, ref)
    if not row:
        return None
    sha, reported = row.split("\t")
    if not SHA.fullmatch(sha) or reported != ref:
        raise ReviewRequired("Unexpected remote ref identity")
    return sha


def _publish(checkout, remote, ref, expected):
    try:
        publish_ref(checkout, remote, ref, expected)
    except subprocess.CalledProcessError:
        # A concurrent publisher may have won the create-only lease with this same candidate.
        if _remote_ref(checkout, remote, ref) != expected:
            raise


def _parent_id(remote):
    # File-only provider fixture. A replacement bare directory at the same URL is a different parent.
    url = urlsplit(remote)
    if url.scheme != "file" or url.netloc or url.query or url.fragment:
        raise ReviewRequired("Expected a local parent repository URI")
    root = Path(url2pathname(url.path)).resolve(strict=True)
    return bare_identity(root)


def publish_component(creation, approval, parent, parent_remote, base, child, pin):
    """Publish the fixed fixture to an approved parent clone and return its exact task commit."""
    if not SHA.fullmatch(base) or not SHA.fullmatch(pin):
        raise ValueError("Full base and child revisions are required")
    parent = Path(parent).resolve(strict=True)
    child = Path(child).resolve(strict=True)
    path = parent / COMPONENT
    head = git(parent, "rev-parse", "HEAD")
    worktrees = git(parent, "worktree", "list", "--porcelain", "-z").split("\0")
    if sum(entry.startswith("worktree ") for entry in worktrees) != 1:
        raise ReviewRequired("Expected an independent clone without linked worktrees")
    if git(parent, "rev-parse", "--symbolic-full-name", "HEAD") not in ("HEAD", MAIN, TASK):
        raise ReviewRequired("Expected the approved base or task branch, or a detached checkout")
    if (Path(git(parent, "rev-parse", "--show-toplevel")).resolve() != parent
            or git(parent, "remote", "get-url", "origin") != parent_remote
            or _remote_ref(parent, parent_remote, MAIN) != base
            or git(parent, "status", "--porcelain", "--ignore-submodules=none")
            or path.is_symlink() or path.parent.is_symlink()
            or not path.resolve().is_relative_to(parent)):
        raise ReviewRequired("Parent is not the approved clean clone")
    if git(child, "rev-parse", "--verify", pin + "^{commit}") != pin:
        raise ReviewRequired("Child revision is unavailable")
    creation.validate(approval)
    journal = PublicationJournal(creation.path)
    parent_id = _parent_id(parent_remote)
    binding = (approval.operation, parent_remote, parent_id, base, COMPONENT, TASK, pin, head)
    recorded = journal.bind(*binding)
    if head not in (base, recorded) or (head == base and path.exists()):
        raise ReviewRequired("Parent is not the approved clean clone")
    task = _remote_ref(parent, parent_remote, TASK)
    if task is not None and task != recorded and task != journal.bind(*binding):
        raise ReviewRequired("Task branch differs from the recorded candidate")

    repository = creation.resolve(approval)
    if approval.mode == "adopt" and _remote_ref(child, repository.remote, MAIN) != pin:
        raise ReviewRequired("Adoption requires the approved revision on the child remote")
    candidate, bundle = journal.candidate(
        approval.operation, repository, lambda: _prepare(parent, base, child, pin, repository.remote))
    _restore(parent, candidate, bundle)
    if creation.resolve(approval) != repository:
        raise ReviewRequired("Child remote changed before publication")
    if _parent_id(parent_remote) != parent_id or _remote_ref(parent, parent_remote, MAIN) != base:
        raise ReviewRequired("Parent base advanced before publishing the task branch")
    task = _remote_ref(parent, parent_remote, TASK)
    if task is not None and task != candidate:
        raise ReviewRequired("Task branch differs from the recorded candidate")
    if approval.mode == "create":
        _publish(child, repository.remote, MAIN, pin)
    elif _remote_ref(child, repository.remote, MAIN) != pin:
        raise ReviewRequired("Approved child revision changed before publication")
    _publish(parent, parent_remote, TASK, candidate)
    if head == base:
        git(parent, "checkout", "--quiet", "--detach", candidate)
    git(parent, "submodule", "update", "--init", "--", COMPONENT)
    return candidate
