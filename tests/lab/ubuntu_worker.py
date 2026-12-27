"""Execute a single revision-checked, delayed HAPI job in the dedicated Linux guest."""

import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile

from check_hapi import Hub, QUIET
from check_jobs import expect_start, fixture_origin, job_command, make_checkout, require
from checkout_gate import verify_checkout
from project_target import resolve_target


RUNNER_MACHINES = {"AL-Platform-Lab": "ubuntu-lab"}


def execute(hub, session, path, target, runner_machine, operation):
    sha = target["sha"]
    args = ["hapi", "job", "run", session, "late-test", "--label", "fixture",
            "--progress", "unknown", "--", *job_command(operation, sha, 23, 1000),
            "--wait-for-release"]
    path = verify_checkout(target, runner_machine, path)
    with subprocess.Popen(args, cwd=path, env=hub.env, stdout=subprocess.PIPE,
                          text=True, **QUIET) as child:
        try:
            expect_start(child, operation, sha)
            hub.check_meter(session, "running")
            print(json.dumps({"phase": "started", "runId": operation, "sha": sha}),
                  file=sys.__stdout__, flush=True)
            require(select.select([sys.stdin], [], [], 22)[0] and
                    sys.stdin.readline().strip() == "release", "missing disconnect signal")
            require(child.poll() is None, "job finished before disconnect")
            (path / ".al-lab-release").touch(exist_ok=False)
            output, _ = child.communicate(timeout=15)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    records = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    require(child.returncode == 23 and records == [
        dict(phase="finished", runId=operation, sha=sha, exitCode=23)
    ], "incorrect process result")
    hub.check_meter(session, "failed")
    return records[0]


def run(operation, sha, project, requested_machine):
    require(sys.platform == "linux" and os.geteuid() != 0, "use the dedicated guest user")
    require([name for _, name in socket.if_nameindex()] == ["lo"], "loopback only")
    require(re.fullmatch("[0-9a-f]{32}", operation), "invalid operation")
    runner_machine = RUNNER_MACHINES.get(os.environ.get("WSL_DISTRO_NAME"))
    base = Path(tempfile.mkdtemp(prefix="al-mobile-"))
    try:
        root = base / "projects"
        path, _ = make_checkout(root, "first")
        _, standby_sha = make_checkout(root, "second")
        target = resolve_target([
            dict(project="demo", role="linux-tests", machine="ubuntu-lab", online=True,
                 path=str(root / "first" / "demo"), repo=fixture_origin("first"), sha=sha),
            dict(project="demo", role="linux-tests", machine="ubuntu-standby", online=False,
                 path=str(root / "second" / "demo"), repo=fixture_origin("second"), sha=standby_sha),
        ], project, "linux-tests", requested_machine)
        path = verify_checkout(target, runner_machine, path)
        hub = Hub(base)
        require(hub.cli("--version").strip().endswith(" 0.37.5"), "requires HAPI 0.37.5")
        with hub:
            try:
                hub.cli("runner", "start", "--workspace-root", str(root))
                hapi_machine = hub.check_root(root)
                session = hub.synthetic_session(path, hapi_machine)
                result = execute(hub, session, path, target, runner_machine, operation)
            finally:
                hub.stop_runner(False)
    except BaseException:
        print(f"Private diagnostic folder retained at {base}", file=sys.stderr)
        raise
    shutil.rmtree(base)
    return result


if __name__ == "__main__":
    # Only the two fixture records belong on the pipe to the test bridge.
    from contextlib import redirect_stdout

    with redirect_stdout(sys.stderr):
        result = run(*sys.argv[1:])
    print(json.dumps(result), flush=True)
