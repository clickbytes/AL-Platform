#!/usr/bin/env python3
"""Use the lab's Linux PTY fixture to supply the pinned screen and painter."""

import importlib.util
import json
import subprocess
import sys
import time


SCREEN = (
    "\x1b[2J\x1b[H\x1b[1;38;2;145;222;197mAL Terminal — Linux render lab\x1b[0m"
    "\x1b[3;1H\x1b[38;2;233;173;91;48;2;47;58;74mZażółć gęślą jaźń — λ\x1b[0m"
    "\x1b[4;1H\x1b[38;2;167;189;255mPTY output decoded and painted with Skia\x1b[0m"
    "\x1b[6;1H$ "
).encode("utf-8")


def main():
    if sys.platform != "linux" or len(sys.argv) != 5:
        raise SystemExit("Usage: python3 -B run.py managed/run.py /path/to/dotnet probe.dll frame.png")
    spec = importlib.util.spec_from_file_location("pty_fixture", sys.argv[1])
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    fixture.PTY_OUTPUT = SCREEN
    output = fixture.collect_pty_output()
    before = time.monotonic()
    result = subprocess.run(sys.argv[2:], input=output, check=True, stdout=subprocess.PIPE, timeout=15)
    elapsed_ms = round((time.monotonic() - before) * 1000, 2)
    report = json.loads(result.stdout)
    if report["result"] != "passed" or report["pty_bytes_fed_one_at_a_time"] != len(output):
        raise RuntimeError("The renderer did not consume the PTY fixture")
    print(json.dumps({**report, "managed_launch_to_exit_ms": elapsed_ms}, indent=2))


if __name__ == "__main__":
    main()
