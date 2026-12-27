"""Preflight the local Windows guest, optionally run the pinned desktop probe once."""

import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import uuid
import zipfile

from owned_job import run


PIN = "23d64a6a8f639f35eb7702becba25c8db8062afb"
ARCHIVE_SHA256 = "571c978499ce43d582e4cdd5965d0cbc8949043e74541cfc9bbd8842a8432d22"
JOB_SUFFIX = ("build", "al-platform", "windows-vm", "other")
RUN_ID = re.compile(r"[a-f0-9]{32}")


def inventory():
    if os.name != "nt":
        return {}
    script = r"""
$ErrorActionPreference='Stop'
$os=Get-CimInstance Win32_OperatingSystem
$cs=Get-CimInstance Win32_ComputerSystem
$uuid=(Get-CimInstance Win32_ComputerSystemProduct).UUID
$user=[Security.Principal.WindowsIdentity]::GetCurrent()
@{build=[int]$os.BuildNumber; workStation=($os.ProductType -eq 1); win11=($os.Caption -match 'Windows 11');
  x64=([Environment]::Is64BitOperatingSystem -and $env:PROCESSOR_ARCHITECTURE -eq 'AMD64');
  maker=$cs.Manufacturer; model=$cs.Model; vmUUID=$uuid; sid=$user.User.Value;
  labAccount=($user.Name -ieq ($env:COMPUTERNAME+'\ALProbe'));
  interactive=[Environment]::UserInteractive; session=[Diagnostics.Process]::GetCurrentProcess().SessionId
} | ConvertTo-Json -Compress
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    output = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    data = json.loads(output.stdout)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WTSGetActiveConsoleSessionId.restype = ctypes.c_uint32
    data["consoleSession"] = kernel.WTSGetActiveConsoleSessionId()
    return data


def guest_denial(data):
    if not (data.get("workStation") and data.get("win11") and data.get("x64") and data.get("build", 0) >= 22000):
        return "requires_windows_11_x64_workstation"
    if (str(data.get("maker", "")).lower(), str(data.get("model", "")).lower()) != (
            "microsoft corporation", "virtual machine"):
        return "requires_hyperv_guest_hardware"
    try:
        hardware = uuid.UUID(data["vmUUID"])
    except (ValueError, KeyError, TypeError):
        return "guest_hardware_identity_missing"
    if hardware.int in (0, (1 << 128) - 1):
        return "guest_hardware_identity_missing"
    if not data.get("labAccount") or not data.get("sid"):
        return "requires_guest_local_alprobe_account"
    if (not data.get("interactive") or data.get("session") in (None, 0)
            or data["session"] != data.get("consoleSession")):
        return "requires_interactive_guest_console"
    return None


def permit_denial(data, permit, run_id, now):
    if (not isinstance(permit, dict) or not RUN_ID.fullmatch(run_id)
            or permit.get("run") != run_id or permit.get("probe") != "desktop"
            or permit.get("commit") != PIN or permit.get("archiveSha256") != ARCHIVE_SHA256):
        return "permit_binding_mismatch"
    if (str(permit.get("vmUUID", "")).casefold() != data["vmUUID"].casefold()
            or permit.get("sid") != data["sid"] or permit.get("offlineGuestConsole") is not True):
        return "permit_guest_or_session_mismatch"
    try:
        expires = datetime.fromisoformat(permit["expiresUtc"])
        seconds = (expires - now).total_seconds()
    except (ValueError, KeyError, TypeError):
        return "permit_time_invalid"
    if not 0 < seconds <= 900:
        return "permit_expired_or_too_long"
    return None


def reject(reason):
    print(json.dumps({"state": "denied", "reason": reason, "desktopStarted": False}))
    return 2


def local_path(path):
    resolved = path.resolve(strict=True)
    if (not path.is_absolute() or path != resolved or not re.fullmatch(r"[a-zA-Z]:", path.drive)
            or ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3):
        raise ValueError("Expected a fixed guest-local path")
    for item in (path, *path.parents):
        if item.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Unexpected reparse point")
    return resolved


def permits(run_id):
    return Path(os.environ["ProgramData"]) / "AL-Platform-Lab/windows-vm/permits" / (run_id + ".json")


def shell_summary(report):
    rows = report["Shells"]
    if (report.get("Passed") is not True or report.get("Error") is not None or len(rows) != 2
            or {row["Shell"] for row in rows} != {"powershell", "cmd"}):
        raise ValueError("Desktop did not verify both synthetic shells")
    generation = {uuid.UUID(row["Generation"]) for row in rows}
    sessions = {uuid.UUID(row["Session"]) for row in rows}
    if (len(generation) != 1 or len(sessions) != 2 or any(value.int == 0 for value in generation | sessions)):
        raise ValueError("Desktop report did not verify the required host and session identities")
    return {"shells": ["powershell", "cmd"], "hostGeneration": str(generation.pop()),
            "sessionIds": sorted(map(str, sessions))}


def run_probe(archive, job_root, run_id, marker):
    root = local_path(job_root)
    if tuple(part.lower() for part in root.parts[1:]) != JOB_SUFFIX or root.drive.lower() == os.environ["SystemDrive"].lower():
        raise ValueError("Choose the dedicated build-drive job in the guest")
    archive = local_path(archive)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ARCHIVE_SHA256:
            raise ValueError("Archive differs from the pinned delivery")
        target = root / ("run-" + run_id)
        target.mkdir()
        # On Windows rename to an existing target fails. Each enrollment can start at most one probe.
        consumed = marker.with_suffix(".consumed")
        marker.rename(consumed)
        stage = target / "work"
        stage.mkdir()
        with zipfile.ZipFile(stream) as package:
            package.extractall(stage)
    work_profile = stage / "profile"
    local = work_profile / "AppData/Local"
    roaming = work_profile / "AppData/Roaming"
    temp = stage / "tmp"
    for folder in (local, roaming, temp):
        folder.mkdir(parents=True)
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("AL_")}
    environment.update(TEMP=str(temp), TMP=str(temp), USERPROFILE=str(work_profile),
                       LOCALAPPDATA=str(local), APPDATA=str(roaming))
    raw = stage / "desktop-report.json"
    app = stage / "app"
    try:
        # Recheck the claimed marker and active console after extraction, immediately before dispatch.
        current = inventory()
        if guest_denial(current) or permit_denial(current, json.loads(consumed.read_text(encoding="utf-8-sig")),
                                                  run_id, datetime.now(timezone.utc)):
            raise RuntimeError("The guest permit or console changed before launch")
        code = run([str(app / "AL.Desktop.exe"), "--probe", str(raw)], app, environment)
        if code != 0:
            raise RuntimeError("Desktop probe exited unsuccessfully")
        result = dict(state="passed", run=run_id, componentCommit=PIN, desktopExit=code,
                      **shell_summary(json.loads(raw.read_text(encoding="utf-8-sig"))))
    except BaseException:
        (target / "result.json").write_text(json.dumps({"state": "failed", "run": run_id, "componentCommit": PIN}))
        raise
    (target / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if stage.parent != target or stage.name != "work" or target.parent != root:
        raise RuntimeError("Unexpected staging directory")
    shutil.rmtree(stage)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", help="32 lowercase hexadecimal characters from a guest-only one-time permit")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--job-root", type=Path)
    args = parser.parse_args()
    try:
        data = inventory()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        return reject("guest_inventory_unavailable")
    reason = guest_denial(data)
    if reason:
        return reject(reason)
    if not args.run_id or not RUN_ID.fullmatch(args.run_id):
        return reject("requires_guest_run_id")
    try:
        marker = local_path(permits(args.run_id))
        permit = json.loads(marker.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return reject("guest_permit_unavailable")
    reason = permit_denial(data, permit, args.run_id, datetime.now(timezone.utc))
    if reason:
        return reject(reason)
    if not args.run:
        print(json.dumps({"state": "eligible", "desktopStarted": False, "componentCommit": PIN}))
        return 0
    if not args.archive or not args.job_root:
        return reject("requires_pinned_archive_and_guest_job_root")
    result = run_probe(args.archive, args.job_root, args.run_id, marker)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
