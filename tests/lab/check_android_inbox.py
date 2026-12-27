"""Measure durable inbox catch-up on one private Android emulator over ADB reverse."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Condition
import time

from check_jobs import require
from check_mobile import Emulator, PACKAGE, SOCKET
from mobile_bridge import Bridge, TARGET


CLIENT = "phone"
PROJECT = TARGET["project"]
OTHER_PROJECT = "other-project"
OFFLINE_PAIRS = 24


class PageReads:
    def __init__(self, page):
        self.page = page
        self.requests = []
        self.changed = Condition()

    def __call__(self, client, project, after, limit, *, grant_start=None):
        try:
            return self.page(client, project, after, limit, grant_start=grant_start)
        finally:
            with self.changed:
                self.requests.append(after)
                self.changed.notify_all()

    def expect(self, *expected):
        with self.changed:
            require(self.changed.wait_for(lambda: len(self.requests) >= len(expected), timeout=15),
                    "Android did not request the expected inbox pages")
            require(self.requests == list(expected), "Unexpected inbox request sequence")


class NoJobs:
    def __init__(self):
        self.calls = 0

    def __call__(self, *_):
        self.calls += 1
        raise RuntimeError("Inbox exercise unexpectedly dispatched a job")


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _progress(output, phase, **fields):
    output.write(json.dumps({"utc": _utc(), "phase": phase, **fields}) + "\n")
    output.flush()
    os.fsync(output.fileno())


def _require_identity(guest, avd):
    lines = guest.adb("emu", "avd", "name").splitlines()
    require(lines and lines[0] == avd, "Private AVD identity changed")


def _app_pids(guest):
    rows = [line.split() for line in guest.shell("ps", "-A", "-o", "PID,NAME").splitlines()]
    require(rows and rows[0] == ["PID", "NAME"], "Unexpected Android process table")
    return [int(row[0]) for row in rows[1:] if len(row) == 2 and
            (row[1] == PACKAGE or row[1].startswith(PACKAGE + ":"))]


def _reverse_hosts(guest):
    rows = [line.split() for line in guest.adb("reverse", "--list").splitlines()]
    return [row[-1] for row in rows if len(row) >= 2 and row[-2] == SOCKET]


def _disconnected(guest, avd):
    _require_identity(guest, avd)
    require(not _reverse_hosts(guest), "Inbox reverse mapping still exists")
    require(not _app_pids(guest), "Inbox package still has a process")


def _map(guest, avd, host):
    _require_identity(guest, avd)
    guest.adb("reverse", "--no-rebind", SOCKET, host)
    require(_reverse_hosts(guest) == [host], "Inbox reverse mapping was not installed")


def _launch(guest, ticket):
    result = guest.shell("am", "start", "-W", "-n", PACKAGE + "/.InboxActivity",
                         "--es", "ticket", ticket)
    require("Status: ok" in result, "Inbox activity did not launch")


def _event(project, number):
    prefix = "evt" if project == PROJECT else "other"
    name = f"{prefix}-{number:03d}"
    return {"project": project, "source": "fixture", "attempt": f"attempt-{number:03d}",
            "event": name, "kind": "completion", "message": name}


def _screen(guest, count, status):
    lines = "\n".join(f"{number}. evt-{number:03d}" for number in range(1, count + 1))
    expected = [status, "Inbox", "Sync", f"Cursor {count}", f"Events {count}"]
    if lines:
        expected.append(lines)
    nodes = guest.screen(*expected, timeout=30)
    require(nodes["Sync"].get("enabled") == "true", "Inbox sync did not finish")
    actual = [text for text in nodes if text and ("evt-" in text or "other-" in text)]
    require(actual == ([lines] if lines else []), "Unexpected inbox entries or order")
    return nodes["Sync"]


def _wait_until(deadline):
    while (remaining := deadline - time.monotonic()) > 0:
        time.sleep(min(30, remaining))


def _offline(guest, bridge, args, output, report):
    guest.adb("reverse", "--remove", SOCKET)
    guest.shell("am", "force-stop", PACKAGE)
    deadline = time.monotonic() + 10
    while _app_pids(guest) and time.monotonic() < deadline:
        time.sleep(0.25)
    _disconnected(guest, args.avd)
    started = time.monotonic()
    report["offlineStartedUtc"] = _utc()
    _progress(output, "offline-start", reverseAbsent=True, appProcessAbsent=True)
    for pair in range(1, OFFLINE_PAIRS + 1):
        _wait_until(started + args.offline_seconds * pair / (OFFLINE_PAIRS + 1))
        _disconnected(guest, args.avd)
        for project, sequence in ((PROJECT, pair + 1), (OTHER_PROJECT, pair)):
            event = _event(project, sequence)
            require(bridge.inbox.append(event) == {"sequence": sequence, "created": True},
                    "An offline event was not appended")
            require(bridge.inbox.append(event) == {"sequence": sequence, "created": False},
                    "A duplicate offline event was appended")
        _progress(output, "offline-pair", allowed=pair, other=pair, duplicateRetries=2 * pair,
                  elapsedSeconds=round(time.monotonic() - started, 3))
    _wait_until(started + args.offline_seconds)
    _disconnected(guest, args.avd)
    elapsed = time.monotonic() - started
    require(elapsed >= args.offline_seconds, "Offline interval ended early")
    report.update(offlineElapsedSeconds=round(elapsed, 3), offlineEndedUtc=_utc(),
                  offlineAllowed=OFFLINE_PAIRS, offlineOther=OFFLINE_PAIRS,
                  sourceDuplicates=2 * OFFLINE_PAIRS, offlineStateSamples=OFFLINE_PAIRS + 2,
                  appProcessAbsentBeforeReconnect=True)
    _progress(output, "offline-end", elapsedSeconds=report["offlineElapsedSeconds"],
              reverseAbsent=True, appProcessAbsent=True)


def _capture(guest, destination, name):
    if destination:
        path = destination / (name + ".png")
        require(not path.exists(), "Capture path already exists")
        guest.capture(path)


def _exercise(guest, bridge, worker, args, output, report):
    bridge.inbox.grant(CLIENT, PROJECT)
    require(bridge.inbox.append(_event(PROJECT, 1)) == {"sequence": 1, "created": True},
            "Initial online event was not appended")
    reads = PageReads(bridge.inbox.page)
    bridge.inbox.page = reads
    host = "tcp:" + str(bridge.http.server_port)
    try:
        _map(guest, args.avd, host)
        _launch(guest, bridge.ticket)
        guest.tap(_screen(guest, 0, "Ready"))
        reads.expect(0)
        _screen(guest, 1, "Up to date")
        require(_app_pids(guest), "No Android process before force-stop")
        _capture(guest, args.captures, "inbox-before-disconnect")
        _progress(output, "online-event-received", cursor=1, events=1)

        _offline(guest, bridge, args, output, report)
        reads.expect(0)
        _map(guest, args.avd, host)
        guest.shell("input", "keyevent", "KEYCODE_WAKEUP")
        guest.shell("wm", "dismiss-keyguard")
        _launch(guest, bridge.ticket)
        sync = _screen(guest, 1, "Ready")
        reads.expect(0)
        report["persistedEventsBeforeSync"] = 1
        _capture(guest, args.captures, "inbox-after-restart")
        _progress(output, "cached-state-restored", cursor=1, events=1)

        guest.tap(sync)
        reads.expect(0, 1, 9, 17)
        sync = _screen(guest, 25, "Up to date")
        report.update(recoveredAfterDisconnect=24, orderedEventIds=25, otherProjectEventsVisible=0)
        _capture(guest, args.captures, "inbox-caught-up")
        _progress(output, "caught-up", cursor=25, events=25)

        guest.tap(sync)
        reads.expect(0, 1, 9, 17, 25)
        sync = _screen(guest, 25, "Up to date")
        report["repeatSyncEvents"] = 25
        _progress(output, "repeat-sync", cursor=25, events=25)

        bridge.inbox.revoke(CLIENT, PROJECT)
        guest.tap(sync)
        reads.expect(0, 1, 9, 17, 25, 25)
        _screen(guest, 0, "Access denied")
        report["eventsAfterRevocation"] = 0
        _capture(guest, args.captures, "inbox-revoked")
        _progress(output, "revoked", cursor=0, events=0)
        require(worker.calls == 0 and not bridge.submissions
                and bridge.store.get(bridge.target["operationId"]) is None, "Inbox triggered a job")
        report.update(jobWorkerCalls=0, httpPageCursors=reads.requests)
    finally:
        _require_identity(guest, args.avd)
        mappings = _reverse_hosts(guest)
        if host in mappings:
            require(mappings == [host], "Inbox mapping ownership changed")
            guest.adb("reverse", "--remove", SOCKET)


def _arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--avd", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--offline-seconds", type=int, choices=(2, 3600), required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--progress", type=Path, help="New JSONL file beside the report by default")
    parser.add_argument("--captures", type=Path, help="Existing private directory on the lab disk")
    args = parser.parse_args()
    args.apk = args.apk.resolve()
    args.report = args.report.resolve()
    args.progress = (args.progress or args.report.with_suffix(".progress.jsonl")).resolve()
    if not args.apk.is_file():
        parser.error("--apk must be an existing APK")
    if (args.report == args.progress or args.report.exists() or args.progress.exists()
            or not args.report.parent.is_dir() or not args.progress.parent.is_dir()):
        parser.error("Choose distinct new report and progress files in existing private directories")
    if args.captures and not args.captures.is_dir():
        parser.error("--captures must be an existing private directory")
    return args


def main():
    args = _arguments()
    report = {"outcome": "incomplete", "apiLevel": 36, "transport": "adb-reverse",
              "requestedOfflineSeconds": args.offline_seconds}
    with args.progress.open("x", encoding="utf-8") as output:
        _progress(output, "started", requestedOfflineSeconds=args.offline_seconds)
        directory = Path(tempfile.mkdtemp(prefix="android-inbox-", dir=args.report.parent))
        try:
            guest = Emulator(args)
            worker = NoJobs()
            installed = False
            try:
                _require_identity(guest, args.avd)
                require("Success" in guest.adb("install", str(args.apk)), "Inbox APK install failed")
                installed = True
                with Bridge(directory, worker, enable_inbox=True) as bridge:
                    _exercise(guest, bridge, worker, args, output, report)
            finally:
                _require_identity(guest, args.avd)
                if installed and f"package:{PACKAGE}" in guest.shell("pm", "list", "packages", PACKAGE).splitlines():
                    guest.shell("am", "force-stop", PACKAGE)
                    require("Success" in guest.adb("uninstall", PACKAGE), "Inbox APK uninstall failed")
                require(not _reverse_hosts(guest) and not _app_pids(guest), "Inbox cleanup was incomplete")
            report["outcome"] = "passed"
            _progress(output, "passed")
        except BaseException as error:
            report["errorType"] = type(error).__name__
            _progress(output, "failed", errorType=report["errorType"])
            print(f"Private diagnostic files retained at {directory}", file=sys.stderr)
            raise
        finally:
            with args.report.open("x", encoding="utf-8") as result:
                result.write(json.dumps(report, indent=2) + "\n")
    shutil.rmtree(directory)
    print(args.report)


if __name__ == "__main__":
    main()
