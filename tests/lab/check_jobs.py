"""Exercise late_job in two disposable repositories without any agent or account."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Thread
import time

FIXTURE = Path(__file__).with_name("late_job.py").resolve()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def fixture_origin(label):
    return f"https://example.invalid/al-lab/{label}.git"


def make_checkout(root, label):
    path = root / label / "demo"
    path.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    git = ["rtk", "proxy", "git"] if shutil.which("rtk") else ["git"]

    def invoke(*args, data=b""):
        return subprocess.run(
            [*git, *args], input=data, capture_output=True, check=True,
            env=env, cwd=path, timeout=15,
        ).stdout

    invoke("init", "--quiet", "--initial-branch=main")
    invoke("config", "--local", "remote.origin.url", fixture_origin(label))
    # Synthetic empty commits give identical directory names distinct, reproducible IDs.
    stream = (
        "commit refs/heads/main\n"
        "committer Fixture <fixture@example.invalid> 1700000000 +0000\n"
        f"data {len(label)}\n{label}\n\ndone\n"
    )
    invoke("fast-import", "--quiet", data=stream.encode("ascii"))
    return path, invoke("rev-parse", "HEAD").decode("ascii").strip()


def job_command(key, sha, code, delay):
    return [sys.executable, "-B", str(FIXTURE), "--run-id", key,
            "--expected-sha", sha, "--delay-ms", str(delay), "--exit-code", str(code)]


def next_record(child):
    records = Queue()
    reader = Thread(target=lambda: records.put(child.stdout.readline()), daemon=True)
    reader.start()
    try:
        return json.loads(records.get(timeout=20))
    except Empty as error:
        raise RuntimeError("job record timed out") from error


def expect_start(child, key, sha):
    first = next_record(child)
    require(first == {"phase": "started", "runId": key, "sha": sha}, "incorrect job identity")


def check_run(path, sha, code):
    key = f"result-{code}"
    delay = 1500
    start = time.monotonic()
    with subprocess.Popen(job_command(key, sha, code, delay), cwd=path,
                          stdout=subprocess.PIPE, text=True) as child:
        try:
            expect_start(child, key, sha)
            expected = {"runId": key, "sha": sha}
            # This readiness signal belongs to the test driver, not to an AI provider.
            require(child.poll() is None, "job already exited at simulated readiness")
            print(f"{key} synthetic-ready child=running", flush=True)
            rest, _ = child.communicate(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    elapsed = time.monotonic() - start
    require(elapsed >= delay / 1000, "job finished before its delay")
    require(child.returncode == code, "unexpected process result")
    require(json.loads(rest) == dict(expected, phase="finished", exitCode=code),
            "exit report does not match process")
    print(f"{key} finished exit={code} elapsed_ms={round(elapsed * 1000)}")


def retry_readonly(function, path, error):
    if os.name != "nt" or not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    function(path)


def main():
    root = Path(tempfile.mkdtemp(prefix="al-late-job-"))
    try:
        left, a = make_checkout(root, "first")
        right, b = make_checkout(root, "second")
        require(a != b, "fixture revisions must differ")
        check_run(left, a, 0)
        check_run(right, b, 23)
        wrong = subprocess.run(job_command("wrong", a, 0, 0), cwd=right,
                               capture_output=True, text=True, timeout=20)
        require(wrong.returncode == 125 and json.loads(wrong.stdout) == {
            "phase": "rejected", "runId": "wrong", "sha": b, "reason": "revision_mismatch"
        }, "wrong revision must be rejected before starting")
        print("wrong revision rejected before start")
        shutil.rmtree(root, onexc=retry_readonly)
    except BaseException:
        print(f"Fixture retained at {root}", file=sys.stderr)
        raise


if __name__ == "__main__":
    main()
