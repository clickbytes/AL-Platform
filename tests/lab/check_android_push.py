"""Deliver a real job result through a private ntfy server and open it on Android."""

import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import secrets
import shlex
import shutil
import tempfile
from threading import Event
import time
from xml.etree import ElementTree

from check_android_inbox import _launch as launch_standalone_inbox, _map, _require_identity, _reverse_hosts
from check_jobs import require
from check_mobile import Emulator, PACKAGE, SOCKET
from mobile_bridge import Bridge
from ntfy.isolated import Server
from ntfy.outbox import Outbox
from wsl_job import WslJob


PUSH = "io.heckel.ntfy"
PUSH_SOCKET = "tcp:38766"
APK_DIGEST = "86c3d896608696f7d5d563e36a3d3570bc2972a2a5fbb389092442e53702d275"
TITLE = "Project update"
MESSAGE = "A project needs attention"
POST_PERMISSION = "android.permission.POST_NOTIFICATIONS"
MUTED_SECONDS = 20


def install(guest, apk, package):
    require("package:" + package not in guest.shell("pm", "list", "packages", package).splitlines(),
            "Use a clean dedicated guest")
    require("Success" in guest.adb("install", str(apk.resolve())), "Test package installation failed")


def publish(server, operation, message):
    return json.loads(server.request("/" + server.topic, data=message.encode("utf-8"), headers={
        "Authorization": "Bearer " + server.token, "Title": TITLE, "Click": "al-lab://jobs/" + operation,
    }))


def matching_notification(guest, message):
    for key in guest.shell("cmd", "notification", "list").splitlines():
        if "|" + PUSH + "|" not in key:
            continue
        entry = guest.shell("cmd", "notification", "get", shlex.quote(key))
        if TITLE in entry and message in entry:
            return True
    return False


def permission_granted(guest):
    require(guest.shell("am", "get-current-user") == "0", "Expected the disposable guest's primary user")
    package = guest.shell("dumpsys", "package", PUSH)
    states = re.findall(r"^\s*android\.permission\.POST_NOTIFICATIONS:\s+granted=(true|false)(?:,|\s|$)",
                        package, flags=re.MULTILINE)
    require(len(states) == 1, "Could not uniquely verify the ntfy runtime notification permission")
    return states[0] == "true"


def muted_keys(guest):
    active = set()
    for key in guest.shell("cmd", "notification", "list").splitlines():
        parts = key.split("|")
        require(len(parts) >= 5 and re.fullmatch(r"-?\d+", parts[0]), "Unexpected NotificationManager key listing")
        if parts[1] == PUSH:
            record = guest.shell("cmd", "notification", "get", shlex.quote(key))
            require(PUSH in record, "Could not inspect an active ntfy notification key")
            require(not (TITLE in record and MESSAGE in record), "Muted job alert appeared in NotificationManager")
            active.add(key)
    return active


def check_job_feed(guest, bridge, operation, captures):
    message = f"1. Job {operation} failed (exit code 23)"
    for visit in range(2):
        if visit:
            guest.shell("am", "force-stop", PACKAGE)
            guest.launch()
        guest.tap(guest.screen("Project inbox")["Project inbox"])
        guest.tap(guest.screen("Inbox", "Sync")["Sync"])
        inbox = guest.screen("Up to date", "Events 1", "Cursor 1", message)
        require(not any("Earlier lab result" in text for text in inbox if text),
                "The job view reused a prior standalone inbox")
    if captures:
        guest.capture(captures / "muted-project-inbox.png")
    bridge.inbox.revoke("phone", "demo")
    guest.tap(inbox["Sync"])
    denied = guest.screen("Access denied", "Events 0", "Cursor 0")
    require(not any(operation in text for text in denied if text), "Revoked inbox exposed the operation")
    # Revoking only the feed leaves the independent job grant valid.
    before_back = list(bridge.lookups)
    guest.shell("input", "keyevent", "KEYCODE_BACK")
    page = guest.screen("Project inbox", "Failed", "Exit code 23", *bridge.target.values())
    require(bridge.lookups == before_back + ["failed"], "Back did not reauthorize the saved job")
    guest.tap(page["Project inbox"])
    inbox = guest.screen("Sync")
    item = dict(project="demo", source="fixture", attempt="renewal", kind="completion")
    bridge.inbox.append(dict(item, event="before", message="While access was revoked"))
    bridge.inbox.grant("phone", "demo")
    bridge.inbox.append(dict(item, event="after", message="After access was renewed"))
    guest.tap(inbox["Sync"])
    renewed = guest.screen("Up to date", "Events 1", "Cursor 3", "3. After access was renewed")
    require(not any(operation in text or "While access was revoked" in text for text in renewed if text),
            "The new grant exposed history from before enrollment")


