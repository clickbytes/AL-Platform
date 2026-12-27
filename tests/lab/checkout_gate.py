"""Verify a selected lab checkout in the runner's local environment."""

import os
from pathlib import Path
import re
import shutil
import subprocess


def _git_output(path, *args):
    git = ["rtk", "proxy", "git"] if shutil.which("rtk") else ["git"]
    environment = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run([*git, *args], cwd=path, env=environment, stdin=subprocess.DEVNULL,
                            capture_output=True, check=True, timeout=15)
    return os.fsdecode(result.stdout)


def verify_checkout(target, runner_machine, path):
    """Return the checked repository root, or raise without exposing local details."""
    if not isinstance(target, dict):
        raise ValueError("Invalid checkout target")
    if not runner_machine or target.get("machine") != runner_machine:
        raise ValueError("Wrong runner machine")
    sha, origin, approved_path = target.get("sha"), target.get("repo"), target.get("path")
    if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or not isinstance(origin, str) or not origin.strip()
            or not isinstance(approved_path, str) or not approved_path.strip()):
        raise ValueError("Invalid checkout target")

    try:
        checkout = Path(path).resolve(strict=True)
        approved = Path(approved_path).resolve(strict=True)
        if checkout != approved:
            raise ValueError("Wrong checkout path")
        root = _git_output(checkout, "rev-parse", "--show-toplevel").rstrip("\r\n")
        if Path(root).resolve(strict=True) != checkout:
            raise ValueError("Checkout is not the Git root")
        actual_origin = _git_output(checkout, "config", "--local", "--no-includes",
                                    "--null", "--get-all", "remote.origin.url")
        if actual_origin != origin + "\0":
            raise ValueError("Wrong checkout origin")
        if _git_output(checkout, "rev-parse", "--verify", "HEAD^{commit}").strip() != sha:
            raise ValueError("Wrong checkout revision")
    except (OSError, RuntimeError, TypeError, subprocess.SubprocessError):
        raise ValueError("Checkout metadata unavailable") from None
    return checkout
