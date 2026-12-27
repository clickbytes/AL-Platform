#!/usr/bin/env python3
"""Verify and run one fixed hosted lab job in the approved checkout."""

import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

from check_jobs import job_command
from checkout_gate import verify_checkout


ORIGIN = "https://github.com/clickbytes/AL-Platform.git"
WORKFLOW = "Hosted target lab"
TARGET_OS = {"ubuntu-24.04": "Linux", "windows-2025": "Windows"}
EXIT_CODE = 23


def dispatch_record(environment):
    def matching(name, pattern):
        value = environment.get(name, "")
        return value if re.fullmatch(pattern, value) else None

    target = environment.get("AL_LAB_TARGET")
    return {
        "workflow": WORKFLOW,
        "runId": matching("GITHUB_RUN_ID", r"[1-9][0-9]{0,19}"),
        "runAttempt": matching("GITHUB_RUN_ATTEMPT", r"[1-9][0-9]{0,9}"),
        "operation": matching("AL_LAB_OPERATION", r"[0-9a-f]{32}"),
        "sha": matching("AL_LAB_REVISION", r"[0-9a-f]{40}"),
        "target": target if target in TARGET_OS else None,
    }


def run_target(environment, actual_path, origin=ORIGIN):
    record = dispatch_record(environment)
    if (None in record.values()
            or environment.get("GITHUB_REPOSITORY") != "clickbytes/AL-Platform"
            or environment.get("GITHUB_REF") != "refs/heads/main"
            or environment.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or environment.get("GITHUB_WORKFLOW") != WORKFLOW):
        return dict(record, result="rejected", reason="invalid_dispatch", starts=0)

    if environment.get("GITHUB_SHA") != record["sha"]:
        return dict(record, result="rejected", reason="stale_revision", starts=0)
    expected_os = TARGET_OS[record["target"]]
    if environment.get("RUNNER_OS") != expected_os or platform.system() != expected_os:
        return dict(record, result="rejected", reason="wrong_runner_os", starts=0)

    verification = {
        "machine": record["target"],
        "path": environment.get("AL_LAB_CHECKOUT"),
        "repo": origin,
        "sha": record["sha"],
    }
    try:
        path = verify_checkout(verification, record["target"], actual_path)
    except ValueError:
        return dict(record, result="rejected", reason="checkout_mismatch", starts=0)

    operation = record["operation"]
    sha = record["sha"]
    expected_start = {"phase": "started", "runId": operation, "sha": sha}
    expected_end = dict(expected_start, phase="finished", exitCode=EXIT_CODE)
    try:
        child = subprocess.run(
            job_command(operation, sha, EXIT_CODE, 100),
            cwd=path, capture_output=True, timeout=20,
        )
        events = [json.loads(line) for line in child.stdout.splitlines()]
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict(record, result="failed", reason="job_observation_unavailable", starts=None)

    starts = events.count(expected_start)
    if child.returncode != EXIT_CODE or events != [expected_start, expected_end]:
        return dict(record, result="failed", reason="wrong_job_result", starts=starts)
    return dict(record, result="verified", os=expected_os, starts=starts, exitCode=EXIT_CODE)


def main():
    record = run_target(os.environ, Path.cwd())
    print(json.dumps(record, separators=(",", ":")))
    return 0 if record["result"] == "verified" else 1


if __name__ == "__main__":
    sys.exit(main())
