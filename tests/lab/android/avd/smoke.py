"""Boot, verify and dispose of one headless Android 36 profile on Windows."""

import argparse
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time

from job import Job, fixed_drive


IMAGE = "system-images;android-36;google_apis;x86_64"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def ports(adb_port, console):
    if not 5554 <= console <= 5682 or console % 2:
        raise ValueError("The console port must be even and in 5554..5682")
    if not 1024 <= adb_port <= 65535 or adb_port in (5037, console, console + 1):
        raise ValueError("Use a separate ADB server port other than 5037 or the emulator pair")
    return adb_port, console, console + 1


def require_free(selected):
    with ExitStack() as stack:
        for port in selected:
            families = [(socket.AF_INET, "0.0.0.0")]
            if socket.has_ipv6:
                families.append((socket.AF_INET6, "::"))
            for family, address in families:
                probe = stack.enter_context(socket.socket(family))
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                if family == socket.AF_INET6:
                    probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                try:
                    probe.bind((address, port))
                except OSError as error:
                    raise ValueError(f"Selected port {port} is unavailable") from error


def output_path(path):
    path = Path(path).absolute()
    parent = path.parent.resolve(strict=True)
    build = Path(parent.anchor) / "Build"
    inside_source = parent.is_relative_to(Path(__file__).resolve().parents[4])
    inside_checkout = any((directory / ".git").exists() for directory in (parent, *parent.parents))
    if (path.exists() or path.is_symlink() or parent != path.parent or not parent.is_dir()
            or inside_source or inside_checkout
            or not parent.is_relative_to(build) or len(parent.relative_to(build).parts) < 2
            or not parent.drive or parent.drive.casefold() == "c:" or not fixed_drive(parent.anchor)):
        raise ValueError("Use a new private run directory under the resolved non-system build drive job")
    return parent / path.name


def preflight(args):
    selected = ports(args.adb_port, args.console_port)
    if not 20 <= args.boot_timeout <= 300:
        raise ValueError("Boot timeout must be 20..300 seconds")
    output = output_path(args.output)
    sdk = args.sdk.resolve(strict=True)
    java = args.java_home.resolve(strict=True)
    image = sdk.joinpath(*IMAGE.split(";"), "source.properties")
    needed = {"adb": sdk / "platform-tools/adb.exe", "emulator": sdk / "emulator/emulator.exe",
              "avdmanager": sdk / "cmdline-tools/latest/lib/avdmanager-classpath.jar", "java": java / "bin/java.exe"}
    for label, path in {**needed, "API 36 Google APIs x86_64 image": image}.items():
        if not path.is_file():
            raise ValueError(f"Missing installed {label}")
    properties = dict(line.split("=", 1) for line in image.read_text(encoding="utf-8-sig").splitlines() if "=" in line)
    if (properties.get("AndroidVersion.ApiLevel"), properties.get("SystemImage.TagId"),
            properties.get("SystemImage.Abi")) != ("36", "google_apis", "x86_64"):
        raise ValueError("Unexpected Android SDK image metadata")
    require_free(selected)
    return {"output": str(output), "sdk": str(sdk), "java_home": str(java), "ports": selected,
            "timeout": args.boot_timeout, "image_revision": properties.get("Pkg.Revision"),
            **{name: str(path) for name, path in needed.items()}}


def _environment(plan, profile):
    android = profile / ".android"
    tmp = profile / "tmp"
    android.mkdir(parents=True)
    tmp.mkdir()
    avds = android / "avd"
    avds.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(("ANDROID_", "ADB_"))
           and key not in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_OPTS", "AVDMANAGER_OPTS")}
    adb_port = plan["ports"][0]
    env.update(ANDROID_HOME=plan["sdk"], ANDROID_SDK_ROOT=plan["sdk"], ANDROID_SDK_HOME=str(profile),
               ANDROID_USER_HOME=str(android), ANDROID_EMULATOR_HOME=str(android), ANDROID_AVD_HOME=str(avds),
               USERPROFILE=str(profile), JAVA_HOME=plan["java_home"], TEMP=str(tmp), TMP=str(tmp),
               ANDROID_ADB_SERVER_PORT=str(adb_port), ADB_SERVER_SOCKET=f"tcp:127.0.0.1:{adb_port}",
               ADB_VENDOR_KEYS=str(android / "adbkey"), ADB_MDNS_AUTO_CONNECT="0", ADB_MDNS="0", ADB_USB="0")
    return env, android, avds, tmp


