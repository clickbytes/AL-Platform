# Isolated test lab

Use this guide to evaluate [remote project workflows](REMOTE-WORK.md) without opening application windows on the operator's desktop. It describes a reference setup. This repository does not provision guests, install agents, enroll a phone or enable remote access.

## Choose where to run a check

| Environment | What belongs here | What it can establish |
| --- | --- | --- |
| Headless test process | Unit tests, protocol checks, synthetic events and disposable Git fixtures | Behavior without desktop interaction |
| Windows 11 x64 VM | Native AL Desktop, SessionHost, ConPTY, Native AOT package, DPI and window recovery | User-visible behavior inside the guest, including focus and layout |
| Ubuntu VM without a desktop | A hub, Linux runner, CLI agents, test jobs and network endpoints | Routing, isolation, exit status, service restart and Linux tooling |
| Android Virtual Device (AVD) | Client navigation, event links, permissions, idle mode and reconnect | Repeatable Android behavior on the selected emulator image |
| Physical Android phone | Locked-screen delivery, microphone, Polish speech, battery policy and Wi-Fi to cellular handoff | Behavior on that device, app build, carrier and power setting |

Use the [Windows guest probe](../tests/lab/windows_vm/README.md) inside a dedicated Windows 11 Hyper-V guest with an active console and its viewer closed. The runner checks the guest identity, console user and an expiring launch marker before it can start AL Desktop. Headless checks on the host cover the admission rules and cleanup of the runner's process tree.

