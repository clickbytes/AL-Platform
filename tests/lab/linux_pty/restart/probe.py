"""Check PTY detachment and refusal of stale references after a real host kill."""

from contextlib import ExitStack, contextmanager
import ctypes
import errno
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time

from session import FIXTURE_EXIT, HOST_ENDED, STALE, birth


SESSION = Path(__file__).with_name("session.py")
TIMEOUT = 6


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def _wait(check, description):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        result = check()
        if result is not None:
            return result
        time.sleep(0.025)
    raise TimeoutError(description)


def _command(action, *args):
    return [sys.executable, "-B", str(SESSION), action, *map(str, args)]


def _request(endpoint, action, **fields):
    request = json.dumps({"action": action, **fields})
    result = subprocess.run(_command("client", endpoint, request), capture_output=True, timeout=TIMEOUT)
    reply = json.loads(result.stdout) if result.stdout else None
    return result.returncode, reply


def _status(endpoint, condition):
    def check():
        if not endpoint.exists():
            return None
        code, reply = _request(endpoint, "status")
        return reply if code == 0 and condition(reply) else None

    return _wait(check, "Host did not expose the expected state")


def _replay(endpoint, ref, after, text):
    def check():
        code, reply = _request(endpoint, "attach", reference=ref, after=after)
        lines = reply["records"] if code == 0 else []
        expected = [{"sequence": after + 1, "text": text}]
        return lines if lines == expected else None

    return _wait(check, "Expected output was not replayed")


@contextmanager
def _process(arguments, **kwargs):
    with subprocess.Popen(arguments, **kwargs) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=TIMEOUT)


