"""Deliver a real job result through a private ntfy server and open it on Android."""

import argparse
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import tempfile
import time

from check_android_inbox import _map, _require_identity, _reverse_hosts
from check_jobs import require
from check_mobile import Emulator, PACKAGE, SOCKET
from mobile_bridge import Bridge
from ntfy.isolated import Server
from wsl_job import WslJob


PUSH = "io.heckel.ntfy"
PUSH_SOCKET = "tcp:38766"
APK_DIGEST = "86c3d896608696f7d5d563e36a3d3570bc2972a2a5fbb389092442e53702d275"
TITLE = "Project update"
MESSAGE = "A project needs attention"


def install(guest, apk, package):
    require("package:" + package not in guest.shell("pm", "list", "packages", package).splitlines(),
            "Use a clean dedicated guest")
    require("Success" in guest.adb("install", str(apk.resolve())), "Test package installation failed")


def publish(server, operation, message):
    return json.loads(server.request("/" + server.topic, data=message.encode("utf-8"), headers={
        "Authorization": "Bearer " + server.token, "Title": TITLE, "Click": "al-lab://jobs/" + operation,
    }))


def matching_notification(guest, message):
    dump = guest.shell("dumpsys", "notification", "--noredact")
    # Only current records count. History may still contain previously dismissed messages.
    active = dump.partition("Notification List:")[2].partition("Enqueued Notification List:")[0]
    for entry in active.split("NotificationRecord(")[1:]:
        lines = entry.splitlines()
        if lines and "pkg=" + PUSH in lines[0] and TITLE in entry and message in entry:
            return True
    return False


