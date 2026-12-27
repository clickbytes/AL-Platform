"""Run the stock OpenSSH read fixture inside a disposable WSL namespace."""

import base64
from contextlib import contextmanager
import gzip
import hashlib
import json
import lzma
import os
from pathlib import Path
import shlex
import socket
import subprocess
import tempfile
import time
from typing import NamedTuple


DISTRO = "AL-Platform-Lab"
PORT = 38171
USER = "fixture-ssh"
RESULT = b'{"project":"demo","result":"synthetic-check-passed"}\n'
IP = "/usr/sbin/ip"
SERVER_NS, CLIENT_NS = "al-ssh-server", "al-ssh-client"
SERVER_IF, CLIENT_IF = "al-ssh-srv", "al-ssh-cli"


class Transport(NamedTuple):
    topology: str
    address: str
    peer: str
    server: tuple
    client: tuple


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*args, environment=None):
    result = subprocess.run(args, env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    if result.returncode:
        error = result.stderr.decode(errors="replace").strip().splitlines()
        raise RuntimeError(f"{Path(args[0]).name} failed: {error[-1] if error else result.returncode}")
    return result.stdout


def _verified_package(root, release_path, index, index_name, package, suite, archive_name):
    release = run("/usr/bin/gpgv", "--homedir", str(root), "--keyring",
                  "/usr/share/keyrings/ubuntu-archive-keyring.gpg", "--output", "-",
                  str(release_path)).decode("utf-8")
    fields = release.partition("\nSHA256:\n")[2].splitlines()
    expected = f"{hashlib.sha256(index).hexdigest()} {len(index)} main/binary-amd64/{index_name}"
    require(any(" ".join(line.split()) == expected for line in fields if line.startswith(" ")),
            "Package index does not match signed release")
    require("\nCodename: noble\n" in release and f"\nSuite: {suite}\n" in release,
            "Unexpected archive suite")
    packages = (lzma.decompress(index) if index_name.endswith(".xz") else index).decode("utf-8")
    records = [dict(line.split(": ", 1) for line in paragraph.splitlines()
                    if ": " in line and not line.startswith(" "))
               for paragraph in packages.split("\n\n") if paragraph.startswith(f"Package: {package}\n")]
    require(len(records) == 1 and records[0]["Architecture"] == "amd64", "Unexpected Ubuntu package record")
    archive = (root / archive_name).read_bytes()
    require(hashlib.sha256(archive).hexdigest() == records[0]["SHA256"]
            and len(archive) == int(records[0]["Size"]), "Package failed signed-index verification")
    return records[0]["Version"]


def _check_archive(root):
    version = _verified_package(root, root / "InRelease", (root / "Packages.xz").read_bytes(),
                                "Packages.xz", "openssh-server", "noble-security", "openssh-server.deb")

    cached = run("/usr/bin/apt-get", "--print-uris", "download", "libwrap0").decode("ascii")
    digest = shlex.split(cached.strip())[-1]
    wrap = (root / "libwrap0.deb").read_bytes()
    require(digest == "SHA512:" + hashlib.sha512(wrap).hexdigest(), "libwrap0 failed APT digest verification")
    for package in ("openssh-server.deb", "libwrap0.deb"):
        run("/usr/bin/dpkg-deb", "-x", str(root / package), str(root / "packages"))
    return version


def _wireguard_package(root):
    lists = Path("/var/lib/apt/lists")
    prefix = "archive.ubuntu.com_ubuntu_dists_noble_"
    index = run("/usr/lib/apt/apt-helper", "cat-file", str(lists / (prefix + "main_binary-amd64_Packages")))
    version = _verified_package(root, lists / (prefix + "InRelease"), index, "Packages",
                                "wireguard-tools", "noble", "wireguard-tools.deb")
    run("/usr/bin/dpkg-deb", "-x", str(root / "wireguard-tools.deb"), str(root / "packages"))
    return version


@contextmanager
def _private_accounts(root, home):
    runtime = root / "runtime"
    runtime.mkdir(mode=0o755)
    (runtime / "sshd").mkdir(mode=0o755)
    runtime.chmod(0o755)
    (runtime / "sshd").chmod(0o755)
    config = {
        "passwd": f"root:x:0:0:fixture:{root}:/bin/sh\n"
                  f"sshd:x:35700:35700:fixture:/run/sshd:/usr/sbin/nologin\n"
                  f"{USER}:x:35701:35701:fixture:{home}:/bin/sh\n",
        "group": f"root:x:0:\nsshd:x:35700:\n{USER}:x:35701:\n",
        "shadow": f"root:!:19000:0:99999:7:::\nsshd:!:19000:0:99999:7:::\n"
                  f"{USER}:unusable:19000:0:99999:7:::\n",
    }
    mounted = []
    try:
        run("/usr/bin/mount", "--bind", str(runtime), "/run")
        mounted.append("/run")
        for name, body in config.items():
            private_file = root / name
            private_file.write_text(body, encoding="ascii")
            target = f"/etc/{name}"
            run("/usr/bin/mount", "--bind", str(private_file), target)
            mounted.append(target)
        yield
    finally:
        for target in reversed(mounted):
            run("/usr/bin/umount", target)


def _client_link(state):
    run(IP, "-n", CLIENT_NS, "link", "set", CLIENT_IF, state)


@contextmanager
def _transport(topology):
    if topology == "loopback":
        yield Transport(topology, "127.0.0.1", "127.0.0.1", (), ())
        return
    with gzip.open("/proc/config.gz", "rt") as config:
        require("CONFIG_VETH=y\n" in config.readlines() or Path("/sys/module/veth").is_dir(),
                "Veth is neither built in nor already loaded")
    namespaces = []
    try:
        for namespace in (SERVER_NS, CLIENT_NS):
            run(IP, "netns", "add", namespace)
            namespaces.append(namespace)
        run(IP, "link", "add", SERVER_IF, "type", "veth", "peer", "name", CLIENT_IF)
        for name, interface, address in ((SERVER_NS, SERVER_IF, "10.71.0.1"), (CLIENT_NS, CLIENT_IF, "10.71.0.2")):
            run(IP, "link", "set", interface, "netns", name)
            run(IP, "-n", name, "link", "set", "lo", "up")
            run(IP, "-n", name, "address", "add", address + "/30", "dev", interface)
            run(IP, "-n", name, "link", "set", interface, "up")
            interfaces = json.loads(run(IP, "-n", name, "-j", "link", "show"))
            require({row["ifname"] for row in interfaces} == {"lo", interface}, "Unexpected peer interfaces")
            for family in ("-4", "-6"):
                require(not run(IP, "-n", name, family, "route", "show", "default").strip(), "Unexpected default route")
        server = (IP, "netns", "exec", SERVER_NS)
        client = (IP, "netns", "exec", CLIENT_NS)
        ids = {int(run(*peer, "/usr/bin/stat", "-Lc", "%i", "/proc/self/ns/net")) for peer in (server, client)}
        ids.add(os.stat("/proc/self/ns/net").st_ino)
        require(len(ids) == 3 and [name for _, name in socket.if_nameindex()] == ["lo"],
                "Peers did not get separate network namespaces")
        yield Transport(topology, "10.71.0.1", "10.71.0.2", server, client)
    finally:
        for namespace in reversed(namespaces):
            run(IP, "netns", "delete", namespace)
        mount_points = {line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()}
        if "/run/netns" in mount_points:
            run("/usr/bin/umount", "/run/netns")
    require(not run(IP, "netns", "list").strip() and [name for _, name in socket.if_nameindex()] == ["lo"],
            "Private network teardown was incomplete")


def _connect(root, key, transport):
    command = [*transport.client, "/usr/bin/ssh", "-F", "/dev/null", "-T", "-p", str(PORT),
               "-i", str(root / key)]
    settings = ["BatchMode=yes", "IdentitiesOnly=yes", "IdentityAgent=none", "StrictHostKeyChecking=yes",
                f"UserKnownHostsFile={root / 'known_hosts'}", "GlobalKnownHostsFile=/dev/null",
                "PasswordAuthentication=no", "KbdInteractiveAuthentication=no", "ConnectTimeout=3",
                "ConnectionAttempts=1", "ClearAllForwardings=yes", "ControlMaster=no", "LogLevel=ERROR"]
    for option in settings:
        command.extend(("-o", option))
    start = time.monotonic()
    result = subprocess.run([*command, f"{USER}@{transport.address}"], capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=8)
    return result, round((time.monotonic() - start) * 1000, 1)


@contextmanager
def _server(root, command, environment, address):
    log = root / "sshd.log"
    with log.open("wb") as diagnostics, subprocess.Popen(
            command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=diagnostics) as server:
        try:
            for _ in range(80):
                if f"Server listening on {address} port {PORT}" in log.read_text(errors="replace"):
                    break
                require(server.poll() is None, "Private sshd exited before listening: " + log.read_text(errors="replace"))
                time.sleep(0.05)
            else:
                raise RuntimeError("Private sshd did not listen on the fixture address")
            yield log
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=3)


