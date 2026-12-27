"""Confirm an edited Polish lab request on a disposable Android emulator."""

import argparse
import json
from pathlib import Path
import platform
import secrets
import shlex
import shutil
import subprocess
import tempfile
import threading
import time

from check_android_inbox import NoJobs, _map, _require_identity, _reverse_hosts
from check_jobs import fixture_origin, job_command, make_checkout, require, retry_readonly
from check_mobile import Emulator, PACKAGE, SOCKET
from checkout_gate import verify_checkout
from mobile_bridge import Bridge, Handler
from voice.fixtures import targets


class VoiceWorker:
    def __init__(self, directory):
        self.target = targets()[1]
        self.path, sha = make_checkout(directory, "voice")
        self.target.update(path=str(self.path), repo=fixture_origin("voice"), sha=sha)
        self.starts = []

    def __call__(self, binding, started):
        require(platform.system() == "Windows", "The selected test host is Windows")
        for field in ("project", "machine", "sha"):
            require(binding[field] == self.target[field], "Misdirected voice action")
        root = verify_checkout(self.target, "windows-lab", self.path)
        operation = binding["operationId"]
        started()
        self.starts.append(operation)
        result = subprocess.run(job_command(operation, binding["sha"], 23, 100), cwd=root,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        observations = [json.loads(line) for line in result.stdout.splitlines()]
        expected = dict(runId=operation, sha=binding["sha"])
        require(result.returncode == 23 and observations == [
            dict(expected, phase="started"), dict(expected, phase="finished", exitCode=23)
        ], "Child result did not match the confirmed operation")
        return result.returncode


class DropConfirmReply(Handler):
    def reply(self, status, body=None):
        lab = self.server.bridge
        if self.path == "/voice/confirm" and status == 200 and not lab.dropped.is_set():
            lab.dropped.set()
            self.close_connection = True
            return
        return super().reply(status, body)


def launch(guest, ticket, text):
    # The shell on the guest receives a single safely quoted argument, including spaces.
    guest.shell("am", "force-stop", PACKAGE)
    result = guest.shell("am", "start", "-W", "-n", PACKAGE + "/.VoiceActivity",
                         "--es", "ticket", ticket, "--es", "transcript", shlex.quote(text))
    require("Status: ok" in result, "Voice activity did not launch")
    return guest.screen("Podgląd", text)


def tap(guest, label):
    node = guest.screen(label)[label]
    require(node.get("enabled") == "true", "Expected an enabled " + label)
    guest.tap(node)


def exercise(guest, bridge, worker, captures):
    bridge.voice.target_catalog = lambda: [targets()[0], worker.target.copy()]
    bridge.dropped = threading.Event()
    bridge.http.RequestHandlerClass = DropConfirmReply
    valid = "Uruchom testy projektu Build Tools na windows-lab."
    for phrase, result in [
        ("Uruchom testy projektu API na ubuntu-lab.", "Brak jednoznacznego celu"),
        ("Uruchom testy projektu Brak na ubuntu-lab.", "Polecenie nierozpoznane"),
    ]:
        launch(guest, bridge.ticket, phrase)
        tap(guest, "Podgląd")
        guest.screen(result)
    launch(guest, bridge.ticket, valid)
    tap(guest, "Podgląd")
    nodes = guest.screen("Podgląd gotowy", "Anuluj")
    require(any(worker.target["sha"] in text for text in nodes if text), "Missing exact revision")
    if captures:
        guest.capture(captures / "voice-preview.png")
    guest.tap(guest.screen(valid)[valid])
    guest.shell("input", "keyevent", "KEYCODE_MOVE_END")
    guest.shell("input", "text", "x")
    guest.shell("input", "keyevent", "KEYCODE_BACK")
    changed = guest.screen("Wpisz polecenie", "Zatwierdź")
    require(changed["Zatwierdź"].get("enabled") == "false", "Editing retained an old approval")
    launch(guest, bridge.ticket, valid)
    tap(guest, "Podgląd")
    guest.screen("Podgląd gotowy")
    tap(guest, "Anuluj")
    guest.screen("Podgląd anulowany")
    require(not worker.starts, "An unapproved action ran")
    launch(guest, bridge.ticket, valid)
    tap(guest, "Podgląd")
    guest.screen("Podgląd gotowy")
    tap(guest, "Zatwierdź")
    guest.screen("Brak potwierdzenia. Ponów zatwierdzenie.")
    require(bridge.dropped.is_set(), "The reply-loss injection did not occur")
    guest.shell("am", "force-stop", PACKAGE)
    restarted = guest.shell("am", "start", "-W", "-n", PACKAGE + "/.VoiceActivity",
                            "--es", "ticket", bridge.ticket)
    require("Status: ok" in restarted, "Pending confirmation did not reopen")
    guest.screen("Brak potwierdzenia. Ponów zatwierdzenie.")
    tap(guest, "Zatwierdź")
    guest.screen("Operacja przyjęta")
    require(len(worker.starts) == 1, "Duplicate or missing child")
    operation = worker.starts[0]
    nodes = guest.screen("Operacja przyjęta")
    require(any("Operacja: " + operation in text for text in nodes if text),
            "The acknowledged operation differed from the dispatched child")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        record = bridge.store.get(operation)
        if record["status"] == "failed":
            break
        time.sleep(0.1)
    require(record["exitCode"] == 23 and record["sha"] == worker.target["sha"],
            "Unexpected final operation")
    if captures:
        guest.capture(captures / "voice-accepted.png")
    launch(guest, bridge.ticket, valid)
    tap(guest, "Podgląd")
    guest.screen("Podgląd gotowy")
    bridge.ticket = secrets.token_hex(16)
    tap(guest, "Zatwierdź")
    guest.screen("Brak dostępu")
    require(len(worker.starts) == 1, "Revoked action started work")
    return dict(transcriptSource="editable text fixture", cases=["ambiguous", "unknown", "edit", "cancel",
                "lost response and force-stop", "revoked"], actualChildStarts=1, exitCode=23,
                duplicateStarts=0, target="windows-lab", revision=worker.target["sha"])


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
        parser.error("Select an APK and a new private report path")
    if args.captures and not args.captures.is_dir():
        parser.error("Select an existing private screenshot directory")
    guest = Emulator(args)
    root = Path(tempfile.mkdtemp(prefix="android-voice-", dir=args.report.parent))
    installed = False
    mapped = False
    try:
        try:
            require("Success" in guest.adb("install", str(args.apk.resolve())), "APK install failed")
            installed = True
            worker = VoiceWorker(root)
            default_worker = NoJobs()
            with Bridge(root, default_worker, enable_voice=True, voice_worker=worker) as bridge:
                _map(guest, args.avd, "tcp:" + str(bridge.http.server_port))
                mapped = True
                report = exercise(guest, bridge, worker, args.captures)
                require(default_worker.calls == 0, "Default bridge worker was called")
        finally:
            _require_identity(guest, args.avd)
            if mapped:
                guest.adb("reverse", "--remove", SOCKET)
                require(not _reverse_hosts(guest), "Reverse mapping still present")
            if installed:
                require("Success" in guest.adb("uninstall", PACKAGE), "APK uninstall failed")
        with args.report.open("x", encoding="utf-8") as file:
            file.write(json.dumps(report, indent=2) + "\n")
    except BaseException:
        print("Private diagnostic directory retained at", root)
        raise
    require(root.parent == args.report.parent and root.name.startswith("android-voice-"), "Unexpected path")
    shutil.rmtree(root, onexc=retry_readonly)
    print(args.report)


if __name__ == "__main__":
    main()
