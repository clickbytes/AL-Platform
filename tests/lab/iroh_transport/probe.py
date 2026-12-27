"""Exercise a pinned Iroh file or stream transport in the isolated WSL lab."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


RELEASES = {
    "sendme": ("0.37.3", "bf0abcf4e4317498ed14eb304bac948ccea0446a2bb8cd725012ad80fa5268fb"),
    "dumbpipe": ("0.40.4", "579cca9f0a52fe5ffff4e5872afa70c5d7c35f9400e271d5fdfc2f2eb0799d46"),
}
BOOTSTRAP = """
import base64, json, sys, types
packet = json.load(sys.stdin)
network = types.ModuleType("private_network")
exec(compile(packet["network"], "ssh_transport/guest.py", "exec"), network.__dict__)
guest = {}
exec(compile(packet["fixture"], "iroh_transport/guest.py", "exec"), guest)
transfer = guest["transfer"]
if packet["tool"] == "dumbpipe":
    stream = {}
    exec(compile(packet["stream"], "iroh_transport/status_stream.py", "exec"), stream)
    def transfer(network, topology, root, binary):
        return stream["transfer"](network, topology, root, binary, guest, packet["stream"])
report = guest["exercise"](base64.b64decode(packet["archive"], validate=True), network,
                           packet["tool"], packet["version"], transfer)
print(json.dumps(report))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tool", choices=RELEASES, default="sendme", help="File retrieval or live state stream")
    parser.add_argument("--archive", required=True, type=Path, help="Official pinned Linux x86_64 archive")
    parser.add_argument("--report", required=True, type=Path, help="New private JSON file")
    args = parser.parse_args()
    if args.report.exists() or not args.report.parent.is_dir():
        parser.error("Choose a new report file in an existing private directory")
    archive = args.archive.read_bytes()
    version, archive_sha256 = RELEASES[args.tool]
    if hashlib.sha256(archive).hexdigest() != archive_sha256:
        parser.error("Archive does not match the pinned release digest")
    here = Path(__file__).parent
    packet = {
        "network": (here.parent / "ssh_transport" / "guest.py").read_text(encoding="utf-8"),
        "fixture": (here / "guest.py").read_text(encoding="utf-8"),
        "archive": base64.b64encode(archive).decode("ascii"),
        "version": version, "tool": args.tool,
    }
    if args.tool == "dumbpipe":
        packet["stream"] = (here / "status_stream.py").read_text(encoding="utf-8")
    prefix = ["rtk", "proxy"] if shutil.which("rtk") else []
    command = [*prefix, "wsl.exe", "--distribution", "AL-Platform-Lab", "--user", "root", "--cd", "/tmp",
               "--exec", "/usr/bin/unshare", "--net", "--mount", "--propagation", "private", "--pid",
               "--fork", "--mount-proc", "--kill-child", "/usr/bin/python3", "-B", "-c", BOOTSTRAP]
    result = subprocess.run(command, input=json.dumps(packet).encode("ascii"), capture_output=True, timeout=100)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    report = json.loads(result.stdout)
    report.update(release="v" + version, archiveSha256=archive_sha256)
    with args.report.open("x", encoding="utf-8") as file:
        file.write(json.dumps(report, indent=2) + "\n")
    print(args.report)


if __name__ == "__main__":
    main()