def check_inbox_return(guest, args, bridge):
    # While the job host is unreachable, Back and its retry screen must hide the old result.
    _require_identity(guest, args.avd)
    guest.adb("reverse", "--remove", SOCKET)
    try:
        guest.shell("input", "keyevent", "KEYCODE_BACK")
        unavailable = guest.screen("The saved attempt could not be verified.", "Check status")
        require_job_hidden(unavailable, bridge)
    finally:
        _map(guest, args.avd, "tcp:" + str(bridge.http.server_port))
    guest.tap(unavailable["Check status"])
    page = guest.screen("Project inbox", "Failed", "Exit code 23", *bridge.target.values())
    guest.tap(page["Project inbox"])
    inbox = guest.screen("Sync")
    bridge.ticket = secrets.token_hex(16)
    guest.tap(inbox["Sync"])
    guest.screen("Access denied", "Events 0", "Cursor 0")
    bridge.denied.clear()
    guest.shell("input", "keyevent", "KEYCODE_BACK")


def require_job_hidden(screen, bridge):
    private = [*bridge.target.values(), "Exit code 23", "Failed"]
    require(not any(value in text for text in screen if text for value in private),
            "An unverified job screen exposed the saved result")


def seed_standalone_inbox(guest, args, directory):
    previous = directory / "previous-project"
    previous.mkdir()
    with Bridge(previous, None, enable_inbox=True) as bridge:
        bridge.inbox.grant("phone", "demo")
        bridge.inbox.append(dict(project="demo", source="fixture", attempt="older",
                                 event="completed", kind="passed", message="Earlier lab result"))
        _map(guest, args.avd, "tcp:" + str(bridge.http.server_port))
        try:
            launch_standalone_inbox(guest, bridge.ticket)
            guest.tap(guest.screen("Sync")["Sync"])
            guest.screen("Up to date", "Events 1", "1. Earlier lab result")
            guest.shell("am", "force-stop", PACKAGE)
        finally:
            _require_identity(guest, args.avd)
            guest.adb("reverse", "--remove", SOCKET)


