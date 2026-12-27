#!/usr/bin/env python3
"""Pass output from a real Linux PTY to the managed VT fixture."""

import errno
import json
import os
import select
import subprocess
import sys
import time


PTY_OUTPUT = b"\x1b[2J\x1b[2;3H\x1b[1m" + "Żλ界".encode("utf-8") + b"\x1b[0m\x1b[4;6H"


def collect_pty_output():
    master, slave = os.openpty()
    child = None
    try:
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", f"import os; os.write(1, {PTY_OUTPUT!r})"],
            stdin=subprocess.DEVNULL,
            stdout=slave,
            stderr=slave,
        )
        os.close(slave)
        slave = None
        deadline = time.monotonic() + 5.0
        output = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                raise TimeoutError("PTY fixture did not close")
            try:
                data = os.read(master, 4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not data:
                break
            output.extend(data)
            if len(output) > 4096:
                raise RuntimeError("PTY fixture exceeded its output limit")
        if child.wait(timeout=1) != 0 or output != PTY_OUTPUT:
            raise RuntimeError("PTY fixture did not emit the exact expected bytes")
        return bytes(output)
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()
        if slave is not None:
            os.close(slave)
        os.close(master)


def main():
    if sys.platform != "linux" or len(sys.argv) != 3:
        raise SystemExit("Usage on Linux: python3 -B run.py /path/to/dotnet /path/to/ManagedVtProbe.dll")
    output = collect_pty_output()
    managed = subprocess.run(sys.argv[1:], input=output, stdout=subprocess.PIPE, check=True, timeout=10)
    result = json.loads(managed.stdout)
    if result["result"] != "passed" or result["bytes_fed_one_at_a_time"] != len(output):
        raise RuntimeError("Managed VT runtime did not confirm the entire PTY payload")
    print(json.dumps({"pty_output_bytes": len(output), **result}, indent=2))


if __name__ == "__main__":
    main()
