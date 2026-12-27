"""Send the account-free OpenSSH fixture and offline package materials to WSL."""

import argparse
import base64
import json
from pathlib import Path
import shutil
import subprocess


ASSETS = ("InRelease", "Packages.xz", "openssh-server.deb", "libwrap0.deb")
BOOTSTRAP = """
import json, sys, types
packet = json.load(sys.stdin)
fixture = {}
if 'wireguard' in packet:
    module = types.ModuleType('wireguard_lab')
    exec(compile(packet['wireguard'], 'ssh_transport/wireguard.py', 'exec'), module.__dict__)
    sys.modules[module.__name__] = module
exec(compile(packet['fixture'], 'ssh_transport/guest.py', 'exec'), fixture)
print(json.dumps(fixture['guest'](packet['assets'], packet['topology'])))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True, help="Private Ubuntu package and index cache")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--topology", choices=("loopback", "veth", "wireguard"), default="loopback")
    parser.add_argument("--wireguard-deb", type=Path, help="Local Ubuntu noble amd64 wireguard-tools archive")
    args = parser.parse_args()
    if args.report.exists() or not args.report.parent.is_dir():
        parser.error("Choose a new report file in the existing private build directory")
    assets = {name: base64.b64encode((args.archive_dir / name).read_bytes()).decode("ascii") for name in ASSETS}
    fixture = Path(__file__).with_name("guest.py").read_text("utf-8")
    packet = {"fixture": fixture, "assets": assets, "topology": args.topology}
    if args.topology == "wireguard":
        if not args.wireguard_deb or not args.wireguard_deb.is_file():
            parser.error("Choose the local wireguard-tools archive for this topology")
        assets["wireguard-tools.deb"] = base64.b64encode(args.wireguard_deb.read_bytes()).decode("ascii")
        packet["wireguard"] = Path(__file__).with_name("wireguard.py").read_text("utf-8")
    elif args.wireguard_deb:
        parser.error("--wireguard-deb applies only to WireGuard")
    payload = json.dumps(packet).encode("ascii")
    proxy = ["rtk", "proxy"] if shutil.which("rtk") else []
    command = [*proxy, "wsl.exe", "--distribution", "AL-Platform-Lab", "--user", "root", "--cd", "/tmp",
               "--exec", "/usr/bin/unshare", "--net", "--mount", "--propagation", "private", "--pid",
               "--fork", "--mount-proc", "--kill-child", "/usr/bin/python3", "-B", "-c", BOOTSTRAP]
    result = subprocess.run(command, input=payload, capture_output=True, timeout=100)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    report = json.loads(result.stdout)
    with args.report.open("x", encoding="utf-8") as output:
        output.write(json.dumps(report, indent=2) + "\n")
    print(args.report)


if __name__ == "__main__":
    main()