The Windows and Ubuntu guests are separate VMs. Run a hardware-accelerated AVD directly on a compatible physical host. It can be a different computer. Android documents [limits on running an accelerated emulator inside another VM](https://developer.android.com/studio/run/emulator-acceleration). If a compatible host is unavailable, use a physical device and record the coverage gap.

### Keep the operator desktop quiet

- Start with headless checks. Native UI probes belong in a dedicated guest desktop even when the VM runs in the background. Hiding a process window does not isolate focus, keyboard, clipboard or prompts.
- Start the VM without opening its viewer. Run UI automation in an interactive test account inside the guest. Keep the guest desktop available to the test. A non-interactive service can coordinate the run but cannot stand in for that desktop.
- Verify that closing the viewer leaves the guest display available. If a disconnect locks the guest or removes its display, stop and mark the UI case blocked. Never fall back to the operator's session.
- Use background job output for progress. Keep guest console viewers, RDP clients, emulator windows and foreground computer-control tools off the operator desktop. Capture diagnostics inside the guest only.

## Prepare a repeatable baseline

1. **Identify the build.** Record the platform SHA, recursive submodule pins, OS image and tool versions. Identify a candidate branch SHA separately. An AL feature branch is not included just because it has been pushed.
2. **Isolate data.** Use disposable accounts, synthetic repositories and per-run storage outside source checkouts. Separate temporary output, caches, VM disks and emulator data from production profiles. Allocate build and staging paths using the machine's build policy. Disable host drive, clipboard and credential sharing by default.
3. **Limit reach.** Use a private test network. Allow only the services required by the scenario. Check denial from an unenrolled client. Avoid public inbound listeners. Keep untrusted pull request code away from persistent hosts and credentials. See [GitHub runner isolation](https://docs.github.com/en/actions/reference/security/secure-use).
4. **Capture a clean baseline.** Install required tools, record image versions and verify the guest boots. Take a named checkpoint before adding tokens, pairing devices or starting agents. Use independent instances for concurrent scenarios. Clean checkpoints are for repeatability. Keep durable evidence separately. See [Hyper-V checkpoint semantics](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/checkpoints) when using Hyper-V.
5. **Create identities after restore.** Give each running guest its own machine identity and scoped test credentials. Confirm the selected host, user and checkout from inside the guest. Synchronize clocks before comparing delivery timestamps. A rollback must not resurrect access that was revoked externally.

Use the same synthetic repositories, revisions, prompts and job outcomes for each candidate. Run only one candidate controller at a time. Restore the baseline between candidates. Exercise a provider's existing mobile flow as a point of comparison and measure the number of manual steps needed.

## Run the headless job checks

The [portable check](../tests/lab/check_jobs.py) requires Python 3.12 or newer and Git. Run it from the platform root. Set the process temporary directory to an existing, writable location on the lab storage volume (`TEMP` and `TMP` on Windows, `TMPDIR` on Linux). Use a location outside other Git repositories. The checks use synthetic data and do not need a GitHub login.

```sh
python -B tests/lab/check_jobs.py
```

Two temporary Git repositories have the same directory name and distinct commits. The driver starts a [delayed job](../tests/lab/late_job.py) in each and observes that the child is alive when the driver emits a synthetic readiness signal. It compares each exit code with the JSON report and tries an incorrect revision. The check itself returns zero when it observes both the expected success and the deliberate failure. The SHA check covers HEAD only. It cannot verify repository identity, permissions or a clean working tree.

### Optional HAPI integration check

Use a dedicated Linux guest with Python 3.12+, Git, a verified [HAPI 0.37.5 binary](https://github.com/tiann/hapi/releases/tag/v0.37.5) on PATH and a non-root test account. The [integration check](../tests/lab/check_hapi.py) relies on that version's local routes and CLI text. Review those contracts before changing versions. Use a disposable guest with no provider credentials, external drive mounts or other agent processes. A WSL2 distribution can exercise this local flow. It shares a kernel with other WSL2 distributions and cannot establish behavior across physical hosts.

Copy the three files under `tests/lab` into the guest, preserving their relative paths. For a guest with a dedicated user named `lab`, run the following from the copied project root as a guest administrator. The guest must support Linux network namespaces, `ip` and `runuser`. Keep temporary files on the guest test disk.

```sh
unshare --net -- sh -ec '
  ip link set lo up
  exec runuser -u lab -- env -i HOME=/home/lab PATH=/usr/local/bin:/usr/bin:/bin \
    LANG=C.UTF-8 TMPDIR=/tmp python3 -B tests/lab/check_hapi.py
'
```

The check refuses to run as root or with an interface other than loopback. It creates a fresh hub profile, a temporary token, one runner and a synthetic session record. It probes directory access both inside and outside the configured root. Check the response body even for HTTP 200. This is a directory browsing test. A permitted directory does not isolate a child process.

The real HAPI job supervisor starts the fixture. The fixture waits for the driver to confirm the running meter, then finishes with exit code 23. The driver checks the failed meter, stops the runner, verifies the process has exited and checks the failed meter again after restarting the hub. An online listing can lag process exit. Recheck the target before dispatch. No model, phone, relay or push service participates.

Three optional flags exercise separate failure modes.

- `--finish-offline` stops the hub while the job is running. The driver releases the child and reads its final JSON record before restarting the hub. The supervisor must report the original exit code and the hub must eventually retain the failure. This tests a brief hub outage with the supervisor still alive. It does not simulate a host reboot.
- `--measure-offline` polls the online list once per second after the runner PID disappears. The test stops waiting after 90 seconds. Record the first offline sample as a measurement for that environment. Do not rely on a fixed timeout when choosing a machine.
- `--probe-replay` invokes the same local CLI job twice in sequence with the same session and key, then runs a different key once as a control. Each child appends a marker in the temporary hub directory. Compare starts, distinct run IDs observed after each invocation and final job list rows. A successful probe means the measurements completed. Two starts for the repeated key demonstrate duplicate execution even if only one row appears. A CLI error interrupts the probe. This does not exercise remote dispatch or network retries. See [lost replies](REMOTE-WORK.md#recover-after-a-lost-reply).

The scripts remove successful run directories. Treat a retained HAPI profile as sensitive. Inspect it only inside the isolated guest, verify the runner and hub have stopped and reset the guest before reusing it for another controller. Never publish raw settings or logs.

## Windows desktop and live sessions

Follow the pinned component's `components/terminal/tests/README.md` and `components/terminal/docs/guides/build.md` for current build and test commands. Use the same package for Desktop and SessionHost. Run protocol probes separately from native window checks.

The [headless session probe](../tests/lab/terminal_session/README.md) runs against an isolated copy of the pinned host. It binds a synthetic project event to the host generation, session identifier and shell process birth, checks observer and writer transfer, then restarts that private host and attempts to open the old event. Follow the guest procedure below for native window behavior.

| Action in the guest | Observe |
| --- | --- |
| Start a shell, emit numbered lines and detach its last view | The host keeps the process. Reattach and compare host generation, session ID, PID, start time and available history. |
| Open a second view, transfer control and send delayed input from the old writer | Only the current writer can type or resize. An observer cannot change terminal dimensions. |
| Request terminal termination through AL while the shell and a controlled descendant are alive | Record both process exits, list removal, close reply, cleanup completion and capacity release separately. Verify shutdown waits for cleanup and unrelated terminals remain usable before shutdown. |
| Stop the disposable host and restore the workspace | Distinguish stale layout from a live process. Record the missing-session message and whether a replacement requires consent. No implicit command replay. |
| Repeat at a second display scale and with the viewer closed | Check focus, clipping, notices and screenshots captured in the guest. Confirm no UI appeared on the operator desktop. |

Keep host-protocol results and screen observations separate. Link findings to [terminal close](https://github.com/clickbytes/AL/issues/123), [reconnect](https://github.com/clickbytes/AL/issues/147), [host recovery](https://github.com/clickbytes/AL/issues/149) or [clean installation](https://github.com/clickbytes/AL/issues/178) as appropriate.

## Ubuntu and multi-machine routing

The [offline selection test](../tests/lab/test_project_target.py) uses two checkouts named `demo`. Run `python -B tests/lab/test_project_target.py` from the repository root. The [resolver](../tests/lab/project_target.py) matches the project and role, optionally narrowed to an explicit machine. It requires exactly one match before checking the configured online flag. The selected row carries the repository identity, full Git SHA and machine-local path. Before dispatch, the runner still needs to acknowledge the operation and verify the actual checkout and revision.

A Linux runner can execute a candidate's own tools independently of a native AL Linux host. The pinned AL runtime targets Windows.

For a preliminary HAPI directory check in a single guest, use one loopback hub and two runners. Give each runner a separate `HOME`, `HAPI_HOME`, working directory and workspace root. Put a different Git checkout named `demo` under each root. Start the runners one at a time and record the new machine ID from `/api/machines` after each registration. Verify distinct IDs and live process IDs. For each machine, submit both absolute paths to `POST /api/machines/{id}/list-directory`. Require `success: true` only for its own path and a workspace denial for the other. Stop both runners using their own profiles. This checks only directory browsing.

For a dispatch test across machines, use the following procedure.

1. Prepare two fixtures with the same display name, different remote identities and distinguishable commits. Map one to the Windows guest and one to Ubuntu. Use a harmless test job that writes the run ID and revision to its own output.
2. Start the job from an authorized client. Check the effective OS user, target, checkout and revision on the executing host. Try an ambiguous alias and a path outside the allowed root. Both requests should stop before launch.
3. Let an agent finish its reply while the child job still runs. Force the job to fail. Check the phone records the failed attempt and never labels the earlier agent reply a passing test.
4. Disconnect the client after dispatch. Reconnect and retrieve the original operation. Verify a single execution. Repeat with the target offline and a second eligible machine online. Confirm the system does not silently redirect the write.
5. For a Git operation, use local fixtures first. Create an empty child, add a seeded child, repeat the add, advance the child branch and check a fresh recursive clone. Simulate an unavailable child remote and restore it. Record the exact gitlink, staged paths and recoverable state. Live GitHub permission tests require a separately scoped fixture.

### Hosted runners and provider conversations

The [OpenSSH transport probe](../tests/lab/ssh_transport/README.md) runs a fixed read-only command between disposable Linux network namespaces. Compare plain veth routing with the WireGuard tunnel variant. The latter checks three separate grants for the VPN peer, SSH login and project read. It takes the underlying link down and back up while keeping the host's network configuration outside the experiment.

The [Iroh transport probes](../tests/lab/iroh_transport/README.md) use the same private topology. Stock sendme transfers a fixed result and fetches it again after reconnecting. Stock dumbpipe carries three reads on one established stream. A fixed project service checks the revision and the current application grant on every read. Both trials use direct connectivity on one physical host.

For a GitHub-hosted dispatch, select the [manual workflow](../.github/workflows/lab-target.yml), a supported runner image, a fresh 32-digit lowercase hexadecimal operation ID and the full current `main` SHA. The runner fetches the public project, verifies the checkout and executes a fixed synthetic child. A successful record contains one observed start and the child's expected exit code 23. Check that the job received a runner and ran its verification step before interpreting the conclusion. Each dispatch is an independent attempt.

The [official-client comparison](../tests/lab/check_provider_session.py) uses the already selected Codex login. Run `python -B tests/lab/check_provider_session.py --report <new-private-file.json>` in an isolated lab with Python 3.12+. It creates a synthetic conversation, waits for the first turn to finish with a separate child still alive, releases that child, observes its actual exit code, and resumes the same conversation from a fresh CLI process. The report distinguishes agent readiness, job exit and delivery to the local inbox. The provider may retain the synthetic conversation under the selected account.

The [Android conversation driver](../tests/lab/check_android_provider.py) accepts the same private ADB, AVD, APK and report arguments as the Android job check. It starts a synthetic thread on the desktop, then enters a preapproved follow-up in the Android app. The host binds that action to the original thread and rechecks the checkout before resuming the official CLI. The trial drops the acknowledgement, removes the reverse mapping and stops the app. After the provider responds, reopening the app and tapping **Refresh** retrieves the saved answer; a revoked ticket denies the next read. The account and provider thread reference stay on the host. This case uses a local ADB route and a single fixed prompt.

To compare a project queue, run the [Yep Anywhere probe](../tests/lab/yep_queue/probe.py) in a clean Linux loopback-only namespace with Node 24, the stock Yep Anywhere 0.15.1 CLI and a synthetic history profile. It discards the acknowledgement for an enqueue, restarts the server and checks the item and session identities before promotion. It separately submits a duplicate to determine how the candidate treats retried submissions. A provider login prompt or queue promotion alone gives no job outcome.

### Linux PTY and terminal engine checks

The [Linux window probe](../tests/lab/linux_window/README.md) drives a real terminal window on a private X11 display. A shell writes through a PTY, an external X11 client resizes the window, and the probe reads the displayed pixels back from the server. Its benchmark compares repeated application starts under the default resources and under a one-CPU affinity with a managed heap limit. It measures the terminal control in a warm guest.

![Linux terminal control showing shell output after an external X11 resize](images/linux-terminal-window.png)

On Linux with Python 3.11 or later run `python3 -B tests/lab/linux_pty/probe.py`. The probe starts a child under a PTY, changes its size before and during client detachment, reattaches to the same process, reads its buffered output and checks EOF, exit status and process cleanup.

The [PTY restart check](../tests/lab/linux_pty/restart/README.md) launches a private Linux host and two independent client processes. It kills that host, starts a new generation at the same socket, then checks that stale requests write zero bytes to the new child. A valid request reaches the replacement PTY and its child exits with code 23.

To check the managed engine, build `tests/lab/linux_pty/managed/ManagedVtProbe.csproj` with .NET 10. Set the MSBuild property `CorePath` to the absolute path of the pinned `Devolutions.Terminal.Core.dll` and direct all output to the lab disk with `--artifacts-path`. Copy the complete build output to a private Linux test directory. Run `python3 -B tests/lab/linux_pty/managed/run.py /path/to/dotnet /path/to/ManagedVtProbe.dll`. The driver feeds actual PTY bytes into the engine and checks the screen cells, cursor, resize and history.

The [Linux CPU renderer probe](../tests/lab/linux_pty/render/TerminalRenderProbe.csproj) links the pinned AL terminal screen and painter source. Supply the pinned terminal core DLL via `CorePath` and the matching Avalonia and Skia dependencies via `RenderAssets`. Place the Linux x64 SkiaSharp native library beside the build output in the guest. The [driver](../tests/lab/linux_pty/render/run.py) sends actual PTY output through the screen and paints a PNG on a CPU bitmap without a window. The desktop entry point still selects Win32.

![A real AL terminal frame rendered offscreen on Ubuntu, with colored UTF-8 text and a cursor](images/linux-terminal-render.png)

### Review after a verified attempt

Run `python -B -m unittest discover -s tests/lab -p "test_*.py" -v` to exercise the [review coordinator](../tests/lab/review_gate/gate.py). It uses separate implementation, test and review worktrees from one repository. A test worker records its exit code. Review requires the approved revision and clean worktrees. A durable reservation prevents a second start after a lost response. An interrupted reservation with an unknown result stays pending until reconciled.

## Android and notification delivery

Use a disposable AVD profile on a physical test machine with its data and caches in the test storage area. For Firebase messaging, select an image with [Google APIs and suitable Play services](https://firebase.google.com/docs/cloud-messaging/android/client). Use a client build with working push registration. A private build can require different credentials from a store build.

Keep the SDK image read-only and use separate writable Android user and AVD directories. Verify the Java runtime selected by the command-line tools. On Windows, start helper processes hidden with redirected streams. A daemon can inherit a test harness pipe and prevent the harness from returning even when the daemon has started.

The [Windows AVD smoke runner](../tests/lab/android/avd/README.md) automates a single boot using an isolated profile, a new ADB key and an owned process tree. Its preflight checks the installed SDK, image and ports. A full run checks the guest identity and API level, closes the emulator and ADB server, then verifies that its ports were released.

Reserve an unused loopback port for a dedicated ADB server. Replace `PORT` throughout with that port. In the test processes only, set `ANDROID_ADB_SERVER_PORT` to the port number and `ADB_SERVER_SOCKET` to `tcp:127.0.0.1:PORT`. Start the server in a separate hidden process with `adb -L tcp:PORT nodaemon server`. Confirm that it listens only on loopback.

For a preconfigured AVD named `AL_Test`, the [Android emulator command line](https://developer.android.com/studio/run/emulator-commandline) supports a background launch without a graphical window. Use an unused even `CONSOLE_PORT` with its adjacent port free.

```sh
emulator -avd AL_Test -port CONSOLE_PORT -no-window -no-audio -no-snapshot
```

The snapshot flag disables Quick Boot loading and saving. Writable app data can still persist. Use a fresh test profile or restore the prepared baseline between trials.

### Check local notification handling

Pass the same `-P PORT` to each ADB client command, including the idle checks below. Replace `SERIAL` with the expected `emulator-<console port>` serial. Never use a physical device for these shell probes.

```sh
adb -P PORT devices
adb -P PORT -s SERIAL emu avd name
adb -P PORT -s SERIAL shell getprop sys.boot_completed
```

Stop unless the name matches the dedicated test AVD and the guest reports `1`. Record the image revision, Android API level, Play services and input method locales. A declared keyboard locale cannot verify speech recognition.

Choose a unique tag per attempt. After verifying the tag is absent, post a local notification. For example, on a fresh fixture use the following commands.

```sh
adb -P PORT -s SERIAL shell cmd notification post -t AL_Lab al_lab_awake Synthetic_local_event
adb -P PORT -s SERIAL shell cmd notification list
```

Poll for the exact tag with a bounded timeout. If the result is unclear, check the active records in `dumpsys notification` inside the disposable guest. Ignore history and avoid saving the full dump. Record elapsed time from ADB post to observation and the presence of the tag. A successful post command alone cannot confirm registration. Even an active tag cannot confirm visible presentation, remote delivery or a working tap destination. Use distinct tags for the awake, idle and manually forwarded job cases.

### Recover a job from Android

The [test app](../tests/lab/android/MainActivity.java) and [driver](../tests/lab/check_mobile.py) exercise one synthetic operation. Use a disposable emulator with no personal data. A Windows loopback bridge accepts one predetermined binding and runs the fixture through HAPI in a dedicated WSL2 distribution. It has no endpoint for command strings or project files. The test uses cleartext HTTP over a local ADB reverse mapping and a disposable ticket. Never expose the server on a network or use real credentials.

For a physical-device trial without ADB, keep the job bridge and ntfy bound to host loopback. A phone-side SSH client can forward device loopback ports 38765 (job API) and 38766 (ntfy) to the two host listener ports selected for the trial. Use a private route to the SSH server, verify its host key and restrict the disposable SSH grant to those destinations. The default APK and an ntfy subscription to the device's loopback endpoint can then use the same addresses across Wi-Fi and hotspot connections. Reestablish the forwards after changing networks.

A deployment with an existing private HTTPS gateway can instead build the app with `build.ps1 -Sdk $env:ANDROID_SDK_ROOT -OutDir $env:LAB_OUT -PrivateApiOrigin https://jobs.example.invalid`. Replace the example origin with the gateway's private DNS name and optional port. The device must trust the gateway's certificate, and the gateway must forward the job requests to the loopback bridge. Configure the ntfy Android subscription separately with its own reachable private service address. Job lookup, notification taps and the inbox use the compiled API origin; a build for a different origin requires fresh enrollment. Before declaring network handoff successful, remove the trial's ADB reverse mappings, disconnect debugging, switch to a separate network and open the same operation from the notification. Record push receipt and authorized lookup separately in [issue #11](https://github.com/clickbytes/AL-Platform/issues/11).

Run the portable [reservation](../tests/lab/test_operations.py) and [HTTP](../tests/lab/test_mobile_bridge.py) tests first. They need Python 3.12+ and a writable temporary directory outside the checkout.

```sh
python -B -m unittest discover -s tests/lab -p "test_*.py" -v
```

For the device test, prepare the following environment.

1. Use the [HAPI guest setup](#optional-hapi-integration-check) in a dedicated Ubuntu WSL2 distribution named `AL-Platform-Lab`. Verify the lab user, disabled host drive mounts and disabled Windows interop. The [WSL driver](../tests/lab/wsl_job.py) creates a loopback-only network namespace as guest root and drops to the `lab` account before receiving fixture code through standard input. The [guest worker](../tests/lab/ubuntu_worker.py) selects between two same-named checkouts. It verifies the local distro mapping, canonical root, configured origin and Git commit before starting HAPI and again before launching the job. The child confirms its revision before emitting its start record.
2. Use PowerShell 7, Python, JDK 21, the Android 36 platform, Build Tools 36.0.0, platform tools and `rtk` on Windows. Set `ANDROID_SDK_ROOT` to the SDK. Set `LAB_OUT`, `TEMP` and `TMP` to existing private directories on the lab storage drive outside the checkout. The build creates a disposable test signing key and intermediate files under `LAB_OUT`. Never use the test key for distribution.
3. Use a fresh, unlocked Android 16 Google APIs x86_64 emulator in English with an AVD name starting with `AL_Test_` followed by ten lowercase hexadecimal characters. Follow the [headless setup](#android-and-notification-delivery). Wait for a responsive launcher with no system dialogs. Use the dedicated ADB port and the serial and AVD name verified in the previous section. Leave the guest port 38765 free. Set `LAB_ADB_PORT`, `LAB_SERIAL` and `LAB_AVD` accordingly.

```powershell
pwsh -NoProfile -File tests/lab/android/build.ps1 -Sdk $env:ANDROID_SDK_ROOT -OutDir $env:LAB_OUT
python -B tests/lab/check_mobile.py --adb "$env:ANDROID_SDK_ROOT/platform-tools/adb.exe" `
  --port $env:LAB_ADB_PORT --serial $env:LAB_SERIAL --avd $env:LAB_AVD `
  --apk "$env:LAB_OUT/al-mobile-lab.apk" --report "$env:LAB_OUT/recovery.json"
```

The driver checks the AVD name before installing the APK. It grants the notification permission to the test package unless the muted case is selected, forwards the guest socket and presses **Run tests**. The client saves the operation before sending. The [bridge](../tests/lab/mobile_bridge.py) commits the [reservation](../tests/lab/operations.py) and deliberately closes the first POST without replying. Duplicate requests read the same row. Only the first insertion schedules work. A reserved or running row without a terminal result after a crash requires investigation. The lab never restarts it automatically.

Choose a case with `--scenario`. Use a separate report path for each run. Each case must have one matching POST and one verified child start. The bridge checks the operation ID, machine, project, full Git revision and exit code 23. The client must verify the binding before displaying an authorized result.

| Case | What the driver does | Expected result |
| --- | --- | --- |
| `reconnect` (default) | Remove the ADB connection, force-stop the app while the child is running and allow the job to finish. Wait for the package's notification cleanup event before reconnecting. | Reopening the app retrieves the failure and posts a generic alert. Tapping it fetches the same job again. Two status reads. |
| `background` | Tap **Notify when done** after losing the reply. Verify Android Home is in front before releasing the child and again when the alert arrives. | A single waiting read returns the failure while the app process is alive. Tap the alert, then tap **Check status**. Three reads, one notification event and no active alert after refresh. |
| `muted` | Repeat the disconnect and restart without granting notification permission. | The failure and **Notifications off** are visible. A second read on refresh confirms the result without an alert. |
| `revoked` | Repeat the background case and rotate the bridge ticket before tapping the alert. | The tap receives a denial. The app clears its saved binding and shows **Access denied**. The server still has the original failure. |

**Notify when done** waits on the existing operation for up to 18 seconds on the bridge. It cannot start a second job. A still-running job can be checked manually. The watch ends with the request or the activity. It cannot provide long-running delivery once Android stops the app. In the reconnect case, the app generates its alert only after the user reopens it.

The driver counts new `notification_enqueue` events for the lab package independently of active notification IDs. These checks rely on the event tags and English system UI of the specified emulator. The [HTTP tests](../tests/lab/test_mobile_bridge.py) also rotate the ticket while a request is waiting. The bridge checks access again before returning that result. Ticket rotation is a local denial test. Device enrollment and revocation across a real network require separate testing.

The driver removes the test APK and reverse mapping. Stop the disposable AVD, its ADB server and the dedicated guest after the run. Keep failed diagnostic directories private. The optional `--captures` flag writes screenshots to an existing private directory, including the notification shade. Inspect them locally. This experiment covers a simulated lost acknowledgement and reconnect. It uses no cloud push service, voice recognition or live model account.

### Physical Android field trial

Use the [Android job prerequisites](#recover-a-job-from-android), the default loopback APK, the pinned ntfy executable and Android APK in the [delivery matrix](#delivery-matrix). Keep the emulator drivers on disposable AVDs. For a personal device, use a dedicated test profile or an owner-approved lab installation. Record which apps, topic, notification settings, network and debugging state belong to this trial before changing them.

**Start the host.** From the repository root in PowerShell, set `NTFY_EXE` to the verified ntfy executable and `LAB_OUT` to a private, existing build-drive directory outside shared, backed-up or synced folders. This example connects the same [Ubuntu worker](../tests/lab/wsl_job.py), [job bridge](../tests/lab/mobile_bridge.py) and [durable outbox](../tests/lab/ntfy/outbox.py) used by the automated checks. For dictation, also set `$env:FIELD_VOICE = '1'` and select a user-owned NTFS directory for `LAB_OUT`. The [voice worker](../tests/lab/check_android_voice.py) creates a real checkout and checks its ownership with isolated Git settings. The host chooses free loopback ports and waits for the operator before starting the submitted Ubuntu job.

```powershell
$env:PYTHONPATH = (Resolve-Path tests/lab).Path
python -B -u -c @'
import json, os, secrets, shutil, tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from check_android_push import publish
from check_android_voice import VoiceWorker, targets
from check_jobs import retry_readonly
from mobile_bridge import Bridge
from ntfy.isolated import Server
from ntfy.outbox import Outbox
from wsl_job import WslJob

work = Path(tempfile.mkdtemp(prefix="field-", dir=os.environ["LAB_OUT"]))
ready = work / "enrollment.json"
print("Private trial directory:", work)
admit, stop = Event(), Event()
worker = WslJob()
voice = VoiceWorker(work) if os.getenv("FIELD_VOICE") == "1" else None
worker.release.set()

def queued(binding, started):
    admit.wait()
    if stop.is_set():
        raise RuntimeError("Trial closed before admission")
    return worker(binding, started)

with Server(os.environ["NTFY_EXE"], work) as push, Bridge(
    work, queued, enable_inbox=True, enable_voice=voice is not None, voice_worker=voice
) as api:
    if voice:
        api.voice.target_catalog = lambda: [targets()[0], voice.target.copy()]
    api.inbox.grant("phone", "demo")
    operation = api.target["operationId"]
    outbox = Outbox(work / "outbox.sqlite")
    ready.write_text(json.dumps(dict(apiPort=api.http.server_port, ntfyPort=push.port,
        topic=push.topic, ticket=api.ticket, target=api.target)), encoding="utf-8")
    print("Enrollment file:", ready)
    completion_sent = verification_attempted = False
    try:
        while True:
            action = input("release-job / status / verify-alert / revoke / quit > ").strip()
            if action == "quit":
                break
            if action == "release-job" and api.future is not None:
                admit.set()
                job = api.future.result(timeout=90)
                assert job == dict(api.target, status="failed", exitCode=23)
                began = datetime.now(timezone.utc).isoformat()
                receipt = outbox.deliver(push, "job-exit", operation)
                assert receipt["status"] == "sent" and receipt == outbox.deliver(push, "job-exit", operation)
                completion_sent = True
                print("Completion:", began, job["status"], job["exitCode"])
            elif action == "status":
                print("Submissions, Ubuntu starts, voice starts, lookups:",
                      len(api.submissions), len(worker.starts), len(voice.starts) if voice else "off", api.lookups)
            elif action == "verify-alert" and completion_sent and not verification_attempted:
                verification_attempted = True
                print("Verification alert:", datetime.now(timezone.utc).isoformat())
                publish(push, operation, "A connection check is ready")
            elif action == "revoke":
                api.inbox.revoke("phone", "demo")
                api.ticket = secrets.token_hex(16)
                print("Job, inbox and voice access revoked")
            else:
                print("Action unavailable. Submit the lab job before release-job.")
    finally:
        stop.set()
        admit.set()
        api.inbox.revoke("phone", "demo")
        api.ticket = secrets.token_hex(16)
        ready.unlink(missing_ok=True)
shutil.rmtree(work, onexc=retry_readonly)
'@
```

**Enroll the tablet.** Open a second PowerShell terminal. Copy the enrollment file location from the first terminal. Set `$serial` to the exact authorized wireless device from `adb devices -l`. Keep the enrollment JSON, topic, ticket and device identifiers local. Install the two test APKs in the selected Android user if absent. Use the existing ntfy installation only when the owner approves adding a test subscription. Use a fresh AL lab installation or disposable profile for each new job fixture; the app retains its original ticket and operation when reopened.

```powershell
$field = Get-Content -Raw -LiteralPath (Read-Host 'Enrollment file') | ConvertFrom-Json
$serial = Read-Host 'Authorized tablet serial'
$userId = (adb -s $serial shell am get-current-user).Trim()
adb -s $serial shell pm list packages --user $userId dev.al.lab
adb -s $serial shell pm list packages --user $userId io.heckel.ntfy
# If absent, install only the approved APKs for this user.
# adb -s $serial install --user $userId <path-to-al-mobile-lab.apk>
# adb -s $serial install --user $userId <path-to-ntfy-1.26.0-fdroid-release.apk>
adb -s $serial reverse --list
adb -s $serial reverse --no-rebind tcp:38765 ("tcp:" + $field.apiPort)
adb -s $serial reverse --no-rebind tcp:38766 ("tcp:" + $field.ntfyPort)
$subscription = "ntfy://127.0.0.1:38766/$($field.topic)?secure=false"
adb -s $serial shell am start --user $userId -W -a android.intent.action.VIEW -d $subscription -p io.heckel.ntfy
adb -s $serial shell am start --user $userId -W -n dev.al.lab/.MainActivity --es ticket $field.ticket --ez projectInbox true
```

Check each reverse command succeeded before continuing. Preserve any pre-existing mapping. Use a device with both loopback ports available if another process owns one. In ntfy allow notifications for the trial and check that the subscription is active. In AL tap **Run tests** once. **No reply received** is expected because the fixture deliberately drops the first acknowledgement. In the host terminal `status` must show one submission and zero starts before `release-job`. This command admits that one queued child and waits for its exit.

| Trial | Operator action and acceptance |
|---|---|
| Wi-Fi, visible alert | Go Home and enter `release-job` on the host. Tap **A project needs attention**. Compare project, machine, operation and Git revision with `$field.target`, and the failure with exit 23. Open the saved job from the launcher and sync **Project inbox**. Expect one completion event. Record host publish time, first device observation and the number of job starts. |
| Locked screen | Use a fresh fixture and enrollment. Lock the device normally before `release-job`. Confirm that Android posted the ntfy alert while the device is still locked and after the host recorded the completion. Check visibility and timing separately. Waking first establishes only post-wake recovery. Let the owner unlock the screen. |
| Muted alerts | On a fresh trial, mute only the test topic, or disable ntfy notifications if this is a dedicated test installation. Record which control was used. Run the job and observe the muted interval. Open the launcher, sync **Project inbox** and check the same operation. In the host terminal enter `revoke`. Sync must show denied with zero events; **Back** must deny the job automatically. Restore the original notification setting. |
| Polish dictation | Start `dev.al.lab/.VoiceActivity` using the same `am start` command with `--es ticket $field.ticket`. The owner speaks through their chosen keyboard microphone, reviews the Polish transcript, corrects it, opens **Podgląd** and taps **Anuluj**. Compare `status` before and after cancellation. For one confirmed fixed Windows action use “Uruchom testy projektu Build Tools na windows-lab.” Check the exact revision in the preview and one voice start after **Zatwierdź**. Record recognition, typed corrections and any ambiguous target separately from execution. |
| Away from home | Keep the host running. Remove only the two reverse mappings made above. Start the [paired Iroh helpers](../tests/lab/iroh_transport/paired/README.md) with `$field.apiPort` and `$field.ntfyPort` as the host's two destinations. Both device listeners use the original loopback ports. Confirm there are no trial ADB mappings, then disconnect wireless debugging. The owner selects a separate hotspot on the tablet. Check status and sync the same operation there. Enter `verify-alert` on the host and tap **A connection check is ready**. Record this as a separate verification alert for the existing operation. Record hotspot backhaul or native cellular and whether any reconnect/restart was needed. Turning Wi-Fi off and reconnecting to the same network measures recovery on one network. |

Before disconnecting debugging, agree with the owner how the tablet will return to its original network. Record the host publication time and have the owner note the first visible alert, or arrange a device-side observer before disconnecting. Collect the observation separately from the later screen inspection. After a Wi-Fi interruption Android may require the owner to re-enable wireless debugging before the workstation can retrieve the report and remove the test installation.

The [provider handoff driver](../tests/lab/check_android_provider.py) and [host handler](../tests/lab/provider_handoff/server.py) implement a separate one-thread fixture. Its CLI enforces a disposable AVD. To integrate the thread on physical hardware, bind the handler to the selected synthetic checkout and provider thread, expose its `/followup` and `/followup/<operation>` routes behind the same private API origin, and retain its separate ticket. The physical multi-service dispatcher and automatic Android background service are currently unshipped. For continuity evidence cold-open `dev.al.lab/.HandoffActivity` with the original `--es` extras `ticket`, `operation`, `project`, `role`, `sha` and `session`. The session extra is the public session label from the binding. Tap **Refresh** and compare the returned synthetic label and host execution count with the original turn.

**Reset.** Record the results before closing the fixture. Enter `revoke`, stop the two owned Iroh helpers, remove their generated keys and ticket, and enter `quit` to shut down the loopback services. Use `adb reverse --remove tcp:38765` and `adb reverse --remove tcp:38766` with the original `-s $serial` only for mappings this trial still owns. Unsubscribe the test topic, remove only APKs installed by this trial for the selected user, and restore the owner's network, notification and debugging settings. An exception preserves the unique trial directory for local diagnosis. Stop the route, verify its two upstream listeners have closed, and remove only that trial directory after inspection. Keep the physical results and remaining operator-only checks in [#11](https://github.com/clickbytes/AL-Platform/issues/11). Record actual speech separately in [#14](https://github.com/clickbytes/AL-Platform/issues/14).

### Delivery matrix

The [self-hosted notification driver](../tests/lab/check_android_push.py) uses the upstream ntfy 2.39.0 Windows executable, the upstream Android 1.26.0 `fdroid-release` APK and the AL lab APK. Pass the standard private ADB arguments, `--apk`, `--ntfy-exe`, `--ntfy-apk` and a new `--report` path. It starts ntfy on loopback with an ephemeral write-only publisher and one anonymous read-only synthetic topic. An actual Ubuntu child exits 23 while the phone is on the home screen. Its notification carries an opaque link. Tapping the link rechecks the saved job on the AL host. A different operation ID is rejected locally and a revoked ticket denies the next tap. The ntfy foreground subscription uses a second private reverse mapping. Obtain the pinned artifacts from the [ntfy server release](https://github.com/binwiederhier/ntfy/releases/tag/v2.39.0) and [Android release](https://github.com/binwiederhier/ntfy-android/releases/tag/v1.26.0).

Add `--idle-seconds 2` or `--idle-seconds 3600` to queue the job while the emulator moves through its deep-idle cycle. The driver records the sampled state, distinguishes `IDLE` from `IDLE_MAINTENANCE`, and reports whether Android exposed the alert before wake. Use `--idle-seconds 2 --step-maintenance` to advance the guest explicitly to a maintenance window before starting the job. The named state samples distinguish that induced transition from a naturally scheduled one.

Choose a new report name for each trial. With `--report field.json`, the idle run writes state samples to `field.idle.json` and the delivery observation to `field.delivery.json` before interacting with the notification shade. The final `field.json` also requires the authorized job screen and the denial after revocation. Read `observedBeforeWake` for pre-wake delivery. The host measures `detectionMs` across publication and device polling, so it bounds the observed latency without supplying an Android post timestamp.

To check acknowledgement loss for the publication itself, run `python -B -m ntfy.check_outbox --exe <ntfy-executable> --report <new-report.json>` from `tests/lab`. The [outbox](../tests/lab/ntfy/outbox.py) reserves one attempt and event at a destination, then reconciles an uncertain POST against the private topic cache. An uncertain publication that has no verifiable receipt stays unknown.

Use `--push-network emulator-router` to let the ntfy app reach the loopback-only publisher through the emulator's virtual network. The job lookup still uses the private ADB mapping. Use `--muted` in a separate run to deny the ntfy notification permission before the Ubuntu job finishes. The driver checks the provider cache and samples Android's active notifications, then opens the saved job from the launcher. Pass `--muted --job-feed` to also open **Project inbox**, sync the project's completion event, reopen the app and check the same event again. Revoking the project grant clears the feed on its next sync.

The job and its inbox event commit together in the private SQLite databases. Tests terminate a process immediately before and immediately after commit and inspect both files after restart. The Android cache is scoped to the endpoint and ticket used by the job. A newly enrolled or re-enrolled client receives the starting position for its grant before reading subsequent events. A gap caused by pruning still requires an explicit recovery decision.

To exercise offline catch-up in the test APK, run the [inbox driver](../tests/lab/check_android_inbox.py) with the same private ADB server, serial, AVD and APK. Supply `--offline-seconds 2` for a smoke test or `--offline-seconds 3600` for the one-hour case, and `--report` with a new private JSON path. It removes the reverse mapping, stops the app, and produces interleaved events for two projects during the disconnection. After reconnect it reads the app's saved cursor, verifies ordered pages, repeats the sync and revokes access. Its JSONL progress file records when the link actually went offline. This procedure exercises catch-up on open. The matrix below covers push and wake-up separately.

| Condition | What to check |
| --- | --- |
| Phone app open, then backgrounded | Repeat each case with the desktop active, hidden and disconnected. Record in-app delivery, desktop suppression and phone push separately. |
| Screen locked and device idle | Identify delays or missing alerts. No prompt text, repository name, path or credentials on the lock screen. |
| Network unavailable for 15 minutes | Check the durable inbox after reconnect. Record late and duplicate pushes separately. |
| Wi-Fi changes to cellular on a real phone | Refresh the original run and writer state before a reply. Never resend on an unknown acknowledgement. |
| User answers elsewhere or revokes the phone | Old approvals are rejected, cached remote details lock and the running job survives. |
| App force-stopped, then manually reopened | Measure catch-up after reopening separately from background delivery. |

For a controlled idle check, turn the emulator screen off, replace `SERIAL` with its verified identifier and use the [Android Doze test procedure](https://developer.android.com/training/monitoring-device-state/doze-standby). Keep a second control shell available for cleanup.

```sh
adb -P PORT -s SERIAL shell dumpsys battery unplug
adb -P PORT -s SERIAL shell dumpsys deviceidle force-idle
adb -P PORT -s SERIAL shell cmd deviceidle get deep
```

Confirm the state is `IDLE` before posting the idle marker. For a separate remote test, trigger the event from the job host. Always leave forced idle and restore battery reporting, including after a failed test.

```sh
adb -P PORT -s SERIAL shell dumpsys deviceidle unforce
adb -P PORT -s SERIAL shell dumpsys battery reset
adb -P PORT -s SERIAL shell cmd deviceidle get deep
```

Wake the emulator and confirm normal power reporting and the active state before another trial. At teardown stop only the verified disposable AVD and its dedicated ADB server.

### Polish dictation fixtures

The [Android voice-preview driver](../tests/lab/check_android_voice.py) takes the same ADB, AVD and APK arguments as the inbox driver, plus a new `--report` path. It injects an editable transcript, checks ambiguous and unknown names, edits and cancels previews, and loses the network reply to an approved operation. After a force-stop, the app offers to retry the same confirmation. The driver requires one actual Windows child and the approved checkout revision. On a handset, enter the transcript with the system keyboard's dictation control and record recognition errors separately.

From `tests/lab`, run `python -B -X utf8 -m voice` for the [typed preview experiment](../tests/lab/voice/__main__.py). Try **Uruchom testy projektu Łącznik API na ubuntu-lab.** Inspect the resolved project, machine, path and revision. Choose **Edytuj**, **Anuluj** or **Potwierdź**. The last choice emits the approved action as JSON. The CLI accepts trusted interactive test input. A speech client must deliver transcript text and the confirmation gesture through separate controls.

Use synthetic project names and check the editable transcript against the resolved action. Record corrected identifiers separately from general transcription errors.

| Spoken example | Expected interpretation |
| --- | --- |
| „Wznów Alpha na laptopie z Ubuntu.” | Ask which Alpha when two authorized targets match. |
| „Po udanych testach Linuksa zleć przegląd. Nie scalaj zmian.” | Wait for the correct revision and attempt. Review only. |
| „Dodaj AL-Notify jako submoduł w components/notify.” | Show the repository, visibility and path. Resolve create versus reuse. Cancel without writes. |

## Collect evidence and reset

Record the build, target role, client and provider versions, test condition, event type, host event time, phone display time, action outcome and source revision. Separate online latency from reconnect catch-up. Include sample counts, missed or duplicate alerts, wrong targets, duplicate executions and cases that could not be exercised. A screen recording cannot prove which revision ran. A successful process exit cannot prove notification delivery.

For Android, include the API level, system image build, Play services version if present, app distribution and delivery channel (for example, store build with FCM or self-hosted WebSocket). Record the battery policy and network path, such as Wi-Fi through a relay or cellular through a private network. Avoid identifying the subscriber or device.

Put sanitized results in the [lab epic](https://github.com/clickbytes/AL-Platform/issues/8) and its [Windows](https://github.com/clickbytes/AL-Platform/issues/9), [Ubuntu](https://github.com/clickbytes/AL-Platform/issues/10) and [Android](https://github.com/clickbytes/AL-Platform/issues/11) issues. Keep private captures, audio, secrets, device IDs and raw terminal output out of public reports.

Stop only test-owned processes. Revoke test pairings and credentials at the source, remove temporary network grants and reconcile external writes before reverting a guest. After success remove disposable output. On failure retain the isolated diagnostic directory and report its location privately. Confirm a fresh start has no prior sessions, live tokens or pending actions.
