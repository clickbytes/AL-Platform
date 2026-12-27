"""Start a private Xvfb display, run the Avalonia fixture and verify X11 pixels."""

import base64
from contextlib import closing, contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import resource
import secrets
import select
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import time

from archive import verify_and_extract
from x11 import Display, png


ADDRESS = ":77"
TITLE = "AL Linux Guest Terminal Probe"
RUNTIME_SHA512 = "b4cd850a1a2e35254220372ee825feca202df3f51d869c14e7b98ea348ee125c3bbc4f6fa41270f73041d3a167cac2010f148aa2e3070c7791eeb75ad706265d"
CORE_SHA256 = "fe00c8d7510e1fdac396e24c48fb263823692a4d0e26304c35b34c8e021d3911"
GC_LIMIT = 96 * 1024 * 1024
SCREEN = (
    "\x1b[2J\x1b[H\x1b[1;38;2;145;222;197mAL Terminal — Linux window lab\x1b[0m"
    "\x1b[3;1H\x1b[38;2;233;173;91;48;2;47;58;74mZażółć gęślą jaźń — λ\x1b[0m"
    "\x1b[4;1H\x1b[38;2;167;189;255mGuest shell / PTY / Avalonia X11\x1b[0m"
    "\x1b[6;1H$ "
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*arguments, **kwargs):
    return subprocess.run(arguments, check=True, capture_output=True, timeout=15, **kwargs).stdout


@contextmanager
def _xkb_program(root):
    installed = Path("/usr/bin/xkbcomp")
    if installed.exists():
        yield
        return
    upper, work = root / "usr-upper", root / "usr-work"
    upper.mkdir()
    work.mkdir()
    run("/usr/bin/mount", "-t", "overlay", "overlay", "-o", f"lowerdir=/usr,upperdir={upper},workdir={work}", "/usr")
    try:
        shutil.copy2(root / "x11/usr/bin/xkbcomp", installed)
        yield
    finally:
        # umount itself loads from this private overlay, so detach it as that process exits.
        run("/usr/bin/umount", "--lazy", "/usr")
        require(f"upperdir={upper}" not in Path("/proc/self/mountinfo").read_text(),
                "Private xkbcomp overlay is still mounted")


@contextmanager
def _process(command, folder, name, environment, **kwargs):
    with (folder / (name + ".out")).open("wb") as stdout, (folder / (name + ".err")).open("wb") as stderr:
        with subprocess.Popen(command, stdout=stdout, stderr=stderr, env=environment, **kwargs) as child:
            try:
                yield child
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=3)


def _shell_pty(environment, user):
    master, slave = os.openpty()
    with subprocess.Popen(["/bin/sh", "-c", "test -t 1 && printf '%s' \"$1\"", "fixture", SCREEN],
                          env=environment, stdin=subprocess.DEVNULL, stdout=slave, stderr=slave,
                          **user) as shell:
        os.close(slave)
        try:
            output = bytearray()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                remaining = max(0, deadline - time.monotonic())
                require(select.select([master], [], [], remaining)[0], "Shell PTY output timed out")
                try:
                    output.extend(os.read(master, 4096))
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break
                require(len(output) <= 4096, "Shell PTY output exceeded the fixture limit")
            require(shell.wait(timeout=2) == 0 and output == SCREEN.encode(), "Unexpected bytes from shell PTY")
        finally:
            os.close(master)
            if shell.poll() is None:
                shell.kill()
                shell.wait(timeout=2)
    return bytes(output)


