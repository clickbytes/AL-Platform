#!/usr/bin/env python3
"""Emit start and finish records from a revision-checked, read-only lab job."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


REVISION_MISMATCH = 125
REVISION_UNAVAILABLE = 126


def emit(phase, **fields):
    print(json.dumps({"phase": phase, **fields}, separators=(",", ":")), flush=True)


class FixtureParser(argparse.ArgumentParser):
    def error(self, message):
        # Parser messages can include arbitrary input, so keep the record bounded.
        emit("rejected", reason="invalid_arguments")
        raise SystemExit(2)


def current_revision():
    git = ["git", "rev-parse", "--show-prefix", "--verify", "HEAD"]
    proxy = shutil.which("rtk")
    command = [proxy, "proxy", *git] if proxy else git
    environment = os.environ.copy()
    for key in list(environment):
        if key.startswith("GIT_"):
            del environment[key]
    try:
        result = subprocess.run(
            command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = result.stdout.strip()
    return sha.decode("ascii") if re.fullmatch(rb"[0-9a-f]{40}", sha) else None


def main():
    parser = FixtureParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="Short synthetic run identifier")
    parser.add_argument("--expected-sha", required=True, help="Approved 40-digit Git revision")
    parser.add_argument("--delay-ms", required=True, type=int, help="Delay from 0 to 30,000 milliseconds")
    parser.add_argument("--exit-code", required=True, type=int, help="Process exit code from 0 to 124")
    parser.add_argument("--wait-for-release", action="store_true",
                        help="Wait for the lab observer's signal before starting the delay")
    args = parser.parse_args()
    if not (
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.run_id)
        and re.fullmatch(r"[0-9a-fA-F]{40}", args.expected_sha)
        and 0 <= args.delay_ms <= 30_000
        and 0 <= args.exit_code <= 124
    ):
        parser.error("invalid argument value")

    sha = current_revision()
    if sha is None:
        emit("rejected", runId=args.run_id, reason="revision_unavailable")
        return REVISION_UNAVAILABLE
    if sha != args.expected_sha.lower():
        emit("rejected", runId=args.run_id, sha=sha, reason="revision_mismatch")
        return REVISION_MISMATCH

    emit("started", runId=args.run_id, sha=sha)
    if args.wait_for_release:
        deadline = time.monotonic() + 30
        while not Path(".al-lab-release").is_file():
            if time.monotonic() >= deadline:
                emit("rejected", runId=args.run_id, reason="observer_timeout")
                return 127
            time.sleep(0.05)
    time.sleep(args.delay_ms / 1000)
    emit("finished", runId=args.run_id, sha=sha, exitCode=args.exit_code)
    return args.exit_code


if __name__ == "__main__":
    sys.exit(main())
