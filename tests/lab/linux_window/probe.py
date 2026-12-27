"""Transfer the built window probe to private WSL and retain actual X11 images."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import zipfile

from archive import FILES
from portable import NAMESPACES, save_evidence


CORE_PACKAGE_SHA256 = "5f1ae5767013c4681a79d87225b04cf1c01fff8f2de47d3977e19a302b219de4"
NOTICE_NAMES = ("license", "notice", "third-party-notices", "thirdpartynotices", "copyright", "copying")


BOOTSTRAP = """
import io, json, os, pathlib, socket, subprocess, sys, tempfile, zipfile
mode = sys.argv[2]
if os.geteuid() != 0 or os.getpid() != 1:
    raise SystemExit('Expected a privileged bootstrap in its own PID namespace')
if mode == 'wsl' and os.environ.get('WSL_DISTRO_NAME') != 'AL-Platform-Lab':
    raise SystemExit('Expected the dedicated WSL lab distribution')
if mode not in ('wsl', 'portable'):
    raise SystemExit('Unexpected fixture mode')
if [name for _, name in socket.if_nameindex()] != ['lo']:
    raise SystemExit('Expected loopback-only outer network namespace')
root_mount = next(line for line in pathlib.Path('/proc/self/mountinfo').read_text().splitlines() if line.split()[4] == '/')
if any(flag.startswith(('shared:', 'master:')) for flag in root_mount.partition(' - ')[0].split()[6:]):
    raise SystemExit('Expected private mount propagation')
os.environ.clear()
os.environ.update(PATH='/usr/bin:/bin', LANG='C.UTF-8')
os.umask(0o022)
def command(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, timeout=8)
mounted = []
try:
    for path, options in (('/run', 'size=512m,nodev,nosuid,mode=755'), ('/tmp', 'size=32m,nodev,nosuid,mode=1777')):
        command('/usr/bin/mount', '-t', 'tmpfs', '-o', options, 'tmpfs', path)
        mounted.append(path)
    command('/usr/sbin/ip', 'link', 'set', 'lo', 'up')
    sockets = pathlib.Path('/tmp/.X11-unix')
    sockets.mkdir()
    sockets.chmod(0o1777)
    with tempfile.TemporaryDirectory(prefix='al-linux-window-', dir='/run') as temporary:
        root = pathlib.Path(temporary)
        root.chmod(0o755)
        os.environ.update(HOME=str(root), TMPDIR='/tmp')
        with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as bundle:
            for name in bundle.namelist():
                destination = (root / name).resolve()
                if not destination.is_relative_to(root):
                    raise ValueError('Unsafe fixture archive member')
                destination.parent.mkdir(exist_ok=True, parents=True)
                destination.write_bytes(bundle.read(name))
        sys.path.insert(0, str(root))
        from guest import guest
        result = guest(root, int(sys.argv[1]), int(sys.argv[3]) if mode == 'portable' else None)
    result['guest_directory_removed'] = not root.exists()
finally:
    for path in reversed(mounted):
        command('/usr/bin/umount', path)
