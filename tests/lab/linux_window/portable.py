"""Run the packaged X11 fixture on an Ubuntu Linux x86_64 host or VM."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys


NAMESPACES = ["/usr/bin/unshare", "--net", "--mount", "--propagation", "private", "--pid",
              "--fork", "--mount-proc", "--kill-child"]


def save_evidence(result, output, evidence):
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    report = json.loads(result.stdout)
    output.mkdir()
    for index, frame in enumerate(report["frames"], start=1):
        data = base64.b64decode(frame.pop("png"), validate=True)
        if hashlib.sha256(data).hexdigest() != frame["sha256"]:
            raise RuntimeError("Captured X11 PNG digest did not match")
        filename = f"x11-window-{index}.png"
        (output / filename).write_bytes(data)
        frame["capture"] = filename
    report.update(evidence)
    destination = output / "report.json"
    destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New evidence directory outside the extracted bundle")
    parser.add_argument("--uid", type=int, help="Existing non-root UID used only if launched as root")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    output = args.output.resolve()
    if sys.platform != "linux" or platform.machine() != "x86_64" or sys.version_info < (3, 12):
        parser.error("The bundle requires x86_64 Linux and Python 3.12+")
    if output.exists() or not output.parent.is_dir() or output.is_relative_to(source):
        parser.error("Choose a new report directory outside the extracted bundle")
    uid = os.getuid() if os.getuid() else args.uid
    if uid is None or uid <= 0 or (args.uid is not None and os.getuid() != 0):
        parser.error("Run as a regular user with sudo access, or supply an existing non-root UID when already root")
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    bootstrap = (source / "bootstrap.py").read_bytes()
    payload = (source / "payload.zip").read_bytes()
    if (hashlib.sha256(bootstrap).hexdigest() != manifest["bootstrap_sha256"]
            or hashlib.sha256(payload).hexdigest() != manifest["payload_sha256"]):
        raise RuntimeError("Offline bundle digest mismatch")
    command = [*NAMESPACES, "/usr/bin/python3", "-B", "-c", bootstrap.decode("utf-8"), "0", "portable", str(uid)]
    if os.getuid() != 0:
        subprocess.run(["sudo", "-v"], check=True, timeout=60)
        command = ["sudo", "-n", "--", *command]
    result = subprocess.run(command, cwd="/", input=payload, capture_output=True, timeout=120)
    save_evidence(result, output, manifest)


if __name__ == "__main__":
    main()
