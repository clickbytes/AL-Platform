"""One disposable PTY owner and its local Unix-socket client."""

from collections import deque
import errno
import json
import os
from pathlib import Path
import pty
import secrets
import select
import selectors
import signal
import socket
import sys
import termios


STALE = 65
HOST_ENDED = 66
FIXTURE_EXIT = 23


def birth(pid):
    tail = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(tail[19])  # Field 22, counted after the command name and closing parenthesis.


def _read(stream):
    data = stream.readline(4097)
    if not data or len(data) > 4096 or not data.endswith(b"\n"):
        raise ValueError("Invalid fixture record")
    return json.loads(data)


def _send(connection, value):
    connection.sendall(json.dumps(value).encode("utf-8") + b"\n")


def fixture(directory):
    if not os.isatty(0) or not os.isatty(1) or os.tcgetpgrp(0) != os.getpgrp():
        raise RuntimeError("The fixture must own a foreground PTY")
    attrs = termios.tcgetattr(0)
    attrs[3] &= ~termios.ECHO
    termios.tcsetattr(0, termios.TCSANOW, attrs)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    with (directory / "received-input").open("xb", buffering=0) as witness:
        print("READY", flush=True)
        sent = False
        while True:
            if not sent and (directory / "release-output").exists():
                print("OUTPUT_WITHOUT_CLIENT", flush=True)
                sent = True
            if not select.select([0], [], [], 0.05)[0]:
                continue
            data = sys.stdin.buffer.readline()
            if not data:
                return 24
            witness.write(data)
            if data == b"identity\n":
                print(f"IDENTITY {os.getpid()} {birth(os.getpid())}", flush=True)
            elif data == b"exit\n":
                return FIXTURE_EXIT
            else:
                return 25


class Session:
    def __init__(self, directory):
        self.pid, self.master = pty.fork()
        if self.pid == 0:
            try:
                os.execv(sys.executable, (sys.executable, "-B", __file__, "fixture", str(directory)))
            finally:
                os._exit(127)
        self.reference = dict(generation=secrets.token_hex(16), sessionId="lab-shell", pid=self.pid,
                              birth=birth(self.pid), hostPid=os.getpid(), hostBirth=birth(os.getpid()))
        self.records = deque(maxlen=32)
        self.pending = b""
        self.sequence = 0
        self.input_bytes = 0
        self.child_exit = None

    def drain(self, selector):
        try:
            data = os.read(self.master, 4096)
        except OSError as error:
            if error.errno != errno.EIO:
                raise
            data = b""
        if not data:
            selector.unregister(self.master)
            os.close(self.master)
            self.child_exit = os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])
            return
        self.pending += data
        while b"\n" in self.pending:
            line, self.pending = self.pending.split(b"\n", 1)
            self.sequence += 1
            self.records.append({"sequence": self.sequence, "text": line.rstrip(b"\r").decode("utf-8")})

    def request(self, request, views):
        if not isinstance(request, dict):
            return {"status": "invalid"}
        action = request.get("action")
        if request == {"action": "status"}:
            return {"status": "ok", "reference": self.reference, "views": views, "sequence": self.sequence,
                    "inputBytes": self.input_bytes, "childExit": self.child_exit}
        if action not in ("attach", "input"):
            return {"status": "invalid"}
        if request.get("reference") != self.reference or self.child_exit is not None:
            return {"status": "stale"}
        if action == "attach":
            after = request.get("after")
            if (request.keys() != {"action", "reference", "after"} or type(after) is not int
                    or not max(0, self.sequence - len(self.records)) <= after <= self.sequence):
                return {"status": "invalid"}
            return {"status": "ok", "reference": self.reference,
                    "records": [record for record in self.records if record["sequence"] > after]}
        text = request.get("text")
        if request.keys() != {"action", "reference", "text"} or text not in ("identity", "exit"):
            return {"status": "invalid"}
        try:
            if birth(self.pid) != self.reference["birth"]:
                return {"status": "stale"}
            self.input_bytes += os.write(self.master, (text + "\n").encode("ascii"))
        except (FileNotFoundError, ProcessLookupError):
            return {"status": "stale"}
        except OSError as error:
            if error.errno != errno.EIO:
                raise
            return {"status": "stale"}
        return {"status": "ok"}

    def cleanup(self):
        if self.child_exit is None:
            os.close(self.master)
            try:
                os.kill(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(self.pid, 0)


def host(endpoint, directory):
    session = Session(directory)
    views = set()
    try:
        with selectors.DefaultSelector() as selector, socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(endpoint))
            endpoint.chmod(0o600)
            listener.listen(8)
            selector.register(listener, selectors.EVENT_READ, "listener")
            selector.register(session.master, selectors.EVENT_READ, "pty")
            while True:
                for event, _ in selector.select():
                    if event.data == "pty":
                        session.drain(selector)
                    elif event.data == "view":
                        connection = event.fileobj
                        selector.unregister(connection)
                        views.remove(connection)
                        connection.close()
                    else:
                        connection, _ = listener.accept()
                        connection.settimeout(3)
                        try:
                            with connection.makefile("rb") as stream:
                                request = _read(stream)
                            response = session.request(request, len(views))
                            _send(connection, response)
                            if response["status"] == "ok" and request["action"] == "attach":
                                selector.register(connection, selectors.EVENT_READ, "view")
                                views.add(connection)
                        except (OSError, ValueError):
                            pass
                        finally:
                            if connection not in views:
                                connection.close()
    finally:
        for connection in views:
            connection.close()
        session.cleanup()


def client(endpoint, request, hold=False):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(3)
        connection.connect(str(endpoint))
        try:
            _send(connection, request)
            with connection.makefile("rb") as stream:
                response = _read(stream)
        except (ConnectionResetError, ValueError):
            return HOST_ENDED
        print(json.dumps(response), flush=True)
        if response["status"] == "stale":
            return STALE
        if response["status"] != "ok":
            return 2
        if hold:
            selected = select.select([0, connection], [], [], 15)[0]
            if connection in selected:
                try:
                    if not connection.recv(1):
                        return HOST_ENDED
                except ConnectionResetError:
                    return HOST_ENDED
            if 0 not in selected or sys.stdin.readline().strip() != "detach":
                return 3
        return 0


if __name__ == "__main__":
    action, *arguments = sys.argv[1:]
    if action == "host":
        host(*(Path(value) for value in arguments))
    elif action == "fixture":
        raise SystemExit(fixture(Path(arguments[0])))
    elif action == "client":
        endpoint, payload, *flags = arguments
        raise SystemExit(client(Path(endpoint), json.loads(payload), bool(flags)))
    else:
        raise SystemExit("Unknown private fixture role")