def _prefix():
    rtk = shutil.which("rtk")
    return [rtk, "proxy"] if rtk else []


def _listeners(selected):
    literal = ",".join(map(str, selected))
    query = ("$ErrorActionPreference='Stop'; ConvertTo-Json -Compress -InputObject "
             f"@(Get-NetTCPConnection -State Listen | Where-Object {{ $_.LocalPort -in @({literal}) }} "
             "| Select-Object LocalAddress,LocalPort,OwningProcess)")
    result = subprocess.run([*_prefix(), "pwsh", "-NoProfile", "-Command", query], check=True,
                            capture_output=True, timeout=8, creationflags=HIDDEN)
    return json.loads(result.stdout)


def _owned_listeners(job_name, selected):
    rows = _listeners(selected)
    if rows:
        with closing(Job(job_name)) as job:
            if any(row["LocalAddress"] not in LOOPBACK or not job.owns(row["OwningProcess"]) for row in rows):
                raise RuntimeError("Selected port has a foreign or non-loopback listener")
    return {row["LocalPort"] for row in rows}


def _run_guest(plan):
    output = Path(plan["output"])
    profile = output / "profile"
    env, android, avds, tmp = _environment(plan, profile)
    adb_port, console, emulator_adb = plan["ports"]
    name = plan["name"]
    expected_serial = f"emulator-{console}"
    target_endpoint = f"127.0.0.1:{emulator_adb}"
    job = plan["job"]
    prefix = _prefix()

    def run(*command, **kwargs):
        return subprocess.run([*prefix, *map(str, command)], env=env, cwd=profile, creationflags=HIDDEN, **kwargs)

    def adb(*arguments, serial=None):
        expected = plan["ports"] if serial or arguments[0] == "connect" else (adb_port,)
        if _owned_listeners(job, expected) != set(expected):
            raise RuntimeError("A private Android listener stopped")
        target = ["-s", serial] if serial else []
        result = run(plan["adb"], "-H", "127.0.0.1", "-P", adb_port, *target, *arguments,
                     capture_output=True, timeout=8, check=True)
        return result.stdout.decode("utf-8").strip()

    def start(log, *command, environment=env):
        with (output / (log + ".out")).open("xb") as stdout, (output / (log + ".err")).open("xb") as stderr:
            return subprocess.Popen([*prefix, *map(str, command)], env=environment, cwd=profile,
                                    stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, creationflags=HIDDEN)

    with (output / "avdmanager.log").open("xb") as log:
        tools_dir = Path(plan["avdmanager"]).parent.parent
        run(plan["java"], f"-Duser.home={profile}", f"-Djava.io.tmpdir={tmp}",
            f"-Dcom.android.sdkmanager.toolsdir={tools_dir}", "-classpath", plan["avdmanager"],
            "com.android.sdklib.tool.AvdManagerCli", "create", "avd", "--name", name, "--package", IMAGE,
            "--device", "pixel_7", input=b"no\n", stdout=log, stderr=subprocess.STDOUT, timeout=45, check=True)
    config = avds / (name + ".avd") / "config.ini"
    text = config.read_text(encoding="utf-8")
    text = re.sub(r"(?m)^disk\.dataPartition\.size=.*(?:\r?\n|$)", "", text)
    config.write_text(text.rstrip() + "\ndisk.dataPartition.size=2147483648\n", encoding="utf-8")
    run(plan["adb"], "-H", "127.0.0.1", "-P", adb_port, "keygen", android / "adbkey",
        capture_output=True, timeout=10, check=True)
    if not (android / "adbkey").is_file() or not (android / "adbkey.pub").is_file():
        raise RuntimeError("Dedicated ADB key generation did not complete")
    require_free(plan["ports"])

    # Disable USB and background emulator scans on the private server. Use only the selected emulator pair.
    server_env = dict(env, ADB_EMU="0", ADB_LOCAL_TRANSPORT_MAX_PORT="0", ADB_REJECT_KILL_SERVER="1")
    server = start("adb", plan["adb"], "-L", f"tcp:{adb_port}", "nodaemon", "server", environment=server_env)
    deadline = time.monotonic() + 10
    while adb_port not in _owned_listeners(job, (adb_port,)):
        if server.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("Private ADB server did not start listening")
        time.sleep(0.25)

    began = time.monotonic()
    guest = start("emulator", plan["emulator"], "-avd", name, "-port", console, "-no-window", "-no-audio",
                  "-no-snapshot", "-no-boot-anim", "-accel", "on", "-gpu", "swiftshader", "-memory", "2048", "-cores", "2")
    deadline = began + plan["timeout"]
    next_connect = began
    while time.monotonic() < deadline:
        if guest.poll() is not None:
            raise RuntimeError("Headless emulator exited before boot")
        if _owned_listeners(job, (console, emulator_adb)) != {console, emulator_adb}:
            time.sleep(1)
            continue
        rows = [line.split() for line in adb("devices").splitlines()[1:] if line.strip()]
        known = {expected_serial, target_endpoint}
        if any(row[0] not in known for row in rows):
            raise RuntimeError("Private ADB server discovered a device outside this run")
        online = {row[0] for row in rows if row[1:] == ["device"]}
        serial = expected_serial if expected_serial in online else target_endpoint
        if serial in online:
            observed = adb("emu", "avd", "name", serial=expected_serial).splitlines()[0].strip()
            if observed != name:
                raise RuntimeError("Emulator console did not identify this run's AVD")
            if adb("shell", "getprop", "sys.boot_completed", serial=serial) == "1":
                api = adb("shell", "getprop", "ro.build.version.sdk", serial=serial)
                if api != "36":
                    raise RuntimeError("Booted guest did not report API 36")
                return {"outcome": "passed", "avd": name, "serial": serial, "adb_port": adb_port,
                        "console_port": console, "android_api": int(api), "boot_seconds": round(time.monotonic() - began, 2),
                        "image": IMAGE, "image_revision": plan["image_revision"], "owned_loopback_listeners": True}
        elif not rows and time.monotonic() >= next_connect:
            adb("connect", target_endpoint)
            next_connect = time.monotonic() + 3
        time.sleep(1)
    raise TimeoutError("Headless emulator did not boot within the configured timeout")


