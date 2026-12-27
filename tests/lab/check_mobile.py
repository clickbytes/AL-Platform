"""Exercise the Android test APK against a real, fixed job in AL-Platform-Lab."""

import argparse
import json
from pathlib import Path
import re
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


def exercise(guest, bridge, worker, report, captures):
    key = bridge.target["operationId"]
    expected = list(bridge.target.values())
    host = "tcp:" + str(bridge.http.server_port)
    try:
        guest.adb("reverse", "--no-rebind", SOCKET, host)
        guest.launch("--es", "ticket", bridge.ticket)
        nodes = guest.screen("Run tests", *expected)
        if captures:
            guest.capture(captures / "before.png")
        guest.tap(nodes["Run tests"])
        try:
            guest.screen("No reply received", "Check status", timeout=10)
            require(worker.started.wait(15), "no verified guest process start")
            require(bridge.store.get(key)["status"] == "running", "expected a live job")
            guest.adb("reverse", "--remove", SOCKET)
            previous = guest.last_cancel()
            guest.shell("am", "force-stop", PACKAGE)
            require(SOCKET not in guest.adb("reverse", "--list"), "client transport still mapped")
            require(not bridge.lookups, "unexpected early status lookup")
            report["disconnectedWhileRunning"] = True
        finally:
            worker.release.set()
        result = bridge.future.result(timeout=40)
        require(result == dict(bridge.target, status="failed", exitCode=23), "wrong job result")
        guest.await_cancel(previous)
        report["stopCleanupObserved"] = True
        guest.adb("reverse", "--no-rebind", SOCKET, host)
        guest.launch()
        summary = guest.screen("Failed", "Check status", *expected)
        require("Job details" not in summary and bridge.lookups == ["failed"], "unexpected resume")
        report.update(result, posts=len(bridge.submissions), childStarts=len(worker.starts),
                      statusLookups=len(bridge.lookups), tappedLocalNotification=False)
        require(guest.notification_count() == 1, "expected one active alert")
        guest.shell("cmd", "statusbar", "expand-notifications")
        shade = guest.screen(NOTICE, packages=("android", "com.android.systemui", PACKAGE))
        require(not any(s in text for text in shade for s in expected), "private fields in shade")
        if captures:
            guest.capture(captures / "shade.png")
        guest.tap(shade[NOTICE])
        guest.screen("Job details", "Failed", "Exit code 23", *expected)
        if captures:
            guest.capture(captures / "details.png")
        require(bridge.lookups == ["failed", "failed"], "tap did not refresh the original job")
        require(guest.notification_count() == 0, "unexpected alert after tap")
        require(worker.starts == [key] and bridge.submissions == [key], "unexpected replay")
        report.update(result, posts=len(bridge.submissions), childStarts=len(worker.starts),
                      statusLookups=len(bridge.lookups), tappedLocalNotification=True)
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
    parser.add_argument("--captures", type=Path, help="Existing private directory on the lab disk")
    args = parser.parse_args()
    guest = Emulator(args)
    directory = Path(tempfile.mkdtemp(prefix="al-mobile-"))
    report = {"outcome": "incomplete", "channel": "adb-reverse", "apiLevel": 36}
    try:
        try:
            require("Success" in guest.adb("install", str(args.apk)), "test APK install failed")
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
    print("Android tap recovered the original Ubuntu failure. One POST, one child, two status reads.")


if __name__ == "__main__":
    main()
