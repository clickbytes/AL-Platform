"""Exercise the Android test APK against a real, fixed job in AL-Platform-Lab."""

import argparse
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree

from check_jobs import require
from mobile_bridge import Bridge
from wsl_job import WslJob, command


PACKAGE = "dev.al.lab"
SOCKET = "tcp:38765"
NOTICE = "A project needs attention"


class Emulator:
    def __init__(self, args):
        require(re.fullmatch(r"emulator-[0-9]+", args.serial), "expected an emulator serial")
        require(re.fullmatch(r"AL_Test_[0-9a-f]{10}", args.avd), "expected a disposable AL_Test AVD")
        require(1024 <= args.port <= 65535 and args.port != 5037, "use a dedicated ADB server")
        self.base = command(args.adb, "-P", str(args.port), "-s", args.serial)
        require(self.adb("emu", "avd", "name").splitlines()[0] == args.avd, "wrong test AVD")
        require(self.shell("getprop", "sys.boot_completed") == "1", "guest not ready")
        require(self.shell("getprop", "ro.build.version.sdk") == "36", "use API 36")
        require("package:" + PACKAGE not in self.shell("pm", "list", "packages", PACKAGE),
                "use a clean guest without an existing copy of the test app")
        require(SOCKET not in self.adb("reverse", "--list"), "test socket already in use")

    def raw(self, *args):
        try:
            result = subprocess.run([*self.base, *args], capture_output=True, timeout=30)
        except subprocess.TimeoutExpired:
            raise RuntimeError("ADB operation timed out") from None
        require(result.returncode == 0, "ADB operation failed")
        return result.stdout

    def adb(self, *args):
        return self.raw(*args).decode("utf8").strip()

    def shell(self, *args):
        return self.adb("shell", *args)

    def launch(self, *extras):
        result = self.shell("am", "start", "-W", "-n", PACKAGE + "/.MainActivity", *extras)
        require("Status: ok" in result, "test app did not launch")

    def screen(self, *texts, packages=(PACKAGE,), timeout=16):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            xml = self.adb("exec-out", "uiautomator", "dump", "/dev/tty")
            start = xml.find("<hierarchy")
            if start >= 0 and "</hierarchy>" in xml:
                root = ElementTree.fromstring(xml[start:xml.index("</hierarchy>") + 12])
                nodes = {n.get("text"): n for n in root.iter("node") if n.get("package") in packages}
                if all(t in nodes for t in texts):
                    return nodes
            time.sleep(0.25)
        raise RuntimeError(f"Android UI did not reach expected screen ({texts[0]})")

    def tap(self, node):
        left, top, right, bottom = map(int, re.findall(r"\d+", node.get("bounds")))
        self.shell("input", "tap", str((left + right) // 2), str((top + bottom) // 2))

    def capture(self, path):
        data = self.raw("exec-out", "screencap", "-p")
        require(data.startswith(b"\x89PNG\r\n\x1a\n"), "invalid emulator screenshot")
        path.write_bytes(data)

    def last_cancel(self):
        # A force-stop may cancel a newly posted alert if the app reopens
        # before Android's notification service processes the stop.
        events = self.shell("logcat", "-d", "-b", "events", "-v", "epoch",
                            "-s", "notification_cancel_all:I")
        for line in reversed(events.splitlines()):
            if "," + PACKAGE + "," in line:
                return line.split()[0]
        return None

    def await_cancel(self, previous):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            current = self.last_cancel()
            if current and current != previous:
                return
            time.sleep(0.5)
        raise RuntimeError("force-stop notification cleanup not observed")

    def notification_count(self):
        keys = self.shell("cmd", "notification", "list").splitlines()
        return sum("|" + PACKAGE + "|" in key for key in keys)

    def enqueue_events(self):
        events = self.shell("logcat", "-d", "-b", "events", "-v", "epoch",
                            "-s", "notification_enqueue:I")
        return [line for line in events.splitlines() if "," + PACKAGE + "," in line]

    def await_alert(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            count = self.notification_count()
            require(count <= 1, "duplicate alerts")
            if count:
                return
            time.sleep(0.25)
        raise RuntimeError("no active notification")

    def verify_home(self):
        home = self.shell("cmd", "package", "resolve-activity", "--brief", "-a",
                          "android.intent.action.MAIN", "-c", "android.intent.category.HOME")
        launcher = home.splitlines()[-1].split("/")[0]
        require(launcher and launcher != PACKAGE, "unknown home activity")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            activities = self.shell("dumpsys", "activity", "activities")
            if any("topResumedActivity=" in line and launcher + "/" in line
                   for line in activities.splitlines()):
                return
            time.sleep(0.25)
        raise RuntimeError("launcher not in foreground")


def send_to_background(guest, bridge, nodes):
    guest.tap(nodes["Notify when done"])
    require(bridge.watching.wait(5), "no completion request")
    guest.shell("input", "keyevent", "KEYCODE_HOME")
    guest.verify_home()
    require(not bridge.lookups, "watch completed before child release")


def disconnect(guest):
    guest.adb("reverse", "--remove", SOCKET)
    previous = guest.last_cancel()
    guest.shell("am", "force-stop", PACKAGE)
    require(SOCKET not in guest.adb("reverse", "--list"), "client transport still mapped")
    return previous


def open_alert(guest, expected, captures, revoked):
    guest.shell("cmd", "statusbar", "expand-notifications")
    try:
        shade = guest.screen(NOTICE, packages=("android", "com.android.systemui", PACKAGE))
        require(not any(s in text for text in shade for s in expected), "private fields in shade")
        if captures:
            guest.capture(captures / "shade.png")
        guest.tap(shade[NOTICE])
        if revoked:
            page = guest.screen("Access denied")
            require(not set(expected + ["Failed", "Exit code 23", "Run tests", "Check status"]) &
                    page.keys(), "stale job visible after denied lookup")
            if captures:
                guest.capture(captures / "denied.png")
            return page
        details = guest.screen("Job details", "Failed", "Exit code 23", *expected)
        if captures:
            guest.capture(captures / "details.png")
        require(guest.notification_count() == 0, "unexpected alert after tap")
        return details
    finally:
        guest.shell("cmd", "statusbar", "collapse")


def exercise(guest, bridge, worker, report, captures):
    key = bridge.target["operationId"]
    expected = list(bridge.target.values())
    host = "tcp:" + str(bridge.http.server_port)
    scenario = report["scenario"]
    baseline = guest.enqueue_events()
    try:
        guest.adb("reverse", "--no-rebind", SOCKET, host)
        guest.launch("--es", "ticket", bridge.ticket)
        nodes = guest.screen("Run tests", *expected)
        if captures:
            guest.capture(captures / "before.png")
        guest.tap(nodes["Run tests"])
        try:
            nodes = guest.screen("No reply received", "Check status", "Notify when done", timeout=10)
            require(worker.started.wait(15), "no verified guest process start")
            require(bridge.store.get(key)["status"] == "running", "expected a live job")
            if scenario in ("background", "revoked"):
                send_to_background(guest, bridge, nodes)
                report["homeWhileRunning"] = True
            else:
                previous = disconnect(guest)
                report["disconnectedWhileRunning"] = True
            require(not bridge.lookups, "unexpected early status lookup")
        finally:
            worker.release.set()
        result = bridge.future.result(timeout=40)
        require(result == dict(bridge.target, status="failed", exitCode=23), "wrong job result")
        if scenario in ("background", "revoked"):
            guest.await_alert()
            guest.verify_home()
            report["alertWhileHome"] = True
        else:
            guest.await_cancel(previous)
            report["stopCleanupObserved"] = True
            guest.adb("reverse", "--no-rebind", SOCKET, host)
            guest.launch()
            summary = guest.screen("Failed", "Check status", "Exit code 23", *expected)
            require("Job details" not in summary, "unexpected resume")
        require(bridge.lookups == ["failed"], "expected the original failure")
        report.update(result, posts=len(bridge.submissions), childStarts=len(worker.starts),
                      statusLookups=len(bridge.lookups), tappedLocalNotification=False)
        if scenario == "muted":
            require("Notifications off" in summary, "missing muted state")
            require(guest.notification_count() == 0, "unexpected notification without permission")
            if captures:
                guest.capture(captures / "muted.png")
            report["mutedResultRecovered"] = True
        else:
            guest.await_alert()
            revoked = scenario == "revoked"
            if revoked:
                require(not bridge.denied.is_set(), "unexpected prior denial")
                bridge.ticket = secrets.token_hex(16)
            details = open_alert(guest, expected, captures, revoked)
            if revoked:
                require(bridge.denied.is_set() and bridge.store.get(key) == result,
                        "denied lookup changed the original operation")
                report["deniedAfterTap"] = True
            else:
                require(bridge.lookups == ["failed", "failed"], "tap did not refresh the original job")
            report["tappedLocalNotification"] = True
        if scenario in ("background", "muted"):
            page = summary if scenario == "muted" else details
            guest.tap(page["Check status"])
            guest.screen("Failed", "Exit code 23", *expected)
            require(guest.notification_count() == 0, "refresh repeated an alert")
            report["noActiveAlertAfterRefresh"] = True
        posts = [event for event in guest.enqueue_events() if event not in baseline]
        require(len(posts) == (0 if scenario == "muted" else 1), "unexpected alert enqueue count")
        report["notificationEnqueues"] = len(posts)
        reads = {"background": 3, "muted": 2, "reconnect": 2, "revoked": 1}[scenario]
        require(bridge.lookups == ["failed"] * reads, "unexpected result reads")
        require(worker.starts == [key] and bridge.submissions == [key], "unexpected replay")
        report["statusLookups"] = reads
    finally:
        if any(row.split()[-2:] == [SOCKET, host] for row in guest.adb("reverse", "--list").splitlines()):
            guest.adb("reverse", "--remove", SOCKET)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--avd", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--scenario", choices=("reconnect", "background", "muted", "revoked"),
                        default="reconnect")
    parser.add_argument("--captures", type=Path, help="Existing private directory on the lab disk")
    args = parser.parse_args()
    guest = Emulator(args)
    directory = Path(tempfile.mkdtemp(prefix="al-mobile-"))
    report = {"outcome": "incomplete", "channel": "adb-reverse", "apiLevel": 36,
              "scenario": args.scenario}
    try:
        try:
            require("Success" in guest.adb("install", str(args.apk)), "test APK install failed")
            if args.scenario != "muted":
                guest.shell("pm", "grant", PACKAGE, "android.permission.POST_NOTIFICATIONS")
            worker = WslJob()
            with Bridge(directory, worker) as bridge:
                exercise(guest, bridge, worker, report, args.captures)
        finally:
            if "package:" + PACKAGE in guest.shell("pm", "list", "packages", PACKAGE).splitlines():
                require("Success" in guest.adb("uninstall", PACKAGE), "lab package cleanup failed")
        report["outcome"] = "passed"
    except BaseException:
        print(f"Private diagnostic folder retained at {directory}", file=sys.stderr)
        raise
    finally:
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    shutil.rmtree(directory)
    print(f"{args.scenario} verified. One matching POST and one child.")


if __name__ == "__main__":
    main()
