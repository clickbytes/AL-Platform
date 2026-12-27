"""Join the remote creation phase to the existing file-only publication fixture."""

from pathlib import Path
import re

from test_git_publication import git, publish_ref

from . import ReviewRequired


COMPONENT = "components/demo"
MAIN = "refs/heads/main"
TASK = "refs/heads/task/component"
SHA = re.compile(r"[0-9a-f]{40}")


def publish_component(creation, approval, parent, parent_remote, base, child, pin):
    """Publish the fixed fixture to an approved parent clone and return its task commit."""
    if not SHA.fullmatch(base) or not SHA.fullmatch(pin):
        raise ValueError("Full base and child revisions are required")
    parent = Path(parent).resolve(strict=True)
    path = parent / COMPONENT
    if (Path(git(parent, "rev-parse", "--show-toplevel")).resolve() != parent
            or git(parent, "remote", "get-url", "origin") != parent_remote
            or git(parent, "rev-parse", "HEAD") != base
            or git(parent, "ls-remote", "--refs", parent_remote, MAIN) != f"{base}\t{MAIN}"
            or git(parent, "status", "--porcelain")
            or path.exists() or path.is_symlink() or path.parent.is_symlink()
            or not path.resolve().is_relative_to(parent)):
        raise ReviewRequired("Parent is not the approved clean clone")
    if git(child, "rev-parse", "--verify", pin + "^{commit}") != pin:
        raise ReviewRequired("Child revision is unavailable")

    repository = creation.resolve(approval)
    if approval.mode == "create":
        publish_ref(child, repository.remote, MAIN, pin)
    elif git(child, "ls-remote", "--refs", repository.remote, MAIN) != f"{pin}\t{MAIN}":
        raise ReviewRequired("Adoption requires the approved revision on the child remote")
    if creation.resolve(approval) != repository:
        raise ReviewRequired("Child remote changed before staging")
    git(parent, "submodule", "add", repository.remote, COMPONENT)
    expected = "160000 " + pin + " 0\t" + COMPONENT
    if (git(parent, "diff", "--cached", "--name-only").splitlines() != [".gitmodules", COMPONENT]
            or git(parent, "ls-files", "--stage", COMPONENT) != expected):
        raise ReviewRequired("Staged submodule does not have the approved pin")
    git(parent, "commit", "-m", "Register component")
    commit = git(parent, "rev-parse", "HEAD")
    if creation.resolve(approval) != repository:
        raise ReviewRequired("Child remote changed before publishing parent")
    if git(parent, "ls-remote", "--refs", parent_remote, MAIN) != f"{base}\t{MAIN}":
        raise ReviewRequired("Parent base advanced before publishing the task branch")
    publish_ref(parent, parent_remote, TASK, commit)
    return commit
