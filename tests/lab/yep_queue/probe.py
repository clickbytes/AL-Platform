#!/usr/bin/env python3
"""Probe stock Yep Anywhere's Project Queue without provider sign-in."""

import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid


VERSION = "0.15.1"
FOLLOWUP = "Report the synthetic lab marker, without starting tools."


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


class Fixture:
    def __init__(self, node, cli, root):
        self.node = node
        self.cli = cli
        self.root = root
        self.child = None
        self.boot = 0
        self.home = root / "home"
        self.sessions = self.home / ".claude" / "projects"
        self.sessions.mkdir(parents=True)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        self.env = {
            "PATH": f"{node.parent}:/usr/bin:/bin",
            "HOME": str(self.home),
            "LANG": "C.UTF-8",
            "TMPDIR": str(root),
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data-local"),
            "YEP_DATA_DIR": str(root / "data"),
            "YEP_PROVIDER_HOST_RUNTIME_DIR": str(root / "provider-runtime"),
            "YEP_UPDATE_CHECK": "false",
            "CLAUDE_CONFIG_DIR": str(self.sessions.parent),
            "CLAUDE_SESSIONS_DIR": str(self.sessions),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }

    def seed(self, name):
        project = self.root / name
        project.mkdir()
        session_id = str(uuid.uuid4())
        native = self.sessions / str(project).replace("/", "-")
        native.mkdir(parents=True)
        user_id, assistant_id = (str(uuid.uuid4()) for _ in range(2))
        shared = {"sessionId": session_id, "cwd": str(project),
                  "timestamp": "2026-01-01T00:00:00.000Z", "isSidechain": False}
        records = [
            {**shared, "type": "user", "uuid": user_id, "parentUuid": None,
             "message": {"role": "user", "content": "The synthetic lab marker is AMBER."}},
            {**shared, "type": "assistant", "uuid": assistant_id, "parentUuid": user_id,
             "message": {"id": "lab-history", "role": "assistant", "model": "fixture",
                         "content": [{"type": "text", "text": "Understood."}], "stop_reason": "end_turn"}},
        ]
        history = native / f"{session_id}.jsonl"
        history.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
        return project, session_id, history

    def call(self, method, path, body=None, *, discard_reply=False, key=None):
        headers = {"X-Yep-Anywhere": "true"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        with_connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            with_connection.request(method, path, body=data, headers=headers)
            if discard_reply:
                return None
            response = with_connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            with_connection.close()

    def json(self, method, path, body=None, expected=200, **options):
        status, response = self.call(method, path, body, **options)
        if status != expected:
            raise RuntimeError(f"Unexpected HTTP {status} for {method} {path.rsplit('/', 1)[-1]}")
        return response

    def start(self):
        self.boot += 1
        with (self.root / f"server-{self.boot}.log").open("wb") as log:
            self.child = subprocess.Popen(
                [self.node, self.cli, "--host", "127.0.0.1", "--port", str(self.port)],
                env=self.env, cwd=self.home, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            require(self.child.poll() is None, "Yep Anywhere exited during startup")
            try:
                if self.call("GET", "/api/project-queue")[0] == 200:
                    return
            except (OSError, ValueError, http.client.HTTPException):
                pass
            time.sleep(0.1)
        raise TimeoutError("Project Queue did not become ready")

    def stop(self, how=signal.SIGTERM):
        if self.child is None:
            return
        try:
            os.killpg(self.child.pid, how)
        except ProcessLookupError:
            pass
        try:
            self.child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            os.killpg(self.child.pid, signal.SIGKILL)
            self.child.wait(timeout=5)
        self.child = None

    def register(self, project, session):
        target = self.json("POST", "/api/projects", {"path": str(project), "gitInit": False})
        project_id = target["project"]["id"]
        details = self.json("GET", f"/api/projects/{project_id}/sessions")
        require(any(row["id"] == session for row in details["sessions"]),
                "The seeded session was not discoverable through the product API")
        return project_id, f"/api/projects/{project_id}/queue"


def target_body(session):
    return {"target": {"type": "existing-session", "sessionId": session, "provider": "claude"},
            "message": {"text": FOLLOWUP}}


def native_followup_count(history):
    rows = (json.loads(line) for line in history.read_bytes().splitlines() if line.strip())
    return sum(row.get("type") == "user" and FOLLOWUP in json.dumps(row.get("message")) for row in rows)


def probe(fixture):
    project, session, history = fixture.seed("primary")
    control, control_session, _ = fixture.seed("control")
    original_history = history.read_bytes()
    cli_version = subprocess.check_output(
        [fixture.node, fixture.cli, "--version"], env=fixture.env, cwd=fixture.home, timeout=8,
    ).decode().strip()
    require(VERSION in cli_version, "Unexpected Yep Anywhere version")

    fixture.start()
    project_id, path = fixture.register(project, session)
    control_id, control_path = fixture.register(control, control_session)
    require(fixture.json("GET", path)["items"] == [], "Fresh project queue was not empty")
    session_path = f"/api/projects/{project_id}/sessions/{session}"
    initial_detail = fixture.json("GET", session_path)

    # Close the client after sending the HTTP request, without reading its receipt.
    fixture.call("POST", path, target_body(session), discard_reply=True)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        rows = fixture.json("GET", path)["items"]
        if rows:
            break
        time.sleep(0.1)
    require(len(rows) == 1, "Exactly one queued item must be visible after the lost acknowledgement")
    first = rows[0]
    require(first["status"] == "queued" and first["target"]["sessionId"] == session
            and first["message"]["text"] == FOLLOWUP, "The queued item does not match the follow-up")
    paused = fixture.json("POST", "/api/project-queue/pause", {})
    require(paused["dispatchState"]["status"] == "paused", "Dispatcher did not pause")

    fixture.stop(signal.SIGKILL)
    fixture.start()
    restarted = fixture.json("GET", "/api/project-queue")
    require(restarted["dispatchState"]["status"] == "paused", "Cold-started dispatcher did not remain paused")
    rows = fixture.json("GET", path)["items"]
    require(len(rows) == 1 and rows[0]["id"] == first["id"]
            and rows[0]["target"] == first["target"] and rows[0]["message"] == first["message"],
            "Restart lost or duplicated the pending item")

    resumed = fixture.json("POST", "/api/project-queue/resume", {})
    require(resumed["dispatchState"]["status"] == "running", "Explicit resume did not unpause the dispatcher")
    promoted = fixture.json("POST", f"/api/project-queue/{project_id}/promote-now",
                            {"itemId": first["id"]})["promoteResult"]
    finished_detail = initial_detail
    states = set()
    auth_required = False
    if promoted["promoted"]:
        require(promoted["sessionId"] == session, "Promotion did not select the original session")
        until = time.monotonic() + 6
        while time.monotonic() < until:
            finished_detail = fixture.json("GET", session_path)
            require(finished_detail["session"]["id"] == session, "Session read switched identity")
            runtime = finished_detail.get("providerRuntimeStatus") or {}
            if runtime:
                states.add(f"{runtime['kind']}:{runtime['reason']}")
                auth_required |= bool(re.search(r"not logged in|please (?:run|log in)|authentication",
                                              runtime.get("message", ""), re.I))
            auth_required |= bool(re.search(r"not logged in|please (?:run /login|log in)|authentication",
                                            json.dumps(finished_detail["messages"]), re.I))
            if auth_required or runtime.get("kind") == "terminal":
                break
            time.sleep(0.2)
    primary = fixture.json("GET", path)["items"]
    require(all(row["id"] == first["id"] for row in primary) and len(primary) <= 1,
            "Resume added a duplicate primary item")
    retried = False
    dispatch_error = None
    if len(primary) == 1 and primary[0]["status"] == "failed":
        error = primary[0].get("lastError") or ""
        error = error.split(" Run:", 1)[0].splitlines()[0] if error else ""
        dispatch_error = re.sub(r"/tmp/[^\s,;)]+", "<scratch>", error)[:180]
        retry = fixture.json("POST", f"{path}/{first['id']}/retry", {})["item"]
        require(retry["id"] == first["id"] and retry["message"] == first["message"],
                "The per-item retry produced different work")
        retried = True

    # Deliberately replay enqueue on a separate project while paused.
    key = "synthetic-project-queue-replay"
    first_control = fixture.json("POST", control_path, target_body(control_session), expected=201, key=key)
    fixture.json("POST", "/api/project-queue/pause", {})
    second_control = fixture.json("POST", control_path, target_body(control_session), expected=201, key=key)
    control_rows = fixture.json("GET", control_path)["items"]
    require(len(control_rows) == 2 and first_control["item"]["id"] != second_control["item"]["id"],
            "The duplicate enqueue control did not reproduce two distinct items")
    require(all(row["projectId"] == control_id for row in control_rows), "Control crossed projects")

    latest = fixture.json("GET", path)["items"]
    count = native_followup_count(history)
    require(count <= 1, "The native transcript recorded duplicate follow-ups")
    return {
        "result": "passed",
        "yep_version": VERSION,
        "node_version": subprocess.check_output([fixture.node, "--version"], timeout=5).decode().strip(),
        "namespace_links": [name for _, name in socket.if_nameindex()],
        "main_enqueue_requests": 1,
        "lost_ack_items": 1,
        "restart_same_item": True,
        "restart_paused": True,
        "restart_pause_reason": restarted["dispatchState"]["reason"],
        "explicit_resume_unpaused": True,
        "after_resume_item_count": len(latest),
        "after_resume_statuses": [row["status"] for row in latest],
        "promote_succeeded": promoted["promoted"],
        "promote_reason": promoted["reason"],
        "promote_same_session": promoted.get("sessionId") == session,
        "post_promotion_runtime_states": sorted(states),
        "provider_requested_login": auth_required,
        "session_message_count_before": len(initial_detail["messages"]),
        "session_message_count_after": len(finished_detail["messages"]),
        "followup_observed_in_session": any(
            FOLLOWUP in json.dumps(row) for row in finished_detail["messages"]),
        "native_user_followup_records": count,
        "first_dispatch_error": dispatch_error,
        "first_dispatch_statuses": [row["status"] for row in primary],
        "explicit_retry_preserved_item": retried,
        "native_fixture_transcript_unchanged": history.read_bytes() == original_history,
        "separate_project_identical_post_control_items": len(control_rows),
        "same_idempotency_header_control": True,
    }


def main():
    if len(sys.argv) != 3 or sys.platform != "linux":
        raise SystemExit("Usage: python3 -B probe.py /path/to/node /path/to/yepanywhere/dist/cli.js")
    require([name for _, name in socket.if_nameindex()] == ["lo"], "Require a loopback-only namespace")
    root = Path(tempfile.mkdtemp(prefix="yq-", dir="/tmp"))
    fixture = Fixture(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), root)
    try:
        result = probe(fixture)
    except BaseException:
        print(f"Diagnostics retained: {root}", file=sys.stderr)
        raise
    finally:
        fixture.stop()
    shutil.rmtree(root)
    print(json.dumps({**result, "temporary_profile_removed": not root.exists()}, indent=2))


if __name__ == "__main__":
    main()
