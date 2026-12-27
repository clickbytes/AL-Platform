"""Resume a fixed official Codex test thread from a headless Android client."""

import argparse
import json
from pathlib import Path
import secrets
import shutil
import tempfile
from threading import Event
import time

from check_android_inbox import _disconnected, _map, _require_identity, _reverse_hosts
from check_android_voice import tap
from check_jobs import fixture_origin, make_checkout, require, retry_readonly
from check_mobile import Emulator, PACKAGE, SOCKET
from check_provider_session import turn
from checkout_gate import verify_checkout
from provider_handoff import Binding, PROMPT
from provider_handoff.server import Handoff


def open_conversation(guest, ticket, operation, binding):
    result = guest.shell("am", "start", "-W", "-n", PACKAGE + "/.HandoffActivity",
                         "--es", "ticket", ticket, "--es", "operation", operation,
                         "--es", "project", binding.project, "--es", "role", binding.role,
                         "--es", "sha", binding.sha, "--es", "session", binding.session_id)
    require("Status: ok" in result, "Conversation screen did not launch")


def exercise(guest, args, directory):
    path, sha = make_checkout(directory, "handoff")
    approved = dict(machine="desktop-lab", path=str(path), sha=sha, repo=fixture_origin("handoff"))
    checkout = verify_checkout(approved, "desktop-lab", path)
    label = secrets.token_hex(8)
    initial = time.monotonic()
    thread, reply = turn(checkout, [
        "--no-read-memories", "--no-subagents", "--web-search", "disabled",
        "--sandbox", "read-only", "--skip-git-repo-check", "--json",
        "Remember synthetic label " + label + ". Reply exactly RECORDED and do not call tools.",
    ])
    require(reply == "RECORDED", "Initial provider response mismatch")
    initial_duration = round(time.monotonic() - initial, 2)
    binding = Binding("demo", "desktop-lab", sha, thread, path, "continuity")
    admitted = Event()
    offline = Event()
    resumed = Event()
    starts = []
    latency = []

    def resume(text):
        starts.append(True)
        admitted.set()
        require(offline.wait(60), "Android did not disconnect in time")
        before = time.monotonic()
        target = verify_checkout(approved, "desktop-lab", path)
        session, answer = turn(target, ["resume", "--skip-git-repo-check", "--json", thread, text])
        require(session == thread and answer == label, "Provider returned another session or label")
        latency.append(round(time.monotonic() - before, 2))
        resumed.set()
        return answer

    operation = secrets.token_hex(16)
    with Handoff(directory, binding, resume, drop_first_reply=True) as bridge:
        host = "tcp:" + str(bridge.http.server_port)
        mapped = False
        try:
            _map(guest, args.avd, host)
            mapped = True
            ticket = bridge.ticket
            open_conversation(guest, ticket, operation, binding)
            nodes = guest.screen("Ready", "Follow-up text", "Send follow-up")
            require(any(sha in value for value in nodes if value), "Revision missing from mobile preview")
            guest.tap(nodes["Follow-up text"])
            # This fixed ASCII sentence is entered into the editable device field.
            guest.shell("input", "text", PROMPT.replace(" ", "%s"))
            guest.shell("input", "keyevent", "KEYCODE_BACK")
            guest.screen(PROMPT)
            tap(guest, "Send follow-up")
            guest.screen("Connection unavailable")
            require(admitted.wait(5), "The host did not receive Android's follow-up")
            guest.adb("reverse", "--remove", SOCKET)
            mapped = False
            guest.shell("am", "force-stop", PACKAGE)
            _disconnected(guest, args.avd)
            offline.set()
            require(resumed.wait(100), "Provider did not recover the label")
            _disconnected(guest, args.avd)
            _map(guest, args.avd, host)
            mapped = True
            open_conversation(guest, ticket, operation, binding)
            nodes = guest.screen("Pending", "Send follow-up")
            require(nodes["Send follow-up"].get("enabled") == "false", "Reopening enabled a second send")
            tap(guest, "Refresh")
            guest.screen("Completed", label)
            if args.captures:
                guest.capture(args.captures / "conversation-recovered.png")
            tap(guest, "Refresh")
            guest.screen("Completed", label)
            bridge.revoke()
            tap(guest, "Refresh")
            nodes = guest.screen("Access denied")
            require(label not in nodes and PROMPT not in nodes, "Revoked phone still displayed the reply")
        finally:
            offline.set()
            if mapped:
                _require_identity(guest, args.avd)
                guest.adb("reverse", "--remove", SOCKET)
    require(starts == [True] and len(latency) == 1, "Follow-up executed more than once")
    return dict(provider="Codex CLI", device="Android API 36 AVD", transport="loopback ADB reverse",
                actualProviderTurns=2, followupSubmissionsFromUser=1, followupExecutions=len(starts),
                threadRecovered=True, replyRecoveredOnDevice=True, scene="force-stop after lost acknowledgement",
                revokedReadDenied=True, initialTurnSeconds=initial_duration, resumedTurnSeconds=latency[0],
                project=binding.project, role=binding.role, revision=sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--avd", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--captures", type=Path)
    args = parser.parse_args()
    args.report = args.report.resolve()
    if not args.apk.is_file() or args.report.exists() or not args.report.parent.is_dir():
        parser.error("Choose an APK and a new private report file")
    if args.captures and not args.captures.is_dir():
        parser.error("Choose an existing private capture directory")
    guest = Emulator(args)
    directory = Path(tempfile.mkdtemp(prefix="android-provider-", dir=args.report.parent))
    installed = False
    try:
        try:
            require("Success" in guest.adb("install", str(args.apk.resolve())), "APK install failed")
            installed = True
            report = exercise(guest, args, directory)
        finally:
            _require_identity(guest, args.avd)
            if installed:
                require("Success" in guest.adb("uninstall", PACKAGE), "APK uninstall failed")
            require(not _reverse_hosts(guest), "Unexpected retained reverse mapping")
        with args.report.open("x", encoding="utf-8") as file:
            file.write(json.dumps(report, indent=2) + "\n")
    except BaseException:
        print("Private diagnostic directory retained at", directory)
        raise
    require(directory.parent == args.report.parent and directory.name.startswith("android-provider-"),
            "Unexpected trial directory")
    shutil.rmtree(directory, onexc=retry_readonly)
    print(args.report)


if __name__ == "__main__":
    main()