def _exercise(root, version, home, transport, tunnel=None):
    for key in ("host-key", "approved-key", "unapproved-key"):
        run("/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "synthetic-lab", "-f", str(root / key))
    host_key = (root / "host-key.pub").read_text(encoding="ascii")
    (root / "known_hosts").write_text(f"[{transport.address}]:{PORT} {host_key}", encoding="ascii")
    grant = home / "authorized_keys"
    pubkey = (root / "approved-key.pub").read_text(encoding="ascii")
    grant.write_text(f'restrict,from="{transport.peer}" {pubkey}', encoding="ascii")
    grant.chmod(0o644)
    result_file = home / "result.json"
    result_file.write_bytes(RESULT)
    result_file.chmod(0o444)
    before = result_file.stat()
    reader = f"/usr/bin/cat {result_file}"
    if tunnel:
        # Model the project grant independently of both the VPN peer and SSH login.
        project_grant = home / "project-grant.json"
        project_grant.write_text('{"project":"demo","role":"reader"}', encoding="ascii")
        project_grant.chmod(0o444)
        program = home / "read_project.py"
        program.write_text("""import json, sys
from pathlib import Path
directory = Path(__file__).parent
try:
    grant = json.loads((directory / 'project-grant.json').read_text())
except (FileNotFoundError, ValueError):
    grant = None
if grant != {'project': 'demo', 'role': 'reader'}:
    print('Project read denied', file=sys.stderr)
    raise SystemExit(77)
sys.stdout.buffer.write((directory / 'result.json').read_bytes())
""", encoding="ascii")
        program.chmod(0o444)
        reader = f"/usr/bin/python3 -I -B {program}"
    config = root / "sshd_config"
    config.write_text(f"""AddressFamily inet
ListenAddress {transport.address}
Port {PORT}
HostKey {root / 'host-key'}
PidFile {root / 'sshd.pid'}
AuthorizedKeysFile {grant}
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitRootLogin no
AllowUsers {USER}
PermitTTY no
DisableForwarding yes
PermitTunnel no
PermitUserRC no
PermitUserEnvironment no
ForceCommand {reader}
LogLevel VERBOSE
""", encoding="ascii")
    sshd = root / "packages/usr/sbin/sshd"
    library = root / "packages"
    environment = {"PATH": "/usr/bin:/bin", "HOME": str(root), "LANG": "C.UTF-8",
                   "LD_LIBRARY_PATH": f"{library / 'lib/x86_64-linux-gnu'}:{library / 'usr/lib/x86_64-linux-gnu'}"}
    command = (*transport.server, str(sshd))
    run(*command, "-t", "-f", str(config), environment=environment)
    current = run(*command, "-T", "-f", str(config), environment=environment).decode().splitlines()
    require(all(line in current for line in ("permittty no", "disableforwarding yes", "permittunnel no",
                                            "permitrootlogin no", f"listenaddress {transport.address}:{PORT}",
                                            f"forcecommand {reader}")),
            "Private server did not apply fixture restrictions")
    timings = {}
    samples = {}
    transport_failure = None
    with _server(root, [*command, "-D", "-e", "-f", str(config)], environment, transport.address) as log:
        if tunnel:
            direct, timings["underlay"] = _connect(root, "approved-key", tunnel.underlay)
            require(direct.returncode == 255 and not direct.stdout and b"Connection refused" in direct.stderr,
                    "The fixed SSH reader must listen only on the tunnel address")
            timings["ungrantedPeer"] = tunnel.denied(lambda: _connect(root, "approved-key", transport))
            tunnel.admit()
        for sample in ("first", "reconnect"):
            if sample == "reconnect" and transport.topology in ("veth", "wireguard"):
                _client_link("down")
                try:
                    failed, timings["linkDown"] = _connect(root, "approved-key", transport)
                    reasons = ["Network is unreachable", "No route to host"]
                    if tunnel:
                        reasons.append("Connection timed out")
                    for reason in reasons:
                        if reason.encode() in failed.stderr:
                            transport_failure = reason
                    require(failed.returncode == 255 and not failed.stdout and transport_failure,
                            "Dropping the private link did not cause an SSH transport failure")
                finally:
                    _client_link("up")
            result, timings[sample] = _connect(root, "approved-key", transport)
            require(result.returncode == 0 and result.stdout == RESULT,
                    f"Authorized read failed ({sample}): {result.stderr.decode(errors='replace').strip()}")
            if tunnel:
                samples[sample] = tunnel.sample()
        if tunnel:
            require(samples["first"]["lastHandshake"] > 0 and all(
                samples["reconnect"][name] > samples["first"][name] > 0 for name in ("rxBytes", "txBytes")),
                "A successful handshake and increasing bidirectional transfer were required")
            tunnel.revoke()
            timings["revokedPeer"] = tunnel.denied(lambda: _connect(root, "approved-key", transport))
            tunnel.admit()
        denied, timings["wrongKey"] = _connect(root, "unapproved-key", transport)
        require(denied.returncode == 255 and not denied.stdout and b"Permission denied (publickey)" in denied.stderr,
                "Wrong key was not denied")
        if tunnel:
            project_grant.unlink()
            denied, timings["revokedProjectGrant"] = _connect(root, "approved-key", transport)
            require(denied.returncode == 77 and not denied.stdout and b"Project read denied" in denied.stderr,
                    "The project reader did not enforce grant removal on a working SSH connection")
        grant.unlink()
        denied, timings["revokedKey"] = _connect(root, "approved-key", transport)
        require(denied.returncode == 255 and not denied.stdout and b"Permission denied (publickey)" in denied.stderr,
                "Revoked key was not denied")
        sessions = log.read_text(errors="replace").count("Starting session: forced-command")
    after = result_file.stat()
    require(result_file.read_bytes() == RESULT and (after.st_mtime_ns, after.st_mode, after.st_size)
            == (before.st_mtime_ns, before.st_mode, before.st_size), "Result changed during the reads")
    require(sessions == (3 if tunnel else 2), "Unexpected number of forced reader sessions")
    report = {"outcome": "passed", "source": "Ubuntu noble-security signed index", "serverVersion": version,
            "topology": transport.topology, "outerInterfaces": ["lo"], "successfulReads": 2, "sameApprovedKey": True,
            "forcedReaderSessions": sessions, "deniedWrongKey": True, "deniedAfterGrantRemoval": True,
            "resultUnchanged": True, "result": json.loads(RESULT), "roundTripMilliseconds": timings}
    if transport_failure:
        report.update(clientAddress=transport.peer, serverAddress=transport.address,
                      defaultRoutes=False, independentPeerNamespaces=True, linkDownError=transport_failure)
    if tunnel:
        report["vpn"] = dict(implementation=tunnel.version, sshUnderlayRefused=True,
                             routeDevice=tunnel.interface, noUnapprovedPeerRead=True,
                             noRevokedPeerRead=True, deniedAfterProjectGrantRemoval=True,
                             projectDenialExit=77, serverPeerSamples=samples)
    return report


def guest(assets, topology):
    require(os.geteuid() == 0 and os.getpid() == 1 and os.environ.get("WSL_DISTRO_NAME") == DISTRO,
            "Use the dedicated WSL fixture in its own PID namespace")
    require([name for _, name in socket.if_nameindex()] == ["lo"], "Use a loopback-only network namespace")
    root_mount = next(line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                      if line.split()[4] == "/")
    require(not any(field.startswith(("shared:", "master:")) for field in root_mount.partition(" - ")[0].split()[6:]),
            "Use a private mount namespace")
    os.environ.clear()
    os.environ.update(PATH="/usr/bin:/bin", LANG="C.UTF-8", TMPDIR="/tmp")
    os.umask(0o077)
    require(topology in ("loopback", "veth", "wireguard"), "Unexpected fixture topology")
    run(IP, "link", "set", "lo", "up")
    with tempfile.TemporaryDirectory(prefix="al-ssh-fixture-") as temporary:
        root = Path(temporary)
        root.chmod(0o711)
        os.environ["HOME"] = str(root)
        for name in ("InRelease", "Packages.xz", "openssh-server.deb", "libwrap0.deb"):
            (root / name).write_bytes(base64.b64decode(assets[name], validate=True))
        version = _check_archive(root)
        home = root / "server-home"
        home.mkdir()
        home.chmod(0o755)
        with _private_accounts(root, home), _transport(topology) as transport:
            if topology == "wireguard":
                from wireguard_lab import Tunnel
                (root / "wireguard-tools.deb").write_bytes(base64.b64decode(assets["wireguard-tools.deb"], validate=True))
                tools_version = _wireguard_package(root)
                tunnel = Tunnel(root, transport, run)
                overlay = transport._replace(address=tunnel.server_address, peer=tunnel.client_address)
                report = _exercise(root, version, home, overlay, tunnel)
                report["vpn"]["packageVersion"] = tools_version
                return report
            return _exercise(root, version, home, transport)