def check_muted_result(guest, args, bridge, worker, server, event, baseline, original):
    operation = bridge.target["operationId"]
    cache = server.request("/" + server.topic + "/json?poll=1")
    messages = [json.loads(line) for line in cache.splitlines() if line.strip()]
    matching = [m for m in messages if m.get("sequence_id") == event["sequence"]]
    require(len(matching) == 1 and matching[0].get("id") == event["remoteId"]
            and matching[0].get("click") == "al-lab://jobs/" + operation,
            "The muted alert is missing from the provider cache or appears more than once")
    start = time.monotonic()
    samples = 0
    while True:
        require(muted_keys(guest) <= baseline, "An unexpected ntfy notification key appeared while muted")
        samples += 1
        elapsed = time.monotonic() - start
        if elapsed >= MUTED_SECONDS:
            break
        time.sleep(min(.35, MUTED_SECONDS - elapsed))
    require(samples >= 2 and not permission_granted(guest), "The bounded muted observation was not verified")

    # Cold-launch the saved project as its user would from Home, without a notification or a job link.
    guest.shell("am", "force-stop", PACKAGE)
    guest.launch()
    values = list(bridge.target.values())
    page = guest.screen("Test run", "Failed", "Exit code 23", "Check status", *values, timeout=20)
    require(bridge.lookups == original + ["failed"], "Manual opening did not refresh the original job")
    if args.captures:
        guest.capture(args.captures / "muted-manual-result.png")
    expected_lookups = original + ["failed"]
    if args.job_feed:
        check_job_feed(guest, bridge, operation, args.captures)
        check_inbox_return(guest, args, bridge)
        expected_lookups += ["failed"] * 3  # Cold reopen, authorized Back, then retry after offline Back.
    else:
        bridge.ticket = secrets.token_hex(16)
        guest.tap(page["Check status"])
    denied = guest.screen("AL Lab", "Access denied", timeout=20)
    require_job_hidden(denied, bridge)
    require(bridge.denied.is_set() and worker.starts == [operation] and bridge.submissions == [operation]
            and bridge.lookups == expected_lookups, "Access or job cardinality changed during manual recovery")
    return dict(publisher="self-hosted ntfy 2.39.0", subscriber="ntfy Android 1.26.0 fdroid",
                apiLevel=36, delivery="muted ntfy package", notificationNetwork=args.push_network,
                jobNetwork="private ADB reverse", childExit=23, childStarts=1,
                source="Ubuntu HAPI child", notificationPermission="denied", providerCacheRecords=1,
                repeatedPublicationSameReceipt=True, matchingActiveNotifications=0, newNtfyKeysObserved=0,
                baselineActiveNtfyKeys=len(baseline), observationSeconds=round(elapsed, 2),
                notificationManagerSamples=samples, manualOpen="verified original job",
                revokedJobRead="denied on Inbox Back" if args.job_feed else "denied on manual refresh",
                projectInbox="one operation after cold reopen; cleared after revocation" if args.job_feed else None,
                inboxBack="authorized, offline and revoked" if args.job_feed else None,
                renewedProjectGrant="only the new post-grant event" if args.job_feed else None,
                wrongLinkLookupCount=0, sha=bridge.target["sha"])


