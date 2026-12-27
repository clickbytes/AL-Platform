"""Exercise two stock sendme endpoints with a private direct-address ticket."""

from contextlib import contextmanager
import hashlib
import io
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time


RESULT = b'{"project":"demo","job":"offline-check","exitCode":0}\n'


def peer_command(peer, uid):
    return [*peer, "/usr/bin/setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--no-new-privs"]


def private_directory(root, name, uid):
    path = root / name
    path.mkdir(mode=0o700)
    os.chown(path, uid, uid)
    return path


def environment(home):
    return {"HOME": str(home), "TMPDIR": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
            "TOKIO_WORKER_THREADS": "2"}


@contextmanager
def publisher(command, root, source, address):
    with (root / "ticket.log").open("w+b") as output:
        process = subprocess.Popen([*command, "send", "result.json", "--relay", "disabled",
                                    "--ticket-type", "addresses", "--magic-ipv4-addr", address + ":48161",
                                    "--no-progress"], cwd=source, env=environment(source),
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                # Read via a separate descriptor so polling cannot change the sender's file offset.
                log = (root / "ticket.log").read_bytes()
                match = re.search(rb"(?m)^sendme receive (blob[a-z2-7]+)\s*$", log)
                if match:
                    yield match[1].decode("ascii")
                    return
                if process.poll() is not None:
                    raise RuntimeError(f"Sender stopped before issuing a ticket (exit {process.returncode})")
                time.sleep(.05)
            raise TimeoutError("Sender did not issue a private address ticket")
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def receive(client, binary, ticket, address, directory, *, offline=False):
    # Avoid logging the ticket, including in timeout and nonzero-exit exceptions.
    command = [*client, str(binary), "receive", ticket, "--relay", "disabled",
               "--magic-ipv4-addr", address + ":0", "--no-progress"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, cwd=directory, env=environment(directory),
                                timeout=3 if offline else 20)
    except subprocess.TimeoutExpired:
        if not offline:
            raise RuntimeError("Receiver timed out on the connected private link") from None
    else:
        if (result.returncode == 0) == offline:
            raise RuntimeError(f"Unexpected receiver outcome (exit {result.returncode}, offline={offline})")
    path = directory / "result.json"
    if offline:
        if path.exists():
            raise RuntimeError("Disconnected receiver obtained an output")
    elif path.read_bytes() != RESULT:
        raise RuntimeError("Recovered bytes differ from the selected project result")


def transfer(network, topology, root, binary):
    source = private_directory(root, "publisher", 61301)
    first = private_directory(root, "first", 61302)
    second = private_directory(root, "second", 61302)
    result = source / "result.json"
    result.write_bytes(RESULT)
    os.chown(result, 61301, 61301)
    client = peer_command(topology.client, 61302)
    read = subprocess.run([*client, "/usr/bin/test", "-r", str(result)], timeout=5)
    network.require(read.returncode == 1, "Receiver has direct filesystem access to the publisher")
    with publisher([*peer_command(topology.server, 61301), str(binary)], root, source, topology.address) as ticket:
        receive(client, binary, ticket, topology.peer, first)
        network._client_link("down")
        try:
            receive(client, binary, ticket, topology.peer, second, offline=True)
        finally:
            network._client_link("up")
        receive(client, binary, ticket, topology.peer, second)
    return {"resultSha256": hashlib.sha256(RESULT).hexdigest(), "resultBytes": len(RESULT),
            "verifiedReceives": 2, "freshReceiverAfterReconnect": True, "disconnectedFileReceived": False,
            "relayMode": "disabled", "ticketAddresses": "direct", "peerDefaultRoutes": 0,
            "receiverCanReadSenderFilesystem": False}


def exercise(archive, network, tool, release, scenario):
    network.require(os.getpid() == 1 and os.geteuid() == 0 and os.environ.get("WSL_DISTRO_NAME") == network.DISTRO
                    and [name for _, name in socket.if_nameindex()] == ["lo"], "Use the isolated lab launcher")
    mount = next(row for row in Path("/proc/self/mountinfo").read_text().splitlines() if row.split()[4] == "/")
    network.require(not any(f.startswith(("master:", "shared:")) for f in mount.split(" - ")[0].split()[6:]),
                    "A private mount namespace is required")
    os.environ.clear()
    os.environ.update(PATH="/usr/bin:/bin", LANG="C.UTF-8", TMPDIR="/tmp")
    os.umask(0o077)
    root = Path(tempfile.mkdtemp(prefix="al-iroh-"))
    try:
        root.chmod(0o711)
        binary = root / tool
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
            member = package.getmember("./" + tool)
            network.require(member.isfile(), "Expected the stock executable")
            binary.write_bytes(package.extractfile(member).read())
        binary.chmod(0o755)
        version = network.run(str(binary), "--version").decode().strip()
        network.require(version == f"{tool} {release}", "Unexpected executable version")
        # A private /run keeps network-namespace handles out of the shared WSL distribution.
        runtime = root / "run"
        runtime.mkdir()
        network.run("/usr/bin/mount", "--bind", str(runtime), "/run")
        try:
            suffix = secrets.token_hex(4)
            network.SERVER_NS, network.CLIENT_NS = "al-iroh-s-" + suffix, "al-iroh-c-" + suffix
            with network._transport("veth") as topology:
                report = scenario(network, topology, root, binary)
        finally:
            network.run("/usr/bin/umount", "/run")
        report["binaryVersion"] = version
    except BaseException:
        print(f"Private diagnostic directory retained at {root}", file=sys.stderr)
        raise
    shutil.rmtree(root)
    return report