def _attach(stack, endpoint, reference, after, text):
    arguments = _command("client", endpoint, json.dumps({"action": "attach", "reference": reference, "after": after}),
                         "hold")
    child = stack.enter_context(_process(arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    require(select.select([child.stdout], [], [], TIMEOUT)[0], "Client did not attach")
    response = json.loads(child.stdout.readline())
    require(response == {"status": "ok", "reference": reference,
                         "records": [{"sequence": after + 1, "text": text}]}, "Unexpected attachment result")
    return child


def _reap(pid):
    def check():
        result = os.waitpid(pid, os.WNOHANG)
        return os.waitstatus_to_exitcode(result[1]) if result[0] == pid else None

    return _wait(check, "Orphaned PTY process did not exit after host loss")


def _host(stack, endpoint, directory):
    directory.mkdir()
    return stack.enter_context(_process(_command("host", endpoint, directory), stdout=subprocess.DEVNULL))


def _expect_unchanged(endpoint, fresh, directory):
    status = _status(endpoint, lambda row: row["reference"] == fresh)
    require(status["inputBytes"] == 0 and status["childExit"] is None and status["sequence"] == 1,
            "Stale input changed the replacement session")
    require((directory / "received-input").read_bytes() == b"", "Replacement PTY received stale input")


def _measure(root, stack):
    endpoint = root / "session.sock"
    first = root / "first"
    old_host = _host(stack, endpoint, first)
    initial = _status(endpoint, lambda row: row["sequence"] == 1)
    old = initial["reference"]
    require(old["hostPid"] == old_host.pid and old["hostBirth"] == birth(old_host.pid), "Unexpected host identity")
    first_view = _attach(stack, endpoint, old, 0, "READY")
    _status(endpoint, lambda row: row["views"] == 1)
    first_view.stdin.write(b"detach\n")
    first_view.stdin.flush()
    first_detach = first_view.wait(timeout=TIMEOUT)
    require(first_detach == 0, "Original client failed to detach")
    _status(endpoint, lambda row: row["views"] == 0)
    (first / "release-output").touch(exist_ok=False)
    detached = _status(endpoint, lambda row: row["sequence"] == 2 and row["views"] == 0)
    require(detached["reference"] == old, "Detached process identity changed")
    connected = _attach(stack, endpoint, old, 1, "OUTPUT_WITHOUT_CLIENT")
    _status(endpoint, lambda row: row["views"] == 1)
    require(_request(endpoint, "input", reference=old, text="identity") == (0, {"status": "ok"}),
            "Reattached process refused current-generation input")
    _replay(endpoint, old, 2, f"IDENTITY {old['pid']} {old['birth']}")
    require((first / "received-input").read_bytes() == b"identity\n", "Unexpected old process input")

    require(birth(old_host.pid) == old["hostBirth"], "Old PID birth changed before forced termination")
    old_host.kill()
    host_exit = old_host.wait(timeout=TIMEOUT)
    old_view_exit = connected.wait(timeout=TIMEOUT)
    orphan_exit = _reap(old["pid"])
    require(host_exit == -signal.SIGKILL and old_view_exit == HOST_ENDED and orphan_exit == -signal.SIGHUP,
            "Old host kill did not close the client and hang up its PTY")
    require(not Path(f"/proc/{old['pid']}").exists(), "Original PTY process still exists")
    with socket.socket(socket.AF_UNIX) as disconnected:
        require(disconnected.connect_ex(str(endpoint)) == errno.ECONNREFUSED, "The old socket still has a listener")
    require(endpoint.is_socket(), "Unexpected object at fixture socket path")
    endpoint.unlink()

    second = root / "second"
    new_host = _host(stack, endpoint, second)
    fresh = _status(endpoint, lambda row: row["sequence"] == 1)["reference"]
    require(fresh["generation"] != old["generation"] and fresh["sessionId"] == old["sessionId"]
            and fresh["hostPid"] == new_host.pid and fresh["hostBirth"] == birth(new_host.pid),
            "Replacement target did not establish the expected generation")
    stale_cases = (
        ("old_attachment", "attach", {"reference": old, "after": 0}),
        ("old_input", "input", {"reference": old, "text": "exit"}),
        ("old_generation_with_current_identity", "input",
         {"reference": dict(fresh, generation=old["generation"]), "text": "exit"}),
        ("current_generation_with_wrong_birth", "input",
         {"reference": dict(fresh, birth=fresh["birth"] + 1), "text": "exit"}),
    )
    stale_exits = {}
    for label, action, fields in stale_cases:
        code, reply = _request(endpoint, action, **fields)
        require((code, reply) == (STALE, {"status": "stale"}), "Stale reference was not rejected")
        stale_exits[label] = code
    _expect_unchanged(endpoint, fresh, second)
    require(_request(endpoint, "attach", reference=fresh, after=0) == (
        0, {"status": "ok", "reference": fresh, "records": [{"sequence": 1, "text": "READY"}]}),
        "Replacement session replay contains old output")
    require(_request(endpoint, "input", reference=fresh, text="exit") == (0, {"status": "ok"}),
            "Current session refused exit")
    _status(endpoint, lambda row: row["childExit"] == FIXTURE_EXIT)
    require((second / "received-input").read_bytes() == b"exit\n", "Replacement PTY did not record exactly one valid exit")
    require(not Path(f"/proc/{fresh['pid']}").exists(), "Replacement PTY process still exists")
    new_host.terminate()
    new_host_exit = new_host.wait(timeout=TIMEOUT)
    require(new_host_exit == -signal.SIGTERM, "Replacement host did not stop")
    return {"result": "passed", "transport": "private Unix socket", "kernel": os.uname().release,
            "detached_client_exit": first_detach, "detached_views": 0, "detached_output_recovered": True,
            "same_generation_child_identity": True, "old": old, "replacement": fresh, "old_host_exit": host_exit,
            "old_attached_client_exit": old_view_exit, "old_child_exit": orphan_exit,
            "socket_refused_before_replacement": True, "stale_request_exits": stale_exits,
            "replacement_child_received_stale_bytes": 0, "replacement_has_only_its_own_output": True,
            "replacement_child_exit": FIXTURE_EXIT, "replacement_host_exit": new_host_exit}


def probe():
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Run this fixture as an unprivileged user on Linux")
    libc = ctypes.CDLL(None, use_errno=True)
    # Adopt and reap the orphaned terminal child after the owning host is killed.
    require(libc.prctl(36, 1, 0, 0, 0) == 0, "Cannot configure a private child subreaper")
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    require(not children.read_text().strip(), "Use a dedicated probe process with no existing children")
    try:
        with tempfile.TemporaryDirectory(prefix="al-pty-restart-") as temporary, ExitStack() as stack:
            root = Path(temporary)
            evidence = _measure(root, stack)
        require(not children.read_text().strip(), "An owned child escaped normal teardown")
    finally:
        # If an earlier assertion fails, only reaped subprocesses and this probe's orphans can remain.
        for value in children.read_text().split():
            pid = int(value)
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
    require(not root.exists(), "Fixture directory or socket survived cleanup")
    return {**evidence, "private_directory_removed": True, "owned_children_reaped": True}


if __name__ == "__main__":
    print(json.dumps(probe(), indent=2))
