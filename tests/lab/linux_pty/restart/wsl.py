"""Run the PTY restart probe as the private WSL lab user and retain its report."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess


BOOTSTRAP = """
import json, pathlib, runpy, socket, sys, tempfile
if [name for _, name in socket.if_nameindex()] != ['lo']:
    raise SystemExit('Expected private loopback-only WSL network namespace')
sources = json.load(sys.stdin)
with tempfile.TemporaryDirectory(prefix='al-pty-restart-source-') as scratch:
    directory = pathlib.Path(scratch)
    for name in ('probe.py', 'session.py'):
        (directory / name).write_text(sources[name], encoding='utf-8')
    sys.path.insert(0, scratch)
    fixture = runpy.run_path(str(directory / 'probe.py'))
    result = fixture['probe']()
print(json.dumps({**result, 'guest_interfaces': ['lo'], 'guest_sources_removed': not directory.exists()}))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    report = parser.parse_args().report
    if report.exists() or not report.parent.is_dir():
        parser.error("Choose a new report file in the existing lab build directory")
    sources = {name: Path(__file__).with_name(name).read_text("utf-8") for name in ("probe.py", "session.py")}
    prefix = ["rtk", "proxy"] if shutil.which("rtk") else []
    command = [*prefix, "wsl.exe", "--distribution", "AL-Platform-Lab", "--user", "root", "--cd", "/tmp",
               "--exec", "/usr/bin/unshare", "--net", "--pid", "--fork", "--mount-proc", "--kill-child",
               "/usr/sbin/runuser", "-u", "lab", "--", "/usr/bin/env", "-i", "HOME=/home/lab", "TMPDIR=/tmp",
               "PATH=/usr/bin:/bin", "LANG=C.UTF-8", "/usr/bin/python3", "-B", "-c", BOOTSTRAP]
    result = subprocess.run(command, input=json.dumps(sources).encode("ascii"), capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    evidence = json.loads(result.stdout)
    with report.open("x", encoding="utf-8") as output:
        output.write(json.dumps(evidence, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    main()