def _wait_for(check, description, process, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        require(process.poll() is None, f"Process exited while waiting for {description}")
        observed = check()
        if observed is not None:
            return observed
        time.sleep(0.06)
    raise RuntimeError(f"Timed out waiting for {description}")


def _open_display():
    try:
        return Display(ADDRESS)
    except OSError:
        return None


def _frame(display, window, dimensions, logfile):
    if display.dimensions(window) != dimensions:
        return None
    width, height = dimensions
    markers = []
    for line in logfile.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if (item.get("width"), item.get("height")) == dimensions:
            markers.append(item)
    if not markers:
        return None
    marker = markers[-1]
    pixels = display.pixels(window, width, height)
    background = pixels.count(0x2F3A4A)
    foreground = pixels.count(0xE9AD5B)
    cursor = pixels[marker["cursorY"] * width + marker["cursorX"]]
    if pixels[0] != 0x15191F or background < 100 or foreground < 6 or cursor != 0x91DEC5:
        return None
    capture = png(pixels, width, height)
    return {**marker, "x11_size": [width, height], "ansi_background_pixels": background,
            "ansi_foreground_pixels": foreground, "cursor_pixel": f"{cursor:06x}",
            "pixel_source": "XGetImage on mapped X11 window", "sha256": hashlib.sha256(capture).hexdigest(),
            "png": base64.b64encode(capture).decode("ascii")}


def _mapped_window(display):
    window = display.find(TITLE)
    return window if window is not None and display.dimensions(window) is not None else None


def _memory_high_water(process):
    status = Path(f"/proc/{process.pid}/status").read_text()
    reported = next(line for line in status.splitlines() if line.startswith("VmHWM:"))
    count, unit = reported.split()[1:]
    require(unit == "kB", "Unexpected Linux memory unit")
    return int(count)


def _trial(root, environment, user, runtime, display, data, label, index, available):
    name = f"window-{label}-{index}"
    constrained = label == "constrained"
    expected_cpus = {min(available)} if constrained else available
    command = [runtime / "dotnet", root / "app/LinuxWindowProbe.dll"]
    if constrained:
        command = ["/usr/bin/taskset", "--cpu-list", str(min(available)), *command]
        environment = dict(environment, DOTNET_GCHeapHardLimit=f"{GC_LIMIT:X}")
    began = time.monotonic()
    with data.open("rb") as standard_input, _process(command, root, name, environment,
                                                    stdin=standard_input, **user) as app:
        window = _wait_for(lambda: _mapped_window(display), "mapped native window", app)
        mapped_ms = round((time.monotonic() - began) * 1000, 1)
        require(os.sched_getaffinity(app.pid) == expected_cpus, "Window CPU affinity does not match the profile")
        log = root / (name + ".out")
        first = _wait_for(lambda: _frame(display, window, (560, 220), log), "first visible terminal frame", app)
        first_ms = round((time.monotonic() - began) * 1000, 1)
        display.resize(window, 770, 310)
        second = _wait_for(lambda: _frame(display, window, (770, 310), log), "post-resize X11 frame", app)
        require(first["Columns"] < second["Columns"] and first["Rows"] < second["Rows"],
                "X11 resize did not grow the AL terminal grid")
        if constrained:
            require(first["logicalProcessors"] == 1 and first["gcAvailableBytes"] == GC_LIMIT,
                    "Runtime did not apply one-CPU affinity and the configured managed heap limit")
        rss_kib = _memory_high_water(app)
        app.send_signal(signal.SIGTERM)
        require(app.wait(timeout=5) == 0, "Avalonia window failed its graceful shutdown")
    require(display.find(TITLE) is None, "Window remained mapped after the app stopped")
    return {"profile": label, "trial": index, "mapped_ms": mapped_ms, "visible_ms": first_ms,
            "rss_high_water_kib_at_resize": rss_kib, "runtime_logical_processors": first["logicalProcessors"],
            "runtime_gc_available_bytes": first["gcAvailableBytes"], "frames": [first, second]}


def _summarize(values):
    n = len(values)
    p95 = statistics.quantiles(values, n=20, method="inclusive")[-1] if n > 1 else values[0]
    return {"n": n, "min": min(values), "median": round(statistics.median(values), 2),
            "p95": round(p95, 2), "max": max(values)}


def _exercise(root, user, benchmark_trials):
    version = verify_and_extract(root / "archives", root / "x11")
    runtime = root / "dotnet"
    runtime_archive = root / "dotnet-runtime.tar.gz"
    require(hashlib.sha512(runtime_archive.read_bytes()).hexdigest() == RUNTIME_SHA512, "Pinned runtime digest changed")
    core = root / "app/Devolutions.Terminal.Core.dll"
    require(hashlib.sha256(core.read_bytes()).hexdigest() == CORE_SHA256, "Pinned AL terminal core digest changed")
    with tarfile.open(runtime_archive) as bundle:
        bundle.extractall(runtime, filter="data")
    home = root / "home"
    home.mkdir()
    os.chown(home, user["user"], user["group"])
    authority = root / "Xauthority"
    authority.touch(mode=0o600)
    run("/usr/bin/xauth", "-f", str(authority), "add", ADDRESS, "MIT-MAGIC-COOKIE-1", secrets.token_hex(16))
    os.chown(authority, user["user"], user["group"])
    os.environ["XAUTHORITY"] = str(authority)
    library = root / "x11/usr/lib/x86_64-linux-gnu"
    environment = {
        "DISPLAY": ADDRESS, "XAUTHORITY": str(authority), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
        "HOME": str(home), "TMPDIR": str(home), "DOTNET_ROOT": str(runtime), "DOTNET_CLI_HOME": str(home),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_EnableDiagnostics": "0", "XDG_RUNTIME_DIR": str(home),
        "LD_LIBRARY_PATH": f"{library}:{root / 'x11/lib/x86_64-linux-gnu'}:{root / 'app'}",
    }
    xvfb = root / "x11/usr/bin/Xvfb"
    command = [xvfb, ADDRESS, "-auth", authority, "-screen", "0", "960x540x24", "-nolisten", "tcp",
               "-extension", "GLX", "-noreset"]
    profiles = ("default", "constrained") if benchmark_trials else ("default",)
    capture_frames = []
    trials = {label: [] for label in profiles}
    available = os.sched_getaffinity(0)
    xvfb_began = time.monotonic()
    with _xkb_program(root), _process(command, root, "xvfb", environment, stdin=subprocess.DEVNULL) as server:
        _wait_for(lambda: True if Path("/tmp/.X11-unix/X77").is_socket() else None, "Xvfb socket", server)
        with closing(_wait_for(_open_display, "authenticated X11", server)) as display:
            xvfb_ms = round((time.monotonic() - xvfb_began) * 1000, 1)
            require(len(run("/usr/bin/ss", "-ltnH").splitlines()) == 0, "Unexpected TCP listeners in the display namespace")
            output = _shell_pty(environment, user)
            data = root / "pty-output"
            data.write_bytes(output)
            for index in range(1, (benchmark_trials or 1) + 1):
                for label in profiles:
                    sample = _trial(root, environment, user, runtime, display, data, label, index, available)
                    for frame in sample["frames"]:
                        image = frame.pop("png")
                        if index == 1:
                            capture_frames.append({"profile": label, **frame, "png": image})
                    trials[label].append(sample)
            require(not run("/usr/bin/ss", "-ltnH").strip(), "Unexpected TCP listener during the fixture")
    require(not Path("/tmp/.X11-unix/X77").exists(), "Private Xvfb left a display socket")
    report = {"result": "passed", "display": "private Xvfb", "xvfb_version": version, "wayland": False,
              "tcp_listeners": 0, "shell_pty_bytes": len(output), "render_path": "AL TerminalScreen / TerminalPainter / Avalonia X11",
              "xvfb_setup_to_authenticated_display_ms": xvfb_ms, "frames": capture_frames,
              "startup_to_visible_ms": trials["default"][0]["visible_ms"], "window_removed": True, "socket_removed": True}
    if benchmark_trials:
        metrics = ("mapped_ms", "visible_ms", "rss_high_water_kib_at_resize")
        summary = {label: {metric: _summarize([trial[metric] for trial in samples]) for metric in metrics}
                   for label, samples in trials.items()}
        cpu = next(line.partition(":")[2].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                   if line.startswith("model name"))
        hashes = [{sample["frames"][index]["sha256"] for samples in trials.values() for sample in samples} for index in (0, 1)]
        report["benchmark"] = {
            "order": "default, constrained, repeated", "cache": "shared Xvfb and warm files; filesystem cache not flushed",
            "platform": "WSL2 Linux guest" if "microsoft" in platform.release().lower() else "Linux",
            "kernel": platform.release(), "machine": platform.machine(), "cpu": cpu,
            "default_allowed_logical_cpus": sorted(available), "constrained_cpu": min(available),
            "constrained_managed_gc_heap_limit_bytes": GC_LIMIT,
            "p95": "linear interpolation between observed order statistics",
            "rss_scope": "Linux VmHWM for the managed app process through the second captured frame",
            "identical_pixel_captures_across_profiles": all(len(values) == 1 for values in hashes),
            "summary": summary, "trials": trials,
        }
    return report


def guest(root, benchmark_trials, uid=None):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    account = pwd.getpwnam("lab") if uid is None else pwd.getpwuid(uid)
    require(account.pw_uid > 0, "Use an unprivileged user for the shell and window")
    user = {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}
    try:
        return _exercise(root, user, benchmark_trials)
    except BaseException:
        logs = [root / "xvfb.err", *sorted(root.glob("window-*.err"), key=lambda path: path.stat().st_mtime)[-1:]]
        for log in logs:
            if log.is_file():
                print(f"{log.name}: {log.read_text(errors='replace')[-3500:]}", file=sys.stderr)
        raise