def await_message(guest, message, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if matching_notification(guest, message):
            return True
        time.sleep(0.35)
    return False


def tap_notification(guest, message, hidden):
    guest.shell("cmd", "statusbar", "expand-notifications")
    try:
        display = guest.screen(message, packages=("android", "com.android.systemui", PUSH), timeout=20)
        require(not any(value in text for text in display if text for value in hidden),
                "Project details in notification shade")
        guest.tap(display[message])
    finally:
        guest.shell("cmd", "statusbar", "collapse")


def open_link(guest, reference):
    output = guest.shell("am", "start", "-W", "-a", "android.intent.action.VIEW",
                        "-d", "al-lab://jobs/" + reference, "-p", PACKAGE)
    require("Status: ok" in output, "Android could not route the opaque link")


def exercise(guest, args, bridge, worker, server):
    operation = bridge.target["operationId"]
    host = "tcp:" + str(bridge.http.server_port)
    require(PUSH_SOCKET not in guest.adb("reverse", "--list"), "Notification port already mapped")
    mapped = False
    push_mapped = False
    try:
        _map(guest, args.avd, host)
        mapped = True
        guest.adb("reverse", "--no-rebind", PUSH_SOCKET, "tcp:" + str(server.port))
        push_mapped = True
        guest.shell("pm", "grant", PUSH, "android.permission.POST_NOTIFICATIONS")
        launch = guest.shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d",
                             "ntfy://127.0.0.1:38766/" + server.topic + "?secure=false", PUSH)
        require("Status: ok" in launch, "ntfy subscription did not open")
        guest.screen("127.0.0.1:38766/" + server.topic, packages=(PUSH,), timeout=30)
        guest.launch("--es", "ticket", bridge.ticket)
        guest.tap(guest.screen("Run tests")["Run tests"])
        try:
            guest.screen("No reply received")
            guest.shell("input", "keyevent", "KEYCODE_HOME")
            guest.verify_home()
            require(worker.started.wait(15), "No observed job start")
        finally:
            worker.release.set()
        result = bridge.future.result(timeout=45)
        require(result == dict(bridge.target, status="failed", exitCode=23), "Wrong Ubuntu job result")
        original = list(bridge.lookups)
        open_link(guest, secrets.token_hex(16))
        guest.screen("Job unavailable")
        require(bridge.lookups == original, "Wrong job reference made a lookup")
        guest.shell("input", "keyevent", "KEYCODE_HOME")
        guest.verify_home()
        before = time.monotonic()
        event = publish(server, operation, MESSAGE)
        require(event["event"] == "message" and event["message"] == MESSAGE, "Publish failed")
        require(await_message(guest, MESSAGE, 35), "No active ntfy notification for the job")
        latency = round((time.monotonic() - before) * 1000)
        hidden = list(bridge.target.values()) + ["Exit code 23"]
        tap_notification(guest, MESSAGE, hidden)
        guest.screen("Job details", "failed", "Exit code 23", *bridge.target.values(), timeout=20)
        if args.captures:
            guest.capture(args.captures / "push-job-details.png")
        require(bridge.lookups == original + ["failed"], "Tap did not refresh the original job")
        guest.shell("input", "keyevent", "KEYCODE_HOME")
        guest.verify_home()
        second = "A project update is available"
        second_event = publish(server, operation, second)
        require(second_event["id"] != event["id"], "Expected an independent second alert")
        require(await_message(guest, second, 35), "No second ntfy notification")
        bridge.ticket = secrets.token_hex(16)
        tap_notification(guest, second, hidden)
        denied = guest.screen("Access denied", timeout=20)
        require(not any(value in denied for value in hidden), "Revoked job details visible")
        require(bridge.denied.is_set() and worker.starts == [operation] and bridge.submissions == [operation],
                "Revocation or job cardinality check failed")
        return dict(publisher="self-hosted ntfy 2.39.0", subscriber="ntfy Android 1.26.0 fdroid",
                    apiLevel=36, delivery="foreground subscription service on ADB loopback",
                    source="Ubuntu HAPI child", childExit=23, childStarts=1,
                    postedAlerts=2, detectionMs=latency, firstTap="correct job", secondTap="access denied",
                    wrongLinkLookupCount=0, sha=bridge.target["sha"])
    finally:
        _require_identity(guest, args.avd)
        if push_mapped:
            guest.adb("reverse", "--remove", PUSH_SOCKET)
        if mapped:
            guest.adb("reverse", "--remove", SOCKET)
        require(not _reverse_hosts(guest), "AL reverse mapping still present")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--avd", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--ntfy-apk", type=Path, required=True)
    parser.add_argument("--ntfy-exe", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--captures", type=Path)
    args = parser.parse_args()
    args.report = args.report.resolve()
    if args.report.exists() or not args.report.parent.is_dir():
        parser.error("Choose a new private report path")
    if args.captures and not args.captures.is_dir():
        parser.error("Choose an existing private capture directory")
    with args.ntfy_apk.open("rb") as file:
        require(hashlib.file_digest(file, "sha256").hexdigest() == APK_DIGEST, "Unexpected ntfy APK")
    guest = Emulator(args)
    directory = Path(tempfile.mkdtemp(prefix="android-push-", dir=args.report.parent))
    installed = []
    try:
        try:
            for apk, package in ((args.apk, PACKAGE), (args.ntfy_apk, PUSH)):
                install(guest, apk, package)
                installed.append(package)
            worker = WslJob()
            with Server(args.ntfy_exe, directory) as server, Bridge(directory, worker) as bridge:
                report = exercise(guest, args, bridge, worker, server)
        finally:
            _require_identity(guest, args.avd)
            for package in reversed(installed):
                require("Success" in guest.adb("uninstall", package), "Uninstall failed")
        with args.report.open("x", encoding="utf-8") as file:
            file.write(json.dumps(report, indent=2) + "\n")
    except BaseException:
        print("Private diagnostic directory retained at", directory)
        raise
    require(directory.parent == args.report.parent and directory.name.startswith("android-push-"),
            "Unexpected trial directory")
    shutil.rmtree(directory)
    print(args.report)


if __name__ == "__main__":
    main()
