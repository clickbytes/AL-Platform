#!/usr/bin/env python3
"""Exercise a Linux PTY with one owner and two successive local readers."""

import errno
import json
import os
import select
import signal
import sys
import time
from contextlib import contextmanager


STEP_TIMEOUT = 5.0
EXIT_CODE = 23
UNICODE_SAMPLE = "Zażółć gęślą jaźń — λ"


class LineReader:
    def __init__(self, fd):
        self.fd = fd
        self.pending = b""

    def line(self):
        deadline = time.monotonic() + STEP_TIMEOUT
        while b"\n" not in self.pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
                raise TimeoutError("Timed out waiting for fixture output")
            try:
                data = os.read(self.fd, 4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                data = b""  # Linux returns EIO on a PTY master after the slave closes.
            if not data:
                if self.pending:
                    raise RuntimeError("The fixture output ended midway through a line")
                return None
            self.pending += data
            if len(self.pending) > 8192:
                raise RuntimeError("The fixture output exceeded 8192 bytes")
        line, self.pending = self.pending.split(b"\n", 1)
        return line.rstrip(b"\r").decode("utf-8")

    def expect(self, wanted):
        observed = self.line()
        if observed != wanted:
            raise RuntimeError(f"Expected {wanted!r}, received {observed!r}")


@contextmanager
def attach(master):
    reader = os.dup(master)
    try:
        yield LineReader(reader)
    finally:
        os.close(reader)


def fixture(resize_receipt):
    import termios

    if not os.isatty(0) or not os.isatty(1) or os.tcgetpgrp(0) != os.getpgrp():
        raise RuntimeError("The fixture must own the foreground group of a terminal")

    def emit(line):
        os.write(1, (line + "\n").encode("utf-8"))

    def resized(_signum, _frame):
        rows, columns = termios.tcgetwinsize(1)
        marker = f"RESIZED {rows} {columns}"
        emit(marker)
        os.write(resize_receipt, (marker + "\n").encode("ascii"))

    signal.signal(signal.SIGWINCH, resized)
    emit(f"READY {os.getpid()}")
    emit(UNICODE_SAMPLE)
    for line in sys.stdin:
        match line.rstrip("\n"):
            case "identity":
                emit(f"IDENTITY {os.getpid()}")
            case "exit":
                return EXIT_CODE
            case _:
                raise RuntimeError("Unexpected fixture input")
    raise RuntimeError("Fixture input closed without the exit request")


def wait_for_child(pid):
    deadline = time.monotonic() + STEP_TIMEOUT
    while time.monotonic() < deadline:
        child, status = os.waitpid(pid, os.WNOHANG)
        if child == pid:
            return status
        time.sleep(0.01)
    raise TimeoutError("Timed out reaping the terminal child")


def probe():
    import pty
    import termios

    receipt_pipe, receipt_writer = os.pipe()
    try:
        pid, master = pty.fork()
    except OSError:
        os.close(receipt_pipe)
        os.close(receipt_writer)
        raise
    if pid == 0:
        try:
            os.close(receipt_pipe)
            os.set_inheritable(receipt_writer, True)
            os.execv(sys.executable, (
                sys.executable, "-B", __file__, "--fixture", str(receipt_writer),
            ))
        finally:
            os._exit(127)

    os.close(receipt_writer)
    receipt = LineReader(receipt_pipe)
    exit_status = None
    try:
        attrs = termios.tcgetattr(master)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(master, termios.TCSANOW, attrs)

        with attach(master) as client:
            client.expect(f"READY {pid}")
            client.expect(UNICODE_SAMPLE)
            attached_size = (25, 81) if termios.tcgetwinsize(master) == (24, 80) else (24, 80)
            termios.tcsetwinsize(master, attached_size)
            first_resize = f"RESIZED {attached_size[0]} {attached_size[1]}"
            receipt.expect(first_resize)
            client.expect(first_resize)

        # A separate pipe confirms the fixture wrote to the PTY with no reader attached.
        termios.tcsetwinsize(master, (41, 117))
        receipt.expect("RESIZED 41 117")

        with attach(master) as client:
            client.expect("RESIZED 41 117")
            os.write(client.fd, b"identity\n")
            client.expect(f"IDENTITY {pid}")
            os.write(client.fd, b"exit\n")
            client.expect(None)

        exit_status = wait_for_child(pid)
        actual_code = os.waitstatus_to_exitcode(exit_status)
        if actual_code != EXIT_CODE:
            raise RuntimeError(f"Expected exit code {EXIT_CODE}, received {actual_code}")
    finally:
        if exit_status is None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        os.close(master)
        os.close(receipt_pipe)

    return {
        "result": "passed",
        "scope": "standalone Linux PTY with one Python owner; no AL host",
        "python": sys.version.split()[0],
        "kernel": os.uname().release,
        "utf8": UNICODE_SAMPLE,
        "foreground_child": True,
        "resize_signals": [
            {"rows": attached_size[0], "columns": attached_size[1], "attached": True},
            {"rows": 41, "columns": 117, "attached": False},
        ],
        "reattached_to_same_child": True,
        "terminal_closed": True,
        "child_reaped": True,
        "exit_code": actual_code,
    }


def main():
    if sys.platform != "linux" or sys.version_info < (3, 11):
        raise SystemExit("This probe requires Linux and Python 3.11 or newer")
    args = sys.argv[1:]
    if not args:
        print(json.dumps(probe(), indent=2))
        return 0
    if len(args) == 2 and args[0] == "--fixture":
        return fixture(int(args[1]))
    raise SystemExit("Usage: python3 -B probe.py")


if __name__ == "__main__":
    raise SystemExit(main())