def await_message(guest, message, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if matching_notification(guest, message):
            return True
        time.sleep(0.35)
    return False


SHADE_LISTS = {"notification_stack_scroller", "notification_stack_scroll_layout",
               "notification_stack_scroll", "notification_scroll_view"}
SHADE_ROWS = {"expandableNotificationRow", "expandable_notification_row"}


def visible_nodes(guest):
    dump = guest.adb("exec-out", "uiautomator", "dump", "/dev/tty")
    start = dump.find("<hierarchy")
    end = dump.find("</hierarchy>", start)
    if start < 0 or end < 0:
        return []
    root = ElementTree.fromstring(dump[start:end + len("</hierarchy>")])
    return list(root.iter("node"))


def node_bounds(node):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
    if match:
        left, top, right, bottom = map(int, match.groups())
        if right > left and bottom > top:
            return left, top, right, bottom
    return None


def row_controls(visible, message):
    """Return unique visible tap candidates and the SystemUI notification viewport."""
    panels = [node for node in visible if node.get("package") == "com.android.systemui"
              and node.get("resource-id", "").split("/")[-1] in SHADE_LISTS and node_bounds(node)]
    require(len(panels) <= 1, "Ambiguous notification list in shade")
    if not panels:
        return None, None, None
    panel = panels[0]
    viewport = node_bounds(panel)
    rows = [node for node in panel.iter("node") if node.get("resource-id", "").split("/")[-1] in SHADE_ROWS]
    # Some layouts flatten a notification to an android:id/status_bar_latest_event_content subtree.
    if not rows:
        rows = [node for node in panel.iter("node")
                if node.get("resource-id", "").endswith("/status_bar_latest_event_content")]
    targets, controls = set(), set()
    for row in rows:
        children = list(row.iter("node"))
        labels = {child.get(field, "").casefold() for child in children for field in ("text", "content-desc")}
        if not ({"ntfy", TITLE.casefold()} & labels):
            continue
        for child in children:
            bounds = node_bounds(child)
            if not bounds:
                continue
            x, y = (bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2
            if not (viewport[0] <= x < viewport[2] and viewport[1] <= y < viewport[3]):
                continue
            if message in (child.get("text"), child.get("content-desc")):
                targets.add(child)
            if ("ntfy" in labels and child.get("resource-id", "").endswith("/expand_button")
                    and "expand" in child.get("content-desc", "").casefold() and child.get("clickable") == "true"):
                controls.add(child)
    require(len(targets) <= 1, "Ambiguous lab notification in shade")
    return next(iter(targets), None), next(iter(controls)) if len(controls) == 1 else None, viewport


def tap_notification(guest, message, hidden, captures):
    guest.shell("input", "keyevent", "KEYCODE_WAKEUP")
    guest.shell("wm", "dismiss-keyguard")
    guest.shell("cmd", "statusbar", "expand-notifications")
    try:
        deadline = time.monotonic() + 30
        swipes = 0
        expanded = set()
        while time.monotonic() < deadline:
            visible = visible_nodes(guest)
            require(not any(secret in node.get(field, "") for node in visible for field in ("text", "content-desc")
                            for secret in hidden), "Project details in notification shade")
            target, control, bounds = row_controls(visible, message)
            if target is not None:
                guest.tap(target)
                return
            if control is not None and control.get("bounds") not in expanded:
                expanded.add(control.get("bounds"))
                guest.tap(control)
                continue
            if bounds and bounds[3] - bounds[1] >= 80 and swipes < 6:
                left, top, right, bottom = bounds
                x = str((left + right) // 2)
                margin = (bottom - top) // 5
                guest.shell("input", "swipe", x, str(bottom - margin), x, str(top + margin), "450")
                swipes += 1
            time.sleep(0.35)
        if captures:
            guest.capture(captures / "shade-diagnostic.png")
            resource_ids = sorted({node.get("resource-id") for node in visible if node.get("resource-id")})
            (captures / "shade-resources.json").write_text(json.dumps(resource_ids), encoding="utf-8")
        raise RuntimeError(f"Exact lab alert missing from shade after {swipes} notification-list scrolls")
    finally:
        guest.shell("cmd", "statusbar", "collapse")


def open_link(guest, reference):
    output = guest.shell("am", "start", "-W", "-a", "android.intent.action.VIEW",
                        "-d", "al-lab://jobs/" + reference, "-p", PACKAGE)
    require("Status: ok" in output, "Android could not route the opaque link")


@contextmanager
def idle_window(guest, args):
    if not args.idle_seconds:
        yield 0.0, None
        return
    require(guest.shell("cmd", "deviceidle", "get", "deep") == "ACTIVE", "Expected an active fresh guest")
    try:
        guest.shell("dumpsys", "battery", "unplug")
        guest.shell("input", "keyevent", "KEYCODE_SLEEP")
        guest.shell("dumpsys", "deviceidle", "force-idle")
        require(guest.shell("cmd", "deviceidle", "get", "deep") == "IDLE", "Guest did not reach deep idle")
        start = time.monotonic()
        observations = []
        def sample():
            state = guest.shell("cmd", "deviceidle", "get", "deep")
            elapsed = time.monotonic() - start
            observations.append(dict(seconds=round(elapsed, 2), state=state))
            args.report.with_suffix(".idle.json").write_text(json.dumps(observations), encoding="utf-8")
            require(state in ("IDLE", "IDLE_MAINTENANCE"), "Guest left the deep-idle cycle: " + state)
            return elapsed, state

        while True:
            elapsed, state = sample()
            if elapsed >= args.idle_seconds:
                break
            time.sleep(min(60, args.idle_seconds - elapsed))
        if args.step_maintenance:
            guest.shell("cmd", "deviceidle", "step", "deep")
            elapsed, state = sample()
            require(state == "IDLE_MAINTENANCE", "Guest did not enter the requested maintenance window")
        yield elapsed, state
    finally:
        _require_identity(guest, args.avd)
        guest.shell("dumpsys", "deviceidle", "unforce")
        guest.shell("dumpsys", "battery", "reset")
        guest.shell("input", "keyevent", "KEYCODE_WAKEUP")
        guest.shell("wm", "dismiss-keyguard")
        guest.shell("input", "keyevent", "KEYCODE_HOME")
        guest.verify_home()


def exercise(guest, args, bridge, worker, server, admit):
    operation = bridge.target["operationId"]
    host = "tcp:" + str(bridge.http.server_port)
    require(PUSH_SOCKET not in guest.adb("reverse", "--list"), "Notification port already mapped")
    mapped = False
    push_mapped = False
    try:
        _map(guest, args.avd, host)
        mapped = True
        if args.push_network == "adb":
            guest.adb("reverse", "--no-rebind", PUSH_SOCKET, "tcp:" + str(server.port))
            push_mapped = True
            destination = "127.0.0.1:38766"
        else:
            destination = f"10.0.2.2:{server.port}"
        guest.shell("pm", "grant", PUSH, POST_PERMISSION)
        launch = guest.shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d",
                             "ntfy://" + destination + "/" + server.topic + "?secure=false", PUSH)
        require("Status: ok" in launch, "ntfy subscription did not open")
        guest.screen(destination + "/" + server.topic, packages=(PUSH,), timeout=30)
        if args.muted:
            require(permission_granted(guest), "ntfy notification permission was not initially granted")
            guest.shell("pm", "revoke", "--user", "0", PUSH, POST_PERMISSION)
            require(not permission_granted(guest), "ntfy notification permission remained granted")
        if args.job_feed:
            guest.launch("--es", "ticket", bridge.ticket)
            guest.screen("Run tests")
            guest.shell("am", "force-stop", PACKAGE)
        guest.launch("--es", "ticket", bridge.ticket, "--ez", "projectInbox", str(args.job_feed).lower())
        guest.tap(guest.screen("Run tests")["Run tests"])
        guest.screen("No reply received")
        original = list(bridge.lookups)
        open_link(guest, secrets.token_hex(16))
        guest.screen("Job unavailable")
        require(bridge.lookups == original, "Wrong job reference made a lookup")
        guest.shell("input", "keyevent", "KEYCODE_HOME")
        guest.verify_home()
        baseline = muted_keys(guest) if args.muted else None
        with idle_window(guest, args) as (idle_seconds, admission_state):
            admit.set()
            require(worker.started.wait(25), "No observed job start")
            result = bridge.future.result(timeout=45)
            require(result == dict(bridge.target, status="failed", exitCode=23), "Wrong Ubuntu job result")
            before = time.monotonic()
            outbox = Outbox(bridge.store.path_to_db.with_name("push-outbox.sqlite"))
            event = outbox.deliver(server, "job-exit", operation)
            retry = outbox.deliver(server, "job-exit", operation)
            require(event["status"] == "sent" and event == retry, "Publication retry changed the receipt")
            if args.muted:
                return check_muted_result(guest, args, bridge, worker, server, event, baseline, original)
            observed = await_message(guest, MESSAGE, 35)
            observation_state = None
            if args.idle_seconds:
                observation_state = guest.shell("cmd", "deviceidle", "get", "deep")
                require(observation_state in ("IDLE", "IDLE_MAINTENANCE"),
                        "Could not attribute notification observation to deep idle: " + observation_state)
            observed_ms = round((time.monotonic() - before) * 1000) if observed else None
        if not observed:
            require(args.idle_seconds and await_message(guest, MESSAGE, 40), "Notification did not recover")
        latency = round((time.monotonic() - before) * 1000)
        if args.idle_seconds:
            # Host polling includes publication and observation overhead; detectionMs is an upper bound.
            observation = dict(idleSecondsBeforeJob=round(idle_seconds, 2), stateAtJobAdmission=admission_state,
                               sampledBeforeWake=observation_state, observedBeforeWake=observed,
                               detectionMs=observed_ms if observed else latency, childExit=result["exitCode"])
            args.report.with_suffix(".delivery.json").write_text(json.dumps(observation), encoding="utf-8")
        hidden = list(bridge.target.values()) + ["Exit code 23"]
        tap_notification(guest, MESSAGE, hidden, args.captures)
        guest.screen("Job details", "Failed", "Exit code 23", "Project", "Machine", "Git revision",
                     "Operation ID", *bridge.target.values(), timeout=20)
        if args.captures:
            guest.capture(args.captures / "push-job-details.png")
        require(bridge.lookups == original + ["failed"], "Tap did not refresh the original job")
        guest.shell("input", "keyevent", "KEYCODE_HOME")
        guest.verify_home()
        second = "A project update is available"
        second_event = publish(server, operation, second)
        require(second_event["id"] != event["remoteId"], "Expected an independent second alert")
        require(await_message(guest, second, 35), "No second ntfy notification")
        bridge.ticket = secrets.token_hex(16)
        tap_notification(guest, second, hidden, args.captures)
        denied = guest.screen("Access denied", timeout=20)
        require(not any(value in denied for value in hidden), "Revoked job details visible")
        require(bridge.denied.is_set() and worker.starts == [operation] and bridge.submissions == [operation],
                "Revocation or job cardinality check failed")
        return dict(publisher="self-hosted ntfy 2.39.0", subscriber="ntfy Android 1.26.0 fdroid",
                    apiLevel=36, delivery="foreground subscription service",
                    notificationNetwork=args.push_network, jobNetwork="private ADB reverse",
                    source="Ubuntu HAPI child", childExit=23, childStarts=1,
                    postedAlerts=2, detectionMs=observed_ms if observed else latency,
                    idleSecondsBeforeJob=round(idle_seconds, 2),
                    observedWhileIdle=(observed and observation_state == "IDLE") if args.idle_seconds else None,
                    observedBeforeWake=observed if args.idle_seconds else None,
                    stateAtJobAdmission=admission_state, sampledBeforeWake=observation_state,
                    maintenanceStepRequested=args.step_maintenance,
                    firstTap="correct job", secondTap="access denied",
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
    parser.add_argument("--push-network", choices=("adb", "emulator-router"), default="adb",
                        help="Use a private reverse mapping or the emulator's host-loopback network alias")
    parser.add_argument("--muted", action="store_true",
                        help="Disable the ntfy runtime permission and recover the real job from the app launcher")
    parser.add_argument("--job-feed", action="store_true",
                        help="Also open the recorded completion from the project inbox while notifications are muted")
    parser.add_argument("--idle-seconds", type=int, choices=(0, 2, 3600), default=0,
                        help="Hold the emulated phone in verified deep idle before starting the job")
    parser.add_argument("--step-maintenance", action="store_true",
                        help="Advance the disposable guest into a verified maintenance window before admission")
    args = parser.parse_args()
    if args.step_maintenance and not args.idle_seconds:
        parser.error("--step-maintenance requires a positive --idle-seconds")
    if args.job_feed and not args.muted:
        parser.error("Use --job-feed with --muted")
    if args.muted and args.idle_seconds:
        parser.error("Use separate trials to attribute suppression to permission and forced idle")
    args.report = args.report.resolve()
    outputs = [args.report]
    if args.idle_seconds:
        outputs.extend(args.report.with_suffix(suffix) for suffix in (".idle.json", ".delivery.json"))
    if any(path.exists() for path in outputs) or len(set(outputs)) != len(outputs) or not args.report.parent.is_dir():
        parser.error("Choose new private report and observation paths")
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
            if args.job_feed:
                seed_standalone_inbox(guest, args, directory)
            admit, abandoned = Event(), Event()

            def queued(binding, started):
                if not admit.wait(args.idle_seconds + 120) or abandoned.is_set():
                    raise RuntimeError("The test did not release its queued job")
                worker.release.set()
                return worker(binding, started)

            with Server(args.ntfy_exe, directory) as server, Bridge(directory, queued, enable_inbox=args.job_feed) as bridge:
                if args.job_feed:
                    bridge.inbox.grant("phone", "demo")
                try:
                    report = exercise(guest, args, bridge, worker, server, admit)
                finally:
                    abandoned.set()
                    admit.set()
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
