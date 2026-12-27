"""Transfer the built window probe to private WSL and retain actual X11 images."""

import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import zipfile

from archive import FILES


BOOTSTRAP = """
import io, json, os, pathlib, shutil, socket, subprocess, sys, tempfile, zipfile
if os.geteuid() != 0 or os.getpid() != 1 or os.environ.get('WSL_DISTRO_NAME') != 'AL-Platform-Lab':
    raise SystemExit('Expected private lab WSL with its own PID namespace')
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
        result = guest(root, int(sys.argv[1]))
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
        for path in args.publish.iterdir():
            if path.is_file() and path.suffix in (".dll", ".so", ".json"):
                output.write(path, "app/" + path.name)
        for name in FILES:
            output.write(args.archive_dir / name, "archives/" + name)
        for name in ("archive.py", "guest.py", "x11.py"):
            output.write(Path(__file__).with_name(name), name)
    return packet.getvalue(), selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", type=Path, required=True)
    parser.add_argument("--render-bundle", type=Path, required=True)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New report and captures directory")
    parser.add_argument("--benchmark-trials", type=int, default=0, choices=range(0, 21),
                        metavar="0..20", help="Fresh starts per interleaved profile; zero runs one baseline")
    args = parser.parse_args()
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("Choose a new directory within the resolved lab build directory")
    packet, selected = _transfer(args)
    proxy = ["rtk", "proxy"] if shutil.which("rtk") else []
    command = [*proxy, "wsl.exe", "--distribution", "AL-Platform-Lab", "--user", "root", "--cd", "/",
               "--exec", "/usr/bin/unshare", "--net", "--mount", "--propagation", "private", "--pid",
               "--fork", "--mount-proc", "--kill-child", "/usr/bin/python3", "-B", "-c", BOOTSTRAP,
               str(args.benchmark_trials)]
    result = subprocess.run(command, input=packet, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    report = json.loads(result.stdout)
    args.output.mkdir()
    for index, frame in enumerate(report["frames"], start=1):
        data = base64.b64decode(frame.pop("png"), validate=True)
        if hashlib.sha256(data).hexdigest() != frame["sha256"]:
            raise RuntimeError("Captured X11 PNG digest did not match")
        filename = f"x11-window-{index}.png"
        (args.output / filename).write_bytes(data)
        frame["capture"] = filename
    report["dependencies_identical_to_cpu_probe"] = selected
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(args.output / "report.json")


if __name__ == "__main__":
    main()
