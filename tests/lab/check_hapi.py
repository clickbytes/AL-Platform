"""Run HAPI 0.37.5 in a disposable, loopback-only Linux guest with no provider login."""

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

from check_jobs import expect_start, job_command, make_checkout, next_record, require

URL = "http://127.0.0.1:33661"
QUIET = dict(stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def request(route, token, body=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    with urlopen(Request(URL + route, data, headers), timeout=5) as response:
        return json.load(response)


def wait_for(probe):
    for _ in range(60):
        value = probe()
        if value:
            return value
        time.sleep(0.2)
    raise RuntimeError("local service readiness timed out")


class Hub:
    def __init__(self, base):
        self.base = base
        self.runner_pid = None
        self.secret = secrets.token_urlsafe(32)
        self.env = dict(HOME=str(base), HAPI_HOME=str(base / "hub"), LANG="C.UTF-8",
                        PATH=os.environ["PATH"], HAPI_API_URL=URL, HAPI_LISTEN_HOST="127.0.0.1",
                        HAPI_LISTEN_PORT="33661", CLI_API_TOKEN=self.secret)

    def alive(self):
        require(self.process.poll() is None, "hub exited before readiness")
        try:
            return bool(request("/health", self.secret))
        except OSError:
            return False

    def __enter__(self):
        self.start()
        return self

    def start(self):
        self.process = subprocess.Popen(
            ["hapi", "hub"], cwd=self.base, env=self.env, stdout=subprocess.DEVNULL, **QUIET)
        try:
            wait_for(self.alive)
            self.jwt = request("/api/auth", self.secret, {"accessToken": self.secret})["token"]
        except BaseException:
            self.stop()
            raise

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def __exit__(self, *_):
        self.stop()

    def cli(self, *args):
        result = subprocess.run(["hapi", *args], env=self.env, cwd=self.base,
                                stdout=subprocess.PIPE, timeout=20, **QUIET)
        require(result.returncode == 0, f"HAPI {args[0]} failed")
        return result.stdout.decode()

    def check_root(self, root):
        def online():
            rows = request("/api/machines", self.jwt)["machines"]
            return rows if rows and (rows[0].get("runnerState") or {}).get("pid") else None

        machines = wait_for(online)
        require(len(machines) == 1, "expected exactly one test runner")
        self.runner_pid = machines[0]["runnerState"]["pid"]
        machine = machines[0]["id"]
        for path, allowed in ((root, True), (root.parent, False)):
            response = request(f"/api/machines/{machine}/list-directory", self.jwt,
                               {"path": str(path)})
            require(response["success"] is allowed, "unexpected directory grant")
            if not allowed:
                require("outside workspace roots" in response["error"], "unexpected denial")
        print("runner directory checks passed")
        return machine

    def stop_runner(self, measure_offline):
        self.cli("runner", "stop")
        # The hub's online list can still contain a stopped runner.
        if self.runner_pid is not None:
            wait_for(lambda: not Path(f"/proc/{self.runner_pid}").exists())
            start = time.monotonic()
            listed = len(request("/api/machines", self.jwt)["machines"])
            print(f"runner process exited, online entries immediately after stop={listed}")
            if measure_offline:
                while listed and time.monotonic() - start < 90:
                    time.sleep(1)
                    listed = len(request("/api/machines", self.jwt)["machines"])
                require(not listed, "stopped runner listed for at least 90s")
                print(f"first offline sample at {time.monotonic() - start:.1f}s")

    def synthetic_session(self, path, machine):
        # A session record, without starting an agent or submitting a prompt.
        body = {"tag": "fixture", "metadata": {"host": "lab", "machineId": machine,
                                              "path": str(path), "flavor": "codex"}}
        return request("/cli/sessions", self.secret, body)["session"]["id"]

    def job_rows(self, session, key):
        lines = self.cli("job", "list", session).splitlines()
        # Active jobs have a leading star in the 0.37.5 CLI.
        fields = [line.strip().removeprefix("* ").split(" · ") for line in lines]
        return [row for row in fields if len(row) >= 3 and row[0] == key]

    def check_meter(self, session, expected):
        rows = self.job_rows(session, "late-test")
        require(len(rows) == 1 and rows[0][2] == expected, f"late-test meter missing {expected}")

    def finish_during_outage(self, child, signal):
        self.stop()
        try:
            signal.touch(exist_ok=False)
            result = next_record(child)
            require(result["phase"] == "finished", "no result while hub offline")
            print("job finished with the hub offline")
            return result
        finally:
            self.start()

    def check_late_failure(self, session, path, sha, finish_offline):
        args = ["hapi", "job", "run", session, "late-test", "--label", "fixture",
                "--progress", "unknown", "--", *job_command("late-test", sha, 23, 1500),
                "--wait-for-release"]
        with subprocess.Popen(args, cwd=path, env=self.env, stdout=subprocess.PIPE,
                              text=True, **QUIET) as child:
            try:
                expect_start(child, "late-test", sha)
                self.check_meter(session, "running")
                require(child.poll() is None, "child finished before synthetic readiness")
                print("synthetic-ready meter=running", flush=True)
                signal = path / ".al-lab-release"
                records = []
                if finish_offline:
                    records.append(self.finish_during_outage(child, signal))
                else:
                    signal.touch(exist_ok=False)
                rest, _ = child.communicate(timeout=15)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        # HAPI appends a human-readable summary after the fixture's JSON record.
        records.extend(json.loads(line) for line in rest.splitlines() if line.startswith("{"))
        require(child.returncode == 23 and records == [{
            "phase": "finished", "runId": "late-test", "sha": sha, "exitCode": 23
        }], "job result mismatch")
        self.check_meter(session, "failed")
        print("exit=23 meter=failed")


def probe_replay(hub, session):
    """Count actual child starts independently of the displayed job list."""
    ledger = hub.base / "starts"
    require(not ledger.exists(), "replay probe needs a fresh directory")
    marker = (
        "import sys\n"
        "with open('starts', 'a', encoding='ascii') as f:\n"
        "    print(sys.argv[1], file=f)\n"
    )
    previous = []
    trial_ids = set()
    for index, key in enumerate(("trial-a", "trial-a", "control-b")):
        hub.cli("job", "run", session, key, "--label", "fixture", "--progress", "unknown",
                "--", sys.executable, "-B", "-c", marker, key)
        starts = ledger.read_text(encoding="ascii").splitlines()
        # Only the second invocation is allowed to be deduplicated.
        if index != 1 or starts != previous:
            require(starts == previous + [key], "unexpected replay probe ledger")
        previous = starts
        if key == "trial-a":
            rows = hub.job_rows(session, key)
            ids = {field.removeprefix("runId ") for row in rows for field in row
                   if field.startswith("runId ")}
            require(ids and "" not in ids, "missing trial run ID")
            trial_ids.update(ids)

    print(f"trial-a distinct run IDs observed={len(trial_ids)}")
    for key in ("trial-a", "control-b"):
        count = len(hub.job_rows(session, key))
        require(count > 0, "missing probe job in listing")
        print(f"{key} starts={starts.count(key)} rows={count}")
    if starts.count("trial-a") > 1:
        print("Duplicate execution observed. Do not retry on the basis of the job key.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--finish-offline", action="store_true",
                        help="Stop the hub until the child emits its final result")
    parser.add_argument("--measure-offline", action="store_true",
                        help="Poll for removal of the stopped runner for up to 90 seconds")
    parser.add_argument("--probe-replay", action="store_true",
                        help="Measure child starts when the same local job key is reused")
    args = parser.parse_args()
    require(sys.platform == "linux" and os.geteuid() != 0, "use a dedicated Linux test user")
    require([name for _, name in socket.if_nameindex()] == ["lo"],
            "run inside a network namespace with only loopback")
    base = Path(tempfile.mkdtemp(prefix="al-hapi-"))
    try:
        hub = Hub(base)
        require(hub.cli("--version").strip().endswith(" 0.37.5"), "requires HAPI 0.37.5")
        root = base / "projects"
        path, sha = make_checkout(root, "first")
        with hub:
            try:
                hub.cli("runner", "start", "--workspace-root", str(root))
                machine = hub.check_root(root)
                session = hub.synthetic_session(path, machine)
                hub.check_late_failure(session, path, sha, args.finish_offline)
                if args.probe_replay:
                    probe_replay(hub, session)
            finally:
                failure = sys.exception()
                try:
                    hub.stop_runner(args.measure_offline)
                except Exception:
                    if failure is None:
                        raise
                    failure.add_note("Runner shutdown could not be verified")
        with hub:
            hub.check_meter(session, "failed")
            print("after hub restart meter=failed")
    except BaseException:
        print(f"Private diagnostic folder retained at {base}", file=sys.stderr)
        raise
    shutil.rmtree(base)


if __name__ == "__main__":
    main()