def _delete_profile(output):
    profile = output / "profile"
    if profile.resolve(strict=True) != profile or output.resolve(strict=True) != output:
        raise RuntimeError("Private profile no longer resolves inside this run")
    for folder, directories, files in os.walk(profile, followlinks=False):
        for name in (*directories, *files):
            entry = Path(folder) / name
            if entry.is_symlink() or entry.is_junction():
                raise RuntimeError("Unexpected link inside private profile; retained for inspection")
    shutil.rmtree(profile)


def smoke(plan):
    token = secrets.token_hex(5)
    plan.update(name=f"AL_Test_{token}", job=f"Local\\AL-Android-Smoke-{secrets.token_hex(16)}")
    output = Path(plan["output"])
    output.mkdir()
    report = {"outcome": "failed", "avd": plan["name"], "profile_removed": False}
    try:
        with closing(Job(plan["job"], owner=True)) as job, (output / "supervisor.err").open("xb") as errors:
            with subprocess.Popen([sys.executable, "-B", __file__, "--worker"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=errors, creationflags=HIDDEN) as worker:
                try:
                    job.assign(worker.pid)
                    stdout, _ = worker.communicate(json.dumps(plan).encode("ascii"), timeout=plan["timeout"] + 100)
                    if worker.returncode != 0:
                        raise RuntimeError("AVD smoke failed; see retained supervisor and SDK logs")
                    report.update(json.loads(stdout))
                finally:
                    job.stop()
            if _listeners(plan["ports"]):
                raise RuntimeError("A selected port still has a listener; retaining the run profile")
        _delete_profile(output)
        report["profile_removed"] = True
    except Exception as error:
        report.update(outcome="failed", error=str(error))
        raise
    finally:
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(output / "report.json")


def main():
    if sys.argv[1:] == ["--worker"]:
        print(json.dumps(_run_guest(json.load(sys.stdin))))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New directory under the build-drive job")
    parser.add_argument("--adb-port", type=int, required=True)
    parser.add_argument("--console-port", type=int, required=True)
    parser.add_argument("--boot-timeout", type=int, default=180)
    parser.add_argument("--preflight", action="store_true", help="Check paths and reserve/release test ports without SDK processes")
    args = parser.parse_args()
    if os.name != "nt" or sys.version_info < (3, 12):
        parser.error("Use Windows and Python 3.12+")
    try:
        plan = preflight(args)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.preflight:
        print(json.dumps({"outcome": "preflight-passed", "ports": plan["ports"], "image": IMAGE}))
    else:
        smoke(plan)


if __name__ == "__main__":
    main()
