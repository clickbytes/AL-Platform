"""Pass trusted test code to the disposable distribution without a shared mount."""

import json
from pathlib import Path
import shutil
import subprocess
from threading import Event

from check_jobs import expect_start, require
from mobile_bridge import TARGET


# The Windows test driver chooses the files. No device input selects a
# script, a shell fragment, the distribution, the account or an executable.
BOOTSTRAP = """
import json, pathlib, runpy, shutil, sys, tempfile
base = pathlib.Path(tempfile.mkdtemp(prefix='al-worker-'))
try:
    code = json.loads(sys.stdin.readline())
    for name in ('check_jobs.py', 'late_job.py', 'check_hapi.py', 'checkout_gate.py',
                 'project_target.py', 'ubuntu_worker.py'):
        (base / name).write_text(code[name], encoding='utf8')
    sys.path.insert(0, str(base))
    runpy.run_path(str(base / 'ubuntu_worker.py'), run_name='__main__')
except BaseException:
    print('Private worker sources retained at', base, file=sys.stderr)
    raise
shutil.rmtree(base)
"""


def command(*args):
    return ["rtk", "proxy", *args] if shutil.which("rtk") else list(args)


class WslJob:
    def __init__(self):
        self.started = Event()
        self.release = Event()
        self.starts = []

    def __call__(self, binding, started):
        require(all(binding[k] == v for k, v in TARGET.items()), "wrong fixture target")
        key, sha = binding["operationId"], binding["sha"]
        args = command(
            "wsl.exe", "--distribution", "AL-Platform-Lab", "--user", "root",
            "--cd", "/home/lab", "--exec", "/usr/bin/unshare", "--net", "--",
            "sh", "-ec", 'ip link set lo up; exec runuser -u lab -- env -i HOME=/home/lab '
            'PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 TMPDIR=/tmp '
            'WSL_DISTRO_NAME="$WSL_DISTRO_NAME" python3 -B "$@"',
            "sh", "-c", BOOTSTRAP, key, sha, binding["project"], binding["machine"])
        code = {name: Path(__file__).with_name(name).read_text("utf8")
                for name in ("check_jobs.py", "late_job.py", "check_hapi.py", "checkout_gate.py",
                             "project_target.py", "ubuntu_worker.py")}
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf8") as child:
            try:
                child.stdin.write(json.dumps(code) + "\n")
                child.stdin.flush()
                expect_start(child, key, sha)
                self.starts.append(key)
                started()
                self.started.set()
                require(self.release.wait(timeout=20), "disconnect was not confirmed")
                output, _ = child.communicate("release\n", timeout=35)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        require(child.returncode == 0, "guest did not confirm job completion")
        result = json.loads(output)
        require(result == dict(phase="finished", runId=key, sha=sha, exitCode=23),
                "unexpected guest job result")
        return result["exitCode"]
