"""Run the pinned ntfy server on loopback with one anonymous read-only lab topic."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request


def unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    def __init__(self, executable, private_parent):
        self.executable = Path(executable).resolve(strict=True)
        self.parent = Path(private_parent).resolve(strict=True)
        self.port = unused_port()
        self.topic = "al-" + secrets.token_hex(12)
        self.url = f"http://127.0.0.1:{self.port}"
        self.transport = build_opener(ProxyHandler({}))

    def __enter__(self):
        self.directory = Path(tempfile.mkdtemp(prefix="ntfy-", dir=self.parent))
        try:
            self.configure()
        except BaseException:
            print("Private diagnostic directory:", self.directory)
            raise
        return self

    def configure(self):
        self.config = self.directory / "server.yml"
        self.config.write_text("\n".join([
            'listen-http: "127.0.0.1:' + str(self.port) + '"',
            "base-url: " + json.dumps(self.url), "web-root: disable", "auth-default-access: deny-all",
            "auth-file: " + json.dumps((self.directory / "auth.sqlite").as_posix()),
            "cache-file: " + json.dumps((self.directory / "cache.sqlite").as_posix()),
        ]) + "\n", encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("NTFY_")}
        env["NTFY_CONFIG_FILE"] = str(self.config)
        opts = dict(cwd=self.directory, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        def configure(*args, environment=env):
            result = subprocess.run([self.executable, *args], env=environment,
                                    capture_output=True, timeout=15, **opts)
            if result.returncode:
                raise RuntimeError("Private ntfy configuration failed for " + args[0])
            return (result.stdout + result.stderr).decode("utf-8", errors="replace")
        # ntfy creates its authorization database on the first server start.
        self.start(env, opts)
        self.stop()
        configure("user", "add", "publisher", environment=dict(env, NTFY_PASSWORD=secrets.token_urlsafe(32)))
        configure("access", "publisher", self.topic, "write-only")
        configure("access", "everyone", self.topic, "read-only")
        result = configure("token", "add", "--expires=2h", "--label=lab", "publisher")
        matches = set(re.findall(r"\btk_[A-Za-z0-9]+\b", result))
        if len(matches) != 1:
            raise RuntimeError("Could not identify the issued lab token")
        self.token, = matches
        self.start(env, opts)

    def start(self, env, opts):
        self.process = subprocess.Popen([self.executable, "serve"], env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **opts)
        try:
            until = time.monotonic() + 15
            while time.monotonic() < until:
                if self.process.poll() is not None:
                    raise RuntimeError("Private server exited during startup")
                try:
                    if json.loads(self.request("/v1/health"))["healthy"]:
                        return
                except (URLError, TimeoutError):
                    time.sleep(.1)
            raise TimeoutError("Private server did not become ready")
        except BaseException:
            self.stop()
            raise

    def request(self, path, *, data=None, headers=None):
        with self.transport.open(Request(self.url + path, data=data, headers=headers or {}), timeout=5) as response:
            body = response.read(64 * 1024 + 1)
            if len(body) > 64 * 1024:
                raise ValueError("Unexpectedly large response to a single ntfy request")
            return body

    def cached_messages(self):
        """Stream whole JSON records from this private topic's finite cache snapshot."""
        with self.transport.open(self.url + "/" + self.topic + "/json?poll=1", timeout=5) as response:
            while line := response.readline(64 * 1024 + 1):
                if len(line) > 64 * 1024:
                    raise ValueError("Unexpectedly large ntfy cache record")
                if line.strip():
                    yield json.loads(line)

    def publish(self, message, title="AL lab"):
        payload = self.request("/" + self.topic, data=message.encode("utf-8"), headers={
            "Title": title, "Authorization": "Bearer " + self.token,
        })
        return json.loads(payload)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)

    def __exit__(self, exc_type, *_):
        self.stop()
        if exc_type is None:
            if self.directory.parent != self.parent or not self.directory.name.startswith("ntfy-"):
                raise RuntimeError("Unexpected temporary path")
            shutil.rmtree(self.directory)
        else:
            print("Private diagnostic directory:", self.directory)


def blocked(server, path, data=None, headers=None):
    try:
        server.request(path, data=data, headers=headers)
    except HTTPError as error:
        if error.code not in (401, 403):
            raise
        return error.code
    raise RuntimeError("Unexpected access to the private fixture")


def smoke(server):
    other = "/" + server.topic + "-other"
    denied = {
        "anonymousWrite": blocked(server, "/" + server.topic, b"blocked"),
        "otherRead": blocked(server, other + "/json?poll=1"),
        "publisherWrongTopic": blocked(server, other, b"blocked", {"Authorization": "Bearer " + server.token}),
    }
    with server.transport.open(server.url + "/" + server.topic + "/json", timeout=5) as stream:
        opened = json.loads(stream.readline(16384))
        if opened["event"] != "open" or opened["topic"] != server.topic:
            raise RuntimeError("Live subscription failed to open")
        message = server.publish("A synthetic job finished")
        live = json.loads(stream.readline(16384))
    entry, = [json.loads(line) for line in server.request("/" + server.topic + "/json?poll=1").splitlines()]
    if not (entry["id"] == message["id"] == live["id"] and entry["topic"] == server.topic
            and entry["event"] == "message" and entry["message"] == "A synthetic job finished"):
        raise RuntimeError("Cached message differed from published event")
    return {"received": 1, "liveStream": True, "cacheReplay": True, "sameEventId": True, "denied": denied}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--private-dir", required=True, type=Path, help="Existing private lab job on a build drive")
    parser.add_argument("--hold", action="store_true", help="Write ready.json and publisher.token until finish appears")
    args = parser.parse_args()
    base = args.private_dir.resolve(strict=True)
    ready = base / "ready.json"
    token_file = base / "publisher.token"
    finish = base / "finish"
    if args.hold and any(path.exists() for path in (ready, token_file, finish)):
        parser.error("Use a fresh private directory for hold mode")
    with Server(args.exe, base) as server:
        if not args.hold:
            print(json.dumps(smoke(server)))
            return
        try:
            token_file.write_text(server.token, encoding="ascii")
            data = dict(port=server.port, topic=server.topic, baseUrl=server.url)
            temporary = server.directory / "ready.json"
            temporary.write_text(json.dumps(data), encoding="utf-8")
            temporary.replace(ready)
            deadline = time.monotonic() + 60 * 60
            while not finish.exists():
                if server.process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Private server stopped or its lease expired")
                time.sleep(.25)
        finally:
            ready.unlink(missing_ok=True)
            token_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