result['private_mounts_removed'] = True
print(json.dumps(result))
"""


def _transfer(args):
    packet = io.BytesIO()
    with zipfile.ZipFile(packet, "w", zipfile.ZIP_DEFLATED) as output, zipfile.ZipFile(args.render_bundle) as baseline:
        selected = {}
        for name in ("Avalonia.Base.dll", "SkiaSharp.dll", "libSkiaSharp.so", "Devolutions.Terminal.Core.dll"):
            selected[name] = (args.publish / name).read_bytes() == baseline.read(name)
        output.writestr("dotnet-runtime.tar.gz", baseline.read("dotnet-runtime-10.0.16-linux-x64.tar.gz"))
        configs = {"LinuxWindowProbe.deps.json", "LinuxWindowProbe.runtimeconfig.json"}
        for path in args.publish.iterdir():
            if path.is_file() and (path.suffix in (".dll", ".so") or path.name in configs):
                output.write(path, "app/" + path.name)
        for name in FILES:
            output.write(args.archive_dir / name, "archives/" + name)
        for name in ("archive.py", "guest.py", "x11.py"):
            output.write(Path(__file__).with_name(name), name)
    return packet.getvalue(), selected


def _package_notices(args, target, libraries):
    for package in libraries.values():
        if package["type"] != "package":
            continue
        relative = package["path"]
        directory = args.nuget_packages / relative
        for path in directory.iterdir():
            if path.is_file() and (path.suffix == ".nuspec" or path.name.lower().startswith(NOTICE_NAMES)):
                target.write(path, f"licenses/nuget/{relative}/{path.name}")
    core = args.core_package.read_bytes()
    if hashlib.sha256(core).hexdigest() != CORE_PACKAGE_SHA256:
        raise RuntimeError("The terminal core notice package does not match the pinned AL package")
    with zipfile.ZipFile(io.BytesIO(core)) as source:
        for name in source.namelist():
            leaf = Path(name).name.lower()
            if leaf.endswith(".nuspec") or leaf.startswith(NOTICE_NAMES):
                target.writestr("licenses/nuget/devolutions.terminal.control/2027.1.0/" + name, source.read(name))


def _package(args, payload, selected):
    bootstrap = BOOTSTRAP.encode("utf-8")
    manifest = {
        "bundle_version": 2, "target": "Ubuntu 24.04 x86_64", "dotnet": "10.0.16", "avalonia": "11.3.8",
        "skiasharp": "2.88.9", "tmds_dbus_protocol": "0.21.3", "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "bootstrap_sha256": hashlib.sha256(bootstrap).hexdigest(), "dependencies_identical_to_cpu_probe": selected,
    }
    libraries = json.loads((args.publish / "LinuxWindowProbe.deps.json").read_text(encoding="utf-8"))["libraries"]
    if {key for key in libraries if key.startswith("Tmds.DBus.Protocol/")} != {"Tmds.DBus.Protocol/0.21.3"}:
        raise RuntimeError("Refusing to package a window build with a different D-Bus dependency")
    directory = Path(__file__).resolve().parent
    with zipfile.ZipFile(args.bundle_out, "x", zipfile.ZIP_DEFLATED) as archive:
        archive.write(directory / "portable.py", "run-linux.py")
        archive.write(directory / "OFFLINE.md", "README.md")
        archive.writestr("bootstrap.py", bootstrap)
        archive.writestr("payload.zip", payload, compress_type=zipfile.ZIP_STORED)
        archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
        _package_notices(args, archive, libraries)
    return args.bundle_out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", type=Path, required=True)
    parser.add_argument("--render-bundle", type=Path, required=True)
    parser.add_argument("--archive-dir", type=Path, required=True)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output", type=Path, help="New WSL report and captures directory")
    destination.add_argument("--bundle-out", type=Path, help="New ZIP for an offline Linux run")
    parser.add_argument("--nuget-packages", type=Path, help="Package cache from this publish, for supplied notices")
    parser.add_argument("--core-package", type=Path, help="Pinned Devolutions.Terminal.Control NUPKG, for supplied notices")
    parser.add_argument("--benchmark-trials", type=int, default=0, choices=range(0, 21),
                        metavar="0..20", help="Fresh starts per interleaved profile; zero runs one baseline")
    args = parser.parse_args()
    target = args.output or args.bundle_out
    if target.exists() or not target.parent.is_dir():
        parser.error("Choose a new output path within the resolved lab build directory")
    if args.bundle_out and (not args.nuget_packages or not args.core_package):
        parser.error("Offline bundling requires --nuget-packages and --core-package for supplied notices")
    packet, selected = _transfer(args)
    if args.bundle_out:
        print(_package(args, packet, selected))
        return
    proxy = ["rtk", "proxy"] if shutil.which("rtk") else []
    command = [*proxy, "wsl.exe", "--distribution", "AL-Platform-Lab", "--user", "root", "--cd", "/",
               "--exec", *NAMESPACES, "/usr/bin/python3", "-B", "-c", BOOTSTRAP,
               str(args.benchmark_trials), "wsl"]
    result = subprocess.run(command, input=packet, capture_output=True, timeout=120)
    save_evidence(result, args.output, {"dependencies_identical_to_cpu_probe": selected})


if __name__ == "__main__":
    main()
